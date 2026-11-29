# Changelog

All notable changes to **Market Insight Engine (MIE)** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-11-29

First General Availability (GA) release following the `beta0.3.0` (Steps 1–12) stabilization and hardening cycle.

### Added

- **Containerization & One-Command Deployment**: Multi-stage `Dockerfile` (Node 22 frontend builder + Python 3.11-slim with `libgomp1` and non-root `mie` user UID `10001`), `.dockerignore`, and `docker-compose.yml` with persistent `./data` volume and healthcheck.
- **Dual-Platform CI/CD Pipelines**: `.github/workflows/ci.yml` (`ubuntu-latest` & `windows-latest` × Python `3.11`/`3.12`, Node `22` Vitest + CSP gate, Docker buildx check) and `.github/workflows/release.yml` (tag version verification, wheel/sdist + `SHA256SUMS.txt`, optional PyPI publish, GHCR container push, GitHub Release).
- **Frontend Terminal & Vitest Suite**: Dark-first dual theme (slate dark + warm paper light), external CSP-safe `theme-init.js`, React `ErrorBoundary`, localized error catalog (`errorMessages.ts`), watchlist CRUD, provider settings & connectivity probe modal, SSE task progress drawer, interactive candlestick + forecast uncertainty fan band workspace, CSV/JSON/Markdown exports (`exportUtils.ts`), and offline Vitest test suite (`errorMessages`, `exportUtils`, `api`).
- **Extensible Predictor Plugin Contract**: Upgraded `BasePredictor` contract, `ModelRegistry.register_model()` & `importlib.metadata.entry_points(group="mie.predictors")` plugin discovery, thread-safe `register_safe_serialization_format()`, reference `TemplateMomentumPredictor`, and `docs/CUSTOM_MODEL_GUIDE.md`.
- **SQLite V2 Schema & Durable Persistence**: Lightweight forward-only SQLite schema migration framework (`schema_migrations`), `watchlist`, `prediction_tasks` (with startup interrupted-task recovery), `sector_constituents`, and `trading_calendar` dynamic overrides.
- **Dynamic Sectors & Metadata Sync Endpoint**: Removed hardcoded sector stock map in favor of SQLite `sector_constituents` with graceful watchlist fallback and `POST /api/v1/acquisition/metadata/sync` (`securities`, `trading_calendar`, `sectors`, `adjustments`).
- **Governance & Engineering Documentation**: `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, `CODE_OF_CONDUCT.md`, GitHub Issue/PR templates, `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, and `docs/API.md`.

### Changed

- Consolidated all rebuildable caches, virtual environments, logs, and runtime files under `.cache/` (`scripts/clean_cache.py` protects `data/` and `web/node_modules/`).
- Unified canonical `src/` package layout and synchronized version constants across `src/core/version.py`, `pyproject.toml`, `web/package.json`, and `docker-compose.yml` to `0.3.0`.
- Updated `TradingCalendar` with 2025–2027 CN_A/HKEX statutory closures and separated `CN_A_FIXED_ANNUAL_HOLIDAYS` from `HKEX_FIXED_ANNUAL_HOLIDAYS` (fixing Oct 2/3 Hong Kong trading day detection).
- Refactored `AcquisitionScheduler.evaluate_sync_window()` for per-market close times (`15:00 CST` vs `16:00 HKT`) and full `datetime` arithmetic supporting cross-midnight `buffer_minutes >= 540`.
- Added strict leakage-free training-set scaling option (`standardize=True`) in `FeaturePipeline`.

### Fixed

- Resolved SQLite/Parquet concurrent write races and startup zombie task recovery across acquisition and prediction background executors.
- Eliminated dead/stale `beta` assertions and aligned all API error responses to the canonical `ErrorCode` taxonomy.

### Security

- Hardened DuckDB sandboxing, artifact SHA-256 manifest enforcement (zero `pickle`/`joblib`), SSRF upstream URL validation, right-most `X-Forwarded-For` trusted proxy parsing, Bearer auth failure lockout, CSV formula-injection neutralization, and strict CSP without inline scripts.
