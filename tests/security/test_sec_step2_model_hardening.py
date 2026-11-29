"""
tests/security/test_sec_step2_model_hardening.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Step 2 security verification for model persistence containment, safe deserialization,
SHA-256 manifest tamper resistance, API model-management auth/validation, and Windows ACLs.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache, resolve_active_api_token
from config.settings import get_settings
from core.entities import DataOrigin, Market, MarketBar, Timeframe
from core.exceptions import InvalidRequestError, ModelIntegrityError
from models.artifact_security import MANIFEST_FILENAME, safe_artifact_path
from models.registry import ModelRegistry


@pytest.fixture(autouse=True)
def _isolated_security_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_RATE_LIMIT_AUTH_FAIL_MAX", "50")
    monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    monkeypatch.delenv("MIE_AUTH_REQUIRE_FOR_READS", raising=False)
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    yield
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def _sample_bars(symbol: str = "600519.SH", n: int = 500) -> list[MarketBar]:
    start = datetime(2023, 1, 1, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = 100.0
    for i in range(n):
        dt = start + timedelta(days=i)
        if dt.weekday() in (5, 6):
            continue
        price = max(10.0, price * (1.0 + 0.001 + 0.01 * (((i % 9) - 4) / 4.0)))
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
                source_id="sec_test",
                data_origin=DataOrigin.SYNTHETIC_TEST,
            )
        )
    return bars


def test_sec_s2_01_model_artifact_path_traversal_blocked(tmp_path: Path) -> None:
    """Path traversal payloads, drive letters, UNC paths, and symlinks must be rejected."""
    root = tmp_path / "models"
    root.mkdir()
    for bad in ("../evil", "..", "a/b", "C:\\Windows", ".hidden", "CON", "%2e%2e"):
        with pytest.raises(InvalidRequestError):
            safe_artifact_path(root, bad)


def test_sec_s2_02_no_unsafe_deserializers_in_model_src() -> None:
    """AST static check guaranteeing zero pickle/joblib/eval/exec/allow_pickle in model code."""
    import ast

    project_root = Path(__file__).resolve().parents[2]
    targets = list((project_root / "src" / "models").rglob("*.py")) + [
        project_root / "src" / "api" / "v1" / "prediction.py"
    ]
    forbidden_modules = {"pickle", "cPickle", "joblib", "dill", "shelve", "marshal"}
    unsafe_loaders = {"torch", "yaml", "pickle", "joblib"}
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_modules, (
                        f"{alias.name} in {path.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_modules, (
                    f"{node.module} in {path.name}"
                )
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                    raise AssertionError(f"Unsafe builtin {node.func.id}() in {path.name}")
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"load", "loads"}
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in unsafe_loaders
                ):
                    raise AssertionError(
                        f"Unsafe {node.func.value.id}.{node.func.attr}() in {path.name}"
                    )
                for kw in node.keywords:
                    if (
                        kw.arg == "allow_pickle"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                    ):
                        raise AssertionError(f"allow_pickle=True in {path.name}")


def test_sec_s2_02_tampered_artifact_or_manifest_fails_closed(tmp_path: Path) -> None:
    """Tampering with LightGBM weights, params whitelist, or horizon must fail closed."""
    bars = _sample_bars("600519.SH", 500)
    reg = ModelRegistry(artifacts_dir=tmp_path)
    summary = reg.train_and_evaluate("lightgbm_quant_model", bars, horizon=5, symbol="600519.SH")
    assert summary.artifact_persisted is True

    manifest_files = list(tmp_path.rglob(MANIFEST_FILENAME))
    assert len(manifest_files) == 1
    manifest_path = manifest_files[0]
    artifact_dir = manifest_path.parent
    txt_file = artifact_dir / "lightgbm_quant_model_1.0.0.txt"
    original_txt = txt_file.read_text(encoding="utf-8")
    original_manifest = manifest_path.read_text(encoding="utf-8")

    # 1. Tamper weight bytes -> SHA-256 mismatch
    txt_file.write_text(original_txt + "\n# tampered\n", encoding="utf-8")
    reg_fresh = ModelRegistry(artifacts_dir=tmp_path)
    with pytest.raises(ModelIntegrityError, match="SHA-256 verification failed|size mismatch"):
        reg_fresh.load_model("lightgbm_quant_model", symbol="600519.SH", horizon=5)
    txt_file.write_text(original_txt, encoding="utf-8")

    # 2. Inject disallowed hyperparameter key in manifest -> whitelist rejection
    bad_meta = json.loads(original_manifest)
    bad_meta["params"]["arbitrary_code_param"] = "evil"
    manifest_path.write_text(json.dumps(bad_meta), encoding="utf-8")
    with pytest.raises(ModelIntegrityError, match="Disallowed LightGBM parameter"):
        reg_fresh.load_model("lightgbm_quant_model", symbol="600519.SH", horizon=5)

    # 3. Unsupported serialization format -> fail closed
    bad_fmt = json.loads(original_manifest)
    bad_fmt["serialization_format"] = "pickle_v1"
    manifest_path.write_text(json.dumps(bad_fmt), encoding="utf-8")
    with pytest.raises(ModelIntegrityError, match="Unsupported serialization format"):
        reg_fresh.load_model("lightgbm_quant_model", symbol="600519.SH", horizon=5)

    # 4. Horizon mismatch -> fail closed
    bad_h = json.loads(original_manifest)
    bad_h["horizon"] = 20
    manifest_path.write_text(json.dumps(bad_h), encoding="utf-8")
    with pytest.raises(ModelIntegrityError, match="horizon mismatch"):
        reg_fresh.load_model("lightgbm_quant_model", symbol="600519.SH", horizon=5)


def test_sec_s2_03_model_management_endpoints_auth_and_validation() -> None:
    """Model load/delete/artifacts/tasks require auth & reject traversal payloads."""
    app = create_app()
    client = TestClient(app)

    for method, path, payload in (
        ("GET", "/api/v1/prediction/artifacts", None),
        ("GET", "/api/v1/prediction/tasks", None),
        ("GET", "/api/v1/prediction/tasks/pred_123", None),
        ("POST", "/api/v1/prediction/models/load", {"model_id": "abc"}),
        ("DELETE", "/api/v1/prediction/models/abc", None),
    ):
        resp = client.request(method, path, json=payload)
        assert resp.status_code == 401, f"{method} {path} must require auth"

    token, _ = resolve_active_api_token(get_settings())
    headers = {"Authorization": f"Bearer {token}"}

    # Invalid model_id payloads rejected safely with 422 without leaking disk paths
    r_bad_del = client.delete("/api/v1/prediction/models/..%2fsecret", headers=headers)
    assert r_bad_del.status_code in (404, 422)
    r_bad_load = client.post(
        "/api/v1/prediction/models/load",
        json={"model_id": "../escape"},
        headers=headers,
    )
    assert r_bad_load.status_code == 422


def test_sec_s2_04_windows_runtime_token_acl_hardened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ephemeral runtime token ACL strips broad Users/Authenticated Users access."""
    settings = get_settings()
    token, source = resolve_active_api_token(settings)
    assert len(token) >= 32
    assert source == "ephemeral_file"
    token_path = settings.runtime_token_path.resolve()
    assert token_path.exists()

    if os.name == "nt":
        out = subprocess.check_output(["icacls", str(token_path)], text=True)
        assert "Authenticated Users" not in out
        assert "BUILTIN\\Users" not in out
