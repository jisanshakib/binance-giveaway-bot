"""Start, deep-link routing (?start=gw_<code>), Event Banner Setting, Admin Home, and Persistent Bottom Reply Keyboard Handlers (Bangla UI)."""

from __future__ import annotations

import logging
from decimal import Decimal
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from blockchain.baw_service import BawWalletService
from blockchain.bsc_service import BSCService
from bot.formatters import format_usd, safe_edit_or_send, short_address
from bot.handlers.giveaway_create import _format_channels_step_text
from bot.handlers.owner import _format_admins_panel
from bot.handlers.user_claim import open_giveaway_for_user
from bot.handlers.wallet import cancel_active_pairing, send_wallet_connect_qr_and_link
from bot.keyboards import (
    BTN_ADD_EVENT_BANNER,
    BTN_AGENT_WALLET,
    BTN_CONNECT_WALLET,
    BTN_CREATE_GIVEAWAY,
    BTN_GIVEAWAY_CONTROL,
    BTN_HOW_TO_CLAIM,
    BTN_MAIN_MENU,
    BTN_MANAGE_ADMINS,
    BTN_MY_CLAIMS,
    admin_bottom_menu_keyboard,
    admin_home_keyboard,
    create_channels_keyboard,
    event_banner_keyboard,
    giveaway_list_keyboard,
    normalize_menu_text,
    owner_admins_keyboard,
    user_bottom_menu_keyboard,
    wallet_connected_keyboard,
)
from bot.states import AdminBannerStates, GiveawayCreateStates, WalletConnectStates
from bot.validators import validate_public_image_url
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository

logger = logging.getLogger(__name__)
router = Router(name="start")

# Normalized button lookup tables (Bangla primary + English backward-compatible aliases)
_MAIN_MENU_LABELS = {
    normalize_menu_text(BTN_MAIN_MENU),
    "মূল মেনু",
    "🏠 main menu",
    "main menu",
    "🏠 admin menu",
}
_CREATE_GW_LABELS = {
    normalize_menu_text(BTN_CREATE_GIVEAWAY),
    "➕ create giveaway",
    "create giveaway",
}
_CONTROL_GW_LABELS = {
    normalize_menu_text(BTN_GIVEAWAY_CONTROL),
    "📊 giveaway control",
    "giveaway control",
}
_WALLET_LABELS = {
    normalize_menu_text(BTN_CONNECT_WALLET),
    normalize_menu_text(BTN_AGENT_WALLET),
    "🔗 connect agent wallet",
    "💼 agent wallet",
    "connect agent wallet",
    "agent wallet",
    "💼 ওয়ালেট",
}
_EVENT_BANNER_LABELS = {
    normalize_menu_text(BTN_ADD_EVENT_BANNER),
    "অ্যাড ইভেন্ট ব্যানার",
    "ইভেন্ট ব্যানার",
    "add event banner",
}
_MANAGE_ADMINS_LABELS = {
    normalize_menu_text(BTN_MANAGE_ADMINS),
    "👥 manage admins",
    "manage admins",
}
_MY_CLAIMS_LABELS = {
    normalize_menu_text(BTN_MY_CLAIMS),
    "📊 my claims & status",
    "my claims & status",
    "my status",
    "status",
}
_HOW_TO_CLAIM_LABELS = {
    normalize_menu_text(BTN_HOW_TO_CLAIM),
    "ℹ️ how to claim",
    "how to claim",
    "help",
}


def _format_admin_home_text(admin: Admin) -> str:
    role_label = "👑 ওনার" if admin.role == "OWNER" else "🛡 অ্যাডমিন"
    if admin.is_wallet_connected and admin.wallet_address:
        wallet_line = f"🟢 কানেক্টেড: <code>{escape(short_address(admin.wallet_address))}</code>"
    else:
        wallet_line = "🔴 কানেক্টেড নয় (গিভঅ্যাওয়ে তৈরির আগে কানেক্ট করুন)"

    return (
        f"⚡ <b>গিভঅ্যাওয়ে অ্যাডমিন প্যানেল</b>\n\n"
        f"👤 <b>রোল:</b> {role_label}\n"
        f"💼 <b>ওয়ালেট:</b> {wallet_line}\n"
        f"🌐 <b>নেটওয়ার্ক:</b> BSC (BEP20 USDT)\n\n"
        f"নিচের মেনু থেকে আপনার পছন্দের অপশন বেছে নিন:"
    )


def _format_user_home_text() -> str:
    return (
        "🎁 <b>BEP20 USDT অটো-পেআউট গিভঅ্যাওয়ে বটে স্বাগতম!</b>\n\n"
        "💵 <b>টোকেন:</b> BEP20 USDT (BNB Smart Chain)\n"
        "⚡ <b>পেআউট:</b> ইনস্ট্যান্ট অটো-পেআউট\n\n"
        "চ্যানেলে শেয়ার করা গিভঅ্যাওয়ে লিংকে ক্লিক করে অংশগ্রহণ করুন এবং আপনার রিওয়ার্ড ক্লেইম করুন।"
    )


def _format_event_banner_prompt(current_url: str | None) -> str:
    if current_url:
        current_block = (
            f"📌 <b>বর্তমান ব্যানার URL:</b>\n<code>{escape(current_url)}</code>\n\n"
            f"ব্যানার পরিবর্তন করতে নতুন পাবলিক ইমেজ URL পাঠান অথবা নিচের বাটন থেকে মুছে ফেলুন:"
        )
    else:
        current_block = (
            "বর্তমানে কোনো ইভেন্ট ব্যানার সেট করা নেই।\n\n"
            "যেকোনো পাবলিক ইমেজ URL পাঠান (যেমন: <code>https://example.com/banner.jpg</code>):"
        )
    return (
        f"🖼 <b>অ্যাড ইভেন্ট ব্যানার</b>\n\n"
        f"<code>/start</code> দিলে ইউজারদের স্বাগত মেসেজের সাথে এই ব্যানার ছবিটি দেখাবে।\n\n"
        f"{current_block}"
    )


async def _cancel_wallet_pairing_if_active(
    *,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    """If an admin navigates away while waiting on wallet pairing, expire that pairing cleanly."""
    if admin is None:
        return
    current_state = await state.get_state()
    if current_state == WalletConnectStates.waiting_pairing.state:
        await cancel_active_pairing(admin=admin, repo=repo, baw_service=baw_service)


async def _send_home_screen(
    message: Message,
    admin: Admin | None,
    *,
    repo: GiveawayRepository | None = None,
    show_event_banner: bool = False,
) -> None:
    """Send Bangla Home screen (with Event Banner photo on /start if configured) + persistent bottom keyboard."""
    if admin is not None:
        text = _format_admin_home_text(admin)
        bottom_kb = admin_bottom_menu_keyboard(
            is_owner=(admin.role == "OWNER"),
            is_wallet_connected=admin.is_wallet_connected,
        )
    else:
        text = _format_user_home_text()
        bottom_kb = user_bottom_menu_keyboard()

    if show_event_banner and repo is not None:
        banner_url = await repo.get_event_banner_url()
        if banner_url:
            try:
                await message.answer_photo(
                    photo=banner_url,
                    caption=text,
                    parse_mode="HTML",
                    reply_markup=bottom_kb,
                )
                return
            except Exception as exc:
                logger.warning("Event banner photo failed to load (%s); falling back to text: %s", banner_url, exc)

    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=bottom_kb,
    )


# ------------------------------------------------------------------
# /start & /admin Commands
# ------------------------------------------------------------------
@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    bot: Bot,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    payload = (command.args or "").strip()

    # Deep-link giveaway claim flow: /start gw_<public_code>
    if payload.startswith("gw_"):
        public_code = payload[3:].strip()
        if public_code:
            bottom_kb = (
                admin_bottom_menu_keyboard(
                    is_owner=(admin.role == "OWNER"),
                    is_wallet_connected=admin.is_wallet_connected,
                )
                if admin is not None
                else user_bottom_menu_keyboard()
            )
            await message.answer("🎁 গিভঅ্যাওয়ে লোড হচ্ছে...", reply_markup=bottom_kb)
            await open_giveaway_for_user(
                message=message,
                bot=bot,
                repo=repo,
                public_code=public_code,
            )
            return

    await _send_home_screen(message, admin, repo=repo, show_event_banner=True)


@router.message(Command("admin"))
async def cmd_admin(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    if not admin:
        await message.answer(
            "⛔ আপনার অ্যাডমিন পারমিশন নেই।",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    await _send_home_screen(message, admin)


# ------------------------------------------------------------------
# Persistent Bottom Reply Keyboard Handlers (Active in ANY FSM State)
# ------------------------------------------------------------------
@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _MAIN_MENU_LABELS))
async def msg_btn_main_menu(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    await _send_home_screen(message, admin)


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _CREATE_GW_LABELS))
async def msg_btn_create_giveaway(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    if not admin:
        await message.answer(
            "⛔ শুধুমাত্র অনুমোদিত অ্যাডমিনরা গিভঅ্যাওয়ে তৈরি করতে পারবেন।",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    if not admin.is_wallet_connected or not admin.wallet_address or not admin.encrypted_agent_key:
        await send_wallet_connect_qr_and_link(
            message,
            bot=bot,
            admin=admin,
            settings=settings,
            repo=repo,
            bsc_service=bsc_service,
            baw_service=baw_service,
            state=state,
            header_note="⚠️ <b>গিভঅ্যাওয়ে তৈরির আগে আপনার ওয়ালেট কানেক্ট করুন।</b>",
        )
        return

    await state.set_state(GiveawayCreateStates.waiting_channels)
    await state.update_data(channels=[], all_channels_verified=False)
    await message.answer(
        _format_channels_step_text([]),
        parse_mode="HTML",
        reply_markup=create_channels_keyboard(has_channels=False, all_verified=False),
    )


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _CONTROL_GW_LABELS))
async def msg_btn_giveaway_control(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    if not admin:
        await message.answer(
            "⛔ শুধুমাত্র অ্যাডমিনরা গিভঅ্যাওয়ে কন্ট্রোল ব্যবহার করতে পারবেন।",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    giveaways = await repo.list_admin_giveaways(admin.id, include_finished=False)
    heading = "📊 <b>গিভঅ্যাওয়ে কন্ট্রোল — চলমান ও পজড</b>"
    if not giveaways:
        text = f"{heading}\n\n<i>বর্তমানে কোনো চলমান বা পজড গিভঅ্যাওয়ে নেই। নতুন গিভঅ্যাওয়ে তৈরি করতে নিচের ➕ বাটনে ট্যাপ করুন।</i>"
    else:
        text = f"{heading}\n\nলাইভ স্ট্যাটাস, স্লট/ইউজারনেম যোগ, পজ/রিজিউম বা ডিলিট করতে নিচের যেকোনো গিভঅ্যাওয়ে নির্বাচন করুন:"

    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=giveaway_list_keyboard(giveaways, include_finished=False),
    )


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _WALLET_LABELS))
async def msg_btn_wallet(
    message: Message,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin:
        await message.answer(
            "ℹ️ শুধুমাত্র অ্যাডমিনরা ওয়ালেট কানেক্ট করেন।\n"
            "সাধারণ ইউজাররা গিভঅ্যাওয়ে ক্লেইম করার সময় সরাসরি BEP20 (BSC) অ্যাড্রেস পাঠাবেন।",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    if not admin.is_wallet_connected or not admin.wallet_address:
        await send_wallet_connect_qr_and_link(
            message,
            bot=bot,
            admin=admin,
            settings=settings,
            repo=repo,
            bsc_service=bsc_service,
            baw_service=baw_service,
            state=state,
        )
        return

    extra_id = (
        f"🆔 <b>এজেন্ট আইডি:</b> <code>{escape(admin.owner_wallet_address)}</code>\n"
        if admin.owner_wallet_address and admin.owner_wallet_address != admin.wallet_address
        else ""
    )
    text = (
        f"💼 <b>ওয়ালেট স্ট্যাটাস</b>\n\n"
        f"🟢 <b>স্ট্যাটাস:</b> কানেক্টেড\n"
        f"🏦 <b>অ্যাড্রেস (BEP20):</b>\n<code>{escape(admin.wallet_address)}</code>\n"
        f"{extra_id}"
        f"🌐 <b>নেটওয়ার্ক:</b> BSC (BEP20 USDT)\n\n"
        f"<i>অটো-পেআউটের জন্য ওয়ালেটে USDT + সামান্য BNB রাখুন এবং Developer Mode অন রাখুন।</i>"
    )
    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=wallet_connected_keyboard(),
    )


# ------------------------------------------------------------------
# Admin Event Banner Setting ("🖼 অ্যাড ইভেন্ট ব্যানার")
# ------------------------------------------------------------------
@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _EVENT_BANNER_LABELS))
async def msg_btn_event_banner(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    if not admin:
        await message.answer(
            "⛔ শুধুমাত্র অ্যাডমিনরা ইভেন্ট ব্যানার সেট করতে পারবেন।",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    current_url = await repo.get_event_banner_url(use_cache=False)
    await state.set_state(AdminBannerStates.waiting_banner_url)
    await message.answer(
        _format_event_banner_prompt(current_url),
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=event_banner_keyboard(has_banner=bool(current_url)),
    )


@router.callback_query(F.data == "admin:event_banner")
async def cb_event_banner_prompt(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return

    await callback.answer()
    current_url = await repo.get_event_banner_url(use_cache=False)
    await state.set_state(AdminBannerStates.waiting_banner_url)
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        _format_event_banner_prompt(current_url),
        reply_markup=event_banner_keyboard(has_banner=bool(current_url)),
        disable_web_page_preview=True,
    )


@router.callback_query(F.data == "admin:event_banner:clear")
async def cb_event_banner_clear(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return

    await repo.set_event_banner_url(None, updated_by=callback.from_user.id)
    await callback.answer("✅ ইভেন্ট ব্যানার মুছে ফেলা হয়েছে।")
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        "🗑 <b>ইভেন্ট ব্যানার মুছে ফেলা হয়েছে।</b>\nএখন <code>/start</code> এ সাধারণ টেক্সট স্বাগত মেসেজ দেখাবে।",
        reply_markup=admin_home_keyboard(
            is_owner=(admin.role == "OWNER"),
            is_wallet_connected=admin.is_wallet_connected,
        ),
    )


@router.message(AdminBannerStates.waiting_banner_url)
async def msg_save_event_banner_url(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin:
        await state.clear()
        return

    try:
        banner_url = validate_public_image_url(message.text or "")
    except ValueError as exc:
        current_url = await repo.get_event_banner_url()
        await message.answer(
            f"❌ {escape(str(exc))}",
            parse_mode="HTML",
            reply_markup=event_banner_keyboard(has_banner=bool(current_url)),
        )
        return

    user_id = message.from_user.id if message.from_user else None
    await repo.set_event_banner_url(banner_url, updated_by=user_id)
    await state.clear()

    bottom_kb = admin_bottom_menu_keyboard(
        is_owner=(admin.role == "OWNER"),
        is_wallet_connected=admin.is_wallet_connected,
    )
    confirm_caption = (
        "✅ <b>ইভেন্ট ব্যানার সফলভাবে সেভ করা হয়েছে!</b>\n\n"
        "এখন থেকে ইউজাররা <code>/start</code> দিলে এই ব্যানার ছবিটি স্বাগত মেসেজের সাথে দেখতে পাবে।\n"
        "যেকোনো সময় <b>🖼 অ্যাড ইভেন্ট ব্যানার</b> থেকে এটি পরিবর্তন বা মুছে ফেলতে পারবেন।"
    )
    try:
        await message.answer_photo(
            photo=banner_url,
            caption=confirm_caption,
            parse_mode="HTML",
            reply_markup=bottom_kb,
        )
    except Exception as exc:
        logger.warning("Saved event banner URL (%s), but preview photo load failed: %s", banner_url, exc)
        await message.answer(
            f"{confirm_caption}\n\n"
            f"⚠️ <i>নোট: এই URL থেকে প্রিভিউ ছবি লোড হয়নি। সরাসরি পাবলিক ইমেজ লিংক (JPG/PNG) কিনা যাচাই করুন; "
            f"ছবি লোড না হলে <code>/start</code> স্বয়ংক্রিয়ভাবে টেক্সট মেসেজ দেখাবে।</i>",
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=bottom_kb,
        )


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _MANAGE_ADMINS_LABELS))
async def msg_btn_manage_admins(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    if not admin or admin.role != "OWNER":
        await message.answer("⛔ এই অপশনটি শুধুমাত্র ওনারের জন্য।")
        return

    admins = await repo.list_active_admins()
    await message.answer(
        _format_admins_panel(admins),
        parse_mode="HTML",
        reply_markup=owner_admins_keyboard(admins),
    )


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _MY_CLAIMS_LABELS))
async def msg_btn_my_claims(
    message: Message,
    settings: Settings,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    await state.clear()
    user = message.from_user
    if not user:
        return

    claims = await repo.list_user_claims(user.id, limit=15)
    if not claims:
        await message.answer(
            "📊 <b>আমার ক্লেইম ও স্ট্যাটাস</b>\n\n"
            "আপনি এখনও কোনো গিভঅ্যাওয়ে ক্লেইম করেননি।\n"
            "চ্যানেলে শেয়ার করা গিভঅ্যাওয়ে লিংকে ক্লিক করে অংশগ্রহণ করুন ও ক্লেইম করুন।",
            parse_mode="HTML",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    paid_claims = [c for c in claims if c.status == "PAID"]
    total_usd = sum((Decimal(c.amount_usd) for c in paid_claims), Decimal("0"))
    base_url = settings.bscscan_base_url.rstrip("/")

    lines = [
        "📊 <b>আমার ক্লেইম ও স্ট্যাটাস</b>",
        f"🏆 <b>সফল ক্লেইম:</b> {len(paid_claims)} টি",
        f"💵 <b>মোট প্রাপ্তি:</b> <b>{format_usd(total_usd)}</b> (BEP20 USDT)",
        "",
        "<b>সাম্প্রতিক পেআউট:</b>",
    ]
    for idx, c in enumerate(claims[:10], start=1):
        status_icon = "✅" if c.status == "PAID" else ("⏳" if c.status == "PROCESSING" else "❌")
        amt = format_usd(c.amount_usd)
        if c.tx_hash:
            tx_part = f'<a href="{escape(base_url + "/tx/" + c.tx_hash)}">BscScan Tx</a>'
        else:
            tx_part = escape(c.status)
        lines.append(
            f"{idx}. {status_icon} গিভঅ্যাওয়ে #{c.giveaway_id} — <b>{amt}</b> | "
            f"<code>{escape(short_address(c.wallet_address))}</code> | {tx_part}"
        )

    await message.answer(
        "\n".join(lines),
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=user_bottom_menu_keyboard(),
    )


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _HOW_TO_CLAIM_LABELS))
async def msg_btn_how_to_claim(
    message: Message,
    state: FSMContext,
) -> None:
    await state.clear()
    await message.answer(
        "ℹ️ <b>কীভাবে BEP20 USDT ক্লেইম করবেন?</b>\n\n"
        "১️⃣ চ্যানেলে শেয়ার করা গিভঅ্যাওয়ে লিংকে ক্লিক করুন।\n"
        "২️⃣ প্রয়োজনীয় চ্যানেলগুলোতে জয়েন করে <b>✅ চেক ও ভেরিফাই</b> বাটনে চাপুন।\n"
        "৩️⃣ <b>🎁 এখনই ক্লেইম করুন</b> বাটনে ট্যাপ করে আপনার <b>BEP20 (BSC)</b> ওয়ালেট অ্যাড্রেস (<code>0x...</code>) পাঠান।\n"
        "৪️⃣ সাথে সাথে আপনার ওয়ালেটে <b>BEP20 USDT</b> চলে যাবে এবং BscScan প্রুফ পাবেন।\n\n"
        "⚠️ <i>প্রতিটি গিভঅ্যাওয়েতে এক অ্যাকাউন্ট ও এক ওয়ালেট থেকে একবারই ক্লেইম করা যাবে।</i>",
        parse_mode="HTML",
        reply_markup=user_bottom_menu_keyboard(),
    )


# ------------------------------------------------------------------
# Inline Home Callbacks (Always-Available Homepage Return)
# ------------------------------------------------------------------
@router.callback_query(F.data == "user:home")
async def cb_user_home(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    await callback.answer()
    await _send_home_screen(callback.message, admin)  # type: ignore[arg-type]


@router.callback_query(F.data.in_({"admin:home", "admin:cancel"}))
async def cb_admin_home(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await _cancel_wallet_pairing_if_active(admin=admin, repo=repo, baw_service=baw_service, state=state)
    await state.clear()
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return

    await callback.answer()
    text = _format_admin_home_text(admin)
    kb = admin_home_keyboard(
        is_owner=(admin.role == "OWNER"),
        is_wallet_connected=admin.is_wallet_connected,
    )
    await safe_edit_or_send(callback.message, text, reply_markup=kb)  # type: ignore[arg-type]
