"""Persistent bottom ReplyKeyboardMarkup menus + per-item InlineKeyboardMarkup builders (Bangla UI)."""

from __future__ import annotations

from typing import Sequence

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from bot.formatters import format_usd
from database.models import Admin, Giveaway

# ------------------------------------------------------------------
# Persistent Bottom Reply Keyboard Labels (Bangla UI)
# ------------------------------------------------------------------
BTN_CREATE_GIVEAWAY = "➕ গিভঅ্যাওয়ে তৈরি করুন"
BTN_GIVEAWAY_CONTROL = "📊 গিভঅ্যাওয়ে কন্ট্রোল"
BTN_CONNECT_WALLET = "🔗 ওয়ালেট কানেক্ট করুন"
BTN_AGENT_WALLET = "💼 আমার ওয়ালেট"
BTN_ADD_EVENT_BANNER = "🖼 অ্যাড ইভেন্ট ব্যানার"
BTN_MANAGE_ADMINS = "👥 অ্যাডমিন ম্যানেজ"
BTN_MY_CLAIMS = "📊 আমার ক্লেইম ও স্ট্যাটাস"
BTN_HOW_TO_CLAIM = "ℹ️ কীভাবে ক্লেইম করবেন"
BTN_MAIN_MENU = "🏠 মূল মেনু"


def normalize_menu_text(raw: str | None) -> str:
    """Normalize bottom reply keyboard text for resilient matching."""
    return " ".join((raw or "").strip().lower().split())


def admin_bottom_menu_keyboard(*, is_owner: bool, is_wallet_connected: bool) -> ReplyKeyboardMarkup:
    """Persistent stacked bottom menu for Owner & Admins (always visible below input box)."""
    wallet_label = BTN_AGENT_WALLET if is_wallet_connected else BTN_CONNECT_WALLET
    rows: list[list[KeyboardButton]] = [
        [KeyboardButton(text=BTN_CREATE_GIVEAWAY)],
        [
            KeyboardButton(text=BTN_GIVEAWAY_CONTROL),
            KeyboardButton(text=wallet_label),
        ],
    ]
    if is_owner:
        rows.append(
            [
                KeyboardButton(text=BTN_ADD_EVENT_BANNER),
                KeyboardButton(text=BTN_MANAGE_ADMINS),
            ]
        )
    else:
        rows.append([KeyboardButton(text=BTN_ADD_EVENT_BANNER)])
    rows.append([KeyboardButton(text=BTN_MAIN_MENU)])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="নিচের মেনু থেকে একটি অপশন বেছে নিন...",
    )


def user_bottom_menu_keyboard() -> ReplyKeyboardMarkup:
    """Persistent stacked bottom menu for Regular Users (giveaways are accessed via shared channel links)."""
    rows: list[list[KeyboardButton]] = [
        [
            KeyboardButton(text=BTN_MY_CLAIMS),
            KeyboardButton(text=BTN_HOW_TO_CLAIM),
        ],
        [KeyboardButton(text=BTN_MAIN_MENU)],
    ]
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="নিচের মেনু থেকে একটি অপশন বেছে নিন...",
    )


def admin_home_keyboard(*, is_owner: bool, is_wallet_connected: bool) -> InlineKeyboardMarkup:
    wallet_btn_text = "💼 ওয়ালেট (কানেক্টেড ✅)" if is_wallet_connected else "🔗 ওয়ালেট কানেক্ট করুন"
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="➕ গিভঅ্যাওয়ে তৈরি করুন", callback_data="gw_create:start")],
        [InlineKeyboardButton(text="📊 গিভঅ্যাওয়ে কন্ট্রোল", callback_data="gw_ctrl:list:active")],
        [InlineKeyboardButton(text=wallet_btn_text, callback_data="wallet:menu")],
        [InlineKeyboardButton(text=BTN_ADD_EVENT_BANNER, callback_data="admin:event_banner")],
    ]
    if is_owner:
        rows.append([InlineKeyboardButton(text="👥 অ্যাডমিন ম্যানেজ", callback_data="owner:admins")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def event_banner_keyboard(*, has_banner: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if has_banner:
        rows.append([InlineKeyboardButton(text="🗑 ব্যানার মুছে ফেলুন", callback_data="admin:event_banner:clear")])
    rows.append([InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def wallet_connect_keyboard(connect_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🌐 ওয়ালেট কানেক্ট পেজ খুলুন", url=connect_url)],
            [InlineKeyboardButton(text="🔄 স্ট্যাটাস রিফ্রেশ করুন", callback_data="wallet:menu")],
            [InlineKeyboardButton(text="❌ ক্যানসেল", callback_data="wallet:connect_cancel")],
        ]
    )


def wallet_connected_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 লাইভ USDT ও BNB ব্যালেন্স", callback_data="wallet:check_balance")],
            [InlineKeyboardButton(text="🔄 ওয়ালেট পরিবর্তন / রিকানেক্ট", callback_data="wallet:connect")],
            [InlineKeyboardButton(text="🔌 ওয়ালেট ডিসকানেক্ট করুন", callback_data="wallet:disconnect_confirm")],
            [InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")],
        ]
    )


def wallet_disconnect_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ হ্যাঁ, ডিসকানেক্ট করুন", callback_data="wallet:disconnect_yes")],
            [
                InlineKeyboardButton(text="❌ বাতিল", callback_data="wallet:menu"),
                InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home"),
            ],
        ]
    )


def owner_admins_keyboard(admins: Sequence[Admin]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="➕ নতুন অ্যাডমিন যোগ করুন (@username)", callback_data="owner:add_admin")],
    ]
    for adm in admins:
        if adm.role == "OWNER":
            continue
        label = f"@{adm.username}" if adm.username else f"ID:{adm.telegram_user_id}"
        bound_tag = "✅" if adm.telegram_user_id else "⏳ পেন্ডিং"
        wallet_tag = "💼" if adm.is_wallet_connected else "⚪"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 রিমুভ {label} ({bound_tag} {wallet_tag})",
                    callback_data=f"owner:rem_admin:{adm.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_to_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")]]
    )


# ------------------------------------------------------------------
# Giveaway Creation (6-Step FSM) Keyboards
# ------------------------------------------------------------------
def create_channels_keyboard(*, has_channels: bool, all_verified: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if has_channels:
        rows.append(
            [InlineKeyboardButton(text="✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন", callback_data="gw_create:check_channels")]
        )
        if all_verified:
            rows.append(
                [InlineKeyboardButton(text="➡️ পরবর্তী ধাপে যান (মোড নির্বাচন)", callback_data="gw_create:next_mode")]
            )
        rows.append([InlineKeyboardButton(text="🗑 সব চ্যানেল মুছুন", callback_data="gw_create:clear_channels")])
    rows.append([InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def create_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚡ FCFS", callback_data="gw_create:mode:FCFS"),
                InlineKeyboardButton(text="⭐ Priority", callback_data="gw_create:mode:PRIORITY"),
            ],
            [InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")],
        ]
    )


def priority_usernames_keyboard(*, count: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if count > 0:
        rows.append(
            [InlineKeyboardButton(text=f"✅ সম্পন্ন ও এগিয়ে যান ({count} জন)", callback_data="gw_create:priority_done")]
        )
        rows.append([InlineKeyboardButton(text="🗑 তালিকা মুছুন", callback_data="gw_create:priority_clear")])
    rows.append([InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def prelaunch_balance_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 ওয়ালেট ব্যালেন্স চেক ও লঞ্চ করুন", callback_data="gw_create:check_balance")],
            [InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")],
        ]
    )


def giveaway_share_post_keyboard(gw: Giveaway, share_link: str) -> InlineKeyboardMarkup:
    """Clean single-action inline claim button attached directly to the shareable giveaway post."""
    reward_str = format_usd(gw.reward_amount_usd)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"🎁 এখনই ক্লেইম করুন — {reward_str}", url=share_link)]
        ]
    )


def launched_giveaway_keyboard(gw_id: int, share_link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎁 গিভঅ্যাওয়ে লিংক খুলুন", url=share_link)],
            [InlineKeyboardButton(text="📊 গিভঅ্যাওয়ে কন্ট্রোল খুলুন", callback_data=f"gw_ctrl:view:{gw_id}")],
            [InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")],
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
    toggle_text = "🔍 শুধু অ্যাক্টিভ/পজড দেখুন" if include_finished else "📜 সব দেখুন (সম্পন্ন সহ)"
    rows.append([InlineKeyboardButton(text=toggle_text, callback_data=toggle_cb)])
    rows.append([InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def giveaway_control_keyboard(gw: Giveaway) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if gw.status in ("ACTIVE", "PAUSED"):
        if gw.mode == "FCFS":
            rows.append([InlineKeyboardButton(text="➕ আরও স্লট যোগ করুন", callback_data=f"gw_ctrl:add_slots:{gw.id}")])
        else:
            rows.append([InlineKeyboardButton(text="➕ ইউজারনেম যোগ করুন", callback_data=f"gw_ctrl:add_users:{gw.id}")])

        if gw.status == "ACTIVE":
            rows.append([InlineKeyboardButton(text="⏸ পজ করুন", callback_data=f"gw_ctrl:toggle:{gw.id}")])
        else:
            rows.append([InlineKeyboardButton(text="▶️ রিজিউম করুন", callback_data=f"gw_ctrl:toggle:{gw.id}")])

        rows.append([InlineKeyboardButton(text="📢 শেয়ার পোস্ট নিন", callback_data=f"gw_ctrl:share:{gw.id}")])
        rows.append([InlineKeyboardButton(text="🗑 ডিলিট করুন", callback_data=f"gw_ctrl:del_ask:{gw.id}")])

    rows.append([InlineKeyboardButton(text="🔄 স্ট্যাটস রিফ্রেশ করুন", callback_data=f"gw_ctrl:refresh:{gw.id}")])
    rows.append(
        [
            InlineKeyboardButton(text="⬅️ তালিকায় ফিরে যান", callback_data="gw_ctrl:list:active"),
            InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recheck_add_slots_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 রিচেক করে স্লট যোগ করুন", callback_data=f"gw_ctrl:recheck_slots:{gw_id}")],
            [
                InlineKeyboardButton(text="⬅️ ফিরে যান", callback_data=f"gw_ctrl:view:{gw_id}"),
                InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home"),
            ],
        ]
    )


def add_priority_usernames_keyboard(gw_id: int, count: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if count > 0:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ ব্যালেন্স চেক করে যোগ করুন ({count} জন)",
                    callback_data=f"gw_ctrl:commit_users:{gw_id}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(text="⬅️ ফিরে যান", callback_data=f"gw_ctrl:view:{gw_id}"),
            InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recheck_add_usernames_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 রিচেক করে ইউজারনেম যোগ করুন", callback_data=f"gw_ctrl:recheck_users:{gw_id}")],
            [
                InlineKeyboardButton(text="⬅️ ফিরে যান", callback_data=f"gw_ctrl:view:{gw_id}"),
                InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home"),
            ],
        ]
    )


def delete_confirm_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ হ্যাঁ, স্থায়ীভাবে ডিলিট করুন", callback_data=f"gw_ctrl:del_yes:{gw_id}")],
            [
                InlineKeyboardButton(text="❌ বাতিল", callback_data=f"gw_ctrl:view:{gw_id}"),
                InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="admin:home"),
            ],
        ]
    )


# ------------------------------------------------------------------
# User Join & Claim Flow Keyboards (Bangla UI)
# ------------------------------------------------------------------
def user_join_channels_keyboard(gw: Giveaway) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for idx, ch in enumerate(gw.required_channels or [], start=1):
        title = (ch.get("title") or "").strip()
        invite_link = ch.get("invite_link") or (
            f"https://t.me/{ch['username'].lstrip('@')}" if ch.get("username") else None
        )
        btn_label = f"📢 চ্যানেল {idx} জয়েন করুন" + (f" — {title[:20]}" if title else "")
        if invite_link:
            rows.append([InlineKeyboardButton(text=btn_label, url=invite_link)])
    rows.append([InlineKeyboardButton(text="✅ চেক ও ভেরিফাই", callback_data=f"claim:verify:{gw.id}")])
    rows.append([InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="user:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_claim_now_keyboard(gw: Giveaway) -> InlineKeyboardMarkup:
    amount_str = format_usd(gw.reward_amount_usd)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎁 এখনই ক্লেইম করুন — আপনার {amount_str}",
                    callback_data=f"claim:start:{gw.id}",
                )
            ],
            [InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="user:home")],
        ]
    )


def user_cancel_claim_keyboard(gw_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="❌ বাতিল", callback_data=f"claim:cancel:{gw_id}"),
                InlineKeyboardButton(text="🏠 মূল মেনু", callback_data="user:home"),
            ]
        ]
    )
