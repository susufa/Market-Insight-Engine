# Market Insight Engine (`0.3.0`) — Deployment Guide

## 1. Option A: Docker Compose One-Command Deployment (Recommended for Containers)

### Prerequisites

- Docker Engine & Docker Compose v2 (`docker compose version`)
- Copy configuration template: `cp .env.example .env` (set a strong random `MIE_API_TOKEN` for non-ephemeral container restarts)

### Start the Stack

```bash
docker compose up -d --build
```

Key behaviors configured in [`docker-compose.yml`](../docker-compose.yml) and [`Dockerfile`](../Dockerfile):

- **Multi-stage Build**: Stage 1 (`node:22-alpine`) compiles React 19 UI to `/build/web/dist`; Stage 2 (`python:3.11-slim`) installs `libgomp1` (required by LightGBM on slim Debian), installs the package, runs as non-root user `mie` (UID `10001`), and exposes port `8000`.
- **Persistent Data Separation**: `./data` mounts to `/app/data` (Parquet, DuckDB, `meta.db`, trained artifacts), separate from `/app/.cache`.
- **Port Conflict Override**: If host port `8000` is already in use, set `MIE_HOST_PORT=18080` and include the external origin in `MIE_CORS_ORIGINS`:

```powershell
# PowerShell example on alternate host port 18080
$env:MIE_HOST_PORT="18080"
$env:MIE_CORS_ORIGINS='["http://127.0.0.1:18080","http://localhost:18080"]'
$env:MIE_API_TOKEN="replace-with-strong-random-token"
docker compose up -d --build
```

Verify health:

```bash
curl -fsS http://127.0.0.1:${MIE_HOST_PORT:-8000}/api/v1/system/health
```

> **Note**: In `MIE_ENV=production` (the default in `docker-compose.yml`), all read and write endpoints except `/api/v1/system/health`, `/api/v1/system/auth-status`, and static `/ui/` require `Authorization: Bearer <MIE_API_TOKEN>`.

---

## 2. Option B: Local Source Deployment (Windows / Linux)

### Backend Setup

```bash
python3 -m venv .cache/venv
# Windows: .\.cache\venv\Scripts\Activate.ps1
source .cache/venv/bin/activate
pip install .
cp .env.example .env
```

### Build Frontend Bundle

```bash
cd web
npm install
npm ci
npm run build
cd ..
```

### Start Server

```bash
uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
```

Access the UI at `http://127.0.0.1:8000/ui/`.

---

## 3. Production HTTPS Reverse Proxy (Nginx Example)

When exposing MIE beyond `127.0.0.1` over TLS:

1. Keep MIE bound strictly to loopback (`MIE_HOST=127.0.0.1`, `MIE_PORT=8000`).
2. Configure `MIE_TRUSTED_PROXIES=["127.0.0.1"]` (or exact proxy host IP) so right-most `X-Forwarded-For` IP extraction works accurately without allowing clients to spoof rate-limit buckets.
3. Add your public HTTPS origin to `MIE_CORS_ORIGINS` and domain to `MIE_ALLOWED_HOSTS`.
4. Disable proxy buffering on SSE endpoints (`/api/v1/acquisition/tasks/*/events`).

```nginx
server {
    listen 443 ssl http2;
    server_name mie.example.com;

    ssl_certificate     /etc/letsencrypt/live/mie.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/mie.example.com/privkey.pem;
    ssl_protocols       TLSv1.2 TLSv1.3;

    client_max_body_size 8m;

    # SSE real-time acquisition progress stream (must disable buffering)
    location ~ ^/api/v1/acquisition/tasks/[^/]+/events$ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

### Multi-Worker Rate Limiting Caveat

Built-in sliding-window rate limiting (`api.rate_limit`) and in-memory execution queues run **per process**. Run Uvicorn with a single worker (`--workers 1`) paired with bounded `MIE_PREDICTION_MAX_CONCURRENCY` when using local SQLite/DuckDB files, or place shared Redis/edge rate limiting at Nginx/API-Gateway level if running multiple replicas.
