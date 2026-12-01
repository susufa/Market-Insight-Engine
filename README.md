# Market Insight Engine (MIE)

> **Version:** `0.4.7` (Python `0.4.7` · Web `0.4.7`) · **License:** [MIT](LICENSE) · **Language:** [简体中文](README_CN.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.4.7-brightgreen" alt="Version v0.4.7">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. Project Overview

**Market Insight Engine (MIE)** is a local-first, modular stock market data acquisition, quantitative analytics, and model evaluation workspace built with FastAPI, Polars, DuckDB, SQLite WAL, LightGBM, and React 19.

* **Release `0.4.7`**: Final `0.4.x` capstone release — built-in compressed full-market A-share catalog seed (`5,580+` symbols in `src/acquisition/data/`), lightweight `stock_info_a_code_name()` -> BaoStock failover catalog refresh, virtualized `DataUpdateDialog` catalog list with `刷新名录`, SQLite placeholder Chinese name auto-repair & non-overwrite protection, Windows taskbar `AppUserModelID` + `WM_SETICON` branding (`desktop/assets/mie_icon.ico`), zero-token out-of-the-box local desktop/web access, zero-flash `CREATE_NO_WINDOW` subprocess guardrails, and root `MIE_Launcher.exe`.
* **Research Disclaimer**: All indicators, forecasts, and evaluation outputs are strictly for quantitative engineering and academic research. Nothing in this project constitutes financial or investment advice.

## 2. Web Terminal Preview (`v0.4.7`)

| Dark Slate Terminal (`terminal-dark.png`) | Warm Paper Light Theme (`terminal-light.png`) |
| :---: | :---: |
| ![Dark Terminal](docs/assets/screenshots/terminal-dark.png) | ![Light Terminal](docs/assets/screenshots/terminal-light.png) |

| Provider & Network Settings (`provider-settings.png`) | Acquisition Task Monitor (`task-progress.png`) |
| :---: | :---: |
| ![Provider Settings](docs/assets/screenshots/provider-settings.png) | ![Task Monitor](docs/assets/screenshots/task-progress.png) |

## 3. Key Features

* **Dark-First Dual-Theme Terminal (`web/`)**: React 19 + TypeScript + Vite 8 interface with Mossbeam dark (`#0A0C09`) and warm paper light themes, external CSP-compliant `theme-init.js`, React `ErrorBoundary`, localized error hints, Dual-Pane `DataUpdateDialog` (non-scrolling left time/pool/preflight config + 5.5-row scrollable fuzzy-search catalog & `#C8F135` checkboxes), enhanced `TaskDrawer` (pause/resume/retry-failed, `symbols_per_minute`, failed-item breakdown), and high-DPI canvas candlesticks + 80%/95% forecast uncertainty fans.
* **Decoupled Dual-Track Acquisition (`src/acquisition/`)**: Multi-source governance (`AKShareProvider`, `BaoStockProvider`) with configurable QPS/concurrency/interval limits, fast-lane daily market snapshot (`scope="all"`), slow-lane historical cold-start backfill (`listed_date`), `BarNormalizer` single-pass volume conversion, 5-way fuzzy security search (`symbol`/`name`/`en_name`/`pinyin_initials`/`industry`), SQLite WAL checkpoint resume/retry with SSE streams, SSRF-safe connectivity probes, multi-market `AcquisitionScheduler`, and 2021–2027 `TradingCalendar`.
* **Composite Hot/Cold Local Storage (`src/storage/`)**: 64-bucket ZSTD Parquet hot/cold tiering + bounded sequential `WriteQueue` + sandboxed DuckDB OLAP engine + SQLite WAL metadata (`schema_migrations` v1/v2/v3, `acquisition_checkpoints`, `watchlist`, `prediction_tasks`, `sector_constituents`, `trading_calendar`, and provenance audit logs).
* **Vectorized Technical Analytics (`src/analysis/`)**: Polars-computed `MA`, `EMA`, `MACD`, `RSI`, `KDJ`, `BOLL`, `ATR`, market breadth, dynamic SQLite-backed sector rotation, relative performance, `QFQ`/`HFQ` adjustments, and formula-safe CSV/JSON/Markdown exports.
* **Pluginized Predictor Contract (`src/models/`)**: Extensible `BasePredictor` interface (`mie.predictors` entry-point discovery), built-in `NaiveBaselinePredictor`, `MovingAverageLinearPredictor`, `LightGBMPredictor`, and `TemplateMomentumPredictor`, zero-pickle SHA-256 manifest verification, `FeaturePipeline(standardize=True)`, durable SQLite `prediction_tasks`, and unified 3-second cooldown throttling (`rate_limit_prediction`) across prediction & evaluation compute routes.
* **Unified `.cache/` & Clean Tooling (`scripts/clean_cache.py`)**: Virtualenvs, tool caches, logs, and runtime tokens stay strictly inside `.cache/` while preserving `data/` and `web/node_modules/`.

## 4. Quick Start

### Option A: Docker Compose

```bash
cp .env.example .env
# Optional: set MIE_API_TOKEN in .env (and MIE_HOST_PORT=18080 if 8000 is occupied)
docker compose up -d --build
```

Open `http://127.0.0.1:8000/ui/` once the container is healthy.

### Option B: Local Source Setup

1. **Create `.cache/.venv` (Python 3.11+) and install MIE**:
   > Clean source checkouts ship without virtual environments or pre-built frontend assets. All local virtual environments and rebuildable caches live under `.cache/` (never create a root `.venv/`).
   ```powershell
   # Windows PowerShell
   python -m venv .cache\.venv
   .\.cache\.venv\Scripts\Activate.ps1
   .\.cache\.venv\Scripts\python.exe -m pip install -e ".[dev,desktop]"
   Copy-Item .env.example .env
   ```
   ```bash
   # Linux / macOS
   python3 -m venv .cache/.venv
   source .cache/.venv/bin/activate
   .cache/.venv/bin/python -m pip install -e ".[dev]"
   cp .env.example .env
   ```

2. **Install & build frontend UI assets (`web/dist/`)**:
   ```bash
   cd web
   npm install
   npm run build
   cd ..
   ```

3. **Run Desktop App, local Web Server, or build portable launcher**:
   ```powershell
   # Run directly via .cache/.venv Python module (Windows Desktop App):
   .\.cache\.venv\Scripts\python.exe -m desktop.launcher
   # Console script (when venv is activated): mie-desktop
   # Headless Web-only embedded mode or quick desktop smoke check:
   .\.cache\.venv\Scripts\python.exe -m desktop.launcher --web-only
   .\.cache\.venv\Scripts\python.exe -m desktop.launcher --self-test

   # Optional: build thin launcher (MIE_Launcher.exe) or full portable Windows release:
   .\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --launcher-only
   .\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --skip-frontend-build

   # Or start FastAPI web server directly (requires `web/dist/` built in step 2)
   .\.cache\.venv\Scripts\python.exe -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   ```
   ```bash
   # Linux / macOS (or inside activated .cache/.venv)
   .cache/.venv/bin/python -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   # Console script alternative (when venv is activated): mie-api
   ```
   - Web Terminal: `http://127.0.0.1:8000/ui/` (preview desktop chrome via `?desktop=1`)
   - Health Probe: `http://127.0.0.1:8000/api/v1/system/health`
   - OpenAPI Docs (`development` only): `http://127.0.0.1:8000/docs`
   - Standalone CLI: `.cache/.venv/Scripts/python.exe -m acquisition.cli health` (or `mie-acquire health`)

## 5. Architecture & Directory Layout

```text
Market_Insight_Engine/
├── .github/                  # GitHub Actions CI (`ci.yml`) & tag release (`release.yml`)
├── config/                   # Typed Settings (`MIE_*` incl. `MIE_ACQ_*`), logging config & `custom_theme.css`
├── desktop/                  # Frameless fixed-aspect pywebview shell, AppUserModelID/WM_SETICON icon & thin stub
├── docs/assets/screenshots/  # Terminal UI screenshots
├── scripts/                  # `build_portable_release.py`, `clean_cache.py` & `benchmark_hdd_storage.py`
├── src/                      # Canonical src-layout backend packages
│   ├── acquisition/          # AKShare & BaoStock providers, offline A-share seed, scheduler, CLI & task manager
│   ├── analysis/             # Polars indicators, breadth, sectors, resampling & adjustments
│   ├── api/                  # FastAPI app factory, CSRF Origin check, rate limiter & `/api/v1/*` (incl. `/ml/status`)
│   ├── core/                 # Domain entities, 25 ErrorCodes, interfaces, log stream, security & version (`0.4.7`)
│   ├── models/               # Feature pipeline, leakage guard, predictors, registry & evaluator
│   ├── quality/              # Data quality validator & multi-market TradingCalendar (2021-2027)
│   └── storage/              # CompositeStorageEngine (Hot/Cold ZSTD Parquet + DuckDB + SQLite WAL v1-v4)
├── tests/                    # Curated offline unit & security test suites
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest frontend source
├── .dockerignore             # Docker build context exclusions
├── .env.example              # Portable environment configuration template
├── .gitattributes            # Cross-platform line-ending policy
├── .gitignore                # Excludes `.cache/`, `web/node_modules/`, `web/dist/`, `data/`, `logs/`, `*.exe`
├── Dockerfile                # Multi-stage Node 22 + Python 3.11-slim container build
├── docker-compose.yml        # One-command stack (`market-insight-engine:0.4.7`)
├── LICENSE                   # MIT License
├── MANIFEST.in               # Source distribution rules
├── pyproject.toml            # Packaging metadata (`0.4.7`), Ruff, Mypy & Pytest config
├── README.md                 # English documentation (this file)
└── README_CN.md              # Simplified Chinese documentation
```

## 6. Configuration Reference

All settings in `config/settings.py` load from environment variables first and `.env` second (`env_prefix="MIE_"`). Refer to [`.env.example`](.env.example).

| Variable | Type | Default | Sensitive | Description |
| :--- | :--- | :--- | :--- | :--- |
| `MIE_ENV` | `Literal` | `development` | No | `development` / `test` / `production` (unrecognized values become `unknown`, fail-closed) |
| `MIE_LOG_LEVEL` | `Literal` | `INFO` | No | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `MIE_ALLOW_MOCK_DATA` | `bool` | `false` | No | Allow synthetic/mock data in `development`/`test` only; forcibly `false` in `production`/`unknown` |
| `MIE_HOST` | `str` | `127.0.0.1` | No | HTTP bind address (`127.0.0.1` locally; `0.0.0.0` in containers) |
| `MIE_PORT` | `int` | `8000` | No | HTTP port (`1024`–`65535`) |
| `MIE_ALLOWED_HOSTS` | `list[str]` | `["127.0.0.1","localhost","testserver"]` | No | TrustedHost allowlist |
| `MIE_CORS_ORIGINS` | `list[str]` | `["http://localhost:5173", ...]` | No | Allowed browser origins |
| `MIE_TRUSTED_PROXIES` | `list[str]` | `[]` | No | Trusted reverse proxy IPs for right-most `X-Forwarded-For` extraction |
| `MIE_API_TOKEN` | `SecretStr` | *(optional)* | **Yes** | Legacy reserved token setting (not required since `0.4.7` open-local desktop/web mode) |
| `MIE_AUTH_REQUIRE_FOR_READS` | `bool` | `false` | No | Legacy reserved compatibility flag (`0.4.7` runs open-access on localhost) |
| `MIE_RATE_LIMIT_ENABLED` | `bool` | `true` | No | Enable sliding-window HTTP rate limiting |
| `MIE_RATE_LIMIT_WINDOW_SECONDS` | `int` | `60` | No | Rate-limit window length in seconds (`1`–`3600`) |
| `MIE_RATE_LIMIT_READ_MAX` | `int` | `120` | No | Max read requests per window |
| `MIE_RATE_LIMIT_HEAVY_MAX` | `int` | `20` | No | Max heavy analytics requests per window |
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
| `MIE_STORAGE_IO_PROFILE` | `Literal` | `auto` | No | Storage I/O profile (`hdd` / `ssd` / `auto`, prioritizing HDD protection) |
| `MIE_STORAGE_DISK_QUOTA_GB` | `float` | `20.0` | No | Soft local storage quota threshold in GB |
| `MIE_STORAGE_HOT_RETENTION_DAYS` | `int` | `30` | No | Hot-tier Parquet delta retention window in days (`1`–`3650`) |
| `MIE_STORAGE_COLD_BUCKET_COUNT` | `int` | `64` | No | Deterministic cold-tier hash bucket count (`16`–`128`) |
| `MIE_STORAGE_SQLITE_CACHE_MB` | `int` | `64` | No | SQLite page cache size in MB (`4`–`2048`) |
| `MIE_STORAGE_BATCH_COMMIT_SIZE` | `int` | `50` | No | Sequential write queue symbol batch threshold (`1`–`1000`) |
| `MIE_STORAGE_BATCH_FLUSH_SECONDS` | `float` | `2.0` | No | Sequential write queue max flush interval in seconds (`0.1`–`60.0`) |
| `MIE_STORAGE_WRITE_QUEUE_MAX_SIZE` | `int` | `512` | No | Bounded sequential write queue capacity with backpressure (`8`–`10000`) |
| `MIE_STORAGE_COMPACTION_COMPRESSION` | `Literal` | `zstd` | No | Parquet compression codec for tiered writes & compaction |
| `MIE_ACQ_PROVIDER_PRIORITY` | `list[str]` | `["akshare","baostock","tushare","custom"]` | No | Fast-lane acquisition provider priority chain |
| `MIE_ACQ_HISTORY_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","tushare","custom"]` | No | Slow-lane historical backfill provider priority chain |
| `MIE_ACQ_FETCH_CONCURRENCY` | `int` | `4` | No | Max concurrent per-symbol fetch tasks (`1`–`32`) |
| `MIE_ACQ_PROVIDER_QPS` | `float` | `2.0` | No | Global per-provider QPS cap (`0.1`–`50.0`) |
| `MIE_ACQ_MIN_REQUEST_INTERVAL_SECONDS` | `float` | `0.25` | No | Minimum request spacing in seconds (`0.0`–`30.0`) |
| `MIE_ACQ_MAX_RETRIES` | `int` | `3` | No | Max per-request retries before failover (`0`–`10`) |
| `MIE_ACQ_REQUEST_TIMEOUT_SECONDS` | `float` | `15.0` | No | Per-request timeout in seconds (`1.0`–`120.0`) |
| `MIE_ACQ_BATCH_WRITE_LIMIT` | `int` | `500` | No | Max bars batched per fast-lane write chunk (`1`–`10000`) |
| `MIE_ACQ_MAX_BACKFILL_YEARS` | `int` | `20` | No | Maximum historical backfill depth in years (`1`–`50`) |
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | No | Max entries per in-memory cache |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | No | Cache entry TTL in seconds |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | No | General worker pool hint |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | No | Max concurrent model training/eval workers (`1`–`8`) |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | No | Offloaded prediction timeout in seconds (`5.0`–`600.0`) |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | No | CPU scheduling guardrail (`10.0`–`100.0`) |
| `MIE_ENABLE_GPU` | `bool` | `false` | No | GPU feature flag |

## 7. Testing & Verification

```powershell
# Windows PowerShell (using `.cache\.venv`)
.\.cache\.venv\Scripts\python.exe -m pytest tests/ -m "not live" --no-cov
.\.cache\.venv\Scripts\python.exe -m ruff check src desktop tests config scripts
.\.cache\.venv\Scripts\python.exe -m mypy src desktop
.\.cache\.venv\Scripts\python.exe -m desktop.launcher --self-test

# Frontend TypeScript check, Vitest unit tests & production bundle
Set-Location web; npx tsc --noEmit; npm run test; npm run build; Set-Location ..
```

```bash
# Linux / macOS (inside activated `.cache/.venv`)
.cache/.venv/bin/python -m pytest tests/ -m "not live" --no-cov
.cache/.venv/bin/python -m ruff check src desktop tests config scripts
.cache/.venv/bin/python -m mypy src desktop
cd web && npx tsc --noEmit && npm run test && npm run build
```

## 8. License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE).
