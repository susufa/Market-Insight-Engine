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

import ast
import hashlib
import importlib.util
import json
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

import numpy as np
import polars as pl
from pydantic import BaseModel, Field, field_validator

from config import get_settings
from core.security import resolve_safe_path, sanitize_path_component
from core.version import APP_VERSION
from models.artifact_security import atomic_write_text, compute_sha256_file, safe_read_bytes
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

_FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "shutil",
        "ctypes",
        "winreg",
        "socket",
        "importlib",
        "pty",
        "fcntl",
        "resource",
        "multiprocessing",
        "urllib",
        "http",
        "requests",
        "httpx",
        "pickle",
        "marshal",
        "shelve",
        "dill",
        "cloudpickle",
        "builtins",
    }
)

_FORBIDDEN_BUILTIN_CALLS: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "breakpoint",
    }
)

_FORBIDDEN_DANGEROUS_ATTRS: frozenset[str] = frozenset(
    {
        "system",
        "popen",
        "remove",
        "unlink",
        "rmdir",
        "removedirs",
        "rmtree",
        "execv",
        "execl",
        "execve",
        "spawnl",
        "spawnv",
        "load_library",
        "cdll",
        "windll",
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__code__",
        "__closure__",
        "__import__",
        "__loader__",
    }
)


class PluginAuditError(ValueError):
    """Raised when a custom Python plugin fails static AST security or contract audit."""


class PluginExecutionTimeoutError(TimeoutError):
    """Raised when custom plugin loading, fitting, or inference exceeds configured timeout."""


class PluginExecutionError(RuntimeError):
    """Raised when a verified custom plugin raises an unhandled exception at runtime."""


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


@dataclass(frozen=True)
class ASTViolation:
    line: int
    symbol: str
    reason: str


@dataclass(frozen=True)
class ASTAuditResult:
    passed: bool
    plugin_class_name: str | None
    violations: list[ASTViolation]

    @property
    def first_error(self) -> str | None:
        if not self.violations:
            return None
        v = self.violations[0]
        return f"{v.reason} (line {v.line})" if v.line > 0 else v.reason


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


class PluginASTAuditor:
    """Strict AST static security & signature validator for custom Python plugins."""

    def audit_source(self, source: str, *, filename: str = "<plugin>") -> ASTAuditResult:
        try:
            tree = ast.parse(source, filename=filename)
        except SyntaxError as exc:
            return ASTAuditResult(
                passed=False,
                plugin_class_name=None,
                violations=[
                    ASTViolation(
                        line=int(exc.lineno or 1),
                        symbol="SyntaxError",
                        reason=f"Syntax error in plugin source: {exc.msg}",
                    )
                ],
            )

        violations: list[ASTViolation] = []
        imported_aliases: dict[str, str] = {}

        # First collect explicit dangerous calls & attributes (ordered cleanly by line)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_BUILTIN_CALLS:
                    violations.append(
                        ASTViolation(
                            line=int(getattr(node, "lineno", 1)),
                            symbol=node.func.id,
                            reason=f"Forbidden builtin call '{node.func.id}' blocked by AST audit",
                        )
                    )
                elif isinstance(node.func, ast.Attribute):
                    full = _dotted_name(node.func)
                    attr = node.func.attr
                    if attr in _FORBIDDEN_DANGEROUS_ATTRS:
                        violations.append(
                            ASTViolation(
                                line=int(getattr(node, "lineno", 1)),
                                symbol=full or attr,
                                reason=(
                                    f"Forbidden call '{full or attr}' blocked by AST audit"
                                ),
                            )
                        )
                if (
                    isinstance(node.func, ast.Name)
                    and node.func.id == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)
                    and node.args[1].value in _FORBIDDEN_DANGEROUS_ATTRS
                ):
                    violations.append(
                        ASTViolation(
                            line=int(getattr(node, "lineno", 1)),
                            symbol=f"getattr:{node.args[1].value}",
                            reason=(
                                f"Forbidden dynamic getattr '{node.args[1].value}' blocked by AST"
                            ),
                        )
                    )
            elif isinstance(node, ast.Attribute) and node.attr in {
                "__subclasses__",
                "__globals__",
                "__builtins__",
                "__code__",
                "__closure__",
                "__import__",
                "__loader__",
            }:
                violations.append(
                    ASTViolation(
                        line=int(getattr(node, "lineno", 1)),
                        symbol=node.attr,
                        reason=f"Forbidden reflection attribute '{node.attr}' blocked by AST audit",
                    )
                )

        # Inspect imports
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".", 1)[0]
                    if alias.asname:
                        imported_aliases[alias.asname] = alias.name
                    if root_mod in _FORBIDDEN_MODULES:
                        violations.append(
                            ASTViolation(
                                line=int(getattr(node, "lineno", 1)),
                                symbol=alias.name,
                                reason=f"Forbidden import '{alias.name}' blocked by AST audit",
                            )
                        )
            elif isinstance(node, ast.ImportFrom):
                mod_name = str(node.module or "")
                root_mod = mod_name.split(".", 1)[0]
                if root_mod in _FORBIDDEN_MODULES:
                    for alias in node.names:
                        target_sym = f"{mod_name}.{alias.name}" if mod_name else alias.name
                        violations.append(
                            ASTViolation(
                                line=int(getattr(node, "lineno", 1)),
                                symbol=target_sym,
                                reason=f"Forbidden import '{target_sym}' blocked by AST audit",
                            )
                        )

        # Structural check: find non-empty subclass of CustomPredictorPlugin
        plugin_cls_name: str | None = None
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            inherits_plugin = any(
                (isinstance(base, ast.Name) and base.id == "CustomPredictorPlugin")
                or (isinstance(base, ast.Attribute) and base.attr == "CustomPredictorPlugin")
                for base in node.bases
            )
            if not inherits_plugin:
                continue

            methods: dict[str, ast.FunctionDef] = {
                item.name: item for item in node.body if isinstance(item, ast.FunctionDef)
            }
            missing = [m for m in ("metadata", "fit", "predict") if m not in methods]
            if missing:
                violations.append(
                    ASTViolation(
                        line=int(getattr(node, "lineno", 1)),
                        symbol=node.name,
                        reason=(
                            f"Class '{node.name}' missing required methods: {', '.join(missing)}"
                        ),
                    )
                )
                continue

            fit_args = len(methods["fit"].args.args)
            pred_args = len(methods["predict"].args.args)
            meta_args = len(methods["metadata"].args.args)
            if meta_args < 1 or fit_args < 3 or pred_args < 3:
                violations.append(
                    ASTViolation(
                        line=int(getattr(node, "lineno", 1)),
                        symbol=node.name,
                        reason=(
                            f"Class '{node.name}' has invalid method signatures; expected "
                            "metadata(self), fit(self, panel_df, horizon), "
                            "predict(self, panel_df, horizon)"
                        ),
                    )
                )
                continue

            plugin_cls_name = node.name
            break

        if plugin_cls_name is None and not violations:
            violations.append(
                ASTViolation(
                    line=1,
                    symbol="CustomPredictorPlugin",
                    reason=(
                        "Plugin must define a CustomPredictorPlugin subclass implementing "
                        "metadata(self), fit(self, panel_df, horizon), and "
                        "predict(self, panel_df, horizon)"
                    ),
                )
            )

        # Sort explicit call violations before module-level import violations when same cause
        violations.sort(
            key=lambda v: (
                0 if "Forbidden call" in v.reason or "builtin" in v.reason else 1,
                v.line,
            )
        )
        return ASTAuditResult(
            passed=len(violations) == 0 and plugin_cls_name is not None,
            plugin_class_name=plugin_cls_name,
            violations=violations,
        )

    def audit_file(self, py_path: Path) -> ASTAuditResult:
        source = py_path.read_text(encoding="utf-8-sig")
        return self.audit_source(source, filename=str(py_path))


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


def scan_custom_plugins(
    custom_dir: Path,
    *,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """
    Scan `custom_dir` (`data/models/custom/`) for Python SDK plugins (`*.py`) and
    ONNX packages (`<dir>/manifest.json`), performing AST static safety audit & integrity checks.
    """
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
                audit = auditor.audit_file(verified_py)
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
                            "sha256": compute_sha256_file(verified_py),
                        }
                    )
                    continue

                _, meta = _instantiate_python_plugin(
                    verified_py,
                    class_name=audit.plugin_class_name,
                    timeout_seconds=timeout_seconds,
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
                        "sha256": compute_sha256_file(verified_py),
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
    ) -> None:
        self.plugin_id = sanitize_path_component(plugin_id, field_name="plugin_id")
        self.plugin_path = plugin_path
        self.class_name = class_name
        self.plugin_meta = meta
        self.timeout_seconds = timeout_seconds
        self.model_family = f"custom:{self.plugin_id}"
        self.model_name = f"custom_{self.plugin_id}"
        super().__init__(horizon=horizon, model_version=model_version)
        self.effective_family = self.model_family
        self._plugin: CustomPredictorPlugin | None = None
        self._fit_state: dict[str, Any] = {}
        self._source_sha256: str = compute_sha256_file(plugin_path)

    def get_params(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "plugin_version": self.plugin_meta.version,
            "source_sha256": self._source_sha256[:16],
        }

    def _ensure_plugin(self) -> CustomPredictorPlugin:
        if self._plugin is None:
            audit = PluginASTAuditor().audit_file(self.plugin_path)
            if not audit.passed or audit.plugin_class_name is None:
                raise PluginAuditError(
                    f"Plugin '{self.plugin_id}' failed AST re-audit: {audit.first_error}"
                )
            inst, _ = _instantiate_python_plugin(
                self.plugin_path,
                class_name=audit.plugin_class_name,
                timeout_seconds=self.timeout_seconds,
            )
            if self._fit_state:
                inst.load_state(self._fit_state)
            self._plugin = inst
        return self._plugin

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        self.feature_names = list(feature_names)
        plugin = self._ensure_plugin()
        train_df = pl.DataFrame(
            np.atleast_2d(np.asarray(X, dtype=float)),
            schema=self.feature_names,
        ).with_columns(pl.Series("forward_return", np.asarray(y, dtype=float)))

        def _do_fit() -> dict[str, Any]:
            res = plugin.fit(train_df, self.horizon)
            if res is None:
                return dict(getattr(plugin, "state_", {}) or {})
            return dict(res)

        raw_state = run_plugin_with_timeout(
            _do_fit, timeout_seconds=self.timeout_seconds, op_name=f"fit:{self.plugin_id}"
        )
        # Validate pure JSON compatibility cleanly (zero pickle)
        self._fit_state = json.loads(json.dumps(raw_state))
        plugin.load_state(self._fit_state)

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        plugin = self._ensure_plugin()
        arr = np.atleast_2d(np.asarray(X, dtype=float))
        pred_df = pl.DataFrame(arr, schema=self.feature_names)
        n_rows = arr.shape[0]

        def _do_pred() -> np.ndarray:
            res = plugin.predict(pred_df, self.horizon)
            vec = _extract_predictions_array(res, n_rows)
            if vec is not None:
                return vec
            # Scalar-only plugin fallback: evaluate strict causal prefix rows `0..i`
            out = np.zeros(n_rows, dtype=float)
            for row_i in range(n_rows):
                sub = pred_df.slice(0, row_i + 1)
                sub_res = plugin.predict(sub, self.horizon)
                sub_vec = _extract_predictions_array(sub_res, 1)
                out[row_i] = float(sub_vec[0]) if sub_vec is not None else 0.0
            return out

        return run_plugin_with_timeout(
            _do_pred, timeout_seconds=self.timeout_seconds, op_name=f"predict:{self.plugin_id}"
        )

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
        fname = f"custom_{safe_id}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))
        payload = {
            "serialization_format": self.serialization_format,
            "plugin_id": self.plugin_id,
            "plugin_path": str(self.plugin_path),
            "class_name": self.class_name,
            "metadata": self.plugin_meta.model_dump(mode="json"),
            "fit_state": self._fit_state,
            "source_sha256": self._source_sha256,
        }
        atomic_write_text(
            target,
            json.dumps(payload, indent=2, ensure_ascii=False),
            allowed_root=directory,
        )
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        data = json.loads(safe_read_bytes(target, allowed_root=directory).decode("utf-8"))
        self.plugin_id = str(data["plugin_id"])
        self.plugin_path = Path(str(data["plugin_path"]))
        self.class_name = str(data["class_name"])
        self.plugin_meta = PluginMetadata.model_validate(data["metadata"])
        self._fit_state = dict(data.get("fit_state", {}))
        self._source_sha256 = str(data.get("source_sha256", ""))
        self._plugin = None
        self._ensure_plugin()


def resolve_custom_predictor(
    family_or_id: str,
    *,
    custom_dir: Path,
    horizon: int = 5,
    model_version: str = APP_VERSION,
    timeout_seconds: float | None = None,
) -> QuantPredictorAdapter:
    """Resolve `custom:<plugin_id>` cleanly into an audited Python SDK or ONNX adapter."""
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

    py_path = Path(str(match["file_path"]))
    audit = PluginASTAuditor().audit_file(py_path)
    if not audit.passed or audit.plugin_class_name is None:
        raise PluginAuditError(
            f"Custom plugin '{clean_pid}' failed AST audit: {audit.first_error}"
        )
    _, meta = _instantiate_python_plugin(
        py_path,
        class_name=audit.plugin_class_name,
        timeout_seconds=timeout_seconds,
    )
    return CustomPythonPluginAdapter(
        plugin_id=meta.plugin_id,
        plugin_path=py_path,
        class_name=audit.plugin_class_name,
        meta=meta,
        timeout_seconds=timeout_seconds,
        horizon=horizon,
        model_version=model_version,
    )


def compute_plugin_payload_digest(raw_payload: bytes) -> str:
    return hashlib.sha256(raw_payload).hexdigest()
