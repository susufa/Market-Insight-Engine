# Market Insight Engine (MIE)

> **Version:** `0.13.9` (Python `0.13.9` · Web `0.13.9` · SQLite Schema `V19`) · **License:** [MIT](LICENSE) · **Language:** [简体中文](README_CN.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.13.9-000000?labelColor=C8F135&style=flat-square" alt="Version v0.13.9">
  <img src="https://img.shields.io/badge/Python-3.11%2B-1F2937?style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Node.js-20.19%2B%20%7C%2022%20LTS-339933?style=flat-square" alt="Node.js 20.19+ or 22 LTS">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-20232A?style=flat-square" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-2EE59D?style=flat-square" alt="License MIT">
</p>

## 1. Project Overview

**Market Insight Engine (MIE) `v0.13.9`** is a local-first, privacy-focused quantitative market research, time-series forecasting, authoritative financial news analysis, and personal portfolio ledger workbench built for desktop and local web use.

Its architecture combines a thin Windows native shell (`pywebview` / `MIE_Launcher.exe`), an asynchronous `FastAPI` service with full-stack in-memory observability (`src/core/metrics.py` + redacted diagnostics export), a tiered HDD-friendly analytical store (`ZSTD Parquet` streaming bucket compaction + read-only `DuckDB` + `SQLite WAL Schema V1–V19` with `FTS5`, semantic meta, alerts, audit logs, fundamentals, macro calendar, append-only simulation journal & reproducible research runs), a strict anti-leakage 29-feature ML & statistical forecasting pipeline with zero-trust approved subprocess plugin sandboxing, multi-active market providers with DNS Rebinding SSRF pinning, DPAPI/Keyring `SecretVault` & read-only share mode, keyless/keyed direct financial news feeds paired with dual-LLM timeout failover, an exact `decimal.Decimal` local portfolio accounting engine (`weighted_avg` / `fifo`, historical NAV/TWR/MWR & rebalance), vectorized strategy backtest lab & offline HTML/MD/PDF/CSV report exporter, and a matte dual-theme + Okabe-Ito CVD (`#4DA6FF`/`#FF9F43`, `#0B5CAD`/`#9F3F00`) `React 19` terminal.

* **Local-First & Zero Telemetry**: All historical OHLCV bars, SQLite databases, API keys, and private portfolio ledgers stay strictly inside local disk storage with dynamic secret redaction (`SecretRedactingFilter`) across logs and diagnostic exports.
* **No Generic Search Scraping**: Financial and AI news originate strictly from an allowlisted registry of official RSS/Atom feeds, direct domestic financial wires, `AIHOT`, and structured market news APIs.
* **Research & Engineering Only**: Every technical indicator, forecast interval, leaderboard score, AI news rating, and portfolio health brief is strictly for quantitative engineering and academic research—never financial or investment advice.

---

## 2. Live Terminal Preview (`v0.13.9`)

| Dark Slate Terminal (`#000000` / `#C8F135`) | Warm Paper Light Theme (`#F7F5F0` / `#E86A24`) |
| :---: | :---: |
| ![Dark Slate Terminal](docs/assets/readme/dashboard-dark.png) | ![Warm Paper Light Theme](docs/assets/readme/dashboard-light.png) |

| Immersive Collapsed Dock & Live Watchlist Popover | Standalone 8-Tab Settings Center |
| :---: | :---: |
| ![Immersive Collapsed Dock and Watchlist Popover](docs/assets/readme/dashboard-immersive-watchlist.png) | ![Standalone 8-Tab Settings Center](docs/assets/readme/settings-providers.png) |

| Authoritative Live News & 5D AI Analysis | Private Portfolio & Risk Exposure Dashboard |
| :---: | :---: |
| ![Authoritative Live News Workspace](docs/assets/readme/news-workspace.png) | ![Private Portfolio Dashboard](docs/assets/readme/portfolio-dashboard.png) |

| Global 6-Market Data Acquisition Dialog |
| :---: |
| ![Global Data Acquisition Dialog](docs/assets/readme/data-acquisition-monitor.png) |

---

## 3. Core Capabilities & 6-Market Routing

### 3.1 Multi-Market Acquisition & Catalog Coverage (`src/acquisition/`, `src/core/`)

| Region | Market / Exchanges | Canonical Suffixes | Currency | Timezone | Bundled Offline Seed & Online Catalog Sync | Active Upstream Providers |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **CN** | China Mainland (`SSE`, `SZSE`, `BSE`) | `.SH`, `.SZ`, `.BJ` | `CNY` | `Asia/Shanghai` | `5,588` securities bundled (`cn_a_catalog_seed.json.gz`) | `BaoStockProvider` -> `AKShareProvider` (EastMoney w/ Sina failover) -> `YahooFinanceProvider` |
| **HK** | Hong Kong (`HKEX`) | `.HK` | `HKD` | `Asia/Hong_Kong` | Bundled in `167`-entry global seed + live sync via **Sina HK / HKEX Official XLSX** | `YahooFinanceProvider` <-> `AKShareProvider` |
| **US** | United States (`NYSE`, `NASDAQ`) | `.US`, `.NYSE`, `.NASDAQ`, `.N`, `.O` | `USD` | `America/New_York` | Bundled in global seed + live sync via **NASDAQ Trader / SEC EDGAR** | `YahooFinanceProvider` <-> `AKShareProvider` |
| **TW** | Taiwan (`TWSE`, `TPEX`) | `.TW`, `.TWO` | `TWD` | `Asia/Taipei` | Bundled in global seed + live sync via **TWSE / TPEx OpenAPI** (`STOCK_DAY_ALL` ETFs incl., warrants excl.) | `YahooFinanceProvider` *(configurable failover w/ `StooqProvider` & `CustomHttpProvider`)* |
| **JP** | Japan (`TSE`) | `.T`, `.JP` | `JPY` | `Asia/Tokyo` | Bundled in global seed + live sync via **JPX Official `data_e.xlsx`** | `YahooFinanceProvider` *(configurable failover w/ `StooqProvider` & `CustomHttpProvider`)* |
| **KR** | South Korea (`KRX`) | `.KS`, `.KQ`, `.KR` | `KRW` | `Asia/Seoul` | Bundled in global seed + live sync via **KRX KIND Official Directory** (`.KS` / `.KQ`) | `YahooFinanceProvider` *(configurable failover w/ `StooqProvider` & `CustomHttpProvider`)* |

* **On-Demand Intraday K-Lines (`IntradayHotStore`)**: Supports `1m`, `5m`, `15m`, `30m`, `60m`, and `1h` single-symbol on-demand fetches stored under `data/parquet/intraday/` with LRU symbol/size caps and session-reset Polars VWAP.
* **4-Tier Reference FX (`FxRateService`)**: Converts `CNY`, `USD`, `HKD`, `TWD`, `JPY`, and `KRW` across live Yahoo FX pairs -> `open.er-api.com` -> stale disk cache (`fx_rates_cache.json`) -> built-in static offline fallback.

### 3.2 Storage, Vectorized Analysis, Forecasting & Plugins (`src/storage/`, `src/analysis/`, `src/models/`)

* **HDD-Friendly Tiered Engine**: 64-bucket `ZSTD` hot/cold Parquet partitioning + sequential bounded `WriteQueue` (batch-confirmed flushes) + sandboxed read-only `DuckDB` OLAP + `SQLite WAL` (`Schema V1–V19`) + `write_epoch`-invalidated `EpochMaterializedCache` & `30s` short TTL read cache (`ShortTTLCache`).
* **Full-Stack Observability & Security (`v0.9.10`–`v0.13.9`)**: Zero-dependency `MetricsRegistry` (`deque(maxlen=512)` per latency series, `GET /api/v1/system/metrics`), deeply redacted diagnostics bundle (`GET /api/v1/system/diagnostics/export`, zero secrets/vault/portfolio leaks), DPAPI/Keyring `SecretVault` (supporting `MIE_VAULT_MASTER_KEY`), global read-only share mode (`MIE_READ_ONLY_MODE` -> `HTTP 403`), salted `scrypt` PIN lock, structured `audit_logs`, zero-trust approved subprocess plugin sandbox (`taskkill`/SIGKILL + outbound socket block), live market & unified job SSE (`/api/v1/market/stream`, `/api/v1/jobs/events`), 4-rule Alert Engine with optional global-off Webhook, and Okabe-Ito CVD colorblind-safe theme (`CN` / `INTL` / `CVD`). See [docs/UX_CHANGES_0.9.x.md](docs/UX_CHANGES_0.9.x.md) and [CHANGELOG.md](CHANGELOG.md) for full release history.
* **Vectorized Indicators & Adjustments**: Polars calculation of `MA`, `EMA`, `MACD`, `RSI`, `KDJ`, `BOLL`, `ATR`, VWAP, market breadth, sector relative performance, `QFQ`/`HFQ` price adjustment, and formula-injection-safe CSV/Markdown/JSON exports.
* **Unified Anti-Leakage 29-Feature Model Plane (`0.6.5.v1` / `0.9.6`)**: Single 29-feature `QuantFeaturePipeline` + `DataView(adj_type="qfq")` shared across training, Walk-Forward evaluation, Arena, and inference (`models/__init__`, `ModelRegistry`, `WalkForwardEvaluator`, `TrainingTaskManager`), zero GET side effects on `/prediction/forecast` & `/prediction/walk-forward-report`, physical `inference_executor`/`training_executor` isolation, multi-horizon shared feature panels, vectorized `predict_batch`, `(mtime_ns, size)` warm artifact LRU caching, automatic/manual model pruning (`POST /api/v1/ml/models/prune`), and live ML SSE updates (`/api/v1/ml/tasks/{task_id}/events`), verified by `LeakageGuard` (`gap >= horizon`, prefix invariance `< 1e-12`).
* **7 Built-in Predictors + Ensemble + Custom Plugins**:
  * Built-ins (`src/models/predictors/factory.py`): `lightgbm`, `xgboost`, `hist_gbm`, `catboost` (auto-fallback to `hist_gbm` if uninstalled), `ridge`, `elasticnet_vol`, `ets_arima`, plus dynamic weighted `ensemble_quant_model`.
  * Horizons & Calibration: `1D` / `5D` / `10D` / `20D` point forecasts with walk-forward out-of-sample `Conformal` `80%` and `95%` confidence fans.
  * `WalkForwardArena` & Custom SDK: Single-concurrency training queue (`TrainingTaskManager`), identical-footprint cross-model benchmarking, zero-pickle model artifacts, `PluginASTAuditor` sandboxed Python plugins (`data/models/custom/*.py`), and optional SHA-256 verified CPU `ONNXSequencePredictor` packages (see [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)).

### 3.3 Authoritative News, Dual-LLM Failover, Portfolio Ledger & Desktop UI

* **5-Page Matte Terminal (`web/`, `desktop/`)**: Fixed `56px` left icon rail (`Analytics & Forecast -> Live News -> Portfolio -> Logs`, with `Settings` pinned cleanly at rail bottom), Chrome-tab-style `TopBar` global index strip (default `000001.SH` + `SPX.US`, `0–20` customizable toggle-pin indices with wheel horizontal scroll & quick-pick search popover), top-right `WatchlistPopover` portal with continuous `Alt+↑/↓` & popover `↑/↓` switching, pct sorting, optional pinned right rail (`mie.watchlistPinned`), and 5s Undo Toast (`GET /api/v1/market/watchlist?include_quotes=true`), full-width collapsible 5-tab `InsightDock` drawer (`DockToggleBar`, **default collapsed**, `Ctrl/Cmd+J` persisted via `mie.dockCollapsed`), keyboard-accessible `ChartWorkspace` (`role="img"`, dynamic `aria-label`, `ArrowLeft/Right`/`+`/`-`/`Home`/`End`, hover OHLC footer sync, persistent `mie.chart.overlay`/`sub`, per-symbol zoom/offset memory), unified modal Focus Trap (`inert` background + dirty-form guard), `ToastHost`, `.selectable` copy targets, WCAG `>= 4.5:1` / `>= 28px` hit targets, sortable multi-currency `PortfolioPage`, and date-grouped `j`/`k`/`Enter`/`o` `NewsPage` with 1-click keyless start, strict CSP (`script-src 'self'; font-src 'self' data:`), and resizable `pywebview` desktop windowing (`standard` preset `1600×1000`, min `1024×640`).
* **Private Local Portfolio Ledger (`src/portfolio/`)**: SQLite `V9–V19` double-entry ledger replaying chronological `BUY`, `SELL`, `DIVIDEND`, `CASH_IN`, and `CASH_OUT` events in pure `decimal.Decimal` arithmetic (zero float drift), oversell `HTTP 422` guards, single-stock & sector concentration soft alerts, per-symbol take-profit / stop-loss alerts, append-only forward simulation journal (`paper_journal.py`, physically isolated `paper_*` tables), and a 3-pillar (`Holdings x Quant Forecast x 24h News`) AI Health Brief.

---

## 4. System Architecture

```mermaid
flowchart TD
    UI["React 19 + TypeScript Matte UI<br/>(Desktop WebView2 or Local Browser)"]
    API["FastAPI Factory (:8000, 127.0.0.1)<br/>TrustedHost · CSRF Origin · Sliding RateLimit · SecretRedactingFilter"]

    ACQ["Acquisition & Catalog Sync<br/>BaoStock / AKShare / Yahoo / NASDAQ / SEC / TWSE"]
    ANA["Polars Vectorized Analytics<br/>Indicators · Breadth · Sectors · QFQ/HFQ · VWAP"]
    ML["Quant Forecasting & Arena<br/>29 Causal Features · 7 Families · Ensemble · AST/ONNX SDK"]
    NEWS["Authoritative News Engine<br/>CLS/Sina · RSS/Atom · AIHOT · Finnhub/AV/Marketaux"]
    LLM["Cloud LLM Gateway & Proxy Router<br/>Primary + FailoverHardCancel · Smart DomesticBypass"]
    PORT["Private Portfolio Ledger<br/>Decimal Replay · 6-FX Valuation · Risk & Health Brief"]

    STORE["Tiered Local Storage Engine<br/>ZSTD Parquet (Hot / Cold-64 / Intraday LRU) · DuckDB RO · SQLite WAL Schema V1-V19"]
    VAULT["Owner-ACL Local Config Vaults & Files<br/>data/config/*.json · data/models/custom/ · logs/"]

    UI <-->|"REST JSON & SSE Streams (/api/v1/*)"| API
    API --> ACQ & ANA & ML & NEWS & PORT
    NEWS --> LLM
    PORT --> LLM
    ACQ & ANA & ML & NEWS & PORT <--> STORE
    API & NEWS & LLM & ML --> VAULT
```

---

## 5. Tech Stack & Verified Dependencies

Derived directly from [`pyproject.toml`](pyproject.toml) and [`web/package.json`](web/package.json):

| Layer | Group | Packages & Minimum Versions | Role in Architecture |
| :--- | :--- | :--- | :--- |
| **Python Core** | Web & Config | `fastapi>=0.115`, `uvicorn[standard]>=0.30`, `pydantic>=2.9`, `pydantic-settings>=2.5` | ASGI server, REST/SSE endpoints, typed `MIE_*` settings |
| **Python Core** | Data & Storage | `numpy>=1.26`, `pandas>=2.0`, `polars>=1.12`, `pyarrow>=17`, `duckdb>=1.1`, `aiosqlite>=0.20`, `openpyxl>=3.1` | Parquet columnar analytics, SQLite WAL `V1–V19`, OLAP, Excel import |
| **Python Core** | Market & HTTP | `akshare>=1.14`, `baostock>=0.8.9`, `yfinance>=0.2.50`, `httpx>=0.27` | 6-market OHLCV/FX adapters, news & async Cloud LLM HTTP |
| **Python Core** | Quant ML | `scikit-learn>=1.5`, `lightgbm>=4.5`, `scipy>=1.12` | Tree/linear/statistical predictors, conformal calibration |
| **Python Core** | Utils | `cachetools>=5.5`, `rich>=13.9`, `tzdata>=2024.1` | Caches, IANA timezones, structured logs (`python-dotenv` via `pydantic-settings`) |
| **Optional Extras** | `[desktop]` | `pywebview>=5.3` | Embedded WebView2 native desktop shell window |
| **Optional Extras** | `[build]` | `pyinstaller>=6.0`, `pillow>=10.0` | Compile thin root `MIE_Launcher.exe` & SVG-to-ICO icon |
| **Optional Extras** | `[ml]` / `[onnx]` / `[gpu]` | `xgboost>=2.1`; `onnxruntime>=1.19`; `torch>=2.5` | Optional XGBoost backend, ONNX sequence inference & GPU extras |
| **Optional Extras** | `[dev]` | `pytest>=8.3,<9.0`, `pytest-asyncio>=0.23,<1.0`, `pytest-cov>=5.0`, `ruff>=0.7`, `mypy>=1.12`, `pre-commit>=4.0` | Offline test suite, linting, strict mypy checks |
| **Frontend Core** | Runtime (`web/`) | `react@^19.3.1`, `react-dom@^19.3.1`, `lucide-react@^1.72.0` | Matte dual-theme financial terminal & crisp vector icons |
| **Frontend Toolchain** | Dev (`web/`) | `vite@^8.3.8`, `typescript@^7.0.2`, `tailwindcss@^4.3.5`, `@tailwindcss/vite@^4.3.5`, `@vitejs/plugin-react@^6.3.0`, `vitest@^5.1.2` | Strict TypeScript, CSS v4, CSP-compliant build & tests |

---

## 6. System Requirements

| Component | Minimum / Supported Specification | Notes |
| :--- | :--- | :--- |
| **Operating System** | Windows 10/11 (x64), Linux (x64/arm64), macOS | Native WebView2 launcher targets Windows; API + Web UI run cross-platform |
| **Python** | **`>= 3.11`** (tested on Python `3.11.9` and CI `3.11` / `3.12`) | Keep virtual environment strictly under `.cache/.venv` (no root `.venv/`) |
| **Node.js** | **`^20.19.0 \|\| >= 22.12.0`** *(required by Vite 8)* | **Node 22 LTS recommended**; Node 18 is unsupported |
| **Linux System Lib** | `libgomp1` (Debian / Ubuntu) | Required at runtime by LightGBM (`apt-get install -y libgomp1`) |
| **Windows Desktop** | Microsoft Edge WebView2 Runtime | Preinstalled on Windows 10/11; verified by `desktop/preflight.py` |
| **Network** | Optional outbound HTTP/HTTPS proxy (`MIE_PROXY_URL`) | Required in restricted networks only for Yahoo/overseas feeds or Gemini/OpenAI |

---

## 7. Installation & Multi-Mode Startup

### 7.1 Build & Run from Clean GitHub Source (Windows PowerShell)

Clean GitHub source archives exclude `.cache/`, `web/node_modules/`, and `web/dist/`. Create the virtual environment exclusively inside `.cache\.venv`:

```powershell
# 1. Create virtual environment inside .cache\.venv and install runtime + build tools
python -m venv .cache\.venv
.\.cache\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.cache\.venv\Scripts\python.exe -m pip install -e ".[desktop,build]"
# Add dev quality tools (pytest/ruff/mypy) if developing:
# .\.cache\.venv\Scripts\python.exe -m pip install -e ".[dev,desktop,build]"
# Optional China PyPI mirror: -i https://pypi.tuna.tsinghua.edu.cn/simple
Copy-Item .env.example .env

# 2. Install frontend packages and build web/dist/
Set-Location web
npm ci
# Or if upgrading / network mirror: npm install --registry=https://registry.npmmirror.com
npm run build
Set-Location ..

# 3. Compile thin MIE_Launcher.exe into project root (never modifies Desktop shortcuts)
.\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --launcher-only --skip-frontend-build

# 4. Self-test desktop geometry/server lifecycle and launch GUI
.\MIE_Launcher.exe --self-test
.\MIE_Launcher.exe
```

Alternative direct Python launch modes (no `.exe` required):

```powershell
# Frameless WebView2 desktop window directly via Python module:
.\.cache\.venv\Scripts\python.exe -m desktop
.\.cache\.venv\Scripts\python.exe -m desktop --web-only
.\.cache\.venv\Scripts\python.exe -m desktop --self-test

# Standalone FastAPI server (open http://127.0.0.1:8000/ui/):
.\.cache\.venv\Scripts\python.exe -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000

# Standalone acquisition CLI help:
.\.cache\.venv\Scripts\mie-acquire.exe --help
```

### 7.2 Build & Run from Source on Linux / macOS

> **Cross-Platform Lockfile Note (`web/`)**: `web/package-lock.json` includes `linux-x64` optional native bindings (`@rolldown/binding-linux-x64-gnu`, `@tailwindcss/oxide-linux-x64-gnu`, `lightningcss-linux-x64-gnu`). If targeting another Linux/macOS CPU architecture (e.g., `arm64`) with **Node 20.19+ / 22 LTS**, reinstall cleanly with `rm -rf node_modules package-lock.json && npm install`:

```bash
# 1. Ensure Python >= 3.11, Node >= 20.19 / 22.12+, and on Debian/Ubuntu install libgomp1:
# sudo apt-get update && sudo apt-get install -y libgomp1

python3 -m venv .cache/.venv
.cache/.venv/bin/python -m pip install --upgrade pip
.cache/.venv/bin/python -m pip install -e ".[dev]"
cp .env.example .env

# 2. Rebuild platform-native frontend dependencies & static assets
cd web
rm -rf node_modules package-lock.json
npm install
npm run build
cd ..

# 3. Start backend & Web UI at http://127.0.0.1:8000/ui/
.cache/.venv/bin/python -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
```

### 7.3 Prebuilt Windows Portable Bundle (`Market_Insight_Engine_v0.13.9_win64_portable.zip`)

1. Extract `Market_Insight_Engine_v0.13.9_win64_portable.zip` to a writable folder (contains `MIE_Launcher.exe`, SHA-256 verified embedded `runtime/python-embed/`, external `src/`, `desktop/`, `config/`, `web/dist/`, `docs/`). Verify archive integrity against the companion `.sha256` file before running if desired.
2. Double-click `MIE_Launcher.exe` (or run `.\MIE_Launcher.exe --self-test` in PowerShell).
3. **Zero-Recompile Live Customization**:
   * Edit `config/custom_theme.css` and reload UI (`Cache-Control: no-cache`) to customize CSS tokens live.
   * Patch Python files inside external `src/` or `desktop/` and restart `MIE_Launcher.exe` without rebuilding `.exe`.
   * Refer to [`UPGRADE.md`](UPGRADE.md) before in-place upgrades from `0.6.8` or earlier versions (`meta.db` upgrades non-destructively across SQLite `V7 -> V19`).
4. **Python Package Note (`sdist` / `wheel`)**: Source distributions exclude compiled `web/dist/` and serve the FastAPI backend (`mie-api` / `mie-acquire`). Build `web/dist/` locally or use the Docker image / portable ZIP for the full Web UI.

### 7.4 Docker Compose One-Command Stack

```bash
cp .env.example .env
# Set a strong random MIE_API_TOKEN inside .env before starting
docker compose up -d --build
```

The hardened Compose configuration binds `127.0.0.1:${MIE_HOST_PORT:-8000}:8000` by default with `read_only: true`, `tmpfs: /tmp`, `cap_drop: ALL`, `no-new-privileges:true`, named `mie-cache` volume, and `MIE_ENFORCE_API_TOKEN=true`. Once container healthcheck passes on `/api/v1/system/health`, open `http://127.0.0.1:8000/ui/`.

---

## 8. Beginner End-to-End Quickstart (6 Steps)

1. **Launch Terminal**: Run `MIE_Launcher.exe` (desktop window) or open `http://127.0.0.1:8000/ui/` in a browser after starting `uvicorn`.
2. **Pull Market Data**: Click `+ Update Market Data` (`更新行情`) in the top-right bar, pick a region/pool (`沪深300`, `港股核心`, `美股科技`, `台股核心`, etc.) or enter any symbol (`600519.SH`, `AAPL.US`, `2330.TW`), preview the Preflight lane estimate, and start the task.
3. **Analyze Charts & `1D`/`5D`/`10D`/`20D` Forecasts**: Switch timeframes (`1d`..`1y` or on-demand `1m`–`60m`), toggle `MA`/`EMA`/`BOLL` overlays and `MACD`/`RSI`/`KDJ`/`ATR` subcharts, then click `Predict` or open `Training & Arena` to run same-footprint benchmarks across 7 model families and project `80%/95%` confidence cones onto the chart.
4. **Open Live Authoritative News**: Click the Newspaper icon in the left rail; you can skip onboarding immediately to pull **keyless channels** (`CLS/Sina`, `Official RSS/Atom`, `AIHOT`), and optionally add a Cloud LLM key (`DeepSeek`, `DashScope Qwen`, `Zhipu GLM`, `OpenAI`, `Gemini Compat`, or Custom OpenAI-compat URL) plus a domestic fallback model for `5D` AI analysis, daily briefs, and `P0`/`P1` chart event markers.
5. **Track Private Multi-Currency Portfolio**: Click the Briefcase icon in the left rail, create a local account (`CNY`/`USD`/`HKD`/`TWD`/`JPY`/`KRW`), log `BUY`/`SELL`/`DIVIDEND`/`CASH_IN`/`CASH_OUT` trades to see live FX valuation, concentration/TP-SL risk alerts, and CSV/JSON exports.
6. **Inspect Logs & Customize**: Open the Logs page to view sanitized real-time SSE logs or export sanitized diagnostic archives, edit `config/custom_theme.css` for visual theming, or drop custom `.py` / `.onnx` predictors into `data/models/custom/`.

---

## 9. Configuration Reference (`config/settings.py` & `.env.example`)

All backend settings read `MIE_*` process environment variables first and `.env` second (`env_prefix="MIE_"`). See [`.env.example`](.env.example). User-configured credentials from the UI persist strictly under local owner-ACL files (`data/config/providers.json`, `data/config/news_providers.json`, `data/config/llm_gateway.json`).

### 9.1 Security Note on Tiered Authentication (`MIE_ENFORCE_API_TOKEN` & `MIE_API_TOKEN`)

* **Local Loopback Default (`127.0.0.1` / `localhost` / `::1`)**: When `MIE_HOST` is strictly loopback and `MIE_ENFORCE_API_TOKEN=false`, MIE runs in zero-barrier local desktop/web mode (protected by `TrustedHostMiddleware` via `MIE_ALLOWED_HOSTS` and strict CSRF `Origin` / `Sec-Fetch-Site` enforcement via `require_auth`, plus URL query credential rejection).
* **Tiered Token & Cookie Session Enforcement**: Whenever `MIE_ENFORCE_API_TOKEN=true` **or** `MIE_HOST` binds outside loopback (`is_non_loopback_bind(host)` such as `0.0.0.0`, default in `docker-compose.yml`), `require_auth` protects `/api/v1/ml/*`, `/api/v1/portfolio/*`, `/api/v1/news/*`, `/api/v1/llm/*`, and `/api/v1/system/{info,provider-config,logs,storage}` using constant-time `hmac.compare_digest` verification on `Authorization: Bearer` or signed `HttpOnly; SameSite=Strict` cookies exchanged via `POST /api/v1/system/auth/session` (fail-closed if `MIE_API_TOKEN` is unset/empty). Desktop WebView sessions receive the token in memory only via `JsApi.get_desktop_context()`.
* **Deployment Boundary**: Never expose `MIE_HOST=0.0.0.0` directly to an untrusted LAN or public internet without configuring a strong `MIE_API_TOKEN`, terminating TLS behind a reverse proxy, and tightening `MIE_ALLOWED_HOSTS` / `MIE_CORS_ORIGINS` / `MIE_TRUSTED_PROXIES`.

### 9.2 Complete Environment Variable Table (All 64 `Settings` Fields)

| Environment Variable | Type | Default | Sensitive | Description |
| :--- | :--- | :--- | :--- | :--- |
| `MIE_ENV` | `Literal` | `development` | No | `development` / `test` / `production` (unknown values resolve to `unknown`, fail-closed) |
| `MIE_LOG_LEVEL` | `Literal` | `INFO` | No | Log threshold (`DEBUG` / `INFO` / `WARNING` / `ERROR`) |
| `MIE_ALLOW_MOCK_DATA` | `bool` | `false` | No | Synthetic mock data toggle (forcibly `false` in `production`/`unknown`) |
| `MIE_HOST` | `str` | `127.0.0.1` | No | Server bind IP (`127.0.0.1` locally; `0.0.0.0` inside Docker container) |
| `MIE_PORT` | `int` | `8000` | No | HTTP listen port (`1024`–`65535`) |
| `MIE_ALLOWED_HOSTS` | `list[str]` | `["127.0.0.1","localhost","testserver"]` | No | `TrustedHost` allowlist |
| `MIE_CORS_ORIGINS` | `list[str]` | `["http://localhost:5173", ...]` | No | Allowed browser CORS origins |
| `MIE_TRUSTED_PROXIES` | `list[str]` | `[]` | No | Trusted reverse proxy IPs for right-most `X-Forwarded-For` parsing |
| `MIE_API_TOKEN` | `SecretStr \| None` | *(empty)* | **Yes** | Bearer secret required when `MIE_ENFORCE_API_TOKEN=true` or non-loopback `MIE_HOST` is active |
| `MIE_ENFORCE_API_TOKEN` | `bool` | `false` | No | Force constant-time `Authorization: Bearer` validation even on loopback `127.0.0.1` |
| `MIE_AUTH_REQUIRE_FOR_READS` | `bool` | `false` | No | Also require Bearer token on `GET` read endpoints when token enforcement is active |
| `MIE_READ_ONLY_MODE` | `bool` | `false` | No | Start in global read-only share mode blocking mutations, secret views & sensitive exports (`HTTP 403`) |
| `MIE_RATE_LIMIT_ENABLED` | `bool` | `true` | No | Enable sliding-window HTTP rate limiter |
| `MIE_RATE_LIMIT_WINDOW_SECONDS` | `int` | `60` | No | Sliding window duration in seconds (`1`–`3600`) |
| `MIE_RATE_LIMIT_READ_MAX` | `int` | `120` | No | Max read requests per window |
| `MIE_RATE_LIMIT_HEAVY_MAX` | `int` | `20` | No | Max heavy analytics requests per window |
| `MIE_RATE_LIMIT_WRITE_MAX` | `int` | `10` | No | Max write/mutating requests per window |
| `MIE_RATE_LIMIT_AUTH_FAIL_MAX` | `int` | `10` | No | Auth failure threshold before temporary lockout |
| `MIE_RATE_LIMIT_PREDICTION_COOLDOWN_SECONDS` | `int` | `1` | No | Cooldown across prediction/evaluation triggers (`1`–`3600`s) |
| `MIE_MAX_TASK_SYMBOLS` | `int` | `100` | No | Max symbols per batch acquisition task (`1`–`500`) |
| `MIE_MAX_HISTORY_RANGE_DAYS` | `int` | `7300` | No | Max date range span in days (`1`–`10950`) |
| `MIE_MAX_BARS_LIMIT` | `int` | `5000` | No | Max OHLCV bars returned per query (`1`–`10000`) |
| `MIE_MAX_BREADTH_SYMBOLS` | `int` | `5000` | No | Max symbols evaluated in market breadth scan (`1`–`10000`) |
| `MIE_DATA_ROOT` | `Path` | `./data` | No | Persistent storage directory (SQLite DB, Parquet tiers, local config vaults, plugins) |
| `MIE_CACHE_ROOT` | `Path` | `./.cache` | No | Unified rebuildable cache, news brief cache, logs & runtime directory |
| `MIE_META_DB_PATH` | `Path \| None` | *(empty)* | No | Custom SQLite DB path (defaults to `${MIE_DATA_ROOT}/meta.db`) |
| `MIE_STORAGE_IO_PROFILE` | `Literal` | `auto` | No | Disk I/O profile (`hdd` / `ssd` / `auto`; defaults conservatively to HDD-safe on seek penalty/unknown) |
| `MIE_STORAGE_DISK_QUOTA_GB` | `float` | `20.0` | No | Soft local disk usage threshold in GB |
| `MIE_STORAGE_DISK_QUOTA_HARD_PCT` | `float` | `95.0` | No | Hard disk quota percentage triggering emergency cleanup and `HTTP 507` write protection (`50`–`100`) |
| `MIE_STORAGE_RAW_ARCHIVE_QUEUE_MAX_SIZE` | `int` | `256` | No | Bounded async raw gzip archive writer queue size (`8`–`4096`) |
| `MIE_STORAGE_HOT_RETENTION_DAYS` | `int` | `30` | No | Hot-tier daily Parquet delta retention window in days (`1`–`3650`) |
| `MIE_STORAGE_INTRADAY_RETENTION_DAYS` | `int` | `30` | No | Intraday Parquet partition retention window in days (`1`–`365`) |
| `MIE_STORAGE_INTRADAY_1M_RETENTION_DAYS` | `int` | `5` | No | High-frequency `1m` intraday retention window in days (`1`–`30`) |
| `MIE_STORAGE_INTRADAY_MAX_SYMBOLS` | `int` | `50` | No | Max LRU cached symbols retained in intraday hot zone (`1`–`5000`) |
| `MIE_STORAGE_INTRADAY_MAX_TOTAL_MB` | `int` | `256` | No | Soft disk cap in MB for `data/parquet/intraday/` (`16`–`10240`) |
| `MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY` | `bool` | `true` | No | Enforce single-symbol on-demand acquisition for intraday timeframes |
| `MIE_STORAGE_COLD_BUCKET_COUNT` | `int` | `64` | No | Deterministic cold-tier hash bucket count (`16`–`128`) |
| `MIE_STORAGE_SQLITE_CACHE_MB` | `int` | `64` | No | SQLite page cache size in MB (`4`–`2048`) |
| `MIE_STORAGE_BATCH_COMMIT_SIZE` | `int` | `50` | No | Sequential write queue symbol commit batch threshold (`1`–`1000`) |
| `MIE_STORAGE_BATCH_FLUSH_SECONDS` | `float` | `2.0` | No | Sequential write queue flush interval in seconds (`0.1`–`60.0`) |
| `MIE_STORAGE_WRITE_QUEUE_MAX_SIZE` | `int` | `512` | No | Bounded write queue capacity with backpressure (`8`–`10000`) |
| `MIE_STORAGE_COMPACTION_COMPRESSION` | `Literal` | `zstd` | No | Parquet compression codec (`zstd` / `snappy` / `lz4` / `uncompressed`) |
| `MIE_ACQ_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | No | Fast-lane incremental provider priority order |
| `MIE_ACQ_HISTORY_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | No | Slow-lane historical backfill provider priority order |
| `MIE_ACQ_FETCH_CONCURRENCY` | `int` | `4` | No | Max concurrent per-symbol acquisition coroutines (`1`–`32`) |
| `MIE_ACQ_PROVIDER_QPS` | `float` | `2.0` | No | Global per-provider QPS cap (`0.1`–`50.0`) |
| `MIE_ACQ_MIN_REQUEST_INTERVAL_SECONDS` | `float` | `0.25` | No | Minimum delay between requests per provider (`0.0`–`30.0`s) |
| `MIE_ACQ_MAX_RETRIES` | `int` | `3` | No | Max retries before failing over to next provider (`0`–`10`) |
| `MIE_ACQ_REQUEST_TIMEOUT_SECONDS` | `float` | `15.0` | No | External market API request timeout (`1.0`–`120.0`s) |
| `MIE_ACQ_BATCH_WRITE_LIMIT` | `int` | `500` | No | Max bars batched per fast-lane write chunk (`1`–`10000`) |
| `MIE_ACQ_MAX_BACKFILL_YEARS` | `int` | `20` | No | Max historical backfill depth in years (`1`–`50`) |
| `MIE_ACQ_EM_COOLDOWN_SECONDS` | `float` | `300.0` | No | EastMoney `push2` process-wide cooldown after disconnect/rate limit (`0.0`–`3600.0`s) |
| `MIE_PROXY_URL` | `str \| None` | *(empty)* | No | Optional HTTP/HTTPS proxy URL for overseas endpoints (e.g., `http://127.0.0.1:7890`) |
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | No | Max entries in in-memory LRU cache (`>= 1`) |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | No | In-memory cache TTL in seconds (`>= 0`) |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | No | General background worker thread count (`>= 0`) |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | No | Max concurrent forecast/eval offloaded tasks (`1`–`8`) |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | No | Offloaded prediction timeout in seconds (`5.0`–`600.0`) |
| `MIE_ML_MAX_CONCURRENT_TRAINING` | `int` | `1` | No | Training queue concurrency cap (`1`–`4`, default `1` prevents CPU/RAM spikes) |
| `MIE_ML_PLUGIN_TIMEOUT_SECONDS` | `int` | `30` | No | Execution timeout guardrail for custom Python plugins (`1`–`300`s) |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | No | CPU scheduling guardrail percent (`10.0`–`100.0`) |
| `MIE_ENABLE_GPU` | `bool` | `false` | No | GPU device preference toggle |
| `MIE_NEWS_RETENTION_DAYS` | `int` | `90` | No | Local SQLite news retention window in days (`1`–`3650`, auto-pruned on sync) |
| `MIE_SCHEDULER_ENABLED` | `bool` | `true` | No | Enable lifespan-managed background maintenance scheduler & startup catch-up |

*(Optional external runtime environment overrides outside `Settings.model_fields`: `MIE_FINNHUB_API_KEY`, `MIE_ALPHAVANTAGE_API_KEY`, `MIE_MARKETAUX_API_KEY`, `MIE_LLM_PROVIDER_PRESET`, `MIE_LLM_BASE_URL`, `MIE_LLM_MODEL_NAME`, `MIE_LLM_API_KEY`, `MIE_LLM_FALLBACK_API_KEY`, `MIE_VAULT_BACKEND`, `MIE_VAULT_MASTER_KEY`, `MIE_APP_ROOT`, `MIE_CUSTOM_THEME_PATH`, `MIE_WEB_DIST_DIR`, `MIE_NEWS_ONNX_MODEL_PATH`, `MIE_ENFORCE_LOOPBACK_RATE_LIMIT`.)*

---

## 10. Authoritative News, Dual-LLM Gateway & Smart Network Split

* **Authoritative News Registry (`src/news/governance.py`)**:
  * **3 Keyless Direct Channels**: `cn_finance_wire` (Cailianpress telegraph & Sina 7x24), `authoritative_feeds` (XXE-safe XML RSS/Atom for OpenAI, NVIDIA Blog, Hugging Face, Federal Reserve, SEC, ECB, HKMA), and `aihot` (`aihot.news`, gzip/br negotiation, conditional `ETag` `304`, >= 60s throttle).
  * **3 Optional Keyed Structured Channels**: `finnhub`, `alphavantage`, `marketaux` (API keys stored solely in `data/config/news_providers.json`).
  * Generic web search engines are rejected with HTTP `422`.
* **Dual-LLM Failover (`src/llm/cloud_client.py`)**:
  * Built directly on `httpx` (zero heavy LLM SDKs). Supports presets `deepseek`, `dashscope`, `openai`, `gemini_compat`, `zhipu`, and `custom`. Local runtime types (`ollama` / `vllm`) are reserved behind `LocalLLMClientStub` and return HTTP `422` in `0.13.9`.
  * `FailoverCloudLLMClient` enforces per-request `asyncio.wait_for` hard cancellation on primary model timeout/error (`failover_timeout_seconds`) and transparently routes to your configured fallback model while surfacing triage codes (`llm_invalid_api`, `llm_network_proxy_required`).
* **Smart Proxy Split (`src/core/network_proxy.py`)**: Domestic Chinese news/exchange/LLM domains (`cls.cn`, `sina.com.cn`, `eastmoney.com`, `sse.com.cn`, `szse.cn`, `bse.cn`, `aihot.news`, `baostock.com`, `api.deepseek.com`, `dashscope.aliyuncs.com`, `open.bigmodel.cn`, `api.moonshot.cn`, `api.baichuan-ai.com`, `ark.cn-beijing.volces.com`, loopback) force `proxy=None, trust_env=False` (direct connection, zero proxy hop). Overseas hosts automatically respect `MIE_PROXY_URL` / UI proxy config / OS proxy.

---

## 11. Data Sources, Fallback Strategy & Reliability Notes

* **China Mainland Equities & Indices**: `BaoStockProvider` serves as primary stable historical/daily backbone; `AKShareProvider` tracks EastMoney (`push2`) and activates an automatic process cooldown circuit-breaker (`MIE_ACQ_EM_COOLDOWN_SECONDS=300`) that falls back directly to Sina Finance on connection drops/rate limits, with `YahooFinanceProvider` as tertiary backup.
* **HK / US Equities & Indices**: Routed between `YahooFinanceProvider` and `AKShareProvider` (never BaoStock).
* **TW / JP / KR Equities & Indices**: Served by `YahooFinanceProvider` by default, with configurable multi-active failover across `StooqProvider` (daily CSV backup) and `CustomHttpProvider` (HTTPS JSON/CSV templates with pinned-IP SSRF protection).
* **Quality Validation (`src/quality/validator.py`)**: Every ingested series passes OHLC ordering, price sanity (including stock-vs-index scale checks via `check_index_price_plausibility`), gap checks against region `TradingCalendar`, and checksum/audit logging (`PASS` -> tiered storage, critical anomalies -> `quarantine/`).

---

## 12. Engineering Directory Layout

```text
Market_Insight_Engine/
├── config/                   # `settings.py` (MIE_*), `logging_config.py` (SecretRedactingFilter), `custom_theme.css`
├── desktop/                  # `pywebview` resizable shell (`standard` 1600x1000, min 1024x640) with Win32 DPI, `window_state.json`, native Win32 tray & `PostMessageW` drag
├── docs/
│   ├── assets/readme/        # 7 refreshed UI screenshots for documentation
│   ├── CUSTOM_MODEL_PLUGIN_SDK_CN.md
│   └── UX_CHANGES_0.9.x.md
├── scripts/                  # `build_portable_release.py` (SHA-256 verified), `clean_cache.py`, `benchmark_hdd_storage.py`
├── src/                      # Canonical src-layout backend packages (`222` `.py` files, all <= `788` lines)
│   ├── acquisition/          # Providers (`akshare`, `baostock`, `yahoo`, `tushare`, `stooq`, `custom_http`, `mock`), seeds, scheduler, CLI & task manager
│   ├── alerts/               # 4-rule local Alert Engine & optional async pinned-SSRF Webhook delivery
│   ├── analysis/             # Polars indicators, breadth, sectors, relative performance, vectorized backtest lab (`backtest.py` + `backtest_engine.py`), offline MD/HTML/PDF/CSV exporter (`report_exporter.py`), resample & adjustments
│   ├── api/                  # FastAPI factory (`api.app:create_app`), `AppContainer` DI, SSE hubs (`MarketStreamHub`, `UnifiedJobsHub`), CSRF/auth/rate-limit & `/api/v1/*` routers
│   ├── core/                 # Domain entities, error codes, bounded `executors`, `data_view`, `fx_service`, `metrics`, `secret_vault`, `audit_log`, `network_proxy`, `provider_url_guard` & `version.py` (`0.13.9`)
│   ├── llm/                  # OpenAI-compatible async client (pooled HTTP + SSRF redirect guard), `FailoverCloudLLMClient`, local stub & owner-ACL secret store
│   ├── models/               # 29-feature `QuantFeaturePipeline`, `LeakageGuard`, Conformal calibrator, 7+1 predictors, `WalkForwardArena`, Python/ONNX plugin AST/sandbox SDK & templates
│   ├── news/                 # 6 authoritative news providers (`aihot` + 5 core), offline RRF semantic search, 5D AI analyzer & `event_study.py`
│   ├── portfolio/            # Local `Decimal` ledger (`weighted_avg` / `fifo`), trade batch importer (`openpyxl`), historical NAV/TWR/XIRR, rebalance & append-only `paper_journal.py`
│   ├── quality/              # Multi-market `TradingCalendar` (through 2028) & bar integrity validator
│   └── storage/              # `CompositeStorageEngine` (Hot/Cold-64 ZSTD Parquet, `WriteQueue`, DuckDB RO, SQLite WAL `V1–V19` + `FTS5` + `paper_*` + `research_runs`)
├── tests/                    # Domain-grouped offline security & unit test suites (`tests/security/`, `tests/unit/`)
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest frontend (`0.13.9`, 17 split `types/` modules, lazy i18n chunks, 5-tab `InsightDock`, 8-tab Settings, `TaskDrawer`, `TradeImportModal`, `PortfolioNavCard`, `BacktestLabModal`, local `public/fonts/*.woff2`)
├── .dockerignore             # Minimal container context exclusions
├── .env.example              # Verified 64-variable environment template + optional overrides
├── .gitignore                # Excludes `.cache/`, `/data/`, `/logs/`, secrets, keys, DBs, `web/node_modules/`, `web/dist/`, `*.exe`
├── CHANGELOG.md              # Full `v0.10.x`–`v0.13.9` change log
├── Dockerfile                # Digest-pinned Node 22 Alpine + Python 3.11.9-slim (`libgomp1`), read-only app dirs
├── docker-compose.yml        # Hardened loopback-default deployment (`market-insight-engine:0.13.9`)
├── LICENSE                   # MIT License
├── MANIFEST.in               # Source distribution rules (includes docs, UPGRADE.md & CHANGELOG.md)
├── pyproject.toml            # Packaging metadata (`0.13.9`), Ruff, Mypy & Pytest/Coverage config
├── README.md                 # English documentation (this file)
├── README_CN.md              # Simplified Chinese documentation ([README_CN.md](README_CN.md))
└── UPGRADE.md                # In-place upgrade (`0.6.8 -> 0.13.9`), backup & rollback guide
```

---

## 13. Key REST & SSE Endpoints (`/api/v1/*`)

Verified directly against `src/api/app.py` and `src/api/v1/*.py`:

| Domain | Method & Path | Purpose |
| :--- | :--- | :--- |
| **System & Logs** | `GET /api/v1/system/{health,auth-status,info,overview,metrics,diagnostics/quick-check,diagnostics/export}`, `POST/DELETE /api/v1/system/auth/session`, `POST /api/v1/system/cache/clear` | Service health (`version: "0.13.9"`), HttpOnly cookie auth session, observability metrics, redacted diagnostics bundle & multi-layer cache eviction |
| **Jobs Center** | `GET /api/v1/jobs`, `GET /api/v1/jobs/events` | Unified active-first task snapshot & shared SSE broadcast hub across acquisition, training & prediction |
| **Drawings & Alerts** | `GET/POST/DELETE /api/v1/market/drawings`, `GET/POST/PATCH/DELETE /api/v1/alerts/rules`, `GET /api/v1/alerts/events`, `GET/PUT /api/v1/alerts/webhook` | Case-sensitive chart drawing persistence (`1M` vs `1m`), 4-rule local alerts & optional global-off Webhook |
| **Schedules & DQ** | `GET/PUT /api/v1/system/schedules`, `POST /api/v1/system/schedules/{job_id}/run`, `GET /api/v1/system/quality/{summary,reports}`, `GET /api/v1/system/quarantine`, `POST /api/v1/system/quarantine/{id}/{refetch,release,dismiss}` | Automated maintenance schedules, DQ inspection audit & quarantine re-fetch/release/dismiss workflow |
| **System & Config** | `GET/PUT /api/v1/system/provider-config`, `GET /api/v1/system/logs`, `GET /api/v1/system/logs/stream`, `POST /api/v1/system/logs/export` | Sanitized data-source/proxy config, SSE log streaming & `.zip`/`.txt` diagnostics |
| **Storage** | `GET /api/v1/system/storage/stats`, `POST /api/v1/system/storage/compact`, `POST /api/v1/system/storage/intraday/prune` | Tiered Parquet/SQLite metrics, HDD compaction & intraday LRU pruning |
| **Market & FX** | `GET /api/v1/market/{profiles,securities,securities/counts,bars,quote,fx/rates}`, `POST /api/v1/market/intraday/fetch` | 6-market profiles, security catalog, OHLCV bars, quotes, 6-currency FX & intraday fetch |
| **Catalog & Watchlist** | `GET/POST/DELETE /api/v1/market/watchlist` (`?include_quotes=true`), `GET/PUT /api/v1/market/indices/config`, `GET /api/v1/market/indices/summary`, `POST /api/v1/market/securities/sync-catalog`, `GET /api/v1/market/securities/resolve`, `POST /api/v1/market/securities/register` | Watchlist CRUD & local D1 quote snapshots, Chrome-tab TopBar index strip (`0–20` items), online catalog sync & symbol resolution |
| **Acquisition** | `GET /api/v1/acquisition/pools`, `POST /api/v1/acquisition/preflight`, `POST /api/v1/acquisition/tasks`, `GET /api/v1/acquisition/tasks/{task_id}/events` | Preset pools, Preflight ETA/lane estimates, async task lifecycle & live SSE progress |
| **Analytics & Backtest** | `GET /api/v1/analysis/{indicators,breadth,sectors,relative-performance,backtest/templates,backtest/runs/{run_id}}`, `POST /api/v1/analysis/{backtest/run,reports/export}` | Vectorized technical indicators, breadth counts, sector rotation, multi-symbol vectorized backtest w/ A-share limit/T+1 guards, `run_id` replay & offline MD/HTML/PDF/CSV report export |
| **ML & Forecasting** | `GET /api/v1/prediction/{forecast,artifacts,walk-forward-report}`, `POST /api/v1/prediction/run`, `GET /api/v1/ml/{status,models,plugins}`, `GET /api/v1/ml/tasks/{task_id}/events`, `POST /api/v1/ml/{train,arena/run,models/prune,plugins/scan,plugins/{id}/trust,plugins/{id}/disable,plugins/{id}/self-test}`, `GET /api/v1/ml/arena/{leaderboard,export}` | Read-only `1D`–`20D` forecasts & unified model registry catalog, static AST scan, explicit SHA-256 trust & sandboxed self-test, async training/Arena w/ live SSE progress & pruning |
| **News & Event Study** | `GET /api/v1/news/{providers,config,status,items,events,search,event-study,event-study/samples}`, `PUT /api/v1/news/{config,providers/{provider_id}}`, `POST /api/v1/news/{sync,test-source,brief,semantic-index/rebuild,{news_id}/analyze}`, `GET/PUT/DELETE /api/v1/llm/config`, `POST /api/v1/llm/test-connection` | Authoritative news ingestion, 100% offline FTS5 + `tfidf_svd` RRF hybrid search, Event Study (`T-1..T+5` CAR w/ symbol-calendar-first alignment), cached 5D AI analysis, daily briefs & dual-LLM config |
| **Portfolio & Paper** | `GET/POST/PUT/DELETE /api/v1/portfolio/accounts`, `PATCH /api/v1/portfolio/accounts/{id}/cost-method`, `GET /api/v1/portfolio/accounts/{id}/nav`, `POST /api/v1/portfolio/accounts/{id}/rebalance`, `GET/POST/PUT/DELETE /api/v1/portfolio/trades`, `POST /api/v1/portfolio/trades/import/{parse,preview,commit}`, `GET/POST /api/v1/portfolio/paper/{state,signals,fills}`, `POST /api/v1/portfolio/paper/unfreeze`, `GET /api/v1/portfolio/{summary,export,risk-config}`, `PUT /api/v1/portfolio/{risk-config,alerts/{symbol}}`, `POST /api/v1/portfolio/health-brief` | Private accounts (`weighted_avg` / `fifo`), historical NAV/TWR/XIRR, target rebalance/DCA, 2,000-row CSV/Excel trade batch import, append-only simulation journal (`is_simulation: true`), FX valuation summary, backup, risk thresholds & AI Health Brief |

---

## 14. Testing, Quality Gates & Verified Baselines

Run all automated quality checks inside `.\.cache\.venv`:

```powershell
# Backend static checks & offline unit/security test suite (Windows PowerShell)
.\.cache\.venv\Scripts\python.exe -m ruff check config src desktop tests scripts
.\.cache\.venv\Scripts\python.exe -m mypy config src desktop
.\.cache\.venv\Scripts\python.exe -m pytest tests/ -m "not live" --no-cov -q
.\.cache\.venv\Scripts\python.exe -m desktop --self-test

# Frontend TypeScript, Vitest unit tests, production bundle & CSP verification
Set-Location web
npx tsc --noEmit
npm run test
npm run build
Set-Location ..
```

```bash
# Linux / macOS equivalent inside .cache/.venv
.cache/.venv/bin/python -m ruff check config src desktop tests scripts
.cache/.venv/bin/python -m mypy config src desktop
.cache/.venv/bin/python -m pytest tests/ -m "not live" --no-cov -q
cd web && npx tsc --noEmit && npm run test && npm run build && cd ..
```

```python
# Content Security Policy verification on web/dist/index.html (zero inline <script>)
import pathlib, re
html = pathlib.Path("web/dist/index.html").read_text(encoding="utf-8")
assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I)
assert pathlib.Path("web/dist/theme-init.js").exists()
```

### `v0.13.x`, `v0.12.x` & `v0.11.x` Release Highlights (Summary)
* **`v0.13.9` (Coordinated Release Candidate, `C01`–`C15`)**: Consolidated duplicate implementations across news helpers, Hook test runtime (`WEBTEST -932` lines), origin/SQLite coverage & checkpoint constants, market/news adapter helpers, forecast output & threshold policy helpers, unified SSE stream reader (with post-read cancellation guard), config/index/job/alert write paths, `BriefModalShell` (with SSR `document` guard), and `canvasUtils` HiDPI/drawdown renderer (`setTransform` reset); retained the `v0.13.2` frameless window drag & 8-direction resize fix; completed final source-audit hardening (NumPy 2.x mypy fixes, atomic SSD bar coverage writes, zombie checkpoint cleanup, read-only & diagnostics redaction, pinned embed zip-slip check, Win32 64-bit signatures & drag/DPI guards, SSE reader cleanup, brief modal stale-response guards, and non-finite canvas guards); net product delta `130,011 → 129,892` (`-119` physical / `-104` nonblank / `U8 -693`, `-0.0915%`); SQLite Schema remains **`V19`** (zero migrations).
* **`v0.12.7` (Coordinated Release, `UI21`–`UI22`)**: Adopted `useFormDraft` reducer for portfolio risk limits (`PortfolioPage.tsx`), added late-init & request-guard protection for `NewsLlmConfigForm` / `ProviderSettingsForm`, aligned trilingual dictionaries (`1,865` keys, `0` placeholder mismatches), fixed relative-UTC date fixture in `test_alerts_and_backtest.py`, and synchronized release version **`0.12.7`** across Python, Web, Docker, and docs (SQLite Schema remains **`V19`**, zero migrations).
* **`v0.12.1`–`v0.12.6` (Correctness, Async Consistency & UX Hardening)**: Unified portfolio account scope & immutable import snapshots, single-mapping delta tones, `createRequestGuard` + `AbortSignal` async isolation across Market/Prediction/Event Study/i18n, authoritative unified job counts & 3-state close guard, command palette keyboard/mouse/IME parity, hysteresis responsive layout (`1179/1180px`) & focus mode, 5 onboarding states, dual-layer Canvas rendering (hover never rebuilds base layer), acquisition preflight revision locks, 50-row semantic import table / 250-row logs window, portfolio drilldown & optional amount masking, prediction provenance & frozen backtest diff, and news/event-study round-trip state.
* **`v0.11.1`–`v0.11.6` (Zero-Trust Security, `V19` Paper Journal & Hardened Packaging)**: Pure-AST scan + explicit SHA-256 trust + isolated subprocess plugin sandbox, DNS-rebinding pinned SSRF guard, `MIE_VAULT_MASTER_KEY`, SQLite `V18 -> V19` append-only `paper_*` simulation journal & `research_runs`, `open_to_open` 1D target mode & Wilder RSI/Sortino alignment, `UnifiedJobsHub` real-time snapshot versioning, lazy i18n chunks, `ruff`/`mypy --strict` zero errors, SHA-256 pinned Python embeddable builder, and hardened read-only Docker Compose defaults.
* **Earlier `v0.9.x` Milestones**: Secret Vault (DPAPI/Keyring), read-only share mode, PIN lock, SSE market stream, 4-rule Alert Engine, Event Study, offline `tfidf_svd`+FTS5 RRF hybrid search, and CVD colorblind-safe theme are documented in [`docs/UX_CHANGES_0.9.x.md`](docs/UX_CHANGES_0.9.x.md) and [`CHANGELOG.md`](CHANGELOG.md).

### Verified Offline Test & Gate Coverage (`0.13.9`)

* **Backend Lint & Type Check**: `ruff check config src desktop tests scripts --no-fix` (`0` issues); `mypy --strict --explicit-package-bases config src desktop` (`0` issues across **236** source files, native Windows & `--platform win32`).
* **Offline Test Suite**: `pytest tests/unit tests/security -m "not live" --no-cov -q --tb=short` → **511/511 passed** (after updating `_FakeUser32` left-button guard mock in `test_desktop_portable_and_governance.py`), `1` upstream warning (`StarletteDeprecationWarning`). *Note: live network tests marked `live` are excluded in offline runs.*
* **Frontend Gates**: `npm run typecheck` (`0` errors), `vitest run` (**33** test files, **244** passed, `5.91s`, zero unhandled errors), `vite build` & external `theme-init.js` CSP verification (`CSP_OK`, default `zh-CN` entry 7-asset gzip **`230,393` B** ≤ `235,000` B, headroom **`4,607` B**; `App.tsx` = **379 lines**).
* **Desktop, Legacy Compat, Portable & Compose Smoke**: `python -m desktop --self-test` (`SELF_TEST_OK`), isolated `0.12.7 → 0.13.9 (cold cache + restart) → 0.12.7` SQLite `V19` round-trip (`SEED_OK` / `NEW_CYCLE_OK` / `ROLLBACK_OK`), `scripts/build_portable_release.py --dry-run` (`DRY_RUN_OK version=0.13.9`, zero writes), and `docker compose config --quiet` (`COMPOSE_CONFIG_OK`). *Interactive GUI/WebView2, DPI scaling, screen-reader, full portable ZIP build, Docker container runtime, and `live` network tests remain unexecuted.*

---

## 15. Known Limitations & Engineering Boundaries

* **Multi-Active Failover for TW / JP / KR**: Equities and indices in `TW`, `JP`, and `KR` support configurable failover across `YahooFinanceProvider`, `StooqProvider` (daily CSV backup), and `CustomHttpProvider` (HTTPS JSON/CSV templates guarded by DNS-rebinding pinned-IP SSRF protection). Real-time intraday bars remain dependent on upstream support.
* **Cloud-Only LLM Execution**: Supports cloud OpenAI-compatible gateways only; `provider_type="local"` (`ollama`/`vllm`) is reserved via `LocalLLMClientStub` and returns HTTP `422`.
* **Portfolio Equity & Backtest Basis**: Historical portfolio NAV replay (`TWR` / `XIRR`), `FIFO` vs `weighted_avg` accounting, and vectorized multi-symbol strategy backtesting run locally on `DataView(adj_type="qfq")` bars and offline SQLite ledgers without transmitting holdings externally.
* **Market Breadth & Survivorship Caveat**: Market breadth and offline catalog scans depend on bundled/synced active security rosters (`cn_a_catalog_seed.json.gz` & `global_catalog_seed.json.gz`) and display an explicit survivorship-bias notice in the UI.
* **Loopback Security Model**: Default access relies on `127.0.0.1` loopback binding, `TrustedHost`, and CSRF `Origin`/`Sec-Fetch-Site` validation rather than user login accounts; do not publish ports directly to untrusted networks without external reverse-proxy authentication.

---

## 16. License, Research Disclaimer & Related Documentation

* **License**: Released under the [**MIT License**](LICENSE).
* **Research Disclaimer**: Market Insight Engine is strictly an engineering and quantitative data workbench. Data quality, upstream availability, forecasts, news sentiment scores, and AI portfolio health briefs are informational only and **do not constitute financial, tax, legal, or investment advice**. Use at your own risk.
* **Related Documents**:
  * [README_CN.md](README_CN.md) — Simplified Chinese documentation
  * [UPGRADE.md](UPGRADE.md) — In-place upgrade, backup & rollback guide (`0.6.8 -> 0.13.9`)
  * [CHANGELOG.md](CHANGELOG.md) — Release history across `v0.10.x`, `v0.11.x`, `v0.12.x`, and `v0.13.x` (`v0.13.9`)
  * [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md) — Python AST-audited SDK & ONNX custom predictor plugin guide
  * [.env.example](.env.example) — Environment variable template
  * [pyproject.toml](pyproject.toml) — Package metadata, scripts, and tooling configuration
