"""Start, deep-link routing (?start=gw_<code>), Admin Home, and Persistent Bottom Reply Keyboard Handlers."""

from __future__ import annotations

from decimal import Decimal
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from blockchain.baw_service import BawWalletService, is_baw_bundle
from blockchain.bsc_service import BSCService
from bot.formatters import format_usd, safe_edit_or_send, short_address
from bot.handlers.giveaway_create import _format_channels_step_text
from bot.handlers.owner import _format_admins_panel
from bot.handlers.user_claim import open_giveaway_for_user
from bot.handlers.wallet import send_wallet_connect_qr_and_link
from bot.keyboards import (
    BTN_ACTIVE_GIVEAWAYS,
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
    giveaway_list_keyboard,
    normalize_menu_text,
    owner_admins_keyboard,
    public_giveaways_keyboard,
    user_bottom_menu_keyboard,
    wallet_connected_keyboard,
)
from bot.states import GiveawayCreateStates
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository

router = Router(name="start")

# Normalized button lookup tables (handles exact labels, emoji variants, and English/Bangla aliases)
_MAIN_MENU_LABELS = {
    normalize_menu_text(BTN_MAIN_MENU),
    "মূল মেনু",
    "🏠 main menu",
    "main menu",
    "🏠 admin menu",
}
_CREATE_GW_LABELS = {
    normalize_menu_text(BTN_CREATE_GIVEAWAY),
    "create giveaway",
}
_CONTROL_GW_LABELS = {
    normalize_menu_text(BTN_GIVEAWAY_CONTROL),
    "giveaway control",
}
_WALLET_LABELS = {
    normalize_menu_text(BTN_CONNECT_WALLET),
    normalize_menu_text(BTN_AGENT_WALLET),
    "connect agent wallet",
    "agent wallet",
    "💼 agent wallet (connected ✅)",
}
_MANAGE_ADMINS_LABELS = {
    normalize_menu_text(BTN_MANAGE_ADMINS),
    "manage admins",
}
_ACTIVE_GW_LABELS = {
    normalize_menu_text(BTN_ACTIVE_GIVEAWAYS),
    "active giveaways",
}
_MY_CLAIMS_LABELS = {
    normalize_menu_text(BTN_MY_CLAIMS),
    "my claims & status",
    "my status",
    "status",
}
_HOW_TO_CLAIM_LABELS = {
    normalize_menu_text(BTN_HOW_TO_CLAIM),
    "how to claim",
    "help",
}


def _format_admin_home_text(admin: Admin) -> str:
    role_label = "👑 Owner" if admin.role == "OWNER" else "🛡 Admin"
    if admin.is_wallet_connected and admin.wallet_address:
        wallet_line = f"🟢 Connected: <code>{escape(short_address(admin.wallet_address))}</code>"
    else:
        wallet_line = "🔴 Not Connected (Required before creating giveaways)"

    return (
        f"⚡ <b>Binance Web3 Giveaway Control Panel</b>\n\n"
        f"👤 <b>Role:</b> {role_label}\n"
        f"💼 <b>Agent Wallet:</b> {wallet_line}\n"
        f"🌐 <b>Network:</b> BNB Smart Chain (BEP20 USDT)\n\n"
        f"Use the bottom menu below to create giveaways, control live campaigns, or connect your Binance Agentic Wallet:"
    )


def _format_user_home_text() -> str:
    return (
        "🎁 <b>Welcome to the Binance Web3 Auto-Payout Giveaway Bot!</b>\n\n"
        "💵 <b>Payout Token:</b> BEP20 USDT (BNB Smart Chain)\n"
        "⚡ <b>Payout Speed:</b> Instant On-Chain Auto-Payout\n\n"
        "Use the bottom menu below to browse active giveaways, check your claim status, or open an official giveaway link from your channel."
    )


async def _send_home_screen(message: Message, admin: Admin | None) -> None:
    """Send Home screen and pin the persistent bottom ReplyKeyboardMarkup."""
    if admin is not None:
        await message.answer(
            _format_admin_home_text(admin),
            parse_mode="HTML",
            reply_markup=admin_bottom_menu_keyboard(
                is_owner=(admin.role == "OWNER"),
                is_wallet_connected=admin.is_wallet_connected,
            ),
        )
        return

    await message.answer(
        _format_user_home_text(),
        parse_mode="HTML",
        reply_markup=user_bottom_menu_keyboard(),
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
    state: FSMContext,
) -> None:
    await state.clear()
    payload = (command.args or "").strip()

    # Deep-link giveaway claim flow: /start gw_<public_code>
    if payload.startswith("gw_"):
        public_code = payload[3:].strip()
        if public_code:
            # Ensure persistent bottom keyboard is pinned for the user before showing giveaway card
            bottom_kb = (
                admin_bottom_menu_keyboard(
                    is_owner=(admin.role == "OWNER"),
                    is_wallet_connected=admin.is_wallet_connected,
                )
                if admin is not None
                else user_bottom_menu_keyboard()
            )
            await message.answer("🎁 Opening giveaway...", reply_markup=bottom_kb)
            await open_giveaway_for_user(
                message=message,
                bot=bot,
                repo=repo,
                public_code=public_code,
            )
            return

    await _send_home_screen(message, admin)


@router.message(Command("admin"))
async def cmd_admin(
    message: Message,
    admin: Admin | None,
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin:
        await message.answer(
            "⛔ You do not have Admin permissions.",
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
    state: FSMContext,
) -> None:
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
    await state.clear()
    if not admin:
        await message.answer(
            "⛔ Only authorized Admins can create giveaways.",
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
            header_note=(
                "⛔ <b>Step 1 — Agent Wallet Required!</b>\n"
                "You must connect your Binance Agentic Wallet before creating a giveaway."
            ),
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
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin:
        await message.answer(
            "⛔ Only authorized Admins can access Giveaway Control.",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    giveaways = await repo.list_admin_giveaways(admin.id, include_finished=False)
    heading = "📊 <b>Giveaway Control — Active &amp; Paused</b>"
    if not giveaways:
        text = f"{heading}\n\n<i>No active or paused giveaways found. Tap ➕ Create Giveaway below to launch one.</i>"
    else:
        text = f"{heading}\n\nSelect a giveaway below to view live analytics, add slots/usernames, pause/resume, or delete:"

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
            "ℹ️ Only Giveaway Admins connect a Binance Agentic Payout Wallet.\n"
            "Regular users just submit their BEP20 (BSC) address when claiming a giveaway!",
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
        )
        return

    engine_label = (
        "Binance Agentic Wallet (MPC Keyless)"
        if is_baw_bundle(admin.encrypted_agent_key)
        else "Web3 Bridge (AES-256)"
    )
    extra_id = (
        f"🆔 <b>Agent ID / Owner:</b> <code>{escape(admin.owner_wallet_address)}</code>\n"
        if admin.owner_wallet_address and admin.owner_wallet_address != admin.wallet_address
        else ""
    )
    text = (
        f"💼 <b>Binance Agent Wallet Status</b>\n\n"
        f"🟢 <b>Status:</b> Connected &amp; Ready\n"
        f"🔐 <b>Engine:</b> {engine_label}\n"
        f"🏦 <b>Payout Wallet (BEP20):</b>\n<code>{escape(admin.wallet_address)}</code>\n"
        f"{extra_id}"
        f"🌐 <b>Network:</b> BNB Smart Chain Mainnet (Chain ID: {settings.bsc_chain_id})\n"
        f"💵 <b>Token:</b> BEP20 USDT (<code>{escape(short_address(settings.usdt_contract_address))}</code>)\n\n"
        f"Deposit BEP20 USDT + a small amount of BNB for gas into your Payout Wallet to fund giveaways."
    )
    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=wallet_connected_keyboard(),
    )


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _MANAGE_ADMINS_LABELS))
async def msg_btn_manage_admins(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin or admin.role != "OWNER":
        await message.answer("⛔ Owner access only.")
        return

    admins = await repo.list_active_admins()
    await message.answer(
        _format_admins_panel(admins),
        parse_mode="HTML",
        reply_markup=owner_admins_keyboard(admins),
    )


@router.message(StateFilter("*"), F.text.func(lambda t: normalize_menu_text(t) in _ACTIVE_GW_LABELS))
async def msg_btn_active_giveaways(
    message: Message,
    bot: Bot,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    await state.clear()
    giveaways = await repo.list_public_active_giveaways(limit=10)
    if not giveaways:
        await message.answer(
            "🎁 <b>Active Public Giveaways</b>\n\n"
            "There are no public FCFS giveaways open right now.\n"
            "<i>If you have a channel link for a Priority Giveaway, open that link directly to claim!</i>",
            parse_mode="HTML",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    bot_username = await repo.cache.get_bot_username(bot)
    await message.answer(
        f"🎁 <b>Live Active Giveaways ({len(giveaways)})</b>\n\n"
        f"Tap any giveaway below to verify required channels and claim your instant BEP20 USDT reward:",
        parse_mode="HTML",
        reply_markup=public_giveaways_keyboard(giveaways, bot_username),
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
            "📊 <b>My Claims &amp; Status</b>\n\n"
            "You haven't claimed any giveaways yet.\n"
            "Tap <b>🎁 Active Giveaways</b> below or open a giveaway link from your channel to get started!",
            parse_mode="HTML",
            reply_markup=user_bottom_menu_keyboard(),
        )
        return

    paid_claims = [c for c in claims if c.status == "PAID"]
    total_usd = sum((Decimal(c.amount_usd) for c in paid_claims), Decimal("0"))
    base_url = settings.bscscan_base_url.rstrip("/")

    lines = [
        "📊 <b>My Claims &amp; Status</b>",
        f"🏆 <b>Total Paid Claims:</b> {len(paid_claims)}",
        f"💵 <b>Total Received:</b> <b>{format_usd(total_usd)}</b> (BEP20 USDT)",
        "",
        "<b>Recent Payouts:</b>",
    ]
    for idx, c in enumerate(claims[:10], start=1):
        status_icon = "✅" if c.status == "PAID" else ("⏳" if c.status == "PROCESSING" else "❌")
        amt = format_usd(c.amount_usd)
        if c.tx_hash:
            tx_part = f'<a href="{escape(base_url + "/tx/" + c.tx_hash)}">BscScan Tx</a>'
        else:
            tx_part = escape(c.status)
        lines.append(
            f"{idx}. {status_icon} Giveaway #{c.giveaway_id} — <b>{amt}</b> | "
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
        "ℹ️ <b>How to Claim BEP20 USDT Giveaways</b>\n\n"
        "1️⃣ Open a giveaway link from your channel (or tap <b>🎁 Active Giveaways</b> below).\n"
        "2️⃣ Join all required Telegram channels and tap <b>✅ Check &amp; Verify</b>.\n"
        "3️⃣ Tap <b>🎁 Claim Now — Your $X.XX</b> and paste your <b>BEP20 (BNB Smart Chain)</b> wallet address (`0x...`).\n"
        "4️⃣ Receive your <b>BEP20 USDT</b> payout automatically on-chain with a BscScan proof link!\n\n"
        "⚠️ <i>One claim per Telegram account and per wallet address per giveaway.</i>",
        parse_mode="HTML",
        reply_markup=user_bottom_menu_keyboard(),
    )


# ------------------------------------------------------------------
# Inline Admin Menu Callback (Preserved for inline back/cancel buttons)
# ------------------------------------------------------------------
@router.callback_query(F.data.in_({"admin:home", "admin:cancel"}))
async def cb_admin_home(
    callback: CallbackQuery,
    admin: Admin | None,
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    await callback.answer()
    text = _format_admin_home_text(admin)
    kb = admin_home_keyboard(
        is_owner=(admin.role == "OWNER"),
        is_wallet_connected=admin.is_wallet_connected,
    )
    await safe_edit_or_send(callback.message, text, reply_markup=kb)  # type: ignore[arg-type]
