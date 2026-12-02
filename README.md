# Multi-Admin Binance Web3 Giveaway Telegram Bot

Production-ready **Multi-Admin Auto-Payout BEP20 USDT Giveaway Bot** built with **Python (`aiogram 3.x`)**, **`FastAPI`**, **`web3.py`**, and **Supabase (`PostgreSQL`)** for **BNB Smart Chain (Chain ID 56)** using official **BEP20 USDT (`0x55d398326f99059ff775485246999027b3197955`)**.

---

## Project Structure

```text
binance-giveaway-bot/
├── bot/                     # Telegram bot (aiogram 3.x) handlers, FSM, inline keyboards, validators & QR
│   ├── handlers/
│   │   ├── start.py
│   │   ├── owner.py
│   │   ├── wallet.py
│   │   ├── giveaway_create.py
│   │   ├── giveaway_control.py
│   │   └── user_claim.py
│   ├── formatters.py
│   ├── instance.py
│   ├── keyboards.py
│   ├── middlewares.py
│   ├── qr_utils.py
│   ├── states.py
│   └── validators.py
├── web/                     # FastAPI server (/health, /webhook/telegram) & Binance Wallet Bridge
│   ├── app.py
│   └── templates/
│       └── connect_wallet.html
├── blockchain/              # BSC BEP20 USDT engine, @binance/agentic-wallet (baw) MPC & AES-256/JWT
│   ├── baw_service.py       # Real @binance/agentic-wallet CLI wrapper (QR pairing, session persistence, MPC)
│   ├── bsc_service.py
│   ├── constants.py
│   └── crypto.py
├── database/                # Supabase PostgreSQL schema, SQLAlchemy models, pool & atomic repository
│   ├── schema.sql
│   ├── models.py
│   ├── session.py
│   └── repository.py
├── utils/                   # Async-safe in-memory TTL cache for hot menu/admin/channel reads
│   └── cache.py
├── main.py                  # Unified FastAPI + Telegram Bot startup (webhook & polling modes)
├── config.py                # Environment configuration & Supabase URL sanitizer
├── requirements.txt         # Python dependencies
├── Dockerfile               # Production container (Railway & Render compatible)
├── Procfile                 # Process declaration
├── railway.json             # Railway Dockerfile build + /health check config
├── render.yaml              # Render Blueprint configuration
├── .env.example             # Environment variable template (safe placeholders only)
├── .gitignore               # Excludes .env, caches, venvs, and temp files
└── README.md
```

---

## Quick Setup & Deployment

### 1. Drag & Drop Upload to GitHub
1. Create a new **Private** (recommended) GitHub repository.
2. Click **Add file -> Upload files** on GitHub.
3. Select **only** the 5 folders (`bot/`, `web/`, `blockchain/`, `database/`, `utils/`) and the 11 root files (`main.py`, `config.py`, `requirements.txt`, `Dockerfile`, `.dockerignore`, `Procfile`, `railway.json`, `render.yaml`, `.env.example`, `.gitignore`, `README.md`) and drag them into GitHub.
4. Click **Commit changes**. Never upload a real `.env` file.

### 2. Initialize Supabase Database
1. Open your Supabase project -> **SQL Editor -> New Query**.
2. Paste the full contents of `database/schema.sql` and click **Run**.
3. Copy your Supabase PostgreSQL connection string (`DATABASE_URL`).

### 3. Configure Environment Variables (ONLY 4 Required on Render / Railway!)
Add just these **4 variables** in your Railway **Variables** tab or Render **Environment** tab:

| # | Variable | Accepted Aliases | Description |
|---|---|---|---|
| 1 | `BOT_TOKEN` | `TELEGRAM_BOT_TOKEN`, `TOKEN` | Telegram Bot Token from `@BotFather` |
| 2 | `OWNER_ID` | `ADMIN_ID`, `USER_ID` | Numeric Telegram User ID of the Bot Owner |
| 3 | `OWNER_USERNAME` | `ADMIN_USERNAME`, `USERNAME` | Owner's Telegram username (with or without `@`) |
| 4 | `DATABASE_URL` | `SUPABASE_DB_URL`, `POSTGRES_URL`, `POSTGRESQL_URL` | Supabase PostgreSQL connection URI |

> **Built-In Defaults (Zero Extra Config Needed):**
> - **Encryption & Session Secrets:** Deterministically derived inside `config.py` from `BOT_TOKEN` + `DATABASE_URL` (consistent across redeploys), or override via `MASTER_ENCRYPTION_KEY`.
> - **Public URL & Mode:** Auto-detected from `RENDER_EXTERNAL_URL` / `RAILWAY_PUBLIC_DOMAIN` (switches to `webhook` on HTTPS cloud automatically, `polling` locally).
> - **BSC Mainnet & BEP20 USDT:** Preconfigured to Chain ID `56`, official USDT `0x55d398326f99059ff775485246999027b3197955`, and multi-RPC public BSC fallbacks.
> - **Wallet Connect Bridge:** Works out-of-the-box with Binance Web3 Wallet / MetaMask / Trust Wallet browser providers (optional `WALLETCONNECT_PROJECT_ID` enables WalletConnect v2 QR modal too).

### 4. Deploy
- **Railway:** Create a new project from your GitHub repo -> Railway auto-detects `railway.json` & `Dockerfile`, binds `$PORT`, and monitors `/health`.
- **Render:** Click **New -> Blueprint** and select your GitHub repo (`render.yaml` configures Docker, `$PORT`, and `/health`).

### 5. UptimeRobot Keep-Alive Monitoring
1. Copy your public Railway/Render URL (e.g., `https://<your-app>.up.railway.app`).
2. In **UptimeRobot**, click **Add New Monitor** -> **HTTP(s)**:
   - **Friendly Name:** `Binance Giveaway Bot Health`
   - **URL (or IP):** `https://<your-app>.up.railway.app/health` *(supports both `GET` and `HEAD`; `/healthz` alias also supported)*
   - **Monitoring Interval:** `5 minutes`
3. Verify manually with `curl -i https://<your-app>.up.railway.app/health` or `curl -I https://<your-app>.up.railway.app/health`.
