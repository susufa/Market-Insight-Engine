"""
src/models/training_manager.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Single-concurrency async local ML training & Walk-Forward Arena scheduler (`0.6.6`).

Features:
- Enforces `settings.ml_max_concurrent_training` (default 1) via `asyncio.Semaphore`.
- Supports all 7 built-in model families (`lightgbm`, `xgboost`, `hist_gbm`, `catboost`,
  `ridge`, `elasticnet_vol`, `ets_arima`) + conformal 80%/95% interval calibration.
- Runs single/multi-horizon training (`POST /api/v1/ml/train`) and full Walk-Forward
  Arena benchmarks (`POST /api/v1/ml/arena/run`) with SQLite V7 leaderboard persistence.
- Cooperative cancellation between stages/models/folds with staging dir cleanup.
- SHA-256 verified zero-pickle artifact persistence & registry-backed inference.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import polars as pl

from config import Settings, get_settings
from core.entities import MarketBar, Timeframe
from core.exceptions import ModelIntegrityError
from core.market_profile import get_market_profile, infer_listing_region
from core.security import resolve_safe_path, sanitize_path_component
from core.version import APP_VERSION
from models.arena import (
    _build_purged_splits,
    _safe_ic,
    persist_quant_adapter_safely,
    run_walk_forward_arena_sync,
)
from models.artifact_security import (
    compute_sha256_file,
    safe_read_bytes,
    verify_manifest_and_files,
)
from models.baselines.linear import MovingAverageLinearPredictor
from models.calibration.conformal import ConformalIntervalCalibrator, compute_winkler_interval_score
from models.feature_pipeline import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    QuantFeaturePipeline,
    resolve_benchmark_for_symbol,
)
from models.metrics import MetricRegistry
from models.ml.lgbm_predictor import LightGBMPredictor
from models.predictors.base import build_horizon_band_curves, extract_vol_vector
from models.predictors.factory import (
    DEFAULT_ARENA_FAMILIES,
    create_quant_predictor,
    normalize_quant_family,
)
from models.thresholds import ThresholdMode, build_threshold_policy
from models.validation.leakage_guard import LeakageGuard
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger("ml_training_manager")

TRAINING_STAGES: tuple[str, ...] = (
    "feature_build",
    "walk_forward_split",
    "model_fit",
    "oos_calibration",
    "persist_and_register",
)

MIN_VALID_BARS_FOR_TRAINING: int = 95


def _cleanup_stage_dir(stage_dir: Path) -> None:
    """Best-effort removal of transient training staging directories."""
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)


class TrainingCancelledError(Exception):
    """Raised cooperatively when a queued or active training/arena task is cancelled."""


def normalize_model_family(raw_family: str | None) -> str:
    """Normalize user/API model family identifier across all 0.6.6 model families."""
    return normalize_quant_family(raw_family)


def _train_single_horizon_sync(
    *,
    panel_df: pl.DataFrame,
    benchmark_df: pl.DataFrame | None,
    symbol: str,
    region: str,
    benchmark_symbol: str | None,
    horizon: int,
    model_family: str,
    staging_dir: Path,
    models_root: Path,
    cancel_check: Callable[[], None],
    stage_timings: dict[str, float],
) -> dict[str, Any]:
    """Execute 5-stage anti-leakage training + conformal calibration for one family & horizon."""
    t0 = time.perf_counter()
    cancel_check()

    # Stage 1: Causal Feature Build
    s1 = time.perf_counter()
    pipeline = QuantFeaturePipeline(horizon=horizon, standardize=False)
    X, y, dates, feat_names = pipeline.extract_training_dataset(
        panel_df,
        benchmark_bars=benchmark_df,
        fit_scaler=False,
    )
    LeakageGuard.assert_no_target_in_features(feat_names)
    stage_timings["feature_build"] = round(
        stage_timings.get("feature_build", 0.0) + (time.perf_counter() - s1) * 1000.0, 2
    )
    cancel_check()

    # Stage 2: Purged Walk-Forward Split
    s2 = time.perf_counter()
    splits = _build_purged_splits(dates=dates, horizon=horizon, symbol=symbol)
    vol_all = extract_vol_vector(X, feat_names)
    stage_timings["walk_forward_split"] = round(
        stage_timings.get("walk_forward_split", 0.0) + (time.perf_counter() - s2) * 1000.0, 2
    )
    cancel_check()

    # Stage 3: Fold Fit & Full Training
    s3 = time.perf_counter()
    oos_y_chunks: list[np.ndarray] = []
    oos_pred_chunks: list[np.ndarray] = []
    oos_indices: list[int] = []
    lo80_chunks: list[np.ndarray] = []
    up80_chunks: list[np.ndarray] = []
    lo95_chunks: list[np.ndarray] = []
    up95_chunks: list[np.ndarray] = []

    for tr_idx, va_idx in splits:
        cancel_check()
        fold_adapter = create_quant_predictor(
            model_family, horizon=horizon, model_version=APP_VERSION, models_root=models_root
        )
        fold_adapter.fit_fold(X[tr_idx], y[tr_idx], feature_names=feat_names)
        y_pred_va = fold_adapter.predict_raw(X[va_idx])
        y_pred_tr = fold_adapter.predict_raw(X[tr_idx])
        vol_tr = vol_all[tr_idx] if vol_all is not None else None
        vol_va = vol_all[va_idx] if vol_all is not None else None
        fold_cal = ConformalIntervalCalibrator().fit(
            y[tr_idx],
            y_pred_tr,
            vol_series=vol_tr,
            fallback_std=float(np.std(y[tr_idx], ddof=1)) if len(tr_idx) > 1 else 0.02,
        )
        l80, u80, l95, u95 = fold_cal.predict_bounds(y_pred_va, vol=vol_va)
        oos_y_chunks.append(y[va_idx])
        oos_pred_chunks.append(y_pred_va)
        oos_indices.extend(va_idx)
        lo80_chunks.append(l80)
        up80_chunks.append(u80)
        lo95_chunks.append(l95)
        up95_chunks.append(u95)

    cancel_check()
    oos_y_true = np.concatenate(oos_y_chunks)
    oos_y_pred = np.concatenate(oos_pred_chunks)
    oos_vol = vol_all[oos_indices] if vol_all is not None else None

    final_adapter = create_quant_predictor(
        model_family, horizon=horizon, model_version=APP_VERSION, models_root=models_root
    )
    final_adapter.fit_and_calibrate(
        X=X,
        y=y,
        feature_names=feat_names,
        train_end=dates[-1],
        oos_y_true=oos_y_true,
        oos_y_pred=oos_y_pred,
        oos_vol=oos_vol,
    )
    stage_timings["model_fit"] = round(
        stage_timings.get("model_fit", 0.0) + (time.perf_counter() - s3) * 1000.0, 2
    )
    cancel_check()

    # Stage 4: OOS Calibration & Metrics
    s4 = time.perf_counter()
    lo80_all = np.concatenate(lo80_chunks)
    up80_all = np.concatenate(up80_chunks)
    lo95_all = np.concatenate(lo95_chunks)
    up95_all = np.concatenate(up95_chunks)

    policy = build_threshold_policy(y, horizon=horizon, mode=ThresholdMode.HORIZON_SCALED)
    reg_m = MetricRegistry.compute_regression(oos_y_true, oos_y_pred)
    dir_m = MetricRegistry.compute_direction(oos_y_true, oos_y_pred, policy=policy)
    strat_m = MetricRegistry.compute_strategy_reference(oos_y_true, oos_y_pred, horizon=horizon)
    picp_80 = float(np.mean((oos_y_true >= lo80_all) & (oos_y_true <= up80_all)))
    picp_95 = float(np.mean((oos_y_true >= lo95_all) & (oos_y_true <= up95_all)))
    is_80 = compute_winkler_interval_score(oos_y_true, lo80_all, up80_all, alpha=0.20)
    is_95 = compute_winkler_interval_score(oos_y_true, lo95_all, up95_all, alpha=0.05)

    metrics: dict[str, Any] = {
        "mae": round(float(reg_m.mae), 5),
        "rmse": round(float(reg_m.rmse), 5),
        "ic": _safe_ic(oos_y_true, oos_y_pred),
        "dir_acc": round(float(dir_m.sign_win_rate), 4),
        "three_class_accuracy": round(float(dir_m.directional_accuracy), 4),
        "macro_f1": round(float(dir_m.macro_f1), 4),
        "picp_80": round(picp_80, 4),
        "picp_95": round(picp_95, 4),
        "interval_score": round(is_80, 5),
        "interval_score_80": round(is_80, 5),
        "interval_score_95": round(is_95, 5),
        "sharpe": round(float(strat_m.sharpe_approx), 4),
        "folds": len(splits),
        "oos_samples": int(len(oos_y_true)),
        "train_samples": int(len(y)),
        "benchmark_symbol": benchmark_symbol,
        "benchmark_fallback": bool(pipeline.last_metadata.get("benchmark_fallback", False)),
    }
    if hasattr(final_adapter, "member_weights"):
        metrics["member_weights"] = list(getattr(final_adapter, "member_weights", []))
        metrics["naive_fallback"] = bool(getattr(final_adapter, "naive_fallback", False))
    stage_timings["oos_calibration"] = round(
        stage_timings.get("oos_calibration", 0.0) + (time.perf_counter() - s4) * 1000.0, 2
    )
    cancel_check()

    # Stage 5: Safe Atomic Persist & Manifest Verification
    s5 = time.perf_counter()
    persisted = persist_quant_adapter_safely(
        adapter=final_adapter,
        symbol=symbol,
        region=region,
        horizon=horizon,
        feat_names=feat_names,
        metrics=metrics,
        train_start=dates[0],
        train_end=dates[-1],
        staging_dir=staging_dir,
        models_root=models_root,
    )
    stage_timings["persist_and_register"] = round(
        stage_timings.get("persist_and_register", 0.0) + (time.perf_counter() - s5) * 1000.0, 2
    )
    persisted["duration_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return persisted


@dataclass
class _ActiveTrainingState:
    task_id: str
    symbol: str
    horizons: list[int]
    model_family: str
    set_as_default: bool
    arena_families: list[str] = field(default_factory=list)
    is_arena: bool = False
    status: str = "queued"
    stage: str = "queued"
    progress_pct: int = 0
    stage_timings: dict[str, float] = field(default_factory=dict)
    results: list[dict[str, Any]] | None = None
    error: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    started_at: str | None = None
    finished_at: str | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    asyncio_task: asyncio.Task[None] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "task_type": "training",
            "symbol": self.symbol,
            "horizons": list(self.horizons),
            "model_family": self.model_family,
            "status": self.status,
            "stage": self.stage,
            "progress_pct": self.progress_pct,
            "stage_timings": dict(self.stage_timings),
            "set_as_default": self.set_as_default,
            "results": self.results,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "updated_at": datetime.now(UTC).isoformat(),
        }


class TrainingTaskManager:
    """Manages local async ML training & Walk-Forward Arena jobs safely under single concurrency."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.max_concurrent = max(1, int(self.settings.ml_max_concurrent_training))
        self._semaphore = asyncio.Semaphore(self.max_concurrent)
        self._tasks: dict[str, _ActiveTrainingState] = {}

    async def _persist_state(
        self, storage: CompositeStorageEngine, state: _ActiveTrainingState
    ) -> None:
        with contextlib.suppress(Exception):
            await storage.sqlite.upsert_ml_training_task(
                task_id=state.task_id,
                symbol=state.symbol,
                horizons=state.horizons,
                model_family=state.model_family,
                status=state.status,
                stage=state.stage,
                progress_pct=state.progress_pct,
                stage_timings=state.stage_timings,
                set_as_default=state.set_as_default,
                results=state.results,
                error=state.error,
                created_at=state.created_at,
                started_at=state.started_at,
                finished_at=state.finished_at,
            )

    async def count_valid_training_bars(
        self,
        storage: CompositeStorageEngine,
        symbol: str,
    ) -> int:
        """Count deduplicated valid daily bars available in local storage for `symbol`."""
        panel = storage.read_panel(symbols=[symbol], timeframe="1d", adj_type="qfq")
        if not panel.is_empty():
            return int(panel.height)
        now = datetime.now(UTC)
        df = await storage.read_bars(
            symbol=symbol,
            timeframe=Timeframe.D1,
            start=now - timedelta(days=365 * 10),
            end=now,
        )
        return int(df.height) if df is not None and not df.is_empty() else 0

    async def _load_panel_and_benchmark(
        self,
        storage: CompositeStorageEngine,
        symbol: str,
    ) -> tuple[pl.DataFrame, pl.DataFrame | None, str, str | None]:
        region = infer_listing_region(symbol)
        profile = get_market_profile(region)
        panel_df = storage.read_panel(symbols=[symbol], timeframe="1d", adj_type="qfq")
        if panel_df.is_empty():
            now = datetime.now(UTC)
            raw_df = await storage.read_bars(
                symbol=symbol,
                timeframe=Timeframe.D1,
                start=now - timedelta(days=365 * 10),
                end=now,
            )
            if raw_df is not None and not raw_df.is_empty():
                panel_df = raw_df

        bench_df: pl.DataFrame | None = None
        bench_sym: str | None = None
        for cand in resolve_benchmark_for_symbol(symbol, region=profile.region):
            cand_df = storage.read_panel(symbols=[cand], timeframe="1d", adj_type="none")
            if not cand_df.is_empty():
                bench_df = cand_df
                bench_sym = cand
                break
        return panel_df, bench_df, profile.region, bench_sym

    async def submit_training(
        self,
        *,
        storage: CompositeStorageEngine,
        symbol: str,
        horizons: list[int],
        model_family: str = "lightgbm",
        set_as_default: bool = True,
    ) -> dict[str, Any]:
        """Enqueue a single-family training task under single-concurrency lock."""
        family = normalize_model_family(model_family)
        clean_horizons = sorted({max(1, min(60, int(h))) for h in horizons}) or [5]
        task_id = f"trn_{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}_{uuid4().hex[:8]}"
        state = _ActiveTrainingState(
            task_id=task_id,
            symbol=symbol,
            horizons=clean_horizons,
            model_family=family,
            set_as_default=bool(set_as_default),
        )
        self._tasks[task_id] = state
        await self._persist_state(storage, state)
        state.asyncio_task = asyncio.create_task(
            self._run_task(storage=storage, state=state),
            name=f"ml-train-{task_id}",
        )
        return state.to_dict()

    async def submit_arena(
        self,
        *,
        storage: CompositeStorageEngine,
        symbol: str,
        horizon: int = 5,
        families: list[str] | None = None,
        set_champion_default: bool = True,
    ) -> dict[str, Any]:
        """Enqueue a same-footprint multi-family Walk-Forward Arena run."""
        clean_families: list[str] = []
        for raw_fam in families or list(DEFAULT_ARENA_FAMILIES):
            fam = normalize_model_family(raw_fam)
            if fam not in clean_families:
                clean_families.append(fam)
        if not clean_families:
            clean_families = list(DEFAULT_ARENA_FAMILIES)
        clean_h = max(1, min(60, int(horizon)))
        task_id = f"arn_job_{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}_{uuid4().hex[:6]}"
        state = _ActiveTrainingState(
            task_id=task_id,
            symbol=symbol,
            horizons=[clean_h],
            model_family="arena",
            set_as_default=bool(set_champion_default),
            arena_families=clean_families,
            is_arena=True,
        )
        self._tasks[task_id] = state
        await self._persist_state(storage, state)
        state.asyncio_task = asyncio.create_task(
            self._run_arena_task(storage=storage, state=state),
            name=f"ml-arena-{task_id}",
        )
        return state.to_dict()

    async def _run_task(
        self,
        *,
        storage: CompositeStorageEngine,
        state: _ActiveTrainingState,
    ) -> None:
        tmp_stage_dir = self.settings.models_dir / f".staging_{state.task_id}"
        try:
            async with self._semaphore:
                if state.cancel_event.is_set():
                    raise TrainingCancelledError("Cancelled before execution started.")

                state.status = "running"
                state.stage = "feature_build"
                state.progress_pct = 5
                state.started_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)

                panel_df, bench_df, region, bench_sym = await self._load_panel_and_benchmark(
                    storage, state.symbol
                )
                tmp_stage_dir.mkdir(parents=True, exist_ok=True)
                registered_results: list[dict[str, Any]] = []
                total_h = len(state.horizons)

                def _cancel_guard() -> None:
                    if state.cancel_event.is_set():
                        raise TrainingCancelledError("Cancelled by user request.")

                for idx, horizon in enumerate(state.horizons):
                    _cancel_guard()
                    base_pct = int((idx / total_h) * 85)
                    state.stage = "model_fit" if idx > 0 else "feature_build"
                    state.progress_pct = max(state.progress_pct, min(90, base_pct + 15))
                    await self._persist_state(storage, state)

                    res = await asyncio.to_thread(
                        _train_single_horizon_sync,
                        panel_df=panel_df,
                        benchmark_df=bench_df,
                        symbol=state.symbol,
                        region=region,
                        benchmark_symbol=bench_sym,
                        horizon=horizon,
                        model_family=state.model_family,
                        staging_dir=tmp_stage_dir,
                        models_root=self.settings.models_dir,
                        cancel_check=_cancel_guard,
                        stage_timings=state.stage_timings,
                    )

                    _cancel_guard()
                    state.stage = "persist_and_register"
                    pct_done = int(((idx + 1) / total_h) * 95)
                    state.progress_pct = max(state.progress_pct, min(96, pct_done))
                    await self._persist_state(storage, state)

                    await storage.sqlite.upsert_model_registry(
                        model_id=res["model_id"],
                        symbol=res["symbol"],
                        model_name=res["model_name"],
                        model_version=res["model_version"],
                        horizon=res["horizon"],
                        timeframe=res["timeframe"],
                        artifact_path=res["artifact_path"],
                        model_family=res["model_family"],
                        feature_schema_version=res["feature_schema_version"],
                        sha256=res["sha256"],
                        file_size_bytes=res["file_size_bytes"],
                        is_default=state.set_as_default,
                        metrics_json=res["metrics"],
                        status="ready",
                        created_at=res["created_at"],
                    )
                    registered_results.append(res)

                _cleanup_stage_dir(tmp_stage_dir)
                state.status = "completed"
                state.stage = "persist_and_register"
                state.progress_pct = 100
                state.results = registered_results
                state.finished_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)
        except (TrainingCancelledError, asyncio.CancelledError):
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "cancelled"
            state.error = "Cancelled by user request."
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
        except Exception as exc:
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "failed"
            state.error = str(exc)
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
            logger.warning("Training task %s failed: %s", state.task_id, exc)
        finally:
            _cleanup_stage_dir(tmp_stage_dir)

    async def _run_arena_task(
        self,
        *,
        storage: CompositeStorageEngine,
        state: _ActiveTrainingState,
    ) -> None:
        tmp_stage_dir = self.settings.models_dir / f".staging_{state.task_id}"
        try:
            async with self._semaphore:
                if state.cancel_event.is_set():
                    raise TrainingCancelledError("Cancelled before arena execution started.")

                state.status = "running"
                state.stage = "feature_build"
                state.progress_pct = 8
                state.started_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)

                panel_df, bench_df, region, bench_sym = await self._load_panel_and_benchmark(
                    storage, state.symbol
                )
                tmp_stage_dir.mkdir(parents=True, exist_ok=True)
                horizon = state.horizons[0]

                def _cancel_guard() -> None:
                    if state.cancel_event.is_set():
                        raise TrainingCancelledError("Cancelled by user request.")

                def _progress_cb(idx: int, total: int, fam: str) -> None:
                    state.stage = f"arena:{fam}"
                    state.progress_pct = max(12, min(88, 12 + int((idx / max(1, total)) * 75)))

                arena_res = await asyncio.to_thread(
                    run_walk_forward_arena_sync,
                    panel_df=panel_df,
                    benchmark_df=bench_df,
                    symbol=state.symbol,
                    region=region,
                    benchmark_symbol=bench_sym,
                    horizon=horizon,
                    families=state.arena_families,
                    staging_dir=tmp_stage_dir,
                    models_root=self.settings.models_dir,
                    cancel_check=_cancel_guard,
                    on_model_step=_progress_cb,
                )

                _cancel_guard()
                state.stage = "persist_and_register"
                state.progress_pct = 92
                await self._persist_state(storage, state)

                champion_id = arena_res["champion_model_id"]
                for mdl in arena_res["persisted_models"]:
                    is_champ = bool(state.set_as_default and mdl["model_id"] == champion_id)
                    await storage.sqlite.upsert_model_registry(
                        model_id=mdl["model_id"],
                        symbol=mdl["symbol"],
                        model_name=mdl["model_name"],
                        model_version=mdl["model_version"],
                        horizon=mdl["horizon"],
                        timeframe=mdl["timeframe"],
                        artifact_path=mdl["artifact_path"],
                        model_family=mdl["model_family"],
                        feature_schema_version=mdl["feature_schema_version"],
                        sha256=mdl["sha256"],
                        file_size_bytes=mdl["file_size_bytes"],
                        is_default=is_champ,
                        metrics_json=mdl["metrics"],
                        status="ready",
                        created_at=mdl["created_at"],
                    )

                # Persist clean leaderboard snapshot into ml_arena_runs
                snapshot = dict(arena_res)
                snapshot.pop("persisted_models", None)
                await storage.sqlite.upsert_ml_arena_run(snapshot)

                _cleanup_stage_dir(tmp_stage_dir)
                state.status = "completed"
                state.stage = "persist_and_register"
                state.progress_pct = 100
                state.results = [snapshot]
                state.stage_timings = {"arena_total": float(arena_res.get("duration_ms", 0.0))}
                state.finished_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)
        except (TrainingCancelledError, asyncio.CancelledError):
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "cancelled"
            state.error = "Cancelled by user request."
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
        except Exception as exc:
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "failed"
            state.error = str(exc)
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
            logger.warning("Arena task %s failed: %s", state.task_id, exc)
        finally:
            _cleanup_stage_dir(tmp_stage_dir)

    async def get_task(
        self, storage: CompositeStorageEngine, task_id: str
    ) -> dict[str, Any] | None:
        if task_id in self._tasks:
            return self._tasks[task_id].to_dict()
        return await storage.sqlite.get_ml_training_task(task_id)

    async def list_tasks(
        self, storage: CompositeStorageEngine, limit: int = 20
    ) -> list[dict[str, Any]]:
        rows = await storage.sqlite.list_ml_training_tasks(limit=limit)
        by_id: dict[str, dict[str, Any]] = {r["task_id"]: r for r in rows}
        for tid, st in self._tasks.items():
            by_id[tid] = st.to_dict()
        merged = sorted(by_id.values(), key=lambda x: str(x.get("created_at", "")), reverse=True)
        return merged[:limit]

    async def cancel_task(
        self, storage: CompositeStorageEngine, task_id: str
    ) -> dict[str, Any] | None:
        state = self._tasks.get(task_id)
        if state is None:
            return await storage.sqlite.get_ml_training_task(task_id)
        if state.status in ("completed", "failed", "cancelled"):
            return state.to_dict()

        state.cancel_event.set()
        if state.status == "queued":
            state.status = "cancelled"
            state.error = "Cancelled by user request."
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
        return state.to_dict()

    async def delete_model(
        self, storage: CompositeStorageEngine, model_id: str
    ) -> bool:
        """Delete SQLite registry entry and purge artifact directory safely."""
        entry = await storage.sqlite.get_model_registry_entry(model_id)
        if entry is None:
            return False
        removed = await storage.sqlite.delete_model_registry(model_id)
        art_dir_str = str(entry.get("artifact_path") or "").strip()
        if art_dir_str:
            with contextlib.suppress(Exception):
                candidate = Path(art_dir_str).resolve()
                models_root = self.settings.models_dir.resolve()
                if (
                    candidate != models_root
                    and models_root in candidate.parents
                    and candidate.is_dir()
                ):
                    shutil.rmtree(candidate, ignore_errors=True)
        return removed

    def shutdown(self) -> None:
        for st in self._tasks.values():
            st.cancel_event.set()
            if st.asyncio_task is not None and not st.asyncio_task.done():
                st.asyncio_task.cancel()


def _predict_registered_sync(
    *,
    entry: dict[str, Any],
    bars: list[MarketBar],
    benchmark_bars: Sequence[MarketBar] | pl.DataFrame | None,
    horizon: int,
    models_root: Path,
) -> dict[str, Any] | None:
    """
    Verify integrity (`manifest.json` + SHA-256) and run causal `QuantFeaturePipeline`
    inference using either a `0.6.6` multi-family adapter or legacy `0.6.5` artifact.
    """
    try:
        model_id = str(entry["model_id"])
        art_dir = Path(
            resolve_safe_path(
                models_root,
                sanitize_path_component(model_id, field_name="model_id"),
                allow_symlinks=False,
            )
        )
        if not art_dir.is_dir():
            logger.warning("Registered model dir missing for %s; falling back.", model_id)
            return None

        manifest = verify_manifest_and_files(art_dir, allowed_root=models_root)
        expected_sha = str(entry.get("sha256") or "").strip().lower()
        family = str(entry.get("model_family") or "ridge").strip()

        schema_bytes = safe_read_bytes(
            Path(resolve_safe_path(art_dir, "schema_meta.json", allow_symlinks=False)),
            allowed_root=art_dir,
        )
        schema_meta = json.loads(schema_bytes.decode("utf-8"))
        if schema_meta.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
            logger.info(
                "Registered model %s schema %s != %s; falling back cleanly.",
                model_id,
                schema_meta.get("feature_schema_version"),
                FEATURE_SCHEMA_VERSION,
            )
            return None

        pipeline = QuantFeaturePipeline(horizon=horizon, standardize=False)
        X_last, as_of, feat_names = pipeline.extract_inference_snapshot(
            bars, benchmark_bars=benchmark_bars
        )
        if len(feat_names) != len(FEATURE_NAMES):
            return None

        adapter_meta_path = Path(
            resolve_safe_path(art_dir, "adapter_meta.json", allow_symlinks=False)
        )
        if adapter_meta_path.is_file():
            adapter_meta = json.loads(
                safe_read_bytes(adapter_meta_path, allowed_root=art_dir).decode("utf-8")
            )
            primary_name = str(adapter_meta["primary_filename"])
            primary_path = Path(resolve_safe_path(art_dir, primary_name, allow_symlinks=False))
            actual_sha = compute_sha256_file(primary_path).lower()
            if expected_sha and actual_sha != expected_sha:
                raise ModelIntegrityError(
                    f"SHA-256 mismatch for registered model '{model_id}': "
                    f"expected {expected_sha[:12]}, got {actual_sha[:12]}."
                )
            adapter = create_quant_predictor(
                family,
                horizon=horizon,
                model_version=str(entry.get("model_version") or APP_VERSION),
                models_root=models_root,
            )
            adapter.load_safe(art_dir)
            pred = adapter.predict_latest(X_last, as_of=as_of, horizon=horizon)
            pred["loaded_from_artifact"] = True
            pred["active_model_id"] = model_id
            pred["trained_at"] = str(entry.get("created_at") or manifest.created_at)
            return pred

        # Legacy 0.6.5 artifact fallback (LightGBMPredictor / MovingAverageLinearPredictor)
        predictor: LightGBMPredictor | MovingAverageLinearPredictor
        if family in ("lgbm", "lightgbm"):
            predictor = LightGBMPredictor(
                model_version=str(entry.get("model_version") or APP_VERSION),
                horizon=horizon,
            )
            primary_name = f"{predictor.model_name}_{predictor.model_version}.txt"
        else:
            predictor = MovingAverageLinearPredictor(
                model_version=str(entry.get("model_version") or APP_VERSION),
                horizon=horizon,
            )
            primary_name = f"{predictor.model_name}_{predictor.model_version}.json"

        primary_path = Path(resolve_safe_path(art_dir, primary_name, allow_symlinks=False))
        actual_sha = compute_sha256_file(primary_path).lower()
        if expected_sha and actual_sha != expected_sha:
            raise ModelIntegrityError(
                f"SHA-256 mismatch for registered model '{model_id}': "
                f"expected {expected_sha[:12]}, got {actual_sha[:12]}."
            )
        predictor.load(art_dir)
        pred = predictor.predict(X_last, as_of=as_of, horizon=horizon, timeframe=Timeframe.D1)
        curves = build_horizon_band_curves(
            point_estimate=float(pred["point_estimate"]),
            lo80=float(pred["lower_bound"]),
            up80=float(pred["upper_bound"]),
            lo95=float(pred["lower_bound_95"]),
            up95=float(pred["upper_bound_95"]),
            horizon=horizon,
        )
        pred.update(curves)
        pred["loaded_from_artifact"] = True
        pred["active_model_id"] = model_id
        pred["model_family"] = family
        pred["effective_family"] = family
        pred["trained_at"] = str(entry.get("created_at") or manifest.created_at)
        return pred
    except Exception as exc:
        logger.warning("Registered model inference failed for %s: %s", entry.get("model_id"), exc)
        return None


async def predict_with_registered_model(
    *,
    storage: CompositeStorageEngine,
    symbol: str,
    horizon: int,
    bars: list[MarketBar],
    requested_model: str | None = None,
    model_id: str | None = None,
    model_family: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """
    Look up registered model by explicit `model_id`, explicit `model_family`, or active default
    for `(symbol, horizon)` in SQLite and run SHA-256 verified inference cleanly.
    """
    eff_settings = settings or get_settings()
    entry: dict[str, Any] | None = None

    if model_id:
        clean_id = sanitize_path_component(model_id, field_name="model_id")
        cand = await storage.sqlite.get_model_registry_entry(clean_id)
        if cand is not None and cand.get("symbol") == symbol:
            entry = cand

    if entry is None and model_family:
        with contextlib.suppress(ValueError):
            fam = normalize_quant_family(model_family)
            entry = await storage.sqlite.get_default_model_registry(
                symbol=symbol, horizon=horizon, model_family=fam
            )
            if entry is None:
                rows = await storage.sqlite.list_model_registry(
                    symbol=symbol, horizon=horizon, model_family=fam, status="ready", limit=1
                )
                entry = rows[0] if rows else None

    if entry is None:
        family_filter: str | None = None
        req = str(requested_model or "").strip().lower()
        if req:
            with contextlib.suppress(ValueError):
                family_filter = normalize_quant_family(req)
        entry = await storage.sqlite.get_default_model_registry(
            symbol=symbol, horizon=horizon, model_family=family_filter
        )
        if entry is None and family_filter is not None:
            entry = await storage.sqlite.get_default_model_registry(
                symbol=symbol, horizon=horizon, model_family=None
            )

    if entry is None:
        return None

    region = infer_listing_region(symbol)
    bench_df: pl.DataFrame | None = None
    for cand_sym in resolve_benchmark_for_symbol(symbol, region=region):
        cand_df = storage.read_panel(symbols=[cand_sym], timeframe="1d", adj_type="none")
        if not cand_df.is_empty():
            bench_df = cand_df
            break

    return await asyncio.to_thread(
        _predict_registered_sync,
        entry=entry,
        bars=bars,
        benchmark_bars=bench_df,
        horizon=horizon,
        models_root=eff_settings.models_dir,
    )


_DEFAULT_TRAINING_MANAGER: TrainingTaskManager | None = None


def get_training_manager() -> TrainingTaskManager:
    global _DEFAULT_TRAINING_MANAGER
    if _DEFAULT_TRAINING_MANAGER is None:
        _DEFAULT_TRAINING_MANAGER = TrainingTaskManager()
    return _DEFAULT_TRAINING_MANAGER


def reset_training_manager() -> None:
    global _DEFAULT_TRAINING_MANAGER
    if _DEFAULT_TRAINING_MANAGER is not None:
        _DEFAULT_TRAINING_MANAGER.shutdown()
        _DEFAULT_TRAINING_MANAGER = None
