"""
tests/unit/test_predictor_contract.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Step 9 verification suite covering:
1. Parameterized `BasePredictor` contract across built-ins + `TemplateMomentumPredictor`
2. Dynamic model registration, `mie.predictors` entry_points discovery & invalid-plugin guard
3. Thread-safe `register_safe_serialization_format` allowlist & unsafe format rejection
4. `ModelEvaluationService.compare_models` & API `/models` exposure of registered plugins
5. Durable SQLite `prediction_tasks` persistence, restart zombie sweep & task API recovery
6. `FeaturePipeline(standardize=True)` strictly leakage-free fit/transform scaling
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.prediction as prediction_api
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import AdjustType, DataOrigin, MarketBar, Timeframe
from core.exceptions import ModelIntegrityError
from core.interfaces.predictor import BasePredictor
from models.artifact_security import (
    ArtifactFileRecord,
    ModelManifest,
    get_serialization_param_validator,
    is_safe_serialization_format,
    list_safe_serialization_formats,
    register_safe_serialization_format,
)
from models.baselines.linear import MovingAverageLinearPredictor
from models.baselines.naive import NaiveBaselinePredictor
from models.baselines.template_predictor import TemplateMomentumPredictor
from models.evaluation_service import ModelEvaluationService
from models.execution import PredictionExecutionManager, PredictionTaskStatus
from models.features import FEATURE_NAMES, FeaturePipeline
from models.ml.lgbm_predictor import LightGBMPredictor
from models.registry import ModelRegistry
from storage.composite_engine import CompositeStorageEngine
from storage.sqlite_meta import SQLiteMetadataManager

_TEST_TOKEN = "step9_contract_test_bearer_token_1234567890"


def _make_bars(symbol: str = "600519.SH", count: int = 240, *, seed: int = 77) -> list[MarketBar]:
    rng = np.random.default_rng(seed)
    bars: list[MarketBar] = []
    cur = datetime(2024, 1, 2, tzinfo=UTC)
    price = 1500.0
    while len(bars) < count:
        if cur.weekday() < 5:
            ret = float(rng.normal(0.0005, 0.015))
            open_p = max(10.0, price)
            close_p = max(10.0, open_p * (1.0 + ret))
            high_p = max(open_p, close_p) * 1.012
            low_p = min(open_p, close_p) * 0.988
            vol = 1_500_000.0 + float(rng.uniform(0.0, 350_000.0))
            bars.append(
                MarketBar(
                    symbol=symbol,
                    timeframe=Timeframe.D1,
                    adj_type=AdjustType.NONE,
                    ts=cur,
                    open=round(open_p, 2),
                    high=round(high_p, 2),
                    low=round(low_p, 2),
                    close=round(close_p, 2),
                    volume=round(vol, 0),
                    amount=round(vol * close_p, 2),
                    data_origin=DataOrigin.SYNTHETIC_TEST,
                    source_id="unit_test",
                )
            )
            price = close_p
        cur += timedelta(days=1)
    return bars


@pytest.fixture()
def isolated_api_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("MIE_AUTH_ENABLED", "true")
    monkeypatch.setenv("MIE_API_TOKEN", _TEST_TOKEN)
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

    market_api._storage_engine = None
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    prediction_api._execution_manager = None

    app = create_app()
    with TestClient(app) as client:
        yield client

    if market_api._storage_engine is not None:
        asyncio.run(market_api._storage_engine.close())
        market_api._storage_engine = None
    if prediction_api._execution_manager is not None:
        prediction_api._execution_manager.shutdown(wait=False)
        prediction_api._execution_manager = None
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()


# --------------------------------------------------------------------------- #
# 1. Parameterized BasePredictor Contract
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "factory",
    [
        lambda: NaiveBaselinePredictor(horizon=5),
        lambda: MovingAverageLinearPredictor(horizon=5),
        lambda: LightGBMPredictor(n_estimators=25, horizon=5),
        lambda: TemplateMomentumPredictor(horizon=5),
    ],
    ids=["naive", "ridge_linear", "lightgbm", "template_momentum"],
)
def test_predictor_contract_lifecycle(factory: Any, tmp_path: Path) -> None:
    model: BasePredictor = factory()
    assert isinstance(model.model_name, str) and model.model_name
    assert isinstance(model.model_version, str) and model.model_version
    assert isinstance(model.task_description, str) and len(model.task_description) >= 10
    assert is_safe_serialization_format(model.serialization_format)
    assert model.preferred_device in ("auto", "cpu", "gpu")
    defaults = model.get_default_params()
    assert isinstance(defaults, dict) and len(defaults) > 0

    bars = _make_bars(count=220)
    pipeline = FeaturePipeline(horizon=5)
    X, y, dates, feat_names = pipeline.extract_training_dataset(bars)
    model.set_feature_names(feat_names)

    split = int(len(y) * 0.75)
    X_train, y_train = X[:split], y[:split]
    X_eval, y_eval = X[split:], y[split:]

    model.fit(X_train, y_train, train_end=dates[split - 1])
    pred = model.predict(X_eval[-1:], as_of=dates[-1], horizon=5, timeframe=Timeframe.D1)

    for key in (
        "point_estimate",
        "lower_bound",
        "upper_bound",
        "lower_bound_95",
        "upper_bound_95",
        "probabilities",
        "model_name",
        "model_version",
        "as_of",
    ):
        assert key in pred
    assert pred["lower_bound"] <= pred["point_estimate"] <= pred["upper_bound"]
    assert pred["lower_bound_95"] <= pred["lower_bound"]
    assert pred["upper_bound_95"] >= pred["upper_bound"]
    prob_sum = sum(float(pred["probabilities"][k]) for k in ("up", "flat", "down"))
    assert abs(prob_sum - 1.0) < 0.02

    metrics = model.evaluate(X_eval, y_eval, eval_start=dates[split])
    for metric_key in ("mae", "rmse", "win_rate", "sharpe"):
        assert metric_key in metrics
        assert np.isfinite(float(metrics[metric_key]))

    save_dir = tmp_path / model.model_name
    saved_path = model.save(save_dir)
    assert saved_path.exists()

    reloaded: BasePredictor = factory()
    reloaded.load(save_dir)
    pred_reloaded = reloaded.predict(
        X_eval[-1:], as_of=dates[-1], horizon=5, timeframe=Timeframe.D1
    )
    assert pred_reloaded["point_estimate"] == pytest.approx(pred["point_estimate"], rel=1e-5)
    assert pred_reloaded["lower_bound"] == pytest.approx(pred["lower_bound"], rel=1e-5)
    model.release()
    reloaded.release()


def test_template_progress_callback_invoked() -> None:
    bars = _make_bars(count=180)
    X, y, dates, _ = FeaturePipeline(horizon=5).extract_training_dataset(bars)
    seen_progress: list[float] = []
    model = TemplateMomentumPredictor(horizon=5)
    model.fit(X, y, train_end=dates[-1], progress_callback=seen_progress.append)
    assert len(seen_progress) >= 2
    assert seen_progress[-1] == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# 2. Dynamic Registration, Entry-Point Plugin Discovery & Comparison
# --------------------------------------------------------------------------- #


def test_dynamic_registration_and_evaluation_service(tmp_path: Path) -> None:
    artifacts_dir = tmp_path / "models"
    eval_dir = tmp_path / "evals"
    reg = ModelRegistry(artifacts_dir=artifacts_dir, auto_discover_plugins=False)
    assert "template_momentum_example" not in [m["model_name"] for m in reg.list_models()]

    with pytest.raises(TypeError, match="BasePredictor"):
        reg.register_model("not_a_predictor", dict)  # type: ignore[arg-type]

    reg.register_model("template_momentum_example", TemplateMomentumPredictor)
    with pytest.raises(ValueError, match="already registered"):
        reg.register_model("template_momentum_example", TemplateMomentumPredictor)
    reg.register_model("template_momentum_example", TemplateMomentumPredictor, allow_override=True)

    names = [m["model_name"] for m in reg.list_models()]
    assert "template_momentum_example" in names

    bars = _make_bars(count=360)
    svc = ModelEvaluationService(registry=reg, evaluations_dir=eval_dir)
    comparison = svc.compare_models(
        symbol="600519.SH",
        bars=bars,
        model_names=["naive_drift_baseline", "ridge_linear_baseline", "template_momentum_example"],
        horizon=5,
        timeframe=Timeframe.D1,
    )
    compared_names = {entry.model_name for entry in comparison.leaderboard}
    detail_names = {m.model_name for m in comparison.models}
    expected_names = {
        "naive_drift_baseline",
        "ridge_linear_baseline",
        "template_momentum_example",
    }
    assert compared_names == expected_names
    assert detail_names == expected_names

    summary = reg.train_and_evaluate(
        model_name="template_momentum_example",
        bars=bars,
        horizon=5,
        symbol="600519.SH",
        timeframe=Timeframe.D1,
        persist=True,
    )
    assert summary.artifact_persisted is True

    reg_reloaded = ModelRegistry(artifacts_dir=artifacts_dir, auto_discover_plugins=False)
    reg_reloaded.register_model("template_momentum_example", TemplateMomentumPredictor)
    forecast = reg_reloaded.forecast(
        symbol="600519.SH",
        bars=bars,
        model_name="template_momentum_example",
        horizon=5,
        timeframe=Timeframe.D1,
        allow_autofit=False,
    )
    assert forecast.model_name == "template_momentum_example"
    assert forecast.loaded_from_artifact is True


class _FakeEntryPoint:
    def __init__(self, name: str, loader: Any) -> None:
        self.name = name
        self._loader = loader

    def load(self) -> Any:
        return self._loader()


def test_entry_point_discovery_loads_valid_and_skips_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _mock_entry_points(*, group: str) -> list[_FakeEntryPoint]:
        assert group == "mie.predictors"
        return [
            _FakeEntryPoint("template_momentum_example", lambda: TemplateMomentumPredictor),
            _FakeEntryPoint("bad_type_plugin", lambda: object),
            _FakeEntryPoint(
                "crashing_plugin",
                lambda: (_ for _ in ()).throw(ImportError("simulated broken plugin")),
            ),
        ]

    monkeypatch.setattr("importlib.metadata.entry_points", _mock_entry_points)
    reg = ModelRegistry(artifacts_dir=tmp_path / "models", auto_discover_plugins=True)
    registered = [m["model_name"] for m in reg.list_models()]
    assert "template_momentum_example" in registered
    assert "bad_type_plugin" not in registered
    assert "crashing_plugin" not in registered


def test_api_models_endpoint_exposes_registered_plugin(isolated_api_client: TestClient) -> None:
    reg = prediction_api.get_prediction_registry()
    reg.register_model("template_momentum_example", TemplateMomentumPredictor, allow_override=True)
    resp = isolated_api_client.get(
        "/api/v1/prediction/models",
        headers={"Authorization": f"Bearer {_TEST_TOKEN}"},
    )
    assert resp.status_code == 200
    payload = resp.json()
    model_names = [m["model_name"] for m in payload["models"]]
    assert "template_momentum_example" in model_names


# --------------------------------------------------------------------------- #
# 3. Safe Serialization Format Registry
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "unsafe_format",
    ["pickle_v1", "joblib_v2", "yaml_dump", "eval_blob", "torch_pickle", "marshal_v1"],
)
def test_rejects_unsafe_serialization_formats(unsafe_format: str) -> None:
    with pytest.raises(ModelIntegrityError, match="forbidden"):
        register_safe_serialization_format(unsafe_format)
    assert not is_safe_serialization_format(unsafe_format)


def test_register_custom_safe_serialization_format(tmp_path: Path) -> None:
    def _validate_onnx_meta(params: dict[str, Any]) -> dict[str, Any]:
        return {"opset": int(params.get("opset", 17))}

    register_safe_serialization_format("onnx_v1", param_validator=_validate_onnx_meta)
    assert is_safe_serialization_format("onnx_v1")
    assert "onnx_v1" in list_safe_serialization_formats()
    validator = get_serialization_param_validator("onnx_v1")
    assert validator is not None
    assert validator({"opset": "18"}) == {"opset": 18}

    artifact = tmp_path / "custom.onnx"
    raw_bytes = b"mock-onnx-graph"
    artifact.write_bytes(raw_bytes)
    digest = hashlib.sha256(raw_bytes).hexdigest()
    manifest = ModelManifest(
        model_id="custom__template__600519_SH__D1__h5",
        model_name="custom_onnx",
        model_version="1.0.0",
        horizon=5,
        serialization_format="onnx_v1",
        residual_std=0.025,
        created_at=datetime.now(UTC).isoformat(),
        files={"custom.onnx": ArtifactFileRecord(sha256=digest, size_bytes=len(raw_bytes))},
        feature_schema_hash="a1b2c3d4e5f60708",
        feature_names=["ret_1d"],
        config_fingerprint="1122334455667788",
    )
    assert manifest.serialization_format == "onnx_v1"


# --------------------------------------------------------------------------- #
# 4. Prediction Task SQLite Persistence & Zombie Recovery
# --------------------------------------------------------------------------- #


def test_sqlite_prediction_tasks_persistence_and_zombie_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "meta.db"

    async def _scenario() -> None:
        store = SQLiteMetadataManager(db_path=db_path)
        await store.connect()
        try:
            mgr = PredictionExecutionManager(max_concurrency=1, sqlite_store=store)
            info = await mgr.submit_training_task(
                lambda: {"ok": True},
                operation="train_and_evaluate",
                symbol="600519.SH",
                model_name="template_momentum_example",
                horizon=5,
            )
            for _ in range(40):
                cur = mgr.get_task(info.task_id)
                if cur and cur.status == PredictionTaskStatus.COMPLETED:
                    break
                await asyncio.sleep(0.025)
            await asyncio.sleep(0.05)

            # Insert simulated interrupted pre-crash jobs
            await store.upsert_prediction_task(
                {
                    "task_id": "pred_zombie_pending",
                    "operation": "prediction_run",
                    "symbol": "000001.SZ",
                    "model_name": "ridge_linear_baseline",
                    "horizon": 5,
                    "status": "pending",
                    "cancel_requested": False,
                    "worker_active": False,
                    "created_at": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                }
            )
            await store.upsert_prediction_task(
                {
                    "task_id": "pred_zombie_running",
                    "operation": "train_and_evaluate",
                    "symbol": "000002.SZ",
                    "model_name": "lightgbm_quant_model",
                    "horizon": 10,
                    "status": "running",
                    "cancel_requested": False,
                    "worker_active": True,
                    "created_at": datetime(2026, 1, 1, 0, 1, tzinfo=UTC).isoformat(),
                    "started_at": datetime(2026, 1, 1, 0, 1, 5, tzinfo=UTC).isoformat(),
                }
            )
            mgr.shutdown(wait=True)
        finally:
            await store.close()

        # Simulate brand-new process & fresh ExecutionManager reading from same SQLite
        restarted_store = SQLiteMetadataManager(db_path=db_path)
        await restarted_store.connect()
        try:
            mgr2 = PredictionExecutionManager(max_concurrency=1, sqlite_store=restarted_store)
            recovered_count = await mgr2.recover_interrupted_tasks()
            assert recovered_count == 2

            completed = await mgr2.get_task_persisted(info.task_id)
            assert completed is not None
            assert completed.status == PredictionTaskStatus.COMPLETED
            assert completed.result == {"ok": True}

            z_pend = await mgr2.get_task_persisted("pred_zombie_pending")
            z_run = await mgr2.get_task_persisted("pred_zombie_running")
            assert z_pend is not None and z_pend.status == PredictionTaskStatus.FAILED
            assert z_run is not None and z_run.status == PredictionTaskStatus.FAILED
            assert z_run.worker_active is False
            assert z_run.error and "restart" in z_run.error.lower()

            listed = await mgr2.list_tasks_persisted(limit=10)
            listed_ids = {t.task_id for t in listed}
            assert {info.task_id, "pred_zombie_pending", "pred_zombie_running"} <= listed_ids
            mgr2.shutdown(wait=False)
        finally:
            await restarted_store.close()

    asyncio.run(_scenario())


def test_tasks_api_recovers_interrupted_jobs_across_rebind(
    isolated_api_client: TestClient,
) -> None:
    headers = {"Authorization": f"Bearer {_TEST_TOKEN}"}

    async def _seed_zombie() -> None:
        engine = await market_api.get_storage()
        assert isinstance(engine, CompositeStorageEngine)
        await engine.sqlite.upsert_prediction_task(
            {
                "task_id": "pred_api_zombie",
                "operation": "prediction_run",
                "symbol": "600519.SH",
                "model_name": "naive_drift_baseline",
                "horizon": 5,
                "status": "running",
                "cancel_requested": False,
                "worker_active": True,
                "created_at": datetime.now(UTC).isoformat(),
            }
        )

    asyncio.run(_seed_zombie())
    list_resp = isolated_api_client.get("/api/v1/prediction/tasks", headers=headers)
    assert list_resp.status_code == 200
    tasks = list_resp.json()["tasks"]
    zombie = next((t for t in tasks if t["task_id"] == "pred_api_zombie"), None)
    assert zombie is not None
    assert zombie["status"] == "failed"
    assert zombie["worker_active"] is False

    single_resp = isolated_api_client.get(
        "/api/v1/prediction/tasks/pred_api_zombie", headers=headers
    )
    assert single_resp.status_code == 200
    assert single_resp.json()["status"] == "failed"

    # Also verify real async run persists through SQLite
    run_resp = isolated_api_client.post(
        "/api/v1/prediction/run",
        json={
            "symbol": "600519.SH",
            "timeframe": "1d",
            "horizon": 5,
            "mode": "recommended",
            "model_name": "naive_drift_baseline",
            "allow_synthetic": True,
            "force_retrain": True,
        },
        headers=headers,
    )
    assert run_resp.status_code == 202
    task_id = run_resp.json()["task"]["task_id"]
    final_status = None
    for _ in range(80):
        poll = isolated_api_client.get(f"/api/v1/prediction/tasks/{task_id}", headers=headers)
        assert poll.status_code == 200
        final_status = poll.json()["status"]
        if final_status in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert final_status == "completed"


# --------------------------------------------------------------------------- #
# 5. FeaturePipeline Strict Standardization & No-Leakage Checks
# --------------------------------------------------------------------------- #


def test_feature_pipeline_standardize_leak_free() -> None:
    bars = _make_bars(count=220, seed=123)
    train_bars = bars[:160]
    test_bars = bars[120:]  # warmup + strictly unseen tail rows

    raw_pipe = FeaturePipeline(horizon=5, standardize=False)
    X_raw_tr, _, _, _ = raw_pipe.extract_training_dataset(train_bars)
    X_raw_te, _, _ = raw_pipe.transform(bars)

    std_pipe = FeaturePipeline(horizon=5, standardize=True)
    with pytest.raises(RuntimeError, match="fit\\(\\) before transform"):
        std_pipe.transform(train_bars)

    X_std_tr, _, _, names = std_pipe.fit_transform_training(train_bars)
    assert std_pipe.is_fitted
    assert set(std_pipe.fitted_feature_means) == set(FEATURE_NAMES)
    assert names == FEATURE_NAMES

    # Standardization statistics match training slice ONLY (adding future bars must not shift means)
    saved_means = dict(std_pipe.fitted_feature_means)
    saved_stds = dict(std_pipe.fitted_feature_stds)
    X_std_all, _, _ = std_pipe.transform(bars)
    assert std_pipe.fitted_feature_means == saved_means
    assert std_pipe.fitted_feature_stds == saved_stds
    assert np.all(np.isfinite(X_std_tr))
    assert np.all(np.isfinite(X_std_all))

    # Compare scaled vs raw directly to confirm train mean=0, std=1 scaling was applied
    col_means = np.mean(X_std_tr, axis=0)
    assert np.max(np.abs(col_means)) < 0.35
    assert X_raw_tr.shape[1] == X_std_tr.shape[1]
    assert not np.allclose(X_raw_te[-5:], X_std_all[-5:])

    # Constant-volume bars should yield safe 1.0 denominator instead of NaN / zero division
    flat_bars = [
        bar.model_copy(
            update={"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1000.0}
        )
        for bar in test_bars
    ]
    const_pipe = FeaturePipeline(horizon=5, standardize=True)
    const_pipe.fit(flat_bars)
    assert all(val >= 1.0 for val in const_pipe.fitted_feature_stds.values())
    X_const, _, _ = const_pipe.transform(flat_bars)
    assert np.all(np.isfinite(X_const))
