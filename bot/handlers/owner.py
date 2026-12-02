"""Owner-only Multi-Admin management (/add_admin @username, /remove_admin @username, Bottom Reply Menu) — Bangla UI."""

from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.keyboards import (
    BTN_OWNER_ADD_ADMIN,
    home_only_reply_keyboard,
    normalize_menu_text,
    owner_admins_reply_keyboard,
)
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


@router.message(
    OwnerManageStates.managing_admins,
    F.text.func(lambda t: normalize_menu_text(t) == normalize_menu_text(BTN_OWNER_ADD_ADMIN)),
)
async def msg_owner_add_admin_prompt(
    message: Message,
    admin: Admin | None,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER":
        await state.clear()
        return

    await state.set_state(OwnerManageStates.waiting_add_admin_username)
    await message.answer(
        "➕ <b>নতুন অ্যাডমিন যোগ করুন</b>\n\n"
        "যাকে অ্যাডমিন করতে চান তার টেলিগ্রাম <code>@username</code> পাঠান (যেমন: <code>@johndoe</code>)।\n"
        "তিনি বটে <code>/start</code> দিলেই তার অ্যাকাউন্ট অটো-বাইন্ড হয়ে যাবে।",
        parse_mode="HTML",
        reply_markup=home_only_reply_keyboard(placeholder="@username পাঠান..."),
    )


@router.message(
    OwnerManageStates.managing_admins,
    F.text.func(lambda t: (t or "").strip().startswith("🗑 রিমুভ ")),
)
async def msg_owner_remove_admin_btn(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER":
        await state.clear()
        return

    raw_target = (message.text or "").strip()[len("🗑 রিমুভ ") :].strip()
    ok = False
    if raw_target.startswith("ID:"):
        try:
            tg_id = int(raw_target[3:].strip())
            target_adm = await repo.get_admin_by_tg_id(tg_id)
            if target_adm:
                ok, _ = await repo.remove_admin(target_adm.id)
        except ValueError:
            ok = False
    else:
        norm = normalize_username(raw_target)
        if norm:
            ok, _ = await repo.remove_admin_by_username(norm)

    admins = await repo.list_active_admins()
    await state.set_state(OwnerManageStates.managing_admins)
    status_line = f"✅ <b>{escape(raw_target)}</b> কে অ্যাডমিন তালিকা থেকে রিমুভ করা হয়েছে।" if ok else "⚠️ এই অ্যাডমিনকে রিমুভ করা যায়নি।"
    await message.answer(
        f"{status_line}\n\n{_format_admins_panel(admins)}",
        parse_mode="HTML",
        reply_markup=owner_admins_reply_keyboard(admins),
    )


@router.message(OwnerManageStates.waiting_add_admin_username)
async def msg_owner_add_admin_username(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER" or not message.from_user:
        await state.clear()
        return

    norm = normalize_username(message.text or "")
    if not norm:
        await message.answer(
            "❌ সঠিক টেলিগ্রাম <code>@username</code> পাঠান (৫–৩২ অক্ষর)।",
            parse_mode="HTML",
            reply_markup=home_only_reply_keyboard(placeholder="@username পাঠান..."),
        )
        return

    added_admin, created = await repo.add_admin_by_username(norm, added_by_tg_id=message.from_user.id)
    await state.set_state(OwnerManageStates.managing_admins)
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
        reply_markup=owner_admins_reply_keyboard(admins),
    )


@router.message(Command("add_admin"))
async def cmd_add_admin(
    message: Message,
    command: CommandObject,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    if not admin or admin.role != "OWNER" or not message.from_user:
        await message.answer("⛔ শুধুমাত্র ওনার নতুন অ্যাডমিন যোগ করতে পারবেন।")
        return

    raw_arg = (command.args or "").strip()
    norm = normalize_username(raw_arg)
    if not norm:
        await message.answer("ব্যবহার: <code>/add_admin @username</code>", parse_mode="HTML")
        return

    added, created = await repo.add_admin_by_username(norm, added_by_tg_id=message.from_user.id)
    admins = await repo.list_active_admins()
    await state.set_state(OwnerManageStates.managing_admins)
    note = (
        f"✅ <b>@{escape(added.username or norm)}</b> কে অ্যাডমিন হিসেবে যোগ করা হয়েছে।"
        if created
        else f"ℹ️ <b>@{escape(norm)}</b> আগে থেকেই অ্যাডমিন হিসেবে আছেন।"
    )
    await message.answer(
        f"{note}\n\n{_format_admins_panel(admins)}",
        parse_mode="HTML",
        reply_markup=owner_admins_reply_keyboard(admins),
    )


@router.message(Command("remove_admin"))
async def cmd_remove_admin(
    message: Message,
    command: CommandObject,
    admin: Admin | None,
    repo: GiveawayRepository,
    state: FSMContext,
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
    await state.set_state(OwnerManageStates.managing_admins)
    msg_text = f"✅ @{escape(norm)} কে রিমুভ করা হয়েছে।" if ok else f"⚠️ অ্যাক্টিভ অ্যাডমিন @{escape(norm)} পাওয়া যায়নি।"
    await message.answer(
        f"{msg_text}\n\n{_format_admins_panel(admins)}",
        parse_mode="HTML",
        reply_markup=owner_admins_reply_keyboard(admins),
    )
