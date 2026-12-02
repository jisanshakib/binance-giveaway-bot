"""Live Giveaway Control: Analytics, Dynamic Scaling (+Slots / +Usernames with Recheck), Pause/Resume, and Early Delete Settlement Report."""

from __future__ import annotations

from decimal import Decimal
from html import escape

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from blockchain.bsc_service import BSCService
from bot.formatters import (
    format_balance_report,
    format_giveaway_control_card,
    format_giveaway_share_post,
    format_usd,
    format_winner_report_chunks,
    safe_edit_or_send,
)
from bot.keyboards import (
    add_priority_usernames_keyboard,
    cancel_to_home_keyboard,
    delete_confirm_keyboard,
    giveaway_control_keyboard,
    giveaway_list_keyboard,
    recheck_add_slots_keyboard,
    recheck_add_usernames_keyboard,
)
from bot.states import GiveawayEditStates
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository
from bot.validators import parse_positive_int, parse_usernames_smart

router = Router(name="giveaway_control")


async def _render_giveaway_control(
    target_message: Message,
    *,
    giveaway_id: int,
    admin: Admin,
    bot: Bot,
    repo: GiveawayRepository,
    edit: bool = True,
    use_cache: bool = True,
) -> None:
    analytics = await repo.get_giveaway_analytics(giveaway_id, use_cache=use_cache)
    if not analytics or analytics.giveaway.creator_admin_id != admin.id:
        await target_message.answer("⚠️ Giveaway not found or you do not own it.")
        return

    bot_username = await repo.cache.get_bot_username(bot)
    text = format_giveaway_control_card(analytics, bot_username)
    kb = giveaway_control_keyboard(analytics.giveaway)
    if edit:
        await safe_edit_or_send(target_message, text, reply_markup=kb, disable_web_page_preview=True)
        return
    await target_message.answer(text, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)


@router.callback_query(F.data.in_({"gw_ctrl:list:active", "gw_ctrl:list:all"}))
async def cb_list_giveaways(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    await state.clear()
    await callback.answer()
    include_finished = callback.data.endswith(":all")  # type: ignore[union-attr]
    giveaways = await repo.list_admin_giveaways(admin.id, include_finished=include_finished)

    heading = "📊 <b>Giveaway Control — All Campaigns</b>" if include_finished else "📊 <b>Giveaway Control — Active &amp; Paused</b>"
    if not giveaways:
        text = f"{heading}\n\n<i>No giveaways found. Tap ➕ Create Giveaway from the Admin Menu to launch one.</i>"
    else:
        text = f"{heading}\n\nSelect a giveaway below to view live analytics, add slots/usernames, pause/resume, or delete:"

    kb = giveaway_list_keyboard(giveaways, include_finished=include_finished)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)  # type: ignore[union-attr]
    except Exception:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=kb)  # type: ignore[union-attr]


@router.callback_query(F.data.startswith("gw_ctrl:view:"))
@router.callback_query(F.data.startswith("gw_ctrl:refresh:"))
async def cb_view_giveaway(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    await state.clear()
    raw_cb = callback.data or ""
    force_refresh = raw_cb.startswith("gw_ctrl:refresh:")
    gw_id = int(raw_cb.split(":")[-1])
    await callback.answer("Refreshed!" if force_refresh else None)
    await _render_giveaway_control(
        callback.message,  # type: ignore[arg-type]
        giveaway_id=gw_id,
        admin=admin,
        bot=bot,
        repo=repo,
        edit=True,
        use_cache=not force_refresh,
    )


@router.callback_query(F.data.startswith("gw_ctrl:share:"))
async def cb_share_post(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id:
        await callback.answer("Giveaway not found.", show_alert=True)
        return

    await callback.answer("Shareable post sent below!")
    bot_username = await repo.cache.get_bot_username(bot)
    await callback.message.answer(  # type: ignore[union-attr]
        format_giveaway_share_post(gw, bot_username),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


# ------------------------------------------------------------------
# Instant Pause / Resume
# ------------------------------------------------------------------
@router.callback_query(F.data.startswith("gw_ctrl:toggle:"))
async def cb_toggle_pause(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    updated = await repo.toggle_giveaway_pause(gw_id, admin.id)
    if not updated:
        await callback.answer("⚠️ Giveaway cannot be paused/resumed in its current state.", show_alert=True)
        return

    status_msg = "⏸ Giveaway PAUSED immediately." if updated.status == "PAUSED" else "▶️ Giveaway RESUMED!"
    await callback.answer(status_msg, show_alert=False)
    await _render_giveaway_control(
        callback.message,  # type: ignore[arg-type]
        giveaway_id=gw_id,
        admin=admin,
        bot=bot,
        repo=repo,
        edit=True,
    )


# ------------------------------------------------------------------
# Dynamic Scaling: FCFS -> [➕ Add More Slots] + Balance Check & Recheck
# ------------------------------------------------------------------
@router.callback_query(F.data.startswith("gw_ctrl:add_slots:"))
async def cb_add_slots_prompt(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id or gw.mode != "FCFS" or gw.status not in ("ACTIVE", "PAUSED"):
        await callback.answer("Unable to add slots to this giveaway.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(GiveawayEditStates.waiting_extra_slots)
    await state.update_data(edit_gw_id=gw_id)
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"➕ <b>Add More Slots — Giveaway #{gw.id}</b>\n\n"
        f"Current Slots: <b>{gw.total_slots}</b> (Claimed: {gw.claimed_slots} | Remaining: {gw.remaining_slots})\n"
        f"Reward Per Slot: <b>{format_usd(gw.reward_amount_usd)}</b>\n\n"
        f"Enter how many <b>extra slots</b> to add (e.g., <code>20</code>):",
        parse_mode="HTML",
        reply_markup=cancel_to_home_keyboard(),
    )


async def _verify_and_apply_extra_slots(
    *,
    target_message: Message,
    bot: Bot,
    admin: Admin,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
    gw_id: int,
    extra_slots: int,
    edit_message: bool = False,
) -> None:
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id or gw.status not in ("ACTIVE", "PAUSED"):
        await state.clear()
        await target_message.answer("⚠️ Giveaway is no longer active/paused.")
        return

    if not admin.is_wallet_connected or not admin.wallet_address:
        await state.clear()
        await target_message.answer("⛔ Your Agent Wallet is disconnected. Please reconnect first.")
        return

    reward = Decimal(gw.reward_amount_usd)
    additional_usdt = reward * extra_slots
    total_future_remaining_slots = gw.remaining_slots + extra_slots
    total_needed_usdt = reward * total_future_remaining_slots

    # Save recheck state BEFORE RPC call so [Recheck & Add Slots] works even if BSC RPC transiently errors
    await state.set_state(GiveawayEditStates.waiting_recheck_slots)
    await state.update_data(edit_gw_id=gw_id, extra_slots=extra_slots)

    try:
        report = await bsc_service.check_wallet_readiness(
            wallet_address=admin.wallet_address,
            required_usdt=total_needed_usdt,
            slots_count=total_future_remaining_slots,
        )
    except Exception as exc:
        await target_message.answer(
            f"❌ Error checking BSC balance: <code>{escape(str(exc))}</code>\n"
            f"Tap <b>🔄 Recheck &amp; Add Slots</b> to retry.",
            parse_mode="HTML",
            reply_markup=recheck_add_slots_keyboard(gw_id),
        )
        return

    if not report.is_sufficient:
        msg = (
            f"➕ <b>Adding +{extra_slots} Slots</b> requires <b>{format_usd(additional_usdt)}</b> additional USDT "
            f"(Total remaining coverage: <b>{format_usd(total_needed_usdt)}</b> for {total_future_remaining_slots} unclaimed slots).\n\n"
            + format_balance_report(report, heading="💰 Scaling Balance Check")
            + "\n\nDeposit the required amount and tap <b>🔄 Recheck &amp; Add Slots</b>."
        )
        if edit_message:
            await safe_edit_or_send(target_message, msg, reply_markup=recheck_add_slots_keyboard(gw_id))
            return
        await target_message.answer(msg, parse_mode="HTML", reply_markup=recheck_add_slots_keyboard(gw_id))
        return

    updated = await repo.add_fcfs_slots(gw_id, admin.id, extra_slots)
    await state.clear()
    if not updated:
        await target_message.answer("⚠️ Could not add slots (giveaway may have completed or been deleted).")
        return

    await target_message.answer(
        f"✅ <b>+{extra_slots} Slots Added to Giveaway #{gw_id}!</b>\n"
        f"New Total Slots: <b>{updated.total_slots}</b> (Remaining: <b>{updated.remaining_slots}</b>)",
        parse_mode="HTML",
    )
    await _render_giveaway_control(
        target_message,
        giveaway_id=gw_id,
        admin=admin,
        bot=bot,
        repo=repo,
        edit=False,
    )


@router.message(GiveawayEditStates.waiting_extra_slots)
async def msg_extra_slots(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    try:
        extra_slots = parse_positive_int(message.text or "", min_value=1, max_value=50_000)
    except ValueError as exc:
        await message.answer(f"❌ {escape(str(exc))}", parse_mode="HTML")
        return

    data = await state.get_data()
    gw_id = int(data["edit_gw_id"])
    await _verify_and_apply_extra_slots(
        target_message=message,
        bot=bot,
        admin=admin,
        repo=repo,
        bsc_service=bsc_service,
        state=state,
        gw_id=gw_id,
        extra_slots=extra_slots,
        edit_message=False,
    )


@router.callback_query(GiveawayEditStates.waiting_recheck_slots, F.data.startswith("gw_ctrl:recheck_slots:"))
async def cb_recheck_slots(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return
    data = await state.get_data()
    gw_id = int(data.get("edit_gw_id") or callback.data.split(":")[-1])  # type: ignore[union-attr]
    extra_slots = int(data.get("extra_slots") or 0)
    if extra_slots <= 0:
        await callback.answer("Session expired. Please start Add More Slots again.", show_alert=True)
        await state.clear()
        return

    await callback.answer("Rechecking BSC wallet balance...")
    await _verify_and_apply_extra_slots(
        target_message=callback.message,  # type: ignore[arg-type]
        bot=bot,
        admin=admin,
        repo=repo,
        bsc_service=bsc_service,
        state=state,
        gw_id=gw_id,
        extra_slots=extra_slots,
        edit_message=True,
    )


# ------------------------------------------------------------------
# Dynamic Scaling: Priority -> [➕ Add Usernames] + Balance Check & Recheck
# ------------------------------------------------------------------
@router.callback_query(F.data.startswith("gw_ctrl:add_users:"))
async def cb_add_priority_users_prompt(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id or gw.mode != "PRIORITY" or gw.status not in ("ACTIVE", "PAUSED"):
        await callback.answer("Unable to add usernames to this giveaway.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(GiveawayEditStates.waiting_extra_usernames)
    await state.update_data(edit_gw_id=gw_id, staged_new_usernames=[])
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"➕ <b>Add Priority Usernames — Giveaway #{gw.id}</b>\n\n"
        f"Send new <code>@usernames</code> one-by-one or pasted in bulk (spaces, commas, newlines, with or without <code>@</code>).\n"
        f"Already-listed usernames are automatically deduplicated.",
        parse_mode="HTML",
        reply_markup=add_priority_usernames_keyboard(gw_id, 0),
    )


@router.message(GiveawayEditStates.waiting_extra_usernames)
async def msg_stage_extra_usernames(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return

    data = await state.get_data()
    gw_id = int(data["edit_gw_id"])
    staged: list[str] = list(data.get("staged_new_usernames", []))

    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw:
        await state.clear()
        await message.answer("⚠️ Giveaway not found.")
        return

    existing_all = list(gw.priority_usernames or []) + staged
    parsed = parse_usernames_smart(message.text or "", existing=existing_all)
    staged.extend(parsed.valid)
    await state.update_data(staged_new_usernames=staged)

    preview = ", ".join(f"@{escape(u)}" for u in staged[:40]) if staged else "<i>None yet</i>"
    if len(staged) > 40:
        preview += f" ... (+{len(staged) - 40} more)"

    note = f"✅ Staged <b>{len(parsed.valid)}</b> new unique username(s)."
    if parsed.invalid:
        note += f"\n⚠️ Skipped {len(parsed.invalid)} invalid token(s)."

    await message.answer(
        f"➕ <b>Staged New Priority Usernames ({len(staged)}):</b>\n{preview}\n\n{note}\n\n"
        f"Send more or tap <b>✅ Verify Balance &amp; Add</b>.",
        parse_mode="HTML",
        reply_markup=add_priority_usernames_keyboard(gw_id, len(staged)),
    )


async def _verify_and_apply_extra_usernames(
    *,
    target_message: Message,
    bot: Bot,
    admin: Admin,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
    gw_id: int,
    new_usernames: list[str],
    edit_message: bool = False,
) -> None:
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id or gw.status not in ("ACTIVE", "PAUSED"):
        await state.clear()
        await target_message.answer("⚠️ Giveaway is no longer active/paused.")
        return

    if not admin.is_wallet_connected or not admin.wallet_address:
        await state.clear()
        await target_message.answer("⛔ Agent Wallet is disconnected.")
        return

    existing_set = {u.lstrip("@").lower() for u in (gw.priority_usernames or [])}
    deduped_new = [u for u in new_usernames if u.lower() not in existing_set]
    if not deduped_new:
        await state.clear()
        await target_message.answer("ℹ️ All provided usernames are already in this Priority Giveaway.")
        return

    extra_slots = len(deduped_new)
    reward = Decimal(gw.reward_amount_usd)
    additional_usdt = reward * extra_slots
    total_future_remaining = gw.remaining_slots + extra_slots
    total_needed_usdt = reward * total_future_remaining

    # Save recheck state BEFORE RPC call so [Recheck & Add Usernames] works even after a transient RPC error
    await state.set_state(GiveawayEditStates.waiting_recheck_usernames)
    await state.update_data(edit_gw_id=gw_id, staged_new_usernames=deduped_new)

    try:
        report = await bsc_service.check_wallet_readiness(
            wallet_address=admin.wallet_address,
            required_usdt=total_needed_usdt,
            slots_count=total_future_remaining,
        )
    except Exception as exc:
        await target_message.answer(
            f"❌ Error checking BSC balance: <code>{escape(str(exc))}</code>\n"
            f"Tap <b>🔄 Recheck &amp; Add Usernames</b> to retry.",
            parse_mode="HTML",
            reply_markup=recheck_add_usernames_keyboard(gw_id),
        )
        return

    if not report.is_sufficient:
        msg = (
            f"➕ <b>Adding +{extra_slots} Priority Usernames</b> requires <b>{format_usd(additional_usdt)}</b> additional USDT "
            f"(Total remaining coverage: <b>{format_usd(total_needed_usdt)}</b>).\n\n"
            + format_balance_report(report, heading="💰 Priority Scaling Balance Check")
            + "\n\nDeposit the required amount and tap <b>🔄 Recheck &amp; Add Usernames</b>."
        )
        if edit_message:
            await safe_edit_or_send(target_message, msg, reply_markup=recheck_add_usernames_keyboard(gw_id))
            return
        await target_message.answer(msg, parse_mode="HTML", reply_markup=recheck_add_usernames_keyboard(gw_id))
        return

    updated, actually_added = await repo.add_priority_usernames(gw_id, admin.id, deduped_new)
    await state.clear()
    if not updated:
        await target_message.answer("⚠️ Could not update Priority Giveaway.")
        return

    await target_message.answer(
        f"✅ <b>Added {len(actually_added)} Priority Username(s) to Giveaway #{gw_id}!</b>\n"
        f"New Total Slots: <b>{updated.total_slots}</b> (Remaining: <b>{updated.remaining_slots}</b>)",
        parse_mode="HTML",
    )
    await _render_giveaway_control(
        target_message,
        giveaway_id=gw_id,
        admin=admin,
        bot=bot,
        repo=repo,
        edit=False,
    )


@router.callback_query(
    GiveawayEditStates.waiting_extra_usernames,
    F.data.startswith("gw_ctrl:commit_users:"),
)
@router.callback_query(
    GiveawayEditStates.waiting_recheck_usernames,
    F.data.startswith("gw_ctrl:recheck_users:"),
)
async def cb_commit_or_recheck_usernames(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return
    data = await state.get_data()
    gw_id = int(data.get("edit_gw_id") or callback.data.split(":")[-1])  # type: ignore[union-attr]
    staged: list[str] = list(data.get("staged_new_usernames", []))
    if not staged:
        await callback.answer("Add at least one username first.", show_alert=True)
        return

    await callback.answer("Checking BSC wallet balance...")
    await _verify_and_apply_extra_usernames(
        target_message=callback.message,  # type: ignore[arg-type]
        bot=bot,
        admin=admin,
        repo=repo,
        bsc_service=bsc_service,
        state=state,
        gw_id=gw_id,
        new_usernames=staged,
        edit_message=True,
    )


# ------------------------------------------------------------------
# Delete Giveaway & Auto Early Settlement Report
# ------------------------------------------------------------------
@router.callback_query(F.data.startswith("gw_ctrl:del_ask:"))
async def cb_delete_confirm(callback: CallbackQuery, admin: Admin | None, repo: GiveawayRepository) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id:
        await callback.answer("Giveaway not found.", show_alert=True)
        return

    await callback.answer()
    early_note = (
        f"\n\n📋 Since <b>{gw.claimed_slots}</b> user(s) have already claimed, an automatic ready-to-forward "
        f"<b>Early Settlement Winner Report</b> will be sent to you immediately."
        if gw.claimed_slots > 0
        else ""
    )
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"🗑 <b>Delete Giveaway #{gw.id}?</b>\n\n"
        f"🏷 <b>{escape(gw.title)}</b>\n"
        f"This immediately stops all future claims permanently.{early_note}",
        parse_mode="HTML",
        reply_markup=delete_confirm_keyboard(gw_id),
    )


@router.callback_query(F.data.startswith("gw_ctrl:del_yes:"))
async def cb_delete_execute(
    callback: CallbackQuery,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    gw, paid_claims = await repo.delete_giveaway(gw_id, admin.id)
    if not gw:
        await callback.answer("Giveaway already deleted or not found.", show_alert=True)
        return

    await callback.answer("Giveaway permanently deleted.")
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"🗑 <b>Giveaway #{gw.id} Deleted Permanently.</b>\n"
        f"No further claims can be submitted.\n"
        f"Paid before deletion: <b>{len(paid_claims)}</b> / {gw.total_slots} slots.",
        parse_mode="HTML",
        reply_markup=giveaway_list_keyboard(
            await repo.list_admin_giveaways(admin.id, include_finished=False),
            include_finished=False,
        ),
    )

    # Auto-Report on Early Delete when claimed_slots > 0
    if gw.claimed_slots > 0 and paid_claims:
        await callback.message.answer(  # type: ignore[union-attr]
            "👇 <b>Early Settlement Winner Report (Ready to Forward to Your Channel):</b>",
            parse_mode="HTML",
        )
        chunks = format_winner_report_chunks(
            gw=gw,
            paid_claims=paid_claims,
            bscscan_base_url=settings.bscscan_base_url,
            is_early_delete=True,
        )
        for chunk in chunks:
            await callback.message.answer(  # type: ignore[union-attr]
                chunk,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
