"""Domain repository mixin `SQLiteAlertsMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLiteAlertsMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    _ALERT_RULE_COLS = (
        "rule_id, symbol, rule_type, enabled, params_json, cooldown_minutes, "
        "desktop_notify, last_triggered_at, last_observed_value, note, created_at, updated_at"
    )
    _ALERT_EVENT_COLS = (
        "event_id, rule_id, symbol, rule_type, severity, title, message, "
        "observed_value, payload_json, is_read, triggered_at, read_at"
    )

    @staticmethod
    def _decode_alert_rule_row(row: Any) -> dict[str, Any]:
        params_raw = row[4] if row[4] else "{}"
        try:
            params = json.loads(str(params_raw))
            if not isinstance(params, dict):
                params = {}
        except Exception:
            params = {}
        return {
            "rule_id": str(row[0]),
            "symbol": str(row[1]),
            "rule_type": str(row[2]),
            "enabled": bool(row[3]),
            "params": params,
            "cooldown_minutes": int(row[5]),
            "desktop_notify": bool(row[6]),
            "last_triggered_at": str(row[7]) if row[7] else None,
            "last_observed_value": str(row[8]) if row[8] is not None else None,
            "note": str(row[9] or ""),
            "created_at": str(row[10]),
            "updated_at": str(row[11]),
        }

    @staticmethod
    def _decode_alert_event_row(row: Any) -> dict[str, Any]:
        payload_raw = row[8] if row[8] else "{}"
        try:
            payload = json.loads(str(payload_raw))
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            payload = {}
        return {
            "event_id": str(row[0]),
            "rule_id": str(row[1]) if row[1] else None,
            "symbol": str(row[2]),
            "rule_type": str(row[3]),
            "severity": str(row[4] or "info"),
            "title": str(row[5]),
            "message": str(row[6]),
            "observed_value": str(row[7]) if row[7] is not None else None,
            "payload": payload,
            "is_read": bool(row[9]),
            "triggered_at": str(row[10]),
            "read_at": str(row[11]) if row[11] else None,
        }

    async def list_alert_rules(
        self,
        *,
        symbol: str | None = None,
        enabled_only: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if symbol:
            norm = symbol.strip().upper()
            clauses.append("(symbol = ? OR symbol = '*')")
            args.append(norm)
        if enabled_only:
            clauses.append("enabled = 1")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT {self._ALERT_RULE_COLS} FROM alert_rules "
            f"{where_sql} ORDER BY created_at DESC;"
        )
        rows = await self._fetch_all(sql, tuple(args))
        return [self._decode_alert_rule_row(r) for r in rows]

    async def get_alert_rule(self, rule_id: str) -> dict[str, Any] | None:
        row = await self._fetch_one(
            f"SELECT {self._ALERT_RULE_COLS} FROM alert_rules WHERE rule_id = ?;",
            (rule_id,),
        )
        return self._decode_alert_rule_row(row) if row is not None else None

    async def create_alert_rule(
        self,
        *,
        rule_id: str,
        symbol: str,
        rule_type: str,
        params: dict[str, Any],
        enabled: bool = True,
        cooldown_minutes: int = 60,
        desktop_notify: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        norm_sym = symbol.strip().upper()
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO alert_rules (
                    rule_id, symbol, rule_type, enabled, params_json,
                    cooldown_minutes, desktop_notify, last_triggered_at,
                    last_observed_value, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?);
                """,
                (
                    rule_id,
                    norm_sym,
                    rule_type,
                    1 if enabled else 0,
                    json.dumps(params, ensure_ascii=False),
                    max(0, int(cooldown_minutes)),
                    1 if desktop_notify else 0,
                    note.strip()[:200],
                    now_iso,
                    now_iso,
                ),
            )
        created = await self.get_alert_rule(rule_id)
        assert created is not None
        return created

    async def update_alert_rule(
        self,
        rule_id: str,
        *,
        enabled: bool | None = None,
        params: dict[str, Any] | None = None,
        cooldown_minutes: int | None = None,
        desktop_notify: bool | None = None,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        existing = await self.get_alert_rule(rule_id)
        if existing is None:
            return None
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        eff_enabled = existing["enabled"] if enabled is None else bool(enabled)
        eff_params = existing["params"] if params is None else params
        eff_cd = (
            existing["cooldown_minutes"]
            if cooldown_minutes is None
            else max(0, int(cooldown_minutes))
        )
        eff_notify = existing["desktop_notify"] if desktop_notify is None else bool(desktop_notify)
        eff_note = existing["note"] if note is None else note.strip()[:200]
        async with self._write_section():
            await self.conn.execute(
                """
                UPDATE alert_rules
                SET enabled = ?, params_json = ?, cooldown_minutes = ?,
                    desktop_notify = ?, note = ?, updated_at = ?
                WHERE rule_id = ?;
                """,
                (
                    1 if eff_enabled else 0,
                    json.dumps(eff_params, ensure_ascii=False),
                    eff_cd,
                    1 if eff_notify else 0,
                    eff_note,
                    now_iso,
                    rule_id,
                ),
            )
        return await self.get_alert_rule(rule_id)

    async def delete_alert_rule(self, rule_id: str) -> bool:
        async with self._write_section():
            cur = await self.conn.execute(
                "DELETE FROM alert_rules WHERE rule_id = ?;",
                (rule_id,),
            )
            deleted = int(cur.rowcount or 0) > 0
        return deleted

    async def update_alert_rule_state(
        self,
        rule_id: str,
        *,
        last_triggered_at: str | None = None,
        last_observed_value: str | None = None,
    ) -> None:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        fields: list[str] = ["updated_at = ?"]
        args: list[Any] = [now_iso]
        if last_triggered_at is not None:
            fields.append("last_triggered_at = ?")
            args.append(last_triggered_at)
        if last_observed_value is not None:
            fields.append("last_observed_value = ?")
            args.append(last_observed_value)
        args.append(rule_id)
        async with self._write_section():
            await self.conn.execute(
                f"UPDATE alert_rules SET {', '.join(fields)} WHERE rule_id = ?;",
                tuple(args),
            )

    async def try_emit_alert_event(
        self,
        *,
        event_id: str,
        rule_id: str,
        symbol: str,
        rule_type: str,
        severity: str,
        title: str,
        message: str,
        observed_value: str | None = None,
        payload: dict[str, Any] | None = None,
        triggered_at: str | None = None,
        cooldown_minutes: int = 60,
    ) -> dict[str, Any] | None:
        """Atomically re-check cooldown, insert alert event, and update rule state (`B03`)."""
        ts_iso = triggered_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        now_dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        async with self.batch_transaction(immediate=True):
            async with self.conn.execute(
                "SELECT last_triggered_at, enabled FROM alert_rules WHERE rule_id = ?;",
                (rule_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is not None:
                if not bool(row[1]):
                    return None
                last_trig = row[0]
                if cooldown_minutes > 0 and last_trig:
                    try:
                        prev_dt = datetime.fromisoformat(str(last_trig).replace("Z", "+00:00"))
                        if prev_dt.tzinfo is None:
                            prev_dt = prev_dt.replace(tzinfo=UTC)
                        if (now_dt - prev_dt).total_seconds() < cooldown_minutes * 60:
                            return None
                    except ValueError:
                        pass
            await self.conn.execute(
                """
                INSERT INTO alert_events (
                    event_id, rule_id, symbol, rule_type, severity, title, message,
                    observed_value, payload_json, is_read, triggered_at, read_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL);
                """,
                (
                    event_id,
                    rule_id,
                    symbol.strip().upper(),
                    rule_type,
                    severity,
                    title,
                    message,
                    observed_value,
                    json.dumps(payload or {}, ensure_ascii=False),
                    ts_iso,
                ),
            )
            await self.conn.execute(
                """
                UPDATE alert_rules
                SET last_triggered_at = ?, last_observed_value = ?, updated_at = ?
                WHERE rule_id = ?;
                """,
                (ts_iso, observed_value, ts_iso, rule_id),
            )
        return {
            "event_id": event_id,
            "rule_id": rule_id,
            "symbol": symbol.strip().upper(),
            "rule_type": rule_type,
            "severity": severity,
            "title": title,
            "message": message,
            "observed_value": observed_value,
            "payload": payload or {},
            "is_read": False,
            "triggered_at": ts_iso,
            "read_at": None,
        }

    async def insert_alert_event(
        self,
        *,
        event_id: str,
        rule_id: str | None,
        symbol: str,
        rule_type: str,
        severity: str,
        title: str,
        message: str,
        observed_value: str | None = None,
        payload: dict[str, Any] | None = None,
        triggered_at: str | None = None,
    ) -> dict[str, Any]:
        ts_iso = triggered_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO alert_events (
                    event_id, rule_id, symbol, rule_type, severity, title, message,
                    observed_value, payload_json, is_read, triggered_at, read_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL);
                """,
                (
                    event_id,
                    rule_id,
                    symbol.strip().upper(),
                    rule_type,
                    severity,
                    title[:160],
                    message[:600],
                    observed_value,
                    json.dumps(payload or {}, ensure_ascii=False),
                    ts_iso,
                ),
            )
        return {
            "event_id": event_id,
            "rule_id": rule_id,
            "symbol": symbol.strip().upper(),
            "rule_type": rule_type,
            "severity": severity,
            "title": title[:160],
            "message": message[:600],
            "observed_value": observed_value,
            "payload": payload or {},
            "is_read": False,
            "triggered_at": ts_iso,
            "read_at": None,
        }

    async def list_alert_events(
        self,
        *,
        unread_only: bool = False,
        symbol: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        args: list[Any] = []
        if unread_only:
            clauses.append("is_read = 0")
        if symbol:
            clauses.append("symbol = ?")
            args.append(symbol.strip().upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        row = await self._fetch_one(
            f"SELECT COUNT(*) FROM alert_events {where_sql};",
            tuple(args),
        )
        total = int(row[0]) if row else 0
        sql = (
            f"SELECT {self._ALERT_EVENT_COLS} FROM alert_events {where_sql} "
            "ORDER BY triggered_at DESC LIMIT ? OFFSET ?;"
        )
        query_args = (*args, max(1, min(200, int(limit))), max(0, int(offset)))
        rows = await self._fetch_all(sql, query_args)
        return [self._decode_alert_event_row(r) for r in rows], total

    async def count_unread_alert_events(self) -> int:
        row = await self._fetch_one("SELECT COUNT(*) FROM alert_events WHERE is_read = 0;")
        return int(row[0]) if row else 0

    async def mark_alert_event_read(self, event_id: str) -> bool:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            cur = await self.conn.execute(
                """
                UPDATE alert_events
                SET is_read = 1, read_at = COALESCE(read_at, ?)
                WHERE event_id = ?;
                """,
                (now_iso, event_id),
            )
            changed = int(cur.rowcount or 0) > 0
        return changed

    async def mark_all_alert_events_read(self) -> int:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            cur = await self.conn.execute(
                """
                UPDATE alert_events
                SET is_read = 1, read_at = COALESCE(read_at, ?)
                WHERE is_read = 0;
                """,
                (now_iso,),
            )
            changed = int(cur.rowcount or 0)
        return changed
