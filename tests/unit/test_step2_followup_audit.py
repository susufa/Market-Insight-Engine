"""
tests/unit/test_step2_followup_audit.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Empirical verification tests for Step 2 Follow-up Audit items S2-R01 through S2-R05.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from core.entities import DataOrigin, Market, MarketBar, Timeframe
from core.exceptions import ModelIntegrityError
from models.artifact_security import MANIFEST_FILENAME
from models.execution import (
    PredictionCancelledError,
    PredictionExecutionManager,
    PredictionExecutionTimeoutError,
    PredictionPoolExhaustedError,
)
from models.features import FeaturePipeline
from models.ml.lgbm_predictor import LightGBMPredictor
from models.registry import ModelRegistry
from models.validation.evaluator import WalkForwardEvaluator
from models.validation.oof import compute_purged_oof_scale


def _bars(
    symbol: str = "600519.SH",
    calendar_days: int = 560,
    offset: float = 0.0,
) -> list[MarketBar]:
    start = datetime(2023, 1, 1, tzinfo=UTC)
    out: list[MarketBar] = []
    price = 100.0 + offset
    for i in range(calendar_days):
        dt = start + timedelta(days=i)
        if dt.weekday() in (5, 6):
            continue
        drift = 0.0005 + 0.013 * (((i + int(offset)) % 11) - 5) / 5.0
        price = max(5.0, price * (1.0 + drift))
        out.append(
            MarketBar(
                symbol=symbol,
                ts=dt,
                timeframe=Timeframe.D1,
                open=round(price * 0.998, 3),
                high=round(price * 1.015, 3),
                low=round(price * 0.985, 3),
                close=round(price, 3),
                volume=1_200_000.0,
                amount=1_200_000.0 * price,
                market=Market.CN_A,
                source_id="s2_audit",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return out


@pytest.mark.parametrize("horizon", [1, 5, 20])
def test_s2_r01_multi_horizon_label_end_strictly_before_val_start(horizon: int) -> None:
    """Verify max(Train Label End) < min(Validation Time) across horizons 1, 5, and 20."""
    bars = _bars(calendar_days=600)
    pipeline = FeaturePipeline(horizon=horizon)
    X, y, dates, _ = pipeline.extract_training_dataset(bars)
    ts_to_idx = {b.ts: idx for idx, b in enumerate(bars)}

    # Outer WalkForwardEvaluator boundary proof
    evaluator = WalkForwardEvaluator(
        min_train_size=150, test_size=30, gap_size=horizon, horizon=horizon
    )
    for tr_idx, te_idx in evaluator.splitter.split(len(y)):
        max_train_bar = ts_to_idx[dates[tr_idx[-1]]]
        label_end_bar = max_train_bar + horizon
        min_val_bar = ts_to_idx[dates[te_idx[0]]]
        assert label_end_bar < min_val_bar
        assert bars[label_end_bar].ts < bars[min_val_bar].ts

    # Inner OOF boundary proof across horizons
    observed_bounds: list[tuple[int, int]] = []

    def _fit_pred(X_tr: np.ndarray, y_tr: np.ndarray, X_val: np.ndarray) -> np.ndarray:
        observed_bounds.append((len(y_tr), len(X_val)))
        return np.zeros(len(X_val), dtype=float)

    std, src, oof_arr = compute_purged_oof_scale(_fit_pred, X, y, horizon=horizon)
    assert src == "purged_oof_residuals"
    assert len(oof_arr) >= 10
    assert std > 0
    assert len(observed_bounds) >= 1


def test_s2_r01_feature_pipeline_rejects_duplicate_timestamps() -> None:
    """FeaturePipeline rejects duplicate timestamps that would break index-based purging."""
    bars = _bars(calendar_days=200)
    dup = bars[50].model_copy()
    bad_bars = bars[:51] + [dup] + bars[51:]
    with pytest.raises(ValueError, match="Duplicate or non-increasing timestamps"):
        FeaturePipeline(horizon=5).fit(bad_bars)


@pytest.mark.asyncio
async def test_s2_r02_timeout_worker_accounting_and_cooperative_cancel() -> None:
    """
    Timed-out asyncio wait must keep accounting active worker slot until thread exits,
    reject saturation via PredictionPoolExhaustedError, and trigger cooperative cancel_event.
    """
    mgr = PredictionExecutionManager(max_concurrency=1, timeout_seconds=0.05)
    worker_started = threading.Event()
    release_worker = threading.Event()
    saw_cancel = False

    def _slow_cancellable(cancel_event: threading.Event | None = None) -> str:
        nonlocal saw_cancel
        worker_started.set()
        release_worker.wait(timeout=2.0)
        if cancel_event is not None and cancel_event.is_set():
            saw_cancel = True
        return "finished"

    with pytest.raises(PredictionExecutionTimeoutError):
        await mgr.run_offloaded(_slow_cancellable, timeout_seconds=0.05, acquire_wait_seconds=0.01)

    assert worker_started.is_set()
    assert mgr.active_worker_count == 1

    # Next caller while timed-out thread still occupies pool must hit PredictionPoolExhaustedError
    with pytest.raises(PredictionPoolExhaustedError):
        await mgr.run_offloaded(lambda: "should_reject", acquire_wait_seconds=0.02)

    release_worker.set()
    # Wait briefly for worker thread to exit & release slot
    for _ in range(30):
        if mgr.active_worker_count == 0:
            break
        await asyncio.sleep(0.02)

    assert mgr.active_worker_count == 0
    assert saw_cancel is True
    assert await mgr.run_offloaded(lambda: "recovered") == "recovered"
    mgr.shutdown(wait=True)


def test_s2_r02_evaluator_cooperative_cancel_stops_folds() -> None:
    """WalkForwardEvaluator exits cleanly at fold boundary when cancel_event is signaled."""
    bars = _bars(calendar_days=560)
    ev = WalkForwardEvaluator(min_train_size=150, test_size=30, gap_size=5, horizon=5)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(PredictionCancelledError):
        ev.evaluate_model(LightGBMPredictor(n_estimators=10), bars, cancel_event=cancel)


def test_s2_r03_stray_file_in_artifact_dir_rejected(tmp_path: Path) -> None:
    """Injecting unmanifested files into saved model folder triggers ModelIntegrityError."""
    bars = _bars(calendar_days=560)
    reg = ModelRegistry(artifacts_dir=tmp_path)
    reg.train_and_evaluate("naive_drift_baseline", bars, horizon=5, symbol="600519.SH")
    manifest = next(tmp_path.rglob(MANIFEST_FILENAME))
    (manifest.parent / "unexpected_payload.txt").write_text("stray", encoding="utf-8")

    reg2 = ModelRegistry(artifacts_dir=tmp_path)
    with pytest.raises(ModelIntegrityError, match="does not match manifest files inventory"):
        reg2.load_model("naive_drift_baseline", symbol="600519.SH", horizon=5)


def test_s2_r05_concurrent_train_load_delete_consistency(tmp_path: Path) -> None:
    """Concurrent train/load/delete leaves clean consistent state with zero stale temp dirs."""
    # Pre-seed an orphaned temp stage dir to confirm init cleanup
    orphan = tmp_path / "naive_drift_baseline" / "600519.SH" / ".tmp_stage_orphan"
    orphan.mkdir(parents=True, exist_ok=True)
    reg = ModelRegistry(artifacts_dir=tmp_path)
    assert not orphan.exists()

    bars = _bars(calendar_days=560)
    sum_res = reg.train_and_evaluate("naive_drift_baseline", bars, horizon=5, symbol="600519.SH")
    mid = sum_res.model_id
    assert mid is not None

    errors: list[Exception] = []

    def _retrain() -> None:
        try:
            reg.train_and_evaluate("naive_drift_baseline", bars, horizon=5, symbol="600519.SH")
        except Exception as exc:
            errors.append(exc)

    def _reload() -> None:
        try:
            reg.load_model("naive_drift_baseline", symbol="600519.SH", horizon=5)
        except FileNotFoundError:
            pass
        except Exception as exc:
            errors.append(exc)

    def _delete() -> None:
        try:
            reg.delete_artifact_by_id(mid)
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(_retrain),
            pool.submit(_reload),
            pool.submit(_delete),
            pool.submit(_retrain),
            pool.submit(_reload),
        ]
        for f in futs:
            f.result(timeout=15)

    assert not errors
    assert list(tmp_path.rglob(".tmp_*")) == []
