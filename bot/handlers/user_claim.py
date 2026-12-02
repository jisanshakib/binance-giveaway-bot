"""User Join Flow, Channel Verification, Anti-Wallet-Reuse Banning, Auto BEP20 USDT Payout, and Auto-Complete Winner Report."""

from __future__ import annotations

import asyncio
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
from bot.validators import is_valid_bsc_address
from config import Settings
from database.models import Giveaway
from database.repository import ClaimReserveResult, ClaimReserveStatus, GiveawayRepository
from utils.cache import BotCache

logger = logging.getLogger(__name__)
router = Router(name="user_claim")

JOIN_CHANNELS_PROMPT_BN = "⚠️ এই চ্যানেলগুলোতে জয়েন করে আসুন:"


def _eligibility_alert_bn(result: ClaimReserveResult) -> str:
    """Return a concise Bangla alert message for non-eligible claim statuses."""
    if result.status == ClaimReserveStatus.NOT_FOUND:
        return "❌ গিভঅ্যাওয়ে পাওয়া যায়নি।"
    if result.status == ClaimReserveStatus.BANNED_FROM_GIVEAWAY:
        return "🚫 মাল্টি-অ্যাকাউন্টে একই ওয়ালেট ব্যবহারের কারণে আপনি এই গিভঅ্যাওয়ে থেকে ব্যান হয়েছেন।"
    if result.status == ClaimReserveStatus.WALLET_REUSE_BANNED:
        return "🚫 এই ওয়ালেট অ্যাড্রেসটি আগেই এই গিভঅ্যাওয়েতে ব্যবহৃত হয়েছে।"
    if result.status == ClaimReserveStatus.ALREADY_CLAIMED:
        return "✅ আপনি ইতিমধ্যেই এই গিভঅ্যাওয়ে ক্লেইম করেছেন।"
    if result.status == ClaimReserveStatus.NOT_IN_PRIORITY_LIST:
        return "⭐ এটি একটি Priority গিভঅ্যাওয়ে — আপনার @username অনুমোদিত তালিকায় নেই।"
    if result.status == ClaimReserveStatus.SLOTS_FULL:
        return "🏁 এই গিভঅ্যাওয়ের সব স্লট ইতিমধ্যেই ক্লেইম হয়ে গেছে!"
    if result.status == ClaimReserveStatus.ADMIN_WALLET_MISSING:
        return "⚠️ আয়োজকের পে-আউট ওয়ালেট সাময়িকভাবে অনুপলব্ধ। অনুগ্রহ করে অ্যাডমিনের সাথে যোগাযোগ করুন।"
    if result.status == ClaimReserveStatus.NOT_ACTIVE:
        status_map = {
            "PAUSED": "⏸ এই গিভঅ্যাওয়ে বর্তমানে বিরতিতে রয়েছে।",
            "COMPLETED": "🏁 এই গিভঅ্যাওয়ে ১০০% সম্পন্ন হয়েছে!",
            "DELETED": "🗑 এই গিভঅ্যাওয়ে বন্ধ করে দেওয়া হয়েছে।",
        }
        gw_status = result.giveaway.status if result.giveaway else ""
        return status_map.get(gw_status, "⚠️ এই গিভঅ্যাওয়ে বর্তমানে চালু নেই।")
    return "⚠️ এই মুহূর্তে ক্লেইম করা যাচ্ছে না।"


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

    channels = [ch for ch in (gw.required_channels or []) if ch.get("chat_id") is not None]

    async def _check_one(ch: dict) -> str | None:
        chat_id = ch["chat_id"]
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            status = member.status
            is_member = status in ("member", "administrator", "creator") or (
                status == "restricted" and getattr(member, "is_member", False)
            )
            if not is_member:
                return ch.get("title") or ch.get("username") or str(chat_id)
            return None
        except Exception as exc:
            logger.warning("get_chat_member failed for chat=%s user=%s: %s", chat_id, user_id, exc)
            return ch.get("title") or ch.get("username") or str(chat_id)

    results = await asyncio.gather(*(_check_one(ch) for ch in channels)) if channels else []
    missing = [name for name in results if name is not None]

    joined_all = len(missing) == 0
    if cache is not None and cache_key is not None:
        if joined_all:
            cache.set(cache_key, True, cache.CHANNEL_VERIFY_TTL)
        else:
            cache.invalidate_channel_verify(gw.id, user_id)
    return joined_all, missing


def _format_reward_claim_page(gw: Giveaway) -> str:
    amount_str = format_usd(gw.reward_amount_usd)
    mode_tag = "⚡ FCFS" if gw.mode == "FCFS" else "⭐ Priority এক্সক্লুসিভ"
    return (
        f"🎉 <b>ভেরিফিকেশন সফল হয়েছে!</b>\n\n"
        f"🏷 <b>গিভঅ্যাওয়ে:</b> {escape(gw.title)}\n"
        f"⚙️ <b>মোড:</b> {mode_tag}\n"
        f"💵 <b>আপনার রিওয়ার্ড:</b> <b>{amount_str}</b> (BEP20 USDT)\n"
        f"📊 <b>বাকি স্লট:</b> {gw.remaining_slots} / {gw.total_slots}\n\n"
        f"আপনার BSC ওয়ালেটে সাথে সাথে <b>{amount_str}</b> পেতে নিচের বাটনে ট্যাপ করুন!"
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
        await message.answer("❌ গিভঅ্যাওয়ে পাওয়া যায়নি অথবা লিংকটি সঠিক নয়।")
        return

    # Pre-check eligibility (status, per-giveaway ban, already claimed, priority allowlist, slots)
    elig = await repo.check_user_eligibility(gw.id, user.id, user.username)
    if elig.status == ClaimReserveStatus.BANNED_FROM_GIVEAWAY:
        await message.answer(
            "🚫 <b>অ্যাক্সেস বাতিল</b>\n\n"
            "মাল্টি-অ্যাকাউন্টে একই ওয়ালেট ব্যবহারের কারণে আপনি <b>এই গিভঅ্যাওয়ে</b> থেকে ব্যান হয়েছেন।",
            parse_mode="HTML",
        )
        return
    if elig.status == ClaimReserveStatus.ALREADY_CLAIMED:
        tx_note = f"\n🔗 TxHash: <code>{escape(elig.existing_tx_hash)}</code>" if elig.existing_tx_hash else ""
        await message.answer(
            f"✅ <b>আপনি ইতিমধ্যেই এই গিভঅ্যাওয়ে ক্লেইম করেছেন!</b>{tx_note}",
            parse_mode="HTML",
        )
        return
    if elig.status == ClaimReserveStatus.NOT_ACTIVE:
        status_label = {
            "PAUSED": "⏸ এই গিভঅ্যাওয়ে বর্তমানে আয়োজক কর্তৃক <b>বিরতিতে</b> রাখা হয়েছে।",
            "COMPLETED": "🏁 এই গিভঅ্যাওয়ে <b>১০০% সম্পন্ন</b> হয়েছে! সব স্লট ক্লেইম হয়ে গেছে।",
            "DELETED": "🗑 এই গিভঅ্যাওয়ে শেষ হয়ে গেছে এবং আর চালু নেই।",
        }.get(gw.status, "⚠️ এই গিভঅ্যাওয়ে বর্তমানে চালু নেই।")
        await message.answer(status_label, parse_mode="HTML")
        return
    if elig.status == ClaimReserveStatus.SLOTS_FULL:
        await message.answer("🏁 <b>এই গিভঅ্যাওয়ের সব স্লট ইতিমধ্যেই ক্লেইম হয়ে গেছে!</b>", parse_mode="HTML")
        return
    if elig.status == ClaimReserveStatus.NOT_IN_PRIORITY_LIST:
        await message.answer(
            "⭐ <b>Priority গিভঅ্যাওয়ে</b>\n\n"
            "দুঃখিত, আপনার টেলিগ্রাম <code>@username</code> এই Priority গিভঅ্যাওয়ের অনুমোদিত তালিকায় নেই।",
            parse_mode="HTML",
        )
        return

    # Check required channels (short-TTL cache for positive joins; negative never cached)
    joined_all, _ = await check_user_joined_all_channels(bot, gw, user.id, cache=repo.cache, use_cache=True)
    if not joined_all:
        await message.answer(
            f"{JOIN_CHANNELS_PROMPT_BN}\n\n"
            f"🎁 <b>রিওয়ার্ড:</b> {format_usd(gw.reward_amount_usd)} (BEP20 USDT)",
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
        await callback.answer("❌ গিভঅ্যাওয়ে পাওয়া যায়নি।", show_alert=True)
        return

    if elig.status != ClaimReserveStatus.RESERVED:
        await callback.answer(_eligibility_alert_bn(elig), show_alert=True)
        return

    # Always run live check when user explicitly taps [চেক ও ভেরিফাই]
    joined_all, missing = await check_user_joined_all_channels(bot, gw, user.id, cache=repo.cache, use_cache=False)
    if not joined_all:
        await callback.answer(
            f"⚠️ আগে সবগুলো চ্যানেলে জয়েন করুন! বাকি আছে: {len(missing)}টি",
            show_alert=True,
        )
        return

    await callback.answer("✅ ভেরিফাই হয়েছে! এখন ক্লেইম করতে পারবেন।")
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
        await callback.answer(_eligibility_alert_bn(elig), show_alert=True)
        return

    # Re-confirm channel membership before accepting address (uses short 15s positive cache)
    joined_all, _ = await check_user_joined_all_channels(bot, gw, user.id, cache=repo.cache, use_cache=True)
    if not joined_all:
        await callback.answer("⚠️ সবগুলো আবশ্যক চ্যানেলে জয়েন থাকুন!", show_alert=True)
        await callback.message.edit_text(  # type: ignore[union-attr]
            f"{JOIN_CHANNELS_PROMPT_BN}\n\n"
            f"🎁 <b>রিওয়ার্ড:</b> {format_usd(gw.reward_amount_usd)} (BEP20 USDT)",
            parse_mode="HTML",
            reply_markup=user_join_channels_keyboard(gw),
        )
        return

    await callback.answer()
    await state.set_state(UserClaimStates.waiting_wallet_address)
    await state.update_data(claim_giveaway_id=gw.id)

    amount_str = format_usd(gw.reward_amount_usd)
    await callback.message.edit_text(  # type: ignore[union-attr]
        f"💳 <b>আপনার {amount_str} (BEP20 USDT) ক্লেইম করুন</b>\n\n"
        f"এখন আপনার <b>BEP20 (BNB Smart Chain) ওয়ালেট অ্যাড্রেস</b> পাঠান:\n"
        f"<i>উদাহরণ:</i> <code>0x71C7656EC7ab88b098defB751B7401B5f6d8976F</code>\n\n"
        f"⚠️ <b>সতর্কতা:</b>\n"
        f"• শুধুমাত্র <b>BEP20 (BSC)</b> অ্যাড্রেস সাপোর্টেড।\n"
        f"• এই গিভঅ্যাওয়েতে প্রতিটি ওয়ালেট অ্যাড্রেস মাত্র <b>একবার</b> ব্যবহার করা যাবে। একাধিক অ্যাকাউন্টে একই ওয়ালেট দিলে সাথে সাথে এই গিভঅ্যাওয়ে থেকে ব্যান করা হবে।",
        parse_mode="HTML",
        reply_markup=user_cancel_claim_keyboard(gw.id),
    )


@router.callback_query(F.data.startswith("claim:cancel:"))
async def cb_cancel_claim(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("ক্লেইম বাতিল করা হয়েছে।")
    await callback.message.edit_text("❌ ক্লেইম বাতিল করা হয়েছে। স্লট থাকা অবস্থায় যেকোনো সময় গিভঅ্যাওয়ে লিংক খুলে আবার চেষ্টা করতে পারবেন।")  # type: ignore[union-attr]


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
            "❌ <b>অবৈধ BEP20 (BSC) ওয়ালেট অ্যাড্রেস!</b>\n\n"
            "সঠিক BSC অ্যাড্রেস <code>0x</code> দিয়ে শুরু হয় এবং এর পর ৪০টি হেক্সাডেসিমাল অক্ষর থাকে।\n"
            "অনুগ্রহ করে সঠিক BEP20 ওয়ালেট অ্যাড্রেস পাঠান:",
            parse_mode="HTML",
            reply_markup=user_cancel_claim_keyboard(int(gw_id)),
        )
        return

    checksum_addr = bsc_service.to_checksum_address(raw_addr)

    # Fetch fresh giveaway & enforce live uncached channel membership right before reserving slot
    gw_check = await repo.get_giveaway_by_id(int(gw_id), use_cache=False)
    if not gw_check:
        await state.clear()
        await message.answer("❌ গিভঅ্যাওয়ে পাওয়া যায়নি।")
        return

    joined_all, _ = await check_user_joined_all_channels(bot, gw_check, user.id, cache=repo.cache, use_cache=False)
    if not joined_all:
        await state.clear()
        await message.answer(
            f"{JOIN_CHANNELS_PROMPT_BN}\n\n"
            f"🎁 <b>রিওয়ার্ড:</b> {format_usd(gw_check.reward_amount_usd)} (BEP20 USDT)",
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
            "🚫 <b>পে-আউট বাতিল — এই গিভঅ্যাওয়ে থেকে ব্যান</b>\n\n"
            "এই BEP20 ওয়ালেট অ্যাড্রেসটি <b>আগেই এই গিভঅ্যাওয়েতে ব্যবহৃত হয়েছে</b>।\n"
            "মাল্টি-অ্যাকাউন্টে একই ওয়ালেট ব্যবহারের কারণে আপনার অ্যাকাউন্টটি <b>শুধুমাত্র এই গিভঅ্যাওয়ে</b> থেকে ব্যান করা হয়েছে।\n\n"
            "<i>নোট: এই ব্যান শুধু এই গিভঅ্যাওয়ের জন্য প্রযোজ্য। ভবিষ্যতের গিভঅ্যাওয়েতে নিজস্ব ইউনিক ওয়ালেট দিয়ে অংশ নিতে পারবেন।</i>",
            parse_mode="HTML",
        )
        return

    if reserve.status == ClaimReserveStatus.BANNED_FROM_GIVEAWAY:
        await message.answer(
            "🚫 মাল্টি-অ্যাকাউন্টে একই ওয়ালেট ব্যবহারের কারণে আপনি <b>এই গিভঅ্যাওয়ে থেকে ব্যান</b> হয়েছেন।",
            parse_mode="HTML",
        )
        return

    if reserve.status == ClaimReserveStatus.ALREADY_CLAIMED:
        tx_note = f"\n🔗 TxHash: <code>{escape(reserve.existing_tx_hash)}</code>" if reserve.existing_tx_hash else ""
        await message.answer(f"✅ আপনি ইতিমধ্যেই এই গিভঅ্যাওয়ে ক্লেইম করেছেন!{tx_note}", parse_mode="HTML")
        return

    if reserve.status != ClaimReserveStatus.RESERVED or not reserve.claim or not reserve.creator_admin or not reserve.giveaway:
        await message.answer(f"{escape(_eligibility_alert_bn(reserve))}", parse_mode="HTML")
        return

    gw = reserve.giveaway
    claim = reserve.claim
    creator = reserve.creator_admin
    amount_str = format_usd(claim.amount_usd)

    status_msg = await message.answer(
        f"⏳ <b>তাৎক্ষণিক অটো-পেআউট পাঠানো হচ্ছে...</b>\n\n"
        f"💵 পরিমাণ: <b>{amount_str}</b> (BEP20 USDT)\n"
        f"🏦 ওয়ালেট: <code>{escape(short_address(checksum_addr))}</code>\n"
        f"🌐 নেটওয়ার্ক: BNB Smart Chain (BSC)",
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
            "⚠️ <b>অন-চেইন পে-আউট রিভার্ট হয়েছে</b>\n\n"
            "BSC ট্রান্সফারটি অন-চেইনে সম্পন্ন হয়নি (আপনার স্লট স্বয়ংক্রিয়ভাবে ফেরত দেওয়া হয়েছে)। "
            "অনুগ্রহ করে গিভঅ্যাওয়ে অ্যাডমিনকে জানান অথবা ফান্ড টপ-আপ হলে আবার চেষ্টা করুন।\n"
            f'🔍 <a href="{escape(reverted_url)}">BscScan-এ লেনদেন দেখুন</a>',
            disable_web_page_preview=True,
        )
        try:
            await bot.send_message(
                chat_id=gw.creator_telegram_id,
                text=(
                    f"⚠️ <b>গিভঅ্যাওয়ে #{gw.id}-এ অন-চেইন পে-আউট রিভার্ট হয়েছে</b>\n"
                    f"ইউজার: @{escape(user.username or str(user.id))}\n"
                    f"পরিমাণ: {amount_str}\n"
                    f"TxHash: <code>{escape(exc.tx_hash)}</code>\n\n"
                    f"স্লটটি স্বয়ংক্রিয়ভাবে মুক্ত হয়েছে। অনুগ্রহ করে আপনার ওয়ালেটের BEP20 USDT ও BNB ব্যালেন্স চেক করুন।"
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
            "⚠️ <b>পে-আউট সাময়িকভাবে ব্যর্থ হয়েছে</b>\n\n"
            "এই মুহূর্তে ব্লকচেইন লেনদেন পাঠানো যায়নি (আপনার স্লট খরচ হয়নি)। "
            "কিছুক্ষণ পর আবার চেষ্টা করুন অথবা গিভঅ্যাওয়ে অ্যাডমিনের সাথে যোগাযোগ করুন।",
        )
        # Notify creator admin silently so they can top up USDT/BNB if needed
        try:
            await bot.send_message(
                chat_id=gw.creator_telegram_id,
                text=(
                    f"⚠️ <b>গিভঅ্যাওয়ে #{gw.id}-এ পে-আউট ব্যর্থ হয়েছে</b>\n"
                    f"ইউজার: @{escape(user.username or str(user.id))}\n"
                    f"পরিমাণ: {amount_str}\n"
                    f"কারণ: <code>{escape(str(exc)[:300])}</code>\n\n"
                    f"অনুগ্রহ করে আপনার ওয়ালেটের USDT ও BNB গ্যাস ব্যালেন্স এবং Developer Mode চেক করুন।"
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
        f"⛓ <b>অন-চেইন স্ট্যাটাস:</b> কনফার্মড (Block #{payout.block_number})"
        if payout.confirmed_on_chain and payout.block_number is not None
        else "⛓ <b>অন-চেইন স্ট্যাটাস:</b> BSC-তে পাঠানো হয়েছে (কনফার্ম হচ্ছে)"
    )
    await safe_edit_or_send(
        status_msg,
        f"✅ <b>পে-আউট সফলভাবে পাঠানো হয়েছে!</b>\n\n"
        f"💵 <b>পরিমাণ:</b> <b>{amount_str}</b> (BEP20 USDT)\n"
        f"🏦 <b>ওয়ালেট:</b> <code>{escape(checksum_addr)}</code>\n"
        f"🌐 <b>নেটওয়ার্ক:</b> BNB Smart Chain (BSC)\n"
        f"{confirm_line}\n"
        f"🧾 <b>TxHash:</b> <code>{escape(payout.tx_hash)}</code>\n\n"
        f'🔍 <a href="{escape(payout.bscscan_url)}">BscScan-এ লেনদেন দেখুন</a>',
        disable_web_page_preview=True,
    )

    # Auto-Complete Winner List (Ready to Forward) when claimed_slots == total_slots
    if finalized.just_completed:
        try:
            await bot.send_message(
                chat_id=finalized.giveaway.creator_telegram_id,
                text=(
                    f"🏁 <b>গিভঅ্যাওয়ে #{finalized.giveaway.id} ১০০% সম্পন্ন হয়েছে!</b>\n"
                    f"👇 চ্যানেলে ফরওয়ার্ড করার জন্য রেডি <b>বিজয়ী ও পে-আউট প্রমাণ পোস্ট</b> নিচে দেওয়া হলো:"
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
