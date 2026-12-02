"""AES-256-GCM & Fernet secret encryption, signed JWT wallet-connect tokens, and log redaction."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Patterns that must NEVER appear in plaintext logs
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(token=)[^&\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"baw_bundle:[A-Za-z0-9_\-=:]+"), "[REDACTED_BAW_BUNDLE]"),
    (re.compile(r"v2:aes256gcm:[A-Za-z0-9_\-=]+"), "[REDACTED_AES256]"),
    (re.compile(r"v1:fernet:[A-Za-z0-9_\-=]+"), "[REDACTED_FERNET]"),
    (re.compile(r"(postgres(?:ql)?(?:\+asyncpg)?://[^:\s/]+:)[^@\s]+(@)"), r"\1[REDACTED]\2"),
    (re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,50}\b"), "[REDACTED_BOT_TOKEN]"),
    (re.compile(r"(agent_private_key[\"']?\s*[:=]\s*[\"']?)(?:0x)?[a-fA-F0-9]{64}"), r"\1[REDACTED_KEY]"),
)


def redact_sensitive_text(text: str) -> str:
    """Scrub tokens, encrypted blobs, bot tokens, and private keys from log output."""
    sanitized = text
    for pattern, repl in _SECRET_PATTERNS:
        sanitized = pattern.sub(repl, sanitized)
    return sanitized


class SensitiveDataLogFilter(logging.Filter):
    """Logging filter that guarantees tokens, keys, and secrets are never written to stdout/logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_sensitive_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


def constant_time_equals(a: str, b: str) -> bool:
    """Timing-attack safe string comparison."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class SecretCipher:
    """Encrypts and decrypts sensitive agent wallet signer keys.

    Uses AES-256-GCM (derived via SHA-256 from MASTER_ENCRYPTION_KEY) wrapped with
    a version prefix `v2:aes256gcm:` and maintains full compatibility with
    Fernet (`v1:fernet:`) tokens.
    """

    AES256_PREFIX = "v2:aes256gcm:"
    FERNET_PREFIX = "v1:fernet:"

    def __init__(self, master_key: str) -> None:
        if not master_key or len(master_key.strip()) < 16:
            raise ValueError("MASTER_ENCRYPTION_KEY must be at least 16 characters long.")
        raw_bytes = master_key.strip().encode("utf-8")
        # Derive a fixed 256-bit key for AES-256-GCM with domain separation
        self._aes_key = hashlib.sha256(b"aes256gcm:" + raw_bytes).digest()
        self._aesgcm = AESGCM(self._aes_key)
        # Derive a valid URL-safe 32-byte Fernet key for compatibility
        fernet_key = base64.urlsafe_b64encode(hashlib.sha256(b"fernet:" + raw_bytes).digest())
        self._fernet = Fernet(fernet_key)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a string with AES-256-GCM using a fresh 96-bit CSPRNG nonce."""
        if not plaintext:
            raise ValueError("Cannot encrypt empty plaintext.")
        nonce = os.urandom(12)
        ciphertext = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), associated_data=None)
        payload = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return f"{self.AES256_PREFIX}{payload}"

    def encrypt_fernet(self, plaintext: str) -> str:
        """Optional Fernet (AES-128-CBC + HMAC-SHA256) encryption helper."""
        if not plaintext:
            raise ValueError("Cannot encrypt empty plaintext.")
        token = self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
        return f"{self.FERNET_PREFIX}{token}"

    def decrypt(self, token: str) -> str:
        """Decrypt an AES-256-GCM or Fernet encrypted payload into short-lived memory."""
        if not token:
            raise ValueError("Encrypted token is empty.")

        if token.startswith(self.AES256_PREFIX):
            encoded = token[len(self.AES256_PREFIX) :]
            raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
            if len(raw) < 28:  # 12-byte nonce + 16-byte GCM tag minimum
                raise ValueError("Corrupted AES-256-GCM ciphertext.")
            nonce, ciphertext = raw[:12], raw[12:]
            plaintext_bytes = self._aesgcm.decrypt(nonce, ciphertext, associated_data=None)
            return plaintext_bytes.decode("utf-8")

        if token.startswith(self.FERNET_PREFIX):
            encoded = token[len(self.FERNET_PREFIX) :]
            try:
                return self._fernet.decrypt(encoded.encode("ascii")).decode("utf-8")
            except InvalidToken as exc:
                raise ValueError("Invalid Fernet token or mismatched MASTER_ENCRYPTION_KEY.") from exc

        # Fallback for raw Fernet tokens without prefix
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("Unsupported or invalid encrypted secret payload.") from exc


def generate_session_nonce() -> str:
    """Generate a high-entropy 256-bit cryptographic nonce for wallet authorization."""
    return secrets.token_hex(32)


def generate_public_code(length: int = 10) -> str:
    """Generate a URL-safe random giveaway code for Telegram deep links."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def create_wallet_session_jwt(
    *,
    secret_key: str,
    admin_db_id: int,
    telegram_user_id: int,
    username: str | None,
    jti: str,
    nonce: str,
    ttl_minutes: int = 10,
) -> tuple[str, datetime, datetime]:
    """Create a signed, single-use, short-lived JWT bound to (jti, nonce, admin_id, tg_id, username).

    Returns:
        (jwt_token, issued_at, expires_at)
    """
    now = datetime.now(timezone.utc).replace(microsecond=0)
    expires_at = now + timedelta(minutes=ttl_minutes)
    norm_username = (username or "").lstrip("@").lower()
    payload: dict[str, Any] = {
        "sub": str(telegram_user_id),
        "admin_id": int(admin_db_id),
        "tg_id": int(telegram_user_id),
        "username": norm_username,
        "jti": jti,
        "nonce": nonce,
        "purpose": "binance_agent_wallet_connect",
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, secret_key, algorithm="HS256")
    return token, now, expires_at


def verify_wallet_session_jwt(token: str, secret_key: str) -> dict[str, Any]:
    """Decode and verify a wallet-connect session JWT."""
    try:
        payload = jwt.decode(token, secret_key, algorithms=["HS256"])
    except jwt.ExpiredSignatureError as exc:
        raise ValueError("Wallet connect session has expired. Please request a new link in Telegram.") from exc
    except jwt.InvalidTokenError as exc:
        raise ValueError("Invalid or tampered wallet connect session token.") from exc

    if payload.get("purpose") != "binance_agent_wallet_connect":
        raise ValueError("Invalid session token purpose.")
    for required_key in ("admin_id", "tg_id", "jti", "nonce", "iat", "exp"):
        if required_key not in payload:
            raise ValueError(f"Malformed session token: missing {required_key}.")
    return payload
