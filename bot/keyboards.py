"""Persistent bottom ReplyKeyboardMarkup builders for every bot screen (Bangla UI — zero inline buttons)."""

from __future__ import annotations

from typing import Sequence

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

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

# Contextual Action Button Labels
BTN_BANNER_CLEAR = "🗑 ব্যানার মুছে ফেলুন"

BTN_WALLET_REFRESH = "🔄 স্ট্যাটাস রিফ্রেশ করুন"
BTN_WALLET_CANCEL = "❌ ক্যানসেল"
BTN_WALLET_BALANCE = "💰 লাইভ USDT ও BNB ব্যালেন্স"
BTN_WALLET_RECONNECT = "🔄 ওয়ালেট পরিবর্তন / রিকানেক্ট"
BTN_WALLET_DISCONNECT = "🔌 ওয়ালেট ডিসকানেক্ট করুন"
BTN_WALLET_DISCONNECT_YES = "✅ হ্যাঁ, ডিসকানেক্ট করুন"
BTN_CANCEL_ACTION = "❌ বাতিল"

BTN_OWNER_ADD_ADMIN = "➕ নতুন অ্যাডমিন যোগ করুন"

BTN_CREATE_CHECK_CHANNELS = "✅ বট অ্যাডমিন স্ট্যাটাস চেক করুন"
BTN_CREATE_NEXT_MODE = "➡️ পরবর্তী ধাপে যান (মোড নির্বাচন)"
BTN_CREATE_CLEAR_CHANNELS = "🗑 সব চ্যানেল মুছুন"
BTN_CREATE_SKIP_CHANNELS = "⏭️ চ্যানেল ছাড়াই এগিয়ে যান"
BTN_MODE_FCFS = "⚡ FCFS"
BTN_MODE_PRIORITY = "⭐ Priority"
BTN_PRIORITY_CLEAR = "🗑 তালিকা মুছুন"
BTN_PRELAUNCH_CHECK = "💰 ওয়ালেট ব্যালেন্স চেক ও লঞ্চ করুন"

BTN_CTRL_SHOW_ALL = "📜 সব দেখুন (সম্পন্ন সহ)"
BTN_CTRL_SHOW_ACTIVE = "🔍 শুধু অ্যাক্টিভ/পজড দেখুন"
BTN_CTRL_ADD_SLOTS = "➕ আরও স্লট যোগ করুন"
BTN_CTRL_ADD_USERS = "➕ ইউজারনেম যোগ করুন"
BTN_CTRL_PAUSE = "⏸ পজ করুন"
BTN_CTRL_RESUME = "▶️ রিজিউম করুন"
BTN_CTRL_SHARE = "📢 শেয়ার পোস্ট নিন"
BTN_CTRL_DELETE = "🗑 ডিলিট করুন"
BTN_CTRL_REFRESH = "🔄 স্ট্যাটস রিফ্রেশ করুন"
BTN_CTRL_BACK_LIST = "⬅️ তালিকায় ফিরে যান"
BTN_CTRL_BACK_VIEW = "⬅️ ফিরে যান"
BTN_CTRL_RECHECK_SLOTS = "🔄 রিচেক করে স্লট যোগ করুন"
BTN_CTRL_RECHECK_USERS = "🔄 রিচেক করে ইউজারনেম যোগ করুন"
BTN_CTRL_DELETE_YES = "✅ হ্যাঁ, স্থায়ীভাবে ডিলিট করুন"

BTN_CLAIM_VERIFY = "✅ চেক ও ভেরিফাই"
BTN_CLAIM_CANCEL = "❌ ক্লেইম বাতিল করুন"


def normalize_menu_text(raw: str | None) -> str:
    """Normalize bottom reply keyboard text for resilient matching."""
    return " ".join((raw or "").strip().lower().split())


def _reply_kb(
    rows: list[list[str]],
    *,
    placeholder: str = "নিচের মেনু থেকে একটি অপশন বেছে নিন...",
) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=label) for label in row] for row in rows],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder=placeholder,
    )


# ------------------------------------------------------------------
# Main Persistent Home Menus
# ------------------------------------------------------------------
def admin_bottom_menu_keyboard(*, is_owner: bool, is_wallet_connected: bool) -> ReplyKeyboardMarkup:
    """Persistent stacked bottom menu for Owner & Admins (always visible below input box)."""
    wallet_label = BTN_AGENT_WALLET if is_wallet_connected else BTN_CONNECT_WALLET
    rows: list[list[str]] = [
        [BTN_CREATE_GIVEAWAY],
        [BTN_GIVEAWAY_CONTROL, wallet_label],
    ]
    if is_owner:
        rows.append([BTN_ADD_EVENT_BANNER, BTN_MANAGE_ADMINS])
    else:
        rows.append([BTN_ADD_EVENT_BANNER])
    rows.append([BTN_MAIN_MENU])
    return _reply_kb(rows)


def user_bottom_menu_keyboard() -> ReplyKeyboardMarkup:
    """Persistent stacked bottom menu for Regular Users (giveaways are accessed via shared channel links)."""
    return _reply_kb(
        [
            [BTN_MY_CLAIMS, BTN_HOW_TO_CLAIM],
            [BTN_MAIN_MENU],
        ]
    )


def home_only_reply_keyboard(*, placeholder: str = "তথ্য পাঠান বা মূল মেনুতে ফিরে যান...") -> ReplyKeyboardMarkup:
    return _reply_kb([[BTN_MAIN_MENU]], placeholder=placeholder)


# ------------------------------------------------------------------
# Event Banner & Owner Admin Management Bottom Keyboards
# ------------------------------------------------------------------
def event_banner_reply_keyboard(*, has_banner: bool) -> ReplyKeyboardMarkup:
    rows: list[list[str]] = []
    if has_banner:
        rows.append([BTN_BANNER_CLEAR])
    rows.append([BTN_MAIN_MENU])
    return _reply_kb(rows, placeholder="পাবলিক ইমেজ URL পাঠান...")


def owner_admins_reply_keyboard(admins: Sequence[Admin]) -> ReplyKeyboardMarkup:
    rows: list[list[str]] = [[BTN_OWNER_ADD_ADMIN]]
    for adm in admins:
        if adm.role == "OWNER":
            continue
        label = f"@{adm.username}" if adm.username else f"ID:{adm.telegram_user_id}"
        rows.append([f"🗑 রিমুভ {label}"])
    rows.append([BTN_MAIN_MENU])
    return _reply_kb(rows)


# ------------------------------------------------------------------
# Wallet Flow Bottom Keyboards
# ------------------------------------------------------------------
def wallet_connect_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_WALLET_REFRESH, BTN_WALLET_CANCEL],
            [BTN_MAIN_MENU],
        ],
        placeholder="QR স্ক্যান করুন বা ক্যানসেল চাপুন...",
    )


def wallet_connected_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_WALLET_BALANCE],
            [BTN_WALLET_RECONNECT, BTN_WALLET_DISCONNECT],
            [BTN_MAIN_MENU],
        ]
    )


def wallet_disconnect_confirm_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_WALLET_DISCONNECT_YES, BTN_CANCEL_ACTION],
            [BTN_MAIN_MENU],
        ]
    )


# ------------------------------------------------------------------
# Giveaway Creation (6-Step FSM) Bottom Keyboards
# ------------------------------------------------------------------
def create_channels_reply_keyboard(*, has_channels: bool, all_verified: bool) -> ReplyKeyboardMarkup:
    rows: list[list[str]] = []
    if has_channels:
        rows.append([BTN_CREATE_CHECK_CHANNELS])
        if all_verified:
            rows.append([BTN_CREATE_NEXT_MODE])
        rows.append([BTN_CREATE_CLEAR_CHANNELS, BTN_CREATE_SKIP_CHANNELS])
    else:
        rows.append([BTN_CREATE_SKIP_CHANNELS])
    rows.append([BTN_MAIN_MENU])
    return _reply_kb(rows, placeholder="চ্যানেল @username পাঠান বা চ্যানেল ছাড়াই এগিয়ে যান...")


def create_mode_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_MODE_FCFS, BTN_MODE_PRIORITY],
            [BTN_MAIN_MENU],
        ]
    )


def priority_usernames_reply_keyboard(*, count: int) -> ReplyKeyboardMarkup:
    rows: list[list[str]] = []
    if count > 0:
        rows.append([f"✅ সম্পন্ন ও এগিয়ে যান ({count} জন)"])
        rows.append([BTN_PRIORITY_CLEAR])
    rows.append([BTN_MAIN_MENU])
    return _reply_kb(rows, placeholder="@username তালিকা পাঠান...")


def prelaunch_balance_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_PRELAUNCH_CHECK],
            [BTN_MAIN_MENU],
        ]
    )


# ------------------------------------------------------------------
# Live Giveaway Control Bottom Keyboards
# ------------------------------------------------------------------
def giveaway_list_reply_keyboard(giveaways: Sequence[Giveaway], *, include_finished: bool) -> ReplyKeyboardMarkup:
    rows: list[list[str]] = []
    status_icons = {"ACTIVE": "🟢", "PAUSED": "⏸", "COMPLETED": "🏁", "DELETED": "🗑"}
    mode_icons = {"FCFS": "⚡", "PRIORITY": "⭐"}
    for gw in giveaways:
        s_icon = status_icons.get(gw.status, "•")
        m_icon = mode_icons.get(gw.mode, "")
        label = (
            f"{s_icon} {m_icon} #{gw.id} {gw.title[:16]} "
            f"({gw.claimed_slots}/{gw.total_slots} • {format_usd(gw.reward_amount_usd)})"
        )
        rows.append([label])

    rows.append([BTN_CTRL_SHOW_ACTIVE if include_finished else BTN_CTRL_SHOW_ALL])
    rows.append([BTN_MAIN_MENU])
    return _reply_kb(rows)


def giveaway_control_reply_keyboard(gw: Giveaway) -> ReplyKeyboardMarkup:
    rows: list[list[str]] = []
    if gw.status in ("ACTIVE", "PAUSED"):
        scale_btn = BTN_CTRL_ADD_SLOTS if gw.mode == "FCFS" else BTN_CTRL_ADD_USERS
        toggle_btn = BTN_CTRL_PAUSE if gw.status == "ACTIVE" else BTN_CTRL_RESUME
        rows.append([scale_btn, toggle_btn])
        rows.append([BTN_CTRL_SHARE, BTN_CTRL_DELETE])

    rows.append([BTN_CTRL_REFRESH, BTN_CTRL_BACK_LIST])
    rows.append([BTN_MAIN_MENU])
    return _reply_kb(rows)


def recheck_add_slots_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_CTRL_RECHECK_SLOTS],
            [BTN_CTRL_BACK_VIEW, BTN_MAIN_MENU],
        ]
    )


def add_priority_usernames_reply_keyboard(count: int) -> ReplyKeyboardMarkup:
    rows: list[list[str]] = []
    if count > 0:
        rows.append([f"✅ ব্যালেন্স চেক করে যোগ করুন ({count} জন)"])
    rows.append([BTN_CTRL_BACK_VIEW, BTN_MAIN_MENU])
    return _reply_kb(rows, placeholder="নতুন @username পাঠান...")


def recheck_add_usernames_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_CTRL_RECHECK_USERS],
            [BTN_CTRL_BACK_VIEW, BTN_MAIN_MENU],
        ]
    )


def delete_confirm_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_CTRL_DELETE_YES],
            [BTN_CANCEL_ACTION, BTN_MAIN_MENU],
        ]
    )


# ------------------------------------------------------------------
# User Join & Claim Flow Bottom Keyboards (Bangla UI)
# ------------------------------------------------------------------
def user_verify_channels_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_CLAIM_VERIFY],
            [BTN_MAIN_MENU],
        ]
    )


def user_claim_now_reply_keyboard(gw: Giveaway) -> ReplyKeyboardMarkup:
    amount_str = format_usd(gw.reward_amount_usd)
    return _reply_kb(
        [
            [f"🎁 এখনই ক্লেইম করুন — {amount_str}"],
            [BTN_MAIN_MENU],
        ]
    )


def user_cancel_claim_reply_keyboard() -> ReplyKeyboardMarkup:
    return _reply_kb(
        [
            [BTN_CLAIM_CANCEL, BTN_MAIN_MENU],
        ],
        placeholder="আপনার BEP20 (0x...) ওয়ালেট অ্যাড্রেস পাঠান...",
    )
