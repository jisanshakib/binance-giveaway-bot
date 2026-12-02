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
    launched_giveaway_keyboard,
    prelaunch_balance_keyboard,
    priority_usernames_keyboard,
)
from bot.states import GiveawayCreateStates
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository
from bot.validators import (
    parse_channel_input,
    parse_positive_int,
    parse_usd_amount,
    parse_usernames_smart,
)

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
        "📢 <b>Step 2 of 6 — Required Channels &amp; Bot Admin Check</b>",
        "",
        "Send one or multiple Telegram channels users must join before claiming.",
        "<b>Accepted formats (one per line or multiple messages):</b>",
        "• <code>@channel_username</code>",
        "• <code>https://t.me/channel_username</code>",
        "• Private channel: <code>-1001234567890 | https://t.me/+InviteLink</code>",
        "",
        "<i>Make sure this bot is added as an Administrator in every channel!</i>",
    ]
    if channels:
        lines.append("")
        lines.append(f"<b>Added Channels ({len(channels)}):</b>")
        for idx, ch in enumerate(channels, start=1):
            badge = "✅ Admin Verified" if ch.get("bot_is_admin") else "⏳ Pending Check"
            label = ch.get("title") or ch.get("username") or str(ch.get("chat_identifier"))
            lines.append(f"{idx}. <code>{escape(str(label))}</code> — {badge}")
    if check_summary:
        lines.append("")
        lines.append(check_summary)
    return "\n".join(lines)


def _format_priority_step_text(usernames: list[str], note: str | None = None) -> str:
    lines = [
        "⭐ <b>Step 3 of 6 — Priority Giveaway Allowlist</b>",
        "",
        "Send allowed Telegram usernames in <b>ANY format</b>:",
        "• One-by-one across multiple messages",
        "• Or paste all at once separated by spaces, commas, or newlines (with or without <code>@</code>)",
        "",
        f"📋 <b>Eligible Users Added ({len(usernames)}):</b>",
    ]
    if usernames:
        preview = ", ".join(f"@{escape(u)}" for u in usernames[:50])
        if len(usernames) > 50:
            preview += f" ... (+{len(usernames) - 50} more)"
        lines.append(preview)
    else:
        lines.append("<i>None added yet.</i>")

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
    mode_label = "⚡ FCFS" if mode == "FCFS" else f"⭐ Priority ({slots} allowlisted users)"

    return (
        f"🧾 <b>Step 5 of 6 — Final Pre-Launch Summary</b>\n\n"
        f"🏷 <b>Title:</b> {escape(data.get('title', 'USDT Giveaway'))}\n"
        f"⚙️ <b>Mode:</b> {mode_label}\n"
        f"📢 <b>Required Channels:</b> {len(channels)} (100% Bot Admin Verified ✅)\n"
        f"👥 <b>Total Slots:</b> {slots}\n"
        f"💵 <b>Reward Per User:</b> {format_usd(reward)}\n"
        f"💰 <b>Total Required USDT:</b> <b>{format_usd(total_required)}</b>\n"
        f"🏦 <b>Payout Wallet:</b> <code>{escape(wallet_address)}</code>\n\n"
        f"Tap <b>💰 Check Payment Wallet Balance</b> below to verify live BSC USDT &amp; BNB gas balances and launch."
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
        await callback.answer("⛔ Admin access required.", show_alert=True)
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
            header_note=(
                "⛔ <b>Step 1 — Agent Wallet Required!</b>\n"
                "You must connect your Binance Agentic Wallet before creating a giveaway."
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
        await message.answer("⚠️ Please send at least one channel link, @username, or private channel ID + invite link.")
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
        f"➕ Added {added_count} channel(s). Tap <b>✅ Check Bot Admin Status</b> to verify."
        if added_count > 0
        else "ℹ️ Channel(s) already in your list. Tap <b>✅ Check Bot Admin Status</b>."
    )
    await message.answer(
        _format_channels_step_text(channels, check_summary=note),
        parse_mode="HTML",
        reply_markup=create_channels_keyboard(has_channels=bool(channels), all_verified=False),
    )


@router.callback_query(GiveawayCreateStates.waiting_channels, F.data == "gw_create:clear_channels")
async def cb_clear_channels(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(channels=[], all_channels_verified=False)
    await callback.answer("Channels cleared.")
    await callback.message.edit_text(  # type: ignore[union-attr]
        _format_channels_step_text([]),
        parse_mode="HTML",
        reply_markup=create_channels_keyboard(has_channels=False, all_verified=False),
    )


@router.callback_query(GiveawayCreateStates.waiting_channels, F.data == "gw_create:check_channels")
async def cb_check_bot_admin_status(
    callback: CallbackQuery,
    bot: Bot,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    channels: list[dict[str, Any]] = list(data.get("channels", []))
    if not channels:
        await callback.answer("Add at least one channel first.", show_alert=True)
        return

    await callback.answer("Checking bot admin status across all channels...")
    me = await bot.get_me()

    verified_channels: list[dict[str, Any]] = []
    seen_chat_ids: set[int] = set()
    failures: list[str] = []

    for ch in channels:
        ident = ch["chat_identifier"]
        ch_copy = dict(ch)
        try:
            chat = await bot.get_chat(ident)
            if chat.id in seen_chat_ids:
                # Skip duplicate channel entered under both @username and numeric -100 ID
                continue
            seen_chat_ids.add(chat.id)
            member = await bot.get_chat_member(chat.id, me.id)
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
                failures.append(f"• <code>{escape(str(ident))}</code>: Bot is NOT an Administrator yet.")
            elif not invite:
                failures.append(
                    f"• <code>{escape(str(ident))}</code>: Missing invite link for private channel. "
                    f"Send <code>{chat.id} | https://t.me/+InviteLink</code>."
                )
        except Exception as exc:
            ch_copy["bot_is_admin"] = False
            failures.append(f"• <code>{escape(str(ident))}</code>: Cannot access channel ({escape(str(exc))}).")

        verified_channels.append(ch_copy)

    all_ok = len(verified_channels) > 0 and all(c.get("bot_is_admin") for c in verified_channels)
    await state.update_data(channels=verified_channels, all_channels_verified=all_ok)

    if all_ok:
        summary = "✅ <b>100% Verified!</b> Bot is confirmed as Admin in every channel. Tap <b>➡️ Continue to Mode Selection</b>."
    else:
        summary = (
            "❌ <b>Verification Failed — Cannot Proceed:</b>\n"
            + "\n".join(failures)
            + "\n\nAdd the bot as an Admin in ALL listed channels, then tap <b>✅ Check Bot Admin Status</b> again."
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
            "⛔ Bot must be verified as Admin in 100% of added channels first!",
            show_alert=True,
        )
        return

    await callback.answer()
    await state.set_state(GiveawayCreateStates.waiting_mode)
    await callback.message.edit_text(  # type: ignore[union-attr]
        "⚙️ <b>Step 3 of 6 — Select Giveaway Mode</b>\n\n"
        "• <b>⚡ FCFS (First Come First Serve):</b> Open to everyone who joins the required channels until all slots fill.\n"
        "• <b>⭐ Priority:</b> Restricted strictly to your allowlisted Telegram <code>@usernames</code>.",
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
            "⚡ <b>Step 3 of 6 — FCFS Total Slots</b>\n\n"
            "Enter the <b>Total Slots</b> (number of winners, e.g., <code>50</code>):",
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
        f"💵 <b>Step 4 of 6 — Reward Amount ($)</b>\n\n"
        f"Mode: <b>⚡ FCFS ({slots} Slots)</b>\n"
        f"Enter the per-user reward amount in <b>USD ($)</b> (decimals supported, e.g., <code>0.05</code>, <code>0.25</code>, <code>1.50</code>):",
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
        notes.append(f"✅ Added <b>{len(parsed.valid)}</b> new username(s) (auto-normalized &amp; deduplicated).")
    else:
        notes.append("ℹ️ No new unique usernames added from that message.")
    if parsed.invalid:
        bad_preview = ", ".join(escape(x) for x in parsed.invalid[:10])
        notes.append(f"⚠️ Skipped {len(parsed.invalid)} invalid token(s): <code>{bad_preview}</code>")

    await message.answer(
        _format_priority_step_text(updated, note="\n".join(notes)),
        parse_mode="HTML",
        reply_markup=priority_usernames_keyboard(count=len(updated)),
    )


@router.callback_query(GiveawayCreateStates.waiting_priority_usernames, F.data == "gw_create:priority_clear")
async def cb_priority_clear(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(priority_usernames=[])
    await callback.answer("Username list cleared.")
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
        await callback.answer("Add at least one valid @username first.", show_alert=True)
        return

    await callback.answer()
    await state.update_data(total_slots=len(usernames))
    await state.set_state(GiveawayCreateStates.waiting_reward_amount)
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"💵 <b>Step 4 of 6 — Reward Amount ($)</b>\n\n"
        f"Mode: <b>⭐ Priority ({len(usernames)} Eligible Users)</b>\n"
        f"Enter the per-user reward amount in <b>USD ($)</b> (decimals supported, e.g., <code>0.05</code>, <code>0.25</code>, <code>1.50</code>):",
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
        await callback.answer("⛔ Agent Wallet is not connected.", show_alert=True)
        await state.clear()
        return

    launch_lock = _get_admin_launch_lock(admin.id)
    if launch_lock.locked():
        await callback.answer("⏳ Balance check already in progress...", show_alert=False)
        return

    async with launch_lock:
        # Re-verify FSM state inside lock in case a concurrent click already launched
        current_state = await state.get_state()
        if current_state != GiveawayCreateStates.waiting_balance_check.state:
            await callback.answer("Already processed.")
            return

        data = await state.get_data()
        slots = int(data["total_slots"])
        reward = Decimal(str(data["reward_amount_usd"]))
        total_required = reward * slots

        await callback.answer("Verifying live BSC Mainnet USDT & BNB balances...")
        try:
            report = await bsc_service.check_wallet_readiness(
                wallet_address=admin.wallet_address,
                required_usdt=total_required,
                slots_count=slots,
            )
        except Exception as exc:
            await callback.message.answer(  # type: ignore[union-attr]
                f"❌ Unable to verify BSC balance right now: <code>{escape(str(exc))}</code>\n"
                f"Please retry in a moment.",
                parse_mode="HTML",
                reply_markup=prelaunch_balance_keyboard(),
            )
            return

        if not report.is_sufficient:
            # Block launch and show exact shortfall
            text = (
                _format_prelaunch_summary(data, admin.wallet_address)
                + "\n\n"
                + format_balance_report(report, heading="💰 Pre-Launch BSC Balance Check")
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

        me = await bot.get_me()
        bot_username = me.username or ""
        share_link = build_giveaway_deep_link(bot_username, gw.public_code)
        share_post = format_giveaway_share_post(gw, bot_username)

        await safe_edit_or_send(
            callback.message,  # type: ignore[arg-type]
            f"🚀 <b>Step 6 of 6 — Giveaway #{gw.id} is NOW LIVE!</b>\n\n"
            + format_balance_report(report, heading="✅ Verified BSC Payout Balance")
            + f"\n\n🔗 <b>Direct Giveaway Link:</b>\n<code>{escape(share_link)}</code>",
            reply_markup=launched_giveaway_keyboard(gw.id, share_link),
        )

        # Send a clean ready-to-forward giveaway post right below
        await callback.message.answer(  # type: ignore[union-attr]
            "👇 <b>Ready-to-Forward Channel Announcement Post:</b>",
            parse_mode="HTML",
        )
        await callback.message.answer(  # type: ignore[union-attr]
            share_post,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
