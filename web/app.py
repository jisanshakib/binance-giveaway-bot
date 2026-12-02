"""FastAPI application hosting /health, /webhook/telegram, and the Hardened Binance Agent Wallet Connect Bridge."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from aiogram import Bot, Dispatcher
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from blockchain.bsc_service import BSCService
from bot.formatters import format_usd, short_address
from bot.keyboards import admin_bottom_menu_keyboard
from config import Settings
from database.repository import GiveawayRepository
from database.session import DatabaseManager
from blockchain.crypto import SecretCipher, constant_time_equals, verify_wallet_session_jwt
from bot.validators import is_valid_bsc_address, normalize_private_key

logger = logging.getLogger(__name__)

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "connect_wallet.html"


class SessionLookupRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=2048)


class AuthorizeWalletRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=2048)
    owner_wallet: str = Field(..., min_length=42, max_length=42)
    agent_wallet: str = Field(..., min_length=42, max_length=42)
    agent_private_key: str = Field(..., min_length=64, max_length=66)
    signature: str = Field(..., min_length=120, max_length=260)
    signature_type: Literal["personal_sign", "eip712"] = "personal_sign"


@dataclass
class RuntimeHealthState:
    """Shared lightweight runtime health state updated by FastAPI lifespan & bot supervisor."""

    bot_running: bool = False
    baw_ready: bool = False
    mode: str = "webhook"
    startup_complete: bool = False
    webhook_registered: bool = False
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    started_monotonic: float = field(default_factory=time.monotonic)
    bot_task: asyncio.Task[Any] | None = None
    webhook_retry_task: asyncio.Task[Any] | None = None
    last_db_connected: bool | None = None
    last_db_latency_ms: float | None = None
    last_db_check_at: datetime | None = None
    last_db_check_monotonic: float = 0.0
    last_db_error: str | None = None
    last_webhook_check_at: datetime | None = None
    last_webhook_error: str | None = None
    last_update_received_at: datetime | None = None

    @property
    def run_mode(self) -> str:
        """Backward-compatible alias for `mode`."""
        return self.mode

    @property
    def is_bot_active(self) -> bool:
        """Return live bot activity reflecting real task/webhook state without blocking."""
        if self.mode == "polling":
            if not self.bot_running:
                return False
            if self.bot_task is not None and self.bot_task.done():
                return False
            return True
        return bool(self.bot_running and self.webhook_registered)

    @property
    def uptime_seconds(self) -> int:
        return max(0, int(time.monotonic() - self.started_monotonic))

    def record_db_check(
        self,
        *,
        connected: bool,
        latency_ms: float | None = None,
        error: str | None = None,
    ) -> None:
        self.last_db_connected = connected
        self.last_db_latency_ms = latency_ms
        self.last_db_check_at = datetime.now(timezone.utc)
        self.last_db_check_monotonic = time.monotonic()
        self.last_db_error = error

    def record_webhook_check(self, *, ok: bool, error: str | None = None) -> None:
        self.webhook_registered = ok
        self.bot_running = ok
        self.last_webhook_check_at = datetime.now(timezone.utc)
        self.last_webhook_error = error

    def record_update_received(self) -> None:
        self.last_update_received_at = datetime.now(timezone.utc)


def create_fastapi_app(
    *,
    settings: Settings,
    db_manager: DatabaseManager,
    repo: GiveawayRepository,
    bsc_service: BSCService,
    cipher: SecretCipher,
    bot: Bot,
    dp: Dispatcher,
    health_state: RuntimeHealthState | None = None,
    lifespan=None,
) -> FastAPI:
    """Build and configure the FastAPI application."""
    runtime_health = health_state or RuntimeHealthState(
        bot_running=True,
        webhook_registered=(settings.run_mode == "webhook"),
        mode=settings.run_mode,
    )
    app = FastAPI(
        title="Binance Web3 Giveaway Bot & Wallet Bridge",
        version="2.0.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.health = runtime_health
    db_health_lock = asyncio.Lock()
    webhook_tasks: set[asyncio.Task[Any]] = set()

    # Pre-render static connect_wallet.html template once in memory (avoids disk read per request)
    cached_connect_html: str | None = None
    if TEMPLATE_PATH.exists():
        cached_connect_html = (
            TEMPLATE_PATH.read_text(encoding="utf-8")
            .replace("__WALLETCONNECT_PROJECT_ID__", settings.walletconnect_project_id)
            .replace("__BSC_CHAIN_ID__", str(settings.bsc_chain_id))
            .replace("__USDT_CONTRACT_ADDRESS__", settings.usdt_contract_address)
            .replace("__BSCSCAN_BASE_URL__", settings.bscscan_base_url)
        )

    async def _drain_webhook_tasks(timeout: float = 15.0) -> None:
        if not webhook_tasks:
            return
        pending = list(webhook_tasks)
        logger.info("Draining %d in-flight Telegram webhook update(s)...", len(pending))
        done, still_pending = await asyncio.wait(pending, timeout=timeout)
        for task in still_pending:
            task.cancel()
        if still_pending:
            await asyncio.gather(*still_pending, return_exceptions=True)

    app.state.drain_webhook_tasks = _drain_webhook_tasks

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith(("/connect-wallet", "/api/wallet")):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    async def _validate_pending_session(token: str) -> tuple[dict[str, Any], Any]:
        """Verify JWT signature, expiry, DB state, and strict (nonce, admin_id, tg_id, username) binding."""
        try:
            claims = verify_wallet_session_jwt(token, settings.jwt_secret_key)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

        ws = await repo.get_wallet_session_by_jti(claims["jti"])
        if not ws:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")

        now = datetime.now(timezone.utc)
        if ws.status != "PENDING":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This wallet connect link has already been used or invalidated.",
            )
        if ws.expires_at <= now:
            await repo.mark_wallet_session_expired(ws.session_token_jti)
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Session expired. Please tap 'Connect Agent Wallet' in Telegram for a fresh link.",
            )

        # Strict cross-binding check between signed JWT claims and PostgreSQL session row
        jwt_username = (claims.get("username") or "").lstrip("@").lower()
        db_username = (ws.telegram_username or "").lstrip("@").lower()
        if (
            int(claims["admin_id"]) != int(ws.admin_id)
            or int(claims["tg_id"]) != int(ws.telegram_user_id)
            or not constant_time_equals(str(claims["nonce"]), str(ws.nonce))
            or not constant_time_equals(jwt_username, db_username)
        ):
            logger.warning("Rejected wallet session with mismatched JWT/DB binding for jti=%s", ws.session_token_jti)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session binding verification failed.",
            )

        return claims, ws

    # ------------------------------------------------------------------
    # Health Checks (UptimeRobot, Railway & Render — GET & HEAD, Fast & Non-Blocking)
    # ------------------------------------------------------------------
    async def _probe_db_bounded() -> tuple[bool, float | None]:
        """Coalesced, strictly timeout-bounded DB ping so burst health probes never pile up."""
        cache_ttl = max(0.5, float(settings.health_cache_ttl_seconds))
        now_mono = time.monotonic()
        if (
            runtime_health.last_db_connected is not None
            and (now_mono - runtime_health.last_db_check_monotonic) < cache_ttl
        ):
            return runtime_health.last_db_connected, runtime_health.last_db_latency_ms

        async with db_health_lock:
            now_mono = time.monotonic()
            if (
                runtime_health.last_db_connected is not None
                and (now_mono - runtime_health.last_db_check_monotonic) < cache_ttl
            ):
                return runtime_health.last_db_connected, runtime_health.last_db_latency_ms

            db_timeout = max(0.5, min(2.0, float(settings.health_db_timeout_seconds)))
            connected, latency_ms, err = await db_manager.ping_status(timeout=db_timeout)
            runtime_health.record_db_check(connected=connected, latency_ms=latency_ms, error=err)
            return connected, latency_ms

    @app.api_route("/health", methods=["GET", "HEAD"])
    @app.api_route("/healthz", methods=["GET", "HEAD"])
    async def health_check(request: Request) -> Response:
        strict_mode = request.query_params.get("strict", "").lower() in {"1", "true", "yes"}
        try:
            db_connected, db_latency_ms = await _probe_db_bounded()
            bot_running = runtime_health.is_bot_active
            baw_ready = bool(runtime_health.baw_ready)
            is_fully_ok = bool(db_connected and bot_running)
            health_status = "ok" if is_fully_ok else "degraded"
            # Return 200 OK while the web server is alive so Render liveness & UptimeRobot
            # don't restart-loop on transient DB/PgBouncer hiccups; honor ?strict=1 -> 503.
            http_code = (
                status.HTTP_503_SERVICE_UNAVAILABLE
                if (strict_mode and not is_fully_ok)
                else status.HTTP_200_OK
            )

            if request.method == "HEAD":
                return Response(
                    status_code=http_code,
                    headers={"Cache-Control": "no-store", "X-Health-Status": health_status},
                )

            return JSONResponse(
                status_code=http_code,
                headers={"Cache-Control": "no-store", "X-Health-Status": health_status},
                content={
                    "status": health_status,
                    "service": "binance-giveaway-bot",
                    "bot_running": bot_running,
                    "db_connected": db_connected,
                    "baw_ready": baw_ready,
                    "mode": runtime_health.mode,
                    "startup_complete": bool(runtime_health.startup_complete),
                    "uptime_seconds": runtime_health.uptime_seconds,
                    "db_latency_ms": db_latency_ms,
                    "last_db_check_at": (
                        runtime_health.last_db_check_at.isoformat()
                        if runtime_health.last_db_check_at
                        else None
                    ),
                    "last_webhook_check_at": (
                        runtime_health.last_webhook_check_at.isoformat()
                        if runtime_health.last_webhook_check_at
                        else None
                    ),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
        except Exception as exc:
            logger.exception("Unexpected error inside health_check handler: %s", exc)
            fallback_code = status.HTTP_503_SERVICE_UNAVAILABLE if strict_mode else status.HTTP_200_OK
            if request.method == "HEAD":
                return Response(
                    status_code=fallback_code,
                    headers={"Cache-Control": "no-store", "X-Health-Status": "degraded"},
                )
            return JSONResponse(
                status_code=fallback_code,
                headers={"Cache-Control": "no-store", "X-Health-Status": "degraded"},
                content={
                    "status": "degraded",
                    "service": "binance-giveaway-bot",
                    "bot_running": bool(runtime_health.is_bot_active),
                    "db_connected": False,
                    "baw_ready": bool(runtime_health.baw_ready),
                    "mode": runtime_health.mode,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )

    @app.api_route("/", methods=["GET", "HEAD"])
    async def root(request: Request) -> Response:
        # Instant non-blocking root liveness response (never waits on DB or RPC)
        if request.method == "HEAD":
            return Response(status_code=status.HTTP_200_OK, headers={"Cache-Control": "no-store"})
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            headers={"Cache-Control": "no-store"},
            content={
                "status": "ok",
                "service": "binance-giveaway-bot",
                "bot_running": bool(runtime_health.is_bot_active),
                "baw_ready": bool(runtime_health.baw_ready),
                "mode": runtime_health.mode,
                "health": "/health",
            },
        )

    # ------------------------------------------------------------------
    # Telegram Webhook Endpoint (Constant-Time Secret Check + Non-Blocking Dispatch)
    # ------------------------------------------------------------------
    async def _dispatch_telegram_update(update_payload: dict[str, Any]) -> None:
        try:
            await dp.feed_raw_update(bot=bot, update=update_payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unhandled error processing Telegram webhook update: %s", exc)

    @app.post("/webhook/telegram")
    async def telegram_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> JSONResponse:
        if settings.webhook_secret:
            if not x_telegram_bot_api_secret_token or not constant_time_equals(
                x_telegram_bot_api_secret_token, settings.webhook_secret
            ):
                logger.warning("Rejected Telegram webhook with invalid secret header.")
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid webhook secret.")

        runtime_health.record_update_received()
        update_payload: dict[str, Any] = await request.json()
        # Dispatch update asynchronously so slow on-chain payouts never stall Telegram webhook ACKs
        task = asyncio.create_task(_dispatch_telegram_update(update_payload))
        webhook_tasks.add(task)
        task.add_done_callback(webhook_tasks.discard)
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------
    # Binance Agent Wallet Connect HTML Bridge
    # ------------------------------------------------------------------
    @app.get("/connect-wallet", response_class=HTMLResponse)
    async def connect_wallet_page(request: Request, token: str = Query(default="")) -> HTMLResponse:
        if cached_connect_html is None:
            raise HTTPException(status_code=500, detail="Wallet connect template missing.")
        return HTMLResponse(content=cached_connect_html)

    def _session_response_payload(ws: Any) -> dict[str, Any]:
        issued_unix = int(ws.issued_at.timestamp())
        expires_unix = int(ws.expires_at.timestamp())
        return {
            "status": ws.status,
            "telegram_admin_id": ws.telegram_user_id,
            "username": ws.telegram_username or "",
            "nonce": ws.nonce,
            "issued_at_unix": issued_unix,
            "issued_at_iso": ws.issued_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expires_at_unix": expires_unix,
            "expires_at_iso": ws.expires_at.isoformat(),
            "chain_id": settings.bsc_chain_id,
            "usdt_contract": settings.usdt_contract_address,
        }

    @app.post("/api/wallet/session")
    async def post_wallet_session(body: SessionLookupRequest) -> JSONResponse:
        """Preferred body-based session verification so JWT never appears in query logs."""
        _, ws = await _validate_pending_session(body.token)
        return JSONResponse(content=_session_response_payload(ws))

    @app.get("/api/wallet/session")
    async def get_wallet_session(token: str = Query(..., min_length=20)) -> JSONResponse:
        """Backward-compatible GET session endpoint."""
        _, ws = await _validate_pending_session(token)
        return JSONResponse(content=_session_response_payload(ws))

    @app.post("/api/wallet/authorize")
    async def authorize_wallet(body: AuthorizeWalletRequest) -> JSONResponse:
        # 1. Verify JWT & strict DB session binding (jti, nonce, admin_id, tg_id, username)
        claims, ws = await _validate_pending_session(body.token)

        # 2. Validate checksummed BSC addresses & verify agent private key matches agent_wallet
        if not is_valid_bsc_address(body.owner_wallet):
            raise HTTPException(status_code=400, detail="Invalid owner wallet address.")
        if not is_valid_bsc_address(body.agent_wallet):
            raise HTTPException(status_code=400, detail="Invalid agent payout wallet address.")

        norm_privkey: str | None = None
        encrypted_key: str | None = None
        try:
            try:
                norm_privkey = normalize_private_key(body.agent_private_key)
                derived_agent = bsc_service.derive_address_from_key(norm_privkey)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            owner_checksum = bsc_service.to_checksum_address(body.owner_wallet)
            agent_checksum = bsc_service.to_checksum_address(body.agent_wallet)
            if not constant_time_equals(derived_agent.lower(), agent_checksum.lower()):
                raise HTTPException(
                    status_code=400,
                    detail="Agent private key does not match the provided Agent Payout Wallet address.",
                )

            issued_unix = int(ws.issued_at.timestamp())
            expires_unix = int(ws.expires_at.timestamp())

            # 3. Cryptographically verify EIP-191 personal_sign (or EIP-712) signature recovery
            sig_valid = bsc_service.verify_wallet_authorization_signature(
                chain_id=settings.bsc_chain_id,
                admin_telegram_id=ws.telegram_user_id,
                telegram_username=ws.telegram_username or "",
                owner_wallet=owner_checksum,
                agent_wallet=agent_checksum,
                nonce=ws.nonce,
                issued_at_unix=issued_unix,
                expires_at_unix=expires_unix,
                signature=body.signature,
                signature_type=body.signature_type,
            )
            if not sig_valid:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Cryptographic wallet signature verification failed. Please sign with your connected BSC wallet.",
                )

            # 4. Verify live BSC RPC connectivity (Chain ID 56), BEP20 USDT contract, & live balances
            try:
                bsc_check = await bsc_service.verify_wallet_on_bsc(agent_checksum)
            except Exception as exc:
                logger.error("BSC RPC/contract verification failed during wallet connect: %s", exc)
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Unable to verify wallet on BNB Smart Chain (Chain ID 56) right now. Please retry.",
                ) from exc

            # 5. Encrypt Agent Payout Key with AES-256-GCM using MASTER_ENCRYPTION_KEY
            encrypted_key = cipher.encrypt(norm_privkey)
        finally:
            # Always clear plaintext key reference from memory immediately
            norm_privkey = None

        # 6. Atomically invalidate session (COMPLETED) and bind wallet in Supabase
        try:
            admin, _ = await repo.complete_wallet_session(
                jti=claims["jti"],
                expected_nonce=ws.nonce,
                expected_admin_id=ws.admin_id,
                expected_tg_id=ws.telegram_user_id,
                expected_username=ws.telegram_username or "",
                wallet_address=agent_checksum,
                owner_wallet_address=owner_checksum,
                encrypted_agent_key=encrypted_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

        # 7. Send concise Bangla confirmation message to the Admin in Telegram
        short_agent = short_address(agent_checksum)
        tg_msg = (
            f"✅ <b>ওয়ালেট কানেক্টেড হয়েছে:</b> <code>{short_agent}</code>\n\n"
            f"🏦 <b>অ্যাড্রেস (BEP20):</b>\n<code>{agent_checksum}</code>\n"
            f"💵 <b>USDT:</b> {format_usd(bsc_check.usdt_balance)} | ⛽ <b>BNB:</b> {bsc_check.bnb_balance:.6f}\n\n"
            f"এখন নিচের মেনু থেকে <b>➕ গিভঅ্যাওয়ে তৈরি করুন</b> ট্যাপ করতে পারেন।"
        )
        try:
            await bot.send_message(
                chat_id=ws.telegram_user_id,
                text=tg_msg,
                parse_mode="HTML",
                reply_markup=admin_bottom_menu_keyboard(
                    is_owner=(admin.role == "OWNER"),
                    is_wallet_connected=True,
                ),
            )
        except Exception as exc:
            logger.error("Wallet bound in DB, but failed to send Telegram confirmation: %s", exc)

        return JSONResponse(
            content={
                "ok": True,
                "message": f"Binance Agent Wallet Connected: {short_agent}",
                "agent_wallet": agent_checksum,
                "owner_wallet": owner_checksum,
                "chain_id": bsc_check.chain_id,
                "usdt_contract": bsc_check.usdt_contract,
                "usdt_decimals": bsc_check.usdt_decimals,
                "usdt_balance": str(bsc_check.usdt_balance),
                "bnb_balance": f"{bsc_check.bnb_balance:.6f}",
            }
        )

    return app
