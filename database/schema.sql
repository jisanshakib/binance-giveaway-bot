-- ============================================================================
-- Multi-Admin Binance Web3 Giveaway Telegram Bot
-- Supabase (PostgreSQL 15+) Production Schema
-- ============================================================================
-- Run this script once in Supabase SQL Editor (Dashboard -> SQL Editor -> New Query).
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- Auto-update updated_at column trigger
CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ============================================================================
-- 1. ADMINS (Owner & Multi-Admins + Encrypted Binance Agent Wallet Credentials)
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.admins (
    id BIGSERIAL PRIMARY KEY,
    telegram_user_id BIGINT UNIQUE,
    username TEXT UNIQUE,
    role TEXT NOT NULL DEFAULT 'ADMIN' CHECK (role IN ('OWNER', 'ADMIN')),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,

    -- Connected Binance Agent Payout Wallet
    is_wallet_connected BOOLEAN NOT NULL DEFAULT FALSE,
    wallet_address TEXT,
    owner_wallet_address TEXT,
    encrypted_agent_key TEXT,
    wallet_connected_at TIMESTAMPTZ,

    added_by BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_admin_identity CHECK (telegram_user_id IS NOT NULL OR username IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_admins_tg_id ON public.admins (telegram_user_id);
CREATE INDEX IF NOT EXISTS idx_admins_username_lower ON public.admins (LOWER(username));

DROP TRIGGER IF EXISTS trg_admins_updated_at ON public.admins;
CREATE TRIGGER trg_admins_updated_at
    BEFORE UPDATE ON public.admins
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- ============================================================================
-- 2. WALLET_SESSIONS (One-Time Signed JWT Sessions for /connect-wallet Bridge)
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.wallet_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_token_jti TEXT NOT NULL UNIQUE,
    admin_id BIGINT NOT NULL REFERENCES public.admins(id) ON DELETE CASCADE,
    telegram_user_id BIGINT NOT NULL,
    telegram_username TEXT NOT NULL DEFAULT '',
    nonce TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'COMPLETED', 'EXPIRED')),
    issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_wallet_sessions_jti ON public.wallet_sessions (session_token_jti);
CREATE INDEX IF NOT EXISTS idx_wallet_sessions_nonce ON public.wallet_sessions (nonce);
CREATE INDEX IF NOT EXISTS idx_wallet_sessions_admin ON public.wallet_sessions (admin_id, status);

-- ============================================================================
-- 3. GIVEAWAYS (FCFS & Priority Campaigns)
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.giveaways (
    id BIGSERIAL PRIMARY KEY,
    public_code TEXT NOT NULL UNIQUE,
    creator_admin_id BIGINT NOT NULL REFERENCES public.admins(id) ON DELETE RESTRICT,
    creator_telegram_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('FCFS', 'PRIORITY')),
    reward_amount_usd NUMERIC(18, 6) NOT NULL CHECK (reward_amount_usd > 0),
    total_slots INTEGER NOT NULL CHECK (total_slots > 0),
    claimed_slots INTEGER NOT NULL DEFAULT 0 CHECK (claimed_slots >= 0 AND claimed_slots <= total_slots),

    -- Array of {chat_id, title, username, invite_link}
    required_channels JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- Array of normalized lowercase usernames (without '@') for PRIORITY mode
    priority_usernames JSONB NOT NULL DEFAULT '[]'::jsonb,

    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PAUSED', 'COMPLETED', 'DELETED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    deleted_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_giveaways_creator ON public.giveaways (creator_admin_id, status);
CREATE INDEX IF NOT EXISTS idx_giveaways_public_code ON public.giveaways (public_code);
CREATE INDEX IF NOT EXISTS idx_giveaways_status ON public.giveaways (status);

DROP TRIGGER IF EXISTS trg_giveaways_updated_at ON public.giveaways;
CREATE TRIGGER trg_giveaways_updated_at
    BEFORE UPDATE ON public.giveaways
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- ============================================================================
-- 4. CLAIMS (Strict Single-Claim & Anti-Wallet-Reuse Constraints per Giveaway)
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.claims (
    id BIGSERIAL PRIMARY KEY,
    giveaway_id BIGINT NOT NULL REFERENCES public.giveaways(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL,
    username TEXT,
    full_name TEXT,
    wallet_address TEXT NOT NULL,
    wallet_address_lower TEXT NOT NULL,
    amount_usd NUMERIC(18, 6) NOT NULL CHECK (amount_usd > 0),
    status TEXT NOT NULL DEFAULT 'PROCESSING' CHECK (status IN ('PROCESSING', 'PAID', 'FAILED')),
    tx_hash TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    paid_at TIMESTAMPTZ,

    -- Single claim per Telegram account per giveaway
    CONSTRAINT uq_claims_giveaway_user UNIQUE (giveaway_id, user_id),
    -- Anti-wallet-reuse: one BEP20 wallet address per giveaway
    CONSTRAINT uq_claims_giveaway_wallet UNIQUE (giveaway_id, wallet_address_lower)
);

CREATE INDEX IF NOT EXISTS idx_claims_giveaway_status ON public.claims (giveaway_id, status);
CREATE INDEX IF NOT EXISTS idx_claims_user ON public.claims (user_id);
CREATE INDEX IF NOT EXISTS idx_claims_wallet ON public.claims (wallet_address_lower);

-- ============================================================================
-- 5. GIVEAWAY_BANS (Per-Giveaway Anti-Fraud Bans ONLY — Never Global)
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.giveaway_bans (
    id BIGSERIAL PRIMARY KEY,
    giveaway_id BIGINT NOT NULL REFERENCES public.giveaways(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL,
    username TEXT,
    wallet_address_lower TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'MULTI_ACCOUNT_WALLET_REUSE',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_giveaway_bans_giveaway_user UNIQUE (giveaway_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_giveaway_bans_lookup ON public.giveaway_bans (giveaway_id, user_id);
CREATE INDEX IF NOT EXISTS idx_giveaway_bans_wallet ON public.giveaway_bans (giveaway_id, wallet_address_lower);

-- ============================================================================
-- 6. BOT_SETTINGS (Persistent Key-Value Bot Settings, e.g. Event Banner URL)
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.bot_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DROP TRIGGER IF EXISTS trg_bot_settings_updated_at ON public.bot_settings;
CREATE TRIGGER trg_bot_settings_updated_at
    BEFORE UPDATE ON public.bot_settings
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();
