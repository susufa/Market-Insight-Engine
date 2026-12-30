"""
src/api/v1/prediction_eval.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Walk-forward report, fair evaluation comparison, task status, cancellation,
and SSE streaming routes extracted from `api.v1.prediction`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from api.auth import require_auth
from api.rate_limit import rate_limit_prediction, rate_limit_read, rate_limit_write
from api.v1.prediction_schemas import CompareModelsRequest
from core.entities import Timeframe
from core.exceptions import InvalidRequestError, NotFoundError
from core.security import (
    sanitize_path_component,
    sanitize_public_error,
    validate_symbol,
    validate_task_id,
)
from models.entities import ModelEvaluationSummary, ModelScope
from models.evaluation_entities import EvaluationRunRecord
from models.execution import (
    PredictionExecutionTimeoutError,
    PredictionPoolExhaustedError,
    PredictionTaskInfo,
)
from models.feature_pipeline import FEATURE_SCHEMA_VERSION
from models.thresholds import ThresholdMode
from models.training_manager import normalize_model_family

logger = logging.getLogger(__name__)
router = APIRouter()

_TERMINAL_PRED_STATUSES = frozenset({"completed", "failed", "timeout", "cancel_requested"})
_PRED_SSE_COUNTER: Any = None


def _get_pred_sse_counter() -> Any:
    global _PRED_SSE_COUNTER
    if _PRED_SSE_COUNTER is None:
        from api.sse import SSEConnectionCounter  # noqa: PLC0415

        _PRED_SSE_COUNTER = SSEConnectionCounter("sse.prediction_active", max_connections=16)
    return _PRED_SSE_COUNTER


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
    """Execute read-only lookup for persisted purged walk-forward evaluation reports."""
    from api.v1 import prediction as pred  # noqa: PLC0415

    clean_symbol = validate_symbol(symbol)
    clean_model = pred._ensure_registered_model(model_name)
    rate_limit_prediction(request)
    engine = await pred.get_storage()
    bars = await pred._fetch_bars_for_symbol(engine, clean_symbol, allow_synthetic=allow_synthetic)
    if not bars:
        raise HTTPException(
            status_code=404, detail=f"No data available for symbol '{clean_symbol}'."
        )

    reg = pred.get_prediction_registry()
    executor = await pred.get_execution_manager_with_store()
    dedupe_key = (
        f"wf_ro:{clean_symbol}:{clean_model}:{timeframe.value}:{horizon}:"
        f"{scope.value}:{threshold_mode.value}:{int(allow_synthetic)}"
    )

    fam_filter: str | None = None
    try:
        fam_filter = normalize_model_family(clean_model)
    except ValueError:
        fam_filter = None

    reg_rows = await engine.sqlite.list_model_registry(
        symbol=clean_symbol,
        model_family=fam_filter,
        horizon=horizon,
        status="ready",
        limit=1,
    )
    if reg_rows:
        row = reg_rows[0]
        raw_m = row.get("metrics_json")
        if isinstance(raw_m, str):
            try:
                raw_m = json.loads(raw_m)
            except Exception:
                raw_m = {}
        metrics_dict = raw_m if isinstance(raw_m, dict) else {}
        mae_val = float(metrics_dict.get("mae") or 0.0)
        rmse_val = float(metrics_dict.get("rmse") or mae_val)
        win_val = float(
            metrics_dict.get("dir_acc") or metrics_dict.get("three_class_accuracy") or 0.5
        )
        sharpe_val = float(metrics_dict.get("sharpe") or 0.0)
        folds_val = max(1, int(metrics_dict.get("folds") or 1))
        samples_val = max(0, int(metrics_dict.get("oos_samples") or len(bars)))
        return ModelEvaluationSummary(
            model_name=str(row.get("model_name") or clean_model),
            model_version=str(row.get("model_version") or "1.0.0"),
            model_id=str(row.get("model_id") or ""),
            symbol=clean_symbol,
            horizon=horizon,
            timeframe=timeframe.value,
            sample_count=samples_val,
            fold_count=folds_val,
            win_rate=win_val,
            sharpe_ratio=sharpe_val,
            max_drawdown=0.0,
            mae=mae_val,
            rmse=rmse_val,
            baseline_win_rate=0.50,
            baseline_sharpe=0.0,
            outperformed_baseline=bool(win_val >= 0.50),
            artifact_persisted=True,
            directional_accuracy=metrics_dict.get("three_class_accuracy"),
            macro_f1=metrics_dict.get("macro_f1"),
            picp_80=metrics_dict.get("picp_80"),
            picp_95=metrics_dict.get("picp_95"),
            interval_score_80=metrics_dict.get("interval_score_80"),
            status="ready",
            requires_training=False,
            adj_type=str(metrics_dict.get("adj_type") or "qfq"),
            feature_schema_version=str(row.get("feature_schema_version") or FEATURE_SCHEMA_VERSION),
        )

    try:
        saved_summary = await executor.run_offloaded(
            lambda: reg.get_saved_evaluation_summary(
                symbol=clean_symbol,
                model_name=clean_model,
                horizon=horizon,
                timeframe=timeframe,
                scope=scope,
                threshold_mode=threshold_mode,
            ),
            dedupe_key=dedupe_key,
            pool="inference",
        )
        if saved_summary is not None:
            saved_summary.status = "ready"
            saved_summary.requires_training = False
            saved_summary.artifact_persisted = True
            return saved_summary
        return ModelEvaluationSummary(
            model_name=clean_model,
            model_version="1.0.0",
            symbol=clean_symbol,
            horizon=horizon,
            timeframe=timeframe.value,
            sample_count=len(bars),
            fold_count=0,
            win_rate=0.0,
            sharpe_ratio=0.0,
            max_drawdown=0.0,
            mae=0.0,
            rmse=0.0,
            baseline_win_rate=0.50,
            baseline_sharpe=0.0,
            outperformed_baseline=False,
            artifact_persisted=False,
            status="model_missing",
            requires_training=True,
            guidance=(
                f"尚未找到 {clean_symbol} ({clean_model}, {horizon}D) 的持久化评估报告；"
                "请通过 POST /api/v1/prediction/train 或 POST /api/v1/ml/train 显式训练。"
            ),
            warning_message=(
                "No persisted walk-forward evaluation found; GET never triggers training."
            ),
            adj_type="qfq",
            feature_schema_version=FEATURE_SCHEMA_VERSION,
        )
    except (HTTPException, PredictionExecutionTimeoutError, PredictionPoolExhaustedError):
        raise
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


@router.post(
    "/evaluations/compare",
    response_model=EvaluationRunRecord,
    dependencies=[Depends(require_auth)],
)
async def compare_models_fairly(
    request: Request,
    req: CompareModelsRequest,
) -> EvaluationRunRecord:
    """Execute fair multi-model walk-forward comparison on identical splits."""
    from api.v1 import prediction as pred  # noqa: PLC0415

    clean_symbol = validate_symbol(req.symbol)
    for m in req.model_names:
        pred._ensure_registered_model(m)

    rate_limit_prediction(request)
    engine = await pred.get_storage()
    bars = await pred._fetch_bars_for_symbol(
        engine, clean_symbol, allow_synthetic=req.allow_synthetic
    )
    if not bars:
        raise HTTPException(
            status_code=404, detail=f"No data available for symbol '{clean_symbol}'."
        )

    svc = pred.get_evaluation_service()
    executor = pred.get_execution_manager()
    dedupe_key = (
        f"cmp:{clean_symbol}:{','.join(req.model_names)}:{req.timeframe.value}:"
        f"{req.horizon}:{req.scope.value}:{req.threshold_mode.value}:"
        f"{req.random_seed}:{int(req.allow_synthetic)}"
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
            pool="training",
        )
    except HTTPException:
        raise
    except (InvalidRequestError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=sanitize_public_error(str(exc)),
        ) from exc


@router.get(
    "/evaluations",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
def list_evaluation_runs(
    limit: int = Query(default=20, ge=1, le=100),
    symbol: str | None = Query(default=None),
) -> dict[str, Any]:
    """List saved reproducible multi-model evaluation runs."""
    from api.v1 import prediction as pred  # noqa: PLC0415

    clean_symbol = validate_symbol(symbol) if symbol else None
    runs = pred.get_evaluation_service().list_runs(limit=limit, symbol=clean_symbol)
    return {"count": len(runs), "evaluations": runs}


@router.get(
    "/evaluations/{evaluation_id}",
    response_model=EvaluationRunRecord,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
def get_evaluation_run(evaluation_id: str) -> EvaluationRunRecord:
    """Retrieve a single reproducible evaluation report by `evaluation_id`."""
    from api.v1 import prediction as pred  # noqa: PLC0415

    try:
        clean_id = sanitize_path_component(evaluation_id, field_name="evaluation_id")
        return pred.get_evaluation_service().get_run(clean_id)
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


@router.delete(
    "/evaluations/{evaluation_id}",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def delete_evaluation_run(evaluation_id: str) -> dict[str, Any]:
    """Safely delete a stored evaluation run within `evaluations_dir`."""
    from api.v1 import prediction as pred  # noqa: PLC0415

    try:
        clean_id = sanitize_path_component(evaluation_id, field_name="evaluation_id")
        deleted = pred.get_evaluation_service().delete_run(clean_id)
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


@router.get(
    "/tasks",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def list_prediction_tasks(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    """List recent asynchronous training/evaluation tasks."""
    from api.v1 import prediction as pred  # noqa: PLC0415

    executor = await pred.get_execution_manager_with_store()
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
    from api.v1 import prediction as pred  # noqa: PLC0415

    clean_id = validate_task_id(task_id)
    executor = await pred.get_execution_manager_with_store()
    info = await executor.get_task_persisted(clean_id)
    if info is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Prediction task '{clean_id}' not found.",
        )
    return info


@router.post(
    "/tasks/{task_id}/cancel",
    response_model=PredictionTaskInfo,
    summary="Cooperatively cancel a queued or running prediction/training task",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def cancel_prediction_task(task_id: str) -> PredictionTaskInfo:
    """Trigger cooperative cancellation for an asynchronous prediction job."""
    from api.v1 import prediction as pred  # noqa: PLC0415

    clean_id = validate_task_id(task_id)
    executor = await pred.get_execution_manager_with_store()
    info = await executor.cancel_task_persisted(clean_id)
    if info is None:
        raise NotFoundError("PredictionTask", clean_id)
    return info


@router.get(
    "/tasks/{task_id}/events",
    summary="Stream prediction task progress over Server-Sent Events",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def stream_prediction_task_events(task_id: str, request: Request) -> Any:
    """Stream live status snapshots for a prediction task until terminal state."""
    from api.sse import (  # noqa: PLC0415
        create_sse_response,
        format_sse_comment,
        format_sse_error,
        format_sse_event,
        is_client_disconnected,
    )
    from api.v1 import prediction as pred  # noqa: PLC0415

    clean_id = validate_task_id(task_id)
    executor = await pred.get_execution_manager_with_store()
    initial = await executor.get_task_persisted(clean_id)
    if initial is None:
        raise NotFoundError("PredictionTask", clean_id)

    sse_counter = _get_pred_sse_counter()
    if not sse_counter.try_acquire():
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many concurrent prediction SSE connections.",
        )

    async def _event_stream() -> AsyncIterator[str]:
        last_sig: tuple[Any, ...] | None = None
        last_heartbeat = time.monotonic()
        first = True
        try:
            while True:
                if await is_client_disconnected(request):
                    break
                info = initial if first else await executor.get_task_persisted(clean_id)
                first = False
                if info is None:
                    yield format_sse_error({"task_id": clean_id, "error": "NOT_FOUND"})
                    break
                status_val = str(
                    info.status.value if hasattr(info.status, "value") else info.status
                )
                sig = (
                    status_val,
                    info.stage,
                    info.cancel_requested,
                    info.worker_active,
                    info.error,
                )
                if sig != last_sig or status_val in _TERMINAL_PRED_STATUSES:
                    yield format_sse_event(info.model_dump(mode="json"))
                    last_sig = sig
                    last_heartbeat = time.monotonic()
                elif time.monotonic() - last_heartbeat >= 10.0:
                    yield format_sse_comment("keepalive")
                    last_heartbeat = time.monotonic()
                if status_val in _TERMINAL_PRED_STATUSES and not info.worker_active:
                    break
                await asyncio.sleep(0.35)
        finally:
            sse_counter.release()

    return create_sse_response(_event_stream())


__all__ = ["router"]
