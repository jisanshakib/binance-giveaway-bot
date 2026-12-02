"""Lightweight, async-safe in-memory TTL cache with LRU bounding and prefix invalidation.

Designed for hot Telegram bot read paths (admin role resolution, active giveaway menus,
analytics cards, bot.get_me(), and short-lived positive channel membership checks) while
keeping all critical write/claim/payout/balance operations completely uncached and atomic.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypeVar

T = TypeVar("T")

_MISSING = object()


@dataclass(slots=True)
class _CacheEntry:
    value: Any
    expires_at: float


class AsyncTTLCache:
    """In-memory TTL cache with O(1) LRU eviction, prefix invalidation, and asyncio safety."""

    def __init__(self, max_size: int = 4096) -> None:
        self._max_size = max(64, int(max_size))
        self._store: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._lock = asyncio.Lock()
        self._hits = 0
        self._misses = 0

    def get(self, key: str, default: Any = _MISSING) -> Any:
        """Non-blocking cache read; returns `default` (or `_MISSING`) on miss/expiry."""
        entry = self._store.get(key)
        if entry is None:
            self._misses += 1
            return default
        if time.monotonic() >= entry.expires_at:
            self._store.pop(key, None)
            self._misses += 1
            return default
        self._store.move_to_end(key)
        self._hits += 1
        return entry.value

    def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        """Store a value with a positive monotonic TTL and enforce LRU max_size."""
        if ttl_seconds <= 0:
            self._store.pop(key, None)
            return
        expires_at = time.monotonic() + float(ttl_seconds)
        self._store[key] = _CacheEntry(value=value, expires_at=expires_at)
        self._store.move_to_end(key)
        while len(self._store) > self._max_size:
            self._store.popitem(last=False)

    async def get_or_set(
        self,
        key: str,
        ttl_seconds: float,
        factory: Callable[[], Awaitable[T]],
    ) -> T:
        """Return cached value or compute via async factory and cache the result."""
        cached = self.get(key)
        if cached is not _MISSING:
            return cached
        value = await factory()
        async with self._lock:
            self.set(key, value, ttl_seconds)
        return value

    def delete(self, key: str) -> bool:
        """Delete a single cache key immediately."""
        return self._store.pop(key, None) is not None

    def invalidate_prefix(self, prefix: str) -> int:
        """Immediately remove all keys starting with `prefix`."""
        keys = [k for k in self._store.keys() if k.startswith(prefix)]
        for k in keys:
            self._store.pop(k, None)
        return len(keys)

    def clear(self) -> None:
        """Clear all entries from the cache."""
        self._store.clear()

    def stats(self) -> dict[str, int]:
        """Return lightweight diagnostic counters."""
        return {
            "size": len(self._store),
            "max_size": self._max_size,
            "hits": self._hits,
            "misses": self._misses,
        }


class BotCache:
    """Domain-aware TTL cache facade with tuned TTLs and instant write invalidation."""

    # Short TTLs balancing instant UI responsiveness and strong read freshness
    ADMIN_ROLE_TTL: float = 45.0        # 30-60s for owner/admin checks & team list
    GIVEAWAY_READ_TTL: float = 10.0     # 5-15s for active giveaways & lists
    GIVEAWAY_ANALYTICS_TTL: float = 8.0 # 5-15s for live analytics view
    CHANNEL_VERIFY_TTL: float = 15.0    # 10-20s for POSITIVE channel membership checks only
    BOT_IDENTITY_TTL: float = 300.0     # 5 min for bot.get_me() username
    BOT_SETTING_TTL: float = 60.0       # 60s for persistent bot settings (e.g. event banner)

    def __init__(self, max_size: int = 4096) -> None:
        self.store = AsyncTTLCache(max_size=max_size)

    # ---- Key Builders ----
    @staticmethod
    def admin_resolve_key(telegram_user_id: int, username: str | None) -> str:
        norm = (username or "").lstrip("@").lower()
        return f"admin:resolve:{telegram_user_id}:{norm}"

    @staticmethod
    def admin_list_key() -> str:
        return "admin:list:active"

    @staticmethod
    def giveaway_id_key(giveaway_id: int) -> str:
        return f"gw:id:{giveaway_id}"

    @staticmethod
    def giveaway_code_key(public_code: str) -> str:
        return f"gw:code:{public_code}"

    @staticmethod
    def giveaway_list_key(admin_id: int, include_finished: bool, limit: int) -> str:
        return f"gw:list:{admin_id}:{int(include_finished)}:{limit}"

    @staticmethod
    def giveaway_analytics_key(giveaway_id: int) -> str:
        return f"gw:analytics:{giveaway_id}"

    @staticmethod
    def channel_verify_key(giveaway_id: int, user_id: int) -> str:
        return f"chan_verify:{giveaway_id}:{user_id}"

    @staticmethod
    def bot_setting_key(key: str) -> str:
        return f"bot_setting:{key}"

    # ---- Direct Helpers ----
    def get(self, key: str) -> Any:
        return self.store.get(key, _MISSING)

    @staticmethod
    def is_hit(value: Any) -> bool:
        return value is not _MISSING

    def set(self, key: str, value: Any, ttl_seconds: float) -> None:
        self.store.set(key, value, ttl_seconds)

    async def get_bot_identity(self, bot: Any) -> tuple[int, str]:
        """Cache `(bot.id, bot.username)` to avoid repeated `bot.get_me()` Telegram API calls."""
        cached = self.store.get("bot:me:identity", _MISSING)
        if cached is not _MISSING:
            return cached
        me = await bot.get_me()
        ident = (int(me.id), str(me.username or ""))
        self.store.set("bot:me:identity", ident, self.BOT_IDENTITY_TTL)
        return ident

    async def get_bot_username(self, bot: Any) -> str:
        """Cache `bot.get_me().username` to avoid repeated Telegram API round-trips on menus."""
        _, username = await self.get_bot_identity(bot)
        return username

    # ---- Semantic Invalidation Helpers (called immediately on every DB write) ----
    def invalidate_admins(self) -> int:
        """Invalidate all cached admin role lookups and active admin lists."""
        return self.store.invalidate_prefix("admin:")

    def invalidate_giveaway(
        self,
        *,
        giveaway_id: int | None = None,
        public_code: str | None = None,
        creator_admin_id: int | None = None,
    ) -> int:
        """Immediately invalidate cached views for a mutated/claimed giveaway."""
        removed = 0
        if giveaway_id is not None:
            removed += int(self.store.delete(self.giveaway_id_key(giveaway_id)))
            removed += int(self.store.delete(self.giveaway_analytics_key(giveaway_id)))
            removed += self.store.invalidate_prefix(f"chan_verify:{giveaway_id}:")
        if public_code:
            removed += int(self.store.delete(self.giveaway_code_key(public_code)))
        if creator_admin_id is not None:
            removed += self.store.invalidate_prefix(f"gw:list:{creator_admin_id}:")
        # If public_code wasn't known at call site, also clear code lookups safely
        if giveaway_id is not None and not public_code:
            removed += self.store.invalidate_prefix("gw:code:")
        if creator_admin_id is None and giveaway_id is not None:
            removed += self.store.invalidate_prefix("gw:list:")
        removed += self.store.invalidate_prefix("gw:public:")
        return removed

    def invalidate_all_giveaways(self) -> int:
        return self.store.invalidate_prefix("gw:") + self.store.invalidate_prefix("chan_verify:")

    def invalidate_channel_verify(self, giveaway_id: int, user_id: int) -> bool:
        return self.store.delete(self.channel_verify_key(giveaway_id, user_id))

    def invalidate_bot_setting(self, key: str) -> bool:
        return self.store.delete(self.bot_setting_key(key))

    def stats(self) -> dict[str, int]:
        return self.store.stats()
