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
├── blockchain/              # BSC BEP20 USDT balance checker, nonce-safe payouts & AES-256/JWT crypto
│   ├── bsc_service.py
│   ├── constants.py
│   └── crypto.py
├── database/                # Supabase PostgreSQL schema, SQLAlchemy models, pool & atomic repository
│   ├── schema.sql
│   ├── models.py
│   ├── session.py
│   └── repository.py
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
3. Select **only** the 4 folders (`bot/`, `web/`, `blockchain/`, `database/`) and the 10 root files (`main.py`, `config.py`, `requirements.txt`, `Dockerfile`, `Procfile`, `railway.json`, `render.yaml`, `.env.example`, `.gitignore`, `README.md`) and drag them into GitHub.
4. Click **Commit changes**. Never upload a real `.env` file.

### 2. Initialize Supabase Database
1. Open your Supabase project -> **SQL Editor -> New Query**.
2. Paste the full contents of `database/schema.sql` and click **Run**.
3. Copy your Supabase PostgreSQL connection string (`DATABASE_URL`).

### 3. Configure Environment Variables (Railway or Render)
Set these variables in your Railway **Variables** tab or Render **Environment** tab (see `.env.example` for defaults):

| Variable | Description |
|---|---|
| `BOT_TOKEN` | Telegram Bot Token from `@BotFather` |
| `OWNER_ID` | Your numeric Telegram User ID |
| `OWNER_USERNAME` | Your Telegram username (without `@`) |
| `DATABASE_URL` | Supabase PostgreSQL connection URI |
| `APP_DOMAIN` | Your Railway/Render public HTTPS URL (e.g., `https://your-app.up.railway.app`) |
| `RUN_MODE` | `webhook` for Railway/Render production (`polling` for local dev) |
| `MASTER_ENCRYPTION_KEY` | Random 32+ char secret for AES-256-GCM key encryption |
| `JWT_SECRET_KEY` | Random 32+ char secret for single-use wallet connect tokens |
| `WEBHOOK_SECRET` | Random 32+ char secret for Telegram webhook header validation |
| `WALLETCONNECT_PROJECT_ID` | Optional Reown/WalletConnect v2 Project ID |

Generate strong secrets locally with:
```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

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
