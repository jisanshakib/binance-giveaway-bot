"""SQLAlchemy 2.0 async ORM models matching database/schema.sql."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for all database models."""


class Admin(Base):
    __tablename__ = "admins"
    __table_args__ = (
        CheckConstraint("role IN ('OWNER', 'ADMIN')", name="chk_admins_role"),
        CheckConstraint(
            "telegram_user_id IS NOT NULL OR username IS NOT NULL",
            name="chk_admin_identity",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True, index=True)
    username: Mapped[str | None] = mapped_column(Text, unique=True, nullable=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="ADMIN")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    is_wallet_connected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    wallet_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_wallet_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_agent_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    wallet_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    added_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    giveaways: Mapped[list["Giveaway"]] = relationship("Giveaway", back_populates="creator")
    wallet_sessions: Mapped[list["WalletSession"]] = relationship(
        "WalletSession",
        back_populates="admin",
        cascade="all, delete-orphan",
    )


class WalletSession(Base):
    __tablename__ = "wallet_sessions"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING', 'COMPLETED', 'EXPIRED')", name="chk_wallet_sessions_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_token_jti: Mapped[str] = mapped_column(Text, unique=True, nullable=False, index=True)
    admin_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("admins.id", ondelete="CASCADE"), nullable=False)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    telegram_username: Mapped[str] = mapped_column(Text, nullable=False, default="")
    nonce: Mapped[str] = mapped_column(Text, unique=True, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    admin: Mapped["Admin"] = relationship("Admin", back_populates="wallet_sessions")


class Giveaway(Base):
    __tablename__ = "giveaways"
    __table_args__ = (
        CheckConstraint("mode IN ('FCFS', 'PRIORITY')", name="chk_giveaways_mode"),
        CheckConstraint("reward_amount_usd > 0", name="chk_giveaways_reward_positive"),
        CheckConstraint("total_slots > 0", name="chk_giveaways_total_slots_positive"),
        CheckConstraint("claimed_slots >= 0 AND claimed_slots <= total_slots", name="chk_giveaways_claimed_bounds"),
        CheckConstraint("status IN ('ACTIVE', 'PAUSED', 'COMPLETED', 'DELETED')", name="chk_giveaways_status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_code: Mapped[str] = mapped_column(Text, unique=True, nullable=False, index=True)
    creator_admin_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("admins.id", ondelete="RESTRICT"), nullable=False
    )
    creator_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    reward_amount_usd: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    total_slots: Mapped[int] = mapped_column(Integer, nullable=False)
    claimed_slots: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    required_channels: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    priority_usernames: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    creator: Mapped["Admin"] = relationship("Admin", back_populates="giveaways")
    claims: Mapped[list["Claim"]] = relationship("Claim", back_populates="giveaway", cascade="all, delete-orphan")
    bans: Mapped[list["GiveawayBan"]] = relationship(
        "GiveawayBan", back_populates="giveaway", cascade="all, delete-orphan"
    )

    @property
    def remaining_slots(self) -> int:
        return max(0, self.total_slots - self.claimed_slots)

    @property
    def total_budget_usd(self) -> Decimal:
        return Decimal(self.reward_amount_usd) * self.total_slots


class Claim(Base):
    __tablename__ = "claims"
    __table_args__ = (
        CheckConstraint("amount_usd > 0", name="chk_claims_amount_positive"),
        CheckConstraint("status IN ('PROCESSING', 'PAID', 'FAILED')", name="chk_claims_status"),
        UniqueConstraint("giveaway_id", "user_id", name="uq_claims_giveaway_user"),
        UniqueConstraint("giveaway_id", "wallet_address_lower", name="uq_claims_giveaway_wallet"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    giveaway_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("giveaways.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    wallet_address: Mapped[str] = mapped_column(Text, nullable=False)
    wallet_address_lower: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    amount_usd: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PROCESSING")
    tx_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    giveaway: Mapped["Giveaway"] = relationship("Giveaway", back_populates="claims")


class GiveawayBan(Base):
    __tablename__ = "giveaway_bans"
    __table_args__ = (
        UniqueConstraint("giveaway_id", "user_id", name="uq_giveaway_bans_giveaway_user"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    giveaway_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("giveaways.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    wallet_address_lower: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="MULTI_ACCOUNT_WALLET_REUSE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    giveaway: Mapped["Giveaway"] = relationship("Giveaway", back_populates="bans")


class BotSetting(Base):
    __tablename__ = "bot_settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
