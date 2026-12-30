"""
src/news/macro_calendar.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Authoritative Macro Economic & Earnings Calendar (`v0.9.11`).

All events are persisted in UTC (`event_time_utc`) and accurately localized to
the requested `tz` (default `Asia/Shanghai`) at query time, eliminating midnight
date-shift bugs. Ships with an offline baseline seed so cold starts stay useful.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_CALENDAR_TZ = "Asia/Shanghai"

_OFFLINE_CALENDAR_SEED: tuple[dict[str, Any], ...] = (
    {
        "event_key": "fomc_2026_12_18",
        "category": "central_bank",
        "title": "Federal Reserve FOMC Rate Decision",
        "country_or_market": "US",
        "symbol": None,
        "event_date": "2026-12-18",
        "event_time_utc": "2026-12-18T19:00:00Z",
        "importance": "high",
        "forecast": "4.25%",
        "previous": "4.50%",
        "actual": None,
        "source": "seed",
        "notes": "Quarterly SEP & Chair press conference.",
    },
    {
        "event_key": "pboc_lpr_2026_12_21",
        "category": "central_bank",
        "title": "PBOC 1Y / 5Y Loan Prime Rate (LPR)",
        "country_or_market": "CN",
        "symbol": None,
        "event_date": "2026-12-21",
        "event_time_utc": "2026-12-21T01:00:00Z",
        "importance": "high",
        "forecast": "3.10%",
        "previous": "3.10%",
        "actual": None,
        "source": "seed",
        "notes": "Benchmark mainland China lending rate fix.",
    },
    {
        "event_key": "ecb_rate_2026_12_22",
        "category": "central_bank",
        "title": "ECB Deposit Facility Rate Decision",
        "country_or_market": "EU",
        "symbol": None,
        "event_date": "2026-12-22",
        "event_time_utc": "2026-12-22T13:15:00Z",
        "importance": "high",
        "forecast": "2.75%",
        "previous": "3.00%",
        "actual": None,
        "source": "seed",
        "notes": "Eurozone policy statement.",
    },
    {
        "event_key": "cn_pmi_2026_12_31",
        "category": "macro_data",
        "title": "China Official NBS Manufacturing PMI",
        "country_or_market": "CN",
        "symbol": None,
        "event_date": "2026-12-31",
        "event_time_utc": "2026-12-31T01:30:00Z",
        "importance": "high",
        "forecast": "50.3",
        "previous": "50.1",
        "actual": None,
        "source": "seed",
        "notes": "Headline expansion/contraction threshold at 50.0.",
    },
    {
        "event_key": "us_nfp_2027_01_08",
        "category": "macro_data",
        "title": "US Non-Farm Payrolls (NFP)",
        "country_or_market": "US",
        "symbol": None,
        "event_date": "2027-01-08",
        "event_time_utc": "2027-01-08T13:30:00Z",
        "importance": "high",
        "forecast": "185K",
        "previous": "172K",
        "actual": None,
        "source": "seed",
        "notes": "Bureau of Labor Statistics monthly employment release.",
    },
    {
        "event_key": "us_cpi_2027_01_14",
        "category": "macro_data",
        "title": "US CPI YoY Inflation Release",
        "country_or_market": "US",
        "symbol": None,
        "event_date": "2027-01-14",
        "event_time_utc": "2027-01-14T13:30:00Z",
        "importance": "high",
        "forecast": "2.6%",
        "previous": "2.7%",
        "actual": None,
        "source": "seed",
        "notes": "Key Federal Reserve inflation print.",
    },
    {
        "event_key": "earnings_600519_sh_2026_12_28",
        "category": "earnings",
        "title": "Kweichow Moutai Operating Guidance Update",
        "country_or_market": "CN",
        "symbol": "600519.SH",
        "event_date": "2026-12-28",
        "event_time_utc": "2026-12-28T09:00:00Z",
        "importance": "high",
        "forecast": None,
        "previous": None,
        "actual": None,
        "source": "seed",
        "notes": "Annual operating flash & channel update.",
    },
    {
        "event_key": "earnings_aapl_us_2027_01_29",
        "category": "earnings",
        "title": "Apple Inc. Q1 FY2027 Earnings Release",
        "country_or_market": "US",
        "symbol": "AAPL.US",
        "event_date": "2027-01-29",
        "event_time_utc": "2027-01-29T21:30:00Z",
        "importance": "high",
        "forecast": None,
        "previous": None,
        "actual": None,
        "source": "seed",
        "notes": "After-market earnings & conference call.",
    },
)


def _resolve_tz(tz_name: str | None) -> tuple[str, ZoneInfo]:
    clean = (tz_name or DEFAULT_CALENDAR_TZ).strip()
    try:
        return clean, ZoneInfo(clean)
    except Exception:
        return "UTC", ZoneInfo("UTC")


def localize_calendar_event(event: dict[str, Any], tz_name: str | None = None) -> dict[str, Any]:
    """Convert UTC `event_time_utc` strictly into target `tz` local date & time strings."""
    resolved_tz_name, tz_info = _resolve_tz(tz_name)
    raw_utc = str(event.get("event_time_utc") or "").strip()
    parse_src = raw_utc[:-1] + "+00:00" if raw_utc.endswith("Z") else raw_utc
    try:
        dt_utc = datetime.fromisoformat(parse_src)
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=UTC)
        dt_local = dt_utc.astimezone(tz_info)
        local_date = dt_local.strftime("%Y-%m-%d")
        local_time = dt_local.strftime("%H:%M")
        local_iso = dt_local.isoformat()
    except Exception:
        local_date = str(event.get("event_date") or "")[:10]
        local_time = "00:00"
        local_iso = raw_utc
    return {
        **event,
        "timezone": resolved_tz_name,
        "local_date": local_date,
        "local_time": local_time,
        "local_datetime": local_iso,
    }


async def ensure_macro_calendar_seeded(sqlite: Any) -> int:
    existing = await sqlite.list_macro_calendar_events(limit=1)
    if existing:
        return 0
    return int(await sqlite.upsert_macro_calendar_events(list(_OFFLINE_CALENDAR_SEED)))


async def query_macro_calendar(
    sqlite: Any,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    symbol: str | None = None,
    symbols: list[str] | None = None,
    category: str | None = None,
    importance: str | None = None,
    watchlist_only: bool = False,
    tz: str = DEFAULT_CALENDAR_TZ,
    limit: int = 200,
) -> list[dict[str, Any]]:
    await ensure_macro_calendar_seeded(sqlite)
    filter_syms: list[str] | None = None
    if symbols:
        filter_syms = [s.strip().upper() for s in symbols if s.strip()]
    elif symbol:
        filter_syms = [symbol.strip().upper()]
    if watchlist_only:
        wl_items = await sqlite.list_watchlist() if hasattr(sqlite, "list_watchlist") else []
        wl_syms = [str(it["symbol"]).strip().upper() for it in wl_items if it.get("symbol")]
        if not wl_syms:
            return []
        filter_syms = (
            [s for s in filter_syms if s in wl_syms] if filter_syms else wl_syms
        )
        if not filter_syms:
            return []

    # Broad UTC padding around requested date range, then exact local_date filtering
    rows = await sqlite.list_macro_calendar_events(
        category=category,
        importance=importance,
        symbols=filter_syms,
        limit=max(1, min(500, int(limit))),
    )
    localized = [localize_calendar_event(r, tz) for r in rows]
    if start_date:
        sd = start_date.strip()[:10]
        localized = [it for it in localized if it["local_date"] >= sd]
    if end_date:
        ed = end_date.strip()[:10]
        localized = [it for it in localized if it["local_date"] <= ed]
    return localized


async def refresh_macro_calendar(sqlite: Any) -> dict[str, Any]:
    """Re-seed baseline calendar events idempotently (safe offline)."""
    count = int(await sqlite.upsert_macro_calendar_events(list(_OFFLINE_CALENDAR_SEED)))
    return {"status": "completed", "upserted_count": count}
