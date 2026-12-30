"""SQLite mixin for watchlist groups/reorder and chart drawings (`v0.10.5`, B-2 & B-5)."""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from core.entities import Timeframe
from core.security import validate_symbol
from storage.read_cache import CACHE_PREFIX_OVERVIEW
from storage.sqlite._mixin_typing import SQLiteMixinBase

DEFAULT_WATCHLIST_GROUP = "observation"
BUILTIN_WATCHLIST_GROUPS: tuple[str, ...] = ("observation", "core", "sector")
VALID_DRAWING_TYPES = frozenset({"hline", "trendline", "ruler"})
VALID_DRAWING_TIMEFRAMES = frozenset(tf.value for tf in Timeframe)


def normalize_drawing_timeframe(raw: str | None) -> str:
    """Validate and preserve case-sensitive drawing timeframe (`1M` vs `1m`)."""
    clean = str(raw or "1d").strip()
    if clean not in VALID_DRAWING_TIMEFRAMES:
        raise ValueError(
            f"Unsupported drawing timeframe '{raw}'. Expected one of: "
            f"{', '.join(sorted(VALID_DRAWING_TIMEFRAMES))}."
        )
    return clean


def _is_ambiguous_legacy_drawing(timeframe: str, points: list[dict[str, Any]]) -> bool:
    """Detect legacy lowercased `1m` rows with date-only anchors that could be `1M`."""
    if timeframe != "1m" or not points:
        return False
    for pt in points:
        ts_val = str(pt.get("ts") or "").strip()
        if len(ts_val) == 10 and ts_val[4:5] == "-" and ts_val[7:8] == "-":
            return True
    return False


def normalize_group_name(raw: str | None) -> str:
    clean = str(raw or "").strip()
    if not clean:
        return DEFAULT_WATCHLIST_GROUP
    return clean[:40]


class SQLiteWatchlistDrawingsMixin(SQLiteMixinBase):
    """Extends `SQLiteMetadataManager` with watchlist multi-group CRUD & chart drawing storage."""

    async def list_watchlist_groups(self) -> list[str]:
        rows = await self._fetch_all(
            "SELECT DISTINCT group_name FROM watchlist ORDER BY group_name ASC;"
        )
        seen: list[str] = list(BUILTIN_WATCHLIST_GROUPS)
        for r in rows:
            g = normalize_group_name(r[0])
            if g not in seen:
                seen.append(g)
        return seen

    async def update_watchlist_item_fields(
        self,
        symbol: str,
        *,
        note: str | None = None,
        group_name: str | None = None,
        sort_order: int | None = None,
    ) -> dict[str, Any] | None:
        clean_symbol = validate_symbol(symbol)
        existing = await self.get_watchlist_item(clean_symbol)
        if existing is None:
            return None
        eff_note = existing["note"] if note is None else str(note).strip()[:200]
        eff_group = (
            existing.get("group_name", DEFAULT_WATCHLIST_GROUP)
            if group_name is None
            else normalize_group_name(group_name)
        )
        eff_order = existing["sort_order"] if sort_order is None else int(sort_order)
        now_str = datetime.now(UTC).isoformat()
        async with self._write_section():
            await self.conn.execute(
                """
                UPDATE watchlist
                SET note = ?, group_name = ?, sort_order = ?, updated_at = ?
                WHERE symbol = ?;
                """,
                (eff_note, eff_group, eff_order, now_str, clean_symbol),
            )
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return await self.get_watchlist_item(clean_symbol)

    async def reorder_watchlist_items(self, items: Sequence[dict[str, Any]]) -> int:
        if not items:
            return 0
        now_str = datetime.now(UTC).isoformat()
        updated = 0
        async with self._write_section():
            for idx, entry in enumerate(items):
                raw_sym = str(entry.get("symbol") or "").strip()
                if not raw_sym:
                    continue
                clean_symbol = validate_symbol(raw_sym)
                sort_val = int(entry.get("sort_order", idx))
                if entry.get("group_name") is not None and entry.get("note") is not None:
                    cur = await self.conn.execute(
                        "UPDATE watchlist SET sort_order = ?, group_name = ?, "
                        "note = ?, updated_at = ? WHERE symbol = ?;",
                        (
                            sort_val,
                            normalize_group_name(entry.get("group_name")),
                            str(entry.get("note") or "").strip()[:200],
                            now_str,
                            clean_symbol,
                        ),
                    )
                elif entry.get("group_name") is not None:
                    cur = await self.conn.execute(
                        "UPDATE watchlist SET sort_order = ?, group_name = ?, "
                        "updated_at = ? WHERE symbol = ?;",
                        (
                            sort_val,
                            normalize_group_name(entry.get("group_name")),
                            now_str,
                            clean_symbol,
                        ),
                    )
                elif entry.get("note") is not None:
                    cur = await self.conn.execute(
                        "UPDATE watchlist SET sort_order = ?, note = ?, "
                        "updated_at = ? WHERE symbol = ?;",
                        (
                            sort_val,
                            str(entry.get("note") or "").strip()[:200],
                            now_str,
                            clean_symbol,
                        ),
                    )
                else:
                    cur = await self.conn.execute(
                        "UPDATE watchlist SET sort_order = ?, updated_at = ? WHERE symbol = ?;",
                        (sort_val, now_str, clean_symbol),
                    )
                updated += int(cur.rowcount or 0)
        if updated:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return updated

    @staticmethod
    def _decode_drawing_row(row: Any) -> dict[str, Any]:
        try:
            points = json.loads(str(row[4] or "[]"))
            if not isinstance(points, list):
                points = []
        except Exception:
            points = []
        try:
            style = json.loads(str(row[5] or "{}"))
            if not isinstance(style, dict):
                style = {}
        except Exception:
            style = {}
        tf_val = str(row[2])
        return {
            "drawing_id": str(row[0]),
            "symbol": str(row[1]),
            "timeframe": tf_val,
            "drawing_type": str(row[3]),
            "points": points,
            "style": style,
            "note": str(row[6] or ""),
            "created_at": str(row[7]),
            "updated_at": str(row[8]),
            "needs_review": _is_ambiguous_legacy_drawing(tf_val, points),
        }

    async def list_chart_drawings(
        self, symbol: str, timeframe: str = "1d"
    ) -> list[dict[str, Any]]:
        clean_sym = validate_symbol(symbol)
        clean_tf = normalize_drawing_timeframe(timeframe)
        rows = await self._fetch_all(
            """
            SELECT drawing_id, symbol, timeframe, drawing_type,
                   points_json, style_json, note, created_at, updated_at
            FROM chart_drawings
            WHERE symbol = ? AND timeframe = ?
            ORDER BY created_at ASC;
            """,
            (clean_sym, clean_tf),
        )
        return [self._decode_drawing_row(r) for r in rows]

    async def upsert_chart_drawing(
        self,
        *,
        symbol: str,
        timeframe: str,
        drawing_type: str,
        points: list[dict[str, Any]],
        drawing_id: str | None = None,
        style: dict[str, Any] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        clean_sym = validate_symbol(symbol)
        clean_tf = normalize_drawing_timeframe(timeframe)
        clean_type = str(drawing_type or "").strip().lower()
        if clean_type not in VALID_DRAWING_TYPES:
            raise ValueError(f"Unsupported drawing_type '{drawing_type}'.")
        for pt in points:
            price = pt.get("price")
            if not isinstance(price, (int, float)) or not math.isfinite(float(price)):
                raise ValueError("Drawing point price must be a finite number.")
        did = str(drawing_id or f"drw_{uuid.uuid4().hex[:12]}").strip()[:64]
        now_str = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO chart_drawings (
                    drawing_id, symbol, timeframe, drawing_type,
                    points_json, style_json, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(drawing_id) DO UPDATE SET
                    points_json = excluded.points_json,
                    style_json = excluded.style_json,
                    note = excluded.note,
                    updated_at = excluded.updated_at;
                """,
                (
                    did,
                    clean_sym,
                    clean_tf,
                    clean_type,
                    json.dumps(points, ensure_ascii=False),
                    json.dumps(style or {}, ensure_ascii=False),
                    str(note or "").strip()[:120],
                    now_str,
                    now_str,
                ),
            )
        row = await self._fetch_one(
            """
            SELECT drawing_id, symbol, timeframe, drawing_type,
                   points_json, style_json, note, created_at, updated_at
            FROM chart_drawings WHERE drawing_id = ? LIMIT 1;
            """,
            (did,),
        )
        assert row is not None
        return self._decode_drawing_row(row)

    async def delete_chart_drawing(self, drawing_id: str) -> bool:
        async with self._write_section():
            cur = await self.conn.execute(
                "DELETE FROM chart_drawings WHERE drawing_id = ?;",
                (str(drawing_id).strip(),),
            )
            return int(cur.rowcount or 0) > 0

    async def clear_chart_drawings(
        self,
        symbol: str,
        timeframe: str = "1d",
        *,
        include_needs_review: bool = False,
    ) -> int:
        clean_sym = validate_symbol(symbol)
        clean_tf = normalize_drawing_timeframe(timeframe)
        if include_needs_review or clean_tf != "1m":
            async with self._write_section():
                cur = await self.conn.execute(
                    "DELETE FROM chart_drawings WHERE symbol = ? AND timeframe = ?;",
                    (clean_sym, clean_tf),
                )
                return int(cur.rowcount or 0)
        rows = await self.list_chart_drawings(clean_sym, clean_tf)
        deletable_ids = [r["drawing_id"] for r in rows if not r.get("needs_review")]
        if not deletable_ids:
            return 0
        placeholders = ",".join("?" for _ in deletable_ids)
        async with self._write_section():
            cur = await self.conn.execute(
                f"DELETE FROM chart_drawings WHERE drawing_id IN ({placeholders});",
                tuple(deletable_ids),
            )
            return int(cur.rowcount or 0)
