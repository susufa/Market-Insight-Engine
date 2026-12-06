# Market Insight Engine (MIE)

> **Version:** `0.6.8` (Python `0.6.8` · Web `0.6.8`) · **License:** [MIT](LICENSE) · **Language:** [简体中文](README_CN.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.6.8-brightgreen" alt="Version v0.6.8">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. Project Overview

**Market Insight Engine (MIE)** is a local-first, modular stock market data acquisition, quantitative analytics, and model evaluation workspace built with FastAPI, Polars, DuckDB, SQLite WAL, LightGBM, and React 19.

* **Release `0.6.8`**: `0.6.x` Capstone Portable Release, Multi-Market Joint Stress Test & `18`-Combination UI Audit — polished deprecation warnings & runtime stability across all `0.6.1`–`0.6.7` global market (`CN/HK/US/TW/JP/KR`), intraday rolling hot store, and multi-family/ensemble/plugin workflows; added joint multi-market/intraday/ensemble/plugin stress tests (`tests/unit/test_release_matrix_068.py`) + `3 locales × 2 themes × 3 resolutions (1600×960 / 2560×1440 / 3840×2160)` headless Chrome CDP audit (`18/18 PASS`); hardened portable purity checks (zero `.parquet` / preloaded weights / DB / dev tools while keeping `tzdata`, `baostock`, `yfinance`, `xgboost`), documented in-place upgrades (`0.5.7 → 0.6.8`) in [UPGRADE.md](UPGRADE.md), recompiled root `MIE_Launcher.exe`, and released `Market_Insight_Engine_v0.6.8_win64_portable.zip`.
* **Release `0.6.7`**: Dynamic Walk-Forward Ensemble & Custom Model Plugin SDK (Python + ONNX) — added `EnsembleQuantPredictor` (`src/models/predictors/ensemble_predictor.py`, `ensemble_quant_model`) dynamically weighting Walk-Forward OOS winners (`MAE + Interval Score`), auto-pruning degraded models against a same-footprint Naive baseline (with top-2 `naive_fallback`), fusing point estimates, normalized 3-state probabilities, and Conformal 80%/95% intervals (`ensemble_json_v1`); built sandboxed `CustomPredictorPlugin` SDK (`src/models/plugin_sdk.py`) with `PluginASTAuditor`, timeout isolation (`MIE_ML_PLUGIN_TIMEOUT_SECONDS`), `GET/POST /api/v1/ml/plugins*`, and `src/models/templates/example_momentum_plugin.py.template` auto-synced to `data/models/custom/`; added lightweight `ONNXSequencePredictor` (`src/models/predictors/onnx_predictor.py`, `onnx` optional extra) with graceful `runtime_unavailable` downgrade and guide [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md); and added Ensemble Weight breakdown in `PredictionPanelCard` + Custom Plugin scanner UI in `ModelTrainingModal`.
* **Release `0.6.6`**: Multi-Family Quant Model Expansion, Conformal 80%/95% Calibration & Same-Footprint Walk-Forward Arena — added 7 zero-pickle built-in predictor adapters (`src/models/predictors/`: `lightgbm`, `xgboost`, `hist_gbm`, `catboost` with graceful `HistGradientBoosting` downgrade, `ridge`, `elasticnet_vol` volatility-scaled ElasticNet, and `ets_arima` classical statistical baseline), unified volatility-adaptive `ConformalIntervalCalibrator` (`src/models/calibration/conformal.py`, 80%/95% quantile bands & Winkler Interval Score), same-footprint `WalkForwardArena` (`src/models/arena.py`, hard-asserted `oos_dates_hash` & `gap >= horizon`, composite ranking, `Macro-F1`, `PICP 80%/95%`, SQLite Schema V7 `ml_arena_runs`, `/api/v1/ml/arena/{run,leaderboard,export}`), and upgraded `PredictionPanelCard` leaderboard + multi-step 80%/95% `ChartWorkspace` fan cones.
* **Release `0.6.5`**: Unified Anti-Leakage Quant Feature Factory & Local Training Scheduler / Model Registry — implemented vectorized 29-feature causal `QuantFeaturePipeline` (`src/models/feature_pipeline.py`, `FEATURE_SCHEMA_VERSION = "0.6.5.v1"`, 5 factor families over `MarketDatasetReader.read_panel()`, auto `MarketProfile` benchmark alignment with neutral `0.0` fallback) and `LeakageGuard` (`assert_prefix_invariance` < `1e-12`, `assert_purged_walk_forward_split` `gap >= horizon`); upgraded SQLite WAL to Schema V6 (`model_registry` + `ml_training_tasks`); built single-concurrency async `TrainingTaskManager` (`src/models/training_manager.py`, 5 stages, cooperative cancel + cleanup, SHA-256 atomic serialization in `data/models/`); activated `/api/v1/ml/*` lifecycle APIs (`train`, `tasks`, `models`, `status`) and registry-first prediction inference; and added `ModelTrainingModal` + `Training` trigger button in `PredictionPanelCard`.
* **Release `0.6.4`**: Live Intraday K-Line Engine (`1m`/`5m`/`15m`/`30m`/`60m`), HDD Rolling Intraday Hot Store & 8,000-Row Catalog Truncation Fix — implemented dedicated `IntradayHotStore` (`data/parquet/intraday/{timeframe}/{symbol}.parquet`, ZSTD, exchange-local trading-day sliding window `30d` / `1m: 5d`, LRU cap `50` symbols / `256` MB via `SequentialWriteQueue`, `POST /api/v1/storage/intraday/prune`), multi-source intraday acquisition (`YahooFinanceProvider` overseas; `BaoStockProvider` -> `AKShareProvider` Sina `stock_zh_a_minute` / EM fallback for CN), vectorized session-reset Polars VWAP, interactive `ChartWorkspace` intraday selector + toggleable VWAP curve + `YYYY-MM-DD HH:MM` exchange-local tooltips + on-demand `POST /api/v1/market/intraday/fetch`, and fixed the 8,000-row catalog truncation bug via SQLite `GET /api/v1/market/securities/counts` (`region_counts`) + per-region loading.
* **Release `0.6.3`**: TW/JP/KR Live Channels, 6-Currency FX Reference Cache, Full Exchange Directory Sync & Global Online Search — unlocked live `TW` (`.TW`/`.TWO`), `JP` (`.T`), and `KR` (`.KS`/`.KQ`) channels across `MarketProfile`, `YahooFinanceProvider` (`^TWII`/`^N225`/`^TOPX`/`^KS11`/`^KQ11`), and `DataUpdateDialog`, expanded `global_catalog_seed.json.gz` to 167 entries (`ANT.US` Anthropic, `SPY`/`QQQ`, TW/JP/KR blue chips & indices), added `POST /api/v1/market/securities/sync-catalog` (NASDAQ Trader/SEC EDGAR US + TWSE/TPEx TW), added online `GET /securities/resolve` + `POST /securities/register`, implemented 4-tier 6-currency `FxRateService` (`Yahoo -> open.er-api.com -> disk cache -> static fallback`, `GET /api/v1/market/fx/rates`) with ChartWorkspace quote hover FX conversion popover, and fixed fake-bullish tooltip coloring (`close - prevClose`).
* **Release `0.6.2`**: HK/US Live Feeds, TopBar 6 Global Indices & Anti-Throttle Failover — installed `baostock` & `yfinance`, implemented `YahooFinanceProvider` (`src/acquisition/providers/yahoo_provider.py`, bidirectional ticker normalization, split-adjusted QFQ, exponential backoff with jitter & HTTP/HTTPS proxy pass-through), added EastMoney `push2` process circuit-breaker (`300s` default cooldown via `MIE_ACQ_EM_COOLDOWN_SECONDS`) with heterogeneous Sina `stock_zh_index_daily` / `stock_hk_daily` / `stock_us_daily` failover, unlocked `HK` & `US` live channels + 94-ticker compressed HK/US/ADR seed (`src/acquisition/data/global_catalog_seed.json.gz`), added `GET /api/v1/market/indices/summary` & custom 6-slot `GET/PUT /api/v1/market/indices/config`, and fixed dirty-index incremental skip + `FAILED` status classification + TaskDrawer error aggregation.
* **Release `0.6.1`**: Global Market Infrastructure & Index/Stock Collision Fix — introduced immutable 6-region `MarketProfile` registry (`CN`/`HK`/`US`/`TW`/`JP`/`KR`, auto-DST `ZoneInfo` trade-date conversion, strict listing-exchange classification via `src/core/market_profile.py`), upgraded SQLite WAL metadata to V5 (`region`, `exchange`, composite `idx_securities_region_symbol`, lossless V4→V5 backfill), added `/api/v1/market/profiles` + multi-region `/securities?region=...` + `/quote` & `/bars` timezone/currency metadata, and eliminated the `000001.SH` (SSE Composite Index) vs `000001.SZ` (Ping An Bank) routing collision across AKShare, BaoStock, Parquet routing, and acquisition plausibility gates.
* **Release `0.5.7`**: Intraday K-line progressive contract reservation & `0.5.x` capstone portable release — extended `Timeframe.is_intraday()` / `INTRADAY_TIMEFRAMES` (`5m`, `15m`, `30m`, `60m`) and `YYYY-MM-DD HH:MM:SS` UTC `MarketBar` parsing, HDD-safe rolling intraday partition contracts (`data/parquet/intraday/`, `MIE_STORAGE_INTRADAY_RETENTION_DAYS=30`, `MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY=true`, `GET /api/v1/system/storage/stats` `intraday` summary), ChartWorkspace reserved `Min` pill, full `3 locales × 2 themes × 3 viewports` regression matrix, and green portable Windows bundle `Market_Insight_Engine_v0.5.7_win64_portable.zip`.
* **Release `0.5.6`**: Expanded `DataUpdateDialog` workbench (`min(82rem, 92vw)` width, `33% : 67%` dual-pane ratio with zero left-pane scrollbars, top-right Task Monitor & Provider Settings actions), 6-region listing exchange filter (`CN` live / `HK`, `TW`, `JP`, `KR`, `US` with strict exchange precedence such as US-listed ADRs -> `US` and `0.6.x` status notices), plus Single Source of Truth preset/manual selection state machine (`GET /api/v1/acquisition/pools` + `PreflightResponse.resolved_symbols`) eliminating checkbox/count desynchronization when switching between manual picks and `hs300`/`zz500`/`cyb50` pools.
* **Release `0.5.5`**: TopBar 6-index equal-width architecture & zero-dependency trilingual i18n — `grid-template-columns: repeat(6, minmax(0, 1fr))` center index band (`000001.SH`, `399001.SZ`, `000300.SH`, `399006.SZ`, `HSI.HK`, and `0.6.x`-reserved `SPX.US` showing `—`), Red-up/Green-down toggle positioned left of search, current symbol + watchlist Star + Timeframe (`D/W/M/Q/Y`) + Adjustment (`Raw/QFQ/HFQ`) migrated cleanly into `ChartWorkspace`, plus compact `简` / `繁` / `EN` TopBar language switcher (`web/src/i18n/`, persisted to `localStorage['mie.lang']`, synced with `document.documentElement.lang` & `document.title`) covering all components and error catalog entries.
* **Release `0.5.4`**: Mechanical HDD read-path optimization — thread-safe `30s` TTL memory read cache with strict write-invalidation across `GET /api/v1/acquisition/tasks`, `GET /api/v1/system/overview`, and `GET /api/v1/system/storage/stats` (`src/storage/read_cache.py`), strict `isLoading` vs `hasLoaded && items.length === 0` UI separation preventing false empty-state flashes in `TaskDrawer` / `SystemStatusModal`, and `250ms` threshold adaptive `SmartProgressBar` (dual-theme `#C8F135` / `#E86A24`, `280ms` minimum visible time, zero flicker on SSDs).
* **Release `0.5.3`**: Sub-200ms desktop startup with pure-black inline Splash screen & concurrent engine wakeup, 0ms instant window hide on close with async backend/WAL/port teardown, `WS_MINIMIZEBOX | WS_SYSMENU` native taskbar click-to-minimize/restore + 120ms minimize transition, single-line `WARNING` for insufficient historical bars, frontend `< 95`-bar auto-forecast guard, and unified 1-second prediction cooldown.
* **Release `0.5.2`**: Information architecture overhaul — left-shifted topbar (removed `"Market Insight"` breadcrumb, expanded index strip container), unified full-height right-side `PredictionPanelCard` (combining probability donut, serif target price & intervals, walk-forward verification, feature attribution, and fair comparison/export), 4-tab `InsightDock` (`01`–`04`), minimalist 3-page left icon rail (`数据分析与预测` / `实时新闻` placeholder / `运行日志`), Task Monitor & Provider Settings embedded in `DataUpdateDialog`, pure favorites-only watchlist empty state (`您暂未特别关注`), and zero-data cold-start onboarding.
* **Release `0.5.1`**: Pure matte high-contrast dual themes (`#000000` + `#FFFFFF` + `#C8F135` dark / `#F7F5F0` + `#000000` + `#E86A24` paper-white light), enlarged typography (`clamp(14px, 0.42vw + 9px, 20px)`), bold 70%–75% canvas black/lime K-line brand icon + updated `desktop/assets/mie_icon.ico` & `MIE_Launcher.exe`, always-colored traffic lights with permanent glyphs, clutter-free footer/rail, and restrained transition motion (`180ms` page enter / `140ms` dock tab fade).
* **Release `0.4.7`**: Final `0.4.x` capstone release — built-in compressed full-market A-share catalog seed (`5,580+` symbols in `src/acquisition/data/`), lightweight `stock_info_a_code_name()` -> BaoStock failover catalog refresh, virtualized `DataUpdateDialog` catalog list with `刷新名录`, SQLite placeholder Chinese name auto-repair & non-overwrite protection, Windows taskbar `AppUserModelID` + `WM_SETICON` branding (`desktop/assets/mie_icon.ico`), zero-token out-of-the-box local desktop/web access, zero-flash `CREATE_NO_WINDOW` subprocess guardrails, and root `MIE_Launcher.exe`.
* **Research Disclaimer**: All indicators, forecasts, and evaluation outputs are strictly for quantitative engineering and academic research. Nothing in this project constitutes financial or investment advice.

## 2. Web Terminal Preview (`v0.6.8`)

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
* **Pluginized Predictor Contract (`src/models/`)**: Extensible `BasePredictor` interface (`mie.predictors` entry-point discovery), built-in `NaiveBaselinePredictor`, `MovingAverageLinearPredictor`, `LightGBMPredictor`, and `TemplateMomentumPredictor`, zero-pickle SHA-256 manifest verification, `FeaturePipeline(standardize=True)`, durable SQLite `prediction_tasks`, and unified 1-second cooldown throttling (`rate_limit_prediction`) across prediction & evaluation compute routes.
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
│   ├── acquisition/          # AKShare, BaoStock & YahooFinance adapters, CN+Global offline seeds (`global_catalog_seed.json.gz`), task manager & CLI
│   ├── analysis/             # Polars indicators, breadth, sectors, resampling & adjustments
│   ├── api/                  # FastAPI app factory, CSRF Origin check, rate limiter & `/api/v1/*` (incl. `/ml/*`)
│   ├── core/                 # Domain entities, 25 ErrorCodes, interfaces, log stream, security, market profiles, fx_service & version (`0.6.8`)
│   ├── models/               # Causal feature pipeline (`0.6.5.v1`), 7-family + Ensemble + Plugin SDK/ONNX predictors, conformal 80%/95% calibration & Walk-Forward Arena
│   ├── quality/              # Data quality validator & multi-market TradingCalendar (2021-2027)
│   └── storage/              # CompositeStorageEngine (Hot/Cold ZSTD Parquet + DuckDB + SQLite WAL v1-v7)
├── tests/                    # Curated offline unit & security test suites
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest frontend source
├── .dockerignore             # Docker build context exclusions
├── .env.example              # Portable environment configuration template
├── .gitattributes            # Cross-platform line-ending policy
├── .gitignore                # Excludes `.cache/`, `web/node_modules/`, `web/dist/`, `data/`, `logs/`, `*.exe`
├── Dockerfile                # Multi-stage Node 22 + Python 3.11-slim container build
├── docker-compose.yml        # One-command stack (`market-insight-engine:0.6.8`)
├── LICENSE                   # MIT License
├── MANIFEST.in               # Source distribution rules
├── pyproject.toml            # Packaging metadata (`0.6.8`), Ruff, Mypy & Pytest config
├── README.md                 # English documentation (this file)
├── README_CN.md              # Simplified Chinese documentation
└── UPGRADE.md                # In-place upgrade & hot-customization guide (`0.5.7 -> 0.6.8`)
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
