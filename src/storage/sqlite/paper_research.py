"""SQLite repository mixin for append-only paper journal & reproducible research runs (v19)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager


class SQLitePaperResearchMixin:
    """Persistence helpers for `paper_*` and `research_runs` tables (`v0.11.3`)."""

    if TYPE_CHECKING:
        conn: Any

        def _write_section(self) -> AbstractAsyncContextManager[None]: ...
        async def _fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any: ...
        async def _fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[Any]: ...

    # ── Paper signals (immutable on `(strategy_version, symbol, signal_date)`) ─ #

    async def insert_paper_signal_idempotent(
        self,
        *,
        signal_id: str,
        strategy_version: str,
        symbol: str,
        signal_date: str,
        data_digest: str,
        model_id: str | None,
        params: dict[str, Any],
        target_weight: float,
        planned_entry_date: str | None,
        planned_exit_date: str | None,
        status: str = "PENDING",
    ) -> tuple[dict[str, Any], bool]:
        """
        Insert immutable paper signal if absent; otherwise return existing record unchanged.
        Returns `(signal_row, created)`.
        """
        now_iso = datetime.now(UTC).isoformat()
        params_json = json.dumps(params, sort_keys=True, ensure_ascii=False)
        async with self._write_section():
            async with self.conn.execute(
                "SELECT * FROM paper_signals "
                "WHERE strategy_version = ? AND symbol = ? AND signal_date = ?",
                (strategy_version, symbol, signal_date),
            ) as cur:
                existing = await cur.fetchone()
            if existing is not None:
                return self._row_to_paper_signal(existing), False

            await self.conn.execute(
                """
                INSERT INTO paper_signals (
                    signal_id, strategy_version, symbol, signal_date, generated_at,
                    data_digest, model_id, params_json, target_weight,
                    planned_entry_date, planned_exit_date, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal_id,
                    strategy_version,
                    symbol,
                    signal_date,
                    now_iso,
                    data_digest,
                    model_id,
                    params_json,
                    float(target_weight),
                    planned_entry_date,
                    planned_exit_date,
                    status,
                ),
            )
            async with self.conn.execute(
                "SELECT * FROM paper_signals WHERE signal_id = ?", (signal_id,)
            ) as cur:
                created_row = await cur.fetchone()
            return self._row_to_paper_signal(created_row), True

    @staticmethod
    def _row_to_paper_signal(row: Any) -> dict[str, Any]:
        return {
            "signal_id": str(row[0]),
            "strategy_version": str(row[1]),
            "symbol": str(row[2]),
            "signal_date": str(row[3]),
            "generated_at": str(row[4]),
            "data_digest": str(row[5]),
            "model_id": row[6],
            "params": json.loads(row[7] or "{}"),
            "target_weight": float(row[8]),
            "planned_entry_date": row[9],
            "planned_exit_date": row[10],
            "status": str(row[11]),
            "is_simulation": True,
        }

    async def get_paper_signal(self, signal_id: str) -> dict[str, Any] | None:
        row = await self._fetch_one(
            "SELECT * FROM paper_signals WHERE signal_id = ?", (signal_id,)
        )
        return self._row_to_paper_signal(row) if row is not None else None

    async def list_paper_signals(
        self,
        *,
        strategy_version: str | None = None,
        symbol: str | None = None,
        status: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if strategy_version:
            clauses.append("strategy_version = ?")
            args.append(strategy_version)
        if symbol:
            clauses.append("symbol = ?")
            args.append(symbol.upper())
        if status:
            clauses.append("status = ?")
            args.append(status.upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(max(1, min(5000, int(limit))))
        rows = await self._fetch_all(
            f"SELECT * FROM paper_signals {where} ORDER BY signal_date ASC, symbol ASC LIMIT ?",
            tuple(args),
        )
        return [self._row_to_paper_signal(r) for r in rows]

    async def update_paper_signal_status(self, signal_id: str, status: str) -> None:
        async with self._write_section():
            await self.conn.execute(
                "UPDATE paper_signals SET status = ? WHERE signal_id = ?",
                (status.upper(), signal_id),
            )

    # ── Paper fills (append-only & idempotent on `idempotency_key`) ────────── #

    async def insert_paper_fill_idempotent(
        self,
        *,
        fill_id: str,
        idempotency_key: str,
        signal_id: str,
        strategy_version: str,
        symbol: str,
        trade_date: str,
        side: str,
        quantity: float,
        price: float,
        fee: float = 0.0,
        status: str = "FILLED",
        reason: str = "",
    ) -> tuple[dict[str, Any], bool]:
        now_iso = datetime.now(UTC).isoformat()
        async with self._write_section():
            async with self.conn.execute(
                "SELECT * FROM paper_fills WHERE idempotency_key = ?", (idempotency_key,)
            ) as cur:
                existing = await cur.fetchone()
            if existing is not None:
                return self._row_to_paper_fill(existing), False

            await self.conn.execute(
                """
                INSERT INTO paper_fills (
                    fill_id, idempotency_key, signal_id, strategy_version, symbol,
                    trade_date, side, quantity, price, fee, status, reason, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fill_id,
                    idempotency_key,
                    signal_id,
                    strategy_version,
                    symbol,
                    trade_date,
                    side.upper(),
                    float(quantity),
                    float(price),
                    float(fee),
                    status.upper(),
                    reason,
                    now_iso,
                ),
            )
            if status.upper() in ("FILLED", "MISSED"):
                await self.conn.execute(
                    "UPDATE paper_signals SET status = ? WHERE signal_id = ?",
                    (status.upper(), signal_id),
                )
            async with self.conn.execute(
                "SELECT * FROM paper_fills WHERE fill_id = ?", (fill_id,)
            ) as cur:
                created_row = await cur.fetchone()
            return self._row_to_paper_fill(created_row), True

    @staticmethod
    def _row_to_paper_fill(row: Any) -> dict[str, Any]:
        return {
            "fill_id": str(row[0]),
            "idempotency_key": str(row[1]),
            "signal_id": str(row[2]),
            "strategy_version": str(row[3]),
            "symbol": str(row[4]),
            "trade_date": str(row[5]),
            "side": str(row[6]),
            "quantity": float(row[7]),
            "price": float(row[8]),
            "fee": float(row[9]),
            "status": str(row[10]),
            "reason": str(row[11]),
            "recorded_at": str(row[12]),
            "is_simulation": True,
        }

    async def list_paper_fills(
        self,
        *,
        strategy_version: str | None = None,
        symbol: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if strategy_version:
            clauses.append("strategy_version = ?")
            args.append(strategy_version)
        if symbol:
            clauses.append("symbol = ?")
            args.append(symbol.upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(max(1, min(10000, int(limit))))
        rows = await self._fetch_all(
            f"SELECT * FROM paper_fills {where} ORDER BY trade_date ASC, recorded_at ASC LIMIT ?",
            tuple(args),
        )
        return [self._row_to_paper_fill(r) for r in rows]

    # ── Strategy freeze state & audit log ──────────────────────────────────── #

    async def get_paper_journal_state(self, strategy_version: str) -> dict[str, Any]:
        row = await self._fetch_one(
            "SELECT * FROM paper_journal_state WHERE strategy_version = ?",
            (strategy_version,),
        )
        if row is None:
            return {
                "strategy_version": strategy_version,
                "frozen": False,
                "freeze_reason": "",
                "affected_range": {},
                "last_data_digest": {},
                "updated_at": None,
                "is_simulation": True,
            }
        return {
            "strategy_version": str(row[0]),
            "frozen": bool(row[1]),
            "freeze_reason": str(row[2]),
            "affected_range": json.loads(row[3] or "{}"),
            "last_data_digest": json.loads(row[4] or "{}"),
            "updated_at": str(row[5]),
            "is_simulation": True,
        }

    async def upsert_paper_journal_state(
        self,
        *,
        strategy_version: str,
        frozen: bool,
        freeze_reason: str,
        affected_range: dict[str, Any],
        last_data_digest: dict[str, Any],
        audit_event: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO paper_journal_state (
                    strategy_version, frozen, freeze_reason,
                    affected_range_json, last_data_digest_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(strategy_version) DO UPDATE SET
                    frozen = excluded.frozen,
                    freeze_reason = excluded.freeze_reason,
                    affected_range_json = excluded.affected_range_json,
                    last_data_digest_json = excluded.last_data_digest_json,
                    updated_at = excluded.updated_at
                """,
                (
                    strategy_version,
                    1 if frozen else 0,
                    freeze_reason,
                    json.dumps(affected_range, sort_keys=True, ensure_ascii=False),
                    json.dumps(last_data_digest, sort_keys=True, ensure_ascii=False),
                    now_iso,
                ),
            )
            if audit_event is not None:
                await self.conn.execute(
                    """
                    INSERT INTO paper_audit_log (
                        event_id, strategy_version, event_type, reason, details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(audit_event["event_id"]),
                        strategy_version,
                        str(audit_event["event_type"]),
                        str(audit_event["reason"]),
                        json.dumps(
                            audit_event.get("details") or {}, sort_keys=True, ensure_ascii=False
                        ),
                        now_iso,
                    ),
                )
        return await self.get_paper_journal_state(strategy_version)

    async def list_paper_audit_log(
        self, strategy_version: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        if strategy_version:
            rows = await self._fetch_all(
                "SELECT * FROM paper_audit_log WHERE strategy_version = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (strategy_version, max(1, min(1000, int(limit)))),
            )
        else:
            rows = await self._fetch_all(
                "SELECT * FROM paper_audit_log ORDER BY created_at DESC LIMIT ?",
                (max(1, min(1000, int(limit))),),
            )
        return [
            {
                "event_id": str(r[0]),
                "strategy_version": str(r[1]),
                "event_type": str(r[2]),
                "reason": str(r[3]),
                "details": json.loads(r[4] or "{}"),
                "created_at": str(r[5]),
            }
            for r in rows
        ]

    # ── Reproducible research runs (3D) ────────────────────────────────────── #

    async def save_research_run(
        self,
        *,
        run_id: str,
        report_type: str,
        data_snapshot_sha256: str,
        title: str,
        basket: list[dict[str, Any]],
        params: dict[str, Any],
        model_provenance: list[dict[str, Any]],
        metrics: dict[str, Any],
        series: list[dict[str, Any]],
        trades: list[dict[str, Any]],
        engine_version: str,
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT OR REPLACE INTO research_runs (
                    run_id, report_type, data_snapshot_sha256, title,
                    basket_json, params_json, model_provenance_json,
                    metrics_json, series_json, trades_json, engine_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    report_type,
                    data_snapshot_sha256,
                    title,
                    json.dumps(basket, ensure_ascii=False),
                    json.dumps(params, sort_keys=True, ensure_ascii=False),
                    json.dumps(model_provenance, ensure_ascii=False),
                    json.dumps(metrics, sort_keys=True, ensure_ascii=False),
                    json.dumps(series, ensure_ascii=False),
                    json.dumps(trades, ensure_ascii=False),
                    engine_version,
                    now_iso,
                ),
            )

    async def get_research_run(self, run_id: str) -> dict[str, Any] | None:
        row = await self._fetch_one(
            "SELECT * FROM research_runs WHERE run_id = ?", (run_id,)
        )
        if row is None:
            return None
        return {
            "run_id": str(row[0]),
            "report_type": str(row[1]),
            "data_snapshot_sha256": str(row[2]),
            "title": str(row[3]),
            "basket": json.loads(row[4] or "[]"),
            "params": json.loads(row[5] or "{}"),
            "model_provenance": json.loads(row[6] or "[]"),
            "metrics": json.loads(row[7] or "{}"),
            "series": json.loads(row[8] or "[]"),
            "trades": json.loads(row[9] or "[]"),
            "engine_version": str(row[10]),
            "created_at": str(row[11]),
        }
