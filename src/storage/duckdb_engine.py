"""
storage/duckdb_engine.py
~~~~~~~~~~~~~~~~~~~~~~~~
High-performance analytical SQL query engine backed by embedded DuckDB.

Security guardrails (SEC-07):
- Enforces read-only analytical queries (`SELECT` / `WITH` only, single statement).
- Blocks DDL/DML/ATTACH/COPY/PRAGMA/CALL and remote/network file URIs.
- Verifies local parquet/csv scan paths remain strictly within the configured
  storage directory (`production_dir.parent`).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from core.exceptions import InvalidRequestError

logger = logging.getLogger(__name__)

_ALLOWED_START_RE = re.compile(r"^\s*(?:SELECT|WITH)\b", re.IGNORECASE)
_FORBIDDEN_KW_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|"
    r"COPY|ATTACH|DETACH|INSTALL|LOAD|PRAGMA|CALL|EXPORT|IMPORT|SET)\b",
    re.IGNORECASE,
)
_REMOTE_URI_RE = re.compile(r"(?:https?|ftp|s3|gs|az|abfs|hf|file)://", re.IGNORECASE)
_FORBIDDEN_FILE_FUNCS_RE = re.compile(
    r"\b(?:read_json|read_json_auto|read_json_objects|read_json_objects_auto|"
    r"read_ndjson|read_ndjson_auto|read_ndjson_objects|"
    r"read_text|read_blob|glob|sniff_csv|sqlite_attach|postgres_attach|mysql_attach)\s*\(",
    re.IGNORECASE,
)
_ALLOWED_FILE_FUNC_CALL_RE = re.compile(
    r"\b(?:read_parquet|read_csv|read_csv_auto|parquet_scan|csv_scan)\s*\(([^)]*)\)",
    re.IGNORECASE,
)
_DIRECT_FROM_FILE_RE = re.compile(r"\b(?:FROM|JOIN)\s+'([^']*)'", re.IGNORECASE)
_SINGLE_QUOTED_RE = re.compile(r"'([^']*)'")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _validate_local_path_arg(raw_arg: str, root_resolved: Path) -> None:
    """Validate that a local DuckDB path stays strictly inside `root_resolved` across OSes."""
    if not raw_arg or ".." in raw_arg or "\x00" in raw_arg:
        raise InvalidRequestError("Unsafe file pattern in DuckDB query.")
    if raw_arg.startswith(("\\\\", "//")):
        raise InvalidRequestError("UNC path is forbidden in DuckDB query.")

    # Strip glob wildcard suffix for containment check
    prefix = re.split(r"[*?\[\]]", raw_arg, maxsplit=1)[0].rstrip("/\\") or raw_arg

    # Cross-platform drive-letter / POSIX-root checks so POSIX cannot miss "C:/..."
    # and Windows cannot miss "/etc/passwd".
    has_win_drive = bool(_WIN_DRIVE_RE.match(prefix))
    is_posix_abs = prefix.startswith("/")
    root_has_drive = bool(root_resolved.drive)

    if has_win_drive and (os.name != "nt" or not root_has_drive):
        raise InvalidRequestError("Windows drive path outside allowed storage directory.")
    if is_posix_abs and (os.name == "nt" or root_has_drive):
        raise InvalidRequestError("POSIX absolute path outside allowed storage directory.")

    candidate = Path(prefix)
    resolved = (
        candidate.resolve()
        if candidate.is_absolute()
        else (root_resolved / candidate).resolve()
    )
    if not resolved.is_relative_to(root_resolved):
        raise InvalidRequestError(
            "DuckDB file read outside allowed storage directory is forbidden."
        )


def _validate_analytical_sql(sql: str, allowed_root: Path) -> None:
    if not isinstance(sql, str) or not sql.strip():
        raise InvalidRequestError("SQL query must not be empty.")

    # Reject multi-statement chaining cleanly (trailing semicolon optional only)
    stripped = sql.strip().rstrip(";").strip()
    if ";" in stripped:
        raise InvalidRequestError("Multiple SQL statements are forbidden.")

    if not _ALLOWED_START_RE.match(stripped):
        raise InvalidRequestError("Only read-only SELECT / WITH analytical queries are allowed.")

    if _FORBIDDEN_KW_RE.search(stripped):
        raise InvalidRequestError("Forbidden SQL operation in analytical query.")

    if _REMOTE_URI_RE.search(stripped):
        raise InvalidRequestError("Remote URIs are forbidden in local DuckDB queries.")

    if _FORBIDDEN_FILE_FUNCS_RE.search(stripped):
        raise InvalidRequestError("Forbidden file/system function in analytical query.")

    root_resolved = allowed_root.resolve()

    for direct_match in _DIRECT_FROM_FILE_RE.finditer(stripped):
        _validate_local_path_arg(direct_match.group(1), root_resolved)

    for func_match in _ALLOWED_FILE_FUNC_CALL_RE.finditer(stripped):
        arg_expr = func_match.group(1)
        literals = _SINGLE_QUOTED_RE.findall(arg_expr)
        if not literals:
            raise InvalidRequestError("Dynamic or unquoted file path is forbidden in DuckDB query.")
        for raw_arg in literals:
            _validate_local_path_arg(raw_arg, root_resolved)


class DuckDBEngine:
    """Embedded analytical OLAP query engine over Parquet data."""

    def __init__(self, production_dir: Path) -> None:
        self.production_dir = production_dir
        self._con: duckdb.DuckDBPyConnection | None = None
        self._query_lock = threading.Lock()

    def connect(self) -> None:
        """Initialize in-memory DuckDB connection with strict filesystem & extension sandboxing."""
        self._con = duckdb.connect(database=":memory:")
        self._con.execute("PRAGMA threads=4;")
        self._con.execute("SET autoinstall_known_extensions = false;")
        self._con.execute("SET autoload_known_extensions = false;")
        self._con.execute("SET allow_community_extensions = false;")
        allowed_dir = str(self.production_dir.parent.resolve()).replace("'", "''")
        self._con.execute(f"SET allowed_directories = ['{allowed_dir}'];")
        self._con.execute("SET enable_external_access = false;")
        self._con.execute("SET lock_configuration = true;")

    def close(self) -> None:
        """Close DuckDB connection."""
        if self._con:
            self._con.close()
            self._con = None

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            raise RuntimeError("DuckDB connection is not open. Call connect() first.")
        return self._con

    async def query(self, sql: str, params: dict[str, Any] | None = None) -> pl.DataFrame:
        """
        Execute a validated read-only analytical SQL query against local data.
        Runs in a background thread to prevent blocking asyncio loop.
        """
        _validate_analytical_sql(sql, allowed_root=self.production_dir.parent)

        def _exec() -> pl.DataFrame:
            with self._query_lock:
                con = self.connection
                if params:
                    if "?" in sql and "$" not in sql:
                        rel = con.sql(sql, params=list(params.values()))
                    else:
                        rel = con.sql(sql, params=params)
                else:
                    rel = con.sql(sql)
                if rel is None:
                    return pl.DataFrame()
                df = rel.pl()
                if isinstance(df, pl.DataFrame):
                    return df
                return pl.DataFrame()

        return await asyncio.to_thread(_exec)
