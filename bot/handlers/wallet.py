"""Binance Agentic Wallet (@binance/agentic-wallet / baw) QR + Link Pairing, Live Status & Disconnect Handlers."""

from __future__ import annotations

import asyncio
import logging
import uuid
from html import escape

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message

from blockchain.baw_service import BawCLIError, BawWalletService, BawWalletSettings, is_baw_bundle
from blockchain.bsc_service import BSCService
from blockchain.crypto import create_wallet_session_jwt, generate_session_nonce
from bot.formatters import format_usd, safe_edit_or_send, short_address
from bot.keyboards import (
    admin_bottom_menu_keyboard,
    admin_home_keyboard,
    wallet_connect_keyboard,
    wallet_connected_keyboard,
    wallet_disconnect_confirm_keyboard,
)
from bot.qr_utils import generate_qr_input_file
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository

logger = logging.getLogger(__name__)
router = Router(name="wallet")

# Keep strong references to background pairing verification tasks so GC never drops them
_PAIRING_TASKS: set[asyncio.Task] = set()


def _format_dev_mode_lines(settings: BawWalletSettings | None) -> list[str]:
    if settings is None:
        return ["⚙️ <b>Developer Mode:</b> <i>Check in Binance App (must be ON for auto-payouts)</i>"]
    ready, reason = settings.is_auto_payout_ready
    if ready:
        quota_note = (
            f" (Quota left: {settings.quota_left:.0f}/{settings.daily_limit:.0f})"
            if settings.daily_limit > 0
            else ""
        )
        return [f"⚙️ <b>Developer Mode:</b> 🟢 ON &amp; Ready{quota_note}"]
    return [
        f"⚙️ <b>Developer Mode:</b> 🔴 <b>{escape(reason)}</b>",
        "⚠️ <i>Turn ON Developer Mode in Binance Agentic Wallet so auto-payouts execute without manual prompts.</i>",
    ]


async def _send_web_bridge_fallback(
    target_message: Message,
    *,
    admin: Admin,
    settings: Settings,
    repo: GiveawayRepository,
    header_note: str | None = None,
) -> None:
    """Fallback FastAPI /connect-wallet Link + QR bridge when baw CLI is not installed locally."""
    if admin.telegram_user_id is None:
        await target_message.answer("⚠️ Unable to resolve your Telegram ID. Please run /start again.")
        return

    jti = uuid.uuid4().hex
    nonce = generate_session_nonce()
    jwt_token, issued_at, expires_at = create_wallet_session_jwt(
        secret_key=settings.jwt_secret_key,
        admin_db_id=admin.id,
        telegram_user_id=admin.telegram_user_id,
        username=admin.username,
        jti=jti,
        nonce=nonce,
        ttl_minutes=settings.wallet_session_ttl_minutes,
    )
    await repo.create_wallet_session(
        admin_id=admin.id,
        telegram_user_id=admin.telegram_user_id,
        telegram_username=admin.username,
        jti=jti,
        nonce=nonce,
        issued_at=issued_at,
        expires_at=expires_at,
    )
    connect_url = f"{settings.normalized_app_domain}/connect-wallet?token={jwt_token}"
    qr_photo = generate_qr_input_file(connect_url)
    prefix = f"{header_note}\n\n" if header_note else ""
    caption = (
        f"{prefix}"
        f"🔗 <b>Connect Binance Agent Wallet (Web Bridge)</b>\n\n"
        f"Scan this <b>QR Code</b> or tap the button below to connect your BSC wallet "
        f"(expires in {settings.wallet_session_ttl_minutes} min)."
    )
    await target_message.answer_photo(
        photo=qr_photo,
        caption=caption,
        parse_mode="HTML",
        reply_markup=wallet_connect_keyboard(connect_url),
    )


async def send_wallet_connect_qr_and_link(
    target_message: Message,
    *,
    bot: Bot,
    admin: Admin,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    header_note: str | None = None,
    force_new: bool = False,
) -> None:
    """Pair admin's real Binance Agentic Wallet via `@binance/agentic-wallet` (baw) QR + Link."""
    if admin.telegram_user_id is None:
        await target_message.answer("⚠️ Unable to resolve your Telegram ID. Please run /start again.")
        return

    # If @binance/agentic-wallet CLI is not installed in a bare local dev env, fall back cleanly
    if not baw_service.is_available():
        logger.warning("baw CLI unavailable — falling back to FastAPI /connect-wallet bridge.")
        await _send_web_bridge_fallback(
            target_message,
            admin=admin,
            settings=settings,
            repo=repo,
            header_note=header_note,
        )
        return

    try:
        pairing = await baw_service.start_admin_pairing(
            admin.id,
            stored_bundle=admin.encrypted_agent_key,
            force_new=force_new,
        )
    except Exception as exc:
        logger.error("baw start_admin_pairing failed for admin_id=%s: %s", admin.id, exc)
        await target_message.answer(
            f"❌ <b>Unable to start Binance Agentic Wallet pairing</b>\n\n"
            f"Reason: <code>{escape(str(exc)[:260])}</code>\n\n"
            f"Please try again in a moment.",
            parse_mode="HTML",
            reply_markup=admin_home_keyboard(
                is_owner=(admin.role == "OWNER"),
                is_wallet_connected=admin.is_wallet_connected,
            ),
        )
        return

    # Already connected in baw -> immediately sync & report status
    if pairing.already_connected and pairing.wallet_address:
        try:
            connected = await baw_service.fetch_connected_wallet(
                admin.id, stored_bundle=admin.encrypted_agent_key
            )
            await repo.bind_admin_baw_wallet(
                admin_id=admin.id,
                wallet_address=connected.wallet_address,
                encrypted_bundle=connected.encrypted_bundle,
                agent_id_name=connected.agent_id_name,
            )
            usdt_bal, bnb_bal, decimals = await bsc_service.get_balances(connected.wallet_address)
            dev_lines = "\n".join(_format_dev_mode_lines(connected.settings))
            agent_line = (
                f"🆔 <b>Agent ID:</b> <code>{escape(connected.agent_id_name)}</code>\n"
                if connected.agent_id_name
                else ""
            )
            await target_message.answer(
                f"✅ <b>Binance Agentic Wallet Already Connected:</b> <code>{escape(short_address(connected.wallet_address))}</code>\n\n"
                f"🏦 <b>BSC Payout Wallet (BEP20):</b>\n<code>{escape(connected.wallet_address)}</code>\n"
                f"{agent_line}"
                f"💵 <b>BEP20 USDT:</b> <b>{format_usd(usdt_bal)}</b> ({decimals} decimals)\n"
                f"⛽ <b>BNB (Gas):</b> <b>{bnb_bal:.6f} BNB</b>\n"
                f"{dev_lines}",
                parse_mode="HTML",
                reply_markup=wallet_connected_keyboard(),
            )
            return
        except Exception as exc:
            logger.warning("Already-connected refresh failed, restarting fresh pairing: %s", exc)
            pairing = await baw_service.start_admin_pairing(admin.id, force_new=True)

    # Send real Binance Agentic Wallet QR Code PNG + clickable Inline URL button
    qr_photo = generate_qr_input_file(pairing.url_for_web, filename="binance_agentic_wallet_qr.png")
    prefix = f"{header_note}\n\n" if header_note else ""
    code_line = (
        f"🔑 <b>Pairing Code:</b> <code>{escape(pairing.pairing_code)}</code>\n"
        if pairing.pairing_code
        else ""
    )
    caption = (
        f"{prefix}"
        f"🔗 <b>Connect Binance Agentic Wallet (MPC Keyless)</b>\n\n"
        f"1️⃣ Scan this <b>QR Code</b> with your <b>Binance App</b> (or tap <b>🌐 Open Wallet Connect Page</b> below)\n"
        f"2️⃣ Approve the Binance Agentic Wallet pairing request\n"
        f"3️⃣ Enable <b>Developer Mode</b> in Binance Agentic Wallet for automatic BEP20 USDT payouts\n\n"
        f"{code_line}"
        f"🛡️ <b>100% Keyless MPC Security:</b> No private keys or seed phrases are ever requested or stored.\n"
        f"⏳ <i>Waiting for your approval in the Binance App (expires in ~5 minutes)...</i>"
    )

    await target_message.answer_photo(
        photo=qr_photo,
        caption=caption,
        parse_mode="HTML",
        reply_markup=wallet_connect_keyboard(pairing.url_for_web),
    )

    # Spawn background verification task bound to this admin's pairing nonce
    pairing_nonce = baw_service.bump_pairing_nonce(admin.id)
    chat_id = admin.telegram_user_id
    is_owner = admin.role == "OWNER"

    async def _background_verify() -> None:
        try:
            connected = await baw_service.verify_pairing(admin.id, pairing.qr_code_id, pairing_nonce)
            if connected is None:
                return  # Superseded by a newer connect/disconnect action

            await repo.bind_admin_baw_wallet(
                admin_id=admin.id,
                wallet_address=connected.wallet_address,
                encrypted_bundle=connected.encrypted_bundle,
                agent_id_name=connected.agent_id_name,
            )

            bal_lines = ""
            try:
                usdt_bal, bnb_bal, decimals = await bsc_service.get_balances(connected.wallet_address)
                bal_lines = (
                    f"💵 <b>Verified BEP20 USDT:</b> <b>{format_usd(usdt_bal)}</b> ({decimals} decimals)\n"
                    f"⛽ <b>Verified BNB (Gas):</b> <b>{bnb_bal:.6f} BNB</b>\n"
                )
            except Exception as bal_exc:
                logger.warning("Could not fetch balances right after baw pairing: %s", bal_exc)

            dev_lines = "\n".join(_format_dev_mode_lines(connected.settings))
            agent_line = (
                f"🆔 <b>Agent ID:</b> <code>{escape(connected.agent_id_name)}</code>\n"
                if connected.agent_id_name
                else ""
            )

            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"✅ <b>Binance Agentic Wallet Connected:</b> <code>{escape(short_address(connected.wallet_address))}</code>\n\n"
                    f"🏦 <b>Payout Wallet (BEP20):</b>\n<code>{escape(connected.wallet_address)}</code>\n"
                    f"{agent_line}"
                    f"🌐 <b>Network:</b> BNB Smart Chain Mainnet (Chain ID: {settings.bsc_chain_id})\n"
                    f"{bal_lines}"
                    f"{dev_lines}\n\n"
                    f"Fund your wallet with <b>BEP20 USDT</b> + <b>BNB</b> for gas, then tap <b>➕ Create Giveaway</b> in the bottom menu."
                ),
                parse_mode="HTML",
                reply_markup=admin_bottom_menu_keyboard(is_owner=is_owner, is_wallet_connected=True),
            )
        except Exception as exc:
            if baw_service.current_pairing_nonce(admin.id) != pairing_nonce:
                return
            err_msg = str(exc)
            friendly = (
                "⏳ <b>Binance Wallet pairing link expired.</b>\nTap <b>🔗 Connect Agent Wallet</b> to generate a fresh QR code."
                if ("expired" in err_msg.lower() or "QR_CODE_EXPIRED" in err_msg)
                else f"❌ <b>Binance Agentic Wallet pairing failed:</b>\n<code>{escape(err_msg[:220])}</code>"
            )
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=friendly,
                    parse_mode="HTML",
                    reply_markup=admin_home_keyboard(is_owner=is_owner, is_wallet_connected=False),
                )
            except Exception:
                pass

    task = asyncio.create_task(_background_verify(), name=f"baw-verify-admin-{admin.id}")
    _PAIRING_TASKS.add(task)
    task.add_done_callback(_PAIRING_TASKS.discard)


@router.callback_query(F.data == "wallet:menu")
async def cb_wallet_menu(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    await callback.answer()
    if not admin.is_wallet_connected or not admin.wallet_address:
        await send_wallet_connect_qr_and_link(
            callback.message,  # type: ignore[arg-type]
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
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        text,
        reply_markup=wallet_connected_keyboard(),
    )


@router.callback_query(F.data == "wallet:connect")
async def cb_wallet_reconnect(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return
    await callback.answer("Generating fresh Binance Agentic Wallet QR & link...")
    await send_wallet_connect_qr_and_link(
        callback.message,  # type: ignore[arg-type]
        bot=bot,
        admin=admin,
        settings=settings,
        repo=repo,
        bsc_service=bsc_service,
        baw_service=baw_service,
        header_note="🔄 <b>Reconnect / Switch Binance Agentic Wallet</b>",
        force_new=True,
    )


@router.callback_query(F.data == "wallet:check_balance")
async def cb_wallet_check_balance(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
) -> None:
    if not admin or not admin.is_wallet_connected or not admin.wallet_address:
        await callback.answer("⚠️ No connected wallet found.", show_alert=True)
        return

    await callback.answer("Querying BSC Mainnet & Binance Agentic Wallet...")
    try:
        usdt_bal, bnb_bal, decimals = await bsc_service.get_balances(admin.wallet_address)
    except Exception as exc:
        await callback.message.answer(  # type: ignore[union-attr]
            f"❌ Failed to query BSC balance: <code>{escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    dev_status_block = ""
    if is_baw_bundle(admin.encrypted_agent_key) and baw_service.is_available():
        try:
            connected = await baw_service.fetch_connected_wallet(
                admin.id, stored_bundle=admin.encrypted_agent_key
            )
            await repo.update_admin_encrypted_bundle(admin.id, connected.encrypted_bundle)
            dev_status_block = "\n" + "\n".join(_format_dev_mode_lines(connected.settings))
        except BawCLIError as exc:
            if exc.is_session_expired:
                dev_status_block = (
                    "\n⚠️ <b>Binance Session Expired!</b> Tap <b>🔗 Reconnect / Switch Agent Wallet</b> to pair again."
                )
            else:
                dev_status_block = f"\n⚠️ <b>Wallet Settings Check:</b> <code>{escape(str(exc)[:160])}</code>"

    text = (
        f"💰 <b>Live BSC Mainnet Wallet Balance</b>\n\n"
        f"🏦 <b>Payout Wallet:</b>\n<code>{escape(admin.wallet_address)}</code>\n\n"
        f"💵 <b>BEP20 USDT:</b> <b>{format_usd(usdt_bal)}</b> ({decimals} decimals verified)\n"
        f"⛽ <b>BNB (Gas):</b> <b>{bnb_bal:.6f} BNB</b>"
        f"{dev_status_block}"
    )
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        text,
        reply_markup=wallet_connected_keyboard(),
    )


@router.callback_query(F.data == "wallet:disconnect_confirm")
async def cb_wallet_disconnect_confirm(callback: CallbackQuery, admin: Admin | None) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return
    await callback.answer()
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        "⚠️ <b>Disconnect Agent Wallet?</b>\n\n"
        "If you disconnect, your active giveaways will not be able to send payouts until you reconnect a wallet.",
        reply_markup=wallet_disconnect_confirm_keyboard(),
    )


@router.callback_query(F.data == "wallet:disconnect_yes")
async def cb_wallet_disconnect_yes(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return
    await baw_service.signout_admin(admin.id)
    updated = await repo.disconnect_admin_wallet(admin.id)
    await callback.answer("Wallet disconnected & signed out.")
    if updated:
        await callback.message.answer(  # type: ignore[union-attr]
            "🔌 <b>Agent Wallet Disconnected.</b> Generating a fresh Binance Agentic Wallet pairing QR...",
            parse_mode="HTML",
            reply_markup=admin_bottom_menu_keyboard(
                is_owner=(updated.role == "OWNER"),
                is_wallet_connected=False,
            ),
        )
        await send_wallet_connect_qr_and_link(
            callback.message,  # type: ignore[arg-type]
            bot=bot,
            admin=updated,
            settings=settings,
            repo=repo,
            bsc_service=bsc_service,
            baw_service=baw_service,
            header_note="🔌 <b>Connect a new Binance Agentic Wallet below when ready:</b>",
            force_new=True,
        )
