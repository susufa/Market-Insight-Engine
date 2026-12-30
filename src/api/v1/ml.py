"""
src/api/v1/ml.py
~~~~~~~~~~~~~~~~
ML lifecycle, local training scheduler, Walk-Forward Arena, and model registry endpoints (`0.6.6`).

Endpoints:
- GET    /api/v1/ml/status                  — runtime readiness & model families summary
- POST   /api/v1/ml/train                   — enqueue local anti-leakage training task
- GET    /api/v1/ml/tasks                   — list recent training tasks
- GET    /api/v1/ml/tasks/{task_id}         — poll single training/arena task progress
- POST   /api/v1/ml/tasks/{task_id}/cancel  — cooperatively cancel active/queued task
- GET    /api/v1/ml/models                  — list registered models in SQLite
- PATCH  /api/v1/ml/models/{model_id}       — promote registered model as active default
- DELETE /api/v1/ml/models/{model_id}       — unregister model and remove safe artifact dir
- POST   /api/v1/ml/arena/run               — enqueue same-footprint multi-family Walk-Forward Arena
- GET    /api/v1/ml/arena/leaderboard       — fetch latest persisted same-footprint leaderboard
- GET    /api/v1/ml/arena/export            — export leaderboard report (`json` or `markdown`)
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1 import ml_plugins as _ml_plugins
from api.v1.market import get_storage
from config import get_settings
from core.security import sanitize_path_component, validate_symbol
from core.version import APP_VERSION
from models.arena import export_arena_markdown
from models.feature_pipeline import FEATURE_NAMES, FEATURE_SCHEMA_VERSION
from models.plugin_sdk import ensure_example_template, scan_custom_plugins  # noqa: F401
from models.predictors.factory import DEFAULT_ARENA_FAMILIES, list_builtin_model_specs
from models.training_manager import (
    DEFAULT_MODEL_RETENTION_KEEP_LATEST,
    MIN_VALID_BARS_FOR_TRAINING,
    TrainingQueueFullError,
    build_unified_model_catalog,
    get_training_manager,
    normalize_model_family,
)

router = APIRouter(
    prefix="/ml",
    tags=["ml"],
    dependencies=[Depends(require_auth)],
)
router.include_router(_ml_plugins.router)

_ML_TRAIN_SEMAPHORE = asyncio.Semaphore(2)
_ML_ARENA_SEMAPHORE = asyncio.Semaphore(1)
_MAX_QUEUED_ML_TASKS = 4
_ML_ACTION_LAST_TS: dict[tuple[str, str], float] = {}


async def _enforce_ml_capacity_and_cooldown(
    storage: Any,
    mgr: Any,
    *,
    action: str,
    symbol: str,
    cooldown_seconds: float = 0.0,
) -> None:
    """Prevent concurrent ML compute DoS and duplicate rapid submissions for the same symbol."""
    recent_tasks = await mgr.list_tasks(storage, limit=20)
    active_tasks = [
        t for t in recent_tasks if str(t.get("status", "")) in ("queued", "running", "cancelling")
    ]
    if len(active_tasks) >= _MAX_QUEUED_ML_TASKS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many ML training/arena tasks currently queued; try again shortly.",
            headers={"Retry-After": "5"},
        )
    for t in active_tasks:
        same_sym = str(t.get("symbol", "")).upper() == symbol.upper()
        if same_sym and str(t.get("task_type", "")).lower() == action:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"An active {action} task is already queued or running for '{symbol}'.",
                headers={"Retry-After": "3"},
            )
    key = (action, symbol.upper())
    if cooldown_seconds > 0:
        now = time.monotonic()
        last = _ML_ACTION_LAST_TS.get(key)
        if last is not None and (now - last) < cooldown_seconds:
            retry_after = max(1, int(cooldown_seconds - (now - last)) + 1)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"ML {action} cooldown active for '{symbol}'.",
                headers={"Retry-After": str(retry_after)},
            )
        _ML_ACTION_LAST_TS[key] = now


class MlStatusResponse(BaseModel):
    status: str = "active"
    version: str
    models_dir: str
    registered_models: int
    feature_schema_version: str = FEATURE_SCHEMA_VERSION
    feature_count: int = len(FEATURE_NAMES)
    max_concurrent_training: int = 1
    active_tasks: int = 0
    builtin_models: list[dict[str, Any]] = Field(default_factory=list)
    note: str = (
        "Local anti-leakage multi-family training, conformal calibration & Walk-Forward Arena."
    )


class MlTrainRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=24)
    horizons: list[int] = Field(default_factory=lambda: [1, 5, 20], min_length=1, max_length=5)
    model_family: str = Field(default="lightgbm")
    model_families: list[str] | None = Field(default=None, max_length=16)
    set_as_default: bool = Field(default=True)


class MlArenaRunRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=24)
    horizon: int = Field(default=5, ge=1, le=60)
    families: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ARENA_FAMILIES), min_length=2, max_length=16
    )
    set_champion_default: bool = Field(default=True)


class MlTrainingTaskResponse(BaseModel):
    task_id: str
    task_type: str = "training"
    symbol: str
    horizons: list[int]
    model_family: str
    status: str
    stage: str
    progress_pct: int
    current_family: str | None = None
    current_horizon: int | None = None
    current_fold: int = 0
    total_folds: int = 0
    elapsed_ms: float = 0.0
    stage_timings: dict[str, float] = Field(default_factory=dict)
    set_as_default: bool = True
    results: list[dict[str, Any]] | None = None
    error: str | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    batch_id: str | None = None
    batch_index: int = 0
    batch_total: int = 0
    updated_at: str


class MlModelRecord(BaseModel):
    model_id: str
    symbol: str | None = None
    model_name: str
    model_version: str
    horizon: int
    timeframe: str = "1d"
    adj_type: str = "qfq"
    data_snapshot_epoch: int | None = None
    write_epoch: int | None = None
    artifact_path: str
    model_family: str = "ridge"
    feature_schema_version: str = FEATURE_SCHEMA_VERSION
    sha256: str = ""
    file_size_bytes: int = 0
    is_default: bool = False
    metrics_json: dict[str, Any] | str | None = None
    oos_metrics: dict[str, Any] = Field(default_factory=dict)
    status: str = "ready"
    integrity_ok: bool = True
    created_at: str
    updated_at: str


class MlPruneModelsRequest(BaseModel):
    symbol: str | None = None
    keep_latest: int = Field(default=DEFAULT_MODEL_RETENTION_KEEP_LATEST, ge=1, le=20)


class MlPruneModelsResponse(BaseModel):
    pruned_count: int
    kept_count: int
    freed_bytes: int
    pruned_model_ids: list[str] = Field(default_factory=list)


class MlModelPatchRequest(BaseModel):
    is_default: bool = True


class MlModelDeleteResponse(BaseModel):
    deleted: bool
    model_id: str


@router.get(
    "/status",
    response_model=MlStatusResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_ml_status() -> MlStatusResponse:
    """Return active ML training, built-in model families & registry status."""
    settings = get_settings()
    ensure_example_template(settings.custom_models_dir)
    storage = await get_storage()
    mgr = get_training_manager()
    model_count = await storage.sqlite.count_model_registry()
    tasks = await mgr.list_tasks(storage, limit=50)
    active = sum(1 for t in tasks if t.get("status") in ("queued", "running", "cancelling"))
    return MlStatusResponse(
        status="active",
        version=APP_VERSION,
        models_dir=str(settings.models_dir),
        registered_models=model_count,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        feature_count=len(FEATURE_NAMES),
        max_concurrent_training=mgr.max_concurrent,
        active_tasks=active,
        builtin_models=list_builtin_model_specs(),
    )


@router.post(
    "/train",
    response_model=MlTrainingTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_write)],
)
async def trigger_local_training(request: MlTrainRequest) -> MlTrainingTaskResponse:
    """Validate historical bar depth (>= 95 bars) and enqueue an async local training task."""
    clean_symbol = validate_symbol(request.symbol)
    raw_families = (
        request.model_families if request.model_families else [request.model_family]
    )
    try:
        families = list(dict.fromkeys(normalize_model_family(f) for f in raw_families))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not families:
        raise HTTPException(status_code=422, detail="At least one valid model family is required.")

    clean_horizons = sorted({int(h) for h in request.horizons if 1 <= int(h) <= 60})
    if not clean_horizons:
        raise HTTPException(
            status_code=422, detail="At least one valid horizon (1..60) is required."
        )

    storage = await get_storage()
    mgr = get_training_manager()
    async with _ML_TRAIN_SEMAPHORE:
        await _enforce_ml_capacity_and_cooldown(
            storage,
            mgr,
            action="train",
            symbol=clean_symbol,
        )
        valid_bars = await mgr.count_valid_training_bars(storage, clean_symbol)
        if valid_bars < MIN_VALID_BARS_FOR_TRAINING:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Insufficient historical daily bars for '{clean_symbol}': "
                    f"found {valid_bars}, need at least {MIN_VALID_BARS_FOR_TRAINING}."
                ),
            )

        try:
            if len(families) > 1:
                batch_tasks = await mgr.submit_training_batch(
                    storage=storage,
                    symbol=clean_symbol,
                    horizons=clean_horizons,
                    model_families=families,
                    set_as_default=request.set_as_default,
                )
                task_dict = batch_tasks[0]
            else:
                task_dict = await mgr.submit_training(
                    storage=storage,
                    symbol=clean_symbol,
                    horizons=clean_horizons,
                    model_family=families[0],
                    set_as_default=request.set_as_default,
                )
        except TrainingQueueFullError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": "5"},
            ) from exc
    return MlTrainingTaskResponse.model_validate(task_dict)


@router.post(
    "/arena/run",
    response_model=MlTrainingTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit_write)],
)
async def trigger_arena_run(request: MlArenaRunRequest) -> MlTrainingTaskResponse:
    """Enqueue a same-footprint multi-family Walk-Forward Arena benchmark on local history."""
    clean_symbol = validate_symbol(request.symbol)
    try:
        normalized_families = [normalize_model_family(f) for f in request.families]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    storage = await get_storage()
    mgr = get_training_manager()
    async with _ML_ARENA_SEMAPHORE:
        await _enforce_ml_capacity_and_cooldown(
            storage,
            mgr,
            action="arena",
            symbol=clean_symbol,
        )
        valid_bars = await mgr.count_valid_training_bars(storage, clean_symbol)
        if valid_bars < MIN_VALID_BARS_FOR_TRAINING:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Insufficient historical daily bars for '{clean_symbol}': "
                    f"found {valid_bars}, need at least {MIN_VALID_BARS_FOR_TRAINING}."
                ),
            )

        try:
            task_dict = await mgr.submit_arena(
                storage=storage,
                symbol=clean_symbol,
                horizon=request.horizon,
                families=normalized_families,
                set_champion_default=request.set_champion_default,
            )
        except TrainingQueueFullError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": "5"},
            ) from exc
    return MlTrainingTaskResponse.model_validate(task_dict)


@router.get("/arena/leaderboard", dependencies=[Depends(rate_limit_read)])
async def get_arena_leaderboard(
    symbol: str = Query(..., min_length=1, max_length=24),
    horizon: int | None = Query(default=None, ge=1, le=60),
) -> dict[str, Any] | None:
    """Return latest persisted Walk-Forward Arena leaderboard & fairness footprint (or null)."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()
    return await storage.sqlite.get_latest_ml_arena_run(symbol=clean_symbol, horizon=horizon)


@router.get("/arena/export", dependencies=[Depends(rate_limit_read)])
async def export_arena_report(
    symbol: str = Query(..., min_length=1, max_length=24),
    horizon: int | None = Query(default=None, ge=1, le=60),
    format: Literal["json", "markdown"] = Query(default="json"),
) -> Response:
    """Export latest persisted Walk-Forward Arena report in downloadable JSON or Markdown."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()
    run = await storage.sqlite.get_latest_ml_arena_run(symbol=clean_symbol, horizon=horizon)
    if run is None:
        raise HTTPException(
            status_code=404,
            detail=f"No Walk-Forward Arena run found for '{clean_symbol}'.",
        )
    safe_sym = clean_symbol.lower().replace(".", "_")
    h_val = int(run.get("horizon", horizon or 5))
    if format == "markdown":
        md = export_arena_markdown(run)
        return Response(
            content=md,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="arena_{safe_sym}_h{h_val}.md"'
            },
        )
    return Response(
        content=json.dumps(run, indent=2, ensure_ascii=False),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="arena_{safe_sym}_h{h_val}.json"'
        },
    )


@router.get(
    "/tasks",
    response_model=list[MlTrainingTaskResponse],
    dependencies=[Depends(rate_limit_read)],
)
async def list_training_tasks(
    limit: int = Query(default=20, ge=1, le=200),
) -> list[MlTrainingTaskResponse]:
    """List recent local ML training & arena tasks ordered newest-first."""
    storage = await get_storage()
    mgr = get_training_manager()
    rows = await mgr.list_tasks(storage, limit=limit)
    return [MlTrainingTaskResponse.model_validate(row) for row in rows]


_TERMINAL_ML_STATUSES = frozenset({"completed", "failed", "cancelled"})


_active_ml_sse_connections: int = 0


def get_active_ml_sse_connections() -> int:
    """Expose active ML training SSE stream count for metrics and diagnostics."""
    return _active_ml_sse_connections


@router.get(
    "/tasks/{task_id}/events",
    dependencies=[Depends(rate_limit_read)],
)
async def stream_training_task_events(task_id: str, request: Request) -> StreamingResponse:
    """Stream live ML training/arena progress updates over Server-Sent Events (SSE)."""
    clean_id = sanitize_path_component(task_id, field_name="task_id")
    storage = await get_storage()
    mgr = get_training_manager()
    initial = await mgr.get_task(storage, clean_id)
    if initial is None:
        raise HTTPException(status_code=404, detail=f"Training task '{clean_id}' not found.")

    from api.sse import (  # noqa: PLC0415
        create_sse_response,
        format_sse_error,
        format_sse_event,
        is_client_disconnected,
    )

    async def _event_stream() -> AsyncIterator[str]:
        global _active_ml_sse_connections
        from core.metrics import get_metrics_registry  # noqa: PLC0415

        _active_ml_sse_connections += 1
        get_metrics_registry().set_gauge("sse.ml_active", float(_active_ml_sse_connections))
        max_ticks = 3600
        last_signature: tuple[Any, ...] | None = None
        try:
            for tick in range(max_ticks):
                if await is_client_disconnected(request):
                    break
                row = initial if tick == 0 else await mgr.get_task(storage, clean_id)
                if row is None:
                    yield format_sse_error({"task_id": clean_id, "error": "NOT_FOUND"})
                    break

                status_val = str(row.get("status") or "").lower()
                sig = (
                    status_val,
                    row.get("stage"),
                    row.get("progress_pct"),
                    row.get("current_family"),
                    row.get("current_horizon"),
                    row.get("current_fold"),
                    row.get("total_folds"),
                    row.get("error"),
                )
                if sig != last_signature or status_val in _TERMINAL_ML_STATUSES:
                    payload = {
                        "task_id": row["task_id"],
                        "task_type": row.get("task_type", "training"),
                        "symbol": row.get("symbol"),
                        "horizons": row.get("horizons", []),
                        "model_family": row.get("model_family"),
                        "status": row.get("status"),
                        "stage": row.get("stage"),
                        "progress_pct": row.get("progress_pct", 0),
                        "current_family": row.get("current_family"),
                        "current_horizon": row.get("current_horizon"),
                        "current_fold": row.get("current_fold", 0),
                        "total_folds": row.get("total_folds", 0),
                        "elapsed_ms": row.get("elapsed_ms", 0.0),
                        "stage_timings": row.get("stage_timings", {}),
                        "results": (
                            row.get("results") if status_val in _TERMINAL_ML_STATUSES else None
                        ),
                        "error": row.get("error"),
                        "batch_id": row.get("batch_id"),
                        "batch_index": row.get("batch_index", 0),
                        "batch_total": row.get("batch_total", 0),
                        "updated_at": row.get("updated_at"),
                    }
                    yield format_sse_event(payload)
                    last_signature = sig

                if status_val in _TERMINAL_ML_STATUSES:
                    break
                await asyncio.sleep(0.25)
        finally:
            _active_ml_sse_connections = max(0, _active_ml_sse_connections - 1)
            get_metrics_registry().set_gauge("sse.ml_active", float(_active_ml_sse_connections))

    return create_sse_response(_event_stream())


@router.get(
    "/tasks/{task_id}",
    response_model=MlTrainingTaskResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def get_training_task(task_id: str) -> MlTrainingTaskResponse:
    """Return status and progress telemetry for a training/arena task."""
    clean_id = sanitize_path_component(task_id, field_name="task_id")
    storage = await get_storage()
    mgr = get_training_manager()
    row = await mgr.get_task(storage, clean_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Training task '{clean_id}' not found.")
    return MlTrainingTaskResponse.model_validate(row)


@router.post(
    "/tasks/{task_id}/cancel",
    response_model=MlTrainingTaskResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def cancel_training_task(task_id: str) -> MlTrainingTaskResponse:
    """Request cooperative cancellation of a queued or running training/arena task."""
    clean_id = sanitize_path_component(task_id, field_name="task_id")
    storage = await get_storage()
    mgr = get_training_manager()
    row = await mgr.cancel_task(storage, clean_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Training task '{clean_id}' not found.")
    return MlTrainingTaskResponse.model_validate(row)


@router.post(
    "/batches/{batch_id}/cancel",
    response_model=list[MlTrainingTaskResponse],
    dependencies=[Depends(rate_limit_write)],
)
async def cancel_training_batch(batch_id: str) -> list[MlTrainingTaskResponse]:
    """Cancel all queued or running training tasks sharing `batch_id`."""
    clean_batch_id = sanitize_path_component(batch_id, field_name="batch_id")
    storage = await get_storage()
    mgr = get_training_manager()
    rows = await mgr.cancel_batch(storage, clean_batch_id)
    return [MlTrainingTaskResponse.model_validate(r) for r in rows]


@router.get(
    "/models",
    response_model=list[MlModelRecord],
    dependencies=[Depends(rate_limit_read)],
)
async def list_registered_models(
    symbol: str | None = Query(default=None),
    model_family: str | None = Query(default=None),
    horizon: int | None = Query(default=None, ge=1, le=60),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[MlModelRecord]:
    """List persisted trained models unified across SQLite `model_registry` and disk manifests."""
    from api.v1.prediction import get_prediction_registry  # noqa: PLC0415

    storage = await get_storage()
    rows = await build_unified_model_catalog(
        storage=storage,
        registry=get_prediction_registry(),
        symbol=symbol,
        model_family=model_family,
        horizon=horizon,
        limit=limit,
    )
    return [MlModelRecord.model_validate(row) for row in rows]


@router.post(
    "/models/prune",
    response_model=MlPruneModelsResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def prune_registered_models(payload: MlPruneModelsRequest) -> MlPruneModelsResponse:
    """Enforce model artifact retention policy (keeps default + best OOS + latest N)."""
    storage = await get_storage()
    mgr = get_training_manager()
    summary = await mgr.prune_models(
        storage,
        symbol=payload.symbol,
        keep_latest=payload.keep_latest,
    )
    return MlPruneModelsResponse.model_validate(summary)


@router.patch(
    "/models/{model_id}",
    response_model=MlModelRecord,
    dependencies=[Depends(rate_limit_write)],
)
async def patch_registered_model(
    model_id: str,
    payload: MlModelPatchRequest,
) -> MlModelRecord:
    """Update registered model metadata (e.g. set as active default for symbol+horizon)."""
    clean_id = sanitize_path_component(model_id, field_name="model_id")
    storage = await get_storage()
    existing = await storage.sqlite.get_model_registry_entry(clean_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Model '{clean_id}' not found.")
    if payload.is_default:
        updated = await storage.sqlite.set_default_model_registry(clean_id)
        if updated is not None:
            return MlModelRecord.model_validate(updated)
    return MlModelRecord.model_validate(existing)


@router.delete(
    "/models/{model_id}",
    response_model=MlModelDeleteResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def delete_registered_model(model_id: str) -> MlModelDeleteResponse:
    """Unregister a trained model from SQLite and remove its disk artifact directory."""
    clean_id = sanitize_path_component(model_id, field_name="model_id")
    storage = await get_storage()
    mgr = get_training_manager()
    removed = await mgr.delete_model(storage, clean_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Model '{clean_id}' not found.")
    return MlModelDeleteResponse(deleted=True, model_id=clean_id)
