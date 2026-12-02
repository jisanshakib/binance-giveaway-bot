"""Strict InlineKeyboardMarkup builders for ALL Admin & User interactions (zero Reply Keyboards)."""

from __future__ import annotations

from typing import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.formatters import format_usd
from database.models import Admin, Giveaway


def admin_home_keyboard(*, is_owner: bool, is_wallet_connected: bool) -> InlineKeyboardMarkup:
    wallet_btn_text = "💼 Agent Wallet (Connected ✅)" if is_wallet_connected else "🔗 Connect Agent Wallet"
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="➕ Create Giveaway", callback_data="gw_create:start")],
        [InlineKeyboardButton(text="📊 Giveaway Control", callback_data="gw_ctrl:list:active")],
        [InlineKeyboardButton(text=wallet_btn_text, callback_data="wallet:menu")],
    ]
    if is_owner:
        rows.append([InlineKeyboardButton(text="👥 Manage Admins", callback_data="owner:admins")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def wallet_connect_keyboard(connect_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🌐 Open Wallet Connect Page", url=connect_url)],
            [InlineKeyboardButton(text="🔄 Refresh Wallet Status", callback_data="wallet:menu")],
            [InlineKeyboardButton(text="🏠 Admin Menu", callback_data="admin:home")],
        ]
    )


def wallet_connected_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 Check Live USDT & BNB Balance", callback_data="wallet:check_balance")],
            [InlineKeyboardButton(text="🔗 Reconnect / Switch Agent Wallet", callback_data="wallet:connect")],
            [InlineKeyboardButton(text="🔌 Disconnect Wallet", callback_data="wallet:disconnect_confirm")],
            [InlineKeyboardButton(text="🏠 Admin Menu", callback_data="admin:home")],
        ]
    )


def wallet_disconnect_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Yes, Disconnect Wallet", callback_data="wallet:disconnect_yes")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="wallet:menu")],
        ]
    )


def owner_admins_keyboard(admins: Sequence[Admin]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="➕ Add Admin (@username)", callback_data="owner:add_admin")],
    ]
    for adm in admins:
        if adm.role == "OWNER":
            continue
        label = f"@{adm.username}" if adm.username else f"ID:{adm.telegram_user_id}"
        bound_tag = "✅" if adm.telegram_user_id else "⏳ Pending"
        wallet_tag = "💼" if adm.is_wallet_connected else "⚪"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Remove {label} ({bound_tag} {wallet_tag})",
                    callback_data=f"owner:rem_admin:{adm.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="🏠 Admin Menu", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_to_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data="admin:cancel")]]
    )


# ------------------------------------------------------------------
# Giveaway Creation (6-Step FSM) Keyboards
# ------------------------------------------------------------------
def create_channels_keyboard(*, has_channels: bool, all_verified: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if has_channels:
        rows.append(
            [InlineKeyboardButton(text="✅ Check Bot Admin Status", callback_data="gw_create:check_channels")]
        )
        if all_verified:
            rows.append(
                [InlineKeyboardButton(text="➡️ Continue to Mode Selection", callback_data="gw_create:next_mode")]
            )
        rows.append([InlineKeyboardButton(text="🗑 Clear Added Channels", callback_data="gw_create:clear_channels")])
    rows.append([InlineKeyboardButton(text="❌ Cancel", callback_data="admin:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def create_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚡ FCFS", callback_data="gw_create:mode:FCFS"),
                InlineKeyboardButton(text="⭐ Priority", callback_data="gw_create:mode:PRIORITY"),
            ],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="admin:cancel")],
        ]
    )


def priority_usernames_keyboard(*, count: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if count > 0:
        rows.append(
            [InlineKeyboardButton(text=f"✅ Done & Continue ({count} users)", callback_data="gw_create:priority_done")]
        )
        rows.append([InlineKeyboardButton(text="🗑 Clear Username List", callback_data="gw_create:priority_clear")])
    rows.append([InlineKeyboardButton(text="❌ Cancel", callback_data="admin:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def prelaunch_balance_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 Check Payment Wallet Balance", callback_data="gw_create:check_balance")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="admin:cancel")],
        ]
    )


def launched_giveaway_keyboard(gw_id: int, share_link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Open Giveaway Link", url=share_link)],
            [InlineKeyboardButton(text="📊 Open Giveaway Control", callback_data=f"gw_ctrl:view:{gw_id}")],
            [InlineKeyboardButton(text="🏠 Admin Menu", callback_data="admin:home")],
        ]
    )


# ------------------------------------------------------------------
# Live Giveaway Control Keyboards
# ------------------------------------------------------------------
def giveaway_list_keyboard(giveaways: Sequence[Giveaway], *, include_finished: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    status_icons = {"ACTIVE": "🟢", "PAUSED": "⏸", "COMPLETED": "🏁", "DELETED": "🗑"}
    mode_icons = {"FCFS": "⚡", "PRIORITY": "⭐"}
    for gw in giveaways:
        s_icon = status_icons.get(gw.status, "•")
        m_icon = mode_icons.get(gw.mode, "")
        label = (
            f"{s_icon} {m_icon} #{gw.id} {gw.title[:18]} "
            f"({gw.claimed_slots}/{gw.total_slots} • {format_usd(gw.reward_amount_usd)})"
        )
        rows.append([InlineKeyboardButton(text=label, callback_data=f"gw_ctrl:view:{gw.id}")])

    toggle_cb = "gw_ctrl:list:active" if include_finished else "gw_ctrl:list:all"
    toggle_text = "🔍 Show Active/Paused Only" if include_finished else "📜 Show All (Incl. Completed)"
    rows.append([InlineKeyboardButton(text=toggle_text, callback_data=toggle_cb)])
    rows.append([InlineKeyboardButton(text="🏠 Admin Menu", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def giveaway_control_keyboard(gw: Giveaway) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if gw.status in ("ACTIVE", "PAUSED"):
        if gw.mode == "FCFS":
            rows.append([InlineKeyboardButton(text="➕ Add More Slots", callback_data=f"gw_ctrl:add_slots:{gw.id}")])
        else:
            rows.append([InlineKeyboardButton(text="➕ Add Usernames", callback_data=f"gw_ctrl:add_users:{gw.id}")])

        if gw.status == "ACTIVE":
            rows.append([InlineKeyboardButton(text="⏸ Pause Giveaway", callback_data=f"gw_ctrl:toggle:{gw.id}")])
        else:
            rows.append([InlineKeyboardButton(text="▶️ Resume Giveaway", callback_data=f"gw_ctrl:toggle:{gw.id}")])

        rows.append([InlineKeyboardButton(text="📢 Get Shareable Post", callback_data=f"gw_ctrl:share:{gw.id}")])
        rows.append([InlineKeyboardButton(text="🗑 Delete Giveaway", callback_data=f"gw_ctrl:del_ask:{gw.id}")])

    rows.append([InlineKeyboardButton(text="🔄 Refresh Stats", callback_data=f"gw_ctrl:refresh:{gw.id}")])
    rows.append([InlineKeyboardButton(text="⬅️ Back to Giveaways", callback_data="gw_ctrl:list:active")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recheck_add_slots_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Recheck & Add Slots", callback_data=f"gw_ctrl:recheck_slots:{gw_id}")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data=f"gw_ctrl:view:{gw_id}")],
        ]
    )


def add_priority_usernames_keyboard(gw_id: int, count: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if count > 0:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ Verify Balance & Add ({count} users)",
                    callback_data=f"gw_ctrl:commit_users:{gw_id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="❌ Cancel", callback_data=f"gw_ctrl:view:{gw_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recheck_add_usernames_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Recheck & Add Usernames", callback_data=f"gw_ctrl:recheck_users:{gw_id}")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data=f"gw_ctrl:view:{gw_id}")],
        ]
    )


def delete_confirm_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Yes, Delete Permanently", callback_data=f"gw_ctrl:del_yes:{gw_id}")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data=f"gw_ctrl:view:{gw_id}")],
        ]
    )


# ------------------------------------------------------------------
# User Join & Claim Flow Keyboards (Strict Inline Keyboard Rules)
# ------------------------------------------------------------------
def user_join_channels_keyboard(gw: Giveaway) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for idx, ch in enumerate(gw.required_channels or [], start=1):
        title = (ch.get("title") or "").strip()
        invite_link = ch.get("invite_link") or (
            f"https://t.me/{ch['username'].lstrip('@')}" if ch.get("username") else None
        )
        btn_label = f"📢 Join Channel {idx}" + (f" — {title[:22]}" if title else "")
        if invite_link:
            rows.append([InlineKeyboardButton(text=btn_label, url=invite_link)])
    rows.append([InlineKeyboardButton(text="✅ Check & Verify", callback_data=f"claim:verify:{gw.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_claim_now_keyboard(gw: Giveaway) -> InlineKeyboardMarkup:
    amount_str = format_usd(gw.reward_amount_usd)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎁 Claim Now — Your {amount_str}",
                    callback_data=f"claim:start:{gw.id}",
                )
            ]
        ]
    )


def user_cancel_claim_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data=f"claim:cancel:{gw_id}")]]
    )
