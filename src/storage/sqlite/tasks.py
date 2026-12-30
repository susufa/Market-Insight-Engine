"""Domain repository mixin `SQLiteTasksMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from storage.read_cache import (
    CACHE_PREFIX_TASKS,
)
from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLiteTasksMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    async def create_acquisition_task(
        self,
        task_id: str,
        symbols: list[str],
        timeframe: str,
        start_date: str,
        end_date: str,
        params: dict[str, Any] | None = None,
        task_type: str = "acquisition",
        compute_device: str = "auto",
    ) -> None:
        """Create a new acquisition master task, symbol items, and checkpoints."""
        now_str = datetime.now(UTC).isoformat()
        clean_symbols = [sym.upper().strip() for sym in symbols if sym.strip()]
        sql_task = """
        INSERT INTO acquisition_tasks (
            task_id, status, symbols_json, timeframe, start_date, end_date,
            total_symbols, completed_symbols, failed_symbols, created_at,
            last_heartbeat_at, params_json, task_type, compute_device
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?);
        """
        params_json = json.dumps(params or {})
        async with self._write_section():
            await self.conn.execute(
                sql_task,
                (
                    task_id,
                    "PENDING",
                    json.dumps(clean_symbols),
                    timeframe,
                    start_date,
                    end_date,
                    len(clean_symbols),
                    now_str,
                    now_str,
                    params_json,
                    task_type,
                    compute_device,
                ),
            )

            if clean_symbols:
                sql_item = """
                INSERT INTO acquisition_task_items (
                    task_id, symbol, status
                ) VALUES (?, ?, 'PENDING');
                """
                await self.conn.executemany(
                    sql_item,
                    [(task_id, sym) for sym in clean_symbols],
                )
                sql_chk = """
                INSERT OR REPLACE INTO acquisition_checkpoints (
                    task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
                ) VALUES (?, ?, 'pending', 0, NULL, 0, ?);
                """
                await self.conn.executemany(
                    sql_chk,
                    [(task_id, sym, now_str) for sym in clean_symbols],
                )
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)

    def _row_to_task_dict(self, row: tuple[Any, ...]) -> dict[str, Any]:
        """Convert an acquisition_tasks SELECT row to an API/domain dictionary."""
        return {
            "task_id": row[0],
            "status": row[1],
            "symbols": json.loads(row[2]),
            "timeframe": row[3],
            "start_date": row[4],
            "end_date": row[5],
            "total_symbols": row[6],
            "completed_symbols": row[7],
            "failed_symbols": row[8],
            "created_at": row[9],
            "started_at": row[10],
            "finished_at": row[11],
            "last_heartbeat_at": row[12],
            "error_message": row[13],
            "params": json.loads(row[14]) if row[14] else {},
            "task_type": row[15] or "acquisition",
            "compute_device": row[16] or "auto",
            "skipped_symbols": int(row[17] or 0) if len(row) > 17 else 0,
        }

    async def get_acquisition_task(self, task_id: str) -> dict[str, Any] | None:
        """Query acquisition master task details using materialized skip counts."""
        sql = """
        SELECT t.task_id, t.status, t.symbols_json, t.timeframe, t.start_date, t.end_date,
               t.total_symbols, t.completed_symbols, t.failed_symbols, t.created_at,
               t.started_at, t.finished_at, t.last_heartbeat_at, t.error_message, t.params_json,
               t.task_type, t.compute_device, t.skipped_symbols
        FROM acquisition_tasks t
        WHERE t.task_id = ?;
        """
        row = await self._fetch_one(sql, (task_id,))
        if not row:
            return None
        return self._row_to_task_dict(tuple(row))

    async def list_acquisition_tasks(
        self,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List acquisition master tasks with optional status filter."""
        args: tuple[Any, ...]
        if status:
            sql = """
            SELECT t.task_id, t.status, t.symbols_json, t.timeframe, t.start_date, t.end_date,
                   t.total_symbols, t.completed_symbols, t.failed_symbols, t.created_at,
                   t.started_at, t.finished_at, t.last_heartbeat_at, t.error_message, t.params_json,
                   t.task_type, t.compute_device, t.skipped_symbols
            FROM acquisition_tasks t
            WHERE t.status = ?
            ORDER BY t.created_at DESC
            LIMIT ? OFFSET ?;
            """
            args = (status.upper(), limit, offset)
        else:
            sql = """
            SELECT t.task_id, t.status, t.symbols_json, t.timeframe, t.start_date, t.end_date,
                   t.total_symbols, t.completed_symbols, t.failed_symbols, t.created_at,
                   t.started_at, t.finished_at, t.last_heartbeat_at, t.error_message, t.params_json,
                   t.task_type, t.compute_device, t.skipped_symbols
            FROM acquisition_tasks t
            ORDER BY t.created_at DESC
            LIMIT ? OFFSET ?;
            """
            args = (limit, offset)

        rows = await self._fetch_all(sql, args)
        return [self._row_to_task_dict(tuple(row)) for row in rows]

    async def count_active_acquisition_tasks(self) -> int:
        """Count all PENDING/RUNNING acquisition tasks independent of list pagination."""
        sql = """
        SELECT COUNT(*)
        FROM acquisition_tasks
        WHERE UPPER(status) IN ('PENDING', 'RUNNING');
        """
        row = await self._fetch_one(sql, ())
        return int(row[0]) if row and row[0] is not None else 0

    async def list_active_acquisition_tasks(self, limit: int = 100) -> list[dict[str, Any]]:
        """List all active (PENDING/RUNNING) acquisition tasks ordered newest first."""
        safe_limit = max(1, min(500, int(limit)))
        sql = """
        SELECT t.task_id, t.status, t.symbols_json, t.timeframe, t.start_date, t.end_date,
               t.total_symbols, t.completed_symbols, t.failed_symbols, t.created_at,
               t.started_at, t.finished_at, t.last_heartbeat_at, t.error_message, t.params_json,
               t.task_type, t.compute_device, t.skipped_symbols
        FROM acquisition_tasks t
        WHERE UPPER(t.status) IN ('PENDING', 'RUNNING')
        ORDER BY t.created_at DESC
        LIMIT ?;
        """
        rows = await self._fetch_all(sql, (safe_limit,))
        return [self._row_to_task_dict(tuple(row)) for row in rows]

    async def update_acquisition_task_heartbeat(self, task_id: str) -> None:
        """Update last_heartbeat_at for a running task."""
        now_str = datetime.now(UTC).isoformat()
        sql = """
        UPDATE acquisition_tasks
        SET last_heartbeat_at = ?
        WHERE task_id = ?;
        """
        async with self._write_section():
            await self.conn.execute(sql, (now_str, task_id))

    async def update_acquisition_task_status(
        self,
        task_id: str,
        status: str,
        error_message: str | None = None,
    ) -> None:
        """Update master task status and lifecycle timestamps."""
        now_str = datetime.now(UTC).isoformat()
        upper_status = status.upper()
        async with self._write_section():
            if upper_status == "RUNNING":
                sql = """
                UPDATE acquisition_tasks
                SET status = ?, started_at = COALESCE(started_at, ?),
                    finished_at = NULL, error_message = NULL, last_heartbeat_at = ?
                WHERE task_id = ?;
                """
                await self.conn.execute(sql, (upper_status, now_str, now_str, task_id))
            elif upper_status == "PAUSED":
                sql = """
                UPDATE acquisition_tasks
                SET status = ?, error_message = COALESCE(?, error_message),
                    last_heartbeat_at = ?
                WHERE task_id = ?;
                """
                await self.conn.execute(sql, (upper_status, error_message, now_str, task_id))
            elif upper_status in (
                "SUCCESS",
                "PARTIAL_SUCCESS",
                "FAILED",
                "CANCELLED",
                "INTERRUPTED",
            ):
                sql = """
                UPDATE acquisition_tasks
                SET status = ?, finished_at = ?, error_message = COALESCE(?, error_message),
                    last_heartbeat_at = ?
                WHERE task_id = ?;
                """
                await self.conn.execute(
                    sql, (upper_status, now_str, error_message, now_str, task_id)
                )
            else:
                sql = "UPDATE acquisition_tasks SET status = ? WHERE task_id = ?;"
                await self.conn.execute(sql, (upper_status, task_id))
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)

    async def update_acquisition_task_item(
        self,
        task_id: str,
        symbol: str,
        status: str,
        row_count: int = 0,
        provider_used: str | None = None,
        source_interface: str | None = None,
        latency_ms: float | None = None,
        error_message: str | None = None,
        *,
        increment_attempts: bool = True,
    ) -> None:
        """Update individual symbol item status, checkpoint state, and parent counts."""
        now_str = datetime.now(UTC).isoformat()
        clean_sym = symbol.upper().strip()
        upper_status = status.upper()
        sql_item = """
        UPDATE acquisition_task_items
        SET status = ?,
            row_count = ?,
            provider_used = ?,
            source_interface = ?,
            execution_latency_ms = ?,
            error_message = ?,
            finished_at = ?
        WHERE task_id = ? AND symbol = ?;
        """
        chk_map = {
            "SUCCESS": "done",
            "SKIPPED": "skipped",
            "FAILED": "failed",
            "PENDING": "pending",
            "RUNNING": "running",
            "PAUSED": "pending",
            "INTERRUPTED": "failed",
            "CANCELLED": "failed",
        }
        chk_status = chk_map.get(upper_status, upper_status.lower())
        attempt_delta = 1 if (increment_attempts and chk_status in ("done", "failed")) else 0
        sql_chk = """
        INSERT INTO acquisition_checkpoints (
            task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id, symbol) DO UPDATE SET
            status = excluded.status,
            attempts = acquisition_checkpoints.attempts + ?,
            last_error = excluded.last_error,
            fetched_rows = excluded.fetched_rows,
            updated_at = excluded.updated_at;
        """
        sql_count = """
        UPDATE acquisition_tasks
        SET completed_symbols = (
                SELECT COUNT(*) FROM acquisition_task_items
                WHERE task_id = ? AND status IN ('SUCCESS', 'SKIPPED')
            ),
            failed_symbols = (
                SELECT COUNT(*) FROM acquisition_task_items
                WHERE task_id = ? AND status = 'FAILED'
            ),
            skipped_symbols = (
                SELECT COUNT(*) FROM acquisition_task_items
                WHERE task_id = ? AND status = 'SKIPPED'
            ),
            last_heartbeat_at = ?
        WHERE task_id = ?;
        """
        async with self._write_section():
            await self.conn.execute(
                sql_item,
                (
                    upper_status,
                    row_count,
                    provider_used,
                    source_interface,
                    latency_ms,
                    error_message,
                    now_str,
                    task_id,
                    clean_sym,
                ),
            )
            await self.conn.execute(
                sql_chk,
                (
                    task_id,
                    clean_sym,
                    chk_status,
                    attempt_delta,
                    error_message,
                    int(row_count),
                    now_str,
                    attempt_delta,
                ),
            )
            await self.conn.execute(sql_count, (task_id, task_id, task_id, now_str, task_id))
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)

    async def flush_acquisition_item_updates(
        self,
        task_id: str,
        updates: Sequence[dict[str, Any]],
    ) -> int:
        """
        Persist a batch of acquisition item + checkpoint progress updates in ONE
        atomic transaction and update `acquisition_tasks` counters via incremental
        deltas (eliminating per-symbol `SELECT COUNT(*)` subqueries and commits).
        """
        if not updates:
            return 0

        now_str = datetime.now(UTC).isoformat()
        chk_map = {
            "SUCCESS": "done",
            "SKIPPED": "skipped",
            "FAILED": "failed",
            "PENDING": "pending",
            "RUNNING": "running",
            "PAUSED": "pending",
            "INTERRUPTED": "failed",
            "CANCELLED": "failed",
        }
        item_params: list[tuple[Any, ...]] = []
        chk_params: list[tuple[Any, ...]] = []
        completed_delta = 0
        failed_delta = 0
        skipped_delta = 0

        for upd in updates:
            clean_sym = str(upd["symbol"]).upper().strip()
            upper_status = str(upd["status"]).upper().strip()
            prev_status = str(upd.get("prev_status") or "").upper().strip()
            row_count = int(upd.get("row_count") or 0)
            provider_used = upd.get("provider_used")
            source_interface = upd.get("source_interface")
            latency_ms = upd.get("latency_ms")
            error_message = upd.get("error_message")
            increment_attempts = bool(upd.get("increment_attempts", True))

            item_params.append(
                (
                    upper_status,
                    row_count,
                    provider_used,
                    source_interface,
                    latency_ms,
                    error_message,
                    now_str,
                    task_id,
                    clean_sym,
                )
            )
            chk_status = chk_map.get(upper_status, upper_status.lower())
            attempt_delta = 1 if (increment_attempts and chk_status in ("done", "failed")) else 0
            chk_params.append(
                (
                    task_id,
                    clean_sym,
                    chk_status,
                    attempt_delta,
                    error_message,
                    row_count,
                    now_str,
                    attempt_delta,
                )
            )

            was_completed = prev_status in ("SUCCESS", "SKIPPED")
            is_completed = upper_status in ("SUCCESS", "SKIPPED")
            if is_completed and not was_completed:
                completed_delta += 1
            elif was_completed and not is_completed:
                completed_delta -= 1

            was_failed = prev_status == "FAILED"
            is_failed = upper_status == "FAILED"
            if is_failed and not was_failed:
                failed_delta += 1
            elif was_failed and not is_failed:
                failed_delta -= 1

            was_skipped = prev_status == "SKIPPED"
            is_skipped = upper_status == "SKIPPED"
            if is_skipped and not was_skipped:
                skipped_delta += 1
            elif was_skipped and not is_skipped:
                skipped_delta -= 1

        sql_item = """
        UPDATE acquisition_task_items
        SET status = ?,
            row_count = ?,
            provider_used = ?,
            source_interface = ?,
            execution_latency_ms = ?,
            error_message = ?,
            finished_at = ?
        WHERE task_id = ? AND symbol = ?;
        """
        sql_chk = """
        INSERT INTO acquisition_checkpoints (
            task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id, symbol) DO UPDATE SET
            status = excluded.status,
            attempts = acquisition_checkpoints.attempts + ?,
            last_error = excluded.last_error,
            fetched_rows = excluded.fetched_rows,
            updated_at = excluded.updated_at;
        """
        sql_task_delta = """
        UPDATE acquisition_tasks
        SET completed_symbols = MAX(0, MIN(total_symbols, completed_symbols + ?)),
            failed_symbols = MAX(0, MIN(total_symbols, failed_symbols + ?)),
            skipped_symbols = MAX(0, MIN(total_symbols, skipped_symbols + ?)),
            last_heartbeat_at = ?
        WHERE task_id = ?;
        """
        async with self.batch_transaction():
            await self.conn.executemany(sql_item, item_params)
            await self.conn.executemany(sql_chk, chk_params)
            await self.conn.execute(
                sql_task_delta,
                (completed_delta, failed_delta, skipped_delta, now_str, task_id),
            )
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)
        return len(item_params)

    async def upsert_acquisition_checkpoint(
        self,
        task_id: str,
        symbol: str,
        status: str,
        *,
        last_error: str | None = None,
        fetched_rows: int = 0,
        attempts_increment: int = 0,
    ) -> None:
        """Insert or update a per-symbol checkpoint record."""
        now_str = datetime.now(UTC).isoformat()
        clean_sym = symbol.upper().strip()
        sql = """
        INSERT INTO acquisition_checkpoints (
            task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id, symbol) DO UPDATE SET
            status = excluded.status,
            attempts = acquisition_checkpoints.attempts + ?,
            last_error = excluded.last_error,
            fetched_rows = excluded.fetched_rows,
            updated_at = excluded.updated_at;
        """
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    task_id,
                    clean_sym,
                    status.lower(),
                    attempts_increment,
                    last_error,
                    int(fetched_rows),
                    now_str,
                    attempts_increment,
                ),
            )

    async def get_acquisition_checkpoints(
        self,
        task_id: str,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List checkpoint records for a task, optionally filtered by status."""
        if status:
            sql = """
            SELECT task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
            FROM acquisition_checkpoints
            WHERE task_id = ? AND status = ?
            ORDER BY symbol ASC;
            """
            args: tuple[Any, ...] = (task_id, status.lower())
        else:
            sql = """
            SELECT task_id, symbol, status, attempts, last_error, fetched_rows, updated_at
            FROM acquisition_checkpoints
            WHERE task_id = ?
            ORDER BY symbol ASC;
            """
            args = (task_id,)

        out: list[dict[str, Any]] = []
        rows = await self._fetch_all(sql, args)
        for r in rows:
            out.append(
                {
                    "task_id": r[0],
                    "symbol": r[1],
                    "status": r[2],
                    "attempts": int(r[3] or 0),
                    "last_error": r[4],
                    "fetched_rows": int(r[5] or 0),
                    "updated_at": r[6],
                }
            )
        return out

    async def reset_failed_checkpoints(
        self,
        task_id: str,
        *,
        include_pending: bool = True,
    ) -> list[str]:
        """Reset failed (and optionally pending/running) items & checkpoints back to pending."""
        now_str = datetime.now(UTC).isoformat()
        statuses = ("failed", "running", "pending") if include_pending else ("failed",)
        placeholders = ",".join("?" for _ in statuses)
        sql_select = f"""
        SELECT symbol FROM acquisition_checkpoints
        WHERE task_id = ? AND status IN ({placeholders})
        ORDER BY symbol ASC;
        """
        async with self.conn.execute(sql_select, (task_id, *statuses)) as cur:
            rows = await cur.fetchall()
            symbols = [str(r[0]) for r in rows]

        if not symbols:
            # Fallback to acquisition_task_items for legacy pre-checkpoint tasks
            item_statuses = (
                ("FAILED", "RUNNING", "PENDING", "PAUSED", "INTERRUPTED")
                if include_pending
                else ("FAILED",)
            )
            item_placeholders = ",".join("?" for _ in item_statuses)
            sql_items = f"""
            SELECT symbol FROM acquisition_task_items
            WHERE task_id = ? AND status IN ({item_placeholders})
            ORDER BY item_id ASC;
            """
            async with self.conn.execute(sql_items, (task_id, *item_statuses)) as cur:
                rows = await cur.fetchall()
                symbols = [str(r[0]) for r in rows]

        if not symbols:
            return []

        sym_placeholders = ",".join("?" for _ in symbols)
        async with self._write_section():
            await self.conn.execute(
                f"""
                UPDATE acquisition_checkpoints
                SET status = 'pending', last_error = NULL, updated_at = ?
                WHERE task_id = ? AND symbol IN ({sym_placeholders});
                """,
                (now_str, task_id, *symbols),
            )
            await self.conn.execute(
                f"""
                UPDATE acquisition_task_items
                SET status = 'PENDING', error_message = NULL
                WHERE task_id = ? AND symbol IN ({sym_placeholders});
                """,
                (task_id, *symbols),
            )
            await self.conn.execute(
                """
                UPDATE acquisition_tasks
                SET failed_symbols = 0,
                    finished_at = NULL,
                    error_message = NULL,
                    last_heartbeat_at = ?
                WHERE task_id = ?;
                """,
                (now_str, task_id),
            )
        self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)
        return symbols

    async def get_acquisition_task_items(self, task_id: str) -> list[dict[str, Any]]:
        """Get all symbol items for an acquisition task."""
        sql = """
        SELECT item_id, symbol, status, row_count, provider_used,
               source_interface, execution_latency_ms, error_message,
               started_at, finished_at
        FROM acquisition_task_items
        WHERE task_id = ?
        ORDER BY item_id ASC;
        """
        items: list[dict[str, Any]] = []
        rows = await self._fetch_all(sql, (task_id,))
        for r in rows:
            items.append(
                {
                    "item_id": r[0],
                    "symbol": r[1],
                    "status": r[2],
                    "row_count": r[3],
                    "provider_used": r[4],
                    "source_interface": r[5],
                    "execution_latency_ms": r[6],
                    "error_message": r[7],
                    "started_at": r[8],
                    "finished_at": r[9],
                }
            )
        return items

    async def cleanup_zombie_tasks(self, timeout_seconds: float = 120.0) -> int:
        """
        Directive 1: Detect and mark zombie tasks that have been in RUNNING state
        without a heartbeat for more than timeout_seconds.
        """
        now = datetime.now(UTC)
        threshold_dt = now - timedelta(seconds=timeout_seconds)
        threshold_iso = threshold_dt.isoformat()

        # Find running tasks with stale heartbeat
        sql_find = """
        SELECT task_id FROM acquisition_tasks
        WHERE status = 'RUNNING' AND last_heartbeat_at < ?;
        """
        zombies: list[str] = []
        async with self.conn.execute(sql_find, (threshold_iso,)) as cur:
            rows = await cur.fetchall()
            zombies = [r[0] for r in rows]

        if not zombies:
            return 0

        now_str = now.isoformat()
        err = (
            f"Marked as INTERRUPTED: Heartbeat stale for > {timeout_seconds}s "
            "(process failure or zombie)"
        )
        async with self._write_section():
            for tid in zombies:
                await self.conn.execute(
                    """
                    UPDATE acquisition_tasks
                    SET status = 'INTERRUPTED', error_message = ?, finished_at = ?
                    WHERE task_id = ?;
                    """,
                    (err, now_str, tid),
                )
                await self.conn.execute(
                    """
                    UPDATE acquisition_task_items
                    SET status = 'INTERRUPTED', error_message = ?
                    WHERE task_id = ? AND status = 'RUNNING';
                    """,
                    (err, tid),
                )
        if zombies:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_TASKS)
        return len(zombies)

    async def mark_interrupted_tasks(self) -> dict[str, int]:
        """
        On startup catch-up, transition stale in-flight tasks left behind by an unclean
        shutdown (`RUNNING`/`PENDING` or `running`/`queued`) into recoverable `INTERRUPTED`.
        """
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        acq_count = 0
        pred_count = 0
        ml_count = 0
        async with self.batch_transaction():
            cur = await self.conn.execute(
                """
                UPDATE acquisition_tasks
                SET status = 'INTERRUPTED',
                    finished_at = COALESCE(finished_at, ?),
                    error_message = COALESCE(
                        error_message,
                        'Interrupted by unexpected shutdown; ready to resume.'
                    )
                WHERE UPPER(status) IN ('RUNNING', 'PENDING', 'CANCELLING');
                """,
                (now_iso,),
            )
            acq_count = int(cur.rowcount or 0)
            if acq_count > 0:
                await self.conn.execute(
                    """
                    UPDATE acquisition_task_items
                    SET status = 'INTERRUPTED'
                    WHERE UPPER(status) = 'RUNNING'
                      AND task_id IN (
                          SELECT task_id FROM acquisition_tasks WHERE UPPER(status) = 'INTERRUPTED'
                      );
                    """
                )

            cur = await self.conn.execute(
                """
                UPDATE prediction_tasks
                SET status = 'interrupted',
                    worker_active = 0,
                    finished_at = COALESCE(finished_at, ?),
                    error = COALESCE(
                        error,
                        'Interrupted by unexpected shutdown.'
                    )
                WHERE LOWER(status) IN ('running', 'pending', 'cancel_requested');
                """,
                (now_iso,),
            )
            pred_count = int(cur.rowcount or 0)

            cur = await self.conn.execute(
                """
                UPDATE ml_training_tasks
                SET status = 'interrupted',
                    finished_at = COALESCE(finished_at, ?),
                    updated_at = ?,
                    error = COALESCE(error, 'Interrupted by unexpected shutdown.')
                WHERE LOWER(status) IN ('running', 'queued', 'cancelling');
                """,
                (now_iso, now_iso),
            )
            ml_count = int(cur.rowcount or 0)
        return {
            "acquisition_tasks": acq_count,
            "prediction_tasks": pred_count,
            "ml_training_tasks": ml_count,
        }

