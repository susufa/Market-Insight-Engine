# Market Insight Engine (`0.3.0`) — HTTP API Reference

Base URL (default): `http://127.0.0.1:8000`
Interactive OpenAPI docs (`MIE_ENV=development` only): `http://127.0.0.1:8000/docs`

## 1. Authentication & Rate Limiting

- **Bearer Authentication**: Protected endpoints validate `Authorization: Bearer <token>`.
  - Configure static token via `MIE_API_TOKEN` or inspect auto-generated development token at `.cache/runtime/api_token`.
  - In `MIE_ENV=production` / `unknown`, read endpoints (`require_read_auth_if_configured`) also enforce Bearer authentication.
- **Rate-Limit Buckets** (`api.rate_limit`):
  - `read` (`120/60s`), `heavy` (`20/60s`), `write` (`10/60s`), `prediction` (`1/3s` unified cooldown across prediction compute & evaluation routes), `auth_fail` lockout (`10/60s`).

### Request Example

```bash
curl -fsS -H "Authorization: Bearer $MIE_API_TOKEN" \
  "http://127.0.0.1:8000/api/v1/system/overview"
```

```powershell
# PowerShell
Invoke-RestMethod -Headers @{ Authorization = "Bearer $env:MIE_API_TOKEN" } `
  -Uri "http://127.0.0.1:8000/api/v1/market/watchlist"
```

---

## 2. Endpoints by Module (`/api/v1/*`)

### 2.1 System (`/api/v1/system`)

| Method | Path | Auth | Bucket | Description |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/system/health` | Public | `read` | Liveness probe returning `status`, `timestamp`, `version`, `step` |
| `GET` | `/api/v1/system/auth-status` | Public | `read` | Reports `auth_required`, `read_auth_required`, and current token validity |
| `GET` | `/api/v1/system/info` | Bearer | `read` | Runtime summary (`env`, Python version, OS, `data_root`, concurrency) |
| `GET` | `/api/v1/system/overview` | Env-Read | `read` | Local storage counts, latest bar date, watchlist count & provider status |
| `GET` | `/api/v1/system/provider-config` | Bearer | `read` | Masked upstream provider settings (HTTPS URLs, proxy, custom CA, token hint) |
| `PUT` | `/api/v1/system/provider-config` | Bearer | `write` | Persist provider tokens & SSRF-validated network configuration |

### 2.2 Market Data & Watchlist (`/api/v1/market`)

| Method | Path | Auth | Bucket | Description |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/market/securities` | Env-Read | `read` | Search local security directory (`market`, `search`, `limit`) |
| `GET` | `/api/v1/market/bars` | Env-Read | `read` | Query Parquet OHLCV bars (`symbol`, `timeframe`, `adj_type`, `limit`) |
| `GET` | `/api/v1/market/quote` | Env-Read | `read` | Latest stored quote & daily delta for `symbol` |
| `GET` | `/api/v1/market/watchlist` | Env-Read | `read` | List persisted user watchlist entries ordered by `sort_order` |
| `POST` | `/api/v1/market/watchlist` | Bearer | `write` | Add or update watchlist item (`symbol`, `note`, `sort_order`, max 500) |
| `DELETE` | `/api/v1/market/watchlist/{symbol}` | Bearer | `write` | Remove symbol from watchlist |

### 2.3 Acquisition & Metadata Sync (`/api/v1/acquisition`)

| Method | Path | Auth | Bucket | Description |
| :--- | :--- | :--- | :--- | :--- |
| `POST` | `/api/v1/acquisition/tasks` | Bearer | `write` | Start async batch acquisition job (`symbols`, `timeframe`, date range, provider) -> `202` |
| `GET` | `/api/v1/acquisition/tasks` | Bearer | `read` | List recent acquisition tasks with optional `status`, `limit`, `offset` |
| `GET` | `/api/v1/acquisition/tasks/{task_id}` | Bearer | `read` | Inspect task progress & per-symbol item states |
| `GET` | `/api/v1/acquisition/tasks/{task_id}/events` | Bearer | `read` | Server-Sent Events (`text/event-stream`) live task progress stream |
| `POST` | `/api/v1/acquisition/tasks/{task_id}/cancel` | Bearer | `write` | Cancel active acquisition task |
| `POST` | `/api/v1/acquisition/tasks/{task_id}/resume` | Bearer | `write` | Resume interrupted/partial acquisition task |
| `POST` | `/api/v1/acquisition/tasks/cleanup-zombies` | Bearer | `write` | Sweep stale active tasks left by ungraceful restarts |
| `GET` | `/api/v1/acquisition/providers/health` | Bearer | `read` | Passive provider readiness summary |
| `POST` | `/api/v1/acquisition/providers/test` | Bearer | `write` | Active connectivity & TLS/SSL probe (`akshare`, `tushare`, `custom`) |
| `POST` | `/api/v1/acquisition/metadata/sync` | Bearer | `write` | Lightweight SQLite metadata sync (`target`: `securities` \| `trading_calendar` \| `sectors` \| `adjustments`) |

### 2.4 Analytics (`/api/v1/analysis`)

| Method | Path | Auth | Bucket | Description |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/analysis/indicators` | Env-Read | `read` | Polars indicators (`MA`, `EMA`, `MACD`, `RSI`, `KDJ`, `BOLL`, `ATR`) |
| `GET` | `/api/v1/analysis/breadth` | Env-Read | `heavy` | Cross-sectional market advance/decline & return distribution breadth |
| `GET` | `/api/v1/analysis/sectors` | Env-Read | `heavy` | Dynamic sector strength (`sector_constituents`, fallback to `watchlist`, or empty + `hint`) |
| `GET` | `/api/v1/analysis/relative-performance` | Env-Read | `read` | Stock Beta, annualized Alpha, Pearson correlation & excess return vs benchmark |

### 2.5 Predictive Framework & Verification (`/api/v1/prediction`)

| Method | Path | Auth | Bucket | Description |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/prediction/models` | Env-Read | `read` | Catalog of registered built-in and `mie.predictors` plugin models |
| `GET` | `/api/v1/prediction/artifacts` | Bearer | `read` | Saved model artifacts on disk with SHA-256 manifest status |
| `POST` | `/api/v1/prediction/models/load` | Bearer | `write` | Verify SHA-256 manifest integrity & load persisted artifact |
| `DELETE` | `/api/v1/prediction/models/{model_id}` | Bearer | `write` | Safely remove saved model artifact |
| `GET` | `/api/v1/prediction/forecast` | Env-Read | `prediction` | Point-in-time non-blocking forecast with 80%/95% intervals (3s cooldown) |
| `GET` | `/api/v1/prediction/walk-forward-report` | Bearer | `prediction` | Purged walk-forward evaluation summary for single model (3s cooldown) |
| `POST` | `/api/v1/prediction/train` | Bearer | `prediction` | Sync or async (`async_mode=true` -> `202`) model training & evaluation (3s cooldown) |
| `POST` | `/api/v1/prediction/run` | Bearer | `prediction` | Unified one-click prediction (`recommended` / `compare_all`; fast `200` or cold-start `202` task, 3s cooldown) |
| `GET` | `/api/v1/prediction/tasks` | Bearer | `read` | List live & SQLite-persisted prediction tasks |
| `GET` | `/api/v1/prediction/tasks/{task_id}` | Bearer | `read` | Inspect prediction task status (`stage`, `device_used`, `result`) |
| `POST` | `/api/v1/prediction/tasks/{task_id}/cancel` | Bearer | `write` | Cooperatively cancel queued/running prediction job |
| `POST` | `/api/v1/prediction/evaluations/compare` | Bearer | `prediction` | Fair outer-split multi-model comparison persisted as JSON (3s cooldown) |
| `GET` | `/api/v1/prediction/evaluations` | Bearer | `read` | List saved comparison evaluation runs |
| `GET` | `/api/v1/prediction/evaluations/{evaluation_id}` | Bearer | `read` | Fetch single evaluation JSON record |
| `DELETE` | `/api/v1/prediction/evaluations/{evaluation_id}` | Bearer | `write` | Remove saved evaluation JSON report |

---

## 3. Canonical Business Error Codes (`ErrorCode` — 25 Codes)

All errors return JSON: `{"code": "...", "detail": "...", "meta": {...}, "request_id": "..."}` with `X-Request-ID` header. Frontend [`web/src/lib/errorMessages.ts`](../web/src/lib/errorMessages.ts) maps every code cleanly without exposing stack traces.

| Error Code | Typical HTTP | `meta` Fields | Frontend Action Behavior |
| :--- | :--- | :--- | :--- |
| `MIE_ERROR` | `500` | `{}` | Display generic error toast + `retry` |
| `INVALID_REQUEST` | `422` | `{}` | Prompt parameter correction (`none`) |
| `VALIDATION_ERROR` | `422` | `errors` | Prompt schema validation details (`none`) |
| `NOT_FOUND` | `404` | `resource`, `identifier` | Offer data update / verify symbol (`open_update`) |
| `INTERNAL_ERROR` | `500` | `{}` | Offer `retry` with `request_id` diagnostic |
| `AUTH_REQUIRED` | `401` | `{}` | Open API Bearer Token dialog (`open_auth`) |
| `AUTH_INVALID_TOKEN` | `401` | `{}` | Prompt token re-entry (`open_auth`) |
| `AUTH_LOCKED` | `429` | `retry_after` | Show lockout cooldown (`wait_retry`) |
| `RATE_LIMIT_EXCEEDED` | `429` | `retry_after` | Show sliding-window cooldown (`wait_retry`) |
| `DATA_SOURCE_UNAVAILABLE` | `503` | `source_id` | Direct to provider/network settings (`open_provider_settings`) |
| `DATA_SOURCE_RATE_LIMITED` | `429` | `source_id`, `retry_after` | Display source ID + countdown (`wait_retry`) |
| `DATA_SOURCE_SSL_ERROR` | `502` | `source_id` | Direct to HTTPS proxy / CA cert config (`open_provider_settings`) |
| `DATA_SOURCE_SCHEMA_CHANGED` | `502` | `source_id` | Warn upstream schema drift (`open_provider_settings`) |
| `NO_LOCAL_DATA` | `404` | `symbol` | Prompt fetching market bars (`open_update`) |
| `DATA_QUALITY_REJECTED` | `422` | `symbol` | Explain symbol quarantine rejection (`none`) |
| `DATA_LEAKAGE_DETECTED` | `500` | `{}` | Abort training/eval on causality breach (`none`) |
| `STORAGE_ATOMIC_WRITE_FAILED` | `500` | `{}` | Prompt checking disk permissions (`retry`) |
| `STORAGE_CORRUPTION` | `500` | `{}` | Warn artifact/storage integrity check failure (`none`) |
| `STORAGE_DISK_SPACE_LOW` | `507` | `available_gb`, `threshold_gb` | Alert operator to free disk space (`none`) |
| `MODEL_INTEGRITY_ERROR` | `422` / `500` | `{}` | Block tampered/unsafe model artifact load (`none`) |
| `PREDICTION_POOL_EXHAUSTED` | `503` | `retry_after` | Inform worker pool busy (`retry`) |
| `PREDICTION_TIMEOUT` | `504` | `{}` | Suggest shorter horizon / retry (`retry`) |
| `SMALL_SAMPLE_WARNING` | `200` / `422` | `sample_count` | Prompt fetching longer history (`open_update`) |
| `GPU_UNAVAILABLE` | `503` | `{}` | Inform CPU fallback (`retry`) |
| `GPU_OOM` | `503` | `model_name` | Suggest CPU execution fallback (`retry`) |
