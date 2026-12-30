"""
quality/calendar.py
~~~~~~~~~~~~~~~~~~~
Comprehensive trading calendar validation helpers for China A-share and HK markets.
Includes explicit multi-market statutory holidays, market divergence handling,
and suspension awareness.
"""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import Any

from core.entities import Market
from core.market_profile import infer_listing_region


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm returning Easter Sunday for `year`."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-indexed) weekday (Mon=0..Sun=6) of `(year, month)`."""
    first = date(year, month, 1)
    delta = (weekday - first.weekday()) % 7
    return first + timedelta(days=delta + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of `weekday` (Mon=0..Sun=6) in `(year, month)`."""
    nxt_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last = nxt_month - timedelta(days=1)
    delta = (last.weekday() - weekday) % 7
    return last - timedelta(days=delta)


def _observed_us(d: date) -> date:
    """NYSE observed date rule: Sat -> Fri, Sun -> Mon."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


class TradingCalendar:
    """
    Multi-market trading calendar validator.
    Supports China A-share (CN_A), Hong Kong (CN_HK), and index trading days.
    """

    # Major China A-Share statutory market closure ranges (YYYY, M, D)
    # Covering recent multi-year statutory holiday windows (Spring Festival, National Day, etc.)
    CN_A_HOLIDAYS_EXACT: set[date] = {
        # 2021
        date(2021, 1, 1),
        date(2021, 2, 11),
        date(2021, 2, 12),
        date(2021, 2, 15),
        date(2021, 2, 16),
        date(2021, 2, 17),
        date(2021, 4, 5),
        date(2021, 5, 3),
        date(2021, 5, 4),
        date(2021, 5, 5),
        date(2021, 6, 14),
        date(2021, 9, 20),
        date(2021, 9, 21),
        date(2021, 10, 1),
        date(2021, 10, 4),
        date(2021, 10, 5),
        date(2021, 10, 6),
        date(2021, 10, 7),
        # 2022
        date(2022, 1, 3),
        date(2022, 1, 31),
        date(2022, 2, 1),
        date(2022, 2, 2),
        date(2022, 2, 3),
        date(2022, 2, 4),
        date(2022, 4, 4),
        date(2022, 4, 5),
        date(2022, 5, 2),
        date(2022, 5, 3),
        date(2022, 5, 4),
        date(2022, 6, 3),
        date(2022, 9, 12),
        date(2022, 10, 3),
        date(2022, 10, 4),
        date(2022, 10, 5),
        date(2022, 10, 6),
        date(2022, 10, 7),
        # 2023
        date(2023, 1, 2),
        date(2023, 1, 23),
        date(2023, 1, 24),
        date(2023, 1, 25),
        date(2023, 1, 26),
        date(2023, 1, 27),
        date(2023, 4, 5),
        date(2023, 5, 1),
        date(2023, 5, 2),
        date(2023, 5, 3),
        date(2023, 6, 22),
        date(2023, 6, 23),
        date(2023, 9, 29),
        date(2023, 10, 2),
        date(2023, 10, 3),
        date(2023, 10, 4),
        date(2023, 10, 5),
        date(2023, 10, 6),
        # 2024
        date(2024, 1, 1),
        date(2024, 2, 9),
        date(2024, 2, 12),
        date(2024, 2, 13),
        date(2024, 2, 14),
        date(2024, 2, 15),
        date(2024, 2, 16),
        date(2024, 4, 4),
        date(2024, 4, 5),
        date(2024, 5, 1),
        date(2024, 5, 2),
        date(2024, 5, 3),
        date(2024, 6, 10),
        date(2024, 9, 16),
        date(2024, 9, 17),
        date(2024, 10, 1),
        date(2024, 10, 2),
        date(2024, 10, 3),
        date(2024, 10, 4),
        date(2024, 10, 7),
        # 2025
        date(2025, 1, 1),
        date(2025, 1, 28),
        date(2025, 1, 29),
        date(2025, 1, 30),
        date(2025, 1, 31),
        date(2025, 2, 3),
        date(2025, 2, 4),
        date(2025, 4, 4),
        date(2025, 5, 1),
        date(2025, 5, 2),
        date(2025, 5, 5),
        date(2025, 6, 2),
        date(2025, 10, 1),
        date(2025, 10, 2),
        date(2025, 10, 3),
        date(2025, 10, 6),
        date(2025, 10, 7),
        date(2025, 10, 8),
        # 2026
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 2, 16),
        date(2026, 2, 17),
        date(2026, 2, 18),
        date(2026, 2, 19),
        date(2026, 2, 20),
        date(2026, 4, 6),
        date(2026, 5, 1),
        date(2026, 5, 4),
        date(2026, 5, 5),
        date(2026, 6, 19),
        date(2026, 9, 25),
        date(2026, 10, 1),
        date(2026, 10, 2),
        date(2026, 10, 5),
        date(2026, 10, 6),
        date(2026, 10, 7),
        # 2027
        date(2027, 1, 1),
        date(2027, 2, 5),
        date(2027, 2, 8),
        date(2027, 2, 9),
        date(2027, 2, 10),
        date(2027, 2, 11),
        date(2027, 2, 12),
        date(2027, 4, 5),
        date(2027, 5, 3),
        date(2027, 5, 4),
        date(2027, 5, 5),
        date(2027, 6, 9),
        date(2027, 9, 15),
        date(2027, 10, 1),
        date(2027, 10, 4),
        date(2027, 10, 5),
        date(2027, 10, 6),
        date(2027, 10, 7),
        # 2028 (projected statutory window; update via dynamic overrides on official release)
        date(2028, 1, 3),
        date(2028, 1, 26),
        date(2028, 1, 27),
        date(2028, 1, 28),
        date(2028, 1, 31),
        date(2028, 2, 1),
        date(2028, 4, 4),
        date(2028, 5, 1),
        date(2028, 5, 2),
        date(2028, 5, 3),
        date(2028, 5, 29),
        date(2028, 10, 2),
        date(2028, 10, 3),
        date(2028, 10, 4),
        date(2028, 10, 5),
        date(2028, 10, 6),
    }

    # Hong Kong (HKEX) specific non-trading holidays (2021-2027)
    HKEX_HOLIDAYS_EXACT: set[date] = {
        # 2021
        date(2021, 4, 2),
        date(2021, 4, 5),
        date(2021, 4, 6),
        date(2021, 5, 19),
        date(2021, 7, 1),
        date(2021, 12, 27),
        # 2022
        date(2022, 4, 15),
        date(2022, 4, 18),
        date(2022, 5, 9),
        date(2022, 7, 1),
        date(2022, 12, 26),
        date(2022, 12, 27),
        # 2023
        date(2023, 4, 7),
        date(2023, 4, 10),
        date(2023, 5, 26),
        date(2023, 10, 23),
        date(2023, 12, 25),
        date(2023, 12, 26),
        # 2024
        date(2024, 3, 29),
        date(2024, 4, 1),
        date(2024, 5, 15),
        date(2024, 7, 1),
        date(2024, 10, 11),
        date(2024, 12, 25),
        date(2024, 12, 26),
        # 2025
        date(2025, 1, 1),
        date(2025, 1, 29),
        date(2025, 1, 30),
        date(2025, 1, 31),
        date(2025, 4, 4),
        date(2025, 4, 18),
        date(2025, 4, 21),
        date(2025, 5, 1),
        date(2025, 5, 5),
        date(2025, 7, 1),
        date(2025, 10, 1),
        date(2025, 10, 7),
        date(2025, 10, 29),
        date(2025, 12, 25),
        date(2025, 12, 26),
        # 2026
        date(2026, 1, 1),
        date(2026, 2, 17),
        date(2026, 2, 18),
        date(2026, 2, 19),
        date(2026, 4, 3),
        date(2026, 4, 6),
        date(2026, 4, 7),
        date(2026, 5, 1),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 1),
        date(2026, 10, 1),
        date(2026, 10, 19),
        date(2026, 12, 25),
        # 2027
        date(2027, 1, 1),
        date(2027, 2, 8),
        date(2027, 2, 9),
        date(2027, 3, 26),
        date(2027, 3, 29),
        date(2027, 4, 5),
        date(2027, 5, 13),
        date(2027, 6, 9),
        date(2027, 7, 1),
        date(2027, 9, 16),
        date(2027, 10, 1),
        date(2027, 10, 8),
        date(2027, 12, 27),
        date(2027, 12, 28),
        # 2028 (projected statutory window; update via dynamic overrides on official release)
        date(2028, 1, 26),
        date(2028, 1, 27),
        date(2028, 1, 28),
        date(2028, 4, 4),
        date(2028, 4, 14),
        date(2028, 4, 17),
        date(2028, 5, 1),
        date(2028, 5, 2),
        date(2028, 5, 29),
        date(2028, 7, 3),
        date(2028, 10, 2),
        date(2028, 10, 3),
        date(2028, 10, 26),
        date(2028, 12, 25),
        date(2028, 12, 26),
    }

    # Taiwan (TWSE) statutory market closures (2024-2028)
    TW_HOLIDAYS_EXACT: set[date] = {
        # 2024
        date(2024, 1, 1), date(2024, 2, 8), date(2024, 2, 9), date(2024, 2, 12),
        date(2024, 2, 13), date(2024, 2, 14), date(2024, 2, 28), date(2024, 4, 4),
        date(2024, 4, 5), date(2024, 5, 1), date(2024, 6, 10), date(2024, 9, 17),
        date(2024, 10, 10),
        # 2025
        date(2025, 1, 1), date(2025, 1, 27), date(2025, 1, 28), date(2025, 1, 29),
        date(2025, 1, 30), date(2025, 1, 31), date(2025, 2, 28), date(2025, 4, 3),
        date(2025, 4, 4), date(2025, 5, 1), date(2025, 5, 30), date(2025, 10, 6),
        date(2025, 10, 10),
        # 2026
        date(2026, 1, 1), date(2026, 2, 16), date(2026, 2, 17), date(2026, 2, 18),
        date(2026, 2, 19), date(2026, 2, 20), date(2026, 2, 27), date(2026, 4, 3),
        date(2026, 4, 6), date(2026, 5, 1), date(2026, 6, 19), date(2026, 9, 25),
        date(2026, 10, 9),
        # 2027
        date(2027, 1, 1), date(2027, 2, 4), date(2027, 2, 5), date(2027, 2, 8),
        date(2027, 2, 9), date(2027, 2, 10), date(2027, 3, 1), date(2027, 4, 5),
        date(2027, 4, 30), date(2027, 6, 9), date(2027, 9, 15), date(2027, 10, 11),
        # 2028
        date(2028, 1, 25), date(2028, 1, 26), date(2028, 1, 27), date(2028, 1, 28),
        date(2028, 1, 31), date(2028, 2, 28), date(2028, 4, 4), date(2028, 5, 1),
        date(2028, 5, 29), date(2028, 10, 3), date(2028, 10, 10),
    }

    # Korea (KRX) statutory market closures (2024-2028, incl. Dec 31 year-end close)
    KR_HOLIDAYS_EXACT: set[date] = {
        # 2024
        date(2024, 1, 1), date(2024, 2, 9), date(2024, 2, 12), date(2024, 3, 1),
        date(2024, 4, 10), date(2024, 5, 1), date(2024, 5, 6), date(2024, 5, 15),
        date(2024, 6, 6), date(2024, 8, 15), date(2024, 9, 16), date(2024, 9, 17),
        date(2024, 9, 18), date(2024, 10, 3), date(2024, 10, 9), date(2024, 12, 25),
        date(2024, 12, 31),
        # 2025
        date(2025, 1, 1), date(2025, 1, 28), date(2025, 1, 29), date(2025, 1, 30),
        date(2025, 3, 3), date(2025, 5, 1), date(2025, 5, 5), date(2025, 5, 6),
        date(2025, 6, 6), date(2025, 8, 15), date(2025, 10, 3), date(2025, 10, 6),
        date(2025, 10, 7), date(2025, 10, 8), date(2025, 10, 9), date(2025, 12, 25),
        date(2025, 12, 31),
        # 2026
        date(2026, 1, 1), date(2026, 2, 16), date(2026, 2, 17), date(2026, 2, 18),
        date(2026, 3, 2), date(2026, 5, 1), date(2026, 5, 5), date(2026, 5, 25),
        date(2026, 8, 17), date(2026, 9, 24), date(2026, 9, 25), date(2026, 10, 5),
        date(2026, 10, 9), date(2026, 12, 25), date(2026, 12, 31),
        # 2027
        date(2027, 1, 1), date(2027, 2, 5), date(2027, 2, 8), date(2027, 3, 1),
        date(2027, 5, 5), date(2027, 5, 13), date(2027, 8, 16), date(2027, 9, 14),
        date(2027, 9, 15), date(2027, 9, 16), date(2027, 10, 4), date(2027, 10, 11),
        date(2027, 12, 27), date(2027, 12, 31),
        # 2028
        date(2028, 1, 26), date(2028, 1, 27), date(2028, 1, 28), date(2028, 3, 1),
        date(2028, 5, 1), date(2028, 5, 2), date(2028, 5, 5), date(2028, 6, 6),
        date(2028, 8, 15), date(2028, 10, 2), date(2028, 10, 3), date(2028, 10, 4),
        date(2028, 10, 9), date(2028, 12, 25), date(2028, 12, 29),
    }

    TW_FIXED_ANNUAL_HOLIDAYS: set[tuple[int, int]] = {(1, 1), (2, 28), (5, 1), (10, 10)}
    KR_FIXED_ANNUAL_HOLIDAYS: set[tuple[int, int]] = {
        (1, 1), (3, 1), (5, 1), (5, 5), (6, 6), (8, 15), (10, 3), (10, 9), (12, 25), (12, 31)
    }

    # Source metadata & statutory coverage horizon (DQ-01).
    CALENDAR_METADATA: dict[Market, dict[str, Any]] = {
        Market.CN_A: {
            "source": "SSE/SZSE statutory + 2028 projection",
            "coverage_cutoff_year": 2028,
        },
        Market.CN_HK: {"source": "HKEX statutory + 2028 projection", "coverage_cutoff_year": 2028},
        Market.US: {"source": "NYSE/NASDAQ rule-based holidays", "coverage_cutoff_year": 2035},
        Market.TW: {"source": "TWSE statutory + 2028 projection", "coverage_cutoff_year": 2028},
        Market.JP: {"source": "JPX/TSE rule-based holidays", "coverage_cutoff_year": 2035},
        Market.KR: {"source": "KRX statutory + 2028 projection", "coverage_cutoff_year": 2028},
        Market.INDEX: {
            "source": "delegates to underlying index region",
            "coverage_cutoff_year": 2028,
        },
    }

    # Market-isolated recurring fixed annual closures (month, day).
    # Crucially, HKEX trades normally on CN_A Oct 2 / Oct 3 unless weekends or exact holidays.
    CN_A_FIXED_ANNUAL_HOLIDAYS: set[tuple[int, int]] = {
        (1, 1),  # New Year
        (5, 1),  # Labor Day
        (10, 1),  # National Day Golden Week start
        (10, 2),
        (10, 3),
    }
    HKEX_FIXED_ANNUAL_HOLIDAYS: set[tuple[int, int]] = {
        (1, 1),  # New Year's Day
        (5, 1),  # Labour Day
        (7, 1),  # HKSAR Establishment Day
        (10, 1),  # National Day (HK trades normally on Oct 2 & Oct 3)
        (12, 25),  # Christmas Day
        (12, 26),  # Boxing Day
    }
    FIXED_ANNUAL_HOLIDAYS = CN_A_FIXED_ANNUAL_HOLIDAYS

    _override_lock = threading.RLock()
    _dynamic_overrides: dict[Market, dict[date, bool]] = {}

    @classmethod
    def load_dynamic_overrides(
        cls,
        market: Market,
        overrides: dict[date, bool],
        *,
        replace: bool = True,
    ) -> None:
        """Load SQLite `trading_calendar` dynamic overrides into process-level cache."""
        with cls._override_lock:
            if replace or market not in cls._dynamic_overrides:
                cls._dynamic_overrides[market] = dict(overrides)
            else:
                cls._dynamic_overrides[market].update(overrides)

    @classmethod
    def clear_dynamic_overrides(cls, market: Market | None = None) -> None:
        """Clear dynamic calendar overrides for one market or all markets."""
        with cls._override_lock:
            if market is None:
                cls._dynamic_overrides.clear()
            else:
                cls._dynamic_overrides.pop(market, None)

    @classmethod
    def get_dynamic_overrides(cls, market: Market) -> dict[date, bool]:
        """Return a shallow snapshot of dynamic overrides loaded for `market`."""
        with cls._override_lock:
            return dict(cls._dynamic_overrides.get(market, {}))

    @classmethod
    def is_weekend(cls, d: date) -> bool:
        """Returns True if the date falls on Saturday (5) or Sunday (6)."""
        return d.weekday() >= 5

    @classmethod
    def _us_holidays_for_year(cls, year: int) -> set[date]:
        good_friday = _easter_sunday(year) - timedelta(days=2)
        hols: set[date] = {
            _observed_us(date(year, 1, 1)),
            _nth_weekday(year, 1, 0, 3),   # MLK Day
            _nth_weekday(year, 2, 0, 3),   # Presidents' Day
            good_friday,
            _last_weekday(year, 5, 0),     # Memorial Day
            _observed_us(date(year, 6, 19)),  # Juneteenth (since 2022)
            _observed_us(date(year, 7, 4)),   # Independence Day
            _nth_weekday(year, 9, 0, 1),   # Labor Day
            _nth_weekday(year, 11, 3, 4),  # Thanksgiving
            _observed_us(date(year, 12, 25)),  # Christmas
        }
        # Note: if Dec 31 is Friday (observed Jan 1 of next year), NYSE stays open per rule.
        next_ny = date(year + 1, 1, 1)
        if next_ny.weekday() == 5:
            hols.discard(date(year, 12, 31))
        if year < 2022:
            hols.discard(_observed_us(date(year, 6, 19)))
        return hols

    @classmethod
    def _jp_holidays_for_year(cls, year: int) -> set[date]:
        # Rule-based JPX/TSE closures (including Year-End Dec 31 - Jan 3 & substitute holidays).
        base: set[date] = {
            date(year, 1, 1), date(year, 1, 2), date(year, 1, 3),
            _nth_weekday(year, 1, 0, 2),   # Coming of Age Day
            date(year, 2, 11),             # National Foundation Day
            date(year, 2, 23),             # Emperor's Birthday (from 2020)
            date(year, 3, 20 if year % 4 in (0, 1) else 21),  # Vernal Equinox approx
            date(year, 4, 29),             # Showa Day
            date(year, 5, 3),              # Constitution Day
            date(year, 5, 4),              # Greenery Day
            date(year, 5, 5),              # Children's Day
            _nth_weekday(year, 7, 0, 3),   # Marine Day
            date(year, 8, 11),             # Mountain Day
            _nth_weekday(year, 9, 0, 3),   # Respect for the Aged Day
            date(year, 9, 22 if year % 4 == 0 else 23),  # Autumnal Equinox approx
            _nth_weekday(year, 10, 0, 2),  # Sports Day
            date(year, 11, 3),             # Culture Day
            date(year, 11, 23),            # Labor Thanksgiving Day
            date(year, 12, 31),            # Year-end TSE closure
        }
        # Substitute holiday (Furikae Kyujitsu): if a holiday falls on Sunday, next weekday closes.
        out = set(base)
        for h in sorted(base):
            if h.weekday() == 6:
                nxt = h + timedelta(days=1)
                while nxt in out:
                    nxt += timedelta(days=1)
                out.add(nxt)
        return out

    @classmethod
    def infer_market_for_index(cls, symbol: str | None) -> Market:
        """Resolve an index symbol (e.g. `HSI.HK`, `SPX.US`) to its actual trading calendar."""
        if not symbol:
            return Market.CN_A
        region = infer_listing_region(symbol)
        return {
            "CN": Market.CN_A,
            "HK": Market.CN_HK,
            "US": Market.US,
            "TW": Market.TW,
            "JP": Market.JP,
            "KR": Market.KR,
        }.get(region, Market.CN_A)

    @classmethod
    def get_calendar_metadata(cls, market: Market) -> dict[str, Any]:
        """Return source description and statutory coverage cutoff year for `market`."""
        meta = dict(cls.CALENDAR_METADATA.get(market, {}))
        meta.setdefault("source", "unknown")
        meta.setdefault("coverage_cutoff_year", 2027)
        return meta

    @classmethod
    def is_coverage_known(cls, d: date, market: Market = Market.CN_A) -> bool:
        """Return False when `d` lies beyond the statutory holiday coverage horizon."""
        cutoff = int(cls.get_calendar_metadata(market).get("coverage_cutoff_year", 2027))
        return d.year <= cutoff

    @classmethod
    def is_half_day(
        cls,
        d: date,
        market: Market = Market.CN_A,
        *,
        symbol: str | None = None,
    ) -> bool:
        """Return True on known exchange early-close / half-day sessions (e.g. US Dec 24)."""
        eff_market = cls.infer_market_for_index(symbol) if market == Market.INDEX else market
        if not cls.is_trading_day(d, eff_market):
            return False
        if eff_market == Market.US:
            if (d.month, d.day) in ((7, 3), (12, 24)):
                return True
            # Black Friday (day after 4th Thursday of November)
            thanksgiving = _nth_weekday(d.year, 11, 3, 4)
            return d == thanksgiving + timedelta(days=1)
        if eff_market == Market.CN_HK:
            return (d.month, d.day) in ((12, 24), (12, 31))
        return False

    @classmethod
    def is_trading_day(
        cls,
        d: date,
        market: Market = Market.CN_A,
        *,
        symbol: str | None = None,
    ) -> bool:
        """
        Check if `d` is a valid trading day for the given market.
        Resolves `Market.INDEX` using `symbol` region when supplied (DQ-01).
        """
        eff_market = (
            cls.infer_market_for_index(symbol) if (market == Market.INDEX and symbol) else market
        )

        with cls._override_lock:
            market_overrides = cls._dynamic_overrides.get(eff_market)
            if market_overrides is not None and d in market_overrides:
                return bool(market_overrides[d])
            if eff_market == Market.INDEX:
                cna_overrides = cls._dynamic_overrides.get(Market.CN_A)
                if cna_overrides is not None and d in cna_overrides:
                    return bool(cna_overrides[d])

        if cls.is_weekend(d):
            return False

        md = (d.month, d.day)
        if eff_market == Market.CN_HK:
            if md in cls.HKEX_FIXED_ANNUAL_HOLIDAYS:
                return False
            return d not in cls.HKEX_HOLIDAYS_EXACT

        if eff_market in (Market.CN_A, Market.INDEX):
            if md in cls.CN_A_FIXED_ANNUAL_HOLIDAYS:
                return False
            return d not in cls.CN_A_HOLIDAYS_EXACT

        if eff_market == Market.US:
            return d not in cls._us_holidays_for_year(d.year)

        if eff_market == Market.TW:
            if md in cls.TW_FIXED_ANNUAL_HOLIDAYS:
                return False
            return d not in cls.TW_HOLIDAYS_EXACT

        if eff_market == Market.JP:
            return d not in cls._jp_holidays_for_year(d.year)

        if eff_market == Market.KR:
            if md in cls.KR_FIXED_ANNUAL_HOLIDAYS:
                return False
            return d not in cls.KR_HOLIDAYS_EXACT

        return True

    @classmethod
    def prev_trading_day(
        cls,
        d: date,
        market: Market = Market.CN_A,
        *,
        symbol: str | None = None,
    ) -> date:
        cur = d - timedelta(days=1)
        for _ in range(30):
            if cls.is_trading_day(cur, market, symbol=symbol):
                return cur
            cur -= timedelta(days=1)
        return cur

    @classmethod
    def next_trading_day(
        cls,
        d: date,
        market: Market = Market.CN_A,
        *,
        symbol: str | None = None,
    ) -> date:
        cur = d + timedelta(days=1)
        for _ in range(30):
            if cls.is_trading_day(cur, market, symbol=symbol):
                return cur
            cur += timedelta(days=1)
        return cur

    @classmethod
    def is_likely_trading_day(cls, d: date) -> bool:
        """Backward-compatible helper for general trading day check (defaults to CN_A)."""
        return cls.is_trading_day(d, Market.CN_A)

    @classmethod
    def get_expected_trading_days(
        cls,
        start: date,
        end: date,
        market: Market = Market.CN_A,
    ) -> list[date]:
        """Generate list of expected trading days between start and end (inclusive)."""
        days: list[date] = []
        cur = start
        while cur <= end:
            if cls.is_trading_day(cur, market):
                days.append(cur)
            cur += timedelta(days=1)
        return days
