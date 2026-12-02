"""6-Step Giveaway Creation FSM with strict wallet gatekeeper, 100% bot admin check, Smart Username Parser, and live BSC balance verification."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from html import escape
from typing import Any

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from blockchain.baw_service import BawWalletService
from blockchain.bsc_service import BSCService
from bot.formatters import (
    build_giveaway_deep_link,
    format_balance_report,
    format_giveaway_share_post,
    format_usd,
    safe_edit_or_send,
)
from bot.handlers.wallet import send_wallet_connect_qr_and_link
from bot.keyboards import (
    cancel_to_home_keyboard,
    create_channels_keyboard,
    create_mode_keyboard,
    giveaway_share_post_keyboard,
    launched_giveaway_keyboard,
    prelaunch_balance_keyboard,
    priority_usernames_keyboard,
)
from bot.states import GiveawayCreateStates
from bot.validators import (
    parse_channel_input,
    parse_positive_int,
    parse_usd_amount,
    parse_usernames_smart,
)
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository

router = Router(name="giveaway_create")

# Per-admin launch lock prevents duplicate giveaways if an admin double-clicks the balance check button
_ADMIN_LAUNCH_LOCKS: dict[int, asyncio.Lock] = {}


def _get_admin_launch_lock(admin_id: int) -> asyncio.Lock:
    lock = _ADMIN_LAUNCH_LOCKS.get(admin_id)
    if lock is None:
        lock = asyncio.Lock()
        _ADMIN_LAUNCH_LOCKS[admin_id] = lock
    return lock


def _format_channels_step_text(channels: list[dict[str, Any]], check_summary: str | None = None) -> str:
    lines = [
        "📢 <b>ধাপ ২/৬ — আবশ্যক চ্যানেল ও বট অ্যাডমিন যাচাই</b>",
        "",
        "ক্লেইম করার আগে ইউজারদের যে চ্যানেলগুলোতে জয়েন করতে হবে তা পাঠান।",
        "<b>সাপোর্টেড ফরম্যাট (প্রতি লাইনে একটি বা একাধিক মেসেজে):</b>",
        "• <code>@channel_username</code>",
        "• <code>https://t.me/channel_username</code>",
        "• প্রাইভেট চ্যানেল: <code>-1001234567890 | https://t.me/+InviteLink</code>",
        "",
        "<i>প্রতিটি চ্যানেলে এই বটকে অবশ্যই Admin হিসেবে যোগ করে রাখুন!</i>",
    ]
    if channels:
        lines.append("")
        lines.append(f"<b>যোগ করা চ্যানেল ({len(channels)}টি):</b>")
        for idx, ch in enumerate(channels, start=1):
            badge = "✅ অ্যাডমিন ভেরিফায়েড" if ch.get("bot_is_admin") else "⏳ যাচাই বাকি"
            label = ch.get("title") or ch.get("username") or str(ch.get("chat_identifier"))
            lines.append(f"{idx}. <code>{escape(str(label))}</code> — {badge}")
    if check_summary:
        lines.append("")
        lines.append(check_summary)
    return "\n".join(lines)


def _format_priority_step_text(usernames: list[str], note: str | None = None) -> str:
    lines = [
        "⭐ <b>ধাপ ৩/৬ — Priority গিভঅ্যাওয়ে অনুমোদিত তালিকা</b>",
        "",
        "অনুমোদিত টেলিগ্রাম <code>@username</code> গুলো <b>যেকোনো ফরম্যাটে</b> পাঠান:",
        "• আলাদা আলাদা মেসেজে একটি একটি করে",
        "• অথবা স্পেস, কমা বা নতুন লাইনে একসাথে পেস্ট করুন (<code>@</code> সহ বা ছাড়া)",
        "",
        f"📋 <b>যোগ করা ইউজার ({len(usernames)} জন):</b>",
    ]
    if usernames:
        preview = ", ".join(f"@{escape(u)}" for u in usernames[:50])
        if len(usernames) > 50:
            preview += f" ... (+আরও {len(usernames) - 50} জন)"
        lines.append(preview)
    else:
        lines.append("<i>এখনও কোনো ইউজার যোগ করা হয়নি।</i>")

    if note:
        lines.append("")
        lines.append(note)
    return "\n".join(lines)


def _format_prelaunch_summary(data: dict[str, Any], wallet_address: str) -> str:
    mode = data["mode"]
    slots = int(data["total_slots"])
    reward = Decimal(str(data["reward_amount_usd"]))
    total_required = reward * slots
    channels = data.get("channels", [])
    mode_label = "⚡ FCFS" if mode == "FCFS" else f"⭐ Priority ({slots} জন অনুমোদিত ইউজার)"

    return (
        f"🧾 <b>ধাপ ৫/৬ — লঞ্চের আগে চূড়ান্ত সারসংক্ষেপ</b>\n\n"
        f"🏷 <b>শিরোনাম:</b> {escape(data.get('title', 'USDT গিভঅ্যাওয়ে'))}\n"
        f"⚙️ <b>মোড:</b> {mode_label}\n"
        f"📢 <b>আবশ্যক চ্যানেল:</b> {len(channels)}টি (১০০% বট অ্যাডমিন যাচাইকৃত ✅)\n"
        f"👥 <b>মোট স্লট:</b> {slots}\n"
        f"💵 <b>প্রতি ইউজার রিওয়ার্ড:</b> {format_usd(reward)}\n"
        f"💰 <b>মোট প্রয়োজনীয় USDT:</b> <b>{format_usd(total_required)}</b>\n"
        f"🏦 <b>পে-আউট ওয়ালেট:</b> <code>{escape(wallet_address)}</code>\n\n"
        f"লাইভ BSC USDT ও BNB গ্যাস ব্যালেন্স যাচাই করে লঞ্চ করতে নিচের <b>💰 পেমেন্ট ওয়ালেট ব্যালেন্স চেক করুন</b> বাটনে ট্যাপ করুন।"
    )


# ------------------------------------------------------------------
# Step 1: Strict Agent Wallet Gatekeeper
# ------------------------------------------------------------------
@router.callback_query(F.data == "gw_create:start")
async def cb_create_start(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ অ্যাডমিন অ্যাক্সেস প্রয়োজন।", show_alert=True)
        return

    await state.clear()
    await callback.answer()

    # Strict Gatekeeper: Block giveaway creation if wallet is NOT connected
    if not admin.is_wallet_connected or not admin.wallet_address or not admin.encrypted_agent_key:
        await send_wallet_connect_qr_and_link(
            callback.message,  # type: ignore[arg-type]
            bot=bot,
            admin=admin,
            settings=settings,
            repo=repo,
            bsc_service=bsc_service,
            baw_service=baw_service,
            state=state,
            header_note=(
                "⛔ <b>ধাপ ১ — আগে ওয়ালেট কানেক্ট করুন!</b>\n"
                "গিভঅ্যাওয়ে তৈরি করতে আপনার Binance Agentic Wallet কানেক্ট করা আবশ্যক।"
            ),
        )
        return

    await state.set_state(GiveawayCreateStates.waiting_channels)
    await state.update_data(channels=[], all_channels_verified=False)

    text = _format_channels_step_text([])
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
            reply_markup=create_channels_keyboard(has_channels=False, all_verified=False),
        )
    except Exception:
        await callback.message.answer(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
            reply_markup=create_channels_keyboard(has_channels=False, all_verified=False),
        )


# ------------------------------------------------------------------
# Step 2: Multi-Channel Requirement & 100% Bot Admin Verification
# ------------------------------------------------------------------
@router.message(GiveawayCreateStates.waiting_channels)
async def msg_create_add_channels(
    message: Message,
    admin: Admin | None,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return

    raw = (message.text or "").strip()
    try:
        parsed_entries = parse_channel_input(raw)
    except ValueError as exc:
        await message.answer(
            f"❌ {escape(str(exc))}",
            parse_mode="HTML",
            reply_markup=create_channels_keyboard(
                has_channels=bool((await state.get_data()).get("channels")),
                all_verified=False,
            ),
        )
        return

    if not parsed_entries:
        await message.answer("⚠️ অন্তত একটি চ্যানেল লিংক, @username অথবা প্রাইভেট চ্যানেল ID ও ইনভাইট লিংক পাঠান।")
        return

    data = await state.get_data()
    channels: list[dict[str, Any]] = list(data.get("channels", []))
    existing_keys = {str(c.get("chat_identifier")).lower() for c in channels}

    added_count = 0
    for entry in parsed_entries:
        key = str(entry.chat_identifier).lower()
        if key not in existing_keys:
            existing_keys.add(key)
            channels.append(
                {
                    "chat_identifier": entry.chat_identifier,
                    "chat_id": entry.chat_identifier if isinstance(entry.chat_identifier, int) else None,
                    "username": entry.chat_identifier if isinstance(entry.chat_identifier, str) else None,
                    "invite_link": entry.invite_link,
                    "title": None,
                    "bot_is_admin": False,
                }
            )
            added_count += 1

    await state.update_data(channels=channels, all_channels_verified=False)
    note = (
        f"➕ {added_count}টি চ্যানেল যোগ হয়েছে। যাচাই করতে <b>✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন</b> ট্যাপ করুন।"
        if added_count > 0
        else "ℹ️ এই চ্যানেল(গুলো) আগেই তালিকায় আছে। <b>✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন</b> ট্যাপ করুন।"
    )
    await message.answer(
        _format_channels_step_text(channels, check_summary=note),
        parse_mode="HTML",
        reply_markup=create_channels_keyboard(has_channels=bool(channels), all_verified=False),
    )


@router.callback_query(GiveawayCreateStates.waiting_channels, F.data == "gw_create:clear_channels")
async def cb_clear_channels(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(channels=[], all_channels_verified=False)
    await callback.answer("চ্যানেল তালিকা মুছে ফেলা হয়েছে।")
    await callback.message.edit_text(  # type: ignore[union-attr]
        _format_channels_step_text([]),
        parse_mode="HTML",
        reply_markup=create_channels_keyboard(has_channels=False, all_verified=False),
    )


@router.callback_query(GiveawayCreateStates.waiting_channels, F.data == "gw_create:check_channels")
async def cb_check_bot_admin_status(
    callback: CallbackQuery,
    bot: Bot,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    channels: list[dict[str, Any]] = list(data.get("channels", []))
    if not channels:
        await callback.answer("আগে অন্তত একটি চ্যানেল যোগ করুন।", show_alert=True)
        return

    await callback.answer("সব চ্যানেলে বটের অ্যাডমিন স্ট্যাটাস যাচাই হচ্ছে...")
    bot_id, _ = await repo.cache.get_bot_identity(bot)

    async def _verify_one(ch: dict[str, Any]) -> tuple[dict[str, Any], int | None, str | None]:
        ident = ch["chat_identifier"]
        ch_copy = dict(ch)
        try:
            chat = await bot.get_chat(ident)
            member = await bot.get_chat_member(chat.id, bot_id)
            is_admin = member.status in ("administrator", "creator")

            invite = ch_copy.get("invite_link")
            if not invite:
                if chat.username:
                    invite = f"https://t.me/{chat.username}"
                elif chat.invite_link:
                    invite = chat.invite_link
                elif is_admin:
                    try:
                        invite = await bot.export_chat_invite_link(chat.id)
                    except Exception:
                        invite = None

            ch_copy["chat_id"] = chat.id
            ch_copy["title"] = chat.title or (f"@{chat.username}" if chat.username else str(chat.id))
            ch_copy["username"] = f"@{chat.username}" if chat.username else None
            ch_copy["invite_link"] = invite
            ch_copy["bot_is_admin"] = bool(is_admin and invite)

            if not is_admin:
                return ch_copy, chat.id, f"• <code>{escape(str(ident))}</code>: বটটি এখনও এই চ্যানেলে Admin নয়।"
            if not invite:
                return (
                    ch_copy,
                    chat.id,
                    f"• <code>{escape(str(ident))}</code>: প্রাইভেট চ্যানেলের ইনভাইট লিংক নেই। "
                    f"এভাবে পাঠান: <code>{chat.id} | https://t.me/+InviteLink</code>",
                )
            return ch_copy, chat.id, None
        except Exception as exc:
            ch_copy["bot_is_admin"] = False
            return (
                ch_copy,
                None,
                f"• <code>{escape(str(ident))}</code>: চ্যানেল অ্যাক্সেস করা যায়নি ({escape(str(exc))})।",
            )

    raw_results = await asyncio.gather(*(_verify_one(ch) for ch in channels))

    verified_channels: list[dict[str, Any]] = []
    seen_chat_ids: set[int] = set()
    failures: list[str] = []

    for ch_copy, chat_id, failure in raw_results:
        if chat_id is not None:
            if chat_id in seen_chat_ids:
                # Skip duplicate channel entered under both @username and numeric -100 ID
                continue
            seen_chat_ids.add(chat_id)
        if failure:
            failures.append(failure)
        verified_channels.append(ch_copy)

    all_ok = len(verified_channels) > 0 and all(c.get("bot_is_admin") for c in verified_channels)
    await state.update_data(channels=verified_channels, all_channels_verified=all_ok)

    if all_ok:
        summary = "✅ <b>১০০% ভেরিফায়েড!</b> প্রতিটি চ্যানেলে বট অ্যাডমিন হিসেবে নিশ্চিত হয়েছে। এখন <b>➡️ মোড নির্বাচনে যান</b> ট্যাপ করুন।"
    else:
        summary = (
            "❌ <b>যাচাই ব্যর্থ হয়েছে — এগোনো যাচ্ছে না:</b>\n"
            + "\n".join(failures)
            + "\n\nতালিকার সব চ্যানেলে বটকে Admin করে আবার <b>✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন</b> ট্যাপ করুন।"
        )

    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        _format_channels_step_text(verified_channels, check_summary=summary),
        reply_markup=create_channels_keyboard(has_channels=True, all_verified=all_ok),
    )


@router.callback_query(GiveawayCreateStates.waiting_channels, F.data == "gw_create:next_mode")
async def cb_proceed_to_mode(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    channels = data.get("channels", [])
    # Strict enforcement: 100% channels must be verified
    if not channels or not data.get("all_channels_verified") or not all(c.get("bot_is_admin") for c in channels):
        await callback.answer(
            "⛔ আগে সব চ্যানেলে বটের অ্যাডমিন স্ট্যাটাস ১০০% ভেরিফাই করুন!",
            show_alert=True,
        )
        return

    await callback.answer()
    await state.set_state(GiveawayCreateStates.waiting_mode)
    await callback.message.edit_text(  # type: ignore[union-attr]
        "⚙️ <b>ধাপ ৩/৬ — গিভঅ্যাওয়ে মোড নির্বাচন করুন</b>\n\n"
        "• <b>⚡ FCFS (আগে আসলে আগে পাবেন):</b> আবশ্যক চ্যানেলে জয়েন করা যে কেউ স্লট থাকা পর্যন্ত ক্লেইম করতে পারবে।\n"
        "• <b>⭐ Priority (নির্বাচিত তালিকা):</b> শুধুমাত্র আপনার দেওয়া নির্দিষ্ট টেলিগ্রাম <code>@username</code> গুলোই ক্লেইম করতে পারবে।",
        parse_mode="HTML",
        reply_markup=create_mode_keyboard(),
    )


# ------------------------------------------------------------------
# Step 3: Mode Selection (FCFS vs Priority + Smart Username Parser)
# ------------------------------------------------------------------
@router.callback_query(GiveawayCreateStates.waiting_mode, F.data.in_({"gw_create:mode:FCFS", "gw_create:mode:PRIORITY"}))
async def cb_select_mode(callback: CallbackQuery, state: FSMContext) -> None:
    mode = callback.data.split(":")[-1]  # type: ignore[union-attr]
    await callback.answer()
    await state.update_data(mode=mode)

    if mode == "FCFS":
        await state.set_state(GiveawayCreateStates.waiting_fcfs_slots)
        await callback.message.edit_text(  # type: ignore[union-attr]
            "⚡ <b>ধাপ ৩/৬ — FCFS মোট স্লট সংখ্যা</b>\n\n"
            "মোট কতজন বিজয়ী পাবেন সেই <b>স্লট সংখ্যা</b> লিখুন (যেমন: <code>50</code>):",
            parse_mode="HTML",
            reply_markup=cancel_to_home_keyboard(),
        )
    else:
        await state.update_data(priority_usernames=[])
        await state.set_state(GiveawayCreateStates.waiting_priority_usernames)
        await callback.message.edit_text(  # type: ignore[union-attr]
            _format_priority_step_text([]),
            parse_mode="HTML",
            reply_markup=priority_usernames_keyboard(count=0),
        )


@router.message(GiveawayCreateStates.waiting_fcfs_slots)
async def msg_fcfs_slots(message: Message, state: FSMContext) -> None:
    try:
        slots = parse_positive_int(message.text or "", min_value=1, max_value=50_000)
    except ValueError as exc:
        await message.answer(
            f"❌ {escape(str(exc))}",
            parse_mode="HTML",
            reply_markup=cancel_to_home_keyboard(),
        )
        return

    await state.update_data(total_slots=slots, priority_usernames=[])
    await state.set_state(GiveawayCreateStates.waiting_reward_amount)
    await message.answer(
        f"💵 <b>ধাপ ৪/৬ — রিওয়ার্ডের পরিমাণ ($)</b>\n\n"
        f"মোড: <b>⚡ FCFS ({slots} স্লট)</b>\n"
        f"প্রতি ইউজার কত <b>USD ($)</b> পাবেন তা লিখুন (দশমিক সাপোর্টেড, যেমন: <code>0.05</code>, <code>0.25</code>, <code>1.50</code>):",
        parse_mode="HTML",
        reply_markup=cancel_to_home_keyboard(),
    )


@router.message(GiveawayCreateStates.waiting_priority_usernames)
async def msg_priority_usernames(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    current: list[str] = list(data.get("priority_usernames", []))

    parsed = parse_usernames_smart(message.text or "", existing=current)
    updated = current + parsed.valid
    await state.update_data(priority_usernames=updated)

    notes: list[str] = []
    if parsed.valid:
        notes.append(f"✅ নতুন <b>{len(parsed.valid)}</b>টি ইউজারনেম যোগ হয়েছে (ডুপ্লিকেট বাদ দেওয়া হয়েছে)।")
    else:
        notes.append("ℹ️ এই মেসেজ থেকে নতুন কোনো ইউনিক ইউজারনেম পাওয়া যায়নি।")
    if parsed.invalid:
        bad_preview = ", ".join(escape(x) for x in parsed.invalid[:10])
        notes.append(f"⚠️ {len(parsed.invalid)}টি অবৈধ এন্ট্রি বাদ দেওয়া হয়েছে: <code>{bad_preview}</code>")

    await message.answer(
        _format_priority_step_text(updated, note="\n".join(notes)),
        parse_mode="HTML",
        reply_markup=priority_usernames_keyboard(count=len(updated)),
    )


@router.callback_query(GiveawayCreateStates.waiting_priority_usernames, F.data == "gw_create:priority_clear")
async def cb_priority_clear(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(priority_usernames=[])
    await callback.answer("ইউজারনেম তালিকা মুছে ফেলা হয়েছে।")
    await callback.message.edit_text(  # type: ignore[union-attr]
        _format_priority_step_text([]),
        parse_mode="HTML",
        reply_markup=priority_usernames_keyboard(count=0),
    )


@router.callback_query(GiveawayCreateStates.waiting_priority_usernames, F.data == "gw_create:priority_done")
async def cb_priority_done(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    usernames: list[str] = list(data.get("priority_usernames", []))
    if not usernames:
        await callback.answer("আগে অন্তত একটি বৈধ @username যোগ করুন।", show_alert=True)
        return

    await callback.answer()
    await state.update_data(total_slots=len(usernames))
    await state.set_state(GiveawayCreateStates.waiting_reward_amount)
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"💵 <b>ধাপ ৪/৬ — রিওয়ার্ডের পরিমাণ ($)</b>\n\n"
        f"মোড: <b>⭐ Priority ({len(usernames)} জন অনুমোদিত ইউজার)</b>\n"
        f"প্রতি ইউজার কত <b>USD ($)</b> পাবেন তা লিখুন (দশমিক সাপোর্টেড, যেমন: <code>0.05</code>, <code>0.25</code>, <code>1.50</code>):",
        parse_mode="HTML",
        reply_markup=cancel_to_home_keyboard(),
    )


# ------------------------------------------------------------------
# Step 4: Reward Amount ($) & Auto-Calculated Total Budget
# ------------------------------------------------------------------
@router.message(GiveawayCreateStates.waiting_reward_amount)
async def msg_reward_amount(
    message: Message,
    admin: Admin | None,
    settings: Settings,
    state: FSMContext,
) -> None:
    if not admin or not admin.wallet_address:
        await state.clear()
        return

    try:
        reward = parse_usd_amount(
            message.text or "",
            min_amount=settings.min_reward_usd,
            max_amount=settings.max_reward_usd,
        )
    except ValueError as exc:
        await message.answer(
            f"❌ {escape(str(exc))}",
            parse_mode="HTML",
            reply_markup=cancel_to_home_keyboard(),
        )
        return

    data = await state.get_data()
    channels = data.get("channels", [])
    primary_ch_title = channels[0].get("title") if channels else "BEP20 USDT"
    mode_tag = "FCFS" if data.get("mode") == "FCFS" else "Priority"
    auto_title = f"{primary_ch_title} — {format_usd(reward)} {mode_tag} Giveaway"

    await state.update_data(reward_amount_usd=str(reward), title=auto_title)
    await state.set_state(GiveawayCreateStates.waiting_balance_check)

    updated_data = await state.get_data()
    await message.answer(
        _format_prelaunch_summary(updated_data, admin.wallet_address),
        parse_mode="HTML",
        reply_markup=prelaunch_balance_keyboard(),
    )


# ------------------------------------------------------------------
# Step 5 & 6: Final Pre-Launch Balance Check (USDT + BNB Gas) & Launch
# ------------------------------------------------------------------
@router.callback_query(GiveawayCreateStates.waiting_balance_check, F.data == "gw_create:check_balance")
async def cb_check_prelaunch_balance(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
) -> None:
    if not admin or not admin.is_wallet_connected or not admin.wallet_address:
        await callback.answer("⛔ ওয়ালেট কানেক্টেড নেই।", show_alert=True)
        await state.clear()
        return

    launch_lock = _get_admin_launch_lock(admin.id)
    if launch_lock.locked():
        await callback.answer("⏳ ব্যালেন্স যাচাই চলছে, অনুগ্রহ করে অপেক্ষা করুন...", show_alert=False)
        return

    async with launch_lock:
        # Re-verify FSM state inside lock in case a concurrent click already launched
        current_state = await state.get_state()
        if current_state != GiveawayCreateStates.waiting_balance_check.state:
            await callback.answer("ইতিমধ্যে সম্পন্ন হয়েছে।")
            return

        data = await state.get_data()
        slots = int(data["total_slots"])
        reward = Decimal(str(data["reward_amount_usd"]))
        total_required = reward * slots

        await callback.answer("লাইভ BSC USDT ও BNB ব্যালেন্স যাচাই হচ্ছে...")
        try:
            report = await bsc_service.check_wallet_readiness(
                wallet_address=admin.wallet_address,
                required_usdt=total_required,
                slots_count=slots,
            )
        except Exception as exc:
            await callback.message.answer(  # type: ignore[union-attr]
                f"❌ এই মুহূর্তে BSC ব্যালেন্স যাচাই করা যায়নি: <code>{escape(str(exc))}</code>\n"
                f"কিছুক্ষণ পর আবার চেষ্টা করুন।",
                parse_mode="HTML",
                reply_markup=prelaunch_balance_keyboard(),
            )
            return

        if not report.is_sufficient:
            # Block launch and show exact shortfall
            text = (
                _format_prelaunch_summary(data, admin.wallet_address)
                + "\n\n"
                + format_balance_report(report, heading="💰 লঞ্চের আগে BSC ব্যালেন্স চেক")
            )
            await safe_edit_or_send(
                callback.message,  # type: ignore[arg-type]
                text,
                reply_markup=prelaunch_balance_keyboard(),
            )
            return

        # Funds verified! Persist ACTIVE giveaway in Supabase
        clean_channels = [
            {
                "chat_id": c["chat_id"],
                "title": c.get("title") or str(c["chat_id"]),
                "username": c.get("username"),
                "invite_link": c.get("invite_link"),
            }
            for c in data.get("channels", [])
        ]

        gw = await repo.create_giveaway(
            creator_admin_id=admin.id,
            creator_telegram_id=admin.telegram_user_id or callback.from_user.id,
            title=data.get("title", f"{format_usd(reward)} USDT Giveaway"),
            mode=data["mode"],
            reward_amount_usd=reward,
            total_slots=slots,
            required_channels=clean_channels,
            priority_usernames=data.get("priority_usernames", []),
        )
        await state.clear()

        bot_username = await repo.cache.get_bot_username(bot)
        share_link = build_giveaway_deep_link(bot_username, gw.public_code)
        share_post = format_giveaway_share_post(gw, bot_username)

        await safe_edit_or_send(
            callback.message,  # type: ignore[arg-type]
            f"🚀 <b>ধাপ ৬/৬ — গিভঅ্যাওয়ে #{gw.id} এখন লাইভ!</b>\n\n"
            + format_balance_report(report, heading="✅ যাচাইকৃত BSC পে-আউট ব্যালেন্স"),
            reply_markup=launched_giveaway_keyboard(gw.id, share_link),
        )

        # Send a clean ready-to-forward giveaway post right below (inline claim button, no raw URL at bottom)
        await callback.message.answer(  # type: ignore[union-attr]
            "👇 <b>চ্যানেলে ফরওয়ার্ড করার জন্য রেডি পোস্ট:</b>",
            parse_mode="HTML",
        )
        await callback.message.answer(  # type: ignore[union-attr]
            share_post,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=giveaway_share_post_keyboard(gw, share_link),
        )
