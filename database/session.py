"""Async SQLAlchemy engine and session factory tuned for Supabase PostgreSQL."""

from __future__ import annotations

import asyncio
import logging
import ssl
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from config import Settings
from database.models import Base

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Manages async PostgreSQL connection pool and sessions with Supabase TLS & auto-reconnect."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        # Disable BOTH asyncpg's internal cache (statement_cache_size=0) AND SQLAlchemy's
        # asyncpg dialect cache (prepared_statement_cache_size=0) + unique statement names
        # to eliminate DuplicatePreparedStatementError on Supabase PgBouncer/Supavisor poolers.
        connect_args: dict[str, Any] = {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4().hex}__",
            "timeout": 15,
            "command_timeout": 30,
            "server_settings": {"application_name": "binance_giveaway_bot"},
        }
        # Supabase requires TLS in production; enable SSL for non-localhost hosts unless disabled
        db_url = settings.async_database_url
        if (
            not settings.db_ssl_disabled
            and "localhost" not in db_url
            and "127.0.0.1" not in db_url
        ):
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE
            connect_args["ssl"] = ssl_ctx

        self.engine: AsyncEngine = create_async_engine(
            db_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_recycle=settings.db_pool_recycle,
            pool_timeout=20,
            pool_pre_ping=True,  # Automatically detects and replaces dropped Supabase connections
            connect_args=connect_args,
            echo=False,
        )
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def init_tables(self) -> None:
        """Create tables if they do not already exist and ensure additive columns exist."""
        from sqlalchemy import text

        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # Safe idempotent migration for upgraded wallet_sessions audit columns
            await conn.execute(
                text(
                    "ALTER TABLE IF EXISTS public.wallet_sessions "
                    "ADD COLUMN IF NOT EXISTS telegram_username TEXT NOT NULL DEFAULT ''"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE IF EXISTS public.wallet_sessions "
                    "ADD COLUMN IF NOT EXISTS issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
                )
            )
        logger.info("Database tables and columns verified/initialized.")

    async def ping_status(self, timeout: float = 1.8) -> tuple[bool, float, str | None]:
        """Run a lightweight, strictly timeout-bounded SELECT 1 probe for Render & UptimeRobot.

        Uses the pooler-safe asyncpg engine (`statement_cache_size=0`, `prepared_statement_cache_size=0`)
        and never raises unhandled exceptions.
        """
        import time
        from sqlalchemy import text

        started = time.monotonic()

        async def _ping() -> None:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        try:
            await asyncio.wait_for(_ping(), timeout=timeout)
            latency_ms = round((time.monotonic() - started) * 1000.0, 2)
            return True, latency_ms, None
        except asyncio.TimeoutError:
            latency_ms = round((time.monotonic() - started) * 1000.0, 2)
            logger.warning("Database health check timed out after %.2fs.", timeout)
            return False, latency_ms, f"timeout after {timeout:.1f}s"
        except Exception as exc:
            latency_ms = round((time.monotonic() - started) * 1000.0, 2)
            logger.warning("Database health check failed: %s", exc)
            return False, latency_ms, type(exc).__name__

    async def health_check(self, timeout: float = 1.8) -> bool:
        """Backward-compatible boolean wrapper around `ping_status`."""
        ok, _, _ = await self.ping_status(timeout=timeout)
        return ok

    async def close(self) -> None:
        await self.engine.dispose()
        logger.info("Database connection pool closed.")
