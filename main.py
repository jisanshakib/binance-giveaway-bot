"""Unified application entry point for Railway & Render (Concurrent Bot + FastAPI + UptimeRobot /health)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from contextlib import asynccontextmanager

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.types import MenuButtonDefault
from fastapi import FastAPI

from blockchain.baw_service import BawWalletService
from blockchain.bsc_service import BSCService
from blockchain.crypto import SecretCipher, SensitiveDataLogFilter
from bot.instance import create_bot_and_dispatcher
from config import Settings, get_settings
from database.repository import GiveawayRepository
from database.session import DatabaseManager
from utils.cache import BotCache
from web.app import RuntimeHealthState, create_fastapi_app


def configure_logging(level_name: str) -> None:
    """Configure structured stdout logging with mandatory secret/token redaction across all loggers."""
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        stream=sys.stdout,
        force=True,
    )
    redactor = SensitiveDataLogFilter()
    for logger_name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "aiogram", "httpx", "web3"):
        target_logger = logging.getLogger(logger_name)
        target_logger.addFilter(redactor)
        for handler in target_logger.handlers:
            handler.addFilter(redactor)


async def _retry_async(label: str, coro_factory, *, attempts: int = 3, base_delay: float = 2.0):
    """Retry transient startup calls (Supabase DNS / Telegram webhook rate limits) with backoff."""
    logger = logging.getLogger("main")
    last_exc: Exception | None = None
    for idx in range(1, attempts + 1):
        try:
            return await coro_factory()
        except Exception as exc:
            last_exc = exc
            if idx == attempts:
                break
            delay = base_delay * idx
            logger.warning("%s failed (attempt %d/%d): %s — retrying in %.1fs", label, idx, attempts, exc, delay)
            await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc


async def _run_polling_supervisor(
    *,
    dp: Dispatcher,
    bot: Bot,
    health_state: RuntimeHealthState,
) -> None:
    """Self-healing polling loop so transient Telegram/network errors never crash the FastAPI process."""
    logger = logging.getLogger("main.polling")
    backoff = 2.0
    while True:
        try:
            await bot.delete_webhook(drop_pending_updates=False)
            health_state.bot_running = True
            backoff = 2.0
            await dp.start_polling(
                bot,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
            )
            # Clean exit from start_polling
            health_state.bot_running = False
            return
        except asyncio.CancelledError:
            health_state.bot_running = False
            logger.info("Telegram polling supervisor cancelled cleanly.")
            raise
        except Exception as exc:
            health_state.bot_running = False
            logger.exception(
                "Transient error in Telegram polling loop (%s) — restarting in %.1fs...",
                exc,
                backoff,
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 30.0)


def build_application(settings: Settings | None = None) -> FastAPI:
    """Wire together DB, BSC Web3 engine, aiogram Bot/Dispatcher, and FastAPI app."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)
    logger = logging.getLogger("main")

    cipher = SecretCipher(cfg.master_encryption_key)
    bot_cache = BotCache()
    db_manager = DatabaseManager(cfg)
    repo = GiveawayRepository(db_manager.session_factory, cache=bot_cache)
    baw_service = BawWalletService(
        baw_bin_path=cfg.baw_bin_path,
        session_root=cfg.baw_session_root,
        cipher=cipher,
    )
    bsc_service = BSCService(cfg, cipher, baw_service=baw_service)
    bot, dp = create_bot_and_dispatcher(
        settings=cfg,
        repo=repo,
        bsc_service=bsc_service,
        baw_service=baw_service,
        cipher=cipher,
        cache=bot_cache,
    )
    health_state = RuntimeHealthState(
        bot_running=False,
        baw_ready=baw_service.is_available(),
        mode=cfg.run_mode,
    )

    polling_task: asyncio.Task | None = None

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal polling_task
        key_source = "auto-derived (deterministic)" if cfg.encryption_key_auto_derived else "env"
        logger.info(
            "Starting Multi-Admin Binance Web3 Giveaway Bot | mode=%s | base_url=%s | port=%d | key=%s | baw_ready=%s",
            cfg.run_mode,
            cfg.normalized_app_domain,
            cfg.port,
            key_source,
            baw_service.is_available(),
        )

        # 1. Verify/initialize database schema & seed Owner (with transient retry)
        await _retry_async("Database init", db_manager.init_tables, attempts=3, base_delay=2.0)
        await _retry_async(
            "Owner bootstrap",
            lambda: repo.ensure_owner(cfg.owner_id, cfg.owner_username or None),
            attempts=3,
            base_delay=1.5,
        )
        health_state.record_db_check(connected=True, latency_ms=0.0, error=None)

        # 1b. Restore all connected admins' encrypted @binance/agentic-wallet sessions onto disk
        if baw_service.is_available():
            try:
                baw_admins = await repo.list_connected_baw_admins()
                restored_cnt = 0
                for adm in baw_admins:
                    if baw_service.restore_session_from_encrypted_bundle(
                        adm.id, adm.encrypted_agent_key, force=False
                    ):
                        restored_cnt += 1
                if baw_admins:
                    logger.info(
                        "Restored %d/%d connected Binance Agentic Wallet session(s) from Supabase.",
                        restored_cnt,
                        len(baw_admins),
                    )
            except Exception as exc:
                logger.warning("Startup baw session restoration warning: %s", exc)

        # 2 & 3. Run non-blocking post-boot checks (remove ☰ menu button & warm up BSC USDT decimals)
        # in the background so FastAPI binds $PORT & serves /health immediately on Render/Railway.
        async def _post_startup_warmup() -> None:
            try:
                await asyncio.wait_for(bot.delete_my_commands(), timeout=5.0)
                await asyncio.wait_for(
                    bot.set_chat_menu_button(menu_button=MenuButtonDefault()),
                    timeout=5.0,
                )
            except Exception as exc:
                logger.warning("Could not reset Telegram chat menu button: %s", exc)

            try:
                decimals = await asyncio.wait_for(bsc_service.get_usdt_decimals(), timeout=6.0)
                logger.info("Confirmed BEP20 USDT decimals=%d on BSC Chain ID %d", decimals, cfg.bsc_chain_id)
            except Exception as exc:
                logger.warning("Startup BSC decimals check deferred (RPC temporarily unreachable): %s", exc)

        warmup_task: asyncio.Task | None = asyncio.create_task(
            _post_startup_warmup(),
            name="post-startup-warmup",
        )

        # 4. Configure Telegram transport mode concurrently with FastAPI
        webhook_retry_task: asyncio.Task | None = None
        if cfg.run_mode == "webhook":
            webhook_url = cfg.webhook_url
            logger.info("Setting Telegram Webhook -> %s", webhook_url)
            try:
                await _retry_async(
                    "Telegram set_webhook",
                    lambda: asyncio.wait_for(
                        bot.set_webhook(
                            url=webhook_url,
                            secret_token=cfg.webhook_secret,
                            allowed_updates=dp.resolve_used_update_types(),
                            drop_pending_updates=False,
                        ),
                        timeout=8.0,
                    ),
                    attempts=2,
                    base_delay=1.5,
                )
                health_state.record_webhook_check(ok=True, error=None)
            except Exception as wh_exc:
                health_state.record_webhook_check(ok=False, error=type(wh_exc).__name__)
                logger.error(
                    "Initial set_webhook failed (%s); starting background retry so /health binds cleanly...",
                    wh_exc,
                )

                async def _retry_webhook_loop() -> None:
                    while True:
                        await asyncio.sleep(10.0)
                        try:
                            await asyncio.wait_for(
                                bot.set_webhook(
                                    url=webhook_url,
                                    secret_token=cfg.webhook_secret,
                                    allowed_updates=dp.resolve_used_update_types(),
                                    drop_pending_updates=False,
                                ),
                                timeout=8.0,
                            )
                            health_state.record_webhook_check(ok=True, error=None)
                            logger.info("Telegram Webhook registered successfully on retry -> %s", webhook_url)
                            return
                        except asyncio.CancelledError:
                            raise
                        except Exception as retry_exc:
                            health_state.record_webhook_check(ok=False, error=type(retry_exc).__name__)
                            logger.warning("Background set_webhook retry failed: %s", retry_exc)

                webhook_retry_task = asyncio.create_task(_retry_webhook_loop(), name="telegram-webhook-retry")
                health_state.webhook_retry_task = webhook_retry_task
        else:
            logger.info("Starting resilient Telegram Polling supervisor alongside FastAPI /health & Wallet Bridge...")
            health_state.bot_running = True
            polling_task = asyncio.create_task(
                _run_polling_supervisor(dp=dp, bot=bot, health_state=health_state),
                name="aiogram-polling-supervisor",
            )
            health_state.bot_task = polling_task

        health_state.startup_complete = True

        try:
            yield
        finally:
            logger.info("Shutting down application...")
            health_state.bot_running = False
            health_state.webhook_registered = False
            health_state.startup_complete = False
            for bg_task in (warmup_task, polling_task, webhook_retry_task):
                if bg_task is not None and not bg_task.done():
                    bg_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await bg_task
            drain_fn = getattr(_app.state, "drain_webhook_tasks", None)
            if drain_fn is not None:
                await drain_fn(timeout=15.0)
            await bot.session.close()
            await db_manager.close()
            logger.info("Shutdown complete.")

    app = create_fastapi_app(
        settings=cfg,
        db_manager=db_manager,
        repo=repo,
        bsc_service=bsc_service,
        cipher=cipher,
        bot=bot,
        dp=dp,
        health_state=health_state,
        lifespan=lifespan,
    )
    return app


def main() -> None:
    cfg = get_settings()
    app = build_application(cfg)
    port = int(os.getenv("PORT", str(cfg.port)))
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=port,
        log_level=cfg.log_level.lower(),
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
