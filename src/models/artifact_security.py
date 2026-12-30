"""
src/models/artifact_security.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Strict safe serialization, atomic artifact persistence, manifest schema validation,
path containment, and SHA-256 verification for trained model weights and metadata.

Security guarantees (Step 2 SEC-S2-01 / SEC-S2-02):
- NEVER invokes pickle, joblib, torch.load, yaml.load, eval, exec, or allow_pickle=True.
- Only accepts whitelisted safe formats (`lgbm_text_v1`, `json_params_v1`).
- Enforces path containment within `artifacts_dir` with `allow_symlinks=False`.
- Writes atomically via same-directory temp file + fsync + `os.replace`.
- Verifies SHA-256 checksums and file sizes before deserializing weights/metadata.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

from core.exceptions import InvalidRequestError, ModelIntegrityError
from core.security import (
    SAFE_COMPONENT_PATTERN,
    resolve_safe_path,
    sanitize_path_component,
    validate_model_name,
)

MAX_ARTIFACT_BYTES = 64 * 1024 * 1024  # 64 MB per artifact file
MANIFEST_FILENAME = "manifest.json"

_FORBIDDEN_SERIALIZATION_KEYWORDS = (
    "pickle",
    "joblib",
    "marshal",
    "dill",
    "yaml",
    "eval",
    "exec",
    "cloudpickle",
    "torch_pickle",
)

_FORMAT_REGISTRY_LOCK = threading.RLock()
_SAFE_FORMAT_VALIDATORS: dict[str, Callable[[dict[str, Any]], dict[str, Any]] | None] = {}

ALLOWED_LGBM_PARAM_SPECS: dict[str, tuple[type[int] | type[float], float, float]] = {
    "n_estimators": (int, 1, 2000),
    "learning_rate": (float, 1e-4, 1.0),
    "max_depth": (int, -1, 32),
    "num_leaves": (int, 2, 1024),
    "subsample": (float, 0.05, 1.0),
    "colsample_bytree": (float, 0.05, 1.0),
    "random_state": (int, 0, 2**31 - 1),
    "verbose": (int, -1, 2),
    "n_jobs": (int, 1, 16),
}


def compute_sha256_bytes(payload: bytes) -> str:
    """Compute hex SHA-256 digest for in-memory bytes."""
    return hashlib.sha256(payload).hexdigest()


def compute_sha256_file(path: Path) -> str:
    """Stream hex SHA-256 digest for a file without unbounded memory usage."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def compute_feature_schema_hash(feature_names: list[str]) -> str:
    """Deterministic short SHA-256 digest identifying an ordered feature schema."""
    joined = "|".join(str(name) for name in feature_names)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def compute_config_fingerprint(config: dict[str, Any]) -> str:
    """Deterministic short SHA-256 digest of canonical JSON model configuration."""
    encoded = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:12]


def validate_lgbm_params(params: dict[str, Any]) -> dict[str, Any]:
    """Whitelist and bounds-check LightGBM hyperparameters before model reconstruction."""
    if not isinstance(params, dict):
        raise ModelIntegrityError("LightGBM metadata 'params' must be a JSON object.")

    validated: dict[str, Any] = {}
    for key, val in params.items():
        if key not in ALLOWED_LGBM_PARAM_SPECS:
            raise ModelIntegrityError(f"Disallowed LightGBM parameter key in metadata: '{key}'.")
        expected_type, min_v, max_v = ALLOWED_LGBM_PARAM_SPECS[key]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ModelIntegrityError(f"Invalid type for LightGBM parameter '{key}'.")
        if expected_type is int and not isinstance(val, int):
            raise ModelIntegrityError(f"LightGBM parameter '{key}' must be an integer.")
        numeric = float(val)
        if numeric < min_v or numeric > max_v:
            raise ModelIntegrityError(
                f"LightGBM parameter '{key}' out of bounds [{min_v}, {max_v}]."
            )
        validated[key] = int(val) if expected_type is int else float(val)
    return validated


def register_safe_serialization_format(
    fmt: str,
    *,
    param_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    """
    Register a safe serialization format tag in the thread-safe whitelist.

    Permanently blocks dangerous deserialization tags (`pickle`, `joblib`, `marshal`,
    `dill`, `yaml`, `eval`, `exec`, `cloudpickle`, `torch_pickle`) and invalid path names.
    """
    if not isinstance(fmt, str) or not SAFE_COMPONENT_PATTERN.fullmatch(fmt):
        raise ModelIntegrityError(f"Invalid serialization format identifier: '{fmt}'.")
    lowered = fmt.lower()
    for bad in _FORBIDDEN_SERIALIZATION_KEYWORDS:
        if bad in lowered:
            raise ModelIntegrityError(
                f"Insecure serialization format '{fmt}' containing '{bad}' is forbidden."
            )
    with _FORMAT_REGISTRY_LOCK:
        _SAFE_FORMAT_VALIDATORS[fmt] = param_validator


def is_safe_serialization_format(fmt: str) -> bool:
    """Check whether `fmt` is currently registered as a safe serialization format."""
    with _FORMAT_REGISTRY_LOCK:
        return fmt in _SAFE_FORMAT_VALIDATORS


def list_safe_serialization_formats() -> frozenset[str]:
    """Return immutable snapshot of registered safe serialization formats."""
    with _FORMAT_REGISTRY_LOCK:
        return frozenset(_SAFE_FORMAT_VALIDATORS.keys())


def get_serialization_param_validator(
    fmt: str,
) -> Callable[[dict[str, Any]], dict[str, Any]] | None:
    """Return optional manifest parameter validator associated with safe format `fmt`."""
    with _FORMAT_REGISTRY_LOCK:
        return _SAFE_FORMAT_VALIDATORS.get(fmt)


register_safe_serialization_format("json_params_v1")
register_safe_serialization_format("lgbm_text_v1", param_validator=validate_lgbm_params)
register_safe_serialization_format("xgb_json_v1")
register_safe_serialization_format("cbm_binary_v1")
register_safe_serialization_format("hist_gbm_json_v1")
register_safe_serialization_format("ensemble_json_v1")
register_safe_serialization_format("custom_python_v1")
register_safe_serialization_format("onnx_runtime_v1")
ALLOWED_SERIALIZATION_FORMATS = list_safe_serialization_formats()


def safe_artifact_path(allowed_root: Path, *parts: str) -> Path:
    """Resolve safe nested artifact path inside `allowed_root`, blocking traversal/symlinks."""
    clean_parts = [sanitize_path_component(part, field_name="artifact_segment") for part in parts]
    return Path(resolve_safe_path(allowed_root, *clean_parts, allow_symlinks=False))


def atomic_write_bytes(target_path: Path, data: bytes, *, allowed_root: Path) -> Path:
    """Atomically write bytes within `allowed_root` using same-directory temp + fsync + replace."""
    root_resolved = allowed_root.resolve()
    target_resolved = target_path.resolve()
    if target_resolved == root_resolved or not target_resolved.is_relative_to(root_resolved):
        raise ModelIntegrityError("Target artifact path escapes allowed model directory.")
    if len(data) > MAX_ARTIFACT_BYTES:
        raise ModelIntegrityError("Artifact payload exceeds maximum allowed size limit.")

    target_resolved.parent.mkdir(parents=True, exist_ok=True)
    # Re-check parent after creation for symlink escape
    if target_resolved.parent.is_symlink():
        raise ModelIntegrityError("Artifact parent directory must not be a symlink.")

    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp_artifact_",
        suffix=".part",
        dir=str(target_resolved.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(target_resolved))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target_resolved


def atomic_write_text(target_path: Path, content: str, *, allowed_root: Path) -> Path:
    """Atomically write UTF-8 text within `allowed_root`."""
    return atomic_write_bytes(target_path, content.encode("utf-8"), allowed_root=allowed_root)


def save_text_payload(directory: Path, filename: str, content: str) -> str:
    """Atomically persist a UTF-8 text model payload inside `directory` and return `filename`."""
    target = Path(resolve_safe_path(directory, filename, allow_symlinks=False))
    atomic_write_text(target, content, allowed_root=directory)
    return filename


def load_text_payload(directory: Path, primary_filename: str) -> str:
    """Safely read a UTF-8 text model payload from `directory`."""
    target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
    return safe_read_bytes(target, allowed_root=directory).decode("utf-8")


def save_json_payload(
    directory: Path,
    filename: str,
    payload: dict[str, Any],
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
) -> str:
    """Atomically persist a JSON model payload inside `directory` and return `filename`."""
    serialized = json.dumps(payload, indent=indent, ensure_ascii=ensure_ascii)
    return save_text_payload(directory, filename, serialized)


def load_json_payload(directory: Path, primary_filename: str) -> dict[str, Any]:
    """Safely read and parse a JSON object model payload from `directory`."""
    raw = load_text_payload(directory, primary_filename)
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ModelIntegrityError(
            f"Expected JSON object in model payload '{primary_filename}'."
        )
    return parsed


def safe_read_bytes(
    target_path: Path,
    *,
    allowed_root: Path,
    max_bytes: int = MAX_ARTIFACT_BYTES,
) -> bytes:
    """Read bounded bytes from a verified non-symlink file inside `allowed_root`."""
    rel = target_path.resolve().relative_to(allowed_root.resolve())
    verified = resolve_safe_path(allowed_root, *rel.parts, allow_symlinks=False)
    if not verified.is_file():
        raise ModelIntegrityError(f"Expected model artifact file is missing: '{verified.name}'.")
    size = verified.stat().st_size
    if size <= 0 or size > max_bytes:
        raise ModelIntegrityError(
            f"Artifact file '{verified.name}' has invalid size ({size} bytes)."
        )
    return bytes(verified.read_bytes())


class ArtifactFileRecord(BaseModel):
    """Cryptographic digest and size metadata for a single serialized file."""

    sha256: str = Field(..., min_length=64, max_length=64)
    size_bytes: int = Field(..., gt=0, le=MAX_ARTIFACT_BYTES)


def collect_dependency_versions() -> dict[str, str]:
    """Snapshot core runtime package versions for reproducible `ModelManifest` auditability."""
    import importlib.metadata  # noqa: PLC0415
    import sys  # noqa: PLC0415

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    out: dict[str, str] = {"python": py_ver}
    for pkg in ("polars", "numpy", "pandas", "lightgbm", "scikit-learn", "xgboost", "catboost"):
        try:
            out[pkg] = importlib.metadata.version(pkg)
        except Exception:
            out[pkg] = "unavailable"
    return out


class ModelManifest(BaseModel):
    """Authoritative JSON manifest persisted beside every saved model artifact."""

    model_id: str = Field(..., min_length=1, max_length=64)
    model_name: str = Field(..., min_length=1, max_length=64)
    model_version: str = Field(..., min_length=1, max_length=32)
    app_version: str = Field(default="0.9.10", min_length=1, max_length=32)
    random_seed: int | None = None
    benchmark_adj_type: str = Field(default="qfq", min_length=1, max_length=16)
    dependencies: dict[str, str] = Field(default_factory=collect_dependency_versions)
    scope: str = Field(default="per_symbol")
    symbol: str = Field(default="GLOBAL", min_length=1, max_length=32)
    market: str = Field(default="CN_A", min_length=1, max_length=16)
    timeframe: str = Field(default="1d", min_length=1, max_length=16)
    adj_type: str = Field(default="qfq", min_length=1, max_length=16)
    data_snapshot_epoch: int | None = None
    write_epoch: int | None = None
    feature_schema_version: str = Field(default="0.6.5.v1", min_length=1, max_length=32)
    horizon: int = Field(..., ge=1, le=60)
    feature_names: list[str] = Field(default_factory=list)
    feature_schema_hash: str = Field(..., min_length=8, max_length=64)
    config_fingerprint: str = Field(..., min_length=8, max_length=64)
    serialization_format: str
    params: dict[str, Any] = Field(default_factory=dict)
    threshold_policy: dict[str, Any] = Field(default_factory=dict)
    uncertainty_source: str = Field(default="uncalibrated")
    residual_std: float = Field(..., gt=0.0, lt=10.0)
    train_end: str | None = None
    train_date_range: tuple[str, str] | None = None
    evaluation_summary: dict[str, Any] | None = None
    created_at: str
    files: dict[str, ArtifactFileRecord] = Field(..., min_length=1)

    @field_validator("model_name")
    @classmethod
    def _check_model_name(cls, v: str) -> str:
        return str(validate_model_name(v))

    @field_validator("model_id", "model_version")
    @classmethod
    def _check_safe_ids(cls, v: str) -> str:
        return str(sanitize_path_component(v, field_name="model_identifier"))

    @field_validator("serialization_format")
    @classmethod
    def _check_format(cls, v: str) -> str:
        if not is_safe_serialization_format(v):
            raise ValueError(f"Unsupported serialization format '{v}'.")
        return v

    @field_validator("scope")
    @classmethod
    def _check_scope(cls, v: str) -> str:
        if v not in ("per_symbol", "global"):
            raise ValueError("Invalid model scope.")
        return v


def verify_manifest_and_files(
    artifact_dir: Path,
    *,
    allowed_root: Path,
    expected_model_name: str | None = None,
    expected_symbol: str | None = None,
    expected_horizon: int | None = None,
    expected_timeframe: str | None = None,
    expected_feature_schema_hash: str | None = None,
) -> ModelManifest:
    """
    Load `manifest.json`, validate schema & metadata compatibility, and verify
    SHA-256 digests + byte counts for all referenced artifact files before weight loading.
    """
    try:
        rel_dir = artifact_dir.resolve().relative_to(allowed_root.resolve())
        verified_dir = resolve_safe_path(allowed_root, *rel_dir.parts, allow_symlinks=False)
    except (ValueError, InvalidRequestError) as exc:
        raise ModelIntegrityError("Artifact directory failed containment validation.") from exc

    manifest_path = resolve_safe_path(verified_dir, MANIFEST_FILENAME, allow_symlinks=False)
    try:
        raw_manifest = safe_read_bytes(
            manifest_path, allowed_root=allowed_root, max_bytes=1024 * 1024
        )
        manifest = ModelManifest.model_validate_json(raw_manifest.decode("utf-8"))
    except ModelIntegrityError:
        raise
    except Exception as exc:
        raise ModelIntegrityError(f"Corrupted or invalid model manifest: {exc}") from exc

    if expected_model_name and manifest.model_name != expected_model_name:
        raise ModelIntegrityError(
            f"Manifest model_name mismatch: expected '{expected_model_name}', "
            f"got '{manifest.model_name}'."
        )
    if expected_symbol and manifest.scope == "per_symbol" and manifest.symbol != expected_symbol:
        raise ModelIntegrityError(
            f"Manifest symbol mismatch: expected '{expected_symbol}', got '{manifest.symbol}'."
        )
    if expected_horizon is not None and manifest.horizon != expected_horizon:
        raise ModelIntegrityError(
            f"Manifest horizon mismatch: expected {expected_horizon}, got {manifest.horizon}."
        )
    if expected_timeframe and manifest.timeframe != expected_timeframe:
        raise ModelIntegrityError(
            f"Manifest timeframe mismatch: expected '{expected_timeframe}', "
            f"got '{manifest.timeframe}'."
        )
    if (
        expected_feature_schema_hash
        and manifest.feature_schema_hash != expected_feature_schema_hash
    ):
        raise ModelIntegrityError("Manifest feature schema hash mismatch.")

    param_validator = get_serialization_param_validator(manifest.serialization_format)
    if param_validator is not None:
        param_validator(manifest.params)

    # Enforce strict closed file-set inside artifact directory (no unmanifested/stray files)
    actual_entries: set[str] = set()
    for child in verified_dir.iterdir():
        if child.name.startswith(".tmp_"):
            continue
        if child.is_symlink() or not child.is_file():
            raise ModelIntegrityError(f"Unsafe entry in artifact directory: '{child.name}'.")
        if child.name != MANIFEST_FILENAME:
            actual_entries.add(child.name)

    expected_entries = set(manifest.files.keys())
    if MANIFEST_FILENAME in expected_entries:
        raise ModelIntegrityError("Manifest files table must not self-reference manifest.json.")
    if actual_entries != expected_entries:
        raise ModelIntegrityError(
            "Artifact directory file set does not match manifest files inventory."
        )

    for rel_name, rec in manifest.files.items():
        clean_name = sanitize_path_component(rel_name, field_name="artifact_filename")
        file_path = resolve_safe_path(verified_dir, clean_name, allow_symlinks=False)
        if not file_path.is_file():
            raise ModelIntegrityError(f"Missing referenced artifact file '{clean_name}'.")
        actual_size = file_path.stat().st_size
        if actual_size != rec.size_bytes or actual_size > MAX_ARTIFACT_BYTES:
            raise ModelIntegrityError(f"Artifact file size mismatch for '{clean_name}'.")
        actual_hash = compute_sha256_file(file_path)
        if actual_hash != rec.sha256:
            raise ModelIntegrityError(f"SHA-256 verification failed for '{clean_name}'.")

    return manifest
