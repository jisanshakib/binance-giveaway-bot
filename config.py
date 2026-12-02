"""Application configuration — requires ONLY BOT_TOKEN, OWNER_ID, OWNER_USERNAME, and DATABASE_URL.

All other settings (AES/Fernet encryption key, JWT/webhook secrets, BSC RPCs, BEP20 USDT contract,
public platform URL, run mode, and port) have safe built-in defaults and automatic platform detection.
"""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    def load_dotenv(*_args, **_kwargs) -> bool:
        return False

load_dotenv()

# Query params accepted by libpq/Supabase URLs that asyncpg rejects as kwargs
_INCOMPATIBLE_ASYNCPG_PARAMS = {"sslmode", "pgbouncer", "connection_limit", "channel_binding"}

DEFAULT_BSC_RPC_URL = "https://bsc-dataseed.binance.org/"
DEFAULT_BSC_FALLBACK_RPCS: tuple[str, ...] = (
    "https://bsc-dataseed1.defibit.io/",
    "https://bsc-dataseed1.ninicoin.io/",
    "https://bsc.publicnode.com",
)
DEFAULT_USDT_CONTRACT = "0x55d398326f99059ff775485246999027b3197955"


def _get_env_any(*names: str, default: str = "") -> str:
    """Return the first non-empty environment variable value among the given aliases."""
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return default


def _require_env_any(*names: str) -> str:
    value = _get_env_any(*names)
    if not value:
        joined = " / ".join(names)
        raise ValueError(f"Missing required environment variable: set {names[0]} (aliases: {joined})")
    return value


def _parse_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _parse_decimal(name: str, default: str) -> Decimal:
    raw = os.getenv(name, "").strip()
    if not raw:
        return Decimal(default)
    try:
        return Decimal(raw)
    except Exception:
        return Decimal(default)


def derive_deterministic_fernet_key(bot_token: str, database_url: str) -> str:
    """Deterministically derive a valid 32-byte URL-safe Fernet key from BOT_TOKEN + DATABASE_URL.

    Ensures encrypted wallet keys in Supabase remain decryptable across Render/Railway redeploys
    without requiring the user to manually manage a separate MASTER_ENCRYPTION_KEY env var.
    """
    material = f"{bot_token.strip()}|{database_url.strip()}".encode("utf-8")
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        material,
        b"binance-web3-giveaway-bot:master-encryption-key:v1",
        iterations=200_000,
        dklen=32,
    )
    return base64.urlsafe_b64encode(dk).decode("ascii")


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


def _detect_app_base_url(port: int) -> str:
    """Auto-detect public base URL across Render, Railway, or custom APP_BASE_URL / APP_DOMAIN."""
    explicit = _get_env_any("APP_BASE_URL", "APP_DOMAIN")
    if explicit:
        return explicit if explicit.startswith(("http://", "https://")) else f"https://{explicit}"

    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
    if render_url:
        return render_url if render_url.startswith(("http://", "https://")) else f"https://{render_url}"

    railway_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if railway_domain:
        return railway_domain if railway_domain.startswith(("http://", "https://")) else f"https://{railway_domain}"

    return f"http://localhost:{port}"


def _detect_baw_bin_path() -> str:
    """Auto-detect @binance/agentic-wallet (baw) CLI entry script."""
    explicit = os.getenv("BAW_BIN_PATH", "").strip()
    if explicit:
        return explicit
    candidates = (
        Path("/opt/baw/node_modules/@binance/agentic-wallet/dist/index.js"),
        Path(__file__).resolve().parent / "node_modules" / "@binance" / "agentic-wallet" / "dist" / "index.js",
    )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return str(candidates[0])


def _detect_baw_session_root() -> str:
    """Default writable directory for isolated per-admin baw sessions."""
    explicit = os.getenv("BAW_SESSION_ROOT", "").strip()
    if explicit:
        return explicit
    return str(Path(tempfile.gettempdir()) / "baw-sessions")


@dataclass(frozen=True)
class Settings:
    """Strongly typed runtime configuration for Bot, Web Bridge, DB, and BSC."""

    # Core 4 Required Inputs
    bot_token: str
    owner_id: int
    owner_username: str = ""
    database_url: str = ""

    # Transport & Hosting (Auto-Detected on Render & Railway)
    run_mode: Literal["webhook", "polling"] = "webhook"
    webhook_secret: str = ""
    app_domain: str = "http://localhost:8000"
    host: str = "0.0.0.0"
    port: int = 8000
    walletconnect_project_id: str = ""

    # Database Pool Tuning
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_recycle: int = 1800
    db_statement_cache_size: int = 0  # Required for Supabase PgBouncer transaction pooler

    # Health Check Tuning (Fast & Bounded for Render / UptimeRobot)
    health_db_timeout_seconds: float = 1.8
    health_cache_ttl_seconds: float = 2.0

    # Security & Encryption (Auto-Derived When Not Set in Env)
    master_encryption_key: str = ""
    encryption_key_auto_derived: bool = False
    jwt_secret_key: str = ""
    wallet_session_ttl_minutes: int = 10

    # Blockchain (BNB Smart Chain Mainnet - Chain ID 56, BEP20 USDT)
    bsc_rpc_url: str = DEFAULT_BSC_RPC_URL
    bsc_fallback_rpc_urls: tuple[str, ...] = field(default_factory=lambda: DEFAULT_BSC_FALLBACK_RPCS)
    bsc_chain_id: int = 56
    usdt_contract_address: str = DEFAULT_USDT_CONTRACT
    erc20_transfer_gas_limit: int = 65000
    gas_price_buffer_multiplier: Decimal = Decimal("1.25")
    tx_receipt_timeout_seconds: int = 45
    min_reward_usd: Decimal = Decimal("0.01")
    max_reward_usd: Decimal = Decimal("10000.00")
    bscscan_base_url: str = "https://bscscan.com"

    # Binance Agentic Wallet (@binance/agentic-wallet CLI)
    baw_bin_path: str = "/opt/baw/node_modules/@binance/agentic-wallet/dist/index.js"
    baw_session_root: str = "/tmp/baw-sessions"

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
    """Load configuration requiring ONLY BOT_TOKEN, OWNER_ID, OWNER_USERNAME (optional-safe), and DATABASE_URL."""
    # 1. Core 4 inputs with standard alias support
    bot_token = _require_env_any("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TOKEN")

    owner_id_raw = _require_env_any("OWNER_ID", "ADMIN_ID", "USER_ID")
    try:
        owner_id = int(owner_id_raw)
    except ValueError as exc:
        raise ValueError(f"OWNER_ID must be a numeric Telegram user ID, got: {owner_id_raw!r}") from exc

    owner_username = _get_env_any("OWNER_USERNAME", "ADMIN_USERNAME", "USERNAME").lstrip("@").lower()
    database_url = _require_env_any("DATABASE_URL", "SUPABASE_DB_URL", "POSTGRES_URL", "POSTGRESQL_URL")

    # 2. Port & Platform Public URL Auto-Detection (Render / Railway / Local)
    port = _parse_int("PORT", 8000)
    app_domain = _detect_app_base_url(port)

    # 3. Run Mode: honor explicit RUN_MODE, otherwise auto-use webhook on HTTPS cloud and polling locally
    run_mode_env = os.getenv("RUN_MODE", "").strip().lower()
    if run_mode_env in ("webhook", "polling"):
        run_mode: Literal["webhook", "polling"] = run_mode_env  # type: ignore[assignment]
    else:
        run_mode = "webhook" if app_domain.startswith("https://") else "polling"

    # 4. Encryption & Session Secrets (safe deterministic fallback inside code if omitted)
    explicit_master_key = os.getenv("MASTER_ENCRYPTION_KEY", "").strip()
    if explicit_master_key and len(explicit_master_key) >= 16:
        master_key = explicit_master_key
        key_auto_derived = False
    else:
        master_key = derive_deterministic_fernet_key(bot_token, database_url)
        key_auto_derived = True

    jwt_secret = os.getenv("JWT_SECRET_KEY", "").strip() or hashlib.sha256(
        f"jwt-session-key:{master_key}".encode("utf-8")
    ).hexdigest()
    webhook_secret = os.getenv("WEBHOOK_SECRET", "").strip() or hashlib.sha256(
        f"telegram-webhook-secret:{master_key}".encode("utf-8")
    ).hexdigest()[:48]

    ttl_minutes = max(5, min(15, _parse_int("WALLET_SESSION_TTL_MINUTES", 10)))

    # 5. BSC Mainnet RPC & BEP20 USDT Defaults
    bsc_rpc_url = os.getenv("BSC_RPC_URL", "").strip() or DEFAULT_BSC_RPC_URL
    fallback_raw = os.getenv("BSC_FALLBACK_RPC_URLS", "").strip()
    fallbacks = (
        tuple(u.strip() for u in fallback_raw.split(",") if u.strip())
        if fallback_raw
        else DEFAULT_BSC_FALLBACK_RPCS
    )
    usdt_contract = os.getenv("USDT_CONTRACT_ADDRESS", "").strip() or DEFAULT_USDT_CONTRACT

    return Settings(
        bot_token=bot_token,
        owner_id=owner_id,
        owner_username=owner_username,
        database_url=database_url,
        run_mode=run_mode,
        webhook_secret=webhook_secret,
        app_domain=app_domain,
        host=os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0",
        port=port,
        walletconnect_project_id=os.getenv("WALLETCONNECT_PROJECT_ID", "").strip(),
        db_pool_size=_parse_int("DB_POOL_SIZE", 10),
        db_max_overflow=_parse_int("DB_MAX_OVERFLOW", 20),
        db_pool_recycle=_parse_int("DB_POOL_RECYCLE", 1800),
        db_statement_cache_size=_parse_int("DB_STATEMENT_CACHE_SIZE", 0),
        master_encryption_key=master_key,
        encryption_key_auto_derived=key_auto_derived,
        jwt_secret_key=jwt_secret,
        wallet_session_ttl_minutes=ttl_minutes,
        bsc_rpc_url=bsc_rpc_url,
        bsc_fallback_rpc_urls=fallbacks,
        bsc_chain_id=_parse_int("BSC_CHAIN_ID", 56),
        usdt_contract_address=usdt_contract,
        erc20_transfer_gas_limit=_parse_int("ERC20_TRANSFER_GAS_LIMIT", 65000),
        gas_price_buffer_multiplier=_parse_decimal("GAS_PRICE_BUFFER_MULTIPLIER", "1.25"),
        tx_receipt_timeout_seconds=_parse_int("TX_RECEIPT_TIMEOUT_SECONDS", 45),
        min_reward_usd=_parse_decimal("MIN_REWARD_USD", "0.01"),
        max_reward_usd=_parse_decimal("MAX_REWARD_USD", "10000.00"),
        bscscan_base_url=(os.getenv("BSCSCAN_BASE_URL", "").strip() or "https://bscscan.com").rstrip("/"),
        baw_bin_path=_detect_baw_bin_path(),
        baw_session_root=_detect_baw_session_root(),
        log_level=(os.getenv("LOG_LEVEL", "").strip() or "INFO").upper(),
    )
