# Market Insight Engine (`0.3.0`) — System Architecture

## 1. Layered System Architecture

```mermaid
flowchart TB
    subgraph UI["Frontend Terminal (React 19 + TypeScript + Vite 8 + Canvas)"]
        AppShell["Dark-First Dual Theme & ErrorBoundary"]
        Chart["High-DPI Candlestick + Indicators + Uncertainty Fan"]
        Docks["Provider Settings / Watchlist / SSE Task Drawer / Fair Benchmark"]
    end

    subgraph Gateway["FastAPI API Gateway (src/api/)"]
        MW["RequestID + Log Redaction + TrustedHost + CORS + Security Headers"]
        Auth["Constant-Time Bearer Auth + Sliding-Window Rate Limiter (Right-Most Trusted XFF)"]
        Routers["/api/v1/{system, market, acquisition, analysis, prediction}"]
    end

    subgraph Domain["Core Engines (src/)"]
        Acq["AcquisitionService + BarNormalizer + TradingCalendar + AcquisitionScheduler"]
        Ana["Polars Vectorized Indicators, Breadth, Dynamic Sectors, QFQ/HFQ Adjustments"]
        Pred["FeaturePipeline + LeakageGuard + Purged OOF + ModelRegistry (mie.predictors) + Bounded Executor"]
    end

    subgraph Storage["Composite Local Storage (src/storage/)"]
        Parquet["ParquetStorageManager (Atomic Partitions + Per-Symbol Locks)"]
        DuckDB["DuckDBEngine (allowed_directories Sandboxed OLAP)"]
        SQLite["SQLiteMetadataManager (WAL + V1/V2 Migrations + Audit & Tasks)"]
    end

    UI <-->|"HTTPS / Bearer + SSE"| Gateway
    Gateway --> Domain
    Acq --> Storage
    Ana --> Storage
    Pred --> Storage
```

## 2. Data Lineage & Zero-Leakage Pipeline

1. **Raw Provenance Capture**: Providers (`AKShareProvider` / custom `BaseProvider`) return unnormalized `RawProviderResponse` payloads archived as compressed `.json.gz` files with SHA-256 checksums recorded in SQLite `raw_response_audit`.
2. **Single-Pass Volume & Quality Normalization**: `BarNormalizer` applies exact market volume unit conversion (`LOT -> SHARE`) without double conversion, validates OHLC consistency & VWAP bounds, and writes valid rows to quarantine or atomic Parquet staging partitions before promotion.
3. **Composite Persistence & Concurrency Control**:
   - **Parquet**: Per-(symbol, timeframe) partitioned storage with atomic write-and-replace under thread/async locks.
   - **SQLite WAL (Schema v2)**: ACID tracking for `securities`, `adjustment_events`, `bar_coverage`, `acquisition_tasks`, `watchlist`, `prediction_tasks`, `sector_constituents`, and `trading_calendar`, managed via forward-only `schema_migrations`.
   - **DuckDB**: Read-only analytical OLAP scans constrained by native directory sandboxing (`allowed_directories`).
4. **Leakage-Free Feature & OOF Calibration Loop**:
   - `FeaturePipeline(standardize=True)` computes `fitted_feature_means`/`fitted_feature_stds` exclusively on training slices and raises `RuntimeError` if called prior to fitting.
   - `WalkForwardEvaluator` applies purged + embargoed temporal splits across uniform candidate model grids, computing out-of-sample `MetricRegistry` regression, 3-class direction (`ThresholdPolicy`), and calibrated 80%/95% interval metrics (`PICP` & Winkler Interval Score).
5. **Artifact Integrity Verification**: Models persist as pure JSON (`json_params_v1`) or LightGBM text (`lgbm_text_v1`) paired with SHA-256 `manifest.json` files validated strictly before loading.

## 3. Predictor Plugin Extensibility

- Predictors subclass `core.interfaces.predictor.BasePredictor` (`model_name`, `model_version`, `task_description`, `serialization_format`, `preferred_device`, `get_default_params`, `set_feature_names`, `fit`, `predict`, `evaluate`, `save`, `load`).
- External packages register under `[project.entry-points."mie.predictors"]` and are auto-discovered at `ModelRegistry(..., auto_discover_plugins=True)` startup without crashing on malformed third-party plugins.
- Custom serialization formats must be registered via `models.artifact_security.register_safe_serialization_format()`; insecure formats (`pickle`, `joblib`, `marshal`, `dill`, `yaml`, `eval`, `exec`, `cloudpickle`, `torch_pickle`) are permanently blocked.

See [`CUSTOM_MODEL_GUIDE.md`](CUSTOM_MODEL_GUIDE.md) for a walkthrough and [`template_predictor.py`](../src/models/baselines/template_predictor.py) for a working example.

## 4. Defense-in-Depth Security Boundaries

- **Loopback & Fail-Closed Production Mode**: Binds `127.0.0.1` by default; `MIE_ENV=production` enforces authentication on read endpoints (`effective_auth_require_for_reads=True`) and disables `MockProvider` / `allow_synthetic=true` (`403 Forbidden`).
- **SSRF & Credential Protection**: Provider URLs block private/loopback CIDRs (`validate_external_api_url`), API tokens stay out of `localStorage` (`sessionStorage` on UI; owner-ACL `0600` ephemeral token on host), and logs/errors pass through credential & path redaction.
- **CSP & Spreadsheet Safety**: `web/dist/index.html` contains zero inline scripts (externalized `theme-init.js`), and CSV cell export neutralizes `=`, `+`, `\t`, `@` formula prefixes.
