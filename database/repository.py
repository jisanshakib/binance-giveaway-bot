"""Concurrency-safe database repository with SELECT ... FOR UPDATE locking and anti-fraud bans."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from blockchain.crypto import constant_time_equals, generate_public_code
from database.models import Admin, BotSetting, Claim, Giveaway, GiveawayBan, WalletSession
from utils.cache import BotCache

EVENT_BANNER_SETTING_KEY = "event_banner_url"

logger = logging.getLogger(__name__)


class ClaimReserveStatus(str, Enum):
    RESERVED = "RESERVED"
    NOT_FOUND = "NOT_FOUND"
    NOT_ACTIVE = "NOT_ACTIVE"
    SLOTS_FULL = "SLOTS_FULL"
    NOT_IN_PRIORITY_LIST = "NOT_IN_PRIORITY_LIST"
    ALREADY_CLAIMED = "ALREADY_CLAIMED"
    BANNED_FROM_GIVEAWAY = "BANNED_FROM_GIVEAWAY"
    WALLET_REUSE_BANNED = "WALLET_REUSE_BANNED"
    ADMIN_WALLET_MISSING = "ADMIN_WALLET_MISSING"


@dataclass
class ClaimReserveResult:
    status: ClaimReserveStatus
    giveaway: Giveaway | None = None
    claim: Claim | None = None
    creator_admin: Admin | None = None
    existing_tx_hash: str | None = None
    message: str = ""


@dataclass
class ClaimFinalizeResult:
    claim: Claim
    giveaway: Giveaway
    just_completed: bool
    all_paid_claims: list[Claim]


@dataclass
class GiveawayAnalytics:
    giveaway: Giveaway
    paid_claims: list[Claim]
    processing_count: int
    claimed_usernames: list[str]
    pending_usernames: list[str]
    fcfs_claimed_users: list[str] = field(default_factory=list)


class GiveawayRepository:
    """All transactional database operations for admins, sessions, giveaways, claims, and bans."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        cache: BotCache | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._cache = cache or BotCache()

    @property
    def cache(self) -> BotCache:
        return self._cache

    # ------------------------------------------------------------------
    # Admin & Owner Management
    # ------------------------------------------------------------------
    async def ensure_owner(self, owner_tg_id: int, owner_username: str | None = None) -> Admin:
        """Ensure the configured OWNER_ID exists in the admins table with role OWNER."""
        norm_uname = owner_username.lstrip("@").lower() if owner_username else None
        async with self._session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    select(Admin).where(Admin.telegram_user_id == owner_tg_id)
                )
                admin = result.scalar_one_or_none()
                if admin:
                    admin.role = "OWNER"
                    admin.is_active = True
                    if norm_uname and admin.username != norm_uname:
                        admin.username = norm_uname
                    owner_obj = admin
                elif norm_uname:
                    res_u = await session.execute(
                        select(Admin).where(func.lower(Admin.username) == norm_uname)
                    )
                    by_uname = res_u.scalar_one_or_none()
                    if by_uname:
                        by_uname.telegram_user_id = owner_tg_id
                        by_uname.role = "OWNER"
                        by_uname.is_active = True
                        owner_obj = by_uname
                    else:
                        owner_obj = Admin(
                            telegram_user_id=owner_tg_id,
                            username=norm_uname,
                            role="OWNER",
                            is_active=True,
                        )
                        session.add(owner_obj)
                        await session.flush()
                else:
                    owner_obj = Admin(
                        telegram_user_id=owner_tg_id,
                        username=norm_uname,
                        role="OWNER",
                        is_active=True,
                    )
                    session.add(owner_obj)
                    await session.flush()
        self._cache.invalidate_admins()
        return owner_obj

    async def resolve_admin(self, telegram_user_id: int, username: str | None) -> Admin | None:
        """Resolve an active Owner/Admin (short-TTL cached) with a fast single-SELECT read path."""
        cache_key = self._cache.admin_resolve_key(telegram_user_id, username)
        cached = self._cache.get(cache_key)
        if self._cache.is_hit(cached):
            return cached

        norm_uname = username.lstrip("@").lower() if username else None
        resolved: Admin | None = None
        bound_or_updated = False

        # Fast path: single read-only SELECT (no write transaction or row lock on common reads)
        async with self._session_factory() as session:
            if norm_uname:
                cond = or_(
                    Admin.telegram_user_id == telegram_user_id,
                    and_(func.lower(Admin.username) == norm_uname, Admin.is_active.is_(True)),
                )
            else:
                cond = Admin.telegram_user_id == telegram_user_id
            res = await session.execute(select(Admin).where(cond))
            matches = list(res.scalars().all())

        by_uid = next((m for m in matches if m.telegram_user_id == telegram_user_id), None)
        needs_username_sync = bool(by_uid and by_uid.is_active and norm_uname and by_uid.username != norm_uname)
        pending_by_uname = (
            next((m for m in matches if m.telegram_user_id is None and m.is_active), None)
            if by_uid is None and norm_uname
            else None
        )

        if by_uid is not None and not needs_username_sync:
            resolved = by_uid if by_uid.is_active else None
        elif needs_username_sync or pending_by_uname is not None:
            # Rare write path: sync changed username or auto-bind first-time @username admin atomically
            async with self._session_factory() as session:
                async with session.begin():
                    if needs_username_sync and by_uid is not None and norm_uname:
                        admin = await session.get(Admin, by_uid.id, with_for_update=True)
                        if admin and admin.is_active:
                            conflict = await session.execute(
                                select(Admin.id).where(
                                    and_(func.lower(Admin.username) == norm_uname, Admin.id != admin.id)
                                )
                            )
                            if conflict.scalar_one_or_none() is None:
                                admin.username = norm_uname
                                bound_or_updated = True
                            resolved = admin
                    elif pending_by_uname is not None and norm_uname:
                        res_u = await session.execute(
                            select(Admin)
                            .where(
                                and_(
                                    func.lower(Admin.username) == norm_uname,
                                    Admin.is_active.is_(True),
                                )
                            )
                            .with_for_update()
                        )
                        pending_admin = res_u.scalar_one_or_none()
                        if pending_admin and pending_admin.telegram_user_id is None:
                            pending_admin.telegram_user_id = telegram_user_id
                            pending_admin.username = norm_uname
                            bound_or_updated = True
                            logger.info(
                                "Auto-bound admin @%s to telegram_user_id=%s",
                                norm_uname,
                                telegram_user_id,
                            )
                            resolved = pending_admin

        if bound_or_updated:
            self._cache.invalidate_admins()
        self._cache.set(cache_key, resolved, self._cache.ADMIN_ROLE_TTL)
        return resolved

    async def get_admin_by_id(self, admin_id: int) -> Admin | None:
        async with self._session_factory() as session:
            return await session.get(Admin, admin_id)

    async def get_admin_by_tg_id(self, telegram_user_id: int) -> Admin | None:
        async with self._session_factory() as session:
            res = await session.execute(
                select(Admin).where(Admin.telegram_user_id == telegram_user_id)
            )
            return res.scalar_one_or_none()

    async def add_admin_by_username(self, username: str, added_by_tg_id: int) -> tuple[Admin, bool]:
        """Add or reactivate an admin by @username. Returns (admin, created_or_reactivated)."""
        norm = username.lstrip("@").lower()
        created = True
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    select(Admin).where(func.lower(Admin.username) == norm)
                )
                existing = res.scalar_one_or_none()
                if existing:
                    if existing.is_active:
                        admin_obj = existing
                        created = False
                    else:
                        existing.is_active = True
                        existing.added_by = added_by_tg_id
                        admin_obj = existing
                else:
                    admin_obj = Admin(
                        username=norm,
                        role="ADMIN",
                        is_active=True,
                        added_by=added_by_tg_id,
                    )
                    session.add(admin_obj)
                    await session.flush()

        if created:
            self._cache.invalidate_admins()
        return admin_obj, created

    async def remove_admin(self, target_admin_id: int) -> tuple[bool, str]:
        """Deactivate a non-owner admin."""
        removed_ok = False
        msg = "Admin not found."
        async with self._session_factory() as session:
            async with session.begin():
                admin = await session.get(Admin, target_admin_id)
                if not admin:
                    removed_ok, msg = False, "Admin not found."
                elif admin.role == "OWNER":
                    removed_ok, msg = False, "Cannot remove the Bot Owner."
                else:
                    admin.is_active = False
                    removed_ok, msg = True, f"Removed admin @{admin.username or admin.telegram_user_id}."
        if removed_ok:
            self._cache.invalidate_admins()
        return removed_ok, msg

    async def remove_admin_by_username(self, username: str) -> tuple[bool, str]:
        """Deactivate a non-owner admin by @username."""
        norm = username.lstrip("@").lower()
        removed_ok = False
        msg = f"Active admin @{norm} not found."
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    select(Admin).where(func.lower(Admin.username) == norm)
                )
                admin = res.scalar_one_or_none()
                if not admin or not admin.is_active:
                    removed_ok, msg = False, f"Active admin @{norm} not found."
                elif admin.role == "OWNER":
                    removed_ok, msg = False, "Cannot remove the Bot Owner."
                else:
                    admin.is_active = False
                    removed_ok, msg = True, f"Removed admin @{norm}."
        if removed_ok:
            self._cache.invalidate_admins()
        return removed_ok, msg

    async def list_active_admins(self) -> list[Admin]:
        cache_key = self._cache.admin_list_key()
        cached = self._cache.get(cache_key)
        if self._cache.is_hit(cached):
            return list(cached)
        async with self._session_factory() as session:
            res = await session.execute(
                select(Admin)
                .where(Admin.is_active.is_(True))
                .order_by(Admin.role.desc(), Admin.created_at.asc())
            )
            admins = list(res.scalars().all())
        self._cache.set(cache_key, admins, self._cache.ADMIN_ROLE_TTL)
        return list(admins)

    # ------------------------------------------------------------------
    # Binance Agent Wallet Connect Sessions (Single-Use + Replay Protected)
    # ------------------------------------------------------------------
    async def create_wallet_session(
        self,
        *,
        admin_id: int,
        telegram_user_id: int,
        telegram_username: str | None,
        jti: str,
        nonce: str,
        issued_at: datetime,
        expires_at: datetime,
    ) -> WalletSession:
        """Create a new single-use wallet connect session and expire any prior PENDING sessions for this admin."""
        norm_uname = (telegram_username or "").lstrip("@").lower()
        async with self._session_factory() as session:
            async with session.begin():
                # Invalidate any older uncompleted sessions for this admin so only the newest link is active
                await session.execute(
                    update(WalletSession)
                    .where(
                        and_(
                            WalletSession.admin_id == admin_id,
                            WalletSession.status == "PENDING",
                        )
                    )
                    .values(status="EXPIRED")
                )
                ws = WalletSession(
                    session_token_jti=jti,
                    admin_id=admin_id,
                    telegram_user_id=telegram_user_id,
                    telegram_username=norm_uname,
                    nonce=nonce,
                    status="PENDING",
                    issued_at=issued_at,
                    expires_at=expires_at,
                )
                session.add(ws)
                await session.flush()
                return ws

    async def get_wallet_session_by_jti(self, jti: str) -> WalletSession | None:
        async with self._session_factory() as session:
            res = await session.execute(
                select(WalletSession).where(WalletSession.session_token_jti == jti)
            )
            return res.scalar_one_or_none()

    async def mark_wallet_session_expired(self, jti: str) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(WalletSession)
                    .where(
                        and_(
                            WalletSession.session_token_jti == jti,
                            WalletSession.status == "PENDING",
                        )
                    )
                    .values(status="EXPIRED")
                )

    async def expire_pending_wallet_sessions(self, admin_id: int) -> int:
        """Immediately expire all PENDING wallet connect sessions for an admin (used on Cancel)."""
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    update(WalletSession)
                    .where(
                        and_(
                            WalletSession.admin_id == admin_id,
                            WalletSession.status == "PENDING",
                        )
                    )
                    .values(status="EXPIRED")
                )
                return int(res.rowcount or 0)

    async def complete_wallet_session(
        self,
        *,
        jti: str,
        expected_nonce: str,
        expected_admin_id: int,
        expected_tg_id: int,
        expected_username: str,
        wallet_address: str,
        owner_wallet_address: str,
        encrypted_agent_key: str,
    ) -> tuple[Admin, WalletSession]:
        """Atomically verify strict session binding, mark COMPLETED (single-use), and save encrypted wallet."""
        now = datetime.now(timezone.utc)
        norm_expected_uname = (expected_username or "").lstrip("@").lower()
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    select(WalletSession)
                    .where(WalletSession.session_token_jti == jti)
                    .with_for_update()
                )
                ws = res.scalar_one_or_none()
                if not ws:
                    raise ValueError("Wallet connect session not found.")
                if ws.status != "PENDING":
                    raise ValueError("This wallet connect link has already been used or expired.")
                if ws.expires_at <= now:
                    ws.status = "EXPIRED"
                    raise ValueError("Wallet connect session has expired. Request a fresh link in Telegram.")

                if (
                    int(ws.admin_id) != int(expected_admin_id)
                    or int(ws.telegram_user_id) != int(expected_tg_id)
                    or not constant_time_equals(str(ws.nonce), str(expected_nonce))
                    or not constant_time_equals((ws.telegram_username or "").lower(), norm_expected_uname)
                ):
                    raise ValueError("Wallet session identity mismatch.")

                admin = await session.get(Admin, ws.admin_id, with_for_update=True)
                if not admin or not admin.is_active:
                    raise ValueError("Admin account is no longer active.")

                admin.is_wallet_connected = True
                admin.wallet_address = wallet_address
                admin.owner_wallet_address = owner_wallet_address
                admin.encrypted_agent_key = encrypted_agent_key
                admin.wallet_connected_at = now

                ws.status = "COMPLETED"
                ws.completed_at = now
                await session.flush()
        self._cache.invalidate_admins()
        return admin, ws

    async def bind_admin_baw_wallet(
        self,
        *,
        admin_id: int,
        wallet_address: str,
        encrypted_bundle: str,
        agent_id_name: str | None = None,
    ) -> Admin | None:
        """Bind a verified @binance/agentic-wallet (baw) MPC session bundle to an admin."""
        now = datetime.now(timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                admin = await session.get(Admin, admin_id, with_for_update=True)
                if not admin or not admin.is_active:
                    return None
                admin.is_wallet_connected = True
                admin.wallet_address = wallet_address
                admin.owner_wallet_address = agent_id_name or wallet_address
                admin.encrypted_agent_key = encrypted_bundle
                admin.wallet_connected_at = now
                await session.flush()
        self._cache.invalidate_admins()
        return admin

    async def update_admin_encrypted_bundle(self, admin_id: int, encrypted_bundle: str) -> None:
        """Persist refreshed encrypted baw session tokens without interrupting active giveaways."""
        async with self._session_factory() as session:
            async with session.begin():
                admin = await session.get(Admin, admin_id, with_for_update=True)
                if admin and admin.is_wallet_connected:
                    admin.encrypted_agent_key = encrypted_bundle
        self._cache.invalidate_admins()

    async def list_connected_baw_admins(self) -> list[Admin]:
        """Return all active admins connected via @binance/agentic-wallet (baw) for startup restoration."""
        async with self._session_factory() as session:
            res = await session.execute(
                select(Admin).where(
                    and_(
                        Admin.is_active.is_(True),
                        Admin.is_wallet_connected.is_(True),
                        Admin.encrypted_agent_key.like("baw_bundle:%"),
                    )
                )
            )
            return list(res.scalars().all())

    async def disconnect_admin_wallet(self, admin_id: int) -> Admin | None:
        async with self._session_factory() as session:
            async with session.begin():
                admin = await session.get(Admin, admin_id, with_for_update=True)
                if not admin:
                    return None
                admin.is_wallet_connected = False
                admin.wallet_address = None
                admin.owner_wallet_address = None
                admin.encrypted_agent_key = None
                admin.wallet_connected_at = None
        self._cache.invalidate_admins()
        return admin

    # ------------------------------------------------------------------
    # Giveaway CRUD & Live Control
    # ------------------------------------------------------------------
    async def create_giveaway(
        self,
        *,
        creator_admin_id: int,
        creator_telegram_id: int,
        title: str,
        mode: str,
        reward_amount_usd: Decimal,
        total_slots: int,
        required_channels: list[dict[str, Any]],
        priority_usernames: list[str] | None = None,
    ) -> Giveaway:
        async with self._session_factory() as session:
            async with session.begin():
                # Ensure unique public_code
                code = generate_public_code(10)
                while True:
                    exists = await session.execute(
                        select(Giveaway.id).where(Giveaway.public_code == code)
                    )
                    if exists.scalar_one_or_none() is None:
                        break
                    code = generate_public_code(10)

                gw = Giveaway(
                    public_code=code,
                    creator_admin_id=creator_admin_id,
                    creator_telegram_id=creator_telegram_id,
                    title=title,
                    mode=mode,
                    reward_amount_usd=reward_amount_usd,
                    total_slots=total_slots,
                    claimed_slots=0,
                    required_channels=required_channels,
                    priority_usernames=priority_usernames or [],
                    status="ACTIVE",
                )
                session.add(gw)
                await session.flush()
        self._cache.invalidate_giveaway(
            giveaway_id=gw.id,
            public_code=gw.public_code,
            creator_admin_id=creator_admin_id,
        )
        return gw

    async def get_giveaway_by_id(self, giveaway_id: int, *, use_cache: bool = True) -> Giveaway | None:
        cache_key = self._cache.giveaway_id_key(giveaway_id)
        if use_cache:
            cached = self._cache.get(cache_key)
            if self._cache.is_hit(cached):
                return cached
        async with self._session_factory() as session:
            gw = await session.get(Giveaway, giveaway_id)
        if gw is not None:
            self._cache.set(cache_key, gw, self._cache.GIVEAWAY_READ_TTL)
        return gw

    async def get_giveaway_by_code(self, public_code: str, *, use_cache: bool = True) -> Giveaway | None:
        cache_key = self._cache.giveaway_code_key(public_code)
        if use_cache:
            cached = self._cache.get(cache_key)
            if self._cache.is_hit(cached):
                return cached
        async with self._session_factory() as session:
            res = await session.execute(
                select(Giveaway).where(Giveaway.public_code == public_code)
            )
            gw = res.scalar_one_or_none()
        if gw is not None:
            self._cache.set(cache_key, gw, self._cache.GIVEAWAY_READ_TTL)
            self._cache.set(self._cache.giveaway_id_key(gw.id), gw, self._cache.GIVEAWAY_READ_TTL)
        return gw

    async def list_admin_giveaways(
        self,
        admin_id: int,
        *,
        include_finished: bool = False,
        limit: int = 25,
        use_cache: bool = True,
    ) -> list[Giveaway]:
        cache_key = self._cache.giveaway_list_key(admin_id, include_finished, limit)
        if use_cache:
            cached = self._cache.get(cache_key)
            if self._cache.is_hit(cached):
                return list(cached)
        async with self._session_factory() as session:
            stmt = select(Giveaway).where(Giveaway.creator_admin_id == admin_id)
            if not include_finished:
                stmt = stmt.where(Giveaway.status.in_(["ACTIVE", "PAUSED"]))
            stmt = stmt.order_by(Giveaway.created_at.desc()).limit(limit)
            res = await session.execute(stmt)
            rows = list(res.scalars().all())
        self._cache.set(cache_key, rows, self._cache.GIVEAWAY_READ_TTL)
        return list(rows)

    async def list_public_active_giveaways(self, *, limit: int = 10, use_cache: bool = True) -> list[Giveaway]:
        """Return currently ACTIVE FCFS giveaways with remaining slots (short-TTL cached for bottom menu)."""
        cache_key = f"gw:public:active:{limit}"
        if use_cache:
            cached = self._cache.get(cache_key)
            if self._cache.is_hit(cached):
                return list(cached)
        async with self._session_factory() as session:
            stmt = (
                select(Giveaway)
                .where(
                    and_(
                        Giveaway.status == "ACTIVE",
                        Giveaway.mode == "FCFS",
                        Giveaway.claimed_slots < Giveaway.total_slots,
                    )
                )
                .order_by(Giveaway.created_at.desc())
                .limit(limit)
            )
            res = await session.execute(stmt)
            rows = list(res.scalars().all())
        self._cache.set(cache_key, rows, self._cache.GIVEAWAY_READ_TTL)
        return list(rows)

    async def list_user_claims(self, user_id: int, *, limit: int = 15) -> list[Claim]:
        """Return a user's own claim & payout history (scoped strictly to user_id)."""
        async with self._session_factory() as session:
            stmt = (
                select(Claim)
                .where(Claim.user_id == user_id)
                .order_by(Claim.created_at.desc())
                .limit(limit)
            )
            res = await session.execute(stmt)
            return list(res.scalars().all())

    async def get_giveaway_analytics(
        self,
        giveaway_id: int,
        *,
        use_cache: bool = True,
    ) -> GiveawayAnalytics | None:
        cache_key = self._cache.giveaway_analytics_key(giveaway_id)
        if use_cache:
            cached = self._cache.get(cache_key)
            if self._cache.is_hit(cached):
                return cached
        async with self._session_factory() as session:
            gw = await session.get(Giveaway, giveaway_id)
            if not gw:
                return None

            # Single query fetches both PAID and PROCESSING claims (eliminates 2 redundant round-trips)
            res_claims = await session.execute(
                select(Claim)
                .where(
                    and_(
                        Claim.giveaway_id == giveaway_id,
                        Claim.status.in_(["PAID", "PROCESSING"]),
                    )
                )
                .order_by(Claim.paid_at.asc(), Claim.id.asc())
            )
            active_claims = list(res_claims.scalars().all())
            paid_claims = [c for c in active_claims if c.status == "PAID"]
            processing_count = sum(1 for c in active_claims if c.status == "PROCESSING")

            claimed_usernames: list[str] = []
            pending_usernames: list[str] = []
            fcfs_claimed_users: list[str] = []
            if gw.mode == "PRIORITY":
                claimed_set = {
                    c.username.lstrip("@").lower()
                    for c in active_claims
                    if c.username
                }
                for uname in gw.priority_usernames:
                    norm = uname.lstrip("@").lower()
                    if norm in claimed_set:
                        claimed_usernames.append(norm)
                    else:
                        pending_usernames.append(norm)
            else:
                # FCFS mode: preserve chronological claim order with @username or clean fallback
                for c in active_claims:
                    if c.username:
                        fcfs_claimed_users.append(f"@{c.username.lstrip('@')}")
                    elif c.full_name and c.full_name.strip():
                        fcfs_claimed_users.append(f"{c.full_name.strip()} (ID:{c.user_id})")
                    else:
                        fcfs_claimed_users.append(f"User {c.user_id}")

            analytics = GiveawayAnalytics(
                giveaway=gw,
                paid_claims=paid_claims,
                processing_count=processing_count,
                claimed_usernames=claimed_usernames,
                pending_usernames=pending_usernames,
                fcfs_claimed_users=fcfs_claimed_users,
            )
        self._cache.set(cache_key, analytics, self._cache.GIVEAWAY_ANALYTICS_TTL)
        return analytics

    async def toggle_giveaway_pause(self, giveaway_id: int, admin_id: int) -> Giveaway | None:
        """Toggle ACTIVE <-> PAUSED for the giveaway's creator."""
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    select(Giveaway)
                    .where(and_(Giveaway.id == giveaway_id, Giveaway.creator_admin_id == admin_id))
                    .with_for_update()
                )
                gw = res.scalar_one_or_none()
                if not gw or gw.status not in ("ACTIVE", "PAUSED"):
                    return None
                gw.status = "PAUSED" if gw.status == "ACTIVE" else "ACTIVE"
        self._cache.invalidate_giveaway(
            giveaway_id=gw.id,
            public_code=gw.public_code,
            creator_admin_id=admin_id,
        )
        return gw

    async def add_fcfs_slots(self, giveaway_id: int, admin_id: int, extra_slots: int) -> Giveaway | None:
        """Atomically increase total_slots on an ACTIVE/PAUSED FCFS giveaway."""
        if extra_slots <= 0:
            raise ValueError("extra_slots must be positive.")
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    select(Giveaway)
                    .where(and_(Giveaway.id == giveaway_id, Giveaway.creator_admin_id == admin_id))
                    .with_for_update()
                )
                gw = res.scalar_one_or_none()
                if not gw or gw.mode != "FCFS" or gw.status not in ("ACTIVE", "PAUSED"):
                    return None
                gw.total_slots += extra_slots
        self._cache.invalidate_giveaway(
            giveaway_id=gw.id,
            public_code=gw.public_code,
            creator_admin_id=admin_id,
        )
        return gw

    async def add_priority_usernames(
        self,
        giveaway_id: int,
        admin_id: int,
        new_usernames: list[str],
    ) -> tuple[Giveaway | None, list[str]]:
        """Atomically append deduplicated usernames to a Priority giveaway and scale total_slots."""
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    select(Giveaway)
                    .where(and_(Giveaway.id == giveaway_id, Giveaway.creator_admin_id == admin_id))
                    .with_for_update()
                )
                gw = res.scalar_one_or_none()
                if not gw or gw.mode != "PRIORITY" or gw.status not in ("ACTIVE", "PAUSED"):
                    return None, []

                existing_list = [u.lstrip("@").lower() for u in (gw.priority_usernames or [])]
                existing_set = set(existing_list)
                added: list[str] = []
                for uname in new_usernames:
                    norm = uname.lstrip("@").lower()
                    if norm and norm not in existing_set:
                        existing_set.add(norm)
                        existing_list.append(norm)
                        added.append(norm)

                if added:
                    gw.priority_usernames = existing_list
                    gw.total_slots += len(added)
        if added:
            self._cache.invalidate_giveaway(
                giveaway_id=gw.id,
                public_code=gw.public_code,
                creator_admin_id=admin_id,
            )
        return gw, added

    async def delete_giveaway(
        self,
        giveaway_id: int,
        admin_id: int,
    ) -> tuple[Giveaway | None, list[Claim]]:
        """Mark giveaway DELETED immediately and return all PAID claims for Early Settlement Report."""
        now = datetime.now(timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    select(Giveaway)
                    .where(and_(Giveaway.id == giveaway_id, Giveaway.creator_admin_id == admin_id))
                    .with_for_update()
                )
                gw = res.scalar_one_or_none()
                if not gw or gw.status == "DELETED":
                    return None, []

                gw.status = "DELETED"
                gw.deleted_at = now

                res_claims = await session.execute(
                    select(Claim)
                    .where(and_(Claim.giveaway_id == giveaway_id, Claim.status == "PAID"))
                    .order_by(Claim.paid_at.asc(), Claim.id.asc())
                )
                paid_claims = list(res_claims.scalars().all())
        self._cache.invalidate_giveaway(
            giveaway_id=gw.id,
            public_code=gw.public_code,
            creator_admin_id=admin_id,
        )
        return gw, paid_claims

    # ------------------------------------------------------------------
    # High-Security Claim Engine (SELECT ... FOR UPDATE + Anti-Fraud Bans)
    # ------------------------------------------------------------------
    async def check_user_eligibility(
        self,
        giveaway_id: int,
        user_id: int,
        username: str | None,
    ) -> ClaimReserveResult:
        """Non-mutating single-query pre-check before prompting user for their wallet address."""
        async with self._session_factory() as session:
            stmt = (
                select(Giveaway, GiveawayBan.id, Claim)
                .outerjoin(
                    GiveawayBan,
                    and_(GiveawayBan.giveaway_id == Giveaway.id, GiveawayBan.user_id == user_id),
                )
                .outerjoin(
                    Claim,
                    and_(Claim.giveaway_id == Giveaway.id, Claim.user_id == user_id),
                )
                .where(Giveaway.id == giveaway_id)
            )
            row = (await session.execute(stmt)).first()
            if not row:
                return ClaimReserveResult(status=ClaimReserveStatus.NOT_FOUND, message="Giveaway not found.")

            gw, ban_id, existing_claim = row[0], row[1], row[2]
            if gw.status != "ACTIVE":
                return ClaimReserveResult(
                    status=ClaimReserveStatus.NOT_ACTIVE,
                    giveaway=gw,
                    message=f"This giveaway is currently {gw.status.lower()}.",
                )

            if ban_id is not None:
                return ClaimReserveResult(
                    status=ClaimReserveStatus.BANNED_FROM_GIVEAWAY,
                    giveaway=gw,
                    message="You are banned from this giveaway due to multi-account wallet reuse.",
                )

            if existing_claim is not None:
                return ClaimReserveResult(
                    status=ClaimReserveStatus.ALREADY_CLAIMED,
                    giveaway=gw,
                    claim=existing_claim,
                    existing_tx_hash=existing_claim.tx_hash,
                    message="You have already claimed this giveaway.",
                )

            if gw.mode == "PRIORITY":
                norm_uname = (username or "").lstrip("@").lower()
                allowed = {u.lstrip("@").lower() for u in (gw.priority_usernames or [])}
                if not norm_uname or norm_uname not in allowed:
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.NOT_IN_PRIORITY_LIST,
                        giveaway=gw,
                        message="This is a Priority Giveaway and your @username is not on the eligible list.",
                    )

            if gw.claimed_slots >= gw.total_slots:
                return ClaimReserveResult(
                    status=ClaimReserveStatus.SLOTS_FULL,
                    giveaway=gw,
                    message="All giveaway slots have already been claimed.",
                )

            return ClaimReserveResult(status=ClaimReserveStatus.RESERVED, giveaway=gw)

    async def reserve_claim_slot(
        self,
        *,
        giveaway_id: int,
        user_id: int,
        username: str | None,
        full_name: str | None,
        wallet_address_checksum: str,
    ) -> ClaimReserveResult:
        """Atomically reserve a slot using PostgreSQL SELECT ... FOR UPDATE.

        Enforces:
        1. Per-giveaway ban check (`giveaway_bans`).
        2. Single claim per Telegram account (`(giveaway_id, user_id)`).
        3. Priority username allowlist (when `mode == 'PRIORITY'`).
        4. Anti-wallet-reuse (`(giveaway_id, wallet_address_lower)`): if already used
           in THIS giveaway, immediately bans this `user_id` for THIS giveaway ONLY
           and rejects payout without decrementing slots.
        5. Slot limit (`claimed_slots < total_slots`) with zero race conditions.
        """
        wallet_lower = wallet_address_checksum.lower()
        norm_uname = username.lstrip("@").lower() if username else None

        async with self._session_factory() as session:
            async with session.begin():
                # Lock giveaway row exclusively for the duration of slot reservation
                res_gw = await session.execute(
                    select(Giveaway).where(Giveaway.id == giveaway_id).with_for_update()
                )
                gw = res_gw.scalar_one_or_none()
                if not gw:
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.NOT_FOUND,
                        message="Giveaway not found.",
                    )
                if gw.status != "ACTIVE":
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.NOT_ACTIVE,
                        giveaway=gw,
                        message=f"This giveaway is currently {gw.status.lower()}.",
                    )

                # 1. Per-giveaway ban check (never global)
                ban_res = await session.execute(
                    select(GiveawayBan).where(
                        and_(GiveawayBan.giveaway_id == giveaway_id, GiveawayBan.user_id == user_id)
                    )
                )
                if ban_res.scalar_one_or_none() is not None:
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.BANNED_FROM_GIVEAWAY,
                        giveaway=gw,
                        message="You are banned from this giveaway due to multi-account wallet reuse.",
                    )

                # 2. Single claim per account check
                user_claim_res = await session.execute(
                    select(Claim).where(
                        and_(Claim.giveaway_id == giveaway_id, Claim.user_id == user_id)
                    )
                )
                existing_user_claim = user_claim_res.scalar_one_or_none()
                if existing_user_claim is not None:
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.ALREADY_CLAIMED,
                        giveaway=gw,
                        claim=existing_user_claim,
                        existing_tx_hash=existing_user_claim.tx_hash,
                        message="You have already claimed this giveaway.",
                    )

                # 3. Priority allowlist check
                if gw.mode == "PRIORITY":
                    allowed = {u.lstrip("@").lower() for u in (gw.priority_usernames or [])}
                    if not norm_uname or norm_uname not in allowed:
                        return ClaimReserveResult(
                            status=ClaimReserveStatus.NOT_IN_PRIORITY_LIST,
                            giveaway=gw,
                            message="Your Telegram @username is not on the Priority Giveaway allowlist.",
                        )

                # 4. Anti-wallet-reuse check -> Per-Giveaway Ban ONLY
                wallet_claim_res = await session.execute(
                    select(Claim).where(
                        and_(
                            Claim.giveaway_id == giveaway_id,
                            Claim.wallet_address_lower == wallet_lower,
                        )
                    )
                )
                reused_claim = wallet_claim_res.scalar_one_or_none()
                if reused_claim is not None:
                    ban_stmt = (
                        pg_insert(GiveawayBan)
                        .values(
                            giveaway_id=giveaway_id,
                            user_id=user_id,
                            username=norm_uname,
                            wallet_address_lower=wallet_lower,
                            reason="MULTI_ACCOUNT_WALLET_REUSE",
                        )
                        .on_conflict_do_nothing(constraint="uq_giveaway_bans_giveaway_user")
                    )
                    await session.execute(ban_stmt)
                    logger.warning(
                        "Anti-fraud: banned user_id=%s (@%s) from giveaway_id=%s for reusing wallet %s",
                        user_id,
                        norm_uname,
                        giveaway_id,
                        wallet_lower,
                    )
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.WALLET_REUSE_BANNED,
                        giveaway=gw,
                        message=(
                            "This BEP20 wallet address has already been used in this giveaway. "
                            "Your account has been banned from THIS giveaway for multi-account wallet reuse."
                        ),
                    )

                # 5. Capacity check under row lock
                if gw.claimed_slots >= gw.total_slots:
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.SLOTS_FULL,
                        giveaway=gw,
                        message="All slots for this giveaway have been claimed.",
                    )

                # 6. Verify creator admin still has a connected agent wallet
                creator_admin = await session.get(Admin, gw.creator_admin_id)
                if (
                    not creator_admin
                    or not creator_admin.is_wallet_connected
                    or not creator_admin.encrypted_agent_key
                    or not creator_admin.wallet_address
                ):
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.ADMIN_WALLET_MISSING,
                        giveaway=gw,
                        message="Payout wallet is temporarily unavailable. Please contact the giveaway organizer.",
                    )

                # 7. Atomic conditional SQL UPDATE (claimed_slots < total_slots) + insert PROCESSING claim
                upd_res = await session.execute(
                    update(Giveaway)
                    .where(
                        and_(
                            Giveaway.id == giveaway_id,
                            Giveaway.status == "ACTIVE",
                            Giveaway.claimed_slots < Giveaway.total_slots,
                        )
                    )
                    .values(claimed_slots=Giveaway.claimed_slots + 1)
                    .returning(Giveaway.claimed_slots)
                )
                new_claimed_count = upd_res.scalar_one_or_none()
                if new_claimed_count is None:
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.SLOTS_FULL,
                        giveaway=gw,
                        message="All slots for this giveaway have been claimed.",
                    )
                gw.claimed_slots = int(new_claimed_count)

                claim = Claim(
                    giveaway_id=giveaway_id,
                    user_id=user_id,
                    username=norm_uname,
                    full_name=full_name,
                    wallet_address=wallet_address_checksum,
                    wallet_address_lower=wallet_lower,
                    amount_usd=gw.reward_amount_usd,
                    status="PROCESSING",
                )
                session.add(claim)
                try:
                    await session.flush()
                except IntegrityError as exc:
                    # Defense-in-depth if unique constraint fires concurrently
                    logger.warning(
                        "Concurrent claim constraint hit on giveaway_id=%s user_id=%s: %s",
                        giveaway_id,
                        user_id,
                        exc,
                    )
                    await session.rollback()
                    return ClaimReserveResult(
                        status=ClaimReserveStatus.ALREADY_CLAIMED,
                        giveaway=gw,
                        message="A duplicate claim or wallet conflict was detected. Please try again.",
                    )

        self._cache.invalidate_giveaway(
            giveaway_id=gw.id,
            public_code=gw.public_code,
            creator_admin_id=gw.creator_admin_id,
        )
        return ClaimReserveResult(
            status=ClaimReserveStatus.RESERVED,
            giveaway=gw,
            claim=claim,
            creator_admin=creator_admin,
        )

    async def finalize_claim_paid(self, claim_id: int, tx_hash: str) -> ClaimFinalizeResult:
        """Mark a claim PAID and atomically auto-complete the giveaway if 100% finished."""
        now = datetime.now(timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                claim = await session.get(Claim, claim_id, with_for_update=True)
                if not claim:
                    raise ValueError(f"Claim {claim_id} not found.")

                claim.status = "PAID"
                claim.tx_hash = tx_hash
                claim.paid_at = now
                claim.error_message = None

                res_gw = await session.execute(
                    select(Giveaway).where(Giveaway.id == claim.giveaway_id).with_for_update()
                )
                gw = res_gw.scalar_one()

                # Check if all slots are claimed and zero claims are still PROCESSING
                proc_res = await session.execute(
                    select(func.count(Claim.id)).where(
                        and_(Claim.giveaway_id == gw.id, Claim.status == "PROCESSING")
                    )
                )
                remaining_processing = int(proc_res.scalar_one() or 0)

                just_completed = False
                all_paid_claims: list[Claim] = []
                if (
                    gw.claimed_slots >= gw.total_slots
                    and remaining_processing == 0
                    and gw.status in ("ACTIVE", "PAUSED")
                ):
                    gw.status = "COMPLETED"
                    gw.completed_at = now
                    just_completed = True

                    res_all = await session.execute(
                        select(Claim)
                        .where(and_(Claim.giveaway_id == gw.id, Claim.status == "PAID"))
                        .order_by(Claim.paid_at.asc(), Claim.id.asc())
                    )
                    all_paid_claims = list(res_all.scalars().all())

        self._cache.invalidate_giveaway(
            giveaway_id=gw.id,
            public_code=gw.public_code,
            creator_admin_id=gw.creator_admin_id,
        )
        return ClaimFinalizeResult(
            claim=claim,
            giveaway=gw,
            just_completed=just_completed,
            all_paid_claims=all_paid_claims,
        )

    async def rollback_failed_claim(
        self,
        claim_id: int,
        error_message: str,
        *,
        allow_reverted_rollback: bool = False,
    ) -> None:
        """Release a reserved slot if payout failed pre-broadcast OR reverted on-chain (receipt status=0)."""
        gw_to_invalidate: Giveaway | None = None
        async with self._session_factory() as session:
            async with session.begin():
                claim = await session.get(Claim, claim_id, with_for_update=True)
                if not claim or claim.status != "PROCESSING":
                    return
                if claim.tx_hash and not allow_reverted_rollback:
                    return

                res_gw = await session.execute(
                    select(Giveaway).where(Giveaway.id == claim.giveaway_id).with_for_update()
                )
                gw = res_gw.scalar_one_or_none()
                if gw and gw.claimed_slots > 0:
                    gw.claimed_slots -= 1
                gw_to_invalidate = gw

                await session.delete(claim)
                logger.error(
                    "Rolled back unfulfilled claim_id=%s for giveaway_id=%s (reverted=%s): %s",
                    claim_id,
                    claim.giveaway_id,
                    allow_reverted_rollback,
                    error_message,
                )
        if gw_to_invalidate is not None:
            self._cache.invalidate_giveaway(
                giveaway_id=gw_to_invalidate.id,
                public_code=gw_to_invalidate.public_code,
                creator_admin_id=gw_to_invalidate.creator_admin_id,
            )

    # ------------------------------------------------------------------
    # Persistent Bot Settings (TTL-Cached, e.g. Event Banner URL)
    # ------------------------------------------------------------------
    async def get_bot_setting(self, key: str, *, use_cache: bool = True) -> str | None:
        cache_key = self._cache.bot_setting_key(key)
        if use_cache:
            cached = self._cache.get(cache_key)
            if self._cache.is_hit(cached):
                return cached
        async with self._session_factory() as session:
            row = await session.get(BotSetting, key)
            value = row.value if row and row.value else None
        self._cache.set(cache_key, value, self._cache.BOT_SETTING_TTL)
        return value

    async def set_bot_setting(
        self,
        key: str,
        value: str | None,
        *,
        updated_by: int | None = None,
    ) -> None:
        cleaned = (value or "").strip()
        now = datetime.now(timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                if not cleaned:
                    await session.execute(delete(BotSetting).where(BotSetting.key == key))
                else:
                    stmt = (
                        pg_insert(BotSetting)
                        .values(
                            key=key,
                            value=cleaned,
                            updated_by=updated_by,
                            updated_at=now,
                        )
                        .on_conflict_do_update(
                            index_elements=[BotSetting.key],
                            set_={
                                "value": cleaned,
                                "updated_by": updated_by,
                                "updated_at": now,
                            },
                        )
                    )
                    await session.execute(stmt)
        self._cache.invalidate_bot_setting(key)

    async def get_event_banner_url(self, *, use_cache: bool = True) -> str | None:
        return await self.get_bot_setting(EVENT_BANNER_SETTING_KEY, use_cache=use_cache)

    async def set_event_banner_url(
        self,
        url: str | None,
        *,
        updated_by: int | None = None,
    ) -> None:
        await self.set_bot_setting(EVENT_BANNER_SETTING_KEY, url, updated_by=updated_by)
