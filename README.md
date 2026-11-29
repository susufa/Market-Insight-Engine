# Market Insight Engine (MIE)

> **Version:** `0.3.0` (Python `0.3.0` · Web `0.3.0`) · **License:** [MIT](LICENSE) · **Language:** [简体中文](README_CN.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.3.0-brightgreen" alt="Version v0.3.0">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. Project Overview

**Market Insight Engine (MIE)** is a local-first, modular stock market data acquisition, quantitative analytics, and model evaluation workspace built with FastAPI, Polars, DuckDB, SQLite WAL, LightGBM, and React 19.

* **Release Milestone (`0.3.0` GA)**: Production-ready containerization, dual-platform CI/CD, pluginized prediction contracts, SQLite V2 schema migrations, and dark-first interactive web terminal.
* **Research Disclaimer**: All indicators, forecasts, and evaluation outputs are strictly for quantitative engineering and academic research. Nothing in this project constitutes financial or investment advice.

## 2. Web Terminal Preview (`v0.3.0`)

| Dark Slate Terminal (`terminal-dark.png`) | Warm Paper Light Theme (`terminal-light.png`) |
| :---: | :---: |
| ![Dark Terminal](docs/assets/screenshots/terminal-dark.png) | ![Light Terminal](docs/assets/screenshots/terminal-light.png) |

| Provider & Network Settings (`provider-settings.png`) | Acquisition Task Monitor (`task-progress.png`) |
| :---: | :---: |
| ![Provider Settings](docs/assets/screenshots/provider-settings.png) | ![Task Monitor](docs/assets/screenshots/task-progress.png) |

## 3. Key Features

* **Dark-First Dual-Theme Terminal (`web/`)**: React 19 + TypeScript + Vite 8 interface with slate dark and warm paper light themes, external CSP-compliant `theme-init.js`, React `ErrorBoundary`, localized error hints, watchlist chips, and high-DPI canvas candlesticks + 80%/95% forecast uncertainty fans.
* **Decoupled Data Acquisition & Metadata Sync (`src/acquisition/`)**: `AKShareProvider` raw retrieval + `BarNormalizer` single-pass volume conversion, SQLite WAL task persistence with SSE progress streams, provider API settings & SSRF-safe connectivity probes, multi-market `AcquisitionScheduler`, 2025–2027 `TradingCalendar` + dynamic SQLite overrides, and `POST /api/v1/acquisition/metadata/sync`.
* **Composite Local Storage (`src/storage/`)**: Atomic Apache Parquet partitions + native sandboxed DuckDB OLAP engine + SQLite WAL metadata (`schema_migrations` v1/v2, `watchlist`, `prediction_tasks`, `sector_constituents`, `trading_calendar`, and audit logs).
* **Vectorized Technical Analytics (`src/analysis/`)**: Polars-computed `MA`, `EMA`, `MACD`, `RSI`, `KDJ`, `BOLL`, `ATR`, market breadth, dynamic SQLite-backed sector rotation (with watchlist fallback), relative performance, `QFQ`/`HFQ` adjustments, and formula-safe CSV/JSON/Markdown exports.
* **Pluginized Predictor Contract (`src/models/`)**: Extensible `BasePredictor` interface (`mie.predictors` entry-point discovery), built-in `NaiveBaselinePredictor`, `MovingAverageLinearPredictor`, and `LightGBMPredictor`, `TemplateMomentumPredictor`, zero-pickle SHA-256 manifest verification, `FeaturePipeline(standardize=True)` leak-free scaling, and durable SQLite `prediction_tasks`.
* **Unified `.cache/` & Clean Tooling (`scripts/`)**: Virtualenvs, caches, logs, and runtime tokens stay strictly inside `.cache/` (`scripts/clean_cache.py` preserves `data/` and `web/node_modules/`).

## 4. Quick Start

### Option A: Docker Compose (One-Command Deployment)

```bash
cp .env.example .env
# Optional: set MIE_API_TOKEN in .env (and MIE_HOST_PORT=18080 if 8000 is occupied)
docker compose up -d --build
```

Open `http://127.0.0.1:8000/ui/` once healthy. See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for Nginx HTTPS reverse-proxy setup.

### Option B: Local Source Setup

1. **Create a `.cache/venv` Python 3.11+ environment and install MIE**:
   ```powershell
   # Windows PowerShell
   python -m venv .cache\venv
   .\.cache\venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   Copy-Item .env.example .env
   ```
   ```bash
   # Linux / macOS
   python3 -m venv .cache/venv
   source .cache/venv/bin/activate
   pip install -e ".[dev]"
   cp .env.example .env
   ```

2. **Build frontend UI assets (`web/dist/`)**:
   ```bash
   cd web
   npm install
   npm ci
   npm run build
   cd ..
   ```

3. **Run local server & open Web Terminal**:
   ```bash
   uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   # Console script alternative: mie-api
   ```
   - Web Terminal: `http://127.0.0.1:8000/ui/`
   - Health Probe: `http://127.0.0.1:8000/api/v1/system/health`
   - OpenAPI Docs (`development` only): `http://127.0.0.1:8000/docs`
   - Standalone CLI: `python -m acquisition.cli health` (or `mie-acquire health`)

## 5. Documentation & Governance

| Document | Topic |
| :--- | :--- |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Layered Mermaid architecture, data lineage, plugin model & security boundaries |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Docker Compose, local deployment, port overrides & Nginx HTTPS + SSE config |
| [`docs/API.md`](docs/API.md) | Complete `/api/v1/*` endpoint catalog, auth/rate limits & 25 `ErrorCode` mappings |
| [`docs/CUSTOM_MODEL_GUIDE.md`](docs/CUSTOM_MODEL_GUIDE.md) | Implementing & registering custom `BasePredictor` plugins via `mie.predictors` |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Local dev setup, `.cache/` conventions, pre-commit quality gates & commit rules |
| [`SECURITY.md`](SECURITY.md) | Vulnerability disclosure channel, response SLA & defensive guarantees |
| [`CHANGELOG.md`](CHANGELOG.md) | Detailed `0.3.0` release notes |
| [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) | Community Code of Conduct (Contributor Covenant v2.1) |

## 6. Architecture & Directory Layout

```text
Market_Insight_Engine/
├── .github/                  # Dual-platform CI/CD workflows & Issue/PR templates
├── config/                   # Typed Settings (pydantic-settings MIE_*) and logging config
├── data/                     # Local persistent Parquet/DuckDB/SQLite data & models (gitignored)
├── docs/                     # Architecture, Deployment, API, Custom Model guides & screenshots
├── scripts/                  # Cache cleanup (`clean_cache.py`), benchmarks & screenshot capture
├── src/                      # Canonical src-layout backend packages
│   ├── acquisition/          # Market data providers, normalizer, scheduler, CLI & task manager
│   ├── analysis/             # Polars indicators, breadth, sectors, resampling & adjustments
│   ├── api/                  # FastAPI app factory, Bearer auth, rate limiter & `/api/v1/*`
│   ├── core/                 # Domain entities, 25 ErrorCodes, interfaces, security & version
│   ├── models/               # Feature pipeline, leakage guard, predictors, registry & evaluator
│   ├── quality/              # Data quality validator & multi-market TradingCalendar (2021-2027)
│   └── storage/              # CompositeStorageEngine (Parquet + DuckDB + SQLite WAL v1/v2)
├── tests/                    # Offline unit, integration & security suites
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest frontend
├── .cache/                   # Unified rebuildable caches (venv, pytest, mypy, ruff, vite, logs, runtime)
├── .dockerignore             # Minimal context exclusions for container builds
├── .env.example              # Portable environment configuration template
├── Dockerfile                # Multi-stage Node 22 + Python 3.11-slim container build
├── docker-compose.yml        # One-command stack with persistent `./data` mount & healthcheck
├── pyproject.toml            # Packaging metadata (`0.3.0`), dependencies, Ruff, Mypy & Pytest
├── CHANGELOG.md              # Release history
├── CONTRIBUTING.md           # Contributor guidelines
├── CODE_OF_CONDUCT.md        # Community standards
├── LICENSE                   # MIT License
├── SECURITY.md               # Security policy & disclosure process
├── README.md                 # English documentation (this file)
└── README_CN.md              # Simplified Chinese documentation
```

## 7. Configuration Reference

All settings in `config/settings.py` load from process environment variables first and `.env` second (`env_prefix="MIE_"`). Refer to [`.env.example`](.env.example).

| Variable | Type | Default | Sensitive | Description |
| :--- | :--- | :--- | :--- | :--- |
| `MIE_ENV` | `Literal` | `development` | No | `development` / `test` / `production` (unrecognized values become `unknown`, fail-closed) |
| `MIE_LOG_LEVEL` | `Literal` | `INFO` | No | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `MIE_ALLOW_MOCK_DATA` | `bool` | `false` | No | Allow synthetic/mock data in `development`/`test` only; forcibly `false` in `production`/`unknown` |
| `MIE_HOST` | `str` | `127.0.0.1` | No | HTTP bind address (loopback recommended locally; `0.0.0.0` in containers) |
| `MIE_PORT` | `int` | `8000` | No | HTTP port (`1024`–`65535`) |
| `MIE_ALLOWED_HOSTS` | `list[str]` | `["127.0.0.1","localhost","testserver"]` | No | TrustedHost allowlist |
| `MIE_CORS_ORIGINS` | `list[str]` | `["http://localhost:5173", ...]` | No | Allowed browser origins |
| `MIE_TRUSTED_PROXIES` | `list[str]` | `[]` | No | Trusted reverse proxy IPs for right-most `X-Forwarded-For` extraction |
| `MIE_API_TOKEN` | `SecretStr` | *(auto)* | **Yes** | Static Bearer token; blank generates ephemeral `.cache/runtime/api_token` |
| `MIE_AUTH_REQUIRE_FOR_READS` | `bool` | `false` | No | Enforce auth on read endpoints in dev/test too (always `true` in `production`/`unknown`) |
| `MIE_RATE_LIMIT_ENABLED` | `bool` | `true` | No | Enable sliding-window HTTP rate limiting |
| `MIE_RATE_LIMIT_WINDOW_SECONDS` | `int` | `60` | No | Rate-limit window length in seconds (`1`–`3600`) |
| `MIE_RATE_LIMIT_READ_MAX` | `int` | `120` | No | Max read requests per window |
| `MIE_RATE_LIMIT_HEAVY_MAX` | `int` | `20` | No | Max heavy analytics/forecast requests per window |
| `MIE_RATE_LIMIT_WRITE_MAX` | `int` | `10` | No | Max state-mutating requests per window |
| `MIE_RATE_LIMIT_AUTH_FAIL_MAX` | `int` | `10` | No | Max auth failures before temporary lockout |
| `MIE_RATE_LIMIT_PREDICTION_COOLDOWN_SECONDS` | `int` | `3` | No | Unified per-client cooldown across prediction compute & evaluation endpoints (`1`–`3600`s) |
| `MIE_MAX_TASK_SYMBOLS` | `int` | `100` | No | Max symbols per acquisition batch (`1`–`500`) |
| `MIE_MAX_HISTORY_RANGE_DAYS` | `int` | `7300` | No | Max date range span in days (`1`–`10950`) |
| `MIE_MAX_BARS_LIMIT` | `int` | `5000` | No | Max bars returned per query (`1`–`10000`) |
| `MIE_MAX_BREADTH_SYMBOLS` | `int` | `5000` | No | Max symbols in breadth scan (`1`–`10000`) |
| `MIE_DATA_ROOT` | `Path` | `./data` | No | Persistent storage directory |
| `MIE_CACHE_ROOT` | `Path` | `./.cache` | No | Unified rebuildable cache, log & ephemeral runtime directory |
| `MIE_META_DB_PATH` | `Path \| None` | *(empty)* | No | Custom SQLite metadata DB path (defaults to `${MIE_DATA_ROOT}/meta.db`) |
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | No | Max entries per in-memory cache |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | No | Cache entry TTL in seconds |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | No | General worker pool hint |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | No | Max concurrent model training/eval workers (`1`–`8`) |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | No | Offloaded prediction timeout in seconds (`5.0`–`600.0`) |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | No | CPU scheduling guardrail (`10.0`–`100.0`) |
| `MIE_ENABLE_GPU` | `bool` | `false` | No | GPU feature flag |

## 8. Testing & Verification

```bash
# Backend offline regression, lint & strict typing
pytest tests/ -m "not live" --no-cov
ruff check src tests config scripts
mypy src

# Frontend TypeScript check, Vitest unit tests & production bundle
cd web && npx tsc --noEmit && npm run test && npm run build
```

## 9. License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE).
