"""Owner-only Multi-Admin management (/add_admin @username, /remove_admin @username, Inline Panel) — Bangla UI."""

from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import safe_edit_or_send
from bot.keyboards import cancel_to_home_keyboard, owner_admins_keyboard
from bot.states import OwnerManageStates
from bot.validators import normalize_username
from database.models import Admin
from database.repository import GiveawayRepository

router = Router(name="owner")


def _format_admins_panel(admins: list[Admin]) -> str:
    lines = [
        "👥 <b>অ্যাডমিন ম্যানেজমেন্ট (শুধুমাত্র ওনার)</b>",
        "",
        "যেকোনো ইউজারের <code>@username</code> দিয়ে অ্যাডমিন যোগ করুন। তিনি বট স্টার্ট করলেই অটোমেটিক তার অ্যাডমিন প্যানেল আনলক হয়ে যাবে।",
        "",
        "<b>বর্তমান টিম:</b>",
    ]
    for adm in admins:
        role_badge = "👑 ওনার" if adm.role == "OWNER" else "🛡 অ্যাডমিন"
        handle = f"@{escape(adm.username)}" if adm.username else "<i>ইউজারনেম নেই</i>"
        uid = f"<code>{adm.telegram_user_id}</code>" if adm.telegram_user_id else "<i>/start অপেক্ষায়</i>"
        wallet = "💼 ওয়ালেট কানেক্টেড" if adm.is_wallet_connected else "⚪ ওয়ালেট নেই"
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
        await callback.answer("⛔ এই অপশনটি শুধুমাত্র ওনারের জন্য।", show_alert=True)
        return

    await state.clear()
    await callback.answer()
    admins = await repo.list_active_admins()
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        _format_admins_panel(admins),
        reply_markup=owner_admins_keyboard(admins),
    )


@router.callback_query(F.data == "owner:add_admin")
async def cb_owner_add_admin(
    callback: CallbackQuery,
    admin: Admin | None,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER":
        await callback.answer("⛔ এই অপশনটি শুধুমাত্র ওনারের জন্য।", show_alert=True)
        return

    await callback.answer()
    await state.set_state(OwnerManageStates.waiting_add_admin_username)
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        "➕ <b>নতুন অ্যাডমিন যোগ করুন</b>\n\n"
        "যাকে অ্যাডমিন করতে চান তার টেলিগ্রাম <code>@username</code> পাঠান (যেমন: <code>@johndoe</code>)।\n"
        "তিনি বটে <code>/start</code> দিলেই তার অ্যাকাউন্ট অটো-বাইন্ড হয়ে যাবে।",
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
            "❌ সঠিক টেলিগ্রাম <code>@username</code> পাঠান (৫–৩২ অক্ষর)।",
            parse_mode="HTML",
            reply_markup=cancel_to_home_keyboard(),
        )
        return

    added_admin, created = await repo.add_admin_by_username(norm, added_by_tg_id=message.from_user.id)  # type: ignore[union-attr]
    await state.clear()
    admins = await repo.list_active_admins()

    status_msg = (
        f"✅ <b>@{escape(added_admin.username or norm)}</b> কে অ্যাডমিন হিসেবে যোগ করা হয়েছে!\n"
        f"তাকে বট ওপেন করে <code>/start</code> দিতে বলুন।"
        if created
        else f"ℹ️ <b>@{escape(norm)}</b> আগে থেকেই অ্যাক্টিভ অ্যাডমিন হিসেবে আছেন।"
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
        await callback.answer("⛔ এই অপশনটি শুধুমাত্র ওনারের জন্য।", show_alert=True)
        return

    try:
        target_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]
    except ValueError:
        await callback.answer("অবৈধ অ্যাডমিন আইডি।", show_alert=True)
        return

    ok, _ = await repo.remove_admin(target_id)
    await callback.answer("✅ অ্যাডমিন রিমুভ করা হয়েছে।" if ok else "⚠️ রিমুভ করা যায়নি।", show_alert=not ok)
    admins = await repo.list_active_admins()
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        _format_admins_panel(admins),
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
        await message.answer("⛔ শুধুমাত্র ওনার নতুন অ্যাডমিন যোগ করতে পারবেন।")
        return

    raw_arg = (command.args or "").strip()
    norm = normalize_username(raw_arg)
    if not norm:
        await message.answer("ব্যবহার: <code>/add_admin @username</code>", parse_mode="HTML")
        return

    added, created = await repo.add_admin_by_username(norm, added_by_tg_id=message.from_user.id)  # type: ignore[union-attr]
    admins = await repo.list_active_admins()
    note = (
        f"✅ <b>@{escape(added.username or norm)}</b> কে অ্যাডমিন হিসেবে যোগ করা হয়েছে।"
        if created
        else f"ℹ️ <b>@{escape(norm)}</b> আগে থেকেই অ্যাডমিন হিসেবে আছেন।"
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
        await message.answer("⛔ শুধুমাত্র ওনার অ্যাডমিন রিমুভ করতে পারবেন।")
        return

    raw_arg = (command.args or "").strip()
    norm = normalize_username(raw_arg)
    if not norm:
        await message.answer("ব্যবহার: <code>/remove_admin @username</code>", parse_mode="HTML")
        return

    ok, _ = await repo.remove_admin_by_username(norm)
    admins = await repo.list_active_admins()
    msg_text = f"✅ @{escape(norm)} কে রিমুভ করা হয়েছে।" if ok else f"⚠️ অ্যাক্টিভ অ্যাডমিন @{escape(norm)} পাওয়া যায়নি।"
    await message.answer(
        f"{msg_text}\n\n{_format_admins_panel(admins)}",
        parse_mode="HTML",
        reply_markup=owner_admins_keyboard(admins),
    )
