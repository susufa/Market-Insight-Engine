"""
src/models/plugin_sdk.py
~~~~~~~~~~~~~~~~~~~~~~~~
Custom Model Plugin SDK (`0.6.7`) supporting sandboxed Python plugins and ONNX models
discovered under `data/models/custom/`.

Security & Resilience Guarantees:
1. `PluginASTAuditor` statically parses every `.py` plugin before import/execution, rejecting
   dangerous OS/subprocess/network/eval/exec/importlib constructs and verifying compliance
   with `CustomPredictorPlugin`.
2. Runtime `fit()` and `predict()` execute inside timeout-bounded & exception-isolated wrappers
   (`MIE_ML_PLUGIN_TIMEOUT_SECONDS`), preventing deadlocks or buggy plugins from crashing the app.
3. Zero-pickle JSON persistence (`custom_python_v1`) with re-audit before loading artifacts.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

import numpy as np
from pydantic import BaseModel, Field, field_validator

from config import get_settings
from core.security import resolve_safe_path, sanitize_path_component
from core.version import APP_VERSION
from models.artifact_security import (
    atomic_write_text,
    compute_sha256_bytes,
    compute_sha256_file,
    load_json_payload,
    save_json_payload,
)
from models.plugin_ast import (
    PluginASTAuditor,
    PluginAuditError,
    PluginExecutionError,
    PluginExecutionTimeoutError,
)
from models.plugin_ast import (
    _extract_plugin_metadata_from_ast as _extract_meta_ast_impl,
)
from models.plugin_sandbox import (
    run_in_subprocess_sandbox,
    verify_plugin_bytes_for_execution,
)
from models.predictors.base import QuantPredictorAdapter
from models.predictors.onnx_predictor import (
    ONNXSequencePredictor,
    inspect_onnx_plugin_dir,
    is_onnxruntime_available,
)

T = TypeVar("T")

_TEMPLATE_FILENAME = "example_momentum_plugin.py.template"
_SOURCE_TEMPLATE_PATH = (
    Path(__file__).resolve().parent / "templates" / _TEMPLATE_FILENAME
)

class PluginMetadata(BaseModel):
    """Metadata descriptor returned by `CustomPredictorPlugin.metadata()`."""

    plugin_id: str = Field(..., min_length=2, max_length=48)
    display_name: str = Field(..., min_length=1, max_length=80)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    author: str = Field(default="community", max_length=64)
    supported_horizons: list[int] = Field(
        default_factory=lambda: [1, 3, 5, 10, 20], min_length=1, max_length=10
    )
    description: str = Field(default="", max_length=300)

    @field_validator("plugin_id", "version")
    @classmethod
    def _validate_safe_id(cls, value: str) -> str:
        return str(sanitize_path_component(value, field_name="plugin_id"))


class PluginPrediction(BaseModel):
    """Structured output contract returned by `CustomPredictorPlugin.predict()`."""

    point_estimate: float
    predictions: list[float] | None = None
    q10: float | None = None
    q90: float | None = None
    q025: float | None = None
    q975: float | None = None
    probabilities: dict[str, float] | None = None


class CustomPredictorPlugin(ABC):
    """
    Base class required for all local Python custom predictors dropped in `data/models/custom/`.
    """

    def __init__(self) -> None:
        self.state_: dict[str, Any] = {}

    def load_state(self, state: dict[str, Any]) -> None:
        """Restore pure-JSON learned parameters after reload (zero pickle)."""
        self.state_ = dict(state or {})

    @abstractmethod
    def metadata(self) -> PluginMetadata:
        """Return unique identifier, display label, supported horizons, and description."""

    @abstractmethod
    def fit(self, panel_df: Any, horizon: int) -> dict[str, Any] | None:
        """Fit plugin strictly on causal training dataframe (`<= T`)."""

    @abstractmethod
    def predict(self, panel_df: Any, horizon: int) -> PluginPrediction | dict[str, Any]:
        """Predict next-horizon expected return strictly from causal inputs (`<= T`)."""


def run_plugin_with_timeout(
    fn: Callable[[], T],
    *,
    timeout_seconds: float | None = None,
    op_name: str = "plugin_call",
) -> T:
    """
    Execute untrusted plugin logic in a bounded daemon worker with timeout and exception capture.
    """
    eff_timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else float(get_settings().ml_plugin_timeout_seconds)
    )
    eff_timeout = max(0.05, eff_timeout)

    result_box: dict[str, Any] = {}
    exc_box: dict[str, BaseException] = {}

    def _target() -> None:
        try:
            result_box["val"] = fn()
        except BaseException as exc:
            exc_box["err"] = exc

    worker = threading.Thread(target=_target, daemon=True, name=f"mie-{op_name}")
    worker.start()
    worker.join(timeout=eff_timeout)

    if worker.is_alive():
        raise PluginExecutionTimeoutError(
            f"Plugin operation '{op_name}' exceeded timeout ({eff_timeout:.2f}s)."
        )
    if "err" in exc_box:
        err = exc_box["err"]
        if isinstance(err, (PluginExecutionTimeoutError, PluginExecutionError, PluginAuditError)):
            raise err
        raise PluginExecutionError(
            f"Plugin '{op_name}' raised {type(err).__name__}: {err}"
        ) from err
    return result_box["val"]  # type: ignore[no-any-return]


def _instantiate_python_plugin(
    py_path: Path,
    *,
    class_name: str,
    timeout_seconds: float | None = None,
) -> tuple[CustomPredictorPlugin, PluginMetadata]:
    """Import an already AST-verified `.py` module and instantiate `CustomPredictorPlugin`."""
    mod_name = f"_mie_custom_plugin_{uuid4().hex}"
    spec = importlib.util.spec_from_file_location(mod_name, str(py_path))
    if spec is None or spec.loader is None:
        raise PluginAuditError(f"Failed creating import spec for '{py_path.name}'.")

    module = importlib.util.module_from_spec(spec)

    def _load_and_meta() -> tuple[CustomPredictorPlugin, PluginMetadata]:
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)  # type: ignore[union-attr]
            cls = getattr(module, class_name)
            inst = cls()
            if not isinstance(inst, CustomPredictorPlugin):
                raise PluginAuditError(
                    f"Class '{class_name}' is not an instance of CustomPredictorPlugin."
                )
            meta_raw = inst.metadata()
            meta = (
                meta_raw
                if isinstance(meta_raw, PluginMetadata)
                else PluginMetadata.model_validate(meta_raw)
            )
            return inst, meta
        finally:
            sys.modules.pop(mod_name, None)

    return run_plugin_with_timeout(
        _load_and_meta, timeout_seconds=timeout_seconds, op_name=f"load:{py_path.name}"
    )


def ensure_example_template(custom_dir: Path) -> Path:
    """
    Sync the canonical `example_momentum_plugin.py.template` into `custom_dir` on first run
    without ever overwriting user edits.
    """
    custom_dir.mkdir(parents=True, exist_ok=True)
    dest = custom_dir / _TEMPLATE_FILENAME
    if not dest.exists() and _SOURCE_TEMPLATE_PATH.is_file():
        atomic_write_text(
            dest,
            _SOURCE_TEMPLATE_PATH.read_text(encoding="utf-8"),
            allowed_root=custom_dir,
        )
    return dest


def _extract_plugin_metadata_from_ast(
    source: str,
    *,
    class_name: str,
    fallback_id: str,
) -> PluginMetadata:
    """Statically extract PluginMetadata literals via models.plugin_ast."""
    res: PluginMetadata = _extract_meta_ast_impl(
        source,
        class_name=class_name,
        fallback_id=fallback_id,
        metadata_cls=PluginMetadata,
    )
    return res


def _load_trust_map_sync(db_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read persisted `plugin_trust` table synchronously in read-only mode (fail-closed)."""
    import sqlite3  # noqa: PLC0415

    target_db = db_path or (get_settings().data_root / "meta.db")
    if not target_db.is_file():
        return {}
    trust_map: dict[str, dict[str, Any]] = {}
    try:
        uri = f"file:{target_db.resolve().as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            cur = con.execute(
                "SELECT plugin_id, sha256, status, trusted_at FROM plugin_trust;"
            )
            for row in cur.fetchall():
                trust_map[str(row[0])] = {
                    "plugin_id": str(row[0]),
                    "sha256": str(row[1]),
                    "status": str(row[2]),
                    "trusted_at": str(row[3]) if row[3] else None,
                }
        finally:
            con.close()
    except Exception:
        return {}
    return trust_map


def scan_custom_plugins(
    custom_dir: Path,
    *,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """
    Scan `custom_dir` (`data/models/custom/`) for Python SDK plugins (`*.py`) and
    ONNX packages (`<dir>/manifest.json`), performing pure static AST safety audit &
    metadata extraction WITHOUT ever executing plugin code in-process.
    """
    _ = timeout_seconds
    template_path = ensure_example_template(custom_dir)
    auditor = PluginASTAuditor()
    plugins: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for entry in sorted(custom_dir.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith(".") or entry.name == "__pycache__":
            continue
        if entry.is_symlink():
            plugins.append(
                {
                    "plugin_id": entry.stem,
                    "display_name": entry.name,
                    "version": "0.0.0",
                    "author": "unknown",
                    "plugin_type": "python_sdk" if entry.suffix == ".py" else "onnx_runtime",
                    "audit_status": "rejected",
                    "rejection_reason": "Symlinks are forbidden inside data/models/custom/.",
                    "line_number": None,
                    "supported_horizons": [],
                    "description": "",
                    "onnx_runtime_available": is_onnxruntime_available(),
                    "file_path": str(entry),
                    "sha256": None,
                }
            )
            continue

        if entry.is_file() and entry.suffix == ".py" and not entry.name.startswith("_"):
            try:
                verified_py = resolve_safe_path(custom_dir, entry.name, allow_symlinks=False)
                raw_bytes = verified_py.read_bytes()
                file_sha = compute_sha256_bytes(raw_bytes)
                source_txt = raw_bytes.decode("utf-8-sig")
                audit = auditor.audit_source(source_txt, filename=str(verified_py))
                if not audit.passed or audit.plugin_class_name is None:
                    first_v = audit.violations[0] if audit.violations else None
                    plugins.append(
                        {
                            "plugin_id": entry.stem,
                            "display_name": entry.stem,
                            "version": "0.0.0",
                            "author": "unknown",
                            "plugin_type": "python_sdk",
                            "audit_status": "rejected",
                            "rejection_reason": "; ".join(v.reason for v in audit.violations),
                            "line_number": first_v.line if first_v else 1,
                            "supported_horizons": [],
                            "description": "",
                            "onnx_runtime_available": is_onnxruntime_available(),
                            "file_path": str(verified_py),
                            "sha256": file_sha,
                        }
                    )
                    continue

                meta = _extract_plugin_metadata_from_ast(
                    source_txt,
                    class_name=audit.plugin_class_name,
                    fallback_id=entry.stem,
                )
                if meta.plugin_id in seen_ids:
                    raise PluginAuditError(
                        f"Duplicate custom plugin_id '{meta.plugin_id}' discovered."
                    )
                seen_ids.add(meta.plugin_id)
                plugins.append(
                    {
                        "plugin_id": meta.plugin_id,
                        "display_name": meta.display_name,
                        "version": meta.version,
                        "author": meta.author,
                        "plugin_type": "python_sdk",
                        "audit_status": "verified",
                        "rejection_reason": None,
                        "line_number": None,
                        "supported_horizons": list(meta.supported_horizons),
                        "description": meta.description,
                        "onnx_runtime_available": is_onnxruntime_available(),
                        "file_path": str(verified_py),
                        "sha256": file_sha,
                    }
                )
            except Exception as exc:
                plugins.append(
                    {
                        "plugin_id": entry.stem,
                        "display_name": entry.stem,
                        "version": "0.0.0",
                        "author": "unknown",
                        "plugin_type": "python_sdk",
                        "audit_status": "rejected",
                        "rejection_reason": str(exc),
                        "line_number": 1,
                        "supported_horizons": [],
                        "description": "",
                        "onnx_runtime_available": is_onnxruntime_available(),
                        "file_path": str(entry),
                        "sha256": None,
                    }
                )
        elif entry.is_dir() and (entry / "manifest.json").exists():
            rec = inspect_onnx_plugin_dir(entry, allowed_root=custom_dir)
            pid = str(rec["plugin_id"])
            if rec["audit_status"] == "verified" and pid in seen_ids:
                rec["audit_status"] = "rejected"
                rec["rejection_reason"] = f"Duplicate plugin_id '{pid}'."
            seen_ids.add(pid)
            plugins.append(rec)

    return {
        "custom_dir": str(custom_dir),
        "template_file": str(template_path),
        "onnx_runtime_available": is_onnxruntime_available(),
        "total_count": len(plugins),
        "verified_count": sum(1 for p in plugins if p["audit_status"] == "verified"),
        "rejected_count": sum(1 for p in plugins if p["audit_status"] == "rejected"),
        "plugins": plugins,
    }


def _extract_predictions_array(
    raw_res: PluginPrediction | dict[str, Any],
    expected_rows: int,
) -> np.ndarray | None:
    payload = raw_res.model_dump() if isinstance(raw_res, PluginPrediction) else dict(raw_res)
    vec = payload.get("predictions")
    if vec is not None and len(vec) == expected_rows:
        arr = np.asarray([float(v) for v in vec], dtype=float)
        return np.asarray(np.where(np.isfinite(arr), arr, 0.0), dtype=float)
    if expected_rows == 1 and "point_estimate" in payload:
        val = float(payload["point_estimate"])
        return np.asarray([val if np.isfinite(val) else 0.0], dtype=float)
    return None


class CustomPythonPluginAdapter(QuantPredictorAdapter):
    """
    Bridge wrapping an AST-audited `CustomPredictorPlugin` into `QuantPredictorAdapter`
    with timeout isolation, causal feature frames, conformal calibration, and zero-pickle I/O.
    """

    serialization_format = "custom_python_v1"

    def __init__(
        self,
        *,
        plugin_id: str,
        plugin_path: Path,
        class_name: str,
        meta: PluginMetadata,
        timeout_seconds: float | None = None,
        horizon: int = 5,
        model_version: str = APP_VERSION,
        custom_dir: Path | None = None,
        trust_map: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.plugin_id = sanitize_path_component(plugin_id, field_name="plugin_id")
        self.plugin_path = plugin_path
        self.class_name = class_name
        self.plugin_meta = meta
        self.timeout_seconds = timeout_seconds
        self.custom_dir = custom_dir
        self._explicit_trust_map = trust_map
        self.model_family = f"custom:{self.plugin_id}"
        self.model_name = f"custom_{self.plugin_id}"
        super().__init__(horizon=horizon, model_version=model_version)
        self.effective_family = self.model_family
        self._fit_state: dict[str, Any] = {}
        self._source_sha256: str = compute_sha256_file(plugin_path)

    def get_params(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "plugin_version": self.plugin_meta.version,
            "source_sha256": self._source_sha256[:16],
        }

    def _effective_custom_dir(self) -> Path:
        return self.custom_dir or get_settings().custom_models_dir

    def _load_and_verify_source(self) -> tuple[str, str]:
        """Read plugin bytes once, enforce zero-trust SHA-256 & AST audit (zero in-process exec)."""
        eff_dir = self._effective_custom_dir()
        safe_name = sanitize_path_component(self.plugin_path.name, field_name="plugin_path")
        verified_py = resolve_safe_path(eff_dir, safe_name, allow_symlinks=False)
        raw_bytes = verified_py.read_bytes()
        trust_map = (
            self._explicit_trust_map
            if self._explicit_trust_map is not None
            else _load_trust_map_sync()
        )
        allowed, _t_status, current_sha, err_code = verify_plugin_bytes_for_execution(
            self.plugin_id, raw_bytes, trust_map
        )
        if not allowed:
            raise PluginAuditError(
                f"Plugin '{self.plugin_id}' execution blocked ({err_code})."
            )
        if self._source_sha256 and current_sha.lower() != self._source_sha256.lower():
            raise PluginAuditError(
                f"Plugin '{self.plugin_id}' SHA-256 mismatch against pinned artifact digest."
            )
        source_txt = raw_bytes.decode("utf-8-sig")
        audit = PluginASTAuditor().audit_source(source_txt, filename=safe_name)
        if not audit.passed or audit.plugin_class_name is None:
            raise PluginAuditError(
                f"Plugin '{self.plugin_id}' failed AST re-audit: {audit.first_error}"
            )
        self.class_name = audit.plugin_class_name
        return source_txt, current_sha

    def _eff_timeout(self) -> float:
        return (
            float(self.timeout_seconds)
            if self.timeout_seconds is not None
            else float(get_settings().ml_plugin_timeout_seconds)
        )

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        source_txt, current_sha = self._load_and_verify_source()
        self._source_sha256 = current_sha

        x_arr = np.atleast_2d(np.asarray(X, dtype=float))
        y_arr = np.asarray(y, dtype=float).reshape(-1, 1)
        merged = np.hstack([x_arr, y_arr])
        table = {
            "columns": [*self.feature_names, "forward_return"],
            "data": merged.tolist(),
        }
        res = run_in_subprocess_sandbox(
            code=source_txt,
            mode="fit",
            class_name=self.class_name,
            horizon=self.horizon,
            payload=table,
            timeout_seconds=self._eff_timeout(),
        )
        if res.timed_out:
            raise PluginExecutionTimeoutError(
                res.error or f"Plugin fit '{self.plugin_id}' timed out."
            )
        if not res.ok:
            raise PluginExecutionError(
                res.error or f"Plugin fit '{self.plugin_id}' failed."
            )
        self._fit_state = json.loads(json.dumps(res.output or {}))

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        source_txt, _sha = self._load_and_verify_source()
        arr = np.atleast_2d(np.asarray(X, dtype=float))
        table = {
            "columns": list(self.feature_names),
            "data": arr.tolist(),
        }
        res = run_in_subprocess_sandbox(
            code=source_txt,
            mode="predict",
            class_name=self.class_name,
            horizon=self.horizon,
            payload=table,
            fit_state=self._fit_state,
            timeout_seconds=self._eff_timeout(),
        )
        if res.timed_out:
            raise PluginExecutionTimeoutError(
                res.error or f"Plugin predict '{self.plugin_id}' timed out."
            )
        if not res.ok:
            raise PluginExecutionError(
                res.error or f"Plugin predict '{self.plugin_id}' failed."
            )
        vec = np.asarray([float(v) for v in (res.output or [])], dtype=float)
        if len(vec) != arr.shape[0]:
            raise PluginExecutionError(
                f"Plugin '{self.plugin_id}' returned {len(vec)} predictions "
                f"for {arr.shape[0]} rows."
            )
        return np.asarray(np.where(np.isfinite(vec), vec, 0.0), dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        return np.ones(max(1, len(self.feature_names)), dtype=float)

    def predict_latest(
        self,
        X_last: np.ndarray,
        *,
        as_of: datetime,
        horizon: int | None = None,
    ) -> dict[str, Any]:
        res = super().predict_latest(X_last, as_of=as_of, horizon=horizon)
        res["plugin_id"] = self.plugin_id
        return res

    def _save_model_payload(self, directory: Path) -> str:
        safe_id = sanitize_path_component(self.plugin_id, field_name="plugin_id")
        safe_plugin_filename = sanitize_path_component(
            self.plugin_path.name, field_name="plugin_path"
        )
        fname = f"custom_{safe_id}_{self.model_version}.json"
        payload = {
            "serialization_format": self.serialization_format,
            "plugin_id": self.plugin_id,
            "plugin_path": safe_plugin_filename,
            "class_name": self.class_name,
            "metadata": self.plugin_meta.model_dump(mode="json"),
            "fit_state": self._fit_state,
            "source_sha256": self._source_sha256,
        }
        return save_json_payload(directory, fname, payload, indent=2, ensure_ascii=False)

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        data = load_json_payload(directory, primary_filename)
        self.plugin_id = sanitize_path_component(str(data["plugin_id"]), field_name="plugin_id")
        raw_plugin_path = str(data.get("plugin_path") or "").strip()
        if (
            not raw_plugin_path
            or "/" in raw_plugin_path
            or "\\" in raw_plugin_path
            or ":" in raw_plugin_path
            or ".." in raw_plugin_path
            or Path(raw_plugin_path).is_absolute()
        ):
            raise PluginAuditError(
                "Serialized plugin_path must be a relative filename inside custom models dir."
            )
        safe_name = sanitize_path_component(raw_plugin_path, field_name="plugin_path")
        eff_dir = self._effective_custom_dir()
        resolved_path = resolve_safe_path(eff_dir, safe_name, allow_symlinks=False)
        expected_sha = str(data.get("source_sha256") or "").strip().lower()
        if not expected_sha:
            raise PluginAuditError(
                f"Serialized plugin '{self.plugin_id}' is missing required source_sha256."
            )
        self.plugin_path = resolved_path
        self.class_name = str(data["class_name"])
        self.plugin_meta = PluginMetadata.model_validate(data["metadata"])
        self._fit_state = dict(data.get("fit_state", {}))
        self._source_sha256 = expected_sha
        self._load_and_verify_source()


def resolve_custom_predictor(
    family_or_id: str,
    *,
    custom_dir: Path,
    horizon: int = 5,
    model_version: str = APP_VERSION,
    timeout_seconds: float | None = None,
    trust_map: dict[str, dict[str, Any]] | None = None,
) -> QuantPredictorAdapter:
    """Resolve `custom:<plugin_id>` into a zero-trust sandboxed Python SDK or ONNX adapter."""
    raw = str(family_or_id).strip()
    pid = raw[7:] if raw.lower().startswith("custom:") else raw
    clean_pid = sanitize_path_component(pid, field_name="plugin_id")

    scan = scan_custom_plugins(custom_dir, timeout_seconds=timeout_seconds)
    match = next((p for p in scan["plugins"] if p["plugin_id"] == clean_pid), None)
    if match is None:
        raise ValueError(
            f"Custom plugin '{clean_pid}' not found inside '{custom_dir}'."
        )
    if match["audit_status"] != "verified":
        raise ValueError(
            f"Custom plugin '{clean_pid}' is unavailable ({match['audit_status']}): "
            f"{match.get('rejection_reason')}"
        )

    if match["plugin_type"] == "onnx_runtime":
        pkg_dir = Path(str(match["file_path"])).parent
        return ONNXSequencePredictor(
            package_dir=pkg_dir,
            allowed_root=custom_dir,
            horizon=horizon,
            model_version=model_version,
        )

    py_path = resolve_safe_path(
        custom_dir, Path(str(match["file_path"])).name, allow_symlinks=False
    )
    raw_bytes = py_path.read_bytes()
    eff_trust = trust_map if trust_map is not None else _load_trust_map_sync()
    allowed, _t_status, _sha, err_code = verify_plugin_bytes_for_execution(
        clean_pid, raw_bytes, eff_trust
    )
    if not allowed:
        raise PluginAuditError(
            f"Custom plugin '{clean_pid}' execution blocked ({err_code}). "
            "Trust the plugin SHA-256 before loading or training."
        )
    source_txt = raw_bytes.decode("utf-8-sig")
    audit = PluginASTAuditor().audit_source(source_txt, filename=py_path.name)
    if not audit.passed or audit.plugin_class_name is None:
        raise PluginAuditError(
            f"Custom plugin '{clean_pid}' failed AST audit: {audit.first_error}"
        )
    meta = _extract_plugin_metadata_from_ast(
        source_txt,
        class_name=audit.plugin_class_name,
        fallback_id=clean_pid,
    )
    return CustomPythonPluginAdapter(
        plugin_id=meta.plugin_id,
        plugin_path=py_path,
        class_name=audit.plugin_class_name,
        meta=meta,
        timeout_seconds=timeout_seconds,
        horizon=horizon,
        model_version=model_version,
        custom_dir=custom_dir,
        trust_map=trust_map,
    )


def compute_plugin_payload_digest(raw_payload: bytes) -> str:
    return hashlib.sha256(raw_payload).hexdigest()

__all__ = [
    "PluginASTAuditor",
    "PluginAuditError",
    "PluginExecutionError",
    "PluginExecutionTimeoutError",
    "CustomPredictorPlugin",
    "CustomPythonPluginAdapter",
    "PluginMetadata",
    "PluginPrediction",
    "ensure_example_template",
    "resolve_custom_predictor",
    "scan_custom_plugins",
]
