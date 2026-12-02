"""Owner-only Multi-Admin management (/add_admin @username, /remove_admin @username, Inline Panel)."""

from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards import cancel_to_home_keyboard, owner_admins_keyboard
from bot.states import OwnerManageStates
from database.models import Admin
from database.repository import GiveawayRepository
from bot.validators import normalize_username

router = Router(name="owner")


def _format_admins_panel(admins: list[Admin]) -> str:
    lines = [
        "👥 <b>Manage Admins (Owner Only)</b>",
        "",
        "Add admins by their Telegram <code>@username</code>. The moment they start the bot, "
        "their Telegram <code>user_id</code> is auto-bound and the Admin Panel unlocks automatically.",
        "",
        "<b>Current Team:</b>",
    ]
    for adm in admins:
        role_badge = "👑 OWNER" if adm.role == "OWNER" else "🛡 ADMIN"
        handle = f"@{escape(adm.username)}" if adm.username else "<i>No username</i>"
        uid = f"<code>{adm.telegram_user_id}</code>" if adm.telegram_user_id else "<i>Pending /start</i>"
        wallet = "💼 Connected" if adm.is_wallet_connected else "⚪ No wallet"
        lines.append(f"• {role_badge} — {handle} ({uid}) | {wallet}")
    return "\n".join(lines)


@router.callback_query(F.data == "owner:admins")
async def cb_owner_admins(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER":
        await callback.answer("⛔ Owner access only.", show_alert=True)
        return

    await state.clear()
    await callback.answer()
    admins = await repo.list_active_admins()
    text = _format_admins_panel(admins)
    try:
        await callback.message.edit_text(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
            reply_markup=owner_admins_keyboard(admins),
        )
    except Exception:
        await callback.message.answer(  # type: ignore[union-attr]
            text,
            parse_mode="HTML",
            reply_markup=owner_admins_keyboard(admins),
        )


@router.callback_query(F.data == "owner:add_admin")
async def cb_owner_add_admin(
    callback: CallbackQuery,
    admin: Admin | None,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER":
        await callback.answer("⛔ Owner access only.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(OwnerManageStates.waiting_add_admin_username)
    await callback.message.edit_text(  # type: ignore[union-attr]
        "➕ <b>Add New Admin</b>\n\n"
        "Send the Telegram <code>@username</code> of the admin you want to add (e.g., <code>@johndoe</code>).\n"
        "When they press <code>/start</code>, their account will be auto-bound and Admin access will unlock.",
        parse_mode="HTML",
        reply_markup=cancel_to_home_keyboard(),
    )


@router.message(OwnerManageStates.waiting_add_admin_username)
async def msg_owner_add_admin_username(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER":
        await state.clear()
        return

    norm = normalize_username(message.text or "")
    if not norm:
        await message.answer(
            "❌ Invalid Telegram username. Please send a valid <code>@username</code> (5–32 letters/numbers/underscores).",
            parse_mode="HTML",
            reply_markup=cancel_to_home_keyboard(),
        )
        return

    added_admin, created = await repo.add_admin_by_username(norm, added_by_tg_id=message.from_user.id)  # type: ignore[union-attr]
    await state.clear()
    admins = await repo.list_active_admins()

    status_msg = (
        f"✅ Admin <b>@{escape(added_admin.username or norm)}</b> added!\n"
        f"Tell them to open this bot and tap <code>/start</code> to auto-bind their account."
        if created
        else f"ℹ️ <b>@{escape(norm)}</b> is already an active admin."
    )
    await message.answer(
        f"{status_msg}\n\n{_format_admins_panel(admins)}",
        parse_mode="HTML",
        reply_markup=owner_admins_keyboard(admins),
    )


@router.callback_query(F.data.startswith("owner:rem_admin:"))
async def cb_owner_remove_admin(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
) -> None:
    if not admin or admin.role != "OWNER":
        await callback.answer("⛔ Owner access only.", show_alert=True)
        return

    try:
        target_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    except ValueError:
        await callback.answer("Invalid admin ID.", show_alert=True)
        return

    ok, msg = await repo.remove_admin(target_id)
    await callback.answer(msg, show_alert=not ok)
    admins = await repo.list_active_admins()
    await callback.message.edit_text(  # type: ignore[union-attr]
        _format_admins_panel(admins),
        parse_mode="HTML",
        reply_markup=owner_admins_keyboard(admins),
    )


@router.message(Command("add_admin"))
async def cmd_add_admin(
    message: Message,
    command: CommandObject,
    admin: Admin | None,
    repo: GiveawayRepository,
) -> None:
    if not admin or admin.role != "OWNER":
        await message.answer("⛔ Only the Bot Owner can add admins.")
        return

    raw_arg = (command.args or "").strip()
    norm = normalize_username(raw_arg)
    if not norm:
        await message.answer(
            "Usage: <code>/add_admin @username</code>",
            parse_mode="HTML",
        )
        return

    added, created = await repo.add_admin_by_username(norm, added_by_tg_id=message.from_user.id)  # type: ignore[union-attr]
    admins = await repo.list_active_admins()
    note = (
        f"✅ Admin <b>@{escape(added.username or norm)}</b> added! They will auto-bind on /start."
        if created
        else f"ℹ️ <b>@{escape(norm)}</b> is already an active admin."
    )
    await message.answer(
        f"{note}\n\n{_format_admins_panel(admins)}",
        parse_mode="HTML",
        reply_markup=owner_admins_keyboard(admins),
    )


@router.message(Command("remove_admin"))
async def cmd_remove_admin(
    message: Message,
    command: CommandObject,
    admin: Admin | None,
    repo: GiveawayRepository,
) -> None:
    if not admin or admin.role != "OWNER":
        await message.answer("⛔ Only the Bot Owner can remove admins.")
        return

    raw_arg = (command.args or "").strip()
    norm = normalize_username(raw_arg)
    if not norm:
        await message.answer(
            "Usage: <code>/remove_admin @username</code>",
            parse_mode="HTML",
        )
        return

    ok, msg = await repo.remove_admin_by_username(norm)
    admins = await repo.list_active_admins()
    prefix = "✅" if ok else "⚠️"
    await message.answer(
        f"{prefix} {escape(msg)}\n\n{_format_admins_panel(admins)}",
        parse_mode="HTML",
        reply_markup=owner_admins_keyboard(admins),
    )
