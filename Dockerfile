FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    BAW_BIN_PATH=/opt/baw/node_modules/@binance/agentic-wallet/dist/index.js \
    BAW_SESSION_ROOT=/tmp/baw-sessions

WORKDIR /app

# Install system dependencies + Node.js 20 LTS (required for @binance/agentic-wallet CLI)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    curl \
    gnupg \
    libpq-dev \
    libjpeg62-turbo-dev \
    zlib1g-dev \
    libsecret-1-0 \
    libsecret-1-dev \
    pkg-config \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

# Install @binance/agentic-wallet (baw) CLI into /opt/baw and ensure non-root read/exec permissions
RUN mkdir -p /opt/baw && cd /opt/baw \
    && npm init -y >/dev/null 2>&1 \
    && npm install --omit=dev @binance/agentic-wallet@1.12.0 \
    && npm cache clean --force \
    && chmod -R a+rX /opt/baw \
    && test -f "$BAW_BIN_PATH"

# Install Python dependencies and verify zero dependency conflicts at build time
COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt \
    && pip check

COPY . .

# Run as non-root user with writable /tmp/baw-sessions for per-admin isolated baw sessions
RUN useradd -m -u 10001 botuser \
    && mkdir -p /tmp/baw-sessions \
    && chown -R botuser:botuser /app /tmp/baw-sessions
USER botuser

# Sanity-check Node + baw CLI accessibility as non-root botuser
RUN node --version && test -r "$BAW_BIN_PATH"

EXPOSE 8000

# Dynamically binds to $PORT on Railway and Render
CMD ["python", "main.py"]
