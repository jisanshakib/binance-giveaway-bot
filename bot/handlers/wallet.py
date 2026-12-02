"""Binance Agent Wallet Connect (Link + QR Code), Live Balance Check, and Disconnect Handlers."""

from __future__ import annotations

import uuid
from decimal import Decimal
from html import escape

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

from blockchain.bsc_service import BSCService
from bot.formatters import format_usd, safe_edit_or_send, short_address
from bot.keyboards import (
    wallet_connect_keyboard,
    wallet_connected_keyboard,
    wallet_disconnect_confirm_keyboard,
)
from bot.qr_utils import generate_qr_input_file
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository
from blockchain.crypto import create_wallet_session_jwt, generate_session_nonce

router = Router(name="wallet")


async def send_wallet_connect_qr_and_link(
    target_message: Message,
    *,
    admin: Admin,
    settings: Settings,
    repo: GiveawayRepository,
    header_note: str | None = None,
) -> None:
    """Generate a unique single-use JWT session link + crisp QR Code PNG and send both to the admin."""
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
        f"🔗 <b>Connect Binance Agent Wallet</b>\n\n"
        f"Scan this <b>QR Code</b> inside your <b>Binance Web3 Wallet</b> (or tap the button below) to securely "
        f"authorize your BSC BEP20 USDT Agent Payout Wallet.\n\n"
        f"🛡️ <b>High-Security Protections:</b>\n"
        f"• Single-use signed session (expires in {settings.wallet_session_ttl_minutes} min; prior links invalidated)\n"
        f"• Strict BNB Smart Chain (Chain ID 56) &amp; EIP-191 signature verification\n"
        f"• Agent Payout Key encrypted with AES-256-GCM at rest\n"
        f"• Never paste private keys into Telegram chat!"
    )

    await target_message.answer_photo(
        photo=qr_photo,
        caption=caption,
        parse_mode="HTML",
        reply_markup=wallet_connect_keyboard(connect_url),
    )


@router.callback_query(F.data == "wallet:menu")
async def cb_wallet_menu(
    callback: CallbackQuery,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return

    await callback.answer()
    if not admin.is_wallet_connected or not admin.wallet_address:
        await send_wallet_connect_qr_and_link(
            callback.message,  # type: ignore[arg-type]
            admin=admin,
            settings=settings,
            repo=repo,
        )
        return

    text = (
        f"💼 <b>Binance Agent Wallet Status</b>\n\n"
        f"🟢 <b>Status:</b> Connected &amp; Ready\n"
        f"🏦 <b>Payout Wallet (BEP20):</b>\n<code>{escape(admin.wallet_address)}</code>\n"
        f"🔐 <b>Authorized By:</b> <code>{escape(short_address(admin.owner_wallet_address or admin.wallet_address))}</code>\n"
        f"🌐 <b>Network:</b> BNB Smart Chain Mainnet (Chain ID: {settings.bsc_chain_id})\n"
        f"💵 <b>Token:</b> BEP20 USDT (<code>{escape(short_address(settings.usdt_contract_address))}</code>)\n\n"
        f"Deposit BEP20 USDT + a small amount of BNB for gas into your Payout Wallet to fund giveaways."
    )
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
            reply_markup=wallet_connected_keyboard(),
        )
    except Exception:
        await callback.message.answer(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
            reply_markup=wallet_connected_keyboard(),
        )


@router.callback_query(F.data == "wallet:connect")
async def cb_wallet_reconnect(
    callback: CallbackQuery,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return
    await callback.answer("Generating fresh QR & connect link...")
    await send_wallet_connect_qr_and_link(
        callback.message,  # type: ignore[arg-type]
        admin=admin,
        settings=settings,
        repo=repo,
        header_note="🔄 <b>Reconnect / Switch Agent Wallet</b>",
    )


@router.callback_query(F.data == "wallet:check_balance")
async def cb_wallet_check_balance(
    callback: CallbackQuery,
    admin: Admin | None,
    bsc_service: BSCService,
) -> None:
    if not admin or not admin.is_wallet_connected or not admin.wallet_address:
        await callback.answer("⚠️ No connected wallet found.", show_alert=True)
        return

    await callback.answer("Querying BSC Mainnet...")
    try:
        usdt_bal, bnb_bal, decimals = await bsc_service.get_balances(admin.wallet_address)
    except Exception as exc:
        await callback.message.answer(  # type: ignore[union-attr]
            f"❌ Failed to query BSC balance: <code>{escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    text = (
        f"💰 <b>Live BSC Mainnet Wallet Balance</b>\n\n"
        f"🏦 <b>Payout Wallet:</b>\n<code>{escape(admin.wallet_address)}</code>\n\n"
        f"💵 <b>BEP20 USDT:</b> <b>{format_usd(usdt_bal)}</b> ({decimals} decimals verified)\n"
        f"⛽ <b>BNB (Gas):</b> <b>{bnb_bal:.6f} BNB</b>"
    )
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
            reply_markup=wallet_connected_keyboard(),
        )
    except Exception:
        await callback.message.answer(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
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
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
) -> None:
    if not admin:
        await callback.answer("⛔ Admin access required.", show_alert=True)
        return
    updated = await repo.disconnect_admin_wallet(admin.id)
    await callback.answer("Wallet disconnected.")
    if updated:
        await send_wallet_connect_qr_and_link(
            callback.message,  # type: ignore[arg-type]
            admin=updated,
            settings=settings,
            repo=repo,
            header_note="🔌 <b>Agent Wallet Disconnected.</b> Connect a new wallet below when ready:",
        )
