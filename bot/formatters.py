"""HTML message formatters for USD currency, balance reports, analytics, and ready-to-forward winner posts."""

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
    # Keep at least 2 decimal places; show up to 4 if sub-cent precision is present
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


def format_balance_report(report: WalletBalanceReport, heading: str = "💰 Payment Wallet Check") -> str:
    """Format live BSC USDT & BNB balance check with exact shortfalls when insufficient."""
    usdt_icon = "✅" if report.is_usdt_sufficient else "❌"
    bnb_icon = "✅" if report.is_bnb_sufficient else "❌"

    lines = [
        f"<b>{escape(heading)}</b>",
        f"🏦 Wallet: <code>{escape(report.wallet_address)}</code>",
        f"🌐 Network: BNB Smart Chain (BEP20 • {report.usdt_decimals} decimals)",
        "",
        f"{usdt_icon} <b>USDT Balance:</b> {format_usd(report.usdt_balance)} / Required: {format_usd(report.required_usdt)}",
        f"{bnb_icon} <b>BNB Gas Balance:</b> {report.bnb_balance:.6f} BNB / Est. Required: {report.required_bnb:.6f} BNB (~{report.gas_price_gwei} Gwei for {report.slots_checked} tx)",
    ]

    if not report.is_sufficient:
        lines.append("")
        lines.append("⚠️ <b>Insufficient Funds — Launch/Scaling Blocked:</b>")
        if not report.is_usdt_sufficient:
            lines.append(f"• Please deposit at least <b>{format_usd(report.usdt_shortfall)}</b> more BEP20 USDT.")
        if not report.is_bnb_sufficient:
            lines.append(f"• Please deposit at least <b>{report.bnb_shortfall:.6f} BNB</b> more for BSC gas.")
        lines.append("")
        lines.append(f"📥 Deposit Address (BEP20):\n<code>{escape(report.wallet_address)}</code>")
    else:
        lines.append("")
        lines.append("✅ <b>Wallet balance verified and sufficient!</b>")

    return "\n".join(lines)


def build_giveaway_deep_link(bot_username: str, public_code: str) -> str:
    return f"https://t.me/{bot_username}?start=gw_{public_code}"


def format_giveaway_share_post(gw: Giveaway, bot_username: str) -> str:
    """Ready-to-forward giveaway announcement post for Telegram channels."""
    link = build_giveaway_deep_link(bot_username, gw.public_code)
    mode_label = "⚡ First Come First Serve (FCFS)" if gw.mode == "FCFS" else "⭐ Priority Exclusive"
    total_pool = format_usd(gw.total_budget_usd)
    reward_str = format_usd(gw.reward_amount_usd)

    return (
        f"🎉 <b>LIVE BEP20 USDT GIVEAWAY!</b> 🎉\n\n"
        f"🏷 <b>Campaign:</b> {escape(gw.title)}\n"
        f"💵 <b>Reward Per User:</b> <b>{reward_str}</b> (BEP20 USDT)\n"
        f"🏆 <b>Total Prize Pool:</b> {total_pool} ({gw.total_slots} Winners)\n"
        f"⚙️ <b>Mode:</b> {mode_label}\n"
        f"⚡ <b>Payout:</b> Instant Auto-Payout on BNB Smart Chain (BSC)\n\n"
        f"👇 <b>Click below to verify &amp; claim your {reward_str}:</b>\n"
        f"{escape(link)}"
    )


def format_giveaway_control_card(analytics: GiveawayAnalytics, bot_username: str) -> str:
    """Format the live Giveaway Control analytics view for both FCFS and Priority modes."""
    gw = analytics.giveaway
    status_badges = {
        "ACTIVE": "🟢 ACTIVE",
        "PAUSED": "⏸ PAUSED",
        "COMPLETED": "🏁 COMPLETED",
        "DELETED": "🗑 DELETED",
    }
    status_str = status_badges.get(gw.status, gw.status)
    mode_str = "⚡ FCFS" if gw.mode == "FCFS" else "⭐ Priority"
    link = build_giveaway_deep_link(bot_username, gw.public_code)

    lines = [
        f"📊 <b>Giveaway Control — #{gw.id}</b>",
        f"🏷 <b>Title:</b> {escape(gw.title)}",
        f"📌 <b>Status:</b> {status_str} | <b>Mode:</b> {mode_str}",
        f"💵 <b>Reward:</b> {format_usd(gw.reward_amount_usd)} / user (Total: {format_usd(gw.total_budget_usd)})",
        f"📢 <b>Required Channels:</b> {len(gw.required_channels or [])}",
        "",
        "📈 <b>Live Slot Analytics:</b>",
        f"• <b>Total Slots:</b> {gw.total_slots}",
        f"• <b>Claimed Count:</b> {gw.claimed_slots}",
        f"• <b>Remaining Slots:</b> {gw.remaining_slots}",
    ]
    if analytics.processing_count > 0:
        lines.append(f"• ⏳ <b>Payouts In-Flight:</b> {analytics.processing_count}")

    if gw.mode == "PRIORITY":
        lines.append("")
        claimed_display = (
            ", ".join(f"@{escape(u)}" for u in analytics.claimed_usernames[:40])
            if analytics.claimed_usernames
            else "None yet"
        )
        if len(analytics.claimed_usernames) > 40:
            claimed_display += f" ... (+{len(analytics.claimed_usernames) - 40} more)"

        pending_display = (
            ", ".join(f"@{escape(u)}" for u in analytics.pending_usernames[:40])
            if analytics.pending_usernames
            else "None (All claimed!)"
        )
        if len(analytics.pending_usernames) > 40:
            pending_display += f" ... (+{len(analytics.pending_usernames) - 40} more)"

        lines.append(f"✅ <b>Claimed Usernames ({len(analytics.claimed_usernames)}):</b>")
        lines.append(claimed_display)
        lines.append("")
        lines.append(f"⏳ <b>Pending Usernames ({len(analytics.pending_usernames)}):</b>")
        lines.append(pending_display)

    lines.append("")
    lines.append(f"🔗 <b>Share Link:</b>\n<code>{escape(link)}</code>")
    return "\n".join(lines)


def format_winner_report_chunks(
    *,
    gw: Giveaway,
    paid_claims: Sequence[Claim],
    bscscan_base_url: str,
    is_early_delete: bool = False,
) -> list[str]:
    """Generate ready-to-forward Verified Winners & Payout Proof Post(s) under Telegram's 4096-char limit."""
    total_paid = sum((Decimal(c.amount_usd) for c in paid_claims), Decimal("0"))
    base_url = bscscan_base_url.rstrip("/")

    if is_early_delete:
        header = (
            f"📋 <b>GIVEAWAY EARLY SETTLEMENT — VERIFIED PAYOUTS</b>\n\n"
            f"🏷 <b>Campaign:</b> {escape(gw.title)}\n"
            f"💵 <b>Reward:</b> {format_usd(gw.reward_amount_usd)} / winner (BEP20 USDT)\n"
            f"👥 <b>Paid Winners:</b> {len(paid_claims)} / {gw.total_slots} slots\n"
            f"💰 <b>Total Distributed:</b> {format_usd(total_paid)}\n"
            f"🌐 <b>Network:</b> BNB Smart Chain (BSC)\n\n"
            f"<b>🏆 Verified Winners &amp; Tx Proofs:</b>\n"
        )
    else:
        header = (
            f"🏆 <b>GIVEAWAY COMPLETED — VERIFIED WINNERS &amp; PAYOUT PROOF</b> 🏆\n\n"
            f"🏷 <b>Campaign:</b> {escape(gw.title)}\n"
            f"💵 <b>Reward:</b> {format_usd(gw.reward_amount_usd)} / winner (BEP20 USDT)\n"
            f"👥 <b>Total Winners:</b> {len(paid_claims)} / {gw.total_slots} (100% Completed)\n"
            f"💰 <b>Total Distributed:</b> {format_usd(total_paid)}\n"
            f"🌐 <b>Network:</b> BNB Smart Chain (BSC)\n\n"
            f"<b>✅ Verified Payout List:</b>\n"
        )

    footer = "\n\n⚡ <i>All payouts verified on-chain via BNB Smart Chain (BEP20 USDT).</i>"

    winner_lines: list[str] = []
    for idx, c in enumerate(paid_claims, start=1):
        handle = f"@{escape(c.username)}" if c.username else f"User <code>{c.user_id}</code>"
        wallet_masked = masked_winner_wallet(c.wallet_address)
        amt = format_usd(c.amount_usd)
        if c.tx_hash:
            tx_url = f"{base_url}/tx/{c.tx_hash}"
            tx_link = f'<a href="{escape(tx_url)}">BscScan Tx</a>'
        else:
            tx_link = "Verified"
        winner_lines.append(f"{idx}. {handle} — <b>{amt}</b> | <code>{wallet_masked}</code> | {tx_link}")

    if not winner_lines:
        return [header + "No payouts completed." + footer]

    chunks: list[str] = []
    current = header
    max_len = 3800

    for line in winner_lines:
        candidate = current + line + "\n"
        if len(candidate) + len(footer) > max_len:
            chunks.append(current.rstrip())
            current = f"<b>🏆 Verified Winners (continued):</b>\n{line}\n"
        else:
            current = candidate

    chunks.append(current.rstrip() + footer)
    return chunks
