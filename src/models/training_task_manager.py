"""
src/models/training_task_manager.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Single-concurrency async local ML training & Walk-Forward Arena scheduler.

Features:
- Enforces `settings.ml_max_concurrent_training` (default 1) via `asyncio.Semaphore`.
- Supports all built-in model families + conformal 80%/95% interval calibration.
- Runs single/multi-horizon training and Walk-Forward Arena benchmarks with SQLite persistence.
- Cooperative cancellation between stages/models/folds with staging dir cleanup.
- Observable state persistence (logs warnings & tracks failures; never silently swallows errors).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import polars as pl

from config import Settings, get_settings
from core.entities import Timeframe
from core.executors import get_runtime_executors
from core.market_profile import get_market_profile, infer_listing_region
from models.arena import run_walk_forward_arena_sync
from models.artifact_cache import invalidate_artifact_cache
from models.feature_pipeline import resolve_benchmark_for_symbol
from models.predictors.factory import DEFAULT_ARENA_FAMILIES
from models.trainer_pipeline import (
    _cleanup_stage_dir,
    _train_single_horizon_sync,
    extract_shared_feature_panel,
    normalize_model_family,
)
from models.training_task_state import (
    DEFAULT_MAX_QUEUED_TRAINING_TASKS,
    DEFAULT_MODEL_RETENTION_KEEP_LATEST,
    DEFAULT_TRAINING_TASK_TTL_SECONDS,
    TrainingCancelledError,
    TrainingQueueFullError,
    _ActiveTrainingState,
)
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger("ml_training_manager")


class TrainingTaskManager:
    """Manages local async ML training & Walk-Forward Arena jobs safely under single concurrency."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        max_queued_tasks: int = DEFAULT_MAX_QUEUED_TRAINING_TASKS,
        task_ttl_seconds: float = DEFAULT_TRAINING_TASK_TTL_SECONDS,
    ) -> None:
        self.settings = settings or get_settings()
        self.max_concurrent = max(1, int(self.settings.ml_max_concurrent_training))
        self.max_queued_tasks = max(2, int(max_queued_tasks))
        self.task_ttl_seconds = max(5.0, float(task_ttl_seconds))
        self._semaphore = asyncio.Semaphore(self.max_concurrent)
        self._tasks: dict[str, _ActiveTrainingState] = {}
        self.persist_failures: int = 0

    def _cleanup_stale_tasks(self) -> None:
        """Evict finished task entries exceeding TTL or cap so RAM stays bounded."""
        now_mono = time.monotonic()
        terminal = ("completed", "failed", "cancelled")
        expired = [
            tid
            for tid, st in self._tasks.items()
            if st.status in terminal and (now_mono - st.created_mono) >= self.task_ttl_seconds
        ]
        for tid in expired:
            self._tasks.pop(tid, None)
        if len(self._tasks) > 100:
            removable = sorted(
                (st for st in self._tasks.values() if st.status in terminal),
                key=lambda s: s.created_mono,
            )
            excess = len(self._tasks) - 100
            for st in removable[:excess]:
                self._tasks.pop(st.task_id, None)

    def _enforce_queue_capacity(self, needed: int = 1) -> None:
        self._cleanup_stale_tasks()
        active_count = sum(
            1 for st in self._tasks.values() if st.status in ("queued", "running", "cancelling")
        )
        if active_count + max(1, needed) > self.max_queued_tasks:
            raise TrainingQueueFullError(
                f"Training queue full ({active_count}/{self.max_queued_tasks}); retry later."
            )

    async def _persist_state(
        self, storage: CompositeStorageEngine, state: _ActiveTrainingState
    ) -> None:
        try:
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
                batch_id=state.batch_id,
                batch_index=state.batch_index,
                batch_total=state.batch_total,
            )
        except Exception as exc:
            self.persist_failures += 1
            logger.warning(
                "Failed to persist ML training task state for %s (total failures=%d): %s",
                state.task_id,
                self.persist_failures,
                exc,
                exc_info=True,
            )
            with contextlib.suppress(Exception):
                from core.metrics import get_metrics_registry  # noqa: PLC0415

                get_metrics_registry().inc_counter("ml.persist_state_failures")

    async def count_valid_training_bars(
        self,
        storage: CompositeStorageEngine,
        symbol: str,
    ) -> int:
        """Count deduplicated valid daily bars available in local storage for `symbol`."""
        panel = await storage.aread_panel(symbols=[symbol], timeframe="1d", adj_type="qfq")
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
        panel_df = await storage.aread_panel(symbols=[symbol], timeframe="1d", adj_type="qfq")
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
            cand_df = await storage.aread_panel(symbols=[cand], timeframe="1d", adj_type="qfq")
            if cand_df.is_empty():
                cand_df = await storage.aread_panel(symbols=[cand], timeframe="1d", adj_type="none")
            if not cand_df.is_empty():
                bench_df = cand_df
                bench_sym = cand
                break
        return panel_df, bench_df, profile.region, bench_sym

    async def submit_training(
        self, *, storage: CompositeStorageEngine, symbol: str, horizons: list[int],
        model_family: str = "lightgbm", set_as_default: bool = True,
        batch_id: str | None = None, batch_index: int = 0, batch_total: int = 0,
    ) -> dict[str, Any]:
        """Enqueue a single-family training task under single-concurrency lock."""
        self._enforce_queue_capacity()
        family = normalize_model_family(model_family)
        clean_horizons = sorted({max(1, min(60, int(h))) for h in horizons}) or [5]
        task_id = f"trn_{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}_{uuid4().hex[:8]}"
        state = _ActiveTrainingState(
            task_id=task_id, symbol=symbol, horizons=clean_horizons, model_family=family,
            current_family=family, current_horizon=clean_horizons[0],
            set_as_default=bool(set_as_default), batch_id=batch_id,
            batch_index=batch_index, batch_total=batch_total,
        )
        self._tasks[task_id] = state
        await self._persist_state(storage, state)
        state.asyncio_task = asyncio.create_task(
            self._run_task(storage=storage, state=state), name=f"ml-train-{task_id}",
        )
        return state.to_dict()

    async def submit_training_batch(
        self, *, storage: CompositeStorageEngine, symbol: str, horizons: list[int],
        model_families: list[str], set_as_default: bool = True,
    ) -> list[dict[str, Any]]:
        """Persist and enqueue multiple model families sequentially on the backend."""
        clean_fams = list(dict.fromkeys(normalize_model_family(f) for f in model_families))
        if not clean_fams:
            return []
        self._enforce_queue_capacity(needed=len(clean_fams))
        batch_id = f"bat_{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}_{uuid4().hex[:6]}"
        created: list[dict[str, Any]] = []
        total = len(clean_fams)
        for idx, fam in enumerate(clean_fams, start=1):
            created.append(await self.submit_training(
                storage=storage, symbol=symbol, horizons=horizons, model_family=fam,
                set_as_default=set_as_default,
                batch_id=batch_id,
                batch_index=idx,
                batch_total=total,
            ))
        return created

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
        self._enforce_queue_capacity()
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
            current_family=clean_families[0] if clean_families else "arena",
            current_horizon=clean_h,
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
                if state.cancel_event.is_set() or state.thread_cancel_event.is_set():
                    raise TrainingCancelledError("Cancelled before execution started.")

                state.status = "running"
                state.stage = "feature_build"
                state.progress_pct = 5
                state.started_mono = time.monotonic()
                state.started_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)

                snapshot_epoch = int(getattr(storage, "write_epoch", 0))
                panel_df, bench_df, region, bench_sym = await self._load_panel_and_benchmark(
                    storage, state.symbol
                )
                tmp_stage_dir.mkdir(parents=True, exist_ok=True)
                registered_results: list[dict[str, Any]] = []
                total_h = len(state.horizons)
                loop = asyncio.get_running_loop()
                train_pool = get_runtime_executors().training_executor

                def _cancel_guard() -> None:
                    if state.cancel_event.is_set() or state.thread_cancel_event.is_set():
                        raise TrainingCancelledError("Cancelled by user request.")

                t_feat0 = time.perf_counter()
                shared_feature_df, shared_meta = await loop.run_in_executor(
                    train_pool,
                    functools.partial(
                        extract_shared_feature_panel,
                        panel_df,
                        benchmark_df=bench_df,
                    ),
                )
                state.stage_timings["shared_feature_panel"] = round(
                    (time.perf_counter() - t_feat0) * 1000.0, 2
                )

                for idx, horizon in enumerate(state.horizons):
                    _cancel_guard()
                    base_pct = int((idx / total_h) * 85)
                    state.current_horizon = horizon
                    state.current_family = state.model_family
                    state.current_fold = 0
                    state.stage = "model_fit" if idx > 0 else "feature_build"
                    state.progress_pct = max(state.progress_pct, min(90, base_pct + 15))
                    await self._persist_state(storage, state)

                    def _on_fold(fold_num: int, total_f: int, _idx: int = idx) -> None:
                        state.current_fold = fold_num
                        state.total_folds = total_f
                        state.stage = "model_fit"
                        span = 80.0 / max(1, total_h)
                        frac = fold_num / max(1, total_f)
                        state.progress_pct = max(
                            state.progress_pct,
                            min(92, int(10 + _idx * span + frac * span)),
                        )

                    res = await loop.run_in_executor(
                        train_pool,
                        functools.partial(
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
                            precomputed_feature_df=shared_feature_df,
                            precomputed_meta=shared_meta,
                            data_snapshot_epoch=snapshot_epoch,
                            on_fold_step=_on_fold,
                        ),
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

                try:
                    await self.prune_models(
                        storage,
                        symbol=state.symbol,
                        keep_latest=DEFAULT_MODEL_RETENTION_KEEP_LATEST,
                    )
                except Exception as exc:
                    logger.warning(
                        "Post-training model prune failed for %s: %s",
                        state.symbol,
                        exc,
                        exc_info=True,
                    )

                _cleanup_stage_dir(tmp_stage_dir)
                state.status = "completed"
                state.stage = "persist_and_register"
                state.progress_pct = 100
                state.elapsed_ms = state._compute_elapsed_ms()
                state.results = registered_results
                state.finished_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)
        except (TrainingCancelledError, asyncio.CancelledError):
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "cancelled"
            state.elapsed_ms = state._compute_elapsed_ms()
            state.error = "Cancelled by user request."
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
        except Exception as exc:
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "failed"
            state.elapsed_ms = state._compute_elapsed_ms()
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
                if state.cancel_event.is_set() or state.thread_cancel_event.is_set():
                    raise TrainingCancelledError("Cancelled before arena execution started.")

                state.status = "running"
                state.stage = "feature_build"
                state.progress_pct = 8
                state.started_mono = time.monotonic()
                state.started_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)

                snapshot_epoch = int(getattr(storage, "write_epoch", 0))
                panel_df, bench_df, region, bench_sym = await self._load_panel_and_benchmark(
                    storage, state.symbol
                )
                tmp_stage_dir.mkdir(parents=True, exist_ok=True)
                horizon = state.horizons[0]
                state.current_horizon = horizon
                loop = asyncio.get_running_loop()
                train_pool = get_runtime_executors().training_executor

                def _cancel_guard() -> None:
                    if state.cancel_event.is_set() or state.thread_cancel_event.is_set():
                        raise TrainingCancelledError("Cancelled by user request.")

                def _progress_cb(idx: int, total: int, fam: str) -> None:
                    state.current_family = fam
                    state.stage = f"arena:{fam}"
                    state.progress_pct = max(12, min(88, 12 + int((idx / max(1, total)) * 75)))

                def _fold_cb(fam: str, fold_num: int, total_f: int) -> None:
                    state.current_family = fam
                    state.current_fold = fold_num
                    state.total_folds = total_f

                arena_res = await loop.run_in_executor(
                    train_pool,
                    functools.partial(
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
                        on_fold_step=_fold_cb,
                        data_snapshot_epoch=snapshot_epoch,
                    ),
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

                try:
                    await self.prune_models(
                        storage,
                        symbol=state.symbol,
                        keep_latest=DEFAULT_MODEL_RETENTION_KEEP_LATEST,
                    )
                except Exception as exc:
                    logger.warning(
                        "Post-arena model prune failed for %s: %s",
                        state.symbol,
                        exc,
                        exc_info=True,
                    )

                snapshot = dict(arena_res)
                snapshot.pop("persisted_models", None)
                await storage.sqlite.upsert_ml_arena_run(snapshot)

                _cleanup_stage_dir(tmp_stage_dir)
                state.status = "completed"
                state.stage = "persist_and_register"
                state.progress_pct = 100
                state.elapsed_ms = state._compute_elapsed_ms()
                state.results = [snapshot]
                state.stage_timings = {"arena_total": float(arena_res.get("duration_ms", 0.0))}
                state.finished_at = datetime.now(UTC).isoformat()
                await self._persist_state(storage, state)
        except (TrainingCancelledError, asyncio.CancelledError):
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "cancelled"
            state.elapsed_ms = state._compute_elapsed_ms()
            state.error = "Cancelled by user request."
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
        except Exception as exc:
            _cleanup_stage_dir(tmp_stage_dir)
            state.status = "failed"
            state.elapsed_ms = state._compute_elapsed_ms()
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

    async def list_active_tasks(
        self, storage: CompositeStorageEngine, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Return all active (queued/running/cancelling) ML tasks merging memory and SQLite."""
        active_statuses = frozenset({"queued", "running", "cancelling"})
        by_id: dict[str, dict[str, Any]] = {}
        list_active_fn = getattr(storage.sqlite, "list_active_ml_training_tasks", None)
        if callable(list_active_fn):
            rows = await list_active_fn(limit=limit)
            for r in rows:
                by_id[str(r["task_id"])] = r
        else:
            for r in await storage.sqlite.list_ml_training_tasks(limit=200):
                if str(r.get("status") or "").lower() in active_statuses:
                    by_id[str(r["task_id"])] = r
        for tid, st in self._tasks.items():
            if str(st.status or "").lower() in active_statuses:
                by_id[tid] = st.to_dict()
            else:
                by_id.pop(tid, None)
        return sorted(
            by_id.values(),
            key=lambda x: str(x.get("created_at", "")),
            reverse=True,
        )

    async def count_active_tasks(self, storage: CompositeStorageEngine) -> int:
        """Count all active ML tasks independent of history page size."""
        active_statuses = frozenset({"queued", "running", "cancelling"})
        db_active_ids: set[str] = set()
        list_active_fn = getattr(storage.sqlite, "list_active_ml_training_tasks", None)
        if callable(list_active_fn):
            rows = await list_active_fn(limit=500)
            db_active_ids = {str(r["task_id"]) for r in rows if r.get("task_id")}
        else:
            count_fn = getattr(storage.sqlite, "count_active_ml_training_tasks", None)
            if callable(count_fn):
                db_cnt = int(await count_fn())
                mem_active = sum(
                    1 for st in self._tasks.values()
                    if str(st.status or "").lower() in active_statuses
                )
                return max(db_cnt, mem_active)
        for tid, st in self._tasks.items():
            if str(st.status or "").lower() in active_statuses:
                db_active_ids.add(tid)
            else:
                db_active_ids.discard(tid)
        return len(db_active_ids)

    async def cancel_task(
        self, storage: CompositeStorageEngine, task_id: str
    ) -> dict[str, Any] | None:
        state = self._tasks.get(task_id)
        if state is None:
            return await storage.sqlite.get_ml_training_task(task_id)
        if state.status in ("completed", "failed", "cancelled"):
            return state.to_dict()

        state.cancel_event.set()
        state.thread_cancel_event.set()
        if state.status == "queued":
            state.status = "cancelled"
            state.error = "Cancelled by user request."
            state.finished_at = datetime.now(UTC).isoformat()
            await self._persist_state(storage, state)
        elif state.status == "running":
            state.status = "cancelling"
            state.stage = "cancelling"
            await self._persist_state(storage, state)
        return state.to_dict()

    async def cancel_batch(
        self, storage: CompositeStorageEngine, batch_id: str
    ) -> list[dict[str, Any]]:
        """Cancel all queued/running tasks sharing `batch_id`."""
        targets = [
            tid for tid, st in self._tasks.items()
            if st.batch_id == batch_id and st.status not in ("completed", "failed", "cancelled")
        ]
        results: list[dict[str, Any]] = []
        for tid in targets:
            res = await self.cancel_task(storage, tid)
            if res is not None:
                results.append(res)
        return results

    async def delete_model(
        self, storage: CompositeStorageEngine, model_id: str
    ) -> bool:
        """Delete SQLite registry entry, evict warm cache, and purge artifact directory."""
        invalidate_artifact_cache(model_id)
        entry = await storage.sqlite.get_model_registry_entry(model_id)
        if entry is None:
            return False
        removed = await storage.sqlite.delete_model_registry(model_id)
        art_dir_str = str(entry.get("artifact_path") or "").strip()
        if art_dir_str:
            try:
                candidate = Path(art_dir_str).resolve()
                models_root = self.settings.models_dir.resolve()
                if (
                    candidate != models_root
                    and models_root in candidate.parents
                    and candidate.is_dir()
                ):
                    shutil.rmtree(candidate, ignore_errors=True)
            except Exception as exc:
                logger.warning(
                    "Failed to delete artifact dir for %s (%s): %s",
                    model_id,
                    art_dir_str,
                    exc,
                    exc_info=True,
                )
        return removed

    async def prune_models(
        self,
        storage: CompositeStorageEngine,
        *,
        symbol: str | None = None,
        keep_latest: int = DEFAULT_MODEL_RETENTION_KEEP_LATEST,
    ) -> dict[str, Any]:
        """Enforce model artifact retention per `(symbol, model_family, horizon)`."""
        from models.training_retention import prune_models_for_scope  # noqa: PLC0415

        return await prune_models_for_scope(
            storage,
            delete_model_fn=self.delete_model,
            symbol=symbol,
            keep_latest=keep_latest,
        )

    def shutdown(self) -> None:
        for st in self._tasks.values():
            st.cancel_event.set()
            st.thread_cancel_event.set()
            if st.asyncio_task is not None and not st.asyncio_task.done():
                st.asyncio_task.cancel()

    async def shutdown_async(self, *, timeout_seconds: float = 5.0) -> None:
        """Signal cancel and wait (bounded) for active tasks to persist terminal states."""
        active_tasks: list[asyncio.Task[Any]] = []
        for st in list(self._tasks.values()):
            st.cancel_event.set()
            st.thread_cancel_event.set()
            if st.asyncio_task is not None and not st.asyncio_task.done():
                st.asyncio_task.cancel()
                active_tasks.append(st.asyncio_task)
        if active_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*active_tasks, return_exceptions=True),
                    timeout=max(0.1, float(timeout_seconds)),
                )
            except TimeoutError:
                logger.warning(
                    "TrainingTaskManager shutdown timed out waiting for %d task(s)",
                    len([t for t in active_tasks if not t.done()]),
                )

__all__ = [
    "DEFAULT_MAX_QUEUED_TRAINING_TASKS",
    "DEFAULT_MODEL_RETENTION_KEEP_LATEST",
    "DEFAULT_TRAINING_TASK_TTL_SECONDS",
    "TrainingCancelledError",
    "TrainingQueueFullError",
    "TrainingTaskManager",
    "_ActiveTrainingState",
]
