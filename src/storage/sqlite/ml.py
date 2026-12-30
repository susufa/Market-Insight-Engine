"""Domain repository mixin `SQLiteMLMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.security import validate_symbol
from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLiteMLMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    async def upsert_model_registry(
        self,
        *,
        model_id: str,
        model_name: str,
        model_version: str,
        horizon: int,
        artifact_path: str,
        symbol: str | None = None,
        timeframe: str = "1d",
        model_family: str = "ridge",
        feature_schema_version: str = "0.6.5.v1",
        sha256: str = "",
        file_size_bytes: int = 0,
        is_default: bool = False,
        metrics_json: dict[str, Any] | str | None = None,
        status: str = "ready",
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Insert or update a `model_registry` entry safely."""
        clean_id = str(model_id).strip()
        clean_name = str(model_name).strip()
        clean_ver = str(model_version).strip()
        clean_path = str(artifact_path).strip()
        if not clean_id or not clean_name or not clean_ver or not clean_path:
            raise ValueError(
                "model_registry requires model_id, model_name, model_version, and artifact_path."
            )
        clean_symbol = validate_symbol(symbol) if symbol else None
        clean_family = str(model_family or "ridge").strip().lower()
        clean_schema_ver = str(feature_schema_version or "0.6.5.v1").strip()
        clean_sha = str(sha256 or "").strip().lower()
        clean_size = max(0, int(file_size_bytes or 0))
        default_flag = 1 if is_default else 0
        now_str = datetime.now(UTC).isoformat()
        created = created_at or now_str
        updated = updated_at or now_str
        if isinstance(metrics_json, dict):
            metrics_str: str | None = json.dumps(metrics_json, ensure_ascii=False)
        else:
            metrics_str = metrics_json

        sql = """
        INSERT INTO model_registry (
            model_id, symbol, model_name, model_version, horizon,
            timeframe, artifact_path, model_family, feature_schema_version,
            sha256, file_size_bytes, is_default, metrics_json, status,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(model_id) DO UPDATE SET
            symbol = excluded.symbol,
            model_name = excluded.model_name,
            model_version = excluded.model_version,
            horizon = excluded.horizon,
            timeframe = excluded.timeframe,
            artifact_path = excluded.artifact_path,
            model_family = excluded.model_family,
            feature_schema_version = excluded.feature_schema_version,
            sha256 = excluded.sha256,
            file_size_bytes = excluded.file_size_bytes,
            is_default = excluded.is_default,
            metrics_json = excluded.metrics_json,
            status = excluded.status,
            updated_at = excluded.updated_at;
        """
        async with self._write_section():
            if default_flag == 1:
                await self.conn.execute(
                    """
                    UPDATE model_registry
                    SET is_default = 0
                    WHERE COALESCE(symbol, '') = COALESCE(?, '')
                      AND horizon = ?
                      AND model_id != ?;
                    """,
                    (clean_symbol, int(horizon), clean_id),
                )
            await self.conn.execute(
                sql,
                (
                    clean_id,
                    clean_symbol,
                    clean_name,
                    clean_ver,
                    int(horizon),
                    str(timeframe or "1d"),
                    clean_path,
                    clean_family,
                    clean_schema_ver,
                    clean_sha,
                    clean_size,
                    default_flag,
                    metrics_str,
                    str(status or "ready"),
                    created,
                    updated,
                ),
            )

        parsed_out: Any = metrics_str
        if isinstance(metrics_str, str):
            with contextlib.suppress(Exception):
                parsed_out = json.loads(metrics_str)
        return {
            "model_id": clean_id,
            "symbol": clean_symbol,
            "model_name": clean_name,
            "model_version": clean_ver,
            "horizon": int(horizon),
            "timeframe": str(timeframe or "1d"),
            "artifact_path": clean_path,
            "model_family": clean_family,
            "feature_schema_version": clean_schema_ver,
            "sha256": clean_sha,
            "file_size_bytes": clean_size,
            "is_default": bool(default_flag),
            "metrics_json": parsed_out,
            "status": str(status or "ready"),
            "created_at": created,
            "updated_at": updated,
        }

    def _row_to_model_registry_dict(self, row: Any) -> dict[str, Any]:
        raw_metrics = row[12]
        parsed_metrics: Any = raw_metrics
        if isinstance(raw_metrics, str):
            with contextlib.suppress(Exception):
                parsed_metrics = json.loads(raw_metrics)
        return {
            "model_id": str(row[0]),
            "symbol": str(row[1]) if row[1] is not None else None,
            "model_name": str(row[2]),
            "model_version": str(row[3]),
            "horizon": int(row[4]),
            "timeframe": str(row[5] or "1d"),
            "artifact_path": str(row[6]),
            "model_family": str(row[7] or "ridge"),
            "feature_schema_version": str(row[8] or "0.6.5.v1"),
            "sha256": str(row[9] or ""),
            "file_size_bytes": int(row[10] or 0),
            "is_default": bool(int(row[11] or 0)),
            "metrics_json": parsed_metrics,
            "status": str(row[13] or "ready"),
            "created_at": str(row[14]),
            "updated_at": str(row[15]),
        }

    async def list_model_registry(
        self,
        *,
        symbol: str | None = None,
        model_name: str | None = None,
        model_family: str | None = None,
        horizon: int | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List registered models from `model_registry` filtered optionally."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(validate_symbol(symbol))
        if model_name is not None:
            clauses.append("model_name = ?")
            params.append(model_name.strip())
        if model_family is not None:
            clauses.append("model_family = ?")
            params.append(model_family.strip().lower())
        if horizon is not None:
            clauses.append("horizon = ?")
            params.append(int(horizon))
        if status is not None:
            clauses.append("status = ?")
            params.append(status.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(1000, int(limit)))
        params.append(safe_limit)
        sql = f"""
        SELECT model_id, symbol, model_name, model_version, horizon,
               timeframe, artifact_path, model_family, feature_schema_version,
               sha256, file_size_bytes, is_default, metrics_json, status,
               created_at, updated_at
        FROM model_registry
        {where_sql}
        ORDER BY is_default DESC, updated_at DESC, model_id ASC
        LIMIT ?;
        """
        rows = await self._fetch_all(sql, tuple(params))
        return [self._row_to_model_registry_dict(row) for row in rows]

    async def get_model_registry_entry(self, model_id: str) -> dict[str, Any] | None:
        """Fetch a single `model_registry` row by `model_id`."""
        clean_id = str(model_id or "").strip()
        if not clean_id:
            return None
        sql = """
        SELECT model_id, symbol, model_name, model_version, horizon,
               timeframe, artifact_path, model_family, feature_schema_version,
               sha256, file_size_bytes, is_default, metrics_json, status,
               created_at, updated_at
        FROM model_registry
        WHERE model_id = ?
        LIMIT 1;
        """
        row = await self._fetch_one(sql, (clean_id,))
        return self._row_to_model_registry_dict(row) if row else None

    async def get_default_model_registry(
        self,
        *,
        symbol: str,
        horizon: int,
        model_family: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the active default registered model for `(symbol, horizon)`."""
        clean_sym = validate_symbol(symbol)
        clauses = ["symbol = ?", "horizon = ?", "status = 'ready'", "is_default = 1"]
        params: list[Any] = [clean_sym, int(horizon)]
        if model_family is not None:
            clauses.append("model_family = ?")
            params.append(model_family.strip().lower())
        sql = f"""
        SELECT model_id, symbol, model_name, model_version, horizon,
               timeframe, artifact_path, model_family, feature_schema_version,
               sha256, file_size_bytes, is_default, metrics_json, status,
               created_at, updated_at
        FROM model_registry
        WHERE {' AND '.join(clauses)}
        ORDER BY updated_at DESC
        LIMIT 1;
        """
        row = await self._fetch_one(sql, tuple(params))
        return self._row_to_model_registry_dict(row) if row else None

    async def set_default_model_registry(self, model_id: str) -> dict[str, Any] | None:
        """Promote `model_id` as default for its `(symbol, horizon)` scope."""
        entry = await self.get_model_registry_entry(model_id)
        if entry is None:
            return None
        now_str = datetime.now(UTC).isoformat()
        async with self._write_section():
            await self.conn.execute(
                """
                UPDATE model_registry
                SET is_default = 0
                WHERE COALESCE(symbol, '') = COALESCE(?, '')
                  AND horizon = ?;
                """,
                (entry["symbol"], int(entry["horizon"])),
            )
            await self.conn.execute(
                """
                UPDATE model_registry
                SET is_default = 1, updated_at = ?
                WHERE model_id = ?;
                """,
                (now_str, entry["model_id"]),
            )
        return await self.get_model_registry_entry(entry["model_id"])

    async def delete_model_registry(self, model_id: str) -> bool:
        """Delete a model row from `model_registry` and return whether a row was removed."""
        clean_id = str(model_id or "").strip()
        if not clean_id:
            return False
        async with self._write_section(), self.conn.execute(
            "DELETE FROM model_registry WHERE model_id = ?;", (clean_id,)
        ) as cur:
            removed = int(cur.rowcount or 0) > 0
        return removed

    async def count_model_registry(self) -> int:
        """Return total count of rows in `model_registry`."""
        row = await self._fetch_one("SELECT COUNT(*) FROM model_registry;")
        return int(row[0]) if row else 0

    async def upsert_ml_training_task(
        self,
        *,
        task_id: str,
        symbol: str,
        horizons: list[int],
        model_family: str,
        status: str,
        stage: str,
        progress_pct: int,
        stage_timings: dict[str, float] | None = None,
        set_as_default: bool = True,
        results: dict[str, Any] | list[Any] | None = None,
        error: str | None = None,
        created_at: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
        batch_id: str | None = None,
        batch_index: int = 0,
        batch_total: int = 0,
    ) -> dict[str, Any]:
        """Persist or update durable ML training task status in SQLite."""
        clean_id = str(task_id).strip()
        clean_sym = validate_symbol(symbol)
        now_str = datetime.now(UTC).isoformat()
        created = created_at or now_str
        sql = """
        INSERT INTO ml_training_tasks (
            task_id, task_type, symbol, horizons_json, model_family,
            status, stage, progress_pct, stage_timings_json,
            set_as_default, results_json, error,
            created_at, started_at, finished_at, updated_at,
            batch_id, batch_index, batch_total
        ) VALUES (?, 'training', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id) DO UPDATE SET
            status = excluded.status,
            stage = excluded.stage,
            progress_pct = excluded.progress_pct,
            stage_timings_json = excluded.stage_timings_json,
            results_json = excluded.results_json,
            error = excluded.error,
            started_at = COALESCE(excluded.started_at, ml_training_tasks.started_at),
            finished_at = excluded.finished_at,
            updated_at = excluded.updated_at,
            batch_id = COALESCE(excluded.batch_id, ml_training_tasks.batch_id),
            batch_index = CASE
                WHEN excluded.batch_id IS NULL AND excluded.batch_index = 0
                THEN ml_training_tasks.batch_index
                ELSE excluded.batch_index
            END,
            batch_total = CASE
                WHEN excluded.batch_id IS NULL AND excluded.batch_total = 0
                THEN ml_training_tasks.batch_total
                ELSE excluded.batch_total
            END;
        """
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    clean_id,
                    clean_sym,
                    json.dumps([int(h) for h in horizons]),
                    str(model_family or "lgbm").strip().lower(),
                    str(status),
                    str(stage),
                    max(0, min(100, int(progress_pct))),
                    json.dumps(stage_timings or {}),
                    1 if set_as_default else 0,
                    json.dumps(results, ensure_ascii=False) if results is not None else None,
                    error,
                    created,
                    started_at,
                    finished_at,
                    now_str,
                    batch_id,
                    max(0, int(batch_index)),
                    max(0, int(batch_total)),
                ),
            )
        return (await self.get_ml_training_task(clean_id)) or {"task_id": clean_id}

    def _row_to_ml_task_dict(self, row: Any) -> dict[str, Any]:
        horizons: list[int] = []
        with contextlib.suppress(Exception):
            horizons = [int(h) for h in json.loads(str(row[3] or "[]"))]
        timings: dict[str, float] = {}
        with contextlib.suppress(Exception):
            timings = {str(k): float(v) for k, v in json.loads(str(row[8] or "{}")).items()}
        results: Any = None
        if row[10] is not None:
            with contextlib.suppress(Exception):
                results = json.loads(str(row[10]))
        return {
            "task_id": str(row[0]),
            "task_type": str(row[1] or "training"),
            "symbol": str(row[2]),
            "horizons": horizons,
            "model_family": str(row[4] or "lgbm"),
            "status": str(row[5]),
            "stage": str(row[6]),
            "progress_pct": int(row[7] or 0),
            "stage_timings": timings,
            "set_as_default": bool(int(row[9] or 0)),
            "results": results,
            "error": str(row[11]) if row[11] is not None else None,
            "created_at": str(row[12]),
            "started_at": str(row[13]) if row[13] is not None else None,
            "finished_at": str(row[14]) if row[14] is not None else None,
            "updated_at": str(row[15]),
            "batch_id": str(row[16]) if len(row) > 16 and row[16] is not None else None,
            "batch_index": int(row[17] or 0) if len(row) > 17 else 0,
            "batch_total": int(row[18] or 0) if len(row) > 18 else 0,
        }

    async def get_ml_training_task(self, task_id: str) -> dict[str, Any] | None:
        clean_id = str(task_id or "").strip()
        if not clean_id:
            return None
        sql = """
        SELECT task_id, task_type, symbol, horizons_json, model_family,
               status, stage, progress_pct, stage_timings_json,
               set_as_default, results_json, error,
               created_at, started_at, finished_at, updated_at,
               batch_id, batch_index, batch_total
        FROM ml_training_tasks
        WHERE task_id = ?
        LIMIT 1;
        """
        row = await self._fetch_one(sql, (clean_id,))
        return self._row_to_ml_task_dict(row) if row else None

    async def list_ml_training_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(200, int(limit)))
        sql = """
        SELECT task_id, task_type, symbol, horizons_json, model_family,
               status, stage, progress_pct, stage_timings_json,
               set_as_default, results_json, error,
               created_at, started_at, finished_at, updated_at,
               batch_id, batch_index, batch_total
        FROM ml_training_tasks
        ORDER BY created_at DESC, task_id DESC
        LIMIT ?;
        """
        rows = await self._fetch_all(sql, (safe_limit,))
        return [self._row_to_ml_task_dict(row) for row in rows]

    async def list_active_ml_training_tasks(self, limit: int = 100) -> list[dict[str, Any]]:
        """List active (queued/running/cancelling) ML training tasks independent of pagination."""
        safe_limit = max(1, min(500, int(limit)))
        sql = """
        SELECT task_id, task_type, symbol, horizons_json, model_family,
               status, stage, progress_pct, stage_timings_json,
               set_as_default, results_json, error,
               created_at, started_at, finished_at, updated_at,
               batch_id, batch_index, batch_total
        FROM ml_training_tasks
        WHERE LOWER(status) IN ('queued', 'running', 'cancelling')
        ORDER BY created_at DESC, task_id DESC
        LIMIT ?;
        """
        rows = await self._fetch_all(sql, (safe_limit,))
        return [self._row_to_ml_task_dict(row) for row in rows]

    async def count_active_ml_training_tasks(self) -> int:
        """Count all active ML training tasks in SQLite."""
        sql = """
        SELECT COUNT(*)
        FROM ml_training_tasks
        WHERE LOWER(status) IN ('queued', 'running', 'cancelling');
        """
        row = await self._fetch_one(sql, ())
        return int(row[0]) if row and row[0] is not None else 0

    async def upsert_ml_arena_run(self, arena_run: dict[str, Any]) -> dict[str, Any]:
        """Persist a completed Walk-Forward Arena leaderboard run into `ml_arena_runs`."""
        arena_id = str(arena_run["arena_id"]).strip()
        clean_sym = validate_symbol(str(arena_run["symbol"]))
        horizon = int(arena_run["horizon"])
        created = str(arena_run.get("created_at") or datetime.now(UTC).isoformat())
        payload_str = json.dumps(arena_run, ensure_ascii=False)
        sql = """
        INSERT INTO ml_arena_runs (
            arena_id, symbol, horizon, window_start, window_end,
            oos_sample_count, fold_count, oos_dates_hash,
            champion_model_id, champion_family, payload_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(arena_id) DO UPDATE SET
            champion_model_id = excluded.champion_model_id,
            champion_family = excluded.champion_family,
            payload_json = excluded.payload_json;
        """
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    arena_id,
                    clean_sym,
                    horizon,
                    str(arena_run["window_start"]),
                    str(arena_run["window_end"]),
                    int(arena_run["oos_sample_count"]),
                    int(arena_run["fold_count"]),
                    str(arena_run["oos_dates_hash"]),
                    arena_run.get("champion_model_id"),
                    arena_run.get("champion_family"),
                    payload_str,
                    created,
                ),
            )
        return arena_run

    async def get_latest_ml_arena_run(
        self,
        *,
        symbol: str,
        horizon: int | None = None,
    ) -> dict[str, Any] | None:
        """Fetch latest Walk-Forward Arena run for `(symbol, horizon?)`."""
        clean_sym = validate_symbol(symbol)
        clauses = ["symbol = ?"]
        params: list[Any] = [clean_sym]
        if horizon is not None:
            clauses.append("horizon = ?")
            params.append(int(horizon))
        sql = f"""
        SELECT payload_json
        FROM ml_arena_runs
        WHERE {' AND '.join(clauses)}
        ORDER BY created_at DESC, arena_id DESC
        LIMIT 1;
        """
        row = await self._fetch_one(sql, tuple(params))
        if not row or not row[0]:
            return None
        parsed: dict[str, Any] = json.loads(str(row[0]))
        return parsed

    async def upsert_prediction_task(self, task: dict[str, Any]) -> None:
        """Persist or update a prediction/training task record in `prediction_tasks`."""
        result_raw = task.get("result")
        if result_raw is not None:
            result_json: str | None = json.dumps(result_raw, ensure_ascii=False)
        else:
            raw_json = task.get("result_json")
            result_json = str(raw_json) if raw_json is not None else None

        sql = """
        INSERT INTO prediction_tasks (
            task_id, operation, symbol, model_name, horizon, status,
            cancel_requested, worker_active, created_at, started_at,
            finished_at, error, result_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id) DO UPDATE SET
            status = excluded.status,
            cancel_requested = excluded.cancel_requested,
            worker_active = excluded.worker_active,
            started_at = COALESCE(excluded.started_at, prediction_tasks.started_at),
            finished_at = excluded.finished_at,
            error = excluded.error,
            result_json = COALESCE(excluded.result_json, prediction_tasks.result_json);
        """
        params = (
            str(task["task_id"]),
            str(task.get("operation", "prediction_run")),
            str(task["symbol"]),
            str(task["model_name"]),
            int(task["horizon"]),
            str(task["status"]),
            1 if task.get("cancel_requested") else 0,
            1 if task.get("worker_active") else 0,
            str(task.get("created_at") or datetime.now(UTC).isoformat()),
            str(task["started_at"]) if task.get("started_at") else None,
            str(task["finished_at"]) if task.get("finished_at") else None,
            str(task["error"]) if task.get("error") is not None else None,
            result_json,
        )
        async with self._write_section():
            await self.conn.execute(sql, params)

    @staticmethod
    def _row_to_prediction_task(row: tuple[Any, ...]) -> dict[str, Any]:
        result_data: dict[str, Any] | None = None
        if row[12]:
            with contextlib.suppress(Exception):
                parsed = json.loads(str(row[12]))
                if isinstance(parsed, dict):
                    result_data = parsed
        return {
            "task_id": str(row[0]),
            "operation": str(row[1]),
            "symbol": str(row[2]),
            "model_name": str(row[3]),
            "horizon": int(row[4]),
            "status": str(row[5]),
            "cancel_requested": bool(row[6]),
            "worker_active": bool(row[7]),
            "created_at": str(row[8]),
            "started_at": str(row[9]) if row[9] else None,
            "finished_at": str(row[10]) if row[10] else None,
            "error": str(row[11]) if row[11] is not None else None,
            "result": result_data,
        }

    async def get_prediction_task(self, task_id: str) -> dict[str, Any] | None:
        """Fetch a persisted prediction task by `task_id`."""
        sql = """
        SELECT task_id, operation, symbol, model_name, horizon, status,
               cancel_requested, worker_active, created_at, started_at,
               finished_at, error, result_json
        FROM prediction_tasks
        WHERE task_id = ?;
        """
        row = await self._fetch_one(sql, (task_id,))
        if row is None:
            return None
        return self._row_to_prediction_task(tuple(row))

    async def list_prediction_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        """List persisted prediction tasks ordered newest first."""
        safe_limit = max(1, min(100, int(limit)))
        sql = """
        SELECT task_id, operation, symbol, model_name, horizon, status,
               cancel_requested, worker_active, created_at, started_at,
               finished_at, error, result_json
        FROM prediction_tasks
        ORDER BY created_at DESC
        LIMIT ?;
        """
        rows = await self._fetch_all(sql, (safe_limit,))
        return [self._row_to_prediction_task(tuple(r)) for r in rows]

    async def list_active_prediction_tasks(self, limit: int = 100) -> list[dict[str, Any]]:
        """List active prediction tasks independent of history pagination."""
        safe_limit = max(1, min(500, int(limit)))
        sql = """
        SELECT task_id, operation, symbol, model_name, horizon, status,
               cancel_requested, worker_active, created_at, started_at,
               finished_at, error, result_json
        FROM prediction_tasks
        WHERE LOWER(status) IN ('pending', 'running', 'cancel_requested') OR worker_active = 1
        ORDER BY created_at DESC
        LIMIT ?;
        """
        rows = await self._fetch_all(sql, (safe_limit,))
        return [self._row_to_prediction_task(tuple(r)) for r in rows]

    async def count_active_prediction_tasks(self) -> int:
        """Count all active prediction tasks in SQLite."""
        sql = """
        SELECT COUNT(*)
        FROM prediction_tasks
        WHERE LOWER(status) IN ('pending', 'running', 'cancel_requested') OR worker_active = 1;
        """
        row = await self._fetch_one(sql, ())
        return int(row[0]) if row and row[0] is not None else 0

    async def mark_interrupted_prediction_tasks(self) -> int:
        """Mark stale active tasks from prior server runs as interrupted on startup."""
        now_str = datetime.now(UTC).isoformat()
        sql = """
        UPDATE prediction_tasks
        SET status = 'interrupted',
            worker_active = 0,
            finished_at = COALESCE(finished_at, ?),
            error = COALESCE(error, 'Interrupted by server restart')
        WHERE LOWER(status) IN ('pending', 'running', 'cancel_requested');
        """
        async with self._write_section(), self.conn.execute(sql, (now_str,)) as cur:
            changed = int(cur.rowcount or 0)
        return changed
