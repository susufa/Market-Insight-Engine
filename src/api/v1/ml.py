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
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from api.v1.market import get_storage
from config import get_settings
from core.security import sanitize_path_component, validate_symbol
from core.version import APP_VERSION
from models.arena import export_arena_markdown
from models.feature_pipeline import FEATURE_NAMES, FEATURE_SCHEMA_VERSION
from models.plugin_sdk import ensure_example_template, scan_custom_plugins
from models.predictors.factory import DEFAULT_ARENA_FAMILIES, list_builtin_model_specs
from models.training_manager import (
    MIN_VALID_BARS_FOR_TRAINING,
    get_training_manager,
    normalize_model_family,
)

router = APIRouter(prefix="/ml", tags=["ml"])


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
    set_as_default: bool = Field(default=True)


class MlArenaRunRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=24)
    horizon: int = Field(default=5, ge=1, le=60)
    families: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ARENA_FAMILIES), min_length=2, max_length=16
    )
    set_champion_default: bool = Field(default=True)


class CustomPluginRecord(BaseModel):
    plugin_id: str
    display_name: str
    version: str
    author: str
    plugin_type: Literal["python_sdk", "onnx_runtime"]
    audit_status: Literal["verified", "rejected", "runtime_unavailable"]
    rejection_reason: str | None = None
    line_number: int | None = None
    supported_horizons: list[int] = Field(default_factory=list)
    description: str = ""
    onnx_runtime_available: bool = False
    file_path: str
    sha256: str | None = None


class CustomPluginScanResponse(BaseModel):
    custom_dir: str
    template_file: str
    onnx_runtime_available: bool
    total_count: int
    verified_count: int
    rejected_count: int
    plugins: list[CustomPluginRecord] = Field(default_factory=list)


class MlTrainingTaskResponse(BaseModel):
    task_id: str
    task_type: str = "training"
    symbol: str
    horizons: list[int]
    model_family: str
    status: str
    stage: str
    progress_pct: int
    stage_timings: dict[str, float] = Field(default_factory=dict)
    set_as_default: bool = True
    results: list[dict[str, Any]] | None = None
    error: str | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str


class MlModelRecord(BaseModel):
    model_id: str
    symbol: str | None = None
    model_name: str
    model_version: str
    horizon: int
    timeframe: str = "1d"
    artifact_path: str
    model_family: str = "ridge"
    feature_schema_version: str = FEATURE_SCHEMA_VERSION
    sha256: str = ""
    file_size_bytes: int = 0
    is_default: bool = False
    metrics_json: dict[str, Any] | str | None = None
    status: str = "ready"
    created_at: str
    updated_at: str


class MlModelPatchRequest(BaseModel):
    is_default: bool = True


class MlModelDeleteResponse(BaseModel):
    deleted: bool
    model_id: str


@router.get("/status", response_model=MlStatusResponse)
async def get_ml_status() -> MlStatusResponse:
    """Return active ML training, built-in model families & registry status."""
    settings = get_settings()
    ensure_example_template(settings.custom_models_dir)
    storage = await get_storage()
    mgr = get_training_manager()
    model_count = await storage.sqlite.count_model_registry()
    tasks = await mgr.list_tasks(storage, limit=50)
    active = sum(1 for t in tasks if t.get("status") in ("queued", "running"))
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


@router.get("/plugins", response_model=CustomPluginScanResponse)
async def list_custom_plugins() -> CustomPluginScanResponse:
    """List & audit custom Python SDK plugins and ONNX models in `data/models/custom/`."""
    settings = get_settings()
    res = await asyncio.to_thread(
        scan_custom_plugins,
        settings.custom_models_dir,
        timeout_seconds=float(settings.ml_plugin_timeout_seconds),
    )
    return CustomPluginScanResponse.model_validate(res)


@router.post("/plugins/scan", response_model=CustomPluginScanResponse)
async def rescan_custom_plugins() -> CustomPluginScanResponse:
    """Force re-scan and AST security audit of `data/models/custom/`."""
    settings = get_settings()
    res = await asyncio.to_thread(
        scan_custom_plugins,
        settings.custom_models_dir,
        timeout_seconds=float(settings.ml_plugin_timeout_seconds),
    )
    return CustomPluginScanResponse.model_validate(res)


@router.post(
    "/train",
    response_model=MlTrainingTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_local_training(request: MlTrainRequest) -> MlTrainingTaskResponse:
    """Validate historical bar depth (>= 95 bars) and enqueue an async local training task."""
    clean_symbol = validate_symbol(request.symbol)
    try:
        family = normalize_model_family(request.model_family)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    clean_horizons = sorted({int(h) for h in request.horizons if 1 <= int(h) <= 60})
    if not clean_horizons:
        raise HTTPException(
            status_code=422, detail="At least one valid horizon (1..60) is required."
        )

    storage = await get_storage()
    mgr = get_training_manager()
    valid_bars = await mgr.count_valid_training_bars(storage, clean_symbol)
    if valid_bars < MIN_VALID_BARS_FOR_TRAINING:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Insufficient historical daily bars for '{clean_symbol}': "
                f"found {valid_bars}, need at least {MIN_VALID_BARS_FOR_TRAINING}."
            ),
        )

    task_dict = await mgr.submit_training(
        storage=storage,
        symbol=clean_symbol,
        horizons=clean_horizons,
        model_family=family,
        set_as_default=request.set_as_default,
    )
    return MlTrainingTaskResponse.model_validate(task_dict)


@router.post(
    "/arena/run",
    response_model=MlTrainingTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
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
    valid_bars = await mgr.count_valid_training_bars(storage, clean_symbol)
    if valid_bars < MIN_VALID_BARS_FOR_TRAINING:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Insufficient historical daily bars for '{clean_symbol}': "
                f"found {valid_bars}, need at least {MIN_VALID_BARS_FOR_TRAINING}."
            ),
        )

    task_dict = await mgr.submit_arena(
        storage=storage,
        symbol=clean_symbol,
        horizon=request.horizon,
        families=normalized_families,
        set_champion_default=request.set_champion_default,
    )
    return MlTrainingTaskResponse.model_validate(task_dict)


@router.get("/arena/leaderboard")
async def get_arena_leaderboard(
    symbol: str = Query(..., min_length=1, max_length=24),
    horizon: int | None = Query(default=None, ge=1, le=60),
) -> dict[str, Any] | None:
    """Return latest persisted Walk-Forward Arena leaderboard & fairness footprint (or null)."""
    clean_symbol = validate_symbol(symbol)
    storage = await get_storage()
    return await storage.sqlite.get_latest_ml_arena_run(symbol=clean_symbol, horizon=horizon)


@router.get("/arena/export")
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


@router.get("/tasks", response_model=list[MlTrainingTaskResponse])
async def list_training_tasks(
    limit: int = Query(default=20, ge=1, le=200),
) -> list[MlTrainingTaskResponse]:
    """List recent local ML training & arena tasks ordered newest-first."""
    storage = await get_storage()
    mgr = get_training_manager()
    rows = await mgr.list_tasks(storage, limit=limit)
    return [MlTrainingTaskResponse.model_validate(row) for row in rows]


@router.get("/tasks/{task_id}", response_model=MlTrainingTaskResponse)
async def get_training_task(task_id: str) -> MlTrainingTaskResponse:
    """Return status and progress telemetry for a training/arena task."""
    clean_id = sanitize_path_component(task_id, field_name="task_id")
    storage = await get_storage()
    mgr = get_training_manager()
    row = await mgr.get_task(storage, clean_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Training task '{clean_id}' not found.")
    return MlTrainingTaskResponse.model_validate(row)


@router.post("/tasks/{task_id}/cancel", response_model=MlTrainingTaskResponse)
async def cancel_training_task(task_id: str) -> MlTrainingTaskResponse:
    """Request cooperative cancellation of a queued or running training/arena task."""
    clean_id = sanitize_path_component(task_id, field_name="task_id")
    storage = await get_storage()
    mgr = get_training_manager()
    row = await mgr.cancel_task(storage, clean_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Training task '{clean_id}' not found.")
    return MlTrainingTaskResponse.model_validate(row)


@router.get("/models", response_model=list[MlModelRecord])
async def list_registered_models(
    symbol: str | None = Query(default=None),
    model_family: str | None = Query(default=None),
    horizon: int | None = Query(default=None, ge=1, le=60),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[MlModelRecord]:
    """List persisted trained models in SQLite `model_registry`."""
    storage = await get_storage()
    clean_sym = validate_symbol(symbol) if symbol else None
    clean_fam = normalize_model_family(model_family) if model_family else None
    rows = await storage.sqlite.list_model_registry(
        symbol=clean_sym,
        model_family=clean_fam,
        horizon=horizon,
        limit=limit,
    )
    return [MlModelRecord.model_validate(row) for row in rows]


@router.patch("/models/{model_id}", response_model=MlModelRecord)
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


@router.delete("/models/{model_id}", response_model=MlModelDeleteResponse)
async def delete_registered_model(model_id: str) -> MlModelDeleteResponse:
    """Unregister a trained model from SQLite and remove its disk artifact directory."""
    clean_id = sanitize_path_component(model_id, field_name="model_id")
    storage = await get_storage()
    mgr = get_training_manager()
    removed = await mgr.delete_model(storage, clean_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Model '{clean_id}' not found.")
    return MlModelDeleteResponse(deleted=True, model_id=clean_id)
