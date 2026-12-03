"""Bangla HTML message formatters for USD currency, balance reports, analytics, and ready-to-forward winner posts."""

from __future__ import annotations

from decimal import Decimal
from html import escape
from typing import Sequence

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, Message

from blockchain.bsc_service import WalletBalanceReport
from database.models import Claim, Giveaway
from database.repository import GiveawayAnalytics


async def safe_edit_or_send(
    message: Message,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
    disable_web_page_preview: bool = False,
) -> Message:
    """Edit a text message safely; ignore 'message is not modified' and fall back to answer() for photo messages."""
    try:
        edited = await message.edit_text(
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )
        return edited if isinstance(edited, Message) else message
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return message
        return await message.answer(
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )
    except Exception:
        return await message.answer(
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )


def format_usd(amount: Decimal | float | int | str) -> str:
    """Always display amounts in clean USD ($) format (e.g., $0.10, $0.50, $2.00)."""
    dec = Decimal(str(amount))
    normalized = dec.normalize()
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        decimals = min(4, abs(exponent))
        return f"${dec:,.{decimals}f}"
    return f"${dec:,.2f}"


def short_address(address: str) -> str:
    """Format wallet address as 0x1234...ABCD."""
    addr = address.strip()
    if len(addr) <= 12:
        return addr
    return f"{addr[:6]}...{addr[-4:]}"


def masked_winner_wallet(address: str) -> str:
    """Mask winner wallet for public winner proof posts (e.g., 0x123...789)."""
    addr = address.strip()
    if len(addr) <= 10:
        return addr
    return f"{addr[:5]}...{addr[-3:]}"


def format_balance_report(report: WalletBalanceReport, heading: str = "💰 ওয়ালেট ব্যালেন্স চেক") -> str:
    """Format live BSC USDT & BNB balance check in Bangla with exact shortfalls when insufficient."""
    usdt_icon = "✅" if report.is_usdt_sufficient else "❌"
    bnb_icon = "✅" if report.is_bnb_sufficient else "❌"

    lines = [
        f"<b>{escape(heading)}</b>",
        f"🏦 ওয়ালেট: <code>{escape(report.wallet_address)}</code>",
        f"🌐 নেটওয়ার্ক: BSC (BEP20 USDT)",
        "",
        f"{usdt_icon} <b>USDT ব্যালেন্স:</b> {format_usd(report.usdt_balance)} / প্রয়োজন: {format_usd(report.required_usdt)}",
        f"{bnb_icon} <b>BNB গ্যাস ব্যালেন্স:</b> {report.bnb_balance:.6f} BNB / আনুমানিক প্রয়োজন: {report.required_bnb:.6f} BNB ({report.slots_checked} টি পেআউট)",
    ]

    if not report.is_sufficient:
        lines.append("")
        lines.append("⚠️ <b>পর্যাপ্ত ব্যালেন্স নেই:</b>")
        if not report.is_usdt_sufficient:
            lines.append(f"• আরও কমপক্ষে <b>{format_usd(report.usdt_shortfall)}</b> BEP20 USDT ডিপোজিট করুন।")
        if not report.is_bnb_sufficient:
            lines.append(f"• গ্যাসের জন্য আরও কমপক্ষে <b>{report.bnb_shortfall:.6f} BNB</b> ডিপোজিট করুন।")
        lines.append("")
        lines.append(f"📥 ডিপোজিট অ্যাড্রেস (BEP20):\n<code>{escape(report.wallet_address)}</code>")
    else:
        lines.append("")
        lines.append("✅ <b>ওয়ালেট ব্যালেন্স পর্যাপ্ত এবং যাচাইকৃত!</b>")

    return "\n".join(lines)


def build_giveaway_deep_link(bot_username: str, public_code: str) -> str:
    return f"https://t.me/{bot_username}?start=gw_{public_code}"


def format_giveaway_share_post(gw: Giveaway, bot_username: str = "") -> str:
    """Ready-to-forward Bangla giveaway announcement post (clean inline text CTA, no raw URL or inline buttons)."""
    mode_label = "⚡ FCFS (আগে আসলে আগে পাবেন)" if gw.mode == "FCFS" else "⭐ Priority (নির্বাচিত তালিকা)"
    total_pool = format_usd(gw.total_budget_usd)
    reward_str = format_usd(gw.reward_amount_usd)
    cta_line = (
        f'👇 <a href="{escape(build_giveaway_deep_link(bot_username, gw.public_code))}"><b>🎁 এখনই ক্লেইম করুন — {reward_str}</b></a>'
        if bot_username
        else f"👇 <b>আপনার {reward_str} ক্লেইম করুন!</b>"
    )

    return (
        f"🎉 <b>লাইভ BEP20 USDT গিভঅ্যাওয়ে!</b> 🎉\n\n"
        f"🏷 <b>ক্যাম্পেইন:</b> {escape(gw.title)}\n"
        f"💵 <b>প্রতি ইউজার রিওয়ার্ড:</b> <b>{reward_str}</b> (BEP20 USDT)\n"
        f"🏆 <b>মোট প্রাইজ পুল:</b> {total_pool} ({gw.total_slots} জন বিজয়ী)\n"
        f"⚙️ <b>মোড:</b> {mode_label}\n"
        f"⚡ <b>পেআউট:</b> ইনস্ট্যান্ট অটো-পেআউট (BSC)\n\n"
        f"{cta_line}"
    )


def _format_user_list_preview(items: Sequence[str], *, empty_text: str, max_items: int = 50, max_chars: int = 1200) -> str:
    """Format a comma-separated HTML-escaped username list safely within Telegram message bounds."""
    if not items:
        return f"<i>{empty_text}</i>"
    rendered: list[str] = []
    total_len = 0
    for item in items[:max_items]:
        piece = escape(item)
        added_len = len(piece) + (2 if rendered else 0)
        if rendered and total_len + added_len > max_chars:
            break
        rendered.append(piece)
        total_len += added_len
    out = ", ".join(rendered)
    remaining = len(items) - len(rendered)
    if remaining > 0:
        out += f" ... (+আরও {remaining} জন)"
    return out


def format_giveaway_control_card(analytics: GiveawayAnalytics, bot_username: str = "") -> str:
    """Format the live Bangla Giveaway Control analytics view for both FCFS and Priority modes."""
    gw = analytics.giveaway
    status_badges = {
        "ACTIVE": "🟢 চলমান",
        "PAUSED": "⏸ পজড",
        "COMPLETED": "🏁 সম্পন্ন",
        "DELETED": "🗑 ডিলিটেড",
    }
    status_str = status_badges.get(gw.status, gw.status)
    mode_str = "⚡ FCFS" if gw.mode == "FCFS" else "⭐ Priority"

    channels_count = len(gw.required_channels or [])
    channels_display = f"{channels_count} টি" if channels_count > 0 else "নেই (সরাসরি ক্লেইম)"

    lines = [
        f"📊 <b>গিভঅ্যাওয়ে কন্ট্রোল — #{gw.id}</b>",
        f"🏷 <b>নাম:</b> {escape(gw.title)}",
        f"📌 <b>স্ট্যাটাস:</b> {status_str} | <b>মোড:</b> {mode_str}",
        f"💵 <b>রিওয়ার্ড:</b> {format_usd(gw.reward_amount_usd)} / জন (মোট: {format_usd(gw.total_budget_usd)})",
        f"📢 <b>প্রয়োজনীয় চ্যানেল:</b> {channels_display}",
        "",
        "📈 <b>লাইভ স্লট স্ট্যাটাস:</b>",
        f"• <b>মোট স্লট:</b> {gw.total_slots}",
        f"• <b>ক্লেইম হয়েছে:</b> {gw.claimed_slots} জন",
        f"• <b>বাকি আছে:</b> {gw.remaining_slots}",
    ]
    if analytics.processing_count > 0:
        lines.append(f"• ⏳ <b>প্রসেসিং চলছে:</b> {analytics.processing_count}")

    if gw.mode == "PRIORITY":
        claimed_handles = [f"@{u}" for u in analytics.claimed_usernames]
        pending_handles = [f"@{u}" for u in analytics.pending_usernames]
        lines.append("")
        lines.append(f"✅ <b>ক্লেইম করেছেন ({len(claimed_handles)} জন):</b>")
        lines.append(_format_user_list_preview(claimed_handles, empty_text="এখনও কেউ ক্লেইম করেননি।"))
        lines.append("")
        lines.append(f"⏳ <b>এখনও ক্লেইম করেননি ({len(pending_handles)} জন):</b>")
        lines.append(
            _format_user_list_preview(
                pending_handles,
                empty_text="কেউ বাকি নেই (সবাই ক্লেইম করেছেন!)",
            )
        )
    else:
        # FCFS mode: display claimed user count + usernames (with clean fallback if no username)
        claimed_list = analytics.fcfs_claimed_users
        if not claimed_list and analytics.paid_claims:
            claimed_list = [
                f"@{c.username.lstrip('@')}"
                if c.username
                else (f"{c.full_name.strip()} (ID:{c.user_id})" if c.full_name and c.full_name.strip() else f"User {c.user_id}")
                for c in analytics.paid_claims
            ]
        lines.append("")
        lines.append(f"✅ <b>ক্লেইম করেছেন ({len(claimed_list)} জন):</b>")
        lines.append(_format_user_list_preview(claimed_list, empty_text="এখনও কেউ ক্লেইম করেননি।"))

    return "\n".join(lines)


def format_winner_report_chunks(
    *,
    gw: Giveaway,
    paid_claims: Sequence[Claim],
    bscscan_base_url: str,
    is_early_delete: bool = False,
) -> list[str]:
    """Generate ready-to-forward Bangla Verified Winners & Payout Proof Post(s) under 4096 chars."""
    total_paid = sum((Decimal(c.amount_usd) for c in paid_claims), Decimal("0"))
    base_url = bscscan_base_url.rstrip("/")

    if is_early_delete:
        header = (
            f"📋 <b>গিভঅ্যাওয়ে আর্লি সেটেলমেন্ট — পেআউট রিপোর্ট</b>\n\n"
            f"🏷 <b>ক্যাম্পেইন:</b> {escape(gw.title)}\n"
            f"💵 <b>রিওয়ার্ড:</b> {format_usd(gw.reward_amount_usd)} / বিজয়ী (BEP20 USDT)\n"
            f"👥 <b>পেআউট পেয়েছে:</b> {len(paid_claims)} / {gw.total_slots} জন\n"
            f"💰 <b>মোট প্রদান:</b> {format_usd(total_paid)}\n"
            f"🌐 <b>নেটওয়ার্ক:</b> BNB Smart Chain (BSC)\n\n"
            f"<b>🏆 ভেরিফায়েড বিজয়ী ও Tx প্রুফ:</b>\n"
        )
    else:
        header = (
            f"🏆 <b>গিভঅ্যাওয়ে সম্পন্ন — ভেরিফায়েড বিজয়ী ও পেআউট প্রুফ</b> 🏆\n\n"
            f"🏷 <b>ক্যাম্পেইন:</b> {escape(gw.title)}\n"
            f"💵 <b>রিওয়ার্ড:</b> {format_usd(gw.reward_amount_usd)} / বিজয়ী (BEP20 USDT)\n"
            f"👥 <b>মোট বিজয়ী:</b> {len(paid_claims)} / {gw.total_slots} (১০০% সম্পন্ন)\n"
            f"💰 <b>মোট প্রদান:</b> {format_usd(total_paid)}\n"
            f"🌐 <b>নেটওয়ার্ক:</b> BNB Smart Chain (BSC)\n\n"
            f"<b>✅ ভেরিফায়েড পেআউট তালিকা:</b>\n"
        )

    footer = "\n\n⚡ <i>সকল পেআউট BNB Smart Chain (BEP20 USDT)-এ অন-চেইন ভেরিফায়েড।</i>"

    winner_lines: list[str] = []
    for idx, c in enumerate(paid_claims, start=1):
        handle = f"@{escape(c.username)}" if c.username else f"User <code>{c.user_id}</code>"
        wallet_masked = masked_winner_wallet(c.wallet_address)
        amt = format_usd(c.amount_usd)
        if c.tx_hash:
            tx_url = f"{base_url}/tx/{c.tx_hash}"
            tx_link = f'<a href="{escape(tx_url)}">BscScan Tx</a>'
        else:
            tx_link = "ভেরিফায়েড"
        winner_lines.append(f"{idx}. {handle} — <b>{amt}</b> | <code>{wallet_masked}</code> | {tx_link}")

    if not winner_lines:
        return [header + "কোনো পেআউট সম্পন্ন হয়নি।" + footer]

    chunks: list[str] = []
    current = header
    max_len = 3800

    for line in winner_lines:
        candidate = current + line + "\n"
        if len(candidate) + len(footer) > max_len:
            chunks.append(current.rstrip())
            current = f"<b>🏆 ভেরিফায়েড বিজয়ী (চলমান):</b>\n{line}\n"
        else:
            current = candidate

    chunks.append(current.rstrip() + footer)
    return chunks
