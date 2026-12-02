"""Live Giveaway Control: Analytics, Dynamic Scaling (+Slots / +Usernames with Recheck), Pause/Resume, and Early Delete Settlement Report (Bottom Reply Menu)."""

from __future__ import annotations

import re
from decimal import Decimal
from html import escape

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from blockchain.bsc_service import BSCService
from bot.formatters import (
    format_balance_report,
    format_giveaway_control_card,
    format_giveaway_share_post,
    format_usd,
    format_winner_report_chunks,
)
from bot.keyboards import (
    BTN_CANCEL_ACTION,
    BTN_CTRL_ADD_SLOTS,
    BTN_CTRL_ADD_USERS,
    BTN_CTRL_BACK_LIST,
    BTN_CTRL_BACK_VIEW,
    BTN_CTRL_DELETE,
    BTN_CTRL_DELETE_YES,
    BTN_CTRL_PAUSE,
    BTN_CTRL_RECHECK_SLOTS,
    BTN_CTRL_RECHECK_USERS,
    BTN_CTRL_REFRESH,
    BTN_CTRL_RESUME,
    BTN_CTRL_SHARE,
    BTN_CTRL_SHOW_ACTIVE,
    BTN_CTRL_SHOW_ALL,
    add_priority_usernames_reply_keyboard,
    admin_bottom_menu_keyboard,
    delete_confirm_reply_keyboard,
    giveaway_control_reply_keyboard,
    giveaway_list_reply_keyboard,
    home_only_reply_keyboard,
    normalize_menu_text,
    recheck_add_slots_reply_keyboard,
    recheck_add_usernames_reply_keyboard,
)
from bot.states import GiveawayControlStates, GiveawayEditStates
from bot.validators import parse_positive_int, parse_usernames_smart
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository

router = Router(name="giveaway_control")

_GW_ID_PATTERN = re.compile(r"#(\d+)\b")


async def _render_giveaway_list(
    message: Message,
    *,
    admin: Admin,
    repo: GiveawayRepository,
    state: FSMContext,
    include_finished: bool,
) -> None:
    giveaways = await repo.list_admin_giveaways(admin.id, include_finished=include_finished)
    await state.set_state(GiveawayControlStates.browsing_list)
    await state.update_data(ctrl_include_finished=include_finished)

    heading = "📊 <b>গিভঅ্যাওয়ে কন্ট্রোল — সব ক্যাম্পেইন</b>" if include_finished else "📊 <b>গিভঅ্যাওয়ে কন্ট্রোল — চালু ও বিরতি</b>"
    if not giveaways:
        text = f"{heading}\n\n<i>কোনো গিভঅ্যাওয়ে পাওয়া যায়নি। নতুন চালু করতে মূল মেনু থেকে ➕ গিভঅ্যাওয়ে তৈরি করুন ট্যাপ করুন।</i>"
    else:
        text = f"{heading}\n\nলাইভ রিপোর্ট দেখতে, স্লট/ইউজারনেম যোগ করতে, বিরতি/চালু বা ডিলিট করতে নিচের মেনু থেকে একটি গিভঅ্যাওয়ে নির্বাচন করুন:"

    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=giveaway_list_reply_keyboard(giveaways, include_finished=include_finished),
    )


async def _render_giveaway_control(
    target_message: Message,
    *,
    giveaway_id: int,
    admin: Admin,
    bot: Bot,
    repo: GiveawayRepository,
    state: FSMContext,
    use_cache: bool = True,
) -> None:
    analytics = await repo.get_giveaway_analytics(giveaway_id, use_cache=use_cache)
    if not analytics or analytics.giveaway.creator_admin_id != admin.id:
        await _render_giveaway_list(
            target_message,
            admin=admin,
            repo=repo,
            state=state,
            include_finished=False,
        )
        return

    await state.set_state(GiveawayControlStates.viewing_giveaway)
    await state.update_data(ctrl_gw_id=giveaway_id)
    bot_username = await repo.cache.get_bot_username(bot)
    text = format_giveaway_control_card(analytics, bot_username)
    await target_message.answer(
        text,
        parse_mode="HTML",
        reply_markup=giveaway_control_reply_keyboard(analytics.giveaway),
        disable_web_page_preview=True,
    )


# ------------------------------------------------------------------
# Browsing Giveaway List (Bottom Reply Menu)
# ------------------------------------------------------------------
@router.message(
    GiveawayControlStates.browsing_list,
    F.text.func(
        lambda t: normalize_menu_text(t)
        in {normalize_menu_text(BTN_CTRL_SHOW_ALL), normalize_menu_text(BTN_CTRL_SHOW_ACTIVE)}
    ),
)
async def msg_toggle_giveaway_list(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return

    include_finished = normalize_menu_text(message.text) == normalize_menu_text(BTN_CTRL_SHOW_ALL)
    await _render_giveaway_list(
        message,
        admin=admin,
        repo=repo,
        state=state,
        include_finished=include_finished,
    )


@router.message(GiveawayControlStates.browsing_list)
async def msg_select_giveaway_from_list(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return

    m = _GW_ID_PATTERN.search(message.text or "")
    if not m:
        data = await state.get_data()
        await _render_giveaway_list(
            message,
            admin=admin,
            repo=repo,
            state=state,
            include_finished=bool(data.get("ctrl_include_finished", False)),
        )
        return

    gw_id = int(m.group(1))
    await _render_giveaway_control(
        message,
        giveaway_id=gw_id,
        admin=admin,
        bot=bot,
        repo=repo,
        state=state,
        use_cache=True,
    )


# ------------------------------------------------------------------
# Single Giveaway Control Actions (Bottom Reply Menu)
# ------------------------------------------------------------------
@router.message(
    GiveawayControlStates.viewing_giveaway,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_BACK_LIST)),
)
async def msg_back_to_giveaway_list(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    await _render_giveaway_list(
        message,
        admin=admin,
        repo=repo,
        state=state,
        include_finished=bool(data.get("ctrl_include_finished", False)),
    )


@router.message(
    GiveawayControlStates.viewing_giveaway,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_REFRESH)),
)
async def msg_refresh_giveaway(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = data.get("ctrl_gw_id")
    if not gw_id:
        await _render_giveaway_list(message, admin=admin, repo=repo, state=state, include_finished=False)
        return
    await _render_giveaway_control(
        message,
        giveaway_id=int(gw_id),
        admin=admin,
        bot=bot,
        repo=repo,
        state=state,
        use_cache=False,
    )


@router.message(
    GiveawayControlStates.viewing_giveaway,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_SHARE)),
)
async def msg_share_post(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = data.get("ctrl_gw_id")
    if not gw_id:
        return
    gw = await repo.get_giveaway_by_id(int(gw_id))
    if not gw or gw.creator_admin_id != admin.id:
        await message.answer("⚠️ গিভঅ্যাওয়ে পাওয়া যায়নি।")
        return

    bot_username = await repo.cache.get_bot_username(bot)
    await message.answer(
        format_giveaway_share_post(gw, bot_username),
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=giveaway_control_reply_keyboard(gw),
    )


@router.message(
    GiveawayControlStates.viewing_giveaway,
    F.text.func(
        lambda t: normalize_menu_text(t)
        in {normalize_menu_text(BTN_CTRL_PAUSE), normalize_menu_text(BTN_CTRL_RESUME)}
    ),
)
async def msg_toggle_pause(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = data.get("ctrl_gw_id")
    if not gw_id:
        return

    updated = await repo.toggle_giveaway_pause(int(gw_id), admin.id)
    if not updated:
        await message.answer("⚠️ বর্তমান অবস্থায় গিভঅ্যাওয়ে বিরতি বা চালু করা যাবে না।")
        return

    status_msg = "⏸ গিভঅ্যাওয়ে সাথে সাথে বিরতিতে রাখা হয়েছে।" if updated.status == "PAUSED" else "▶️ গিভঅ্যাওয়ে আবার চালু হয়েছে!"
    await message.answer(status_msg, parse_mode="HTML")
    await _render_giveaway_control(
        message,
        giveaway_id=int(gw_id),
        admin=admin,
        bot=bot,
        repo=repo,
        state=state,
        use_cache=False,
    )


# ------------------------------------------------------------------
# Dynamic Scaling: FCFS -> [➕ আরও স্লট যোগ করুন] + Balance Check & Recheck
# ------------------------------------------------------------------
@router.message(
    GiveawayControlStates.viewing_giveaway,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_ADD_SLOTS)),
)
async def msg_add_slots_prompt(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = data.get("ctrl_gw_id")
    if not gw_id:
        return
    gw = await repo.get_giveaway_by_id(int(gw_id))
    if not gw or gw.creator_admin_id != admin.id or gw.mode != "FCFS" or gw.status not in ("ACTIVE", "PAUSED"):
        await message.answer("⚠️ এই গিভঅ্যাওয়েতে স্লট যোগ করা যাবে না।")
        return

    await state.set_state(GiveawayEditStates.waiting_extra_slots)
    await state.update_data(edit_gw_id=gw.id)
    await message.answer(
        f"➕ <b>আরও স্লট যোগ করুন — গিভঅ্যাওয়ে #{gw.id}</b>\n\n"
        f"বর্তমান স্লট: <b>{gw.total_slots}</b> (ক্লেইম হয়েছে: {gw.claimed_slots} | বাকি: {gw.remaining_slots})\n"
        f"প্রতি স্লট রিওয়ার্ড: <b>{format_usd(gw.reward_amount_usd)}</b>\n\n"
        f"কতগুলো <b>অতিরিক্ত স্লট</b> যোগ করতে চান তা লিখুন (যেমন: <code>20</code>):",
        parse_mode="HTML",
        reply_markup=home_only_reply_keyboard(placeholder="অতিরিক্ত স্লট সংখ্যা লিখুন..."),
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
) -> None:
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id or gw.status not in ("ACTIVE", "PAUSED"):
        await state.clear()
        await target_message.answer(
            "⚠️ গিভঅ্যাওয়েটি আর চালু বা বিরতি অবস্থায় নেই।",
            reply_markup=admin_bottom_menu_keyboard(
                is_owner=(admin.role == "OWNER"),
                is_wallet_connected=admin.is_wallet_connected,
            ),
        )
        return

    if not admin.is_wallet_connected or not admin.wallet_address:
        await state.clear()
        await target_message.answer(
            "⛔ আপনার ওয়ালেট ডিসকানেক্টেড আছে। আগে আবার কানেক্ট করুন।",
            reply_markup=admin_bottom_menu_keyboard(
                is_owner=(admin.role == "OWNER"),
                is_wallet_connected=False,
            ),
        )
        return

    reward = Decimal(gw.reward_amount_usd)
    additional_usdt = reward * extra_slots
    total_future_remaining_slots = gw.remaining_slots + extra_slots
    total_needed_usdt = reward * total_future_remaining_slots

    # Save recheck state BEFORE RPC call so Recheck works even after a transient RPC error
    await state.set_state(GiveawayEditStates.waiting_recheck_slots)
    await state.update_data(edit_gw_id=gw_id, ctrl_gw_id=gw_id, extra_slots=extra_slots)

    try:
        report = await bsc_service.check_wallet_readiness(
            wallet_address=admin.wallet_address,
            required_usdt=total_needed_usdt,
            slots_count=total_future_remaining_slots,
        )
    except Exception as exc:
        await target_message.answer(
            f"❌ BSC ব্যালেন্স চেক করতে সমস্যা হয়েছে: <code>{escape(str(exc))}</code>\n"
            f"আবার চেষ্টা করতে নিচের <b>🔄 রিচেক করে স্লট যোগ করুন</b> ট্যাপ করুন।",
            parse_mode="HTML",
            reply_markup=recheck_add_slots_reply_keyboard(),
        )
        return

    if not report.is_sufficient:
        msg = (
            f"➕ <b>+{extra_slots} স্লট যোগ করতে</b> অতিরিক্ত <b>{format_usd(additional_usdt)}</b> USDT প্রয়োজন "
            f"(মোট বাকি {total_future_remaining_slots} স্লটের জন্য দরকার <b>{format_usd(total_needed_usdt)}</b>)।\n\n"
            + format_balance_report(report, heading="💰 স্লট বৃদ্ধির ব্যালেন্স চেক")
            + "\n\nপ্রয়োজনীয় ব্যালেন্স ডিপোজিট করে নিচের <b>🔄 রিচেক করে স্লট যোগ করুন</b> ট্যাপ করুন।"
        )
        await target_message.answer(msg, parse_mode="HTML", reply_markup=recheck_add_slots_reply_keyboard())
        return

    updated = await repo.add_fcfs_slots(gw_id, admin.id, extra_slots)
    if not updated:
        await state.clear()
        await target_message.answer(
            "⚠️ স্লট যোগ করা যায়নি (গিভঅ্যাওয়ে শেষ বা ডিলিট হয়ে থাকতে পারে)।",
            reply_markup=admin_bottom_menu_keyboard(
                is_owner=(admin.role == "OWNER"),
                is_wallet_connected=admin.is_wallet_connected,
            ),
        )
        return

    await target_message.answer(
        f"✅ <b>গিভঅ্যাওয়ে #{gw_id}-এ +{extra_slots} স্লট যোগ হয়েছে!</b>\n"
        f"নতুন মোট স্লট: <b>{updated.total_slots}</b> (বাকি: <b>{updated.remaining_slots}</b>)",
        parse_mode="HTML",
    )
    await _render_giveaway_control(
        target_message,
        giveaway_id=gw_id,
        admin=admin,
        bot=bot,
        repo=repo,
        state=state,
        use_cache=False,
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
    )


@router.message(
    GiveawayEditStates.waiting_recheck_slots,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_BACK_VIEW)),
)
async def msg_recheck_slots_back(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = int(data.get("edit_gw_id") or data.get("ctrl_gw_id") or 0)
    if gw_id:
        await _render_giveaway_control(message, giveaway_id=gw_id, admin=admin, bot=bot, repo=repo, state=state)


@router.message(
    GiveawayEditStates.waiting_recheck_slots,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_RECHECK_SLOTS)),
)
async def msg_recheck_slots(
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
    data = await state.get_data()
    gw_id = int(data.get("edit_gw_id") or 0)
    extra_slots = int(data.get("extra_slots") or 0)
    if gw_id <= 0 or extra_slots <= 0:
        await state.clear()
        await message.answer("⚠️ সেশনের মেয়াদ শেষ হয়েছে। অনুগ্রহ করে আবার চেষ্টা করুন।")
        return

    await _verify_and_apply_extra_slots(
        target_message=message,
        bot=bot,
        admin=admin,
        repo=repo,
        bsc_service=bsc_service,
        state=state,
        gw_id=gw_id,
        extra_slots=extra_slots,
    )


# ------------------------------------------------------------------
# Dynamic Scaling: Priority -> [➕ ইউজারনেম যোগ করুন] + Balance Check & Recheck
# ------------------------------------------------------------------
@router.message(
    GiveawayControlStates.viewing_giveaway,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_ADD_USERS)),
)
async def msg_add_priority_users_prompt(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = data.get("ctrl_gw_id")
    if not gw_id:
        return
    gw = await repo.get_giveaway_by_id(int(gw_id))
    if not gw or gw.creator_admin_id != admin.id or gw.mode != "PRIORITY" or gw.status not in ("ACTIVE", "PAUSED"):
        await message.answer("⚠️ এই গিভঅ্যাওয়েতে ইউজারনেম যোগ করা যাবে না।")
        return

    await state.set_state(GiveawayEditStates.waiting_extra_usernames)
    await state.update_data(edit_gw_id=gw.id, staged_new_usernames=[])
    await message.answer(
        f"➕ <b>Priority ইউজারনেম যোগ করুন — গিভঅ্যাওয়ে #{gw.id}</b>\n\n"
        f"নতুন <code>@username</code> গুলো একটি একটি করে বা একসাথে পেস্ট করে পাঠান (স্পেস, কমা, নতুন লাইন, <code>@</code> সহ বা ছাড়া)।\n"
        f"আগে থেকে থাকা ইউজারনেমগুলো স্বয়ংক্রিয়ভাবে বাদ যাবে।",
        parse_mode="HTML",
        reply_markup=add_priority_usernames_reply_keyboard(0),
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
) -> None:
    gw = await repo.get_giveaway_by_id(gw_id)
    if not gw or gw.creator_admin_id != admin.id or gw.status not in ("ACTIVE", "PAUSED"):
        await state.clear()
        await target_message.answer("⚠️ গিভঅ্যাওয়েটি আর চালু বা বিরতি অবস্থায় নেই।")
        return

    if not admin.is_wallet_connected or not admin.wallet_address:
        await state.clear()
        await target_message.answer("⛔ আপনার ওয়ালেট ডিসকানেক্টেড আছে।")
        return

    existing_set = {u.lstrip("@").lower() for u in (gw.priority_usernames or [])}
    deduped_new = [u for u in new_usernames if u.lower() not in existing_set]
    if not deduped_new:
        await target_message.answer("ℹ️ দেওয়া সব ইউজারনেম আগে থেকেই এই Priority গিভঅ্যাওয়েতে রয়েছে।")
        await _render_giveaway_control(target_message, giveaway_id=gw_id, admin=admin, bot=bot, repo=repo, state=state)
        return

    extra_slots = len(deduped_new)
    reward = Decimal(gw.reward_amount_usd)
    additional_usdt = reward * extra_slots
    total_future_remaining = gw.remaining_slots + extra_slots
    total_needed_usdt = reward * total_future_remaining

    await state.set_state(GiveawayEditStates.waiting_recheck_usernames)
    await state.update_data(edit_gw_id=gw_id, ctrl_gw_id=gw_id, staged_new_usernames=deduped_new)

    try:
        report = await bsc_service.check_wallet_readiness(
            wallet_address=admin.wallet_address,
            required_usdt=total_needed_usdt,
            slots_count=total_future_remaining,
        )
    except Exception as exc:
        await target_message.answer(
            f"❌ BSC ব্যালেন্স চেক করতে সমস্যা হয়েছে: <code>{escape(str(exc))}</code>\n"
            f"আবার চেষ্টা করতে নিচের <b>🔄 রিচেক করে ইউজারনেম যোগ করুন</b> ট্যাপ করুন।",
            parse_mode="HTML",
            reply_markup=recheck_add_usernames_reply_keyboard(),
        )
        return

    if not report.is_sufficient:
        msg = (
            f"➕ <b>+{extra_slots} Priority ইউজারনেম যোগ করতে</b> অতিরিক্ত <b>{format_usd(additional_usdt)}</b> USDT প্রয়োজন "
            f"(মোট বাকি কভারেজ: <b>{format_usd(total_needed_usdt)}</b>)।\n\n"
            + format_balance_report(report, heading="💰 Priority ব্যালেন্স চেক")
            + "\n\nপ্রয়োজনীয় ব্যালেন্স ডিপোজিট করে নিচের <b>🔄 রিচেক করে ইউজারনেম যোগ করুন</b> ট্যাপ করুন।"
        )
        await target_message.answer(msg, parse_mode="HTML", reply_markup=recheck_add_usernames_reply_keyboard())
        return

    updated, actually_added = await repo.add_priority_usernames(gw_id, admin.id, deduped_new)
    if not updated:
        await state.clear()
        await target_message.answer("⚠️ Priority গিভঅ্যাওয়ে আপডেট করা যায়নি।")
        return

    await target_message.answer(
        f"✅ <b>গিভঅ্যাওয়ে #{gw_id}-এ {len(actually_added)}টি Priority ইউজারনেম যোগ হয়েছে!</b>\n"
        f"নতুন মোট স্লট: <b>{updated.total_slots}</b> (বাকি: <b>{updated.remaining_slots}</b>)",
        parse_mode="HTML",
    )
    await _render_giveaway_control(
        target_message,
        giveaway_id=gw_id,
        admin=admin,
        bot=bot,
        repo=repo,
        state=state,
        use_cache=False,
    )


@router.message(
    GiveawayEditStates.waiting_extra_usernames,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_BACK_VIEW)),
)
@router.message(
    GiveawayEditStates.waiting_recheck_usernames,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_BACK_VIEW)),
)
async def msg_extra_users_back(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = int(data.get("edit_gw_id") or data.get("ctrl_gw_id") or 0)
    if gw_id:
        await _render_giveaway_control(message, giveaway_id=gw_id, admin=admin, bot=bot, repo=repo, state=state)


@router.message(
    GiveawayEditStates.waiting_extra_usernames,
    F.text.func(lambda t: (t or "").strip().startswith("✅ ব্যালেন্স চেক করে যোগ করুন")),
)
@router.message(
    GiveawayEditStates.waiting_recheck_usernames,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_RECHECK_USERS)),
)
async def msg_commit_or_recheck_usernames(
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
    data = await state.get_data()
    gw_id = int(data.get("edit_gw_id") or 0)
    staged: list[str] = list(data.get("staged_new_usernames", []))
    if gw_id <= 0 or not staged:
        await message.answer("⚠️ আগে অন্তত একটি ইউজারনেম যোগ করুন।")
        return

    await _verify_and_apply_extra_usernames(
        target_message=message,
        bot=bot,
        admin=admin,
        repo=repo,
        bsc_service=bsc_service,
        state=state,
        gw_id=gw_id,
        new_usernames=staged,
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
        await message.answer("⚠️ গিভঅ্যাওয়ে পাওয়া যায়নি।")
        return

    existing_all = list(gw.priority_usernames or []) + staged
    parsed = parse_usernames_smart(message.text or "", existing=existing_all)
    staged.extend(parsed.valid)
    await state.update_data(staged_new_usernames=staged)

    preview = ", ".join(f"@{escape(u)}" for u in staged[:40]) if staged else "<i>এখনও নেই</i>"
    if len(staged) > 40:
        preview += f" ... (+আরও {len(staged) - 40} জন)"

    note = f"✅ নতুন <b>{len(parsed.valid)}</b>টি ইউনিক ইউজারনেম যুক্ত হয়েছে।"
    if parsed.invalid:
        note += f"\n⚠️ {len(parsed.invalid)}টি অবৈধ এন্ট্রি বাদ দেওয়া হয়েছে।"

    await message.answer(
        f"➕ <b>যুক্ত করা নতুন Priority ইউজারনেম ({len(staged)} জন):</b>\n{preview}\n\n{note}\n\n"
        f"আরও পাঠান অথবা নিচের <b>✅ ব্যালেন্স চেক করে যোগ করুন</b> ট্যাপ করুন।",
        parse_mode="HTML",
        reply_markup=add_priority_usernames_reply_keyboard(len(staged)),
    )


# ------------------------------------------------------------------
# Delete Giveaway & Auto Early Settlement Report (Bottom Reply Menu)
# ------------------------------------------------------------------
@router.message(
    GiveawayControlStates.viewing_giveaway,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_DELETE)),
)
async def msg_delete_confirm(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = data.get("ctrl_gw_id")
    if not gw_id:
        return
    gw = await repo.get_giveaway_by_id(int(gw_id))
    if not gw or gw.creator_admin_id != admin.id:
        await message.answer("⚠️ গিভঅ্যাওয়ে পাওয়া যায়নি।")
        return

    await state.set_state(GiveawayControlStates.confirming_delete)
    early_note = (
        f"\n\n📋 যেহেতু <b>{gw.claimed_slots}</b> জন ইতিমধ্যে ক্লেইম করেছেন, ডিলিট করার সাথে সাথেই "
        f"একটি ফরওয়ার্ড-রেডি <b>অগ্রিম সেটেলমেন্ট বিজয়ী রিপোর্ট</b> পাঠানো হবে।"
        if gw.claimed_slots > 0
        else ""
    )
    await message.answer(
        f"🗑 <b>গিভঅ্যাওয়ে #{gw.id} ডিলিট করবেন?</b>\n\n"
        f"🏷 <b>{escape(gw.title)}</b>\n"
        f"এতে সাথে সাথে নতুন সব ক্লেইম স্থায়ীভাবে বন্ধ হয়ে যাবে।{early_note}",
        parse_mode="HTML",
        reply_markup=delete_confirm_reply_keyboard(),
    )


@router.message(
    GiveawayControlStates.confirming_delete,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CANCEL_ACTION)),
)
async def msg_delete_cancel(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = int(data.get("ctrl_gw_id") or 0)
    if gw_id:
        await _render_giveaway_control(message, giveaway_id=gw_id, admin=admin, bot=bot, repo=repo, state=state)


@router.message(
    GiveawayControlStates.confirming_delete,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_CTRL_DELETE_YES)),
)
async def msg_delete_execute(
    message: Message,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return
    data = await state.get_data()
    gw_id = int(data.get("ctrl_gw_id") or 0)
    if gw_id <= 0:
        await state.clear()
        return

    gw, paid_claims = await repo.delete_giveaway(gw_id, admin.id)
    if not gw:
        await message.answer("⚠️ গিভঅ্যাওয়ে আগেই ডিলিট হয়েছে বা পাওয়া যায়নি।")
        await _render_giveaway_list(message, admin=admin, repo=repo, state=state, include_finished=False)
        return

    giveaways = await repo.list_admin_giveaways(admin.id, include_finished=False)
    await state.set_state(GiveawayControlStates.browsing_list)
    await state.update_data(ctrl_include_finished=False)
    await message.answer(
        f"🗑 <b>গিভঅ্যাওয়ে #{gw.id} স্থায়ীভাবে ডিলিট হয়েছে।</b>\n"
        f"আর কেউ ক্লেইম করতে পারবে না।\n"
        f"ডিলিটের আগে পেইড হয়েছে: <b>{len(paid_claims)}</b> / {gw.total_slots} স্লট।",
        parse_mode="HTML",
        reply_markup=giveaway_list_reply_keyboard(giveaways, include_finished=False),
    )

    if gw.claimed_slots > 0 and paid_claims:
        await message.answer(
            "👇 <b>অগ্রিম সেটেলমেন্ট বিজয়ী রিপোর্ট (চ্যানেলে ফরওয়ার্ড করার জন্য রেডি):</b>",
            parse_mode="HTML",
        )
        chunks = format_winner_report_chunks(
            gw=gw,
            paid_claims=paid_claims,
            bscscan_base_url=settings.bscscan_base_url,
            is_early_delete=True,
        )
        for chunk in chunks:
            await message.answer(
                chunk,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
