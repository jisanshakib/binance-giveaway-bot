"""Binance Agentic Wallet (baw) Concise Bangla QR + Link Pairing, Cancel Flow, Live Status & Clean Sign-Out."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from html import escape

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from blockchain.baw_service import BawCLIError, BawWalletService, BawWalletSettings, is_baw_bundle
from blockchain.bsc_service import BSCService
from blockchain.crypto import create_wallet_session_jwt, generate_session_nonce
from bot.formatters import format_usd, safe_edit_or_send, short_address
from bot.keyboards import (
    admin_bottom_menu_keyboard,
    normalize_menu_text,
    wallet_connect_keyboard,
    wallet_connected_keyboard,
    wallet_disconnect_confirm_keyboard,
)
from bot.qr_utils import generate_qr_input_file
from bot.states import WalletConnectStates
from config import Settings
from database.models import Admin
from database.repository import GiveawayRepository

logger = logging.getLogger(__name__)
router = Router(name="wallet")

# Per-admin active pairing verification task (allows instant cancellation on Cancel button)
_ACTIVE_PAIRING_TASKS: dict[int, asyncio.Task] = {}

_WALLET_CANCEL_TEXTS = {"ক্যানসেল", "❌ ক্যানসেল", "cancel", "❌ cancel", "বাতিল", "❌ বাতিল"}


def _format_admin_homepage_text(admin: Admin) -> str:
    role_label = "👑 ওনার" if admin.role == "OWNER" else "🛡 অ্যাডমিন"
    if admin.is_wallet_connected and admin.wallet_address:
        wallet_line = f"🟢 কানেক্টেড: <code>{escape(short_address(admin.wallet_address))}</code>"
    else:
        wallet_line = "🔴 কানেক্টেড নয় (গিভঅ্যাওয়ে তৈরির আগে কানেক্ট করুন)"

    return (
        f"⚡ <b>গিভঅ্যাওয়ে অ্যাডমিন প্যানেল</b>\n\n"
        f"👤 <b>রোল:</b> {role_label}\n"
        f"💼 <b>ওয়ালেট:</b> {wallet_line}\n"
        f"🌐 <b>নেটওয়ার্ক:</b> BSC (BEP20 USDT)\n\n"
        f"নিচের মেনু থেকে আপনার পছন্দের অপশন বেছে নিন:"
    )


def _format_dev_mode_lines(settings: BawWalletSettings | None) -> list[str]:
    if settings is None:
        return ["⚙️ <b>Developer Mode:</b> <i>Binance App-এ অন রাখুন</i>"]
    ready, _ = settings.is_auto_payout_ready
    if ready:
        return ["⚙️ <b>Developer Mode:</b> 🟢 চালু আছে"]
    return [
        "⚙️ <b>Developer Mode:</b> 🔴 বন্ধ / মেয়াদোত্তীর্ণ",
        "⚠️ <i>অটো-পেআউটের জন্য Binance Agentic Wallet-এ Developer Mode অন রাখুন।</i>",
    ]


async def cancel_active_pairing(
    *,
    admin: Admin,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
) -> None:
    """Immediately expire active pairing code/session and cancel any running verify subprocess."""
    # 1. Bump baw pairing nonce first so any finishing verify call is ignored
    baw_service.bump_pairing_nonce(admin.id)

    # 2. Cancel running background verify task & terminate baw subprocess cleanly
    existing_task = _ACTIVE_PAIRING_TASKS.pop(admin.id, None)
    if existing_task is not None and not existing_task.done():
        existing_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await existing_task

    # 3. Clear unpaired local baw session if admin does not currently have a bound wallet
    if not admin.is_wallet_connected:
        with contextlib.suppress(Exception):
            await baw_service.cancel_admin_pairing(admin.id, clear_unpaired_session=True)

    # 4. Expire all PENDING /connect-wallet web-bridge JWT sessions in Supabase
    with contextlib.suppress(Exception):
        await repo.expire_pending_wallet_sessions(admin.id)


async def _send_web_bridge_fallback(
    target_message: Message,
    *,
    admin: Admin,
    settings: Settings,
    repo: GiveawayRepository,
    state: FSMContext | None = None,
    header_note: str | None = None,
) -> None:
    """Fallback FastAPI /connect-wallet Link + QR bridge when baw CLI is not installed locally."""
    if admin.telegram_user_id is None:
        await target_message.answer("⚠️ আপনার টেলিগ্রাম আইডি পাওয়া যায়নি। অনুগ্রহ করে /start দিন।")
        return

    jti = uuid.uuid4().hex
    nonce = generate_session_nonce()
    jwt_token, issued_at, expires_at = create_wallet_session_jwt(
        secret_key=settings.jwt_secret_key,
        admin_db_id=admin.id,
        telegram_user_id=admin.telegram_user_id,
        username=admin.username,
        jti=jti,
        nonce=nonce,
        ttl_minutes=settings.wallet_session_ttl_minutes,
    )
    await repo.create_wallet_session(
        admin_id=admin.id,
        telegram_user_id=admin.telegram_user_id,
        telegram_username=admin.username,
        jti=jti,
        nonce=nonce,
        issued_at=issued_at,
        expires_at=expires_at,
    )
    if state is not None:
        await state.set_state(WalletConnectStates.waiting_pairing)

    connect_url = f"{settings.normalized_app_domain}/connect-wallet?token={jwt_token}"
    qr_photo = await asyncio.to_thread(generate_qr_input_file, connect_url)
    prefix = f"{header_note}\n\n" if header_note else ""
    caption = (
        f"{prefix}"
        f"🔗 <b>ওয়ালেট কানেক্ট করুন</b>\n\n"
        f"QR কোডটি স্ক্যান করুন অথবা নিচের বাটনে ট্যাপ করে আপনার BSC ওয়ালেট কানেক্ট করুন।\n"
        f"বাতিল করতে নিচের <b>❌ ক্যানসেল</b> বাটনে ট্যাপ করুন।"
    )
    await target_message.answer_photo(
        photo=qr_photo,
        caption=caption,
        parse_mode="HTML",
        reply_markup=wallet_connect_keyboard(connect_url),
    )


async def send_wallet_connect_qr_and_link(
    target_message: Message,
    *,
    bot: Bot,
    admin: Admin,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    state: FSMContext | None = None,
    header_note: str | None = None,
    force_new: bool = False,
) -> None:
    """Pair admin's Binance Agentic Wallet with concise Bangla QR + Link + Cancel button."""
    if admin.telegram_user_id is None:
        await target_message.answer("⚠️ আপনার টেলিগ্রাম আইডি পাওয়া যায়নি। অনুগ্রহ করে /start দিন।")
        return

    # Cancel any prior in-flight pairing task for this admin before starting a fresh one
    prev_task = _ACTIVE_PAIRING_TASKS.pop(admin.id, None)
    if prev_task is not None and not prev_task.done():
        baw_service.bump_pairing_nonce(admin.id)
        prev_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await prev_task

    if not baw_service.is_available():
        logger.warning("baw CLI unavailable — falling back to FastAPI /connect-wallet bridge.")
        await _send_web_bridge_fallback(
            target_message,
            admin=admin,
            settings=settings,
            repo=repo,
            state=state,
            header_note=header_note,
        )
        return

    try:
        pairing = await baw_service.start_admin_pairing(
            admin.id,
            stored_bundle=admin.encrypted_agent_key,
            force_new=force_new,
        )
    except Exception as exc:
        logger.error("baw start_admin_pairing failed for admin_id=%s: %s", admin.id, exc)
        await target_message.answer(
            "❌ ওয়ালেট পেয়ারিং শুরু করা যায়নি। একটু পর আবার চেষ্টা করুন।",
            parse_mode="HTML",
        )
        return

    if pairing.already_connected and pairing.wallet_address:
        try:
            connected = await baw_service.fetch_connected_wallet(
                admin.id, stored_bundle=admin.encrypted_agent_key
            )
            await repo.bind_admin_baw_wallet(
                admin_id=admin.id,
                wallet_address=connected.wallet_address,
                encrypted_bundle=connected.encrypted_bundle,
                agent_id_name=connected.agent_id_name,
            )
            if state is not None:
                await state.clear()
            usdt_bal, bnb_bal, _ = await bsc_service.get_balances(connected.wallet_address)
            dev_lines = "\n".join(_format_dev_mode_lines(connected.settings))
            await target_message.answer(
                f"✅ <b>ওয়ালেট আগেই কানেক্টেড আছে:</b> <code>{escape(short_address(connected.wallet_address))}</code>\n\n"
                f"🏦 <code>{escape(connected.wallet_address)}</code>\n"
                f"💵 <b>USDT:</b> {format_usd(usdt_bal)} | ⛽ <b>BNB:</b> {bnb_bal:.6f}\n"
                f"{dev_lines}",
                parse_mode="HTML",
                reply_markup=wallet_connected_keyboard(),
            )
            return
        except Exception as exc:
            logger.warning("Already-connected refresh failed, restarting fresh pairing: %s", exc)
            pairing = await baw_service.start_admin_pairing(admin.id, force_new=True)

    if state is not None:
        await state.set_state(WalletConnectStates.waiting_pairing)

    # Concise Bangla pairing caption (QR + link + pairing code + short Developer Mode note)
    qr_photo = await asyncio.to_thread(
        generate_qr_input_file, pairing.url_for_web, "binance_agentic_wallet_qr.png"
    )
    prefix = f"{header_note}\n\n" if header_note else ""
    code_line = (
        f"🔑 <b>পেয়ারিং কোড:</b> <code>{escape(pairing.pairing_code)}</code>\n\n"
        if pairing.pairing_code
        else "\n"
    )
    caption = (
        f"{prefix}"
        f"🔗 <b>Binance Agentic Wallet কানেক্ট করুন</b>\n\n"
        f"১️⃣ Binance App দিয়ে এই QR কোড স্ক্যান করুন অথবা নিচের বাটনে ট্যাপ করুন।\n"
        f"২️⃣ অ্যাপে কানেকশন অ্যাপ্রুভ করুন।\n"
        f"{code_line}"
        f"💡 <i>অটো-পেআউটের জন্য Binance Agentic Wallet-এ <b>Developer Mode</b> অন রাখুন।</i>"
    )

    await target_message.answer_photo(
        photo=qr_photo,
        caption=caption,
        parse_mode="HTML",
        reply_markup=wallet_connect_keyboard(pairing.url_for_web),
    )

    pairing_nonce = baw_service.bump_pairing_nonce(admin.id)
    chat_id = admin.telegram_user_id
    is_owner = admin.role == "OWNER"

    async def _background_verify() -> None:
        try:
            connected = await baw_service.verify_pairing(admin.id, pairing.qr_code_id, pairing_nonce)
            if connected is None or baw_service.current_pairing_nonce(admin.id) != pairing_nonce:
                return

            await repo.bind_admin_baw_wallet(
                admin_id=admin.id,
                wallet_address=connected.wallet_address,
                encrypted_bundle=connected.encrypted_bundle,
                agent_id_name=connected.agent_id_name,
            )
            if state is not None and baw_service.current_pairing_nonce(admin.id) == pairing_nonce:
                with contextlib.suppress(Exception):
                    await state.clear()

            bal_line = ""
            try:
                usdt_bal, bnb_bal, _ = await bsc_service.get_balances(connected.wallet_address)
                bal_line = f"💵 <b>USDT:</b> {format_usd(usdt_bal)} | ⛽ <b>BNB:</b> {bnb_bal:.6f}\n"
            except Exception as bal_exc:
                logger.warning("Could not fetch balances right after baw pairing: %s", bal_exc)

            dev_lines = "\n".join(_format_dev_mode_lines(connected.settings))

            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"✅ <b>ওয়ালেট কানেক্টেড হয়েছে:</b> <code>{escape(short_address(connected.wallet_address))}</code>\n\n"
                    f"🏦 <b>অ্যাড্রেস (BEP20):</b>\n<code>{escape(connected.wallet_address)}</code>\n"
                    f"{bal_line}"
                    f"{dev_lines}\n\n"
                    f"এখন নিচের মেনু থেকে <b>➕ গিভঅ্যাওয়ে তৈরি করুন</b> ট্যাপ করতে পারেন।"
                ),
                parse_mode="HTML",
                reply_markup=admin_bottom_menu_keyboard(is_owner=is_owner, is_wallet_connected=True),
            )
        except asyncio.CancelledError:
            # Cancelled cleanly by admin tapping [❌ ক্যানসেল] or starting a new pairing
            return
        except Exception as exc:
            if baw_service.current_pairing_nonce(admin.id) != pairing_nonce:
                return
            if state is not None:
                with contextlib.suppress(Exception):
                    await state.clear()
            err_msg = str(exc)
            friendly = (
                "⏳ <b>পেয়ারিং লিংকের মেয়াদ শেষ হয়ে গেছে।</b>\nআবার <b>🔗 ওয়ালেট কানেক্ট করুন</b> বাটনে ট্যাপ করুন।"
                if ("expired" in err_msg.lower() or "QR_CODE_EXPIRED" in err_msg)
                else "❌ <b>ওয়ালেট কানেক্ট করা যায়নি।</b> অনুগ্রহ করে আবার চেষ্টা করুন।"
            )
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=friendly,
                    parse_mode="HTML",
                    reply_markup=admin_bottom_menu_keyboard(is_owner=is_owner, is_wallet_connected=False),
                )
            except Exception:
                pass
        finally:
            cur = _ACTIVE_PAIRING_TASKS.get(admin.id)
            if cur is asyncio.current_task():
                _ACTIVE_PAIRING_TASKS.pop(admin.id, None)

    task = asyncio.create_task(_background_verify(), name=f"baw-verify-admin-{admin.id}")
    _ACTIVE_PAIRING_TASKS[admin.id] = task


@router.callback_query(F.data == "wallet:connect_cancel")
async def cb_wallet_connect_cancel(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    """Immediately expire active pairing code/session, stop pairing, and return admin to homepage."""
    await state.clear()
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return

    await cancel_active_pairing(admin=admin, repo=repo, baw_service=baw_service)
    await callback.answer("❌ ওয়ালেট কানেক্ট বাতিল করা হয়েছে।")

    # Remove the expired QR / pairing message so stale code cannot be reused
    try:
        await callback.message.delete()  # type: ignore[union-attr]
    except Exception:
        with contextlib.suppress(Exception):
            await callback.message.edit_reply_markup(reply_markup=None)  # type: ignore[union-attr]

    await callback.message.answer(  # type: ignore[union-attr]
        "❌ <b>ওয়ালেট কানেক্ট বাতিল করা হয়েছে।</b>\n"
        "অ্যাক্টিভ পেয়ারিং কোড ও সেশন বাতিল হয়েছে।\n\n"
        + _format_admin_homepage_text(admin),
        parse_mode="HTML",
        reply_markup=admin_bottom_menu_keyboard(
            is_owner=(admin.role == "OWNER"),
            is_wallet_connected=admin.is_wallet_connected,
        ),
    )


@router.message(
    WalletConnectStates.waiting_pairing,
    F.text.func(lambda t: normalize_menu_text(t) in _WALLET_CANCEL_TEXTS),
)
async def msg_wallet_connect_cancel(
    message: Message,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    """Text fallback for cancelling active wallet connect flow."""
    await state.clear()
    if not admin:
        return

    await cancel_active_pairing(admin=admin, repo=repo, baw_service=baw_service)
    await message.answer(
        "❌ <b>ওয়ালেট কানেক্ট বাতিল করা হয়েছে।</b>\n"
        "অ্যাক্টিভ পেয়ারিং কোড ও সেশন বাতিল হয়েছে।\n\n"
        + _format_admin_homepage_text(admin),
        parse_mode="HTML",
        reply_markup=admin_bottom_menu_keyboard(
            is_owner=(admin.role == "OWNER"),
            is_wallet_connected=admin.is_wallet_connected,
        ),
    )


@router.callback_query(F.data == "wallet:menu")
async def cb_wallet_menu(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return

    await callback.answer()
    if not admin.is_wallet_connected or not admin.wallet_address:
        await send_wallet_connect_qr_and_link(
            callback.message,  # type: ignore[arg-type]
            bot=bot,
            admin=admin,
            settings=settings,
            repo=repo,
            bsc_service=bsc_service,
            baw_service=baw_service,
            state=state,
        )
        return

    await state.clear()
    extra_id = (
        f"🆔 <b>এজেন্ট আইডি:</b> <code>{escape(admin.owner_wallet_address)}</code>\n"
        if admin.owner_wallet_address and admin.owner_wallet_address != admin.wallet_address
        else ""
    )

    text = (
        f"💼 <b>ওয়ালেট স্ট্যাটাস</b>\n\n"
        f"🟢 <b>স্ট্যাটাস:</b> কানেক্টেড\n"
        f"🏦 <b>অ্যাড্রেস (BEP20):</b>\n<code>{escape(admin.wallet_address)}</code>\n"
        f"{extra_id}"
        f"🌐 <b>নেটওয়ার্ক:</b> BSC (BEP20 USDT)\n\n"
        f"<i>অটো-পেআউটের জন্য ওয়ালেটে USDT + সামান্য BNB রাখুন এবং Developer Mode অন রাখুন।</i>"
    )
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        text,
        reply_markup=wallet_connected_keyboard(),
    )


@router.callback_query(F.data == "wallet:connect")
async def cb_wallet_reconnect(
    callback: CallbackQuery,
    bot: Bot,
    admin: Admin | None,
    settings: Settings,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return
    await callback.answer("নতুন QR কোড তৈরি হচ্ছে...")
    await send_wallet_connect_qr_and_link(
        callback.message,  # type: ignore[arg-type]
        bot=bot,
        admin=admin,
        settings=settings,
        repo=repo,
        bsc_service=bsc_service,
        baw_service=baw_service,
        state=state,
        header_note="🔄 <b>ওয়ালেট পরিবর্তন / রিকানেক্ট</b>",
        force_new=True,
    )


@router.callback_query(F.data == "wallet:check_balance")
async def cb_wallet_check_balance(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    baw_service: BawWalletService,
) -> None:
    if not admin or not admin.is_wallet_connected or not admin.wallet_address:
        await callback.answer("⚠️ কোনো কানেক্টেড ওয়ালেট পাওয়া যায়নি।", show_alert=True)
        return

    await callback.answer("ব্যালেন্স চেক করা হচ্ছে...")

    async def _fetch_dev_status() -> str:
        if not (is_baw_bundle(admin.encrypted_agent_key) and baw_service.is_available()):
            return ""
        try:
            connected = await baw_service.fetch_connected_wallet(
                admin.id,
                stored_bundle=admin.encrypted_agent_key,
                include_agent_id=False,
            )
            await repo.update_admin_encrypted_bundle(admin.id, connected.encrypted_bundle)
            return "\n" + "\n".join(_format_dev_mode_lines(connected.settings))
        except BawCLIError as exc:
            if exc.is_session_expired:
                return "\n⚠️ <b>সেশনের মেয়াদ শেষ!</b> অনুগ্রহ করে আবার ওয়ালেট কানেক্ট করুন।"
            return ""
        except Exception:
            return ""

    # Run BSC RPC balance query and Binance Agentic Wallet Developer Mode check concurrently
    balances_task = bsc_service.get_balances(admin.wallet_address)
    dev_task = _fetch_dev_status()
    bal_result, dev_status_block = await asyncio.gather(
        balances_task,
        dev_task,
        return_exceptions=True,
    )
    if isinstance(bal_result, BaseException):
        logger.warning("Failed to query BSC balance: %s", bal_result)
        await callback.message.answer(  # type: ignore[union-attr]
            "❌ এই মুহূর্তে BSC ব্যালেন্স চেক করা যায়নি। একটু পর আবার চেষ্টা করুন।",
            parse_mode="HTML",
        )
        return
    usdt_bal, bnb_bal, _ = bal_result
    if isinstance(dev_status_block, BaseException):
        dev_status_block = ""

    text = (
        f"💰 <b>লাইভ ওয়ালেট ব্যালেন্স (BSC)</b>\n\n"
        f"🏦 <b>অ্যাড্রেস:</b>\n<code>{escape(admin.wallet_address)}</code>\n\n"
        f"💵 <b>BEP20 USDT:</b> <b>{format_usd(usdt_bal)}</b>\n"
        f"⛽ <b>BNB (গ্যাস):</b> <b>{bnb_bal:.6f} BNB</b>"
        f"{dev_status_block}"
    )
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        text,
        reply_markup=wallet_connected_keyboard(),
    )


@router.callback_query(F.data == "wallet:disconnect_confirm")
async def cb_wallet_disconnect_confirm(callback: CallbackQuery, admin: Admin | None) -> None:
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return
    await callback.answer()
    await safe_edit_or_send(
        callback.message,  # type: ignore[arg-type]
        "⚠️ <b>ওয়ালেট ডিসকানেক্ট করবেন?</b>\n\n"
        "ডিসকানেক্ট করলে পুনরায় কানেক্ট না করা পর্যন্ত নতুন পেআউট পাঠানো যাবে না।",
        reply_markup=wallet_disconnect_confirm_keyboard(),
    )


@router.callback_query(F.data == "wallet:disconnect_yes")
async def cb_wallet_disconnect_yes(
    callback: CallbackQuery,
    admin: Admin | None,
    repo: GiveawayRepository,
    baw_service: BawWalletService,
    state: FSMContext,
) -> None:
    await state.clear()
    if not admin:
        await callback.answer("⛔ অ্যাডমিন পারমিশন প্রয়োজন।", show_alert=True)
        return

    # Clean sign-out ONLY — clear baw session & DB binding without generating a new QR code
    await cancel_active_pairing(admin=admin, repo=repo, baw_service=baw_service)
    await baw_service.signout_admin(admin.id)
    updated = await repo.disconnect_admin_wallet(admin.id)
    await callback.answer("✅ ওয়ালেট ডিসকানেক্টেড হয়েছে।")

    try:
        await callback.message.delete()  # type: ignore[union-attr]
    except Exception:
        pass

    is_owner = (updated.role == "OWNER") if updated else (admin.role == "OWNER")
    await callback.message.answer(  # type: ignore[union-attr]
        "✅ ওয়ালেট ডিসকানেক্টেড হয়েছে।",
        parse_mode="HTML",
        reply_markup=admin_bottom_menu_keyboard(
            is_owner=is_owner,
            is_wallet_connected=False,
        ),
    )
