"""Input parsers and validators: Smart Username Parser, BSC addresses, channels, USD amounts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Iterable

# Telegram username rules: 5-32 chars, letters, digits, underscores, cannot start with digit
TELEGRAM_USERNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{4,31}$")
# EVM / BSC hex address
EVM_ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
# Private key hex (with or without 0x)
PRIVATE_KEY_RE = re.compile(r"^(0x)?[a-fA-F0-9]{64}$")
# t.me link extraction
TME_USERNAME_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/([a-zA-Z][a-zA-Z0-9_]{4,31})(?:/)?$",
    re.IGNORECASE,
)
TME_INVITE_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:\+[a-zA-Z0-9_-]+|joinchat/[a-zA-Z0-9_-]+)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class UsernameParseResult:
    valid: list[str]
    invalid: list[str]


def normalize_username(raw: str) -> str | None:
    """Normalize a single Telegram username or t.me/username link to lowercase without '@'."""
    cleaned = raw.strip().strip(",;|<>()[]\"'")
    if not cleaned:
        return None

    m = TME_USERNAME_RE.match(cleaned)
    if m:
        candidate = m.group(1)
    else:
        candidate = cleaned.lstrip("@").strip()

    if TELEGRAM_USERNAME_RE.match(candidate):
        return candidate.lower()
    return None


def parse_usernames_smart(
    raw_text: str,
    existing: Iterable[str] = (),
) -> UsernameParseResult:
    """Smart Username Parser for Priority Giveaways.

    Accepts usernames in ANY format:
    - One-by-one across multiple messages
    - Pasted all at once separated by spaces, commas, semicolons, pipes, tabs, or newlines
    - With or without leading '@'
    - Full `https://t.me/username` links

    Auto-normalizes to lowercase (without '@') and deduplicates while preserving order.
    """
    seen: set[str] = {u.lstrip("@").lower() for u in existing if u}
    valid: list[str] = []
    invalid: list[str] = []

    tokens = re.split(r"[\s,;|]+", raw_text.strip())
    for token in tokens:
        tok = token.strip()
        if not tok:
            continue
        norm = normalize_username(tok)
        if norm:
            if norm not in seen:
                seen.add(norm)
                valid.append(norm)
        else:
            invalid.append(tok)

    return UsernameParseResult(valid=valid, invalid=invalid)


def is_valid_bsc_address(address: str) -> bool:
    """Check if a string is a valid 40-hex-char 0x-prefixed BSC / EVM address."""
    return bool(EVM_ADDRESS_RE.match(address.strip()))


def normalize_private_key(raw_key: str) -> str:
    """Validate and normalize a 32-byte hex private key to 0x-prefixed lowercase."""
    cleaned = raw_key.strip()
    if not PRIVATE_KEY_RE.match(cleaned):
        raise ValueError("Invalid BSC private key format (expected 64 hex characters).")
    if not cleaned.startswith("0x"):
        cleaned = "0x" + cleaned
    return cleaned.lower()


def parse_usd_amount(
    raw_text: str,
    *,
    min_amount: Decimal = Decimal("0.01"),
    max_amount: Decimal = Decimal("10000.00"),
) -> Decimal:
    """Parse a USD amount string like '$0.50', '0.05', '2', '1.25' into a clean Decimal."""
    cleaned = raw_text.strip().replace("$", "").replace(",", "").replace("USDT", "").replace("usdt", "").strip()
    if not cleaned:
        raise ValueError("সঠিক USD পরিমাণ লিখুন (যেমন: 0.10, 0.50, 2.00)।")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError("সংখ্যার ফরম্যাট সঠিক নয়। উদাহরণ: 0.25 বা 1.50।") from exc

    if not value.is_finite() or value <= 0:
        raise ValueError("রিওয়ার্ডের পরিমাণ অবশ্যই $0.00 এর বেশি হতে হবে।")

    # Quantize to 6 decimal places max (USDT precision safety)
    value = value.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
    if value < min_amount:
        raise ValueError(f"সর্বনিম্ন রিওয়ার্ড পরিমাণ ${min_amount:.2f}।")
    if value > max_amount:
        raise ValueError(f"সর্বোচ্চ রিওয়ার্ড পরিমাণ ${max_amount:,.2f}।")
    return value


def parse_positive_int(raw_text: str, *, min_value: int = 1, max_value: int = 100_000) -> int:
    """Parse a positive integer slot count."""
    cleaned = raw_text.strip().replace(",", "").lstrip("+")
    if not cleaned.isdigit():
        raise ValueError("সঠিক পূর্ণ সংখ্যা লিখুন (যেমন: 50)।")
    val = int(cleaned)
    if val < min_value or val > max_value:
        raise ValueError(f"সংখ্যাটি অবশ্যই {min_value} থেকে {max_value:,} এর মধ্যে হতে হবে।")
    return val


@dataclass(frozen=True)
class ParsedChannelInput:
    """Represents a parsed channel entry provided by an admin."""

    chat_identifier: int | str  # -100... int ID or '@username'
    invite_link: str | None = None


def parse_channel_input(raw_text: str) -> list[ParsedChannelInput]:
    """Parse one or multiple channel specs from admin text.

    Supported formats per line:
      1. `@mychannel`
      2. `https://t.me/mychannel`
      3. `-1001234567890 | https://t.me/+InviteHash`  (private channel ID + invite link)
      4. `-1001234567890 https://t.me/+InviteHash`
      5. `-1001234567890` (if bot can export invite link or channel has username)
    """
    results: list[ParsedChannelInput] = []
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    for line in lines:
        parts = [p.strip() for p in re.split(r"[|\s]+", line) if p.strip()]
        if not parts:
            continue

        first = parts[0]
        second = parts[1] if len(parts) > 1 else None

        # Case 1: numeric chat ID (-100...)
        if re.match(r"^-100\d{5,}$", first):
            chat_id = int(first)
            invite = None
            if second and (TME_INVITE_RE.match(second) or TME_USERNAME_RE.match(second) or second.startswith("http")):
                invite = second if second.startswith("http") else f"https://{second}"
            results.append(ParsedChannelInput(chat_identifier=chat_id, invite_link=invite))
            continue

        # Case 2: public t.me link
        m_pub = TME_USERNAME_RE.match(first)
        if m_pub:
            uname = m_pub.group(1)
            results.append(
                ParsedChannelInput(
                    chat_identifier=f"@{uname}",
                    invite_link=f"https://t.me/{uname}",
                )
            )
            continue

        # Case 3: @username
        if first.startswith("@") and TELEGRAM_USERNAME_RE.match(first[1:]):
            uname = first[1:]
            results.append(
                ParsedChannelInput(
                    chat_identifier=f"@{uname}",
                    invite_link=f"https://t.me/{uname}",
                )
            )
            continue

        # Case 4: bare username without @
        if TELEGRAM_USERNAME_RE.match(first):
            results.append(
                ParsedChannelInput(
                    chat_identifier=f"@{first}",
                    invite_link=f"https://t.me/{first}",
                )
            )
            continue

        # Case 5: invite link only (cannot resolve chat_id without ID)
        if TME_INVITE_RE.match(first):
            raise ValueError(
                "প্রাইভেট চ্যানেলের জন্য চ্যানেল ID ও ইনভাইট লিংক একসাথে পাঠান, যেমন:\n"
                "-1001234567890 | https://t.me/+YourInviteLink"
            )

        raise ValueError(
            f"চ্যানেল ফরম্যাট সঠিক নয়: {line}\n"
            "@channel_username, https://t.me/channel_username অথবা -1001234567890 | https://t.me/+invite পাঠান।"
        )

    return results


def validate_public_image_url(raw_text: str) -> str:
    """Validate a public HTTP(S) URL for the Event Banner image."""
    from urllib.parse import urlsplit

    url = (raw_text or "").strip()
    if not url or any(ch.isspace() for ch in url):
        raise ValueError("সঠিক পাবলিক ইমেজ URL পাঠান (যেমন: https://example.com/banner.jpg)।")
    if len(url) > 2048:
        raise ValueError("ইমেজ URL টি অনেক বড়। অনুগ্রহ করে সংক্ষিপ্ত পাবলিক URL দিন।")

    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        raise ValueError("URL অবশ্যই বৈধ https:// বা http:// পাবলিক ইমেজ লিংক হতে হবে।")
    return url
