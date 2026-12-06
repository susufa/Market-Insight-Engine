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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from api.auth import require_auth, require_read_auth_if_configured
from api.rate_limit import (
    rate_limit_prediction,
    rate_limit_read,
    rate_limit_write,
)
from api.v1.market import get_storage
from config import get_settings
from core.entities import DataOrigin, Market, MarketBar, Timeframe
from core.exceptions import (
    InvalidRequestError,
    ModelIntegrityError,
    NoLocalDataError,
    NotFoundError,
)
from core.security import (
    sanitize_path_component,
    sanitize_public_error,
    validate_model_name,
    validate_symbol,
    validate_task_id,
)
from models.entities import ModelEvaluationSummary, ModelScope, PredictionResult
from models.evaluation_entities import EvaluationRunRecord
from models.evaluation_service import ModelEvaluationService
from models.execution import (
    PredictionCancelledError,
    PredictionExecutionManager,
    PredictionExecutionTimeoutError,
    PredictionPoolExhaustedError,
    PredictionTaskInfo,
)
from models.registry import ModelRegistry
from models.thresholds import ThresholdMode
from models.training_manager import predict_with_registered_model
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/prediction", tags=["Predictive Framework & Verification"])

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
            await mgr.recover_interrupted_tasks()
    except Exception as exc:  # pragma: no cover - defensive fallback when storage unavailable
        logger.debug("SQLite prediction task store binding skipped: %s", exc)
    return mgr


# =========================================================================== #
# Request & Response Schemas
# =========================================================================== #


class TrainRequest(BaseModel):
    symbol: str = Field(default="600519.SH", description="Security symbol to train on")
    model_name: str = Field(default="lightgbm_quant_model", description="Model identifier")
    horizon: int = Field(default=5, ge=1, le=60, description="Prediction horizon in trading days")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    scope: ModelScope = Field(default=ModelScope.PER_SYMBOL, description="Model isolation scope")
    threshold_mode: ThresholdMode = Field(
        default=ThresholdMode.HORIZON_SCALED, description="Directional probability threshold policy"
    )
    allow_synthetic: bool = Field(default=False, description="Allow offline synthetic mock data")
    async_mode: bool = Field(
        default=False,
        description="When true, enqueue training asynchronously and return task_id immediately.",
    )


class LoadModelRequest(BaseModel):
    model_id: str | None = Field(default=None, description="Exact saved artifact model_id")
    model_name: str = Field(default="lightgbm_quant_model", description="Model identifier")
    symbol: str = Field(default="600519.SH", description="Target symbol")
    horizon: int = Field(default=5, ge=1, le=60, description="Prediction horizon in trading days")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    scope: ModelScope = Field(default=ModelScope.PER_SYMBOL, description="Model isolation scope")
    threshold_mode: ThresholdMode = Field(
        default=ThresholdMode.HORIZON_SCALED, description="Directional threshold policy"
    )


class CompareModelsRequest(BaseModel):
    symbol: str = Field(default="600519.SH", description="Target security symbol")
    model_names: list[str] = Field(
        default_factory=lambda: [
            "naive_drift_baseline",
            "ridge_linear_baseline",
            "lightgbm_quant_model",
        ],
        min_length=1,
        max_length=8,
        description="Candidate models to compare on identical outer walk-forward splits",
    )
    horizon: int = Field(default=5, ge=1, le=60, description="Forecast horizon in trading days")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    scope: ModelScope = Field(default=ModelScope.PER_SYMBOL, description="Model isolation scope")
    threshold_mode: ThresholdMode = Field(
        default=ThresholdMode.HORIZON_SCALED, description="Directional threshold policy"
    )
    random_seed: int = Field(default=42, ge=0, le=2**31 - 1, description="Reproducibility seed")
    allow_synthetic: bool = Field(default=False, description="Allow offline synthetic mock data")
    persist: bool = Field(default=True, description="Persist reproducible evaluation JSON")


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
) -> list[MarketBar]:
    """Retrieve raw historical daily bars for model fitting or inference."""
    symbol = validate_symbol(symbol)
    settings = get_settings()
    if allow_synthetic and settings.is_production_or_unknown:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Synthetic data is strictly forbidden in production or unknown environments.",
        )

    try:
        now = datetime.now(tz=UTC)
        range_start = now - timedelta(days=365 * 10)
        raw_df = await engine.read_bars(
            symbol=symbol,
            timeframe=Timeframe.D1,
            start=range_start,
            end=now,
        )
        if raw_df is not None and not raw_df.is_empty():
            if raw_df.height < 50:
                msg = f"Insufficient bars for '{symbol}' (need >= 50, found {raw_df.height})."
                raise HTTPException(status_code=422, detail=msg)
            rows = raw_df.to_dicts()
            if settings.is_production_or_unknown and any(
                str(r.get("data_origin", "")) == DataOrigin.SYNTHETIC_TEST.value
                or str(r.get("source_id", "")) in ("mock", "mock_synth")
                for r in rows
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Synthetic market data is prohibited in this environment.",
                )
            raw_bars = [
                MarketBar(
                    symbol=symbol,
                    timeframe=Timeframe.D1,
                    ts=r["ts"],
                    open=r["open"],
                    high=r["high"],
                    low=r["low"],
                    close=r["close"],
                    volume=r["volume"],
                    amount=r["amount"],
                    source_id=r.get("source_id", "local_store"),
                    data_origin=DataOrigin(r.get("data_origin", "real_provider")),
                    source_interface=r.get("source_interface", "local_store"),
                    checksum=r.get("checksum", ""),
                )
                for r in rows
            ]
            return sorted(raw_bars, key=lambda b: b.ts)[-limit:]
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

    base_price = 1500.0 if "600519" in symbol else 100.0
    now = datetime.now(tz=UTC)
    bars_synth: list[MarketBar] = []
    price = base_price

    for i in range(700):
        dt = now - timedelta(days=700 - i)
        if dt.weekday() in (5, 6):
            continue
        drift = 0.0003 + 0.012 * ((i % 17) - 8) / 8.0
        price = max(10.0, price * (1.0 + drift))
        high = price * 1.015
        low = price * 0.985
        open_p = price * 0.998
        vol = 2000000.0 + (i % 10) * 150000.0

        bars_synth.append(
            MarketBar(
                symbol=symbol,
                ts=dt,
                timeframe=Timeframe.D1,
                open=round(open_p, 2),
                high=round(high, 2),
                low=round(low, 2),
                close=round(price, 2),
                volume=round(vol, 0),
                amount=round(vol * price, 2),
                market=Market.CN_A,
                source_id="mock_synth",
                source_interface="offline_synthetic_generator",
                data_origin=DataOrigin.SYNTHETIC_TEST,
                checksum="mock_synth_checksum",
            )
        )
    return bars_synth


# =========================================================================== #
# API Endpoints
# =========================================================================== #


@router.get(
    "/models",
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def list_models() -> dict[str, Any]:
    """List all registered statistical baseline and ML model families."""
    models = get_prediction_registry().list_models()
    return {
        "count": len(models),
        "models": models,
    }


@router.get(
    "/artifacts",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_saved_artifacts() -> dict[str, Any]:
    """List persisted model artifacts and manifest integrity status."""
    artifacts = get_prediction_registry().list_saved_artifacts()
    return {"count": len(artifacts), "artifacts": artifacts}


@router.post(
    "/models/load",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def load_persisted_model(req: LoadModelRequest) -> dict[str, Any]:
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
async def delete_persisted_model(model_id: str) -> dict[str, Any]:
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
    dependencies=[Depends(require_read_auth_if_configured)],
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
    rate_limit_prediction(request)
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
        f"forecast:{clean_symbol}:{clean_model}:{timeframe.value}:{horizon}:"
        f"{scope.value}:{threshold_mode.value}:{int(allow_synthetic)}"
    )

    try:
        return await executor.run_offloaded(
            lambda: reg.forecast(
                symbol=clean_symbol,
                bars=bars,
                model_name=clean_model,
                horizon=horizon,
                timeframe=timeframe,
                scope=scope,
                threshold_mode=threshold_mode,
            ),
            dedupe_key=dedupe_key,
        )
    except HTTPException:
        raise
    except PredictionExecutionTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Forecast execution timed out.",
        ) from exc
    except PredictionPoolExhaustedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Prediction worker pool is busy; retry shortly.",
        ) from exc
    except ModelIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc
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


@router.get(
    "/walk-forward-report",
    response_model=ModelEvaluationSummary,
    dependencies=[Depends(require_auth)],
)
async def get_walk_forward_report(
    request: Request,
    symbol: str = Query(default="600519.SH", description="Security symbol"),
    model_name: str = Query(default="lightgbm_quant_model", description="Model name"),
    horizon: int = Query(default=5, ge=1, le=60, description="Forecast horizon"),
    timeframe: Timeframe = Query(default=Timeframe.D1, description="Bar timeframe"),
    scope: ModelScope = Query(default=ModelScope.PER_SYMBOL, description="Model isolation scope"),
    threshold_mode: ThresholdMode = Query(
        default=ThresholdMode.HORIZON_SCALED, description="Directional threshold policy"
    ),
    allow_synthetic: bool = Query(default=False, description="Allow offline synthetic fallback"),
) -> ModelEvaluationSummary:
    """
    Execute non-blocking purged walk-forward out-of-sample cross validation.
    """
    clean_symbol = validate_symbol(symbol)
    clean_model = _ensure_registered_model(model_name)
    rate_limit_prediction(request)
    engine = await get_storage()
    bars = await _fetch_bars_for_symbol(engine, clean_symbol, allow_synthetic=allow_synthetic)
    if not bars:
        raise HTTPException(
            status_code=404, detail=f"No data available for symbol '{clean_symbol}'."
        )

    reg = get_prediction_registry()
    executor = await get_execution_manager_with_store()
    dedupe_key = (
        f"wf:{clean_symbol}:{clean_model}:{timeframe.value}:{horizon}:"
        f"{scope.value}:{threshold_mode.value}:{int(allow_synthetic)}"
    )

    try:
        return await executor.run_offloaded(
            lambda cancel_event: reg.train_and_evaluate(
                model_name=clean_model,
                bars=bars,
                horizon=horizon,
                symbol=clean_symbol,
                timeframe=timeframe,
                scope=scope,
                threshold_mode=threshold_mode,
                persist=True,
                cancel_event=cancel_event,
            ),
            dedupe_key=dedupe_key,
        )
    except HTTPException:
        raise
    except PredictionExecutionTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Walk-forward evaluation timed out.",
        ) from exc
    except PredictionPoolExhaustedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Prediction worker pool is busy; retry shortly.",
        ) from exc
    except ValueError as exc:
        msg = str(exc)
        if "insufficient" in msg.lower():
            logger.warning("Walk-forward evaluation skipped for %s: %s", clean_symbol, msg)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=sanitize_public_error(msg),
            ) from exc
        logger.error("Walk-forward evaluation failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Evaluation computation failed. Inspect server logs with request_id.",
        ) from exc
    except Exception as exc:
        logger.error("Walk-forward evaluation failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Evaluation computation failed. Inspect server logs with request_id.",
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

    try:
        res = await executor.run_offloaded(
            _run_train,
            dedupe_key=(
                f"train:{clean_symbol}:{clean_model}:{req.timeframe.value}:"
                f"{req.horizon}:{req.scope.value}:{req.threshold_mode.value}"
            ),
        )
        return dict(res)
    except PredictionExecutionTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Model training timed out.",
        ) from exc
    except PredictionPoolExhaustedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Prediction worker pool is busy; retry shortly.",
        ) from exc


@router.get(
    "/tasks",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_prediction_tasks(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    """List recent asynchronous training/evaluation tasks."""
    executor = await get_execution_manager_with_store()
    tasks = await executor.list_tasks_persisted(limit=limit)
    return {
        "count": len(tasks),
        "tasks": [t.model_dump(mode="json") for t in tasks],
    }


@router.get(
    "/tasks/{task_id}",
    response_model=PredictionTaskInfo,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_prediction_task(task_id: str) -> PredictionTaskInfo:
    """Inspect status of a submitted prediction training task."""
    clean_id = validate_task_id(task_id)
    executor = await get_execution_manager_with_store()
    info = await executor.get_task_persisted(clean_id)
    if info is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Prediction task '{clean_id}' not found.",
        )
    return info


@router.post(
    "/evaluations/compare",
    response_model=EvaluationRunRecord,
    dependencies=[Depends(require_auth)],
)
async def compare_models_fairly(
    request: Request,
    req: CompareModelsRequest,
) -> EvaluationRunRecord:
    """
    Execute fair multi-model walk-forward comparison on identical splits & target
    definition, persisting a reproducible JSON evaluation report.
    """
    clean_symbol = validate_symbol(req.symbol)
    for m in req.model_names:
        _ensure_registered_model(m)

    rate_limit_prediction(request)
    engine = await get_storage()
    bars = await _fetch_bars_for_symbol(engine, clean_symbol, allow_synthetic=req.allow_synthetic)
    if not bars:
        raise HTTPException(
            status_code=404, detail=f"No data available for symbol '{clean_symbol}'."
        )

    svc = get_evaluation_service()
    executor = get_execution_manager()
    dedupe_key = (
        f"cmp:{clean_symbol}:{','.join(req.model_names)}:{req.timeframe.value}:"
        f"{req.horizon}:{req.scope.value}:{req.threshold_mode.value}:{req.random_seed}:{int(req.allow_synthetic)}"
    )
    try:
        return await executor.run_offloaded(
            lambda cancel_event: svc.compare_models(
                bars,
                symbol=clean_symbol,
                horizon=req.horizon,
                timeframe=req.timeframe,
                model_names=req.model_names,
                threshold_mode=req.threshold_mode,
                scope=req.scope,
                random_seed=req.random_seed,
                persist=req.persist,
                cancel_event=cancel_event,
            ),
            dedupe_key=dedupe_key,
        )
    except HTTPException:
        raise
    except InvalidRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc
    except PredictionExecutionTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Model comparison evaluation timed out.",
        ) from exc
    except PredictionPoolExhaustedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Prediction worker pool is busy; retry shortly.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc


@router.get(
    "/evaluations",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_evaluation_runs(
    limit: int = Query(default=20, ge=1, le=100),
    symbol: str | None = Query(default=None),
) -> dict[str, Any]:
    """List saved reproducible multi-model evaluation runs."""
    clean_symbol = validate_symbol(symbol) if symbol else None
    runs = get_evaluation_service().list_runs(limit=limit, symbol=clean_symbol)
    return {"count": len(runs), "evaluations": runs}


@router.get(
    "/evaluations/{evaluation_id}",
    response_model=EvaluationRunRecord,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_evaluation_run(evaluation_id: str) -> EvaluationRunRecord:
    """Retrieve a single reproducible evaluation report by `evaluation_id`."""
    try:
        clean_id = sanitize_path_component(evaluation_id, field_name="evaluation_id")
        return get_evaluation_service().get_run(clean_id)
    except InvalidRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Requested evaluation report was not found.",
        ) from exc
    except ModelIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc


@router.delete(
    "/evaluations/{evaluation_id}",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_evaluation_run(evaluation_id: str) -> dict[str, Any]:
    """Safely delete a stored evaluation run within `evaluations_dir`."""
    try:
        clean_id = sanitize_path_component(evaluation_id, field_name="evaluation_id")
        deleted = get_evaluation_service().delete_run(clean_id)
    except InvalidRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Evaluation run '{clean_id}' not found.",
        )
    return {"status": "deleted", "evaluation_id": clean_id}


# =========================================================================== #
# Step 8 Unified One-Click Prediction Entry & Cooperative Cancellation
# =========================================================================== #


class PredictionRunRequest(BaseModel):
    symbol: str = Field(default="600519.SH", description="Canonical stock symbol")
    timeframe: Timeframe = Field(default=Timeframe.D1, description="Bar timeframe")
    horizon: int = Field(default=5, ge=1, le=60, description="Forecast horizon in trading days")
    mode: Literal["recommended", "compare_all"] = Field(
        default="recommended",
        description="recommended runs primary model; compare_all runs built-in ensemble",
    )
    model_name: str = Field(
        default="lightgbm_quant_model",
        description="Primary model identifier under recommended mode",
    )
    model_id: str | None = Field(
        default=None,
        description="Optional registered model ID override",
    )
    model_family: str | None = Field(
        default=None,
        description="Optional registered model family override",
    )
    force_retrain: bool = Field(
        default=False,
        description="Force background retraining even if verified weights already exist",
    )
    device_preference: Literal["auto", "cpu", "gpu"] = Field(
        default="auto",
        description="Compute device preference (falls back honestly to CPU when GPU absent)",
    )
    allow_synthetic: bool = Field(
        default=False,
        description="Allow offline synthetic mock fallback in non-production environments",
    )


def _resolve_compute_device(pref: Literal["auto", "cpu", "gpu"]) -> tuple[str, str | None]:
    """Resolve compute backend honestly without failing when optional GPU is unavailable."""
    settings = get_settings()
    if pref == "gpu" and not settings.enable_gpu:
        return (
            "cpu",
            "未检测到可用独立 GPU 加速（内置模型运行于有界 CPU 线程池），已切换 CPU 执行。",
        )
    return ("cpu", None)


def _format_train_date(raw: Any, fallback_date: str) -> str:
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, str) and len(raw) >= 10:
        return raw[:10]
    return fallback_date


def _check_weights_ready(
    reg: ModelRegistry,
    model_name: str,
    symbol: str,
    timeframe: Timeframe,
    horizon: int,
) -> tuple[bool, str | None]:
    """Return `(is_ready, weights_trained_as_of)` checking RAM first, then verified disk."""
    ident = reg.resolve_identity(
        model_name=model_name,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        scope=ModelScope.PER_SYMBOL,
        threshold_mode=ThresholdMode.HORIZON_SCALED,
    )
    key = ident.canonical_string()
    in_ram = reg.get_model(model_name, key=key)
    if getattr(in_ram, "_fitted", False):
        return True, _format_train_date(getattr(in_ram, "_train_end", None), "")

    try:
        loaded = reg.load_model(
            model_name,
            identity=ident,
            symbol=symbol,
            horizon=horizon,
            timeframe=timeframe,
            scope=ModelScope.PER_SYMBOL,
            threshold_mode=ThresholdMode.HORIZON_SCALED,
        )
        return True, _format_train_date(getattr(loaded, "_train_end", None), "")
    except (FileNotFoundError, ModelIntegrityError):
        return False, None


def _prediction_result_from_registry_dict(
    *,
    reg_pred_dict: dict[str, Any],
    symbol: str,
    timeframe: Timeframe,
    horizon: int,
    scope: ModelScope = ModelScope.PER_SYMBOL,
) -> PredictionResult:
    """Construct a `PredictionResult` cleanly from SHA-256 verified registered inference."""
    return PredictionResult(
        symbol=symbol,
        model_name=str(reg_pred_dict["model_name"]),
        model_version=str(reg_pred_dict["model_version"]),
        timeframe=timeframe,
        horizon=horizon,
        as_of=reg_pred_dict["as_of"],
        point_estimate=float(reg_pred_dict["point_estimate"]),
        lower_bound=float(reg_pred_dict["lower_bound"]),
        upper_bound=float(reg_pred_dict["upper_bound"]),
        lower_bound_95=float(reg_pred_dict.get("lower_bound_95", reg_pred_dict["lower_bound"])),
        upper_bound_95=float(reg_pred_dict.get("upper_bound_95", reg_pred_dict["upper_bound"])),
        confidence=float(reg_pred_dict.get("confidence", 0.80)),
        probabilities=dict(reg_pred_dict.get("probabilities", {})),
        threshold_policy=dict(reg_pred_dict.get("threshold_policy", {})),
        uncertainty_source=str(reg_pred_dict.get("uncertainty_source", "walk_forward_oos")),
        feature_importance=dict(reg_pred_dict.get("feature_importance", {})),
        model_id=reg_pred_dict.get("active_model_id"),
        model_scope=scope.value,
        loaded_from_artifact=True,
        active_model_id=reg_pred_dict.get("active_model_id"),
        model_family=reg_pred_dict.get("model_family"),
        effective_family=reg_pred_dict.get("effective_family"),
        fallback_used=bool(reg_pred_dict.get("fallback_used", False)),
        fallback_reason=reg_pred_dict.get("fallback_reason"),
        trained_at=reg_pred_dict.get("trained_at"),
        conformal_calibration=reg_pred_dict.get("conformal_calibration"),
        band_80_lower=list(reg_pred_dict.get("band_80_lower", [])),
        band_80_upper=list(reg_pred_dict.get("band_80_upper", [])),
        band_95_lower=list(reg_pred_dict.get("band_95_lower", [])),
        band_95_upper=list(reg_pred_dict.get("band_95_upper", [])),
        point_curve=list(reg_pred_dict.get("point_curve", [])),
        ensemble_weights=list(reg_pred_dict.get("ensemble_weights", [])),
        ensemble_meta=reg_pred_dict.get("ensemble_meta"),
        plugin_id=reg_pred_dict.get("plugin_id"),
    )


def _build_consensus_summary(predictions: list[PredictionResult]) -> dict[str, Any]:
    """Aggregate directional votes and return consensus bounds across models."""
    total = len(predictions)
    bullish = 0
    bearish = 0
    neutral = 0
    for pred in predictions:
        if pred.point_estimate > 0.002:
            bullish += 1
        elif pred.point_estimate < -0.002:
            bearish += 1
        else:
            neutral += 1

    if total == 0:
        return {
            "total_models": 0,
            "bullish_count": 0,
            "bearish_count": 0,
            "neutral_count": 0,
            "agreement_level": "divergent",
            "consensus_direction": "neutral",
            "consensus_return_low": 0.0,
            "consensus_return_high": 0.0,
            "summary_text": "暂无模型预测输出",
        }

    top_votes = max(bullish, bearish, neutral)
    ratio = top_votes / total
    if ratio >= 0.99:
        agreement_level = "strong"
    elif ratio >= 0.6:
        agreement_level = "moderate"
    else:
        agreement_level = "divergent"

    if bullish > bearish and bullish > neutral:
        consensus_direction = "bullish"
    elif bearish > bullish and bearish > neutral:
        consensus_direction = "bearish"
    elif neutral > bullish and neutral > bearish:
        consensus_direction = "neutral"
    else:
        consensus_direction = "mixed"

    if total == 1:
        p0 = predictions[0]
        low_r = float(p0.lower_bound)
        high_r = float(p0.upper_bound)
        dir_zh = "看涨" if bullish else ("看跌" if bearish else "震荡中性")
        summary_text = (
            f"推荐模型输出{dir_zh}信号，点估计 {p0.point_estimate * 100:+.2f}%，"
            f"80% 置信区间 [{low_r * 100:+.2f}%, {high_r * 100:+.2f}%]"
        )
    else:
        low_r = min(float(p.point_estimate) for p in predictions)
        high_r = max(float(p.point_estimate) for p in predictions)
        if agreement_level == "divergent":
            summary_text = (
                f"{total} 个模型中看涨 {bullish} / 看跌 {bearish} / 中性 {neutral}，"
                "模型间方向分歧较大，建议谨慎参考"
            )
        else:
            dir_zh = (
                "看涨"
                if consensus_direction == "bullish"
                else ("看跌" if consensus_direction == "bearish" else "中性")
            )
            summary_text = (
                f"{total} 个模型中 {top_votes} 个{dir_zh}，"
                f"点估计共识区间 [{low_r * 100:+.2f}%, {high_r * 100:+.2f}%]"
            )

    return {
        "total_models": total,
        "bullish_count": bullish,
        "bearish_count": bearish,
        "neutral_count": neutral,
        "agreement_level": agreement_level,
        "consensus_direction": consensus_direction,
        "consensus_return_low": round(low_r, 6),
        "consensus_return_high": round(high_r, 6),
        "summary_text": summary_text,
    }


def _build_baseline_check(
    reg: ModelRegistry,
    primary_model: str,
    symbol: str,
    timeframe: Timeframe,
    horizon: int,
    bars_count: int,
) -> dict[str, Any]:
    """Inspect out-of-sample evaluation record to surface honest baseline comparison."""
    ident = reg.resolve_identity(
        model_name=primary_model,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
        scope=ModelScope.PER_SYMBOL,
        threshold_mode=ThresholdMode.HORIZON_SCALED,
    )
    summary: ModelEvaluationSummary | None = reg._evaluations.get(ident.canonical_string())
    if summary is None:
        return {
            "beats_naive_baseline": None,
            "direction_accuracy": None,
            "mae": None,
            "reliability_status": "UNSTABLE_SMALL_SAMPLE" if bars_count < 320 else "NOT_VERIFIED",
        }

    detail = summary.evaluation_detail or {}
    iv80 = detail.get("pooled_interval_80") if isinstance(detail, dict) else None
    cal_status = (
        str(iv80.get("calibration_status"))
        if isinstance(iv80, dict) and iv80.get("calibration_status")
        else None
    )
    if bars_count < 320 or summary.sample_count < 50:
        reliability = "UNSTABLE_SMALL_SAMPLE"
    elif cal_status:
        reliability = cal_status
    else:
        reliability = "VERIFIED"

    dir_acc = (
        summary.directional_accuracy
        if summary.directional_accuracy is not None
        else summary.win_rate
    )
    return {
        "beats_naive_baseline": bool(summary.outperformed_baseline),
        "direction_accuracy": float(dir_acc),
        "mae": float(summary.mae),
        "reliability_status": reliability,
    }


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
        try:
            return await executor.run_offloaded(_infer_all, dedupe_key=dedupe_key)
        except PredictionExecutionTimeoutError as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="Fast prediction inference timed out.",
            ) from exc
        except PredictionPoolExhaustedError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Prediction worker pool is busy; retry shortly.",
            ) from exc
        except ModelIntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=sanitize_public_error(str(exc)),
            ) from exc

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


@router.post(
    "/tasks/{task_id}/cancel",
    response_model=PredictionTaskInfo,
    summary="Cooperatively cancel a queued or running prediction/training task",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def cancel_prediction_task(task_id: str) -> PredictionTaskInfo:
    """Trigger cooperative cancellation for an asynchronous prediction job."""
    clean_id = validate_task_id(task_id)
    executor = await get_execution_manager_with_store()
    info = await executor.cancel_task_persisted(clean_id)
    if info is None:
        raise NotFoundError("PredictionTask", clean_id)
    return info
