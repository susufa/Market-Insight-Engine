# Market Insight Engine (MIE)

> **Version:** `0.7.7` (Python `0.7.7` · Web `0.7.7`) · **License:** [MIT](LICENSE) · **Language:** [简体中文](README_CN.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.7.7-brightgreen" alt="Version v0.7.7">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. Project Overview

**Market Insight Engine (MIE)** is a local-first, modular stock market data acquisition, quantitative analytics, model evaluation, authoritative AI news synthesis, and private portfolio accounting workbench built with FastAPI, Polars, DuckDB, SQLite WAL, LightGBM, pywebview, and React 19.

* **Release `0.7.7`**: `0.7.x` Privacy/Security Canary Audit, Offline Graceful Degradation, Navigation Order Calibration (`Analytics -> News -> Portfolio -> Logs`), 18-Cell Full-Matrix Regression & Green Portable Release (`Market_Insight_Engine_v0.7.7_win64_portable.zip`) — added `tests/unit/test_security_privacy_audit_077.py` auditing canary API keys & private portfolio secrets across rotating disk logs, SSE ring buffer, diagnostic `.zip`/`.txt` exports, masked config APIs, `422` search/local blocks, and total offline fallback; swapped `MossbeamLayout.tsx` rail order (`Analytics & Forecast -> Live News -> Portfolio -> Logs`); updated `UPGRADE.md` for seamless SQLite V7->V10 upgrades; passed 18-cell (`3 locales × 2 themes × 3 resolutions: 1600×960 / 2560×1440 / 3840×2160`) CDP inspection and cleanroom portable bundle hot-swap verification.
* **Release `0.7.6`**: Personal Portfolio Visual Dashboard, Concentration Risk Soft Alerts, 3-Pillar AI Portfolio Health Brief & Precision Window Controls.
* **Release `0.7.5.5`**: News AI Error Triage, Centered Scrollable Settings Modal, Preset Configured Badges, Dual-LLM Hard-Cancel Failover, Minimal Source Root `.exe` Self-Build Calibration & Complete Documentation Sync.
* **Release `0.7.5`**: Local Private Portfolio Ledger (`Decimal` Double-Entry Engine + SQLite V9), Smart Domestic-Direct / Overseas-Proxy Split & Keyless `AIHOT` AI News Provider — added `src/core/network_proxy.py` (`is_domestic_direct_host`, `resolve_httpx_proxy_kwargs` forcing `trust_env=False, proxy=None` on domestic hosts like `cls.cn`/`sina.com.cn`/`aihot.news`/`api.deepseek.com`/`dashscope.aliyuncs.com` while auto-proxying overseas endpoints); added keyless `AIHotNewsProvider` (`src/news/providers/aihot_provider.py`, gzip/br compression, `ETag` `304`, >= 60s throttle & `429`/`566`/`567` backoff); upgraded SQLite WAL to Schema V9 (`portfolio_accounts`, `portfolio_trades`, `portfolio_positions` stored as exact decimal strings); implemented pure `decimal.Decimal` `PortfolioLedgerEngine` (`src/portfolio/`, chronological `CASH_IN`/`CASH_OUT`/`BUY`/`SELL`/`DIVIDEND` replay, oversell HTTP `422` guard, zero-residue position closeouts, multi-currency `FxRateService` conversion & risk exposure allocations); and exposed `/api/v1/portfolio/{accounts,trades,summary,export}` REST & CSV/JSON backup endpoints.
* **Release `0.7.4`**: AI News Credibility / Materiality / Price-Reaction Engine, Zero-Duplicate Cache & Chart Event Markers — implemented `NewsAIAnalyzer` & `PriceReactionExtractor` (`src/news/analyzer.py`, SQLite `news_analyses` persistence, timezone-aligned `T-1`/`T0`/`T+1` returns + 20-day volume ratio extraction), `GET /api/v1/news/{news_id}/analysis`, `POST /api/v1/news/{news_id}/analyze`, `POST /api/v1/news/brief`, `GET /api/v1/news/events`, and K-line Chart event markers.
* **Release `0.7.3`**: Standalone Live Authoritative News Workspace & Zero-Friction Dual API Onboarding (`web/src/components/NewsPage.tsx` & `NewsLlmSettingsModal.tsx`).
* **Release `0.7.2`**: Unified Cloud LLM Gateway (`src/llm/`), Strict Secret Redaction (`register_sensitive_secret` + `sanitize_log_text`), Reserved Local Stub & `1D` Short-Horizon Forecast (`1D`/`5D`/`10D`/`20D`).
* **Release `0.7.1`**: Authoritative Direct News Adapters (`Finnhub`, `AlphaVantage`, `Marketaux`, `ChineseFinanceWireProvider`, `AuthoritativeFeedProvider`) & SQLite Schema V8.
* **Release `0.6.1`–`0.6.8`**: Global 6-market feeds (`CN`/`HK`/`US`/`TW`/`JP`/`KR`), full exchange catalog sync, 6-currency FX, rolling intraday K-line store (`1m`–`60m` + VWAP), 29-feature causal quant pipeline (`QuantFeaturePipeline` + `LeakageGuard`), 7-family zero-pickle predictors, Conformal 80%/95% calibration, `WalkForwardArena`, dynamic `EnsembleQuantPredictor`, Python/ONNX plugin SDK ([docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)), and green portable Windows bundles.
* **Research Disclaimer**: All indicators, forecasts, and evaluation outputs are strictly for quantitative engineering and academic research. Nothing in this project constitutes financial or investment advice.

## 2. Web Terminal Preview (`v0.6.8`)

| Dark Slate Terminal (`terminal-dark.png`) | Warm Paper Light Theme (`terminal-light.png`) |
| :---: | :---: |
| ![Dark Terminal](docs/assets/screenshots/terminal-dark.png) | ![Light Terminal](docs/assets/screenshots/terminal-light.png) |

| Provider & Network Settings (`provider-settings.png`) | Acquisition Task Monitor (`task-progress.png`) |
| :---: | :---: |
| ![Provider Settings](docs/assets/screenshots/provider-settings.png) | ![Task Monitor](docs/assets/screenshots/task-progress.png) |

## 3. Feature Panorama (`v0.7.7`) & Dependency Stack

### 3.1 Core Capabilities
* **Global 6-Market Real-Time Data, Full Exchange Catalogs & 6-Currency FX (`src/acquisition/`, `src/core/`)**: Supports `CN`, `HK`, `US`, `TW`, `JP`, and `KR` real-market feeds via `BaoStockProvider`, `AKShareProvider` (with Sina heterogeneous failover on EastMoney circuit-breaker), and `YahooFinanceProvider`; bundles offline A-share + global catalog seeds (`5,580+` CN / `167` global), live exchange catalog sync (NASDAQ Trader / SEC EDGAR / TWSE / TPEx), online symbol search (`resolve`/`register`), 6-slot customizable TopBar indices, and 4-tier `FxRateService` (`CNY`/`USD`/`HKD`/`TWD`/`JPY`/`KRW`).
* **HDD-Friendly Intraday K-Line Engine & Vectorized Analytics (`src/storage/`, `src/analysis/`)**: 64-bucket ZSTD hot/cold Parquet + DuckDB OLAP + SQLite WAL (Schema V1–V9) + sequential `WriteQueue` + `30s` read cache; dedicated `IntradayHotStore` (`1m`/`5m`/`15m`/`30m`/`60m`, `data/parquet/intraday/`, LRU bounded) with session-reset Polars VWAP, `MA`/`EMA`/`MACD`/`RSI`/`KDJ`/`BOLL`/`ATR`, market breadth, sector rotation, `QFQ`/`HFQ` adjustments, and formula-safe exports.
* **29-Feature Anti-Leakage Quant Pipeline, 7 Families, Dynamic Ensemble & Plugin SDK (`src/models/`)**: Causal `QuantFeaturePipeline` (`0.6.5.v1`) guarded by `LeakageGuard` (`gap >= horizon`, prefix invariance `< 1e-12`); single-concurrency `TrainingTaskManager`; 7 zero-pickle predictors (`lightgbm`, `xgboost`, `hist_gbm`, `catboost` fallback, `ridge`, `elasticnet_vol`, `ets_arima`), Conformal 80%/95% calibration across `1D`/`5D`/`10D`/`20D`, same-footprint `WalkForwardArena`, `EnsembleQuantPredictor`, and sandboxed Python / optional `ONNX` custom plugin SDK ([docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)).
* **Authoritative Direct News, Smart Network Split & Dual-LLM Failover (`src/news/`, `src/llm/`)**: Keyless `ChineseFinanceWireProvider` (CLS/Sina), `AuthoritativeFeedProvider` (XXE-safe RSS/Atom), `AIHotNewsProvider` (`ETag` incremental cache), and keyed `Finnhub`/`AlphaVantage`/`Marketaux`; `src/core/network_proxy.py` keeps domestic financial/news/LLM hosts proxy-free while routing overseas endpoints via `MIE_PROXY_URL` or system proxy; `FailoverCloudLLMClient` performs `asyncio.wait_for` hard cancellation on primary model timeout/error to switch seamlessly to a fallback Cloud LLM, powers 5-dimensional AI analysis & daily briefs with SQLite cache deduplication, and draws `P0`/`P1` event markers on ChartWorkspace.
* **Local Private `Decimal` Portfolio Ledger (`src/portfolio/`)**: Exclusive local SQLite V9 accounts, chronological trades/dividends/cash flows, zero-float `decimal.Decimal` accounting, oversell `HTTP 422` guards, and sanitized CSV/JSON backups (never logged or transmitted).
* **Matte Dual-Theme Terminal & Native Desktop Shell (`web/`, `desktop/`)**: Pure black (`#000000`/`#C8F135`) & warm paper (`#F7F5F0`/`#E86A24`) themes, zero `backdropFilter`, strict CSP (`script-src 'self'`), `zh-CN`/`zh-TW`/`en-US` i18n, and frameless `pywebview` desktop windowing (`MIE_Launcher.exe` & `python -m desktop`).

### 3.2 Dependencies & Tech Stack (`pyproject.toml` & `web/package.json`)

| Layer | Category | Packages | Purpose |
| :--- | :--- | :--- | :--- |
| **Python Core** | Web & API | `fastapi>=0.115`, `uvicorn[standard]>=0.30`, `pydantic>=2.9`, `pydantic-settings>=2.5` | Async REST/SSE engine, typed settings (`MIE_*`) |
| **Python Core** | Storage & OLAP | `numpy>=1.26`, `pandas>=2.0`, `polars>=1.12`, `pyarrow>=17`, `duckdb>=1.1`, `aiosqlite>=0.20` | Parquet columnar storage, DuckDB queries, SQLite WAL V1–V9 |
| **Python Core** | Market & HTTP | `akshare>=1.14`, `baostock>=0.8.9`, `yfinance>=0.2.50`, `httpx>=0.27` | Multi-market feeds, FX rates, Cloud LLM & direct news HTTP |
| **Python Core** | Quant & ML | `scikit-learn>=1.4`, `lightgbm>=4.3`, `xgboost>=2.1`, `scipy>=1.12` | Multi-family forecasting, calibration & arena benchmarks |
| **Python Core** | Desktop & Utils | `pywebview>=5.3`, `cachetools>=5.5`, `rich>=13.9`, `python-dotenv>=1.0`, `tzdata>=2024.1` | Native WebView2 windowing, caches, IANA timezones, console logging |
| **Optional Extras** | Root `.exe` Build (`[build]`) | `pyinstaller>=6.0`, `pillow>=10.0` | Compile `MIE_Launcher.exe` & SVG-to-ICO icon (`pip install -e ".[build]"`) |
| **Optional Extras** | Inference / Dev (`[onnx]`, `[dev]`, `[gpu]`) | `onnxruntime>=1.19`; `pytest>=8.3,<9.0`, `pytest-asyncio`, `pytest-cov`, `ruff>=0.7`, `mypy>=1.12`; `torch>=2.5` | Optional ONNX model plugins, automated test/lint gates, optional GPU extra |
| **Frontend (`web/`)** | Runtime & UI | `react@^19.3.1`, `react-dom@^19.3.1`, `lucide-react@^1.72.0` | High-DPI financial terminal & pure matte icon system |
| **Frontend (`web/`)** | Toolchain & Test | `vite@^8.3.8`, `typescript@^7.0.2`, `tailwindcss@^4.3.5`, `@tailwindcss/vite`, `@vitejs/plugin-react`, `vitest@^5.1.2` | Strict TypeScript, CSP-compliant production bundle & unit tests |

## 4. Quick Start & Minimal Source Self-Build Guide

### Option A: Minimal Source Setup -> Build Root `MIE_Launcher.exe` (Recommended on Windows)

> Clean GitHub source archives ship without `.cache/.venv/`, `web/dist/`, or prebuilt binaries. All virtual environments stay under `.cache/.venv` (never create a root `.venv/`). Running `--launcher-only` builds `MIE_Launcher.exe` **exclusively in your project root directory** and never touches your Windows Desktop.

1. **Create `.cache\.venv` and install core + desktop + `.exe` build dependencies**:
   ```powershell
   # Windows PowerShell (inside project root)
   python -m venv .cache\.venv
   .\.cache\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.cache\.venv\Scripts\python.exe -m pip install -e ".[build]"
   # Optional: include dev lint/test tools -> pip install -e ".[dev,build]"
   # China mirror tip: add `-i https://pypi.tuna.tsinghua.edu.cn/simple`
   Copy-Item .env.example .env
   ```
   ```bash
   # Linux / macOS
   python3 -m venv .cache/.venv
   .cache/.venv/bin/python -m pip install -e ".[dev]"
   cp .env.example .env
   ```

2. **Install Node dependencies and compile frontend static assets (`web/dist/`)**:
   ```powershell
   Set-Location web
   npm install
   # China mirror tip: npm install --registry=https://registry.npmmirror.com
   npm run build
   Set-Location ..
   ```

3. **Compile root `MIE_Launcher.exe`, run self-test & launch**:
   ```powershell
   # Compile MIE_Launcher.exe strictly inside project root (reuses web/dist built in step 2):
   .\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --launcher-only --skip-frontend-build

   # Verify native launcher & window geometry, then start the app:
   .\MIE_Launcher.exe --self-test
   .\MIE_Launcher.exe
   ```

4. **Alternative Launch Modes (Direct Python Desktop / Web Server)**:
   ```powershell
   # Direct Python module desktop window (equivalent to MIE_Launcher.exe):
   .\.cache\.venv\Scripts\python.exe -m desktop
   .\.cache\.venv\Scripts\python.exe -m desktop --self-test
   .\.cache\.venv\Scripts\python.exe -m desktop --web-only

   # Standalone FastAPI server (open http://127.0.0.1:8000/ui/):
   .\.cache\.venv\Scripts\python.exe -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   ```
   ```bash
   # Linux / macOS
   .cache/.venv/bin/python -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   ```

   **Troubleshooting Quick Reference**:
   * `Missing build dependencies (pyinstaller / pillow)`: run `.\.cache\.venv\Scripts\python.exe -m pip install -e ".[build]"`.
   * `Missing web/dist/`: run `cd web && npm install && npm run build && cd ..` before starting the backend or launcher.
   * **Proxy / LLM connectivity**: domestic models (`DeepSeek`, `DashScope`, `Zhipu`) and domestic news (`cls.cn`, `aihot.news`) bypass system proxies automatically (`trust_env=False`); overseas endpoints (`Gemini`, `OpenAI`, `Yahoo`) use your system proxy or `MIE_PROXY_URL`, or automatically fail over to your configured fallback model when unavailable/slow.

### Option B: Docker Compose

```bash
cp .env.example .env
docker compose up -d --build
```
Open `http://127.0.0.1:8000/ui/` once healthy.

## 5. Architecture & Directory Layout

```text
Market_Insight_Engine/
├── .github/                  # GitHub Actions CI (`ci.yml`) & tag release (`release.yml`)
├── config/                   # Typed Settings (`MIE_*` incl. `MIE_ACQ_*`), logging config & `custom_theme.css`
├── desktop/                  # Frameless pywebview shell (`__main__.py`, `launcher.py`, `launcher_stub.py`, `mie_icon.ico`)
├── docs/assets/screenshots/  # Terminal UI screenshots
├── scripts/                  # `build_portable_release.py`, `clean_cache.py` & `benchmark_hdd_storage.py`
├── src/                      # Canonical src-layout backend packages
│   ├── acquisition/          # AKShare, BaoStock & YahooFinance adapters, CN+Global offline seeds (`global_catalog_seed.json.gz`), task manager & CLI
│   ├── analysis/             # Polars indicators, breadth, sectors, resampling & adjustments
│   ├── api/                  # FastAPI app factory, CSRF Origin check, rate limiter & `/api/v1/*`
│   ├── core/                 # Domain entities, ErrorCodes + `LLMGatewayError`, log stream, security, market profiles, fx_service, smart network proxy & version (`0.7.7`)
│   ├── llm/                  # Cloud OpenAI-compatible gateway, `FailoverCloudLLMClient`, dual-slot owner-ACL vault & secret sanitization
│   ├── models/               # Causal feature pipeline (`0.6.5.v1`), 7-family + Ensemble + Plugin SDK/ONNX predictors, conformal calibration & Walk-Forward Arena
│   ├── news/                 # Authoritative direct news providers (`aihot` + 5 core), 5-dim AI analyzer & price-reaction extractor, local secret vault
│   ├── portfolio/            # Local-only private capital accounts, trade replay, exact `decimal.Decimal` valuation, concentration/TP-SL risk alerts & AI Health Brief
│   ├── quality/              # Data quality validator & multi-market TradingCalendar (2021-2027)
│   └── storage/              # CompositeStorageEngine (Hot/Cold ZSTD Parquet + DuckDB + SQLite WAL v1-v10)
├── tests/                    # Offline unit, security, failover & release-readiness test suites
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest frontend (`0.7.7`)
├── .dockerignore             # Docker build context exclusions
├── .env.example              # Portable environment configuration template
├── .gitattributes            # Cross-platform line-ending policy
├── .gitignore                # Excludes `.cache/`, `web/node_modules/`, `web/dist/`, `data/`, `logs/`, `*.exe`
├── Dockerfile                # Multi-stage Node 22 + Python 3.11-slim container build
├── docker-compose.yml        # One-command stack (`market-insight-engine:0.7.7`)
├── LICENSE                   # MIT License
├── MANIFEST.in               # Source distribution rules
├── pyproject.toml            # Packaging metadata (`0.7.7`, incl. `pywebview` & `[build]`), Ruff, Mypy & Pytest config
├── README.md                 # English documentation (this file)
├── README_CN.md              # Simplified Chinese documentation
└── UPGRADE.md                # In-place upgrade & hot-customization guide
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
| `MIE_RATE_LIMIT_PREDICTION_COOLDOWN_SECONDS` | `int` | `1` | No | Unified per-client cooldown across prediction compute & evaluation endpoints (`1`–`3600`s) |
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
| `MIE_STORAGE_INTRADAY_RETENTION_DAYS` | `int` | `30` | No | Intraday rolling Parquet partition retention window in days (`1`–`365`) |
| `MIE_STORAGE_INTRADAY_1M_RETENTION_DAYS` | `int` | `5` | No | Intraday `1m` fine-granularity trading-day retention window (`1`–`30`) |
| `MIE_STORAGE_INTRADAY_MAX_SYMBOLS` | `int` | `50` | No | Max LRU cached symbols retained in intraday hot zone (`1`–`500`) |
| `MIE_STORAGE_INTRADAY_MAX_TOTAL_MB` | `int` | `256` | No | Soft disk cap in MB for `data/parquet/intraday/` (`16`–`4096`) |
| `MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY` | `bool` | `true` | No | Enforce single-symbol on-demand fetch for intraday timeframes (`0.6.4+` active) |
| `MIE_STORAGE_COLD_BUCKET_COUNT` | `int` | `64` | No | Deterministic cold-tier hash bucket count (`16`–`128`) |
| `MIE_STORAGE_SQLITE_CACHE_MB` | `int` | `64` | No | SQLite page cache size in MB (`4`–`2048`) |
| `MIE_STORAGE_BATCH_COMMIT_SIZE` | `int` | `50` | No | Sequential write queue symbol batch threshold (`1`–`1000`) |
| `MIE_STORAGE_BATCH_FLUSH_SECONDS` | `float` | `2.0` | No | Sequential write queue max flush interval in seconds (`0.1`–`60.0`) |
| `MIE_STORAGE_WRITE_QUEUE_MAX_SIZE` | `int` | `512` | No | Bounded sequential write queue capacity with backpressure (`8`–`10000`) |
| `MIE_STORAGE_COMPACTION_COMPRESSION` | `Literal` | `zstd` | No | Parquet compression codec for tiered writes & compaction |
| `MIE_ACQ_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | No | Fast-lane acquisition provider priority chain |
| `MIE_ACQ_HISTORY_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | No | Slow-lane historical backfill provider priority chain |
| `MIE_ACQ_FETCH_CONCURRENCY` | `int` | `4` | No | Max concurrent per-symbol fetch tasks (`1`–`32`) |
| `MIE_ACQ_PROVIDER_QPS` | `float` | `2.0` | No | Global per-provider QPS cap (`0.1`–`50.0`) |
| `MIE_ACQ_MIN_REQUEST_INTERVAL_SECONDS` | `float` | `0.25` | No | Minimum request spacing in seconds (`0.0`–`30.0`) |
| `MIE_ACQ_MAX_RETRIES` | `int` | `3` | No | Max per-request retries before failover (`0`–`10`) |
| `MIE_ACQ_REQUEST_TIMEOUT_SECONDS` | `float` | `15.0` | No | Per-request timeout in seconds (`1.0`–`120.0`) |
| `MIE_ACQ_BATCH_WRITE_LIMIT` | `int` | `500` | No | Max bars batched per fast-lane write chunk (`1`–`10000`) |
| `MIE_ACQ_MAX_BACKFILL_YEARS` | `int` | `20` | No | Maximum historical backfill depth in years (`1`–`50`) |
| `MIE_ACQ_EM_COOLDOWN_SECONDS` | `float` | `300.0` | No | EastMoney `push2` process circuit-breaker cooldown duration (`0.0`–`3600.0`s) |
| `MIE_PROXY_URL` | `str \| None` | *(empty)* | No | Optional HTTP/HTTPS proxy URL for outbound market feeds (e.g. `http://127.0.0.1:7890`) |
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | No | Max entries per in-memory cache |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | No | Cache entry TTL in seconds |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | No | General worker pool hint |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | No | Max concurrent model training/eval workers (`1`–`8`) |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | No | Offloaded prediction timeout in seconds (`5.0`–`600.0`) |
| `MIE_ML_MAX_CONCURRENT_TRAINING` | `int` | `1` | No | Max concurrent local ML training tasks in scheduler queue (`1`–`4`) |
| `MIE_ML_PLUGIN_TIMEOUT_SECONDS` | `int` | `30` | No | Timeout guardrail in seconds for custom Python plugin execution (`1`–`300`) |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | No | CPU scheduling guardrail (`10.0`–`100.0`) |
| `MIE_ENABLE_GPU` | `bool` | `false` | No | GPU feature flag |
| `MIE_NEWS_RETENTION_DAYS` | `int` | `90` | No | Local SQLite news retention window in days (`1`–`3650`, auto-pruned on sync) |

## 7. Testing & Verification

```powershell
# Windows PowerShell (using `.cache\.venv`)
.\.cache\.venv\Scripts\python.exe -m pytest tests/ -m "not live" --no-cov
.\.cache\.venv\Scripts\python.exe -m ruff check config src desktop tests scripts
.\.cache\.venv\Scripts\python.exe -m mypy config src desktop
.\.cache\.venv\Scripts\python.exe -m desktop --self-test
.\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --help

# Frontend TypeScript check, Vitest unit tests & production bundle
Set-Location web; npx tsc --noEmit; npm run test; npm run build; Set-Location ..
```

```bash
# Linux / macOS (inside `.cache/.venv`)
.cache/.venv/bin/python -m pytest tests/ -m "not live" --no-cov
.cache/.venv/bin/python -m ruff check config src desktop tests scripts
.cache/.venv/bin/python -m mypy config src desktop
cd web && npx tsc --noEmit && npm run test && npm run build
```

## 8. License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE).
