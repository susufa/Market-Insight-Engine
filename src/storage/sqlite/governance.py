"""Domain repository mixin `SQLiteGovernanceMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import aiosqlite

from core.security import escape_sql_like, validate_symbol
from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLiteGovernanceMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    @staticmethod
    def _row_to_schedule(row: aiosqlite.Row | tuple[Any, ...]) -> dict[str, Any]:
        summary_raw = row[7] if len(row) > 7 and row[7] else "{}"
        try:
            parsed_summary = json.loads(str(summary_raw))
            if not isinstance(parsed_summary, dict):
                parsed_summary = {}
        except Exception:
            parsed_summary = {}
        return {
            "job_id": str(row[0]),
            "enabled": bool(int(row[1])),
            "interval_seconds": int(row[2]),
            "cron_expr": str(row[3]) if row[3] is not None else None,
            "last_run_at": str(row[4]) if row[4] is not None else None,
            "next_run_at": str(row[5]) if row[5] is not None else None,
            "last_status": str(row[6] or "IDLE"),
            "last_summary": parsed_summary,
            "updated_at": str(row[8] or ""),
        }

    async def list_maintenance_schedules(self) -> list[dict[str, Any]]:
        """Return all persisted maintenance schedule definitions sorted by job_id."""
        sql = """
        SELECT job_id, enabled, interval_seconds, cron_expr, last_run_at,
               next_run_at, last_status, last_summary_json, updated_at
        FROM maintenance_schedules
        ORDER BY job_id ASC;
        """
        rows = await self._fetch_all(sql)
        return [self._row_to_schedule(r) for r in rows]

    async def get_maintenance_schedule(self, job_id: str) -> dict[str, Any] | None:
        """Fetch a single persisted maintenance schedule by job_id."""
        sql = """
        SELECT job_id, enabled, interval_seconds, cron_expr, last_run_at,
               next_run_at, last_status, last_summary_json, updated_at
        FROM maintenance_schedules
        WHERE job_id = ?;
        """
        row = await self._fetch_one(sql, (str(job_id).strip(),))
        return self._row_to_schedule(row) if row is not None else None

    async def update_maintenance_schedule(
        self,
        job_id: str,
        *,
        enabled: bool | None = None,
        interval_seconds: int | None = None,
        cron_expr: str | None = None,
        clear_cron_expr: bool = False,
        last_run_at: str | None = None,
        next_run_at: str | None = None,
        last_status: str | None = None,
        last_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Update configurable schedule fields or runtime execution telemetry."""
        clean_id = str(job_id).strip()
        existing = await self.get_maintenance_schedule(clean_id)
        if existing is None:
            return None

        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        new_enabled = existing["enabled"] if enabled is None else bool(enabled)
        new_interval = (
            existing["interval_seconds"]
            if interval_seconds is None
            else max(60, int(interval_seconds))
        )
        if clear_cron_expr:
            new_cron = None
        elif cron_expr is not None:
            new_cron = cron_expr.strip() or None
        else:
            new_cron = existing["cron_expr"]
        new_last_run = existing["last_run_at"] if last_run_at is None else last_run_at
        new_next_run = existing["next_run_at"] if next_run_at is None else next_run_at
        new_status = existing["last_status"] if last_status is None else str(last_status)
        new_summary = existing["last_summary"] if last_summary is None else dict(last_summary)

        async with self.batch_transaction():
            await self.conn.execute(
                """
                UPDATE maintenance_schedules
                SET enabled = ?,
                    interval_seconds = ?,
                    cron_expr = ?,
                    last_run_at = ?,
                    next_run_at = ?,
                    last_status = ?,
                    last_summary_json = ?,
                    updated_at = ?
                WHERE job_id = ?;
                """,
                (
                    1 if new_enabled else 0,
                    new_interval,
                    new_cron,
                    new_last_run,
                    new_next_run,
                    new_status,
                    json.dumps(new_summary, ensure_ascii=False, default=str),
                    now_iso,
                    clean_id,
                ),
            )
        return await self.get_maintenance_schedule(clean_id)

    async def insert_quality_report(
        self,
        *,
        report_id: str,
        symbol: str,
        timeframe: str,
        status: str,
        total_bars_checked: int,
        violations: list[dict[str, Any]],
        checked_at: str | None = None,
        source_id: str = "",
        quarantine_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a DataQualityReport summary row in SQLite."""
        clean_sym = validate_symbol(symbol)
        ts_iso = checked_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self.batch_transaction():
            await self.conn.execute(
                """
                INSERT OR REPLACE INTO quality_reports (
                    report_id, symbol, timeframe, status, total_bars_checked,
                    violation_count, violations_json, checked_at, source_id, quarantine_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    str(report_id),
                    clean_sym,
                    str(timeframe),
                    str(status).upper(),
                    int(total_bars_checked),
                    len(violations),
                    json.dumps(violations, ensure_ascii=False, default=str),
                    ts_iso,
                    str(source_id or ""),
                    quarantine_id,
                ),
            )
        return {
            "report_id": str(report_id),
            "symbol": clean_sym,
            "timeframe": str(timeframe),
            "status": str(status).upper(),
            "total_bars_checked": int(total_bars_checked),
            "violation_count": len(violations),
            "violations": list(violations),
            "checked_at": ts_iso,
            "source_id": str(source_id or ""),
            "quarantine_id": quarantine_id,
        }

    async def list_quality_reports(
        self,
        *,
        symbol: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Query persisted DQ reports with optional symbol/status filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbol and symbol.strip():
            clauses.append("symbol = ?")
            params.append(validate_symbol(symbol))
        if status and status.strip() and status.strip().upper() != "ALL":
            clauses.append("status = ?")
            params.append(status.strip().upper())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        total_row = await self._fetch_one(
            f"SELECT COUNT(*) FROM quality_reports {where_sql};", tuple(params)
        )
        total = int(total_row[0]) if total_row else 0

        lim = max(1, min(int(limit), 200))
        off = max(0, int(offset))
        sql = f"""
        SELECT report_id, symbol, timeframe, status, total_bars_checked,
               violation_count, violations_json, checked_at, source_id, quarantine_id
        FROM quality_reports
        {where_sql}
        ORDER BY checked_at DESC, report_id DESC
        LIMIT ? OFFSET ?;
        """
        rows = await self._fetch_all(sql, (*params, lim, off))

        items: list[dict[str, Any]] = []
        for r in rows:
            try:
                parsed_v = json.loads(str(r[6] or "[]"))
                if not isinstance(parsed_v, list):
                    parsed_v = []
            except Exception:
                parsed_v = []
            items.append(
                {
                    "report_id": str(r[0]),
                    "symbol": str(r[1]),
                    "timeframe": str(r[2]),
                    "status": str(r[3]),
                    "total_bars_checked": int(r[4]),
                    "violation_count": int(r[5]),
                    "violations": parsed_v,
                    "checked_at": str(r[7]),
                    "source_id": str(r[8] or ""),
                    "quarantine_id": str(r[9]) if r[9] is not None else None,
                }
            )
        return items, total

    async def get_quality_summary(self) -> dict[str, Any]:
        """Return aggregate counts across quality reports and quarantine records."""
        counts_by_status: dict[str, int] = {"PASS": 0, "WARNING": 0, "REJECT": 0}
        for row in await self._fetch_all(
            "SELECT status, COUNT(*) FROM quality_reports GROUP BY status;"
        ):
            counts_by_status[str(row[0]).upper()] = int(row[1])

        latest_row = await self._fetch_one("SELECT MAX(checked_at) FROM quality_reports;")
        latest_checked_at = str(latest_row[0]) if latest_row and latest_row[0] else None

        quarantine_counts: dict[str, int] = {}
        for row in await self._fetch_all(
            "SELECT status, COUNT(*) FROM quarantine_records GROUP BY status;"
        ):
            quarantine_counts[str(row[0]).upper()] = int(row[1])

        return {
            "total_reports": sum(counts_by_status.values()),
            "pass_count": counts_by_status.get("PASS", 0),
            "warning_count": counts_by_status.get("WARNING", 0),
            "reject_count": counts_by_status.get("REJECT", 0),
            "active_quarantine_count": quarantine_counts.get("QUARANTINED", 0),
            "quarantine_counts": quarantine_counts,
            "latest_checked_at": latest_checked_at,
        }

    async def insert_quarantine_record(
        self,
        *,
        quarantine_id: str,
        report_id: str | None,
        symbol: str,
        market: str,
        timeframe: str,
        provider_id: str,
        status: str = "QUARANTINED",
        row_count: int = 0,
        reason_summary: str = "",
        violations: list[dict[str, Any]] | None = None,
        parquet_path: str | None = None,
        report_path: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """Insert a quarantine record when dirty acquisition data is rejected."""
        clean_sym = validate_symbol(symbol)
        ts_iso = created_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        v_list = list(violations or [])
        async with self.batch_transaction():
            await self.conn.execute(
                """
                INSERT OR REPLACE INTO quarantine_records (
                    quarantine_id, report_id, symbol, market, timeframe,
                    provider_id, status, row_count, reason_summary,
                    violations_json, parquet_path, report_path, created_at,
                    resolved_at, resolution_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL);
                """,
                (
                    str(quarantine_id),
                    report_id,
                    clean_sym,
                    str(market),
                    str(timeframe),
                    str(provider_id or ""),
                    str(status).upper(),
                    int(row_count),
                    str(reason_summary or "")[:400],
                    json.dumps(v_list, ensure_ascii=False, default=str),
                    parquet_path,
                    report_path,
                    ts_iso,
                ),
            )
        return {
            "quarantine_id": str(quarantine_id),
            "report_id": report_id,
            "symbol": clean_sym,
            "market": str(market),
            "timeframe": str(timeframe),
            "provider_id": str(provider_id or ""),
            "status": str(status).upper(),
            "row_count": int(row_count),
            "reason_summary": str(reason_summary or "")[:400],
            "violations": v_list,
            "parquet_path": parquet_path,
            "report_path": report_path,
            "created_at": ts_iso,
            "resolved_at": None,
            "resolution_note": None,
        }

    @staticmethod
    def _row_to_quarantine(r: aiosqlite.Row | tuple[Any, ...]) -> dict[str, Any]:
        try:
            parsed_v = json.loads(str(r[9] or "[]"))
            if not isinstance(parsed_v, list):
                parsed_v = []
        except Exception:
            parsed_v = []
        return {
            "quarantine_id": str(r[0]),
            "report_id": str(r[1]) if r[1] is not None else None,
            "symbol": str(r[2]),
            "market": str(r[3]),
            "timeframe": str(r[4]),
            "provider_id": str(r[5] or ""),
            "status": str(r[6]),
            "row_count": int(r[7]),
            "reason_summary": str(r[8] or ""),
            "violations": parsed_v,
            "parquet_path": str(r[10]) if r[10] is not None else None,
            "report_path": str(r[11]) if r[11] is not None else None,
            "created_at": str(r[12]),
            "resolved_at": str(r[13]) if r[13] is not None else None,
            "resolution_note": str(r[14]) if r[14] is not None else None,
        }

    async def list_quarantine_records(
        self,
        *,
        symbol: str | None = None,
        status: str | None = "QUARANTINED",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """List quarantine workflow records sorted newest first."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbol and symbol.strip():
            clauses.append("symbol = ?")
            params.append(validate_symbol(symbol))
        if status and status.strip() and status.strip().upper() != "ALL":
            clauses.append("status = ?")
            params.append(status.strip().upper())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        cnt_row = await self._fetch_one(
            f"SELECT COUNT(*) FROM quarantine_records {where_sql};", tuple(params)
        )
        total = int(cnt_row[0]) if cnt_row else 0

        lim = max(1, min(int(limit), 200))
        off = max(0, int(offset))
        sql = f"""
        SELECT quarantine_id, report_id, symbol, market, timeframe,
               provider_id, status, row_count, reason_summary,
               violations_json, parquet_path, report_path, created_at,
               resolved_at, resolution_note
        FROM quarantine_records
        {where_sql}
        ORDER BY created_at DESC, quarantine_id DESC
        LIMIT ? OFFSET ?;
        """
        rows = await self._fetch_all(sql, (*params, lim, off))
        return [self._row_to_quarantine(r) for r in rows], total

    async def get_quarantine_record(self, quarantine_id: str) -> dict[str, Any] | None:
        """Fetch a single quarantine workflow record."""
        sql = """
        SELECT quarantine_id, report_id, symbol, market, timeframe,
               provider_id, status, row_count, reason_summary,
               violations_json, parquet_path, report_path, created_at,
               resolved_at, resolution_note
        FROM quarantine_records
        WHERE quarantine_id = ?;
        """
        row = await self._fetch_one(sql, (str(quarantine_id).strip(),))
        return self._row_to_quarantine(row) if row is not None else None

    async def update_quarantine_status(
        self,
        quarantine_id: str,
        *,
        status: str,
        resolution_note: str | None = None,
    ) -> dict[str, Any] | None:
        """Update quarantine record workflow status (RELEASED / REFETCHED / DISMISSED)."""
        clean_id = str(quarantine_id).strip()
        existing = await self.get_quarantine_record(clean_id)
        if existing is None:
            return None
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        res_note = (
            (resolution_note or "")[:400]
            if resolution_note is not None
            else existing.get("resolution_note")
        )
        async with self.batch_transaction():
            await self.conn.execute(
                """
                UPDATE quarantine_records
                SET status = ?,
                    resolved_at = ?,
                    resolution_note = ?
                WHERE quarantine_id = ?;
                """,
                (
                    str(status).upper(),
                    now_iso,
                    res_note,
                    clean_id,
                ),
            )
        return await self.get_quarantine_record(clean_id)

    async def purge_expired_retention(
        self,
        *,
        raw_retention_days: int = 30,
        news_retention_days: int = 90,
        briefs_retention_days: int = 60,
        models_retention_days: int = 30,
    ) -> dict[str, Any]:
        """
        Enforce retention policies for raw audits, news items/briefs, and obsolete models.
        Returns counts and collected file paths for caller cleanup.
        """
        raw_cutoff = (
            datetime.now(UTC) - timedelta(days=max(1, int(raw_retention_days)))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        brief_cutoff = (
            datetime.now(UTC) - timedelta(days=max(1, int(briefs_retention_days)))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        model_cutoff = (
            datetime.now(UTC) - timedelta(days=max(1, int(models_retention_days)))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        raw_paths: list[str] = []
        async with self.conn.execute(
            """
            SELECT raw_payload_path FROM raw_response_audit
            WHERE response_ts < ? AND raw_payload_path IS NOT NULL;
            """,
            (raw_cutoff,),
        ) as cur:
            for row in await cur.fetchall():
                if row[0]:
                    raw_paths.append(str(row[0]))

        obsolete_model_paths: list[str] = []
        async with self.conn.execute(
            """
            SELECT artifact_path FROM model_registry
            WHERE LOWER(COALESCE(status, '')) IN ('archived', 'deprecated', 'obsolete', 'failed')
              AND updated_at < ?
              AND artifact_path IS NOT NULL;
            """,
            (model_cutoff,),
        ) as cur:
            for row in await cur.fetchall():
                if row[0]:
                    obsolete_model_paths.append(str(row[0]))

        news_deleted = await self.prune_expired_news(retention_days=news_retention_days)

        async with self.batch_transaction():
            cur = await self.conn.execute(
                "DELETE FROM raw_response_audit WHERE response_ts < ?;",
                (raw_cutoff,),
            )
            raw_deleted = int(cur.rowcount or 0)

            cur = await self.conn.execute(
                "DELETE FROM news_analyses WHERE created_at < ?;",
                (brief_cutoff,),
            )
            briefs_deleted = int(cur.rowcount or 0)

            cur = await self.conn.execute(
                """
                DELETE FROM model_registry
                WHERE LOWER(COALESCE(status, '')) IN (
                    'archived', 'deprecated', 'obsolete', 'failed'
                )
                  AND updated_at < ?;
                """,
                (model_cutoff,),
            )
            models_deleted = int(cur.rowcount or 0)

        return {
            "raw_audit_deleted": raw_deleted,
            "raw_payload_paths": raw_paths,
            "news_deleted": news_deleted,
            "briefs_deleted": briefs_deleted,
            "obsolete_models_deleted": models_deleted,
            "obsolete_model_paths": obsolete_model_paths,
        }

    async def run_incremental_vacuum(self, pages: int = 0) -> None:
        """Reclaim freelist pages via SQLite incremental_vacuum and refresh query planner stats."""
        page_count = max(0, int(pages))
        if self._conn is None:
            return
        with contextlib.suppress(Exception):
            await self.conn.execute(f"PRAGMA incremental_vacuum({page_count});")
        with contextlib.suppress(Exception):
            await self.conn.execute("PRAGMA optimize;")

    async def insert_audit_log(
        self,
        *,
        action: str,
        target: str = "",
        actor_ip: str = "",
        client_info: str = "",
        status: str = "success",
        detail: dict[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> int:
        ts_iso = timestamp or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        detail_str = json.dumps(detail or {}, ensure_ascii=False)
        async with self._write_section():
            cur = await self.conn.execute(
                """
                INSERT INTO audit_logs (
                    timestamp, action, target, actor_ip, client_info, status, detail_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    ts_iso,
                    action[:80],
                    target[:160],
                    actor_ip[:64],
                    client_info[:160],
                    status[:24],
                    detail_str,
                ),
            )
            row_id = int(cur.lastrowid or 0)
        return row_id

    async def list_audit_logs(
        self,
        *,
        action: str | None = None,
        status: str | None = None,
        target: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        args: list[Any] = []
        if action:
            clauses.append("action LIKE ? ESCAPE '\\'")
            args.append(f"%{escape_sql_like(action.strip())}%")
        if status:
            clauses.append("status = ?")
            args.append(status.strip().lower())
        if target:
            clauses.append("target LIKE ? ESCAPE '\\'")
            args.append(f"%{escape_sql_like(target.strip())}%")
        if start_time:
            clauses.append("timestamp >= ?")
            args.append(start_time.strip())
        if end_time:
            clauses.append("timestamp <= ?")
            args.append(end_time.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cnt_row = await self._fetch_one(
            f"SELECT COUNT(*) FROM audit_logs {where_sql};",
            tuple(args),
        )
        total = int(cnt_row[0]) if cnt_row else 0
        sql = (
            "SELECT id, timestamp, action, target, actor_ip, client_info, status, detail_json "
            f"FROM audit_logs {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?;"
        )
        q_args = (*args, max(1, min(500, int(limit))), max(0, int(offset)))
        rows = await self._fetch_all(sql, q_args)
        items: list[dict[str, Any]] = []
        for r in rows:
            try:
                detail = json.loads(str(r[7] or "{}"))
                if not isinstance(detail, dict):
                    detail = {}
            except Exception:
                detail = {}
            items.append(
                {
                    "id": int(r[0]),
                    "timestamp": str(r[1]),
                    "action": str(r[2]),
                    "target": str(r[3]),
                    "actor_ip": str(r[4]),
                    "client_info": str(r[5]),
                    "status": str(r[6]),
                    "detail": detail,
                }
            )
        return items, total

    async def get_security_state(self, key: str) -> dict[str, Any] | None:
        row = await self._fetch_one(
            "SELECT value_json FROM security_state WHERE key = ?;",
            (key,),
        )
        if row is None:
            return None
        try:
            val = json.loads(str(row[0] or "{}"))
            return val if isinstance(val, dict) else None
        except Exception:
            return None

    async def set_security_state(self, key: str, value: dict[str, Any]) -> None:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO security_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at;
                """,
                (key, json.dumps(value, ensure_ascii=False), now_iso),
            )

    async def delete_security_state(self, key: str) -> None:
        async with self._write_section():
            await self.conn.execute("DELETE FROM security_state WHERE key = ?;", (key,))

    async def get_plugin_trust(self, plugin_id: str) -> dict[str, Any] | None:
        row = await self._fetch_one(
            "SELECT plugin_id, sha256, signature, status, trusted_at, updated_at "
            "FROM plugin_trust WHERE plugin_id = ?;",
            (plugin_id,),
        )
        if row is None:
            return None
        return {
            "plugin_id": str(row[0]),
            "sha256": str(row[1]),
            "signature": str(row[2] or ""),
            "status": str(row[3] or "trusted"),
            "trusted_at": str(row[4]) if row[4] else None,
            "updated_at": str(row[5]),
        }

    async def list_plugin_trust(self) -> dict[str, dict[str, Any]]:
        rows = await self._fetch_all(
            "SELECT plugin_id, sha256, signature, status, trusted_at, updated_at "
            "FROM plugin_trust;"
        )
        return {
            str(r[0]): {
                "plugin_id": str(r[0]),
                "sha256": str(r[1]),
                "signature": str(r[2] or ""),
                "status": str(r[3] or "trusted"),
                "trusted_at": str(r[4]) if r[4] else None,
                "updated_at": str(r[5]),
            }
            for r in rows
        }

    async def upsert_plugin_trust(
        self,
        *,
        plugin_id: str,
        sha256: str,
        status: str = "trusted",
        signature: str = "",
    ) -> dict[str, Any]:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        trusted_at = now_iso if status == "trusted" else None
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO plugin_trust (
                    plugin_id, sha256, signature, status, trusted_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id) DO UPDATE SET
                    sha256 = excluded.sha256,
                    signature = excluded.signature,
                    status = excluded.status,
                    trusted_at = COALESCE(excluded.trusted_at, plugin_trust.trusted_at),
                    updated_at = excluded.updated_at;
                """,
                (plugin_id, sha256, signature, status, trusted_at, now_iso),
            )
        rec = await self.get_plugin_trust(plugin_id)
        assert rec is not None
        return rec
