"""
src/api/v1/prediction.py
~~~~~~~~~~~~~~~~~~~~~~~~
FastAPI endpoints for the Predictive Framework & Verification engine (`0.4.1`):
- GET    /api/v1/prediction/models               : Catalog of registered model families
- GET    /api/v1/prediction/artifacts            : Verified saved model manifests on disk
- POST   /api/v1/prediction/models/load          : Explicitly verify & load persisted artifact
- DELETE /api/v1/prediction/models/{model_id}    : Safely remove persisted artifact
- GET    /api/v1/prediction/forecast             : Point-in-time non-blocking forecast
- GET    /api/v1/prediction/walk-forward-report  : Non-blocking purged walk-forward report
- POST   /api/v1/prediction/train                : Sync or async bounded model training
- GET    /api/v1/prediction/tasks                : List prediction/training background jobs
- GET    /api/v1/prediction/tasks/{task_id}      : Inspect training background job status
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from api.auth import require_auth, require_read_auth_if_configured
from api.rate_limit import (
    rate_limit_prediction,
    rate_limit_read,
    rate_limit_write,
)
from api.v1 import prediction_eval as _pred_eval
from api.v1.market import get_storage
from api.v1.prediction_schemas import (
    LoadModelRequest,
    PredictionRunRequest,
    TrainRequest,
    _build_baseline_check,
    _build_consensus_summary,
    _check_weights_ready,
    _format_train_date,
    _prediction_result_from_registry_dict,
    _resolve_compute_device,
)
from config import get_settings
from core.data_view import aload_data_view
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from core.exceptions import (
    InvalidRequestError,
    ModelIntegrityError,
    NoLocalDataError,
)
from core.security import (
    sanitize_path_component,
    sanitize_public_error,
    validate_model_name,
    validate_symbol,
)
from models.entities import ModelScope, PredictionResult
from models.evaluation_service import ModelEvaluationService
from models.execution import (
    PredictionCancelledError,
    PredictionExecutionManager,
    PredictionExecutionTimeoutError,
    PredictionPoolExhaustedError,
)
from models.feature_pipeline import FEATURE_SCHEMA_VERSION
from models.registry import ModelRegistry
from models.thresholds import ThresholdMode
from models.training_manager import (
    build_unified_model_catalog,
    predict_with_registered_model,
)
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/prediction", tags=["Predictive Framework & Verification"])
router.include_router(_pred_eval.router)

_registries: dict[Path, ModelRegistry] = {}
_eval_services: dict[tuple[Path, Path], ModelEvaluationService] = {}
_execution_manager: PredictionExecutionManager | None = None


def get_prediction_registry() -> ModelRegistry:
    """Return registry bound to active `settings.models_dir` (isolates test roots cleanly)."""
    models_dir = get_settings().models_dir.resolve()
    reg = _registries.get(models_dir)
    if reg is None:
        reg = ModelRegistry(artifacts_dir=models_dir)
        _registries[models_dir] = reg
    return reg


def get_evaluation_service() -> ModelEvaluationService:
    """Return evaluation comparison service bound to active `settings.evaluations_dir`."""
    settings = get_settings()
    m_dir = settings.models_dir.resolve()
    e_dir = settings.evaluations_dir.resolve()
    svc = _eval_services.get((m_dir, e_dir))
    if svc is None:
        svc = ModelEvaluationService(
            registry=get_prediction_registry(),
            evaluations_dir=e_dir,
        )
        _eval_services[(m_dir, e_dir)] = svc
    return svc


def get_execution_manager() -> PredictionExecutionManager:
    """Return bounded non-blocking executor manager honoring runtime settings."""
    global _execution_manager
    settings = get_settings()
    if _execution_manager is None:
        _execution_manager = PredictionExecutionManager(
            max_concurrency=settings.prediction_max_concurrency,
            timeout_seconds=settings.prediction_task_timeout_seconds,
        )
    return _execution_manager


async def get_execution_manager_with_store() -> PredictionExecutionManager:
    """Return execution manager bound to active SQLite task store with startup recovery."""
    mgr = get_execution_manager()
    try:
        engine = await get_storage()
        store = getattr(engine, "sqlite", None)
        if store is not None and getattr(mgr, "_task_store", None) is not store:
            mgr.bind_task_store(store)
            # Recovery runs once at app startup (lifespan); only run here if not yet bound at boot.
            if not getattr(mgr, "_startup_recovered", False):
                await mgr.recover_interrupted_tasks()
                mgr._startup_recovered = True  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - defensive fallback when storage unavailable
        logger.debug("SQLite prediction task store binding skipped: %s", exc)
    return mgr


# =========================================================================== #
# Request & Response Schemas
# =========================================================================== #


def _ensure_registered_model(model_name: str) -> str:
    clean_name = str(validate_model_name(model_name))
    reg = get_prediction_registry()
    try:
        reg.get_model(clean_name)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Predictive model '{clean_name}' not found.",
        ) from exc
    return clean_name


# =========================================================================== #
# Helper to fetch bars from storage with synthetic isolation
# =========================================================================== #


async def _fetch_bars_for_symbol(
    engine: CompositeStorageEngine,
    symbol: str,
    limit: int = 1500,
    allow_synthetic: bool = False,
    adj_type: AdjustType = AdjustType.QFQ,
) -> list[MarketBar]:
    """Retrieve adjusted historical daily bars via `DataView` for model fitting or inference."""
    symbol = validate_symbol(symbol)
    settings = get_settings()
    if allow_synthetic and not settings.mock_data_allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Synthetic data is strictly forbidden when MIE_ALLOW_MOCK_DATA is disabled.",
        )

    try:
        view = await aload_data_view(
            engine,
            symbol,
            timeframe=Timeframe.D1,
            adj_type=adj_type,
            years=10,
            limit=None,
            allow_raw_fallback=True,
        )
        if view.bars:
            if len(view.bars) < 50:
                msg = f"Insufficient bars for '{symbol}' (need >= 50, found {len(view.bars)})."
                raise HTTPException(status_code=422, detail=msg)
            if settings.is_production_or_unknown and any(
                b.data_origin == DataOrigin.SYNTHETIC_TEST
                or str(b.source_id or "") in ("mock", "mock_synth")
                for b in view.bars
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Synthetic market data is prohibited in this environment.",
                )
            return list(view.bars[-limit:])
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Could not read bars from storage for %s: %s", symbol, exc)

    if not allow_synthetic:
        if settings.is_production_or_unknown:
            err_msg = f"No real historical bar data found in storage for symbol '{symbol}'."
        else:
            err_msg = (
                f"No real historical bar data found in storage for symbol '{symbol}'. "
                "Ingest real market data or pass allow_synthetic=true for offline demo mode."
            )
        raise HTTPException(status_code=404, detail=err_msg)

    from acquisition.providers.mock_provider import MockProvider  # noqa: PLC0415

    return MockProvider.generate_synthetic_bars(symbol, days=700)


# =========================================================================== #
# API Endpoints
# =========================================================================== #


@router.get(
    "/models",
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
def list_models() -> dict[str, Any]:
    """List all registered statistical baseline and ML model families."""
    models = get_prediction_registry().list_models()
    return {
        "count": len(models),
        "models": models,
    }


@router.get(
    "/artifacts",
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def list_saved_artifacts(
    symbol: str | None = Query(default=None),
    horizon: int | None = Query(default=None, ge=1, le=60),
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """List unified model catalog across SQLite `model_registry` and verified disk manifests."""
    engine = await get_storage()
    artifacts = await build_unified_model_catalog(
        storage=engine,
        registry=get_prediction_registry(),
        symbol=symbol,
        horizon=horizon,
        limit=limit,
    )
    return {"count": len(artifacts), "artifacts": artifacts}


@router.post(
    "/models/load",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def load_persisted_model(req: LoadModelRequest) -> dict[str, Any]:
    """Verify SHA-256 manifest integrity and explicitly load a saved model into memory."""
    reg = get_prediction_registry()
    try:
        if req.model_id:
            clean_id = sanitize_path_component(req.model_id, field_name="model_id")
            ident = reg.load_artifact_by_id(clean_id)
            return {
                "status": "loaded",
                "model_id": ident.model_id,
                "model_name": ident.model_name,
                "symbol": ident.symbol,
                "horizon": ident.horizon,
                "timeframe": ident.timeframe,
            }

        clean_symbol = validate_symbol(req.symbol)
        clean_model = _ensure_registered_model(req.model_name)
        ident = reg.resolve_identity(
            model_name=clean_model,
            symbol=clean_symbol,
            timeframe=req.timeframe,
            horizon=req.horizon,
            scope=req.scope,
            threshold_mode=req.threshold_mode,
        )
        reg.load_model(
            clean_model,
            identity=ident,
            symbol=clean_symbol,
            horizon=req.horizon,
            timeframe=req.timeframe,
            scope=req.scope,
            threshold_mode=req.threshold_mode,
        )
        return {
            "status": "loaded",
            "model_id": ident.model_id,
            "model_name": ident.model_name,
            "symbol": ident.symbol,
            "horizon": ident.horizon,
            "timeframe": ident.timeframe,
        }
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Requested model artifact was not found.",
        ) from exc
    except (InvalidRequestError, ModelIntegrityError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc


@router.delete(
    "/models/{model_id}",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def delete_persisted_model(model_id: str) -> dict[str, Any]:
    """Safely delete a persisted model artifact strictly within configured models directory."""
    try:
        clean_id = sanitize_path_component(model_id, field_name="model_id")
        deleted = get_prediction_registry().delete_artifact_by_id(clean_id)
    except InvalidRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Model artifact '{clean_id}' not found.",
        )
    return {"status": "deleted", "model_id": clean_id}


@router.get(
    "/forecast",
    response_model=PredictionResult,
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def get_forecast(
    request: Request,
    symbol: str = Query(default="600519.SH", description="Security symbol"),
    model_name: str = Query(default="lightgbm_quant_model", description="Model name"),
    model_id: str | None = Query(default=None, description="Explicit registered model ID"),
    model_family: str | None = Query(default=None, description="Explicit registered family"),
    horizon: int = Query(default=5, ge=1, le=60, description="Forecast horizon in days"),
    timeframe: Timeframe = Query(default=Timeframe.D1, description="Bar timeframe"),
    scope: ModelScope = Query(default=ModelScope.PER_SYMBOL, description="Model isolation scope"),
    threshold_mode: ThresholdMode = Query(
        default=ThresholdMode.HORIZON_SCALED, description="Directional threshold policy"
    ),
    allow_synthetic: bool = Query(default=False, description="Allow offline synthetic fallback"),
) -> PredictionResult:
    """
    Generate non-blocking point-in-time probabilistic forecast for `symbol` over `horizon` days.
    """
    clean_symbol = validate_symbol(symbol)
    clean_model = _ensure_registered_model(model_name)
    engine = await get_storage()
    bars = await _fetch_bars_for_symbol(engine, clean_symbol, allow_synthetic=allow_synthetic)
    if not bars:
        raise HTTPException(
            status_code=404, detail=f"No bar data available for symbol '{clean_symbol}'."
        )

    reg = get_prediction_registry()
    if timeframe == Timeframe.D1 and not allow_synthetic:
        reg_pred_dict = await predict_with_registered_model(
            storage=engine,
            symbol=clean_symbol,
            horizon=horizon,
            bars=bars,
            requested_model=clean_model,
            model_id=model_id,
            model_family=model_family,
        )
        if reg_pred_dict is not None:
            return _prediction_result_from_registry_dict(
                reg_pred_dict=reg_pred_dict,
                symbol=clean_symbol,
                timeframe=timeframe,
                horizon=horizon,
                scope=scope,
            )

    executor = await get_execution_manager_with_store()
    dedupe_key = (
        f"forecast:{clean_symbol}:{clean_model}:{model_id or ''}:{model_family or ''}:"
        f"{timeframe.value}:{horizon}:{scope.value}:{threshold_mode.value}:{int(allow_synthetic)}"
    )

    def _readonly_forecast_or_baseline() -> PredictionResult:
        ident = reg.resolve_identity(
            model_name=clean_model,
            symbol=clean_symbol,
            timeframe=timeframe,
            horizon=horizon,
            scope=scope,
            threshold_mode=threshold_mode,
        )
        try:
            reg.load_model(
                clean_model,
                identity=ident,
                symbol=clean_symbol,
                horizon=horizon,
                timeframe=timeframe,
                scope=scope,
                threshold_mode=threshold_mode,
            )
            res = reg.forecast(
                symbol=clean_symbol,
                bars=bars,
                model_name=clean_model,
                horizon=horizon,
                timeframe=timeframe,
                scope=scope,
                threshold_mode=threshold_mode,
                allow_autofit=False,
                persist_autofit=False,
            )
            res.status = "ready"
            res.requires_training = False
            res.write_epoch = int(getattr(engine, "write_epoch", 0))
            res.data_snapshot_epoch = res.write_epoch
            res.feature_schema_version = FEATURE_SCHEMA_VERSION
            return res
        except (FileNotFoundError, ModelIntegrityError, RuntimeError):
            baseline = reg.forecast_statistical_baseline(
                symbol=clean_symbol,
                bars=bars,
                requested_model_name=clean_model,
                horizon=horizon,
                timeframe=timeframe,
                scope=scope,
                threshold_mode=threshold_mode,
            )
            baseline.write_epoch = int(getattr(engine, "write_epoch", 0))
            baseline.data_snapshot_epoch = baseline.write_epoch
            return baseline

    try:
        return await executor.run_offloaded(
            _readonly_forecast_or_baseline,
            dedupe_key=dedupe_key,
            pool="inference",
        )
    except (
        HTTPException,
        PredictionExecutionTimeoutError,
        PredictionPoolExhaustedError,
        ModelIntegrityError,
    ):
        raise
    except ValueError as exc:
        msg = str(exc)
        if "insufficient" in msg.lower():
            logger.warning("Forecast skipped for %s: %s", clean_symbol, msg)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=sanitize_public_error(msg),
            ) from exc
        logger.error("Forecast failed for %s: %s", clean_symbol, exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Prediction computation failed. Inspect server logs with request_id.",
        ) from exc
    except Exception as exc:
        logger.error("Forecast failed for %s: %s", clean_symbol, exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Prediction computation failed. Inspect server logs with request_id.",
        ) from exc


@router.post("/train", dependencies=[Depends(require_auth)])
async def trigger_training(
    request: Request,
    req: TrainRequest,
    response: Response,
) -> dict[str, Any]:
    """
    Train or retrain an isolated model on historical bars with purged walk-forward
    validation and safe atomic artifact persistence.
    """
    clean_symbol = validate_symbol(req.symbol)
    clean_model = _ensure_registered_model(req.model_name)
    rate_limit_prediction(request)
    engine = await get_storage()
    bars = await _fetch_bars_for_symbol(engine, clean_symbol, allow_synthetic=req.allow_synthetic)
    if not bars:
        raise HTTPException(status_code=404, detail=f"No bars for {clean_symbol}")

    reg = get_prediction_registry()
    executor = await get_execution_manager_with_store()

    def _run_train(cancel_event: threading.Event | None = None) -> dict[str, Any]:
        summary = reg.train_and_evaluate(
            model_name=clean_model,
            bars=bars,
            horizon=req.horizon,
            symbol=clean_symbol,
            timeframe=req.timeframe,
            scope=req.scope,
            threshold_mode=req.threshold_mode,
            persist=True,
            cancel_event=cancel_event,
        )
        return {
            "status": "success",
            "symbol": clean_symbol,
            "model_name": clean_model,
            "model_id": summary.model_id,
            "artifact_persisted": summary.artifact_persisted,
            "summary": summary.model_dump(),
        }

    if req.async_mode:
        task_info = await executor.submit_training_task(
            _run_train,
            operation="train_and_evaluate",
            symbol=clean_symbol,
            model_name=clean_model,
            horizon=req.horizon,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        return {
            "status": "accepted",
            "task": task_info.model_dump(mode="json"),
        }

    res = await executor.run_offloaded(
        _run_train,
        dedupe_key=(
            f"train:{clean_symbol}:{clean_model}:{req.timeframe.value}:"
            f"{req.horizon}:{req.scope.value}:{req.threshold_mode.value}"
        ),
        pool="training",
    )
    return dict(res)


# =========================================================================== #
# Step 8 Unified One-Click Prediction Entry & Cooperative Cancellation
# =========================================================================== #


@router.post(
    "/run",
    summary="Unified fast-inference / async-training one-click prediction entrypoint",
    dependencies=[Depends(require_auth)],
)
async def run_prediction_endpoint(
    request: Request,
    req: PredictionRunRequest,
    response: Response,
) -> dict[str, Any]:
    """
    Execute fast inference (HTTP 200) when verified weights already exist, or enqueue
    bounded non-blocking background training (HTTP 202) when cold-starting or retraining.
    """
    clean_symbol = validate_symbol(req.symbol)
    primary_model = _ensure_registered_model(req.model_name)

    if req.mode == "compare_all":
        target_models = list(
            dict.fromkeys(
                [
                    primary_model,
                    "naive_drift_baseline",
                    "ridge_linear_baseline",
                    "lightgbm_quant_model",
                ]
            )
        )
    else:
        target_models = [primary_model]

    rate_limit_prediction(request)
    engine = await get_storage()
    try:
        bars = await _fetch_bars_for_symbol(
            engine,
            clean_symbol,
            allow_synthetic=req.allow_synthetic,
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise NoLocalDataError(clean_symbol) from exc
        raise

    if not bars:
        raise NoLocalDataError(clean_symbol)

    device_used, device_notice = _resolve_compute_device(req.device_preference)
    reg = get_prediction_registry()
    executor = await get_execution_manager_with_store()
    fallback_date = bars[-1].ts.date().isoformat()

    if not req.force_retrain and req.timeframe == Timeframe.D1 and not req.allow_synthetic:
        reg_pred_dict = await predict_with_registered_model(
            storage=engine,
            symbol=clean_symbol,
            horizon=req.horizon,
            bars=bars,
            requested_model=primary_model,
            model_id=req.model_id,
            model_family=req.model_family,
        )
        if reg_pred_dict is not None:
            reg_pred = _prediction_result_from_registry_dict(
                reg_pred_dict=reg_pred_dict,
                symbol=clean_symbol,
                timeframe=req.timeframe,
                horizon=req.horizon,
                scope=ModelScope.PER_SYMBOL,
            )
            preds_list: list[PredictionResult] = [reg_pred]
            as_of_date = _format_train_date(
                str(reg_pred.trained_at or ""),
                fallback_date,
            )
            return {
                "execution_path": "fast_inference",
                "symbol": clean_symbol,
                "timeframe": req.timeframe.value,
                "horizon": req.horizon,
                "mode": req.mode,
                "device_used": device_used,
                "device_notice": device_notice,
                "weights_trained_as_of": as_of_date,
                "primary_prediction": reg_pred.model_dump(mode="json"),
                "model_predictions": [p.model_dump(mode="json") for p in preds_list],
                "consensus": _build_consensus_summary(preds_list),
                "baseline_check": _build_baseline_check(
                    reg, primary_model, clean_symbol, req.timeframe, req.horizon, len(bars)
                ),
            }

    # Fast-path check: all target models have verified fitted weights & force_retrain is False
    weights_as_of: str | None = None
    all_ready = not req.force_retrain
    if all_ready:
        for m_name in target_models:
            ready, as_of_str = _check_weights_ready(
                reg, m_name, clean_symbol, req.timeframe, req.horizon
            )
            if not ready:
                all_ready = False
                break
            if m_name == primary_model:
                weights_as_of = as_of_str or fallback_date

    def _infer_all() -> dict[str, Any]:
        preds: list[PredictionResult] = []
        for m_name in target_models:
            pred = reg.forecast(
                symbol=clean_symbol,
                bars=bars,
                model_name=m_name,
                horizon=req.horizon,
                timeframe=req.timeframe,
                scope=ModelScope.PER_SYMBOL,
                threshold_mode=ThresholdMode.HORIZON_SCALED,
                allow_autofit=False,
            )
            preds.append(pred)
        primary_pred = next(
            (p for p in preds if p.model_name == primary_model),
            preds[0],
        )
        as_of_date = weights_as_of or _format_train_date(
            primary_pred.train_date_range[1] if primary_pred.train_date_range else "",
            fallback_date,
        )
        return {
            "execution_path": "fast_inference",
            "symbol": clean_symbol,
            "timeframe": req.timeframe.value,
            "horizon": req.horizon,
            "mode": req.mode,
            "device_used": device_used,
            "device_notice": device_notice,
            "weights_trained_as_of": as_of_date,
            "primary_prediction": primary_pred.model_dump(mode="json"),
            "model_predictions": [p.model_dump(mode="json") for p in preds],
            "consensus": _build_consensus_summary(preds),
            "baseline_check": _build_baseline_check(
                reg, primary_model, clean_symbol, req.timeframe, req.horizon, len(bars)
            ),
        }

    if all_ready:
        dedupe_key = (
            f"run_fast:{clean_symbol}:{req.mode}:{primary_model}:"
            f"{req.timeframe.value}:{req.horizon}"
        )
        return await executor.run_offloaded(_infer_all, dedupe_key=dedupe_key, pool="inference")

    # Slow path: submit bounded async background training + calibration pipeline (HTTP 202)
    def _slow_train_pipeline(
        cancel_event: threading.Event | None = None,
        stage_callback: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        if stage_callback:
            stage_callback("features")
        if cancel_event and cancel_event.is_set():
            raise PredictionCancelledError("Prediction task cancelled during feature check.")

        if stage_callback:
            stage_callback("training")
        for m_name in target_models:
            if cancel_event and cancel_event.is_set():
                raise PredictionCancelledError("Prediction task cancelled during training.")
            reg.train_and_evaluate(
                model_name=m_name,
                bars=bars,
                horizon=req.horizon,
                symbol=clean_symbol,
                timeframe=req.timeframe,
                scope=ModelScope.PER_SYMBOL,
                threshold_mode=ThresholdMode.HORIZON_SCALED,
                persist=True,
                cancel_event=cancel_event,
            )

        if stage_callback:
            stage_callback("calibration")
        if cancel_event and cancel_event.is_set():
            raise PredictionCancelledError("Prediction task cancelled before inference.")

        out = _infer_all()
        out["execution_path"] = "async_training"
        out["weights_trained_as_of"] = fallback_date
        return out

    task_info = await executor.submit_training_task(
        _slow_train_pipeline,
        operation="prediction_run",
        symbol=clean_symbol,
        model_name=primary_model,
        horizon=req.horizon,
        device_used=device_used,
        initial_stage="features",
    )
    response.status_code = status.HTTP_202_ACCEPTED
    return {
        "execution_path": "async_training",
        "symbol": clean_symbol,
        "timeframe": req.timeframe.value,
        "horizon": req.horizon,
        "mode": req.mode,
        "device_used": device_used,
        "device_notice": device_notice,
        "task": task_info.model_dump(mode="json"),
    }

__all__ = [
    "_ensure_registered_model",
    "_fetch_bars_for_symbol",
    "get_evaluation_service",
    "get_execution_manager",
    "get_execution_manager_with_store",
    "get_prediction_registry",
    "get_storage",
    "router",
]
