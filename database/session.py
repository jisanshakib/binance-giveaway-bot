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

    async def health_check(self, timeout: float = 2.5) -> bool:
        """Run a fast, timeout-bounded SELECT 1 query for UptimeRobot / Railway / Render health checks."""
        from sqlalchemy import text

        async def _ping() -> bool:
            async with self.session_factory() as session:
                await session.execute(text("SELECT 1"))
            return True

        try:
            return await asyncio.wait_for(_ping(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("Database health check timed out after %.1fs.", timeout)
            return False
        except Exception as exc:
            logger.error("Database health check failed: %s", exc)
            return False

    async def close(self) -> None:
        await self.engine.dispose()
        logger.info("Database connection pool closed.")
