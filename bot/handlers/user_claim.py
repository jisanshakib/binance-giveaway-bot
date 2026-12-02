"""User Join Flow, Channel Verification, Anti-Wallet-Reuse Banning, Auto BEP20 USDT Payout, and Auto-Complete Winner Report."""

from __future__ import annotations

import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from blockchain.bsc_service import BSCService, PayoutBroadcastError, PayoutRevertedError
from bot.formatters import format_usd, format_winner_report_chunks, safe_edit_or_send, short_address
from bot.keyboards import (
    user_cancel_claim_keyboard,
    user_claim_now_keyboard,
    user_join_channels_keyboard,
)
from bot.states import UserClaimStates
from config import Settings
from database.models import Giveaway
from database.repository import ClaimReserveStatus, GiveawayRepository
from bot.validators import is_valid_bsc_address
from utils.cache import BotCache

logger = logging.getLogger(__name__)
router = Router(name="user_claim")

JOIN_CHANNELS_PROMPT_BN = "⚠️ এই চ্যানেলগুলোতে জয়েন করে আসুন:"


async def check_user_joined_all_channels(
    bot: Bot,
    gw: Giveaway,
    user_id: int,
    *,
    cache: BotCache | None = None,
    use_cache: bool = True,
) -> tuple[bool, list[str]]:
    """Verify membership across 100% of required channels (short-TTL cache for positive joins only)."""
    cache_key = cache.channel_verify_key(gw.id, user_id) if cache is not None else None
    if use_cache and cache is not None and cache_key is not None:
        cached = cache.get(cache_key)
        if cache.is_hit(cached) and cached is True:
            return True, []

    missing: list[str] = []
    for ch in gw.required_channels or []:
        chat_id = ch.get("chat_id")
        if chat_id is None:
            continue
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            status = member.status
            is_member = status in ("member", "administrator", "creator") or (
                status == "restricted" and getattr(member, "is_member", False)
            )
            if not is_member:
                missing.append(ch.get("title") or ch.get("username") or str(chat_id))
        except Exception as exc:
            logger.warning("get_chat_member failed for chat=%s user=%s: %s", chat_id, user_id, exc)
            missing.append(ch.get("title") or ch.get("username") or str(chat_id))

    joined_all = len(missing) == 0
    if cache is not None and cache_key is not None:
        if joined_all:
            cache.set(cache_key, True, cache.CHANNEL_VERIFY_TTL)
        else:
            cache.invalidate_channel_verify(gw.id, user_id)
    return joined_all, missing


def _format_reward_claim_page(gw: Giveaway) -> str:
    amount_str = format_usd(gw.reward_amount_usd)
    mode_tag = "⚡ FCFS" if gw.mode == "FCFS" else "⭐ Priority Exclusive"
    return (
        f"🎉 <b>Verification Successful!</b>\n\n"
        f"🏷 <b>Giveaway:</b> {escape(gw.title)}\n"
        f"⚙️ <b>Mode:</b> {mode_tag}\n"
        f"💵 <b>Your Reward:</b> <b>{amount_str}</b> (BEP20 USDT)\n"
        f"📊 <b>Remaining Slots:</b> {gw.remaining_slots} / {gw.total_slots}\n\n"
        f"Tap the button below to claim your <b>{amount_str}</b> instantly to your BSC wallet!"
    )


async def open_giveaway_for_user(
    *,
    message: Message,
    bot: Bot,
    repo: GiveawayRepository,
    public_code: str,
) -> None:
    """Entry point when a user opens https://t.me/<bot>?start=gw_<code>."""
    user = message.from_user
    if not user:
        return

    gw = await repo.get_giveaway_by_code(public_code)
    if not gw:
        await message.answer("❌ Giveaway not found or link is invalid.")
        return

    # Pre-check eligibility (status, per-giveaway ban, already claimed, priority allowlist, slots)
    elig = await repo.check_user_eligibility(gw.id, user.id, user.username)
    if elig.status == ClaimReserveStatus.BANNED_FROM_GIVEAWAY:
        await message.answer(
            "🚫 <b>Access Denied</b>\n\n"
            "You are banned from <b>this giveaway</b> due to multi-account wallet reuse.",
            parse_mode="HTML",
        )
        return
    if elig.status == ClaimReserveStatus.ALREADY_CLAIMED:
        tx_note = f"\n🔗 TxHash: <code>{escape(elig.existing_tx_hash)}</code>" if elig.existing_tx_hash else ""
        await message.answer(
            f"✅ <b>You have already claimed this giveaway!</b>{tx_note}",
            parse_mode="HTML",
        )
        return
    if elig.status == ClaimReserveStatus.NOT_ACTIVE:
        status_label = {
            "PAUSED": "⏸ This giveaway is currently <b>paused</b> by the organizer.",
            "COMPLETED": "🏁 This giveaway has <b>100% completed</b>! All slots were claimed.",
            "DELETED": "🗑 This giveaway has ended and is no longer available.",
        }.get(gw.status, "This giveaway is not active.")
        await message.answer(status_label, parse_mode="HTML")
        return
    if elig.status == ClaimReserveStatus.SLOTS_FULL:
        await message.answer("🏁 <b>All slots for this giveaway have been claimed!</b>", parse_mode="HTML")
        return
    if elig.status == ClaimReserveStatus.NOT_IN_PRIORITY_LIST:
        await message.answer(
            "⭐ <b>Priority Giveaway</b>\n\n"
            "Sorry, your Telegram <code>@username</code> is not on the eligible list for this Priority Giveaway.",
            parse_mode="HTML",
        )
        return

    # Check required channels (short-TTL cache for positive joins; negative never cached)
    joined_all, _ = await check_user_joined_all_channels(bot, gw, user.id, cache=repo.cache, use_cache=True)
    if not joined_all:
        await message.answer(
            f"{JOIN_CHANNELS_PROMPT_BN}\n\n"
            f"🎁 <b>Reward:</b> {format_usd(gw.reward_amount_usd)} (BEP20 USDT)",
            parse_mode="HTML",
            reply_markup=user_join_channels_keyboard(gw),
        )
        return

    await message.answer(
        _format_reward_claim_page(gw),
        parse_mode="HTML",
        reply_markup=user_claim_now_keyboard(gw),
    )


@router.callback_query(F.data.startswith("claim:verify:"))
async def cb_verify_channels(
    callback: CallbackQuery,
    bot: Bot,
    repo: GiveawayRepository,
) -> None:
    user = callback.from_user
    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]

    elig = await repo.check_user_eligibility(gw_id, user.id, user.username)
    gw = elig.giveaway
    if not gw:
        await callback.answer("❌ Giveaway not found.", show_alert=True)
        return

    if elig.status != ClaimReserveStatus.RESERVED:
        await callback.answer(elig.message, show_alert=True)
        return

    # Always run live check when user explicitly taps [Check & Verify]
    joined_all, missing = await check_user_joined_all_channels(bot, gw, user.id, cache=repo.cache, use_cache=False)
    if not joined_all:
        await callback.answer(
            f"⚠️ Please join all required channels first! Missing: {len(missing)}",
            show_alert=True,
        )
        return

    await callback.answer("✅ Verified! You can claim now.")
    await callback.message.edit_text(  # type: ignore[union-attr]
        _format_reward_claim_page(gw),
        parse_mode="HTML",
        reply_markup=user_claim_now_keyboard(gw),
    )


@router.callback_query(F.data.startswith("claim:start:"))
async def cb_start_claim(
    callback: CallbackQuery,
    bot: Bot,
    repo: GiveawayRepository,
    state: FSMContext,
) -> None:
    user = callback.from_user
    gw_id = int(callback.data.split(":")[-1])  # type: ignore[union-attr]

    elig = await repo.check_user_eligibility(gw_id, user.id, user.username)
    gw = elig.giveaway
    if not gw or elig.status != ClaimReserveStatus.RESERVED:
        await callback.answer(elig.message or "Unable to claim.", show_alert=True)
        return

    # Re-confirm channel membership before accepting address (uses short 15s positive cache)
    joined_all, _ = await check_user_joined_all_channels(bot, gw, user.id, cache=repo.cache, use_cache=True)
    if not joined_all:
        await callback.answer("⚠️ Please stay joined in all required channels!", show_alert=True)
        await callback.message.edit_text(  # type: ignore[union-attr]
            f"{JOIN_CHANNELS_PROMPT_BN}\n\n"
            f"🎁 <b>Reward:</b> {format_usd(gw.reward_amount_usd)} (BEP20 USDT)",
            parse_mode="HTML",
            reply_markup=user_join_channels_keyboard(gw),
        )
        return

    await callback.answer()
    await state.set_state(UserClaimStates.waiting_wallet_address)
    await state.update_data(claim_giveaway_id=gw.id)

    amount_str = format_usd(gw.reward_amount_usd)
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"💳 <b>Claim Your {amount_str} (BEP20 USDT)</b>\n\n"
        f"Please send your <b>BEP20 (BNB Smart Chain) Wallet Address</b> now:\n"
        f"<i>Example:</i> <code>0x71C7656EC7ab88b098defB751B7401B5f6d8976F</code>\n\n"
        f"⚠️ <b>Strict Anti-Fraud Notice:</b>\n"
        f"• Only <b>BEP20 (BSC)</b> addresses are supported.\n"
        f"• Each wallet address can only be used <b>once</b> in this giveaway. Reusing a wallet across multiple accounts results in an immediate ban from this giveaway.",
        parse_mode="HTML",
        reply_markup=user_cancel_claim_keyboard(gw.id),
    )


@router.callback_query(F.data.startswith("claim:cancel:"))
async def cb_cancel_claim(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Claim cancelled.")
    await callback.message.edit_text("❌ Claim cancelled. You can reopen the giveaway link anytime while slots remain.")  # type: ignore[union-attr]


@router.message(UserClaimStates.waiting_wallet_address)
async def msg_receive_bep20_wallet(
    message: Message,
    bot: Bot,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    state: FSMContext,
) -> None:
    user = message.from_user
    if not user:
        await state.clear()
        return

    data = await state.get_data()
    gw_id = data.get("claim_giveaway_id")
    if not gw_id:
        await state.clear()
        return

    raw_addr = (message.text or "").strip()
    if not is_valid_bsc_address(raw_addr):
        await message.answer(
            "❌ <b>Invalid BEP20 (BSC) Wallet Address!</b>\n\n"
            "A valid BSC address starts with <code>0x</code> followed by 40 hexadecimal characters.\n"
            "Please send a valid BEP20 wallet address:",
            parse_mode="HTML",
            reply_markup=user_cancel_claim_keyboard(int(gw_id)),
        )
        return

    checksum_addr = bsc_service.to_checksum_address(raw_addr)

    # Fetch fresh giveaway & enforce live uncached channel membership right before reserving slot
    gw_check = await repo.get_giveaway_by_id(int(gw_id), use_cache=False)
    if not gw_check:
        await state.clear()
        await message.answer("❌ Giveaway not found.")
        return

    joined_all, _ = await check_user_joined_all_channels(bot, gw_check, user.id, cache=repo.cache, use_cache=False)
    if not joined_all:
        await state.clear()
        await message.answer(
            f"{JOIN_CHANNELS_PROMPT_BN}\n\n"
            f"🎁 <b>Reward:</b> {format_usd(gw_check.reward_amount_usd)} (BEP20 USDT)",
            parse_mode="HTML",
            reply_markup=user_join_channels_keyboard(gw_check),
        )
        return

    # Atomic SELECT ... FOR UPDATE slot reservation + anti-wallet-reuse check
    reserve = await repo.reserve_claim_slot(
        giveaway_id=int(gw_id),
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        wallet_address_checksum=checksum_addr,
    )
    await state.clear()

    if reserve.status == ClaimReserveStatus.WALLET_REUSE_BANNED:
        await message.answer(
            "🚫 <b>Payout Rejected — Banned From This Giveaway</b>\n\n"
            "This BEP20 wallet address has <b>already been used</b> in this giveaway.\n"
            "Your Telegram account has been banned from <b>this specific giveaway</b> due to multi-account wallet reuse.\n\n"
            "<i>Note: This ban applies only to this giveaway. You remain eligible for future giveaways using your own unique wallet.</i>",
            parse_mode="HTML",
        )
        return

    if reserve.status == ClaimReserveStatus.BANNED_FROM_GIVEAWAY:
        await message.answer(
            "🚫 <b>You are banned from this giveaway</b> due to multi-account wallet reuse.",
            parse_mode="HTML",
        )
        return

    if reserve.status == ClaimReserveStatus.ALREADY_CLAIMED:
        tx_note = f"\n🔗 TxHash: <code>{escape(reserve.existing_tx_hash)}</code>" if reserve.existing_tx_hash else ""
        await message.answer(f"✅ You have already claimed this giveaway!{tx_note}", parse_mode="HTML")
        return

    if reserve.status != ClaimReserveStatus.RESERVED or not reserve.claim or not reserve.creator_admin or not reserve.giveaway:
        await message.answer(f"⚠️ {escape(reserve.message or 'Unable to process claim right now.')}", parse_mode="HTML")
        return

    gw = reserve.giveaway
    claim = reserve.claim
    creator = reserve.creator_admin
    amount_str = format_usd(claim.amount_usd)

    status_msg = await message.answer(
        f"⏳ <b>Processing Instant Auto-Payout...</b>\n\n"
        f"💵 Amount: <b>{amount_str}</b> (BEP20 USDT)\n"
        f"🏦 To: <code>{escape(short_address(checksum_addr))}</code>\n"
        f"🌐 Network: BNB Smart Chain (BSC)",
        parse_mode="HTML",
    )

    # Execute on-chain BEP20 USDT payout (via baw MPC or fallback key) + receipt & Transfer log verification
    try:
        payout = await bsc_service.send_usdt_payout(
            encrypted_agent_key=creator.encrypted_agent_key,  # type: ignore[arg-type]
            expected_sender_address=creator.wallet_address,  # type: ignore[arg-type]
            recipient_address=checksum_addr,
            amount_usd=claim.amount_usd,
            admin_id=creator.id,
        )
    except PayoutRevertedError as exc:
        # Transaction reverted on-chain (status == 0): free slot cleanly so counts remain exact
        await repo.rollback_failed_claim(
            claim.id,
            str(exc),
            allow_reverted_rollback=True,
        )
        reverted_url = f"{settings.bscscan_base_url}/tx/{exc.tx_hash}"
        await safe_edit_or_send(
            status_msg,
            "⚠️ <b>On-Chain Payout Reverted</b>\n\n"
            "The BSC transfer reverted on-chain (your slot was automatically released and not consumed). "
            "Please notify the giveaway admin or try again once funds are topped up.\n"
            f'🔍 <a href="{escape(reverted_url)}">View Reverted Tx on BscScan</a>',
            disable_web_page_preview=True,
        )
        try:
            await bot.send_message(
                chat_id=gw.creator_telegram_id,
                text=(
                    f"⚠️ <b>On-Chain Payout REVERTED on Giveaway #{gw.id}</b>\n"
                    f"User: @{escape(user.username or str(user.id))}\n"
                    f"Amount: {amount_str}\n"
                    f"TxHash: <code>{escape(exc.tx_hash)}</code>\n\n"
                    f"Slot was released cleanly. Please verify your Agent Wallet BEP20 USDT &amp; BNB balances."
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
        return
    except PayoutBroadcastError as exc:
        # Roll back reserved slot cleanly since tx never broadcasted
        await repo.rollback_failed_claim(claim.id, str(exc))
        await safe_edit_or_send(
            status_msg,
            "⚠️ <b>Payout Temporarily Failed</b>\n\n"
            "The blockchain transaction could not be sent right now (your slot was not consumed). "
            "Please try again shortly or contact the giveaway admin.",
        )
        # Notify creator admin silently so they can top up USDT/BNB if needed
        try:
            await bot.send_message(
                chat_id=gw.creator_telegram_id,
                text=(
                    f"⚠️ <b>Payout Failed on Giveaway #{gw.id}</b>\n"
                    f"User: @{escape(user.username or str(user.id))}\n"
                    f"Amount: {amount_str}\n"
                    f"Reason: <code>{escape(str(exc)[:300])}</code>\n\n"
                    f"Please check your Agent Wallet USDT &amp; BNB gas balance."
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
        return

    # Persist refreshed encrypted baw session bundle in Supabase if updated during MPC signing
    if payout.refreshed_encrypted_bundle:
        try:
            await repo.update_admin_encrypted_bundle(creator.id, payout.refreshed_encrypted_bundle)
        except Exception as bundle_exc:
            logger.warning("Non-fatal error persisting refreshed baw bundle for admin_id=%s: %s", creator.id, bundle_exc)

    # Finalize PAID claim and check if 100% completed
    finalized = await repo.finalize_claim_paid(claim.id, payout.tx_hash)

    confirm_line = (
        f"⛓ <b>On-Chain Status:</b> Confirmed (Block #{payout.block_number})"
        if payout.confirmed_on_chain and payout.block_number is not None
        else "⛓ <b>On-Chain Status:</b> Broadcasted to BSC (confirming)"
    )
    await safe_edit_or_send(
        status_msg,
        f"✅ <b>Payout Sent Successfully!</b>\n\n"
        f"💵 <b>Amount:</b> <b>{amount_str}</b> (BEP20 USDT)\n"
        f"🏦 <b>Wallet:</b> <code>{escape(checksum_addr)}</code>\n"
        f"🌐 <b>Network:</b> BNB Smart Chain (BSC)\n"
        f"{confirm_line}\n"
        f"🧾 <b>TxHash:</b> <code>{escape(payout.tx_hash)}</code>\n\n"
        f'🔍 <a href="{escape(payout.bscscan_url)}">View Transaction on BscScan</a>',
        disable_web_page_preview=True,
    )

    # Auto-Complete Winner List (Ready to Forward) when claimed_slots == total_slots
    if finalized.just_completed:
        try:
            await bot.send_message(
                chat_id=finalized.giveaway.creator_telegram_id,
                text=(
                    f"🏁 <b>Giveaway #{finalized.giveaway.id} 100% Completed!</b>\n"
                    f"👇 Ready-to-forward <b>Verified Winners &amp; Payout Proof Post</b> below:"
                ),
                parse_mode="HTML",
            )
            chunks = format_winner_report_chunks(
                gw=finalized.giveaway,
                paid_claims=finalized.all_paid_claims,
                bscscan_base_url=settings.bscscan_base_url,
                is_early_delete=False,
            )
            for chunk in chunks:
                await bot.send_message(
                    chat_id=finalized.giveaway.creator_telegram_id,
                    text=chunk,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
        except Exception as exc:
            logger.error(
                "Giveaway #%s completed, but failed sending auto-winner report to admin %s: %s",
                finalized.giveaway.id,
                finalized.giveaway.creator_telegram_id,
                exc,
            )
