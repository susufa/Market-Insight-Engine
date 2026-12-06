"""
tests/unit/test_onnx_adapter_067.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Deterministic offline unit tests for `ONNXSequencePredictor` (`0.6.7`):
- `manifest.json` schema validation, path traversal guard & `SHA-256` verification
- Graceful `runtime_unavailable` reporting when `onnxruntime` is absent (no crash)
- Causal sliding sequence construction, mocked `InferenceSession` inference, Conformal
  80%/95% calibration, and zero-pickle persistence + reload parity
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

import models.predictors.onnx_predictor as onnx_mod
from core.entities import MarketBar, Timeframe
from core.exceptions import ModelIntegrityError
from models.feature_pipeline import QuantFeaturePipeline
from models.plugin_sdk import scan_custom_plugins
from models.predictors.onnx_predictor import ONNXSequencePredictor, validate_onnx_package


def _bars(count: int = 130) -> list[MarketBar]:
    start = datetime(2024, 1, 2, tzinfo=UTC)
    out: list[MarketBar] = []
    price = 80.0
    for i in range(count):
        ts = start + timedelta(days=i)
        c = round(price * (1.0 + 0.004 * np.sin(i * 0.25)), 4)
        out.append(
            MarketBar(
                symbol="600519.SH",
                ts=ts,
                timeframe=Timeframe.D1,
                open=price,
                high=max(price, c) * 1.01,
                low=min(price, c) * 0.99,
                close=c,
                volume=1_000_000.0,
                amount=1_000_000.0 * c,
                source_id="test",
            )
        )
        price = c
    return out


def _write_fake_onnx_pkg(
    custom_dir: Path,
    dir_name: str = "gru_demo",
    *,
    bad_sha: bool = False,
    model_file_override: str | None = None,
) -> Path:
    pkg = custom_dir / dir_name
    pkg.mkdir(parents=True, exist_ok=True)
    onnx_bytes = b"ONNX-MOCK-MODEL-BYTES-V1"
    onnx_path = pkg / "model.onnx"
    onnx_path.write_bytes(onnx_bytes)
    sha = hashlib.sha256(onnx_bytes).hexdigest()
    if bad_sha:
        sha = "0" * 64
    manifest = {
        "plugin_id": "gru_demo",
        "display_name": "GRU Sequence Demo",
        "version": "1.0.0",
        "author": "MIE Test",
        "model_file": model_file_override or "model.onnx",
        "sha256": sha,
        "seq_len": 10,
        "feature_names": ["ret_1d", "ret_5d", "ret_20d", "realized_vol_20"],
        "horizon": 5,
        "input_name": "input",
        "output_name": "output",
        "output_mode": "regression_return",
    }
    (pkg / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return pkg


def test_onnx_manifest_security_and_graceful_missing_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_dir = tmp_path / "custom"
    custom_dir.mkdir(parents=True, exist_ok=True)

    # 1. Path traversal in model_file rejected cleanly
    bad_path_pkg = _write_fake_onnx_pkg(
        custom_dir, "bad_path", model_file_override="../secret.onnx"
    )
    with pytest.raises(ModelIntegrityError):
        validate_onnx_package(bad_path_pkg, allowed_root=custom_dir)

    # 2. SHA-256 tamper rejected cleanly
    bad_sha_pkg = _write_fake_onnx_pkg(custom_dir, "bad_sha", bad_sha=True)
    with pytest.raises(ModelIntegrityError, match="SHA-256"):
        validate_onnx_package(bad_sha_pkg, allowed_root=custom_dir)

    # 3. Missing onnxruntime degrades cleanly with runtime_unavailable status
    _write_fake_onnx_pkg(custom_dir, "valid_demo")
    monkeypatch.setattr(onnx_mod, "_load_onnxruntime", lambda: None)

    scan = scan_custom_plugins(custom_dir)
    demo = next(p for p in scan["plugins"] if p["plugin_id"] == "gru_demo")
    assert demo["plugin_type"] == "onnx_runtime"
    assert demo["audit_status"] == "runtime_unavailable"
    assert "onnxruntime" in str(demo["rejection_reason"])

    rejected_sha = next(p for p in scan["plugins"] if p["plugin_id"] == "bad_sha")
    assert rejected_sha["audit_status"] == "rejected"


def test_onnx_sequence_predictor_mocked_session_fit_conformal_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_dir = tmp_path / "custom"
    pkg_dir = _write_fake_onnx_pkg(custom_dir, "gru_demo")

    class _FakeSessionOptions:
        intra_op_num_threads: int = 1
        inter_op_num_threads: int = 1

    class _FakeInferenceSession:
        def __init__(self, path: str, sess_options: Any = None, providers: Any = None) -> None:
            assert Path(path).is_file()
            assert sess_options.intra_op_num_threads == 1
            assert providers == ["CPUExecutionProvider"]

        def run(self, output_names: list[str], feed: dict[str, np.ndarray]) -> list[np.ndarray]:
            assert output_names == ["output"]
            x = feed["input"]
            assert x.ndim == 3
            assert x.shape[1] == 10
            assert x.shape[2] == 4
            # Deterministic causal linear projection of latest sequence steps
            preds = 0.25 * np.mean(x[:, :, 0:2], axis=(1, 2))
            return [preds.reshape(-1, 1)]

    fake_ort = SimpleNamespace(
        SessionOptions=_FakeSessionOptions,
        InferenceSession=_FakeInferenceSession,
    )
    monkeypatch.setattr(onnx_mod, "_load_onnxruntime", lambda: fake_ort)

    scan = scan_custom_plugins(custom_dir)
    demo = next(p for p in scan["plugins"] if p["plugin_id"] == "gru_demo")
    assert demo["audit_status"] == "verified"

    pipe = QuantFeaturePipeline(horizon=5, standardize=False)
    bars = _bars(130)
    X, y, dates, feat_names = pipe.extract_training_dataset(bars)
    X_last, as_of, _ = pipe.extract_inference_snapshot(bars)

    adapter = ONNXSequencePredictor(package_dir=pkg_dir, allowed_root=custom_dir, horizon=5)
    adapter.fit_and_calibrate(X=X, y=y, feature_names=feat_names, train_end=dates[-1])
    pred_before = adapter.predict_latest(X_last, as_of=as_of, horizon=5)

    assert pred_before["model_family"] == "custom:gru_demo"
    assert len(pred_before["band_80_lower"]) == 5
    assert len(pred_before["band_95_upper"]) == 5

    save_dir = tmp_path / "saved_onnx"
    adapter.save_safe(save_dir)
    assert list(save_dir.rglob("*.pkl")) == []

    reloaded = ONNXSequencePredictor(package_dir=pkg_dir, allowed_root=custom_dir, horizon=5)
    reloaded.load_safe(save_dir)
    pred_after = reloaded.predict_latest(X_last, as_of=as_of, horizon=5)
    assert abs(pred_before["point_estimate"] - pred_after["point_estimate"]) < 1e-6
