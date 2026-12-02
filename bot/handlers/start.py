"""Start, deep-link routing (?start=gw_<code>), and Admin Panel Home handlers."""

from __future__ import annotations

from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import short_address
from bot.handlers.user_claim import open_giveaway_for_user
from bot.keyboards import admin_home_keyboard
from database.models import Admin
from database.repository import GiveawayRepository

router = Router(name="start")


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
        f"Choose an action below:"
    )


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
            await open_giveaway_for_user(
                message=message,
                bot=bot,
                repo=repo,
                public_code=public_code,
            )
            return

    # Admin / Owner Panel
    if admin is not None:
        await message.answer(
            _format_admin_home_text(admin),
            parse_mode="HTML",
            reply_markup=admin_home_keyboard(
                is_owner=(admin.role == "OWNER"),
                is_wallet_connected=admin.is_wallet_connected,
            ),
        )
        return

    # Normal user without a giveaway deep link
    await message.answer(
        "🎁 <b>Welcome to the Binance Web3 Auto-Payout Giveaway Bot!</b>\n\n"
        "To claim a <b>BEP20 USDT</b> reward, open an official giveaway link posted in your channel.",
        parse_mode="HTML",
    )


@router.message(Command("admin"))
async def cmd_admin(
    message: Message,
    admin: Admin | None,
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin:
        await message.answer("⛔ You do not have Admin permissions.")
        return

    await message.answer(
        _format_admin_home_text(admin),
        parse_mode="HTML",
        reply_markup=admin_home_keyboard(
            is_owner=(admin.role == "OWNER"),
            is_wallet_connected=admin.is_wallet_connected,
        ),
    )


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
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)  # type: ignore[union-attr]
    except Exception:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=kb)  # type: ignore[union-attr]
