"""Domain repository mixin `SQLiteFundamentalsMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLiteFundamentalsMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    async def upsert_fundamentals_snapshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        symbol = str(payload["symbol"]).strip().upper()
        as_of_date = str(payload.get("as_of_date") or now_iso[:10])[:10]
        raw_json = json.dumps(payload.get("raw_json") or {}, ensure_ascii=False)
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO fundamentals_snapshots (
                    symbol, as_of_date, pe_ttm, pb, ps_ttm, dividend_yield, roe,
                    revenue_yoy, net_income_yoy, market_cap, float_market_cap,
                    eps_ttm, bvps, currency, source, raw_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    as_of_date = excluded.as_of_date,
                    pe_ttm = excluded.pe_ttm,
                    pb = excluded.pb,
                    ps_ttm = excluded.ps_ttm,
                    dividend_yield = excluded.dividend_yield,
                    roe = excluded.roe,
                    revenue_yoy = excluded.revenue_yoy,
                    net_income_yoy = excluded.net_income_yoy,
                    market_cap = excluded.market_cap,
                    float_market_cap = excluded.float_market_cap,
                    eps_ttm = excluded.eps_ttm,
                    bvps = excluded.bvps,
                    currency = excluded.currency,
                    source = excluded.source,
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    symbol,
                    as_of_date,
                    payload.get("pe_ttm"),
                    payload.get("pb"),
                    payload.get("ps_ttm"),
                    payload.get("dividend_yield"),
                    payload.get("roe"),
                    payload.get("revenue_yoy"),
                    payload.get("net_income_yoy"),
                    payload.get("market_cap"),
                    payload.get("float_market_cap"),
                    payload.get("eps_ttm"),
                    payload.get("bvps"),
                    str(payload.get("currency") or "CNY"),
                    str(payload.get("source") or "offline"),
                    raw_json,
                    now_iso,
                ),
            )
        res = await self.get_fundamentals_snapshot(symbol)
        assert res is not None
        return res

    async def get_fundamentals_snapshot(self, symbol: str) -> dict[str, Any] | None:
        sym = symbol.strip().upper()
        row = await self._fetch_one(
            "SELECT symbol, as_of_date, pe_ttm, pb, ps_ttm, dividend_yield, roe, "
            "revenue_yoy, net_income_yoy, market_cap, float_market_cap, eps_ttm, bvps, "
            "currency, source, updated_at FROM fundamentals_snapshots WHERE symbol = ?;",
            (sym,),
        )
        if row is None:
            return None
        return {
            "symbol": str(row[0]),
            "as_of_date": str(row[1]),
            "pe_ttm": float(row[2]) if row[2] is not None else None,
            "pb": float(row[3]) if row[3] is not None else None,
            "ps_ttm": float(row[4]) if row[4] is not None else None,
            "dividend_yield": float(row[5]) if row[5] is not None else None,
            "roe": float(row[6]) if row[6] is not None else None,
            "revenue_yoy": float(row[7]) if row[7] is not None else None,
            "net_income_yoy": float(row[8]) if row[8] is not None else None,
            "market_cap": float(row[9]) if row[9] is not None else None,
            "float_market_cap": float(row[10]) if row[10] is not None else None,
            "eps_ttm": float(row[11]) if row[11] is not None else None,
            "bvps": float(row[12]) if row[12] is not None else None,
            "currency": str(row[13]),
            "source": str(row[14]),
            "updated_at": str(row[15]),
        }

    async def replace_index_constituents(
        self,
        index_symbol: str,
        effective_date: str,
        items: list[dict[str, Any]],
        *,
        source: str = "offline",
    ) -> int:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        idx_sym = index_symbol.strip().upper()
        eff = effective_date.strip()[:10]
        keep_symbols = [str(it["constituent_symbol"]).strip().upper() for it in items]
        async with self._write_section():
            if keep_symbols:
                placeholders = ",".join("?" for _ in keep_symbols)
                await self.conn.execute(
                    f"DELETE FROM index_constituents "
                    f"WHERE index_symbol = ? AND effective_date = ? "
                    f"AND constituent_symbol NOT IN ({placeholders});",
                    (idx_sym, eff, *keep_symbols),
                )
            else:
                await self.conn.execute(
                    "DELETE FROM index_constituents WHERE index_symbol = ? AND effective_date = ?;",
                    (idx_sym, eff),
                )
            for it in items:
                c_sym = str(it["constituent_symbol"]).strip().upper()
                await self.conn.execute(
                    """
                    INSERT INTO index_constituents (
                        index_symbol, constituent_symbol, constituent_name, weight_pct,
                        effective_date, change_type, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(index_symbol, constituent_symbol, effective_date) DO UPDATE SET
                        constituent_name = excluded.constituent_name,
                        weight_pct = excluded.weight_pct,
                        change_type = excluded.change_type,
                        source = excluded.source,
                        updated_at = excluded.updated_at;
                    """,
                    (
                        idx_sym,
                        c_sym,
                        str(it.get("constituent_name") or c_sym),
                        it.get("weight_pct"),
                        eff,
                        str(it.get("change_type") or "held"),
                        source,
                        now_iso,
                    ),
                )
        return len(items)

    async def list_index_constituents(
        self,
        index_symbol: str,
        *,
        effective_date: str | None = None,
    ) -> tuple[str | None, list[dict[str, Any]]]:
        idx_sym = index_symbol.strip().upper()
        eff = effective_date
        if not eff:
            r = await self._fetch_one(
                "SELECT MAX(effective_date) FROM index_constituents WHERE index_symbol = ?;",
                (idx_sym,),
            )
            eff = str(r[0]) if r and r[0] else None
        if not eff:
            return None, []
        rows = await self._fetch_all(
            "SELECT index_symbol, constituent_symbol, constituent_name, weight_pct, "
            "effective_date, change_type, source, updated_at "
            "FROM index_constituents WHERE index_symbol = ? AND effective_date = ? "
            "ORDER BY COALESCE(weight_pct, -1) DESC, constituent_symbol ASC;",
            (idx_sym, eff),
        )
        return eff, [
            {
                "index_symbol": str(r[0]),
                "constituent_symbol": str(r[1]),
                "constituent_name": str(r[2]),
                "weight_pct": float(r[3]) if r[3] is not None else None,
                "effective_date": str(r[4]),
                "change_type": str(r[5]),
                "source": str(r[6]),
                "updated_at": str(r[7]),
            }
            for r in rows
        ]

    async def upsert_macro_calendar_events(self, events: list[dict[str, Any]]) -> int:
        if not events:
            return 0
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            for ev in events:
                await self.conn.execute(
                    """
                    INSERT INTO macro_calendar_events (
                        event_key, category, title, country_or_market, symbol,
                        event_date, event_time_utc, importance, actual, forecast,
                        previous, source, notes, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(event_key) DO UPDATE SET
                        title = excluded.title,
                        event_date = excluded.event_date,
                        event_time_utc = excluded.event_time_utc,
                        importance = excluded.importance,
                        actual = COALESCE(excluded.actual, macro_calendar_events.actual),
                        forecast = COALESCE(excluded.forecast, macro_calendar_events.forecast),
                        previous = COALESCE(excluded.previous, macro_calendar_events.previous),
                        source = excluded.source,
                        notes = excluded.notes,
                        updated_at = excluded.updated_at;
                    """,
                    (
                        str(ev["event_key"]),
                        str(ev["category"]),
                        str(ev["title"]),
                        str(ev.get("country_or_market") or "US"),
                        str(ev["symbol"]).strip().upper() if ev.get("symbol") else None,
                        str(ev["event_date"])[:10],
                        str(ev["event_time_utc"]),
                        str(ev.get("importance") or "medium"),
                        ev.get("actual"),
                        ev.get("forecast"),
                        ev.get("previous"),
                        str(ev.get("source") or "seed"),
                        str(ev.get("notes") or ""),
                        now_iso,
                    ),
                )
        return len(events)

    async def list_macro_calendar_events(
        self,
        *,
        start_time_utc: str | None = None,
        end_time_utc: str | None = None,
        category: str | None = None,
        importance: str | None = None,
        symbols: list[str] | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if start_time_utc:
            clauses.append("event_time_utc >= ?")
            args.append(start_time_utc)
        if end_time_utc:
            clauses.append("event_time_utc <= ?")
            args.append(end_time_utc)
        if category:
            clauses.append("category = ?")
            args.append(category.strip().lower())
        if importance:
            clauses.append("importance = ?")
            args.append(importance.strip().lower())
        if symbols:
            norm_syms = [s.strip().upper() for s in symbols if s.strip()]
            if norm_syms:
                placeholders = ", ".join("?" for _ in norm_syms)
                clauses.append(f"symbol IN ({placeholders})")
                args.extend(norm_syms)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT id, event_key, category, title, country_or_market, symbol, "
            "event_date, event_time_utc, importance, actual, forecast, previous, "
            f"source, notes, updated_at FROM macro_calendar_events {where_sql} "
            "ORDER BY event_time_utc ASC LIMIT ?;"
        )
        args.append(max(1, min(500, int(limit))))
        rows = await self._fetch_all(sql, tuple(args))
        return [
            {
                "id": int(r[0]),
                "event_key": str(r[1]),
                "category": str(r[2]),
                "title": str(r[3]),
                "country_or_market": str(r[4]),
                "symbol": str(r[5]) if r[5] else None,
                "event_date": str(r[6]),
                "event_time_utc": str(r[7]),
                "importance": str(r[8]),
                "actual": str(r[9]) if r[9] is not None else None,
                "forecast": str(r[10]) if r[10] is not None else None,
                "previous": str(r[11]) if r[11] is not None else None,
                "source": str(r[12]),
                "notes": str(r[13]),
                "updated_at": str(r[14]),
            }
            for r in rows
        ]
