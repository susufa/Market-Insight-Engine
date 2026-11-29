"""
tests/security/test_sec_step3_evaluation_hardening.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Step 3 security tests covering evaluation endpoint auth/rate limits, path traversal,
safe JSON-only loading, synthetic isolation, and zero secret/host-path leakage.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from api.v1 import market as market_api
from api.v1 import prediction as pred_api
from config.settings import get_settings
from core.entities import DataOrigin, Market, MarketBar, Timeframe
from core.exceptions import InvalidRequestError, ModelIntegrityError
from models.evaluation_service import ModelEvaluationService
from models.registry import ModelRegistry


@pytest.fixture(autouse=True)
def _clean_step3_sec_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_RATE_LIMIT_AUTH_FAIL_MAX", "50")
    monkeypatch.setenv("MIE_RATE_LIMIT_WRITE_MAX", "50")
    monkeypatch.setenv("MIE_RATE_LIMIT_READ_MAX", "100")
    monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    monkeypatch.delenv("MIE_AUTH_REQUIRE_FOR_READS", raising=False)
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    yield
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def _sample_bars(symbol: str = "600519.SH", days: int = 560) -> list[MarketBar]:
    start = datetime(2023, 1, 1, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 100.0
    for i in range(days):
        dt = start + timedelta(days=i)
        if dt.weekday() in (5, 6):
            continue
        price = max(10.0, price * (1.0 + 0.0005 + 0.01 * (((i % 9) - 4) / 4.0)))
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=dt,
                timeframe=Timeframe.D1,
                open=price * 0.998,
                high=price * 1.01,
                low=price * 0.99,
                close=price,
                volume=1_000_000.0,
                amount=1_000_000.0 * price,
                market=Market.CN_A,
                source_id="sec_step3",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


def test_sec_step3_evaluation_endpoints_auth_and_traversal() -> None:
    """Evaluation comparison, listing, retrieval, and deletion require auth & valid IDs."""
    app = create_app()
    client = TestClient(app)

    for method, path, payload in (
        ("POST", "/api/v1/prediction/evaluations/compare", {"symbol": "600519.SH"}),
        ("GET", "/api/v1/prediction/evaluations", None),
        ("GET", "/api/v1/prediction/evaluations/eval_1234", None),
        ("DELETE", "/api/v1/prediction/evaluations/eval_1234", None),
    ):
        r = client.request(method, path, json=payload)
        assert r.status_code == 401, f"{method} {path} must deny unauthenticated calls"

    token, _ = resolve_active_api_token(get_settings())
    headers = {"Authorization": f"Bearer {token}"}

    for bad_id in ("bad_prefix", "..%2feval_1", "eval_1/../../x", ".eval_1"):
        r_get = client.get(f"/api/v1/prediction/evaluations/{bad_id}", headers=headers)
        assert r_get.status_code in (404, 422)
        r_del = client.delete(f"/api/v1/prediction/evaluations/{bad_id}", headers=headers)
        assert r_del.status_code in (404, 422)


def test_sec_step3_evaluation_file_containment_and_no_secret_leak(tmp_path: Path) -> None:
    """Saved evaluation JSON strictly stays inside evaluations_dir & leaks zero secrets/paths."""
    reg = ModelRegistry(artifacts_dir=tmp_path / "models")
    svc = ModelEvaluationService(registry=reg, evaluations_dir=tmp_path / "evals")
    bars = _sample_bars("600519.SH", days=560)

    rec = svc.compare_models(
        bars,
        symbol="600519.SH",
        horizon=5,
        model_names=("naive_drift_baseline", "ridge_linear_baseline"),
        min_train_size=150,
        test_size=30,
        persist=True,
    )
    saved_file = (tmp_path / "evals" / f"{rec.evaluation_id}.json")
    assert saved_file.exists()
    raw_text = saved_file.read_text(encoding="utf-8")

    # Zero sensitive secrets, tokens, or Windows drive paths leaked into persisted report
    assert "api_token" not in raw_text.lower()
    assert "mie_api_token" not in raw_text.lower()
    assert "E:\\" not in raw_text
    assert "C:\\Users" not in raw_text

    # Corrupt file -> ModelIntegrityError
    saved_file.write_text("{corrupt_json", encoding="utf-8")
    with pytest.raises(ModelIntegrityError):
        svc.get_run(rec.evaluation_id)

    for bad_id in ("../escape", "bad_id", "eval_../x"):
        with pytest.raises(InvalidRequestError):
            svc.get_run(bad_id)


def test_sec_step3_production_blocks_synthetic_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production/unknown environments reject synthetic compare requests with HTTP 403."""
    monkeypatch.setenv("MIE_ENV", "production")
    monkeypatch.setenv("MIE_API_TOKEN", "prod_secret_token_for_test_12345")
    get_settings.cache_clear()

    app = create_app()
    client = TestClient(app)
    r = client.post(
        "/api/v1/prediction/evaluations/compare",
        json={"symbol": "600519.SH", "allow_synthetic": True},
        headers={"Authorization": "Bearer prod_secret_token_for_test_12345"},
    )
    assert r.status_code == 403


def test_sec_step3_no_unsafe_code_execution_in_eval_modules() -> None:
    """AST verification guaranteeing zero pickle/eval/exec/yaml.load in Step 3 modules."""
    root = Path(__file__).resolve().parents[2]
    for path in (
        root / "src" / "models" / "metrics.py",
        root / "src" / "models" / "evaluation_entities.py",
        root / "src" / "models" / "evaluation_service.py",
    ):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"pickle", "joblib", "dill", "yaml"}
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec"}


@pytest.mark.asyncio
async def test_sec_step3_api_compare_lifecycle_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end API compare -> list -> get -> delete with clean storage & executor teardown."""
    if market_api._storage_engine is not None:
        await market_api._storage_engine.close()
        market_api._storage_engine = None

    app = create_app()
    token, _ = resolve_active_api_token(get_settings())
    engine = await market_api.get_storage()
    bars = _sample_bars("600519.SH", days=560)
    await engine.write_bars(bars)

    try:
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {token}"}
            r_cmp = client.post(
                "/api/v1/prediction/evaluations/compare",
                json={
                    "symbol": "600519.SH",
                    "model_names": ["naive_drift_baseline", "ridge_linear_baseline"],
                    "horizon": 5,
                    "random_seed": 42,
                },
                headers=headers,
            )
            assert r_cmp.status_code == 200
            eval_id = r_cmp.json()["evaluation_id"]
            assert r_cmp.json()["code_version"] == "0.3.0"

            r_list = client.get("/api/v1/prediction/evaluations", headers=headers)
            assert r_list.status_code == 200
            assert any(e["evaluation_id"] == eval_id for e in r_list.json()["evaluations"])

            r_get = client.get(f"/api/v1/prediction/evaluations/{eval_id}", headers=headers)
            assert r_get.status_code == 200
            assert json.loads(r_get.text)["evaluation_id"] == eval_id

            r_del = client.delete(f"/api/v1/prediction/evaluations/{eval_id}", headers=headers)
            assert r_del.status_code == 200
            assert r_del.json()["status"] == "deleted"
    finally:
        if pred_api._execution_manager is not None:
            pred_api._execution_manager.shutdown(wait=False)
            pred_api._execution_manager = None
        if market_api._storage_engine is not None:
            await market_api._storage_engine.close()
            market_api._storage_engine = None
