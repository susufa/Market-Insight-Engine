"""
src/models/plugin_ast.py
~~~~~~~~~~~~~~~~~~~~~~~~
Static AST security auditor, metadata extractor, and plugin exception hierarchy
extracted from `models.plugin_sdk`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.security import sanitize_path_component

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
        "pathlib",
        "io",
        "asyncio",
        "_posixsubprocess",
        "posix",
        "nt",
        "_ctypes",
        "cffi",
        "sqlite3",
        "ssl",
        "aiohttp",
        "urllib3",
        "shlex",
        "gc",
        "inspect",
        "runpy",
        "code",
        "webbrowser",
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
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "type",
        "object",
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
        "__class__",
        "__bases__",
        "__mro__",
        "__dict__",
        "__getattribute__",
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__code__",
        "__closure__",
        "__import__",
        "__loader__",
        "gi_frame",
        "f_globals",
        "f_builtins",
        "tb_frame",
    }
)


class PluginAuditError(ValueError):
    """Raised when a custom Python plugin fails static AST security or contract audit."""


class PluginExecutionTimeoutError(TimeoutError):
    """Raised when custom plugin loading, fitting, or inference exceeds configured timeout."""


class PluginExecutionError(RuntimeError):
    """Raised when a verified custom plugin raises an unhandled exception at runtime."""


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

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".", 1)[0]
                    bound_name = alias.asname or root_mod
                    imported_aliases[bound_name] = alias.name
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
                for alias in node.names:
                    target_sym = f"{mod_name}.{alias.name}" if mod_name else alias.name
                    bound_name = alias.asname or alias.name
                    imported_aliases[bound_name] = target_sym
                    if root_mod in _FORBIDDEN_MODULES:
                        violations.append(
                            ASTViolation(
                                line=int(getattr(node, "lineno", 1)),
                                symbol=target_sym,
                                reason=f"Forbidden import '{target_sym}' blocked by AST audit",
                            )
                        )

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    resolved_sym = imported_aliases.get(node.func.id, node.func.id)
                    if node.func.id in _FORBIDDEN_BUILTIN_CALLS or (
                        resolved_sym.split(".", 1)[0] in _FORBIDDEN_MODULES
                    ):
                        violations.append(
                            ASTViolation(
                                line=int(getattr(node, "lineno", 1)),
                                symbol=resolved_sym,
                                reason=(
                                    f"Forbidden builtin call '{node.func.id}' blocked by AST audit"
                                    if node.func.id in _FORBIDDEN_BUILTIN_CALLS
                                    else f"Forbidden call '{resolved_sym}' blocked by AST audit"
                                ),
                            )
                        )
                    if node.func.id == "getattr":
                        if (
                            len(node.args) < 2
                            or not isinstance(node.args[1], ast.Constant)
                            or not isinstance(node.args[1].value, str)
                        ):
                            violations.append(
                                ASTViolation(
                                    line=int(getattr(node, "lineno", 1)),
                                    symbol="getattr:<dynamic>",
                                    reason=(
                                        "Forbidden dynamic non-constant getattr blocked by AST"
                                    ),
                                )
                            )
                        elif node.args[1].value in _FORBIDDEN_DANGEROUS_ATTRS:
                            violations.append(
                                ASTViolation(
                                    line=int(getattr(node, "lineno", 1)),
                                    symbol=f"getattr:{node.args[1].value}",
                                    reason=(
                                        f"Forbidden dynamic getattr '{node.args[1].value}' "
                                        "blocked by AST"
                                    ),
                                )
                            )
                elif isinstance(node.func, ast.Attribute):
                    full = _dotted_name(node.func)
                    root_sym = full.split(".", 1)[0]
                    if root_sym in imported_aliases:
                        full = (
                            f"{imported_aliases[root_sym]}.{full.split('.', 1)[1]}"
                            if "." in full
                            else imported_aliases[root_sym]
                        )
                    attr = node.func.attr
                    if attr in _FORBIDDEN_DANGEROUS_ATTRS or (
                        full.split(".", 1)[0] in _FORBIDDEN_MODULES
                    ):
                        violations.append(
                            ASTViolation(
                                line=int(getattr(node, "lineno", 1)),
                                symbol=full or attr,
                                reason=(
                                    f"Forbidden call '{full or attr}' blocked by AST audit"
                                ),
                            )
                        )
            elif isinstance(node, ast.Attribute) and (
                (node.attr in _FORBIDDEN_DANGEROUS_ATTRS and node.attr.startswith("__"))
                or node.attr in {"gi_frame", "f_globals", "f_builtins", "tb_frame"}
            ):
                violations.append(
                    ASTViolation(
                        line=int(getattr(node, "lineno", 1)),
                        symbol=node.attr,
                        reason=f"Forbidden reflection attribute '{node.attr}' blocked by AST audit",
                    )
                )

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


def _extract_plugin_metadata_from_ast(
    source: str,
    *,
    class_name: str,
    fallback_id: str,
    metadata_cls: type[Any],
) -> Any:
    """Statically extract `PluginMetadata(...)` literals from AST without executing code."""
    try:
        safe_stem = sanitize_path_component(fallback_id, field_name="plugin_id")
    except Exception:
        safe_stem = "custom_plugin"
    default_meta = metadata_cls(
        plugin_id=safe_stem,
        display_name=safe_stem,
        version="1.0.0",
        author="unknown",
    )
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return default_meta

    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != class_name:
            continue
        for item in node.body:
            if not isinstance(item, ast.FunctionDef) or item.name != "metadata":
                continue
            for sub in ast.walk(item):
                if (
                    isinstance(sub, ast.Return)
                    and isinstance(sub.value, ast.Call)
                    and (
                        (
                            isinstance(sub.value.func, ast.Name)
                            and sub.value.func.id == "PluginMetadata"
                        )
                        or (
                            isinstance(sub.value.func, ast.Attribute)
                            and sub.value.func.attr == "PluginMetadata"
                        )
                    )
                ):
                    extracted: dict[str, Any] = {}
                    for kw in sub.value.keywords:
                        if kw.arg is None:
                            continue
                        try:
                            extracted[kw.arg] = ast.literal_eval(kw.value)
                        except Exception:
                            continue
                    if extracted:
                        try:
                            return metadata_cls.model_validate(
                                {
                                    "plugin_id": extracted.get("plugin_id", safe_stem),
                                    "display_name": extracted.get("display_name", safe_stem),
                                    "version": extracted.get("version", "1.0.0"),
                                    "author": extracted.get("author", "unknown"),
                                    "supported_horizons": extracted.get(
                                        "supported_horizons", [1, 3, 5, 10, 20]
                                    ),
                                    "description": extracted.get("description", ""),
                                }
                            )
                        except Exception:
                            return default_meta
    return default_meta


__all__ = [
    "ASTAuditResult",
    "ASTViolation",
    "PluginASTAuditor",
    "PluginAuditError",
    "PluginExecutionError",
    "PluginExecutionTimeoutError",
    "_FORBIDDEN_BUILTIN_CALLS",
    "_FORBIDDEN_DANGEROUS_ATTRS",
    "_FORBIDDEN_MODULES",
    "_dotted_name",
    "_extract_plugin_metadata_from_ast",
]
