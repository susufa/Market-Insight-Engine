"""
src/models/predictors/onnx_predictor.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Lightweight ONNX sequence predictor adapter (`ONNXSequencePredictor`, `0.6.7`).

Supports externally trained PyTorch/ONNX models (e.g. PatchTST / NLinear / GRU) exported as
`model.onnx + manifest.json` under `data/models/custom/<model_dir>/`.
Validates manifest schema, path containment (zero traversal/symlinks), and SHA-256 digests,
and gracefully degrades with `runtime_unavailable` whenever `onnxruntime` is not installed.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field, field_validator

from core.exceptions import InvalidRequestError, ModelIntegrityError
from core.security import resolve_safe_path, sanitize_path_component
from core.version import APP_VERSION
from models.artifact_security import (
    atomic_write_text,
    compute_sha256_file,
    safe_read_bytes,
)
from models.predictors.base import QuantPredictorAdapter


def _load_onnxruntime() -> Any | None:
    """Import `onnxruntime` dynamically when available (allows clean monkeypatching in tests)."""
    try:
        return importlib.import_module("onnxruntime")
    except ImportError:
        return None


def is_onnxruntime_available() -> bool:
    """Check whether lightweight CPU `onnxruntime` inference dependency is importable."""
    return _load_onnxruntime() is not None


class ONNXManifest(BaseModel):
    """Authoritative schema for `data/models/custom/<dir>/manifest.json`."""

    plugin_id: str = Field(..., min_length=2, max_length=48)
    display_name: str = Field(..., min_length=1, max_length=80)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    author: str = Field(default="community", max_length=64)
    model_file: str = Field(default="model.onnx", min_length=1, max_length=128)
    sha256: str = Field(..., min_length=64, max_length=64)
    seq_len: int = Field(default=20, ge=1, le=512)
    feature_names: list[str] = Field(..., min_length=1, max_length=256)
    horizon: int = Field(default=5, ge=1, le=60)
    supported_horizons: list[int] | None = None
    input_name: str = Field(default="input", min_length=1, max_length=64)
    output_name: str = Field(default="output", min_length=1, max_length=64)
    output_mode: Literal["regression_return", "direction_logits"] = "regression_return"
    description: str = Field(default="", max_length=300)

    @field_validator("plugin_id", "version")
    @classmethod
    def _safe_id(cls, val: str) -> str:
        return str(sanitize_path_component(val, field_name="onnx_identifier"))

    @field_validator("model_file")
    @classmethod
    def _safe_model_file(cls, val: str) -> str:
        cleaned = str(val).strip()
        if Path(cleaned).name != cleaned or ".." in cleaned or "/" in cleaned or "\\" in cleaned:
            raise ValueError(f"Unsafe ONNX model_file path: '{val}'.")
        if not cleaned.lower().endswith(".onnx"):
            raise ValueError("model_file must point to a `.onnx` weights file.")
        return cleaned

    @field_validator("sha256")
    @classmethod
    def _safe_sha(cls, val: str) -> str:
        cleaned = str(val).strip().lower()
        if len(cleaned) != 64 or any(c not in "0123456789abcdef" for c in cleaned):
            raise ValueError("sha256 must be a valid 64-char hex digest.")
        return cleaned


def validate_onnx_package(
    package_dir: Path,
    *,
    allowed_root: Path,
) -> tuple[ONNXManifest, Path]:
    """
    Validate `manifest.json`, resolve `model.onnx` inside `allowed_root` without symlinks,
    and verify exact SHA-256 digest before any inference runtime invocation.
    """
    try:
        rel = package_dir.resolve().relative_to(allowed_root.resolve())
        verified_dir = resolve_safe_path(allowed_root, *rel.parts, allow_symlinks=False)
    except (ValueError, InvalidRequestError) as exc:
        raise ModelIntegrityError("ONNX model directory failed path containment check.") from exc

    manifest_path = resolve_safe_path(verified_dir, "manifest.json", allow_symlinks=False)
    raw_manifest = safe_read_bytes(
        manifest_path, allowed_root=allowed_root, max_bytes=1024 * 1024
    )
    try:
        manifest = ONNXManifest.model_validate_json(raw_manifest.decode("utf-8"))
    except Exception as exc:
        raise ModelIntegrityError(f"Invalid ONNX manifest.json: {exc}") from exc

    model_path = resolve_safe_path(verified_dir, manifest.model_file, allow_symlinks=False)
    if not model_path.is_file() or model_path.is_symlink():
        raise ModelIntegrityError(
            f"ONNX weights file missing or symlinked: '{manifest.model_file}'."
        )

    actual_sha = compute_sha256_file(model_path).lower()
    if actual_sha != manifest.sha256:
        raise ModelIntegrityError(
            f"ONNX SHA-256 mismatch for '{manifest.plugin_id}': "
            f"expected {manifest.sha256[:12]}, got {actual_sha[:12]}."
        )
    return manifest, model_path


def inspect_onnx_plugin_dir(
    package_dir: Path,
    *,
    allowed_root: Path,
) -> dict[str, Any]:
    """Inspect a candidate `data/models/custom/<dir>/` ONNX package safely without failing."""
    rt_ok = is_onnxruntime_available()
    try:
        manifest, model_path = validate_onnx_package(package_dir, allowed_root=allowed_root)
    except Exception as exc:
        return {
            "plugin_id": package_dir.name,
            "display_name": package_dir.name,
            "version": "0.0.0",
            "author": "unknown",
            "plugin_type": "onnx_runtime",
            "audit_status": "rejected",
            "rejection_reason": str(exc),
            "line_number": None,
            "supported_horizons": [],
            "description": "",
            "onnx_runtime_available": rt_ok,
            "file_path": str(package_dir),
            "sha256": None,
        }

    horizons = manifest.supported_horizons or [manifest.horizon]
    if not rt_ok:
        return {
            "plugin_id": manifest.plugin_id,
            "display_name": manifest.display_name,
            "version": manifest.version,
            "author": manifest.author,
            "plugin_type": "onnx_runtime",
            "audit_status": "runtime_unavailable",
            "rejection_reason": (
                "Optional dependency `onnxruntime` is not installed. "
                "Install CPU runtime via `pip install onnxruntime` (or `pip install .[onnx]`)."
            ),
            "line_number": None,
            "supported_horizons": list(horizons),
            "description": manifest.description,
            "onnx_runtime_available": False,
            "file_path": str(model_path),
            "sha256": manifest.sha256,
        }

    return {
        "plugin_id": manifest.plugin_id,
        "display_name": manifest.display_name,
        "version": manifest.version,
        "author": manifest.author,
        "plugin_type": "onnx_runtime",
        "audit_status": "verified",
        "rejection_reason": None,
        "line_number": None,
        "supported_horizons": list(horizons),
        "description": manifest.description,
        "onnx_runtime_available": True,
        "file_path": str(model_path),
        "sha256": manifest.sha256,
    }


def _build_causal_sequences(
    X: np.ndarray,
    *,
    source_feature_names: list[str],
    target_feature_names: list[str],
    seq_len: int,
) -> np.ndarray:
    """
    Build strictly causal `[batch, seq_len, n_features]` tensor where sample `i` only reads
    rows `<= i` (left edge-padded for leading rows `< seq_len`).
    """
    arr = np.atleast_2d(np.asarray(X, dtype=np.float32))
    n_rows = arr.shape[0]
    src_index = {name: idx for idx, name in enumerate(source_feature_names)}
    aligned = np.zeros((n_rows, len(target_feature_names)), dtype=np.float32)
    for col_idx, fname in enumerate(target_feature_names):
        if fname in src_index and src_index[fname] < arr.shape[1]:
            col = arr[:, src_index[fname]]
            aligned[:, col_idx] = np.where(np.isfinite(col), col, 0.0)

    n_feat = len(target_feature_names)
    seq_tensor = np.zeros((n_rows, seq_len, n_feat), dtype=np.float32)
    for row_idx in range(n_rows):
        start = row_idx - seq_len + 1
        if start >= 0:
            seq_tensor[row_idx] = aligned[start : row_idx + 1]
        else:
            pad_cnt = -start
            prefix = aligned[: row_idx + 1]
            if len(prefix) > 0:
                pad_block = np.repeat(prefix[0:1], pad_cnt, axis=0)
                seq_tensor[row_idx] = np.concatenate([pad_block, prefix], axis=0)
    return seq_tensor


class ONNXSequencePredictor(QuantPredictorAdapter):
    """
    Unified `QuantPredictorAdapter` wrapping validated `model.onnx + manifest.json` models
    via CPU `onnxruntime.InferenceSession` + split-conformal calibration (`0.6.7`).
    """

    serialization_format = "onnx_runtime_v1"

    def __init__(
        self,
        *,
        package_dir: Path,
        allowed_root: Path,
        horizon: int = 5,
        model_version: str = APP_VERSION,
    ) -> None:
        self.package_dir = package_dir
        self.allowed_root = allowed_root
        self.manifest, self.model_path = validate_onnx_package(
            package_dir, allowed_root=allowed_root
        )
        self.model_family = f"custom:{self.manifest.plugin_id}"
        self.model_name = f"custom_onnx_{self.manifest.plugin_id}"
        super().__init__(horizon=horizon or self.manifest.horizon, model_version=model_version)
        self.effective_family = self.model_family
        self._session: Any | None = None

    def get_params(self) -> dict[str, Any]:
        return {
            "plugin_id": self.manifest.plugin_id,
            "seq_len": self.manifest.seq_len,
            "output_mode": self.manifest.output_mode,
            "sha256": self.manifest.sha256,
        }

    def _ensure_session(self) -> Any:
        if self._session is not None:
            return self._session
        ort = _load_onnxruntime()
        if ort is None:
            raise RuntimeError(
                "Optional dependency `onnxruntime` is unavailable for "
                f"ONNX model '{self.manifest.plugin_id}'. Install via `pip install onnxruntime`."
            )
        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = 1
        sess_opts.inter_op_num_threads = 1
        providers = ["CPUExecutionProvider"]
        self._session = ort.InferenceSession(
            str(self.model_path), sess_options=sess_opts, providers=providers
        )
        return self._session

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        """Bind causal feature schema and validate ONNX runtime readiness (inference-only)."""
        del y
        self.feature_names = list(feature_names)
        self._ensure_session()

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        session = self._ensure_session()
        src_features = self.feature_names or list(self.manifest.feature_names)
        x_seq = _build_causal_sequences(
            X,
            source_feature_names=src_features,
            target_feature_names=self.manifest.feature_names,
            seq_len=self.manifest.seq_len,
        )
        outputs = session.run([self.manifest.output_name], {self.manifest.input_name: x_seq})
        raw = np.asarray(outputs[0], dtype=float)
        if self.manifest.output_mode == "direction_logits" and raw.ndim == 2 and raw.shape[1] >= 2:
            # Map `[down, up]` or `[down, flat, up]` logits softly to signed expected return
            shifted = raw - np.max(raw, axis=1, keepdims=True)
            exp_v = np.exp(shifted)
            probs = exp_v / (np.sum(exp_v, axis=1, keepdims=True) + 1e-12)
            score = (
                probs[:, -1] - probs[:, 0]
                if probs.shape[1] >= 3
                else probs[:, 1] - probs[:, 0]
            )
            preds = score * 0.02
        else:
            if raw.ndim > 1:
                preds = raw[:, -1] if raw.shape[1] > 1 else raw.ravel()
            else:
                preds = raw.ravel()
        return np.asarray(np.where(np.isfinite(preds), preds, 0.0), dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        n = max(1, len(self.feature_names))
        weights = np.full(n, 0.1, dtype=float)
        target_set = set(self.manifest.feature_names)
        for idx, name in enumerate(self.feature_names):
            if name in target_set:
                weights[idx] = 1.0
        return weights

    def _save_model_payload(self, directory: Path) -> str:
        fname = f"{self.model_name}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        payload = {
            "serialization_format": self.serialization_format,
            "plugin_id": self.manifest.plugin_id,
            "package_dir": str(self.package_dir),
            "sha256": self.manifest.sha256,
            "horizon": self.horizon,
        }
        atomic_write_text(target, json.dumps(payload, indent=2), allowed_root=directory)
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        data = json.loads(safe_read_bytes(target, allowed_root=directory).decode("utf-8"))
        pkg_dir = Path(str(data["package_dir"]))
        self.package_dir = pkg_dir
        self.manifest, self.model_path = validate_onnx_package(
            pkg_dir, allowed_root=self.allowed_root
        )
        self._session = None
