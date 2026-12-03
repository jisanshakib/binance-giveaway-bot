"""6-Step Giveaway Creation FSM with strict wallet gatekeeper, 100% bot admin check, Smart Username Parser, and live BSC balance verification (Bottom Reply Menu)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from html import escape
from typing import Any

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from blockchain.bsc_service import BSCService
from bot.formatters import (
    format_balance_report,
    format_giveaway_share_post,
    format_usd,
)
from bot.keyboards import (
    BTN_CREATE_CHECK_CHANNELS,
    BTN_CREATE_CLEAR_CHANNELS,
    BTN_CREATE_NEXT_MODE,
    BTN_CREATE_SKIP_CHANNELS,
    BTN_MODE_FCFS,
    BTN_MODE_PRIORITY,
    BTN_PRELAUNCH_CHECK,
    BTN_PRIORITY_CLEAR,
    admin_bottom_menu_keyboard,
    create_channels_reply_keyboard,
    create_mode_reply_keyboard,
    home_only_reply_keyboard,
    normalize_menu_text,
    prelaunch_balance_reply_keyboard,
    priority_usernames_reply_keyboard,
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

# Per-admin launch lock prevents duplicate giveaways if an admin double-taps the balance check button
_ADMIN_LAUNCH_LOCKS: dict[int, asyncio.Lock] = {}


def _get_admin_launch_lock(admin_id: int) -> asyncio.Lock:
    lock = _ADMIN_LAUNCH_LOCKS.get(admin_id)
    if lock is None:
        lock = asyncio.Lock()
        _ADMIN_LAUNCH_LOCKS[admin_id] = lock
    return lock


def _format_channels_step_text(channels: list[dict[str, Any]], check_summary: str | None = None) -> str:
    lines = [
        "📢 <b>ধাপ ২/৬ — আবশ্যক চ্যানেল (ঐচ্ছিক)</b>",
        "",
        "ক্লেইম করার আগে ইউজারদের কোনো চ্যানেলে জয়েন করাতে চাইলে তা পাঠান।",
        "<b>সাপোর্টেড ফরম্যাট (প্রতি লাইনে একটি বা একাধিক মেসেজে):</b>",
        "• <code>@channel_username</code>",
        "• <code>https://t.me/channel_username</code>",
        "• প্রাইভেট চ্যানেল: <code>-1001234567890 | https://t.me/+InviteLink</code>",
        "",
        "<i>চ্যানেল যোগ করলে প্রতিটি চ্যানেলে এই বটকে Admin হিসেবে যোগ করুন।</i>",
        "<i>কোনো চ্যানেল ছাড়াই গিভঅ্যাওয়ে তৈরি করতে নিচের <b>⏭️ চ্যানেল ছাড়াই এগিয়ে যান</b> বাটনে ট্যাপ করুন।</i>",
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
    channel_line = (
        f"{len(channels)}টি (১০০% বট অ্যাডমিন যাচাইকৃত ✅)"
        if channels
        else "নেই (চ্যানেল জয়েন ছাড়াই সরাসরি ক্লেইম)"
    )

    return (
        f"🧾 <b>ধাপ ৫/৬ — লঞ্চের আগে চূড়ান্ত সারসংক্ষেপ</b>\n\n"
        f"🏷 <b>শিরোনাম:</b> {escape(data.get('title', 'USDT গিভঅ্যাওয়ে'))}\n"
        f"⚙️ <b>মোড:</b> {mode_label}\n"
        f"📢 <b>আবশ্যক চ্যানেল:</b> {channel_line}\n"
        f"👥 <b>মোট স্লট:</b> {slots}\n"
        f"💵 <b>প্রতি ইউজার রিওয়ার্ড:</b> {format_usd(reward)}\n"
        f"💰 <b>মোট প্রয়োজনীয় USDT:</b> <b>{format_usd(total_required)}</b>\n"
        f"🏦 <b>পে-আউট ওয়ালেট:</b> <code>{escape(wallet_address)}</code>\n\n"
        f"লাইভ BSC USDT ও BNB গ্যাস ব্যালেন্স যাচাই করে লঞ্চ করতে নিচের <b>💰 ওয়ালেট ব্যালেন্স চেক ও লঞ্চ করুন</b> বাটনে ট্যাপ করুন।"
    )


# ------------------------------------------------------------------
# Step 2: Multi-Channel Requirement & 100% Bot Admin Verification
# (Button handlers registered BEFORE generic channel-input handler)
# ------------------------------------------------------------------
@router.message(
    GiveawayCreateStates.waiting_channels,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CREATE_CLEAR_CHANNELS)),
)
async def msg_clear_channels(message: Message, state: FSMContext) -> None:
    await state.update_data(channels=[], all_channels_verified=False)
    await message.answer(
        _format_channels_step_text([], check_summary="🗑 চ্যানেল তালিকা মুছে ফেলা হয়েছে।"),
        parse_mode="HTML",
        reply_markup=create_channels_reply_keyboard(has_channels=False, all_verified=False),
    )


@router.message(
    GiveawayCreateStates.waiting_channels,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CREATE_CHECK_CHANNELS)),
)
async def msg_check_bot_admin_status(
    message: Message,
    bot: Bot,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    channels: list[dict[str, Any]] = list(data.get("channels", []))
    if not channels:
        await message.answer(
            "⚠️ আগে অন্তত একটি চ্যানেল যোগ করুন।",
            reply_markup=create_channels_reply_keyboard(has_channels=False, all_verified=False),
        )
        return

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
                continue
            seen_chat_ids.add(chat_id)
        if failure:
            failures.append(failure)
        verified_channels.append(ch_copy)

    all_ok = len(verified_channels) > 0 and all(c.get("bot_is_admin") for c in verified_channels)
    await state.update_data(channels=verified_channels, all_channels_verified=all_ok)

    if all_ok:
        summary = "✅ <b>১০০% ভেরিফায়েড!</b> প্রতিটি চ্যানেলে বট অ্যাডমিন হিসেবে নিশ্চিত হয়েছে। এখন নিচের <b>➡️ পরবর্তী ধাপে যান (মোড নির্বাচন)</b> ট্যাপ করুন।"
    else:
        summary = (
            "❌ <b>যাচাই ব্যর্থ হয়েছে — এগোনো যাচ্ছে না:</b>\n"
            + "\n".join(failures)
            + "\n\nতালিকার সব চ্যানেলে বটকে Admin করে আবার <b>✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন</b> ট্যাপ করুন।"
        )

    await message.answer(
        _format_channels_step_text(verified_channels, check_summary=summary),
        parse_mode="HTML",
        reply_markup=create_channels_reply_keyboard(has_channels=True, all_verified=all_ok),
    )


@router.message(
    GiveawayCreateStates.waiting_channels,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CREATE_SKIP_CHANNELS)),
)
async def msg_skip_channels(message: Message, state: FSMContext) -> None:
    """Skip required channels completely (required_channels = []) and proceed to Mode Selection."""
    await state.update_data(channels=[], all_channels_verified=True)
    await state.set_state(GiveawayCreateStates.waiting_mode)
    await message.answer(
        "⏭️ <b>কোনো চ্যানেল ছাড়াই এগিয়ে যাওয়া হয়েছে।</b>\n\n"
        "⚙️ <b>ধাপ ৩/৬ — গিভঅ্যাওয়ে মোড নির্বাচন করুন</b>\n\n"
        "• <b>⚡ FCFS (আগে আসলে আগে পাবেন):</b> স্লট থাকা পর্যন্ত যে কেউ সরাসরি ক্লেইম করতে পারবে।\n"
        "• <b>⭐ Priority (নির্বাচিত তালিকা):</b> শুধুমাত্র আপনার দেওয়া নির্দিষ্ট টেলিগ্রাম <code>@username</code> গুলোই ক্লেইম করতে পারবে।",
        parse_mode="HTML",
        reply_markup=create_mode_reply_keyboard(),
    )


@router.message(
    GiveawayCreateStates.waiting_channels,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CREATE_NEXT_MODE)),
)
async def msg_proceed_to_mode(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    channels = data.get("channels", [])
    if channels and (not data.get("all_channels_verified") or not all(c.get("bot_is_admin") for c in channels)):
        await message.answer(
            "⛔ আগে সব চ্যানেলে বটের অ্যাডমিন স্ট্যাটাস ১০০% ভেরিফাই করুন অথবা <b>⏭️ চ্যানেল ছাড়াই এগিয়ে যান</b> ট্যাপ করুন!",
            parse_mode="HTML",
            reply_markup=create_channels_reply_keyboard(has_channels=bool(channels), all_verified=False),
        )
        return

    await state.set_state(GiveawayCreateStates.waiting_mode)
    await message.answer(
        "⚙️ <b>ধাপ ৩/৬ — গিভঅ্যাওয়ে মোড নির্বাচন করুন</b>\n\n"
        "• <b>⚡ FCFS (আগে আসলে আগে পাবেন):</b> স্লট থাকা পর্যন্ত যে কেউ (আবশ্যক চ্যানেল থাকলে জয়েন করে) ক্লেইম করতে পারবে।\n"
        "• <b>⭐ Priority (নির্বাচিত তালিকা):</b> শুধুমাত্র আপনার দেওয়া নির্দিষ্ট টেলিগ্রাম <code>@username</code> গুলোই ক্লেইম করতে পারবে।",
        parse_mode="HTML",
        reply_markup=create_mode_reply_keyboard(),
    )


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
            reply_markup=create_channels_reply_keyboard(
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
        f"➕ {added_count}টি চ্যানেল যোগ হয়েছে। যাচাই করতে নিচের <b>✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন</b> ট্যাপ করুন।"
        if added_count > 0
        else "ℹ️ এই চ্যানেল(গুলো) আগেই তালিকায় আছে। <b>✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন</b> ট্যাপ করুন।"
    )
    await message.answer(
        _format_channels_step_text(channels, check_summary=note),
        parse_mode="HTML",
        reply_markup=create_channels_reply_keyboard(has_channels=bool(channels), all_verified=False),
    )


# ------------------------------------------------------------------
# Step 3: Mode Selection (FCFS vs Priority + Smart Username Parser)
# ------------------------------------------------------------------
@router.message(GiveawayCreateStates.waiting_mode)
async def msg_select_mode(message: Message, state: FSMContext) -> None:
    norm = normalize_menu_text(message.text)
    if norm in {normalize_menu_text(BTN_MODE_FCFS), "fcfs"}:
        await state.update_data(mode="FCFS")
        await state.set_state(GiveawayCreateStates.waiting_fcfs_slots)
        await message.answer(
            "⚡ <b>ধাপ ৩/৬ — FCFS মোট স্লট সংখ্যা</b>\n\n"
            "মোট কতজন বিজয়ী পাবেন সেই <b>স্লট সংখ্যা</b> লিখুন (যেমন: <code>50</code>):",
            parse_mode="HTML",
            reply_markup=home_only_reply_keyboard(placeholder="মোট স্লট সংখ্যা লিখুন..."),
        )
    elif norm in {normalize_menu_text(BTN_MODE_PRIORITY), "priority"}:
        await state.update_data(mode="PRIORITY", priority_usernames=[])
        await state.set_state(GiveawayCreateStates.waiting_priority_usernames)
        await message.answer(
            _format_priority_step_text([]),
            parse_mode="HTML",
            reply_markup=priority_usernames_reply_keyboard(count=0),
        )
    else:
        await message.answer(
            "⚠️ নিচের মেনু থেকে <b>⚡ FCFS</b> অথবা <b>⭐ Priority</b> নির্বাচন করুন।",
            parse_mode="HTML",
            reply_markup=create_mode_reply_keyboard(),
        )


@router.message(GiveawayCreateStates.waiting_fcfs_slots)
async def msg_fcfs_slots(message: Message, state: FSMContext) -> None:
    try:
        slots = parse_positive_int(message.text or "", min_value=1, max_value=50_000)
    except ValueError as exc:
        await message.answer(
            f"❌ {escape(str(exc))}",
            parse_mode="HTML",
            reply_markup=home_only_reply_keyboard(placeholder="মোট স্লট সংখ্যা লিখুন..."),
        )
        return

    await state.update_data(total_slots=slots, priority_usernames=[])
    await state.set_state(GiveawayCreateStates.waiting_reward_amount)
    await message.answer(
        f"💵 <b>ধাপ ৪/৬ — রিওয়ার্ডের পরিমাণ ($)</b>\n\n"
        f"মোড: <b>⚡ FCFS ({slots} স্লট)</b>\n"
        f"প্রতি ইউজার কত <b>USD ($)</b> পাবেন তা লিখুন (দশমিক সাপোর্টেড, যেমন: <code>0.05</code>, <code>0.25</code>, <code>1.50</code>):",
        parse_mode="HTML",
        reply_markup=home_only_reply_keyboard(placeholder="USD পরিমাণ লিখুন (যেমন 0.25)..."),
    )


@router.message(
    GiveawayCreateStates.waiting_priority_usernames,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_PRIORITY_CLEAR)),
)
async def msg_priority_clear(message: Message, state: FSMContext) -> None:
    await state.update_data(priority_usernames=[])
    await message.answer(
        _format_priority_step_text([], note="🗑 ইউজারনেম তালিকা মুছে ফেলা হয়েছে।"),
        parse_mode="HTML",
        reply_markup=priority_usernames_reply_keyboard(count=0),
    )


@router.message(
    GiveawayCreateStates.waiting_priority_usernames,
    F.text.func(lambda t: (t or "").strip().startswith("✅ সম্পন্ন ও এগিয়ে যান")),
)
async def msg_priority_done(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    usernames: list[str] = list(data.get("priority_usernames", []))
    if not usernames:
        await message.answer(
            "⚠️ আগে অন্তত একটি বৈধ @username যোগ করুন।",
            reply_markup=priority_usernames_reply_keyboard(count=0),
        )
        return

    await state.update_data(total_slots=len(usernames))
    await state.set_state(GiveawayCreateStates.waiting_reward_amount)
    await message.answer(
        f"💵 <b>ধাপ ৪/৬ — রিওয়ার্ডের পরিমাণ ($)</b>\n\n"
        f"মোড: <b>⭐ Priority ({len(usernames)} জন অনুমোদিত ইউজার)</b>\n"
        f"প্রতি ইউজার কত <b>USD ($)</b> পাবেন তা লিখুন (দশমিক সাপোর্টেড, যেমন: <code>0.05</code>, <code>0.25</code>, <code>1.50</code>):",
        parse_mode="HTML",
        reply_markup=home_only_reply_keyboard(placeholder="USD পরিমাণ লিখুন (যেমন 0.25)..."),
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
        reply_markup=priority_usernames_reply_keyboard(count=len(updated)),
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
            reply_markup=home_only_reply_keyboard(placeholder="USD পরিমাণ লিখুন..."),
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
        reply_markup=prelaunch_balance_reply_keyboard(),
    )


# ------------------------------------------------------------------
# Step 5 & 6: Final Pre-Launch Balance Check (USDT + BNB Gas) & Launch
# ------------------------------------------------------------------
@router.message(
    GiveawayCreateStates.waiting_balance_check,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_PRELAUNCH_CHECK)),
)
async def msg_check_prelaunch_balance(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
) -> None:
    if not admin or not admin.is_wallet_connected or not admin.wallet_address:
        await state.clear()
        await message.answer(
            "⛔ ওয়ালেট কানেক্টেড নেই।",
            reply_markup=admin_bottom_menu_keyboard(
                is_owner=bool(admin and admin.role == "OWNER"),
                is_wallet_connected=False,
            ),
        )
        return

    launch_lock = _get_admin_launch_lock(admin.id)
    if launch_lock.locked():
        await message.answer("⏳ ব্যালেন্স যাচাই চলছে, অনুগ্রহ করে অপেক্ষা করুন...")
        return

    async with launch_lock:
        current_state = await state.get_state()
        if current_state != GiveawayCreateStates.waiting_balance_check.state:
            return

        data = await state.get_data()
        slots = int(data["total_slots"])
        reward = Decimal(str(data["reward_amount_usd"]))
        total_required = reward * slots

        try:
            report = await bsc_service.check_wallet_readiness(
                wallet_address=admin.wallet_address,
                required_usdt=total_required,
                slots_count=slots,
            )
        except Exception as exc:
            await message.answer(
                f"❌ এই মুহূর্তে BSC ব্যালেন্স যাচাই করা যায়নি: <code>{escape(str(exc))}</code>\n"
                f"কিছুক্ষণ পর আবার চেষ্টা করুন।",
                parse_mode="HTML",
                reply_markup=prelaunch_balance_reply_keyboard(),
            )
            return

        if not report.is_sufficient:
            text = (
                _format_prelaunch_summary(data, admin.wallet_address)
                + "\n\n"
                + format_balance_report(report, heading="💰 লঞ্চের আগে BSC ব্যালেন্স চেক")
            )
            await message.answer(
                text,
                parse_mode="HTML",
                reply_markup=prelaunch_balance_reply_keyboard(),
            )
            return

        clean_channels = [
            {
                "chat_id": c["chat_id"],
                "title": c.get("title") or str(c["chat_id"]),
                "username": c.get("username"),
                "invite_link": c.get("invite_link"),
            }
            for c in data.get("channels", [])
        ]

        creator_tg = admin.telegram_user_id or (message.from_user.id if message.from_user else 0)
        gw = await repo.create_giveaway(
            creator_admin_id=admin.id,
            creator_telegram_id=creator_tg,
            title=data.get("title", f"{format_usd(reward)} USDT Giveaway"),
            mode=data["mode"],
            reward_amount_usd=reward,
            total_slots=slots,
            required_channels=clean_channels,
            priority_usernames=data.get("priority_usernames", []),
        )
        await state.clear()

        bot_username = await repo.cache.get_bot_username(bot)
        share_post = format_giveaway_share_post(gw, bot_username)
        bottom_kb = admin_bottom_menu_keyboard(
            is_owner=(admin.role == "OWNER"),
            is_wallet_connected=admin.is_wallet_connected,
        )

        await message.answer(
            f"🚀 <b>ধাপ ৬/৬ — গিভঅ্যাওয়ে #{gw.id} এখন লাইভ!</b>\n\n"
            + format_balance_report(report, heading="✅ যাচাইকৃত BSC পে-আউট ব্যালেন্স"),
            parse_mode="HTML",
            reply_markup=bottom_kb,
        )

        # Clean ready-to-forward giveaway post right below (zero inline buttons, no raw URL at bottom)
        await message.answer(
            "👇 <b>চ্যানেলে ফরওয়ার্ড করার জন্য রেডি পোস্ট:</b>",
            parse_mode="HTML",
        )
        await message.answer(
            share_post,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
