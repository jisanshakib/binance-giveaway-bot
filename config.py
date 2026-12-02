"""Application configuration loaded from environment variables."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dotenv import load_dotenv

load_dotenv()

# Query params accepted by libpq/Supabase URLs that asyncpg rejects as kwargs
_INCOMPATIBLE_ASYNCPG_PARAMS = {"sslmode", "pgbouncer", "connection_limit", "channel_binding"}


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def _parse_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got: {raw!r}") from exc


def _parse_decimal(name: str, default: str) -> Decimal:
    raw = os.getenv(name, default).strip()
    try:
        return Decimal(raw)
    except Exception as exc:
        raise ValueError(f"Environment variable {name} must be a decimal, got: {raw!r}") from exc


def sanitize_asyncpg_url(raw_url: str) -> tuple[str, bool]:
    """Normalize PostgreSQL URL to postgresql+asyncpg:// and strip libpq-only query params.

    Returns:
        (clean_asyncpg_url, ssl_disabled_explicitly)
    """
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://") and "+asyncpg" not in url:
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]

    parsed = urlsplit(url)
    params = parse_qsl(parsed.query, keep_blank_values=True)
    ssl_disabled = any(k.lower() == "sslmode" and v.lower() == "disable" for k, v in params)
    filtered = [(k, v) for k, v in params if k.lower() not in _INCOMPATIBLE_ASYNCPG_PARAMS]
    clean_query = urlencode(filtered)
    clean_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, clean_query, parsed.fragment))
    return clean_url, ssl_disabled


@dataclass(frozen=True)
class Settings:
    """Strongly typed runtime configuration for Bot, Web Bridge, DB, and BSC."""

    # Telegram Bot
    bot_token: str
    owner_id: int
    owner_username: str = ""
    run_mode: Literal["webhook", "polling"] = "webhook"
    webhook_secret: str = ""

    # Web Server & Hosting (Railway / Render)
    app_domain: str = "http://localhost:8000"
    host: str = "0.0.0.0"
    port: int = 8000
    walletconnect_project_id: str = ""

    # Database (Supabase PostgreSQL)
    database_url: str = ""
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_recycle: int = 1800
    db_statement_cache_size: int = 0  # Required for Supabase PgBouncer transaction pooler

    # Security & Encryption
    master_encryption_key: str = ""
    jwt_secret_key: str = ""
    wallet_session_ttl_minutes: int = 10  # Tight 5-10 minute single-use TTL

    # Blockchain (BNB Smart Chain Mainnet - Chain ID 56)
    bsc_rpc_url: str = "https://bsc-dataseed.binance.org/"
    bsc_fallback_rpc_urls: tuple[str, ...] = field(
        default_factory=lambda: (
            "https://bsc-dataseed1.defibit.io/",
            "https://bsc-dataseed1.ninicoin.io/",
            "https://bsc.publicnode.com",
        )
    )
    bsc_chain_id: int = 56
    usdt_contract_address: str = "0x55d398326f99059ff775485246999027b3197955"
    erc20_transfer_gas_limit: int = 65000
    gas_price_buffer_multiplier: Decimal = Decimal("1.25")
    tx_receipt_timeout_seconds: int = 45
    min_reward_usd: Decimal = Decimal("0.01")
    max_reward_usd: Decimal = Decimal("10000.00")
    bscscan_base_url: str = "https://bscscan.com"

    # Logging
    log_level: str = "INFO"

    @property
    def normalized_app_domain(self) -> str:
        return self.app_domain.rstrip("/")

    @property
    def webhook_url(self) -> str:
        return f"{self.normalized_app_domain}/webhook/telegram"

    @property
    def async_database_url(self) -> str:
        clean_url, _ = sanitize_asyncpg_url(self.database_url)
        return clean_url

    @property
    def db_ssl_disabled(self) -> bool:
        _, ssl_disabled = sanitize_asyncpg_url(self.database_url)
        return ssl_disabled


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load and validate application settings from environment variables."""
    run_mode_raw = os.getenv("RUN_MODE", "webhook").strip().lower()
    if run_mode_raw not in ("webhook", "polling"):
        raise ValueError(f"RUN_MODE must be 'webhook' or 'polling', got: {run_mode_raw!r}")

    fallback_raw = os.getenv(
        "BSC_FALLBACK_RPC_URLS",
        "https://bsc-dataseed1.defibit.io/,https://bsc-dataseed1.ninicoin.io/,https://bsc.publicnode.com",
    )
    fallbacks = tuple(u.strip() for u in fallback_raw.split(",") if u.strip())

    master_key = _require_env("MASTER_ENCRYPTION_KEY")
    if len(master_key) < 16:
        raise ValueError("MASTER_ENCRYPTION_KEY must be at least 16 characters long.")

    # Domain-separated fallback derivations so secrets are never directly shared or sliced
    jwt_secret = os.getenv("JWT_SECRET_KEY", "").strip() or hashlib.sha256(
        f"jwt-session-key:{master_key}".encode("utf-8")
    ).hexdigest()
    webhook_secret = os.getenv("WEBHOOK_SECRET", "").strip() or hashlib.sha256(
        f"telegram-webhook-secret:{master_key}".encode("utf-8")
    ).hexdigest()[:48]

    # Clamp wallet session TTL to safe short-lived window (5-15 min, default 10 min)
    ttl_minutes = max(5, min(15, _parse_int("WALLET_SESSION_TTL_MINUTES", 10)))

    # Auto-detect Railway / Render public domain if APP_DOMAIN not explicitly set
    app_domain = os.getenv("APP_DOMAIN", "").strip()
    if not app_domain:
        railway_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
        render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
        if railway_domain:
            app_domain = (
                railway_domain
                if railway_domain.startswith(("http://", "https://"))
                else f"https://{railway_domain}"
            )
        elif render_url:
            app_domain = render_url
        else:
            app_domain = f"http://localhost:{_parse_int('PORT', 8000)}"

    return Settings(
        bot_token=_require_env("BOT_TOKEN"),
        owner_id=_parse_int("OWNER_ID", 0) or int(_require_env("OWNER_ID")),
        owner_username=os.getenv("OWNER_USERNAME", "").strip().lstrip("@").lower(),
        run_mode=run_mode_raw,  # type: ignore[arg-type]
        webhook_secret=webhook_secret,
        app_domain=app_domain,
        host=os.getenv("HOST", "0.0.0.0").strip(),
        port=_parse_int("PORT", 8000),
        walletconnect_project_id=os.getenv("WALLETCONNECT_PROJECT_ID", "").strip(),
        database_url=_require_env("DATABASE_URL"),
        db_pool_size=_parse_int("DB_POOL_SIZE", 10),
        db_max_overflow=_parse_int("DB_MAX_OVERFLOW", 20),
        db_pool_recycle=_parse_int("DB_POOL_RECYCLE", 1800),
        db_statement_cache_size=_parse_int("DB_STATEMENT_CACHE_SIZE", 0),
        master_encryption_key=master_key,
        jwt_secret_key=jwt_secret,
        wallet_session_ttl_minutes=ttl_minutes,
        bsc_rpc_url=os.getenv("BSC_RPC_URL", "https://bsc-dataseed.binance.org/").strip(),
        bsc_fallback_rpc_urls=fallbacks,
        bsc_chain_id=_parse_int("BSC_CHAIN_ID", 56),
        usdt_contract_address=os.getenv(
            "USDT_CONTRACT_ADDRESS",
            "0x55d398326f99059ff775485246999027b3197955",
        ).strip(),
        erc20_transfer_gas_limit=_parse_int("ERC20_TRANSFER_GAS_LIMIT", 65000),
        gas_price_buffer_multiplier=_parse_decimal("GAS_PRICE_BUFFER_MULTIPLIER", "1.25"),
        tx_receipt_timeout_seconds=_parse_int("TX_RECEIPT_TIMEOUT_SECONDS", 45),
        min_reward_usd=_parse_decimal("MIN_REWARD_USD", "0.01"),
        max_reward_usd=_parse_decimal("MAX_REWARD_USD", "10000.00"),
        bscscan_base_url=os.getenv("BSCSCAN_BASE_URL", "https://bscscan.com").strip().rstrip("/"),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
    )
