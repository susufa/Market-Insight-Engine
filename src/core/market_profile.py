"""
src/core/market_profile.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Global multi-market registry (`MarketProfile`), strict exchange-based listing region
classification, symbol normalization, index-vs-stock disambiguation, and cross-timezone
exchange trade-date helpers.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from core.security import validate_symbol

logger = logging.getLogger("core.market_profile")

ListingRegion = Literal["CN", "HK", "US", "TW", "JP", "KR"]


@dataclass(frozen=True, slots=True)
class MarketProfile:
    """Immutable metadata contract describing a supported listing market/region."""

    region: ListingRegion
    name_zh_cn: str
    name_zh_tw: str
    name_en: str
    currency: str
    currency_symbol: str
    timezone: str
    default_color_scheme: Literal["CN", "INTL"]
    exchanges: tuple[str, ...]
    suffixes: tuple[str, ...]
    trading_sessions: str
    price_limit_rule: str
    live_supported: bool = False
    close_hour: int = 15
    close_minute: int = 0

    def zoneinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


MARKET_PROFILES: dict[ListingRegion, MarketProfile] = {
    "CN": MarketProfile(
        region="CN",
        name_zh_cn="中国内地",
        name_zh_tw="中國內地",
        name_en="China Mainland",
        currency="CNY",
        currency_symbol="¥",
        timezone="Asia/Shanghai",
        default_color_scheme="CN",
        exchanges=("SSE", "SZSE", "BSE"),
        suffixes=("SH", "SZ", "BJ"),
        trading_sessions="09:30-11:30, 13:00-15:00",
        price_limit_rule="主板 ±10% / 科创·创业 ±20% / 北交 ±30% / ST ±5%",
        live_supported=True,
    ),
    "HK": MarketProfile(
        region="HK",
        name_zh_cn="中国香港",
        name_zh_tw="中國香港",
        name_en="Hong Kong",
        currency="HKD",
        currency_symbol="HK$",
        timezone="Asia/Hong_Kong",
        default_color_scheme="INTL",
        exchanges=("HKEX",),
        suffixes=("HK",),
        trading_sessions="09:30-12:00, 13:00-16:00",
        price_limit_rule="无涨跌停限制（设冷静期机制 VCM）",
        live_supported=True,
        close_hour=16,
        close_minute=0,
    ),
    "US": MarketProfile(
        region="US",
        name_zh_cn="美国",
        name_zh_tw="美國",
        name_en="United States",
        currency="USD",
        currency_symbol="$",
        timezone="America/New_York",
        default_color_scheme="INTL",
        exchanges=("NYSE", "NASDAQ"),
        suffixes=("US", "NASDAQ", "NYSE", "N", "O"),
        trading_sessions="09:30-16:00 ET (EDT/EST auto)",
        price_limit_rule="无涨跌停限制（设三级大盘熔断与 LULD 波动带）",
        live_supported=True,
        close_hour=16,
        close_minute=0,
    ),
    "TW": MarketProfile(
        region="TW",
        name_zh_cn="中国台湾",
        name_zh_tw="中國台灣",
        name_en="Taiwan",
        currency="TWD",
        currency_symbol="NT$",
        timezone="Asia/Taipei",
        default_color_scheme="INTL",
        exchanges=("TWSE", "TPEX"),
        suffixes=("TW", "TWO"),
        trading_sessions="09:00-13:30",
        price_limit_rule="±10% 涨跌停限制",
        live_supported=True,
        close_hour=13,
        close_minute=30,
    ),
    "JP": MarketProfile(
        region="JP",
        name_zh_cn="日本",
        name_zh_tw="日本",
        name_en="Japan",
        currency="JPY",
        currency_symbol="¥",
        timezone="Asia/Tokyo",
        default_color_scheme="INTL",
        exchanges=("TSE",),
        suffixes=("T",),
        trading_sessions="09:00-11:30, 12:30-15:30",
        price_limit_rule="按股价档位分级设限（Price Limits by Tick Band）",
        live_supported=True,
        close_hour=15,
        close_minute=30,
    ),
    "KR": MarketProfile(
        region="KR",
        name_zh_cn="韩国",
        name_zh_tw="韓國",
        name_en="South Korea",
        currency="KRW",
        currency_symbol="₩",
        timezone="Asia/Seoul",
        default_color_scheme="INTL",
        exchanges=("KRX",),
        suffixes=("KS", "KQ"),
        trading_sessions="09:00-15:30",
        price_limit_rule="±30% 涨跌停限制",
        live_supported=True,
        close_hour=15,
        close_minute=30,
    ),
}

_SUFFIX_TO_REGION: dict[str, ListingRegion] = {
    "SH": "CN",
    "SZ": "CN",
    "BJ": "CN",
    "HK": "HK",
    "TW": "TW",
    "TWO": "TW",
    "T": "JP",
    "JP": "JP",
    "KS": "KR",
    "KQ": "KR",
    "KR": "KR",
    "US": "US",
    "NASDAQ": "US",
    "NYSE": "US",
    "N": "US",
    "O": "US",
}

_SUFFIX_TO_EXCHANGE: dict[str, str] = {
    "SH": "SSE",
    "SZ": "SZSE",
    "BJ": "BSE",
    "HK": "HKEX",
    "TW": "TWSE",
    "TWO": "TPEX",
    "T": "TSE",
    "JP": "TSE",
    "KS": "KRX",
    "KQ": "KRX",
    "KR": "KRX",
    "US": "US",
    "NASDAQ": "NASDAQ",
    "NYSE": "NYSE",
    "N": "NYSE",
    "O": "NASDAQ",
    "INDEX": "INDEX",
}

_REGION_DEFAULT_SUFFIX: dict[ListingRegion, str] = {
    "CN": "SZ",
    "HK": "HK",
    "US": "US",
    "TW": "TW",
    "JP": "T",
    "KR": "KS",
}

_CANONICAL_INDEX_SYMBOLS: frozenset[str] = frozenset(
    {
        "000001.SH",
        "000016.SH",
        "000300.SH",
        "000688.SH",
        "000852.SH",
        "000905.SH",
        "399001.SZ",
        "399005.SZ",
        "399006.SZ",
        "899050.BJ",
        "HSI.HK",
        "HSCEI.HK",
        "HSTECH.HK",
        "SPX.US",
        "NDX.US",
        "DJI.US",
        "IXIC.US",
        "RUT.US",
        "N225.JP",
        "TOPX.JP",
        "N225.T",
        "KS11.KR",
        "KQ11.KR",
        "KS11.KS",
        "TWII.TW",
        "TAIEX.TW",
    }
)

# Minimum plausible index levels used to detect poisoned stock-scale records (e.g. 000001.SZ=12.02)
MAJOR_INDEX_MIN_PLAUSIBLE_PRICE: dict[str, float] = {
    "000001.SH": 500.0,
    "000016.SH": 500.0,
    "000300.SH": 500.0,
    "000688.SH": 200.0,
    "000852.SH": 500.0,
    "000905.SH": 500.0,
    "399001.SZ": 1000.0,
    "399006.SZ": 300.0,
    "HSI.HK": 2000.0,
    "SPX.US": 500.0,
    "TWII.TW": 2000.0,
    "N225.JP": 5000.0,
    "TOPX.JP": 500.0,
    "KS11.KR": 500.0,
    "KQ11.KR": 200.0,
}


# Canonical market-provider compatibility matrix shared across routing & acquisition
KNOWN_PROVIDER_IDS: tuple[str, ...] = (
    "baostock",
    "akshare",
    "yahoo",
    "stooq",
    "tushare",
    "custom",
)
SUPPORTED_ROUTING_MARKETS: tuple[str, ...] = ("CN", "US", "HK", "TW", "JP", "KR")
DEFAULT_MARKET_ROUTING: dict[str, tuple[str, ...]] = {
    "CN": ("baostock", "akshare", "tushare", "yahoo", "custom"),
    "US": ("yahoo", "akshare", "stooq", "custom"),
    "HK": ("yahoo", "akshare", "custom"),
    "TW": ("yahoo", "stooq", "custom"),
    "JP": ("yahoo", "stooq", "custom"),
    "KR": ("yahoo", "stooq", "custom"),
}


def is_provider_compatible_with_market(
    region: str,
    provider_id: str,
    *,
    is_index: bool = False,
) -> bool:
    """Return True if `provider_id` is compatible with listing `region` (and index flag)."""
    mkt = str(region or "").strip().upper()
    pid = str(provider_id or "").strip().lower()
    if mkt in ("TW", "JP", "KR") and pid in ("baostock", "akshare"):
        return False
    if mkt == "US" and is_index and pid in ("baostock", "akshare"):
        return False
    return not (mkt != "CN" and pid == "baostock")


def filter_compatible_providers(
    region: str,
    provider_ids: Sequence[str],
    *,
    is_index: bool = False,
) -> list[str]:
    """Deduplicate and filter `provider_ids` by market compatibility."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in provider_ids:
        pid = str(raw or "").strip().lower()
        if not pid or pid in seen:
            continue
        if is_provider_compatible_with_market(region, pid, is_index=is_index):
            seen.add(pid)
            out.append(pid)
    return out


def resolve_market_provider_order(
    region: str,
    configured_route: Sequence[str] | None = None,
    base_priority: Sequence[str] | None = None,
    *,
    is_index: bool = False,
) -> list[str]:
    """Build ordered, compatible provider failover list for a region/asset class."""
    mkt = str(region or "CN").strip().upper()
    default_tuple = DEFAULT_MARKET_ROUTING.get(mkt, DEFAULT_MARKET_ROUTING["US"])
    if mkt in ("TW", "JP", "KR"):
        fallback = [*default_tuple, "mock"]
        seed = filter_compatible_providers(mkt, configured_route or (), is_index=is_index)
        seed = seed or list(fallback)
        return seed + [p for p in fallback if p not in seed]
    if mkt == "US" and is_index:
        us_idx_default = ["yahoo", "stooq", "custom"]
        seed = filter_compatible_providers(mkt, configured_route or (), is_index=True)
        seed = seed or list(us_idx_default)
        extras = filter_compatible_providers(
            mkt, [*us_idx_default, *(base_priority or ())], is_index=True
        )
        return seed + [p for p in extras if p not in seed]
    seed = filter_compatible_providers(mkt, configured_route or (), is_index=is_index)
    seed = seed or list(default_tuple)
    extras = filter_compatible_providers(
        mkt, [*default_tuple, *(base_priority or ())], is_index=is_index
    )
    return seed + [p for p in extras if p not in seed]


def get_market_profile(region: str) -> MarketProfile:
    """Lookup MarketProfile by canonical region code (raises ValueError on unknown)."""
    key = str(region or "").strip().upper()
    if key in MARKET_PROFILES:
        return MARKET_PROFILES[key]
    raise ValueError(f"Unsupported listing region: {region!r}")


def list_market_profiles() -> list[MarketProfile]:
    """Return ordered list of all registered global MarketProfiles."""
    return [MARKET_PROFILES[k] for k in ("CN", "HK", "TW", "JP", "KR", "US")]


def infer_listing_region(
    symbol: str,
    market: object | None = None,
) -> ListingRegion:
    """
    Determine listing region strictly by the security's actual listing exchange.
    US-listed Chinese ADRs (`BABA.US`, `PDD.US`, `JD.NASDAQ`) always classify as `US`.
    """
    upper = str(symbol or "").strip().upper()
    if "." in upper:
        suffix = upper.rsplit(".", 1)[-1]
        if suffix in _SUFFIX_TO_REGION:
            return _SUFFIX_TO_REGION[suffix]
    mkt_str = getattr(market, "value", market)
    mkt_norm = str(mkt_str or "").strip().upper()
    if mkt_norm == "US":
        return "US"
    if mkt_norm == "CN_HK":
        return "HK"
    if mkt_norm in ("TW", "JP", "KR", "HK", "CN"):
        return mkt_norm  # type: ignore[return-value]
    return "CN"


def infer_exchange_code(symbol: str) -> str:
    """Resolve standardized exchange code (`SSE`/`SZSE`/`BSE`/`HKEX`/`US`/`TWSE`/`TSE`/`KRX`)."""
    upper = str(symbol or "").strip().upper()
    if "." in upper:
        suffix = upper.rsplit(".", 1)[-1]
        if suffix in _SUFFIX_TO_EXCHANGE:
            return _SUFFIX_TO_EXCHANGE[suffix]
    region = infer_listing_region(upper)
    if region == "CN":
        if upper.startswith("6"):
            return "SSE"
        if upper.startswith(("4", "8", "92")):
            return "BSE"
        return "SZSE"
    return MARKET_PROFILES[region].exchanges[0]


def normalize_symbol(raw: str, default_region: str | None = None) -> str:
    """
    Normalize prefixed, suffixed, or bare security codes into canonical `CODE.EXCHANGE`.

    Examples:
    - `sh000001` -> `000001.SH`
    - `sz000001` -> `000001.SZ`
    - `AAPL.NASDAQ` -> `AAPL.US`
    - `BABA` (`default_region='US'`) -> `BABA.US`
    """
    text = str(raw or "").strip().upper()
    if not text:
        return validate_symbol(text)

    prefix_match = re.fullmatch(r"(SH|SZ|BJ)[._-]?(\d{6})", text)
    if prefix_match:
        return validate_symbol(f"{prefix_match.group(2)}.{prefix_match.group(1)}")

    if "." in text:
        stem, sfx = text.rsplit(".", 1)
        if sfx in ("NASDAQ", "NYSE", "N", "O"):
            return validate_symbol(f"{stem}.US")
        return validate_symbol(f"{stem}.{sfx}")

    if default_region:
        reg = get_market_profile(default_region).region
        if reg == "CN":
            if re.fullmatch(r"6\d{5}", text):
                return validate_symbol(f"{text}.SH")
            if re.fullmatch(r"(4|8|92)\d{4,5}", text):
                return validate_symbol(f"{text}.BJ")
            if re.fullmatch(r"\d{6}", text):
                return validate_symbol(f"{text}.SZ")
        return validate_symbol(f"{text}.{_REGION_DEFAULT_SUFFIX[reg]}")

    if re.fullmatch(r"6\d{5}", text):
        return validate_symbol(f"{text}.SH")
    if re.fullmatch(r"(00|30|20)\d{4}", text):
        return validate_symbol(f"{text}.SZ")
    if re.fullmatch(r"(4|8|92)\d{4,5}", text):
        return validate_symbol(f"{text}.BJ")
    if re.fullmatch(r"\d{5}", text):
        return validate_symbol(f"{text}.HK")
    return validate_symbol(text)


def is_index_symbol(symbol: str, asset_type: str | None = None) -> bool:
    """
    Strictly distinguish benchmark indices from equities sharing the same 6-digit code
    (e.g., `000001.SH` Shanghai Composite [True] vs `000001.SZ` Ping An Bank [False]).
    """
    upper = str(symbol or "").strip().upper()
    if not upper:
        return False

    # Hard-lock canonical collision pair before asset_type overrides
    if upper == "000001.SH":
        return True
    if upper == "000001.SZ":
        return str(asset_type or "").strip().lower() == "index"

    if str(asset_type or "").strip().lower() == "index":
        return True
    if upper in _CANONICAL_INDEX_SYMBOLS or upper.endswith(".INDEX"):
        return True

    if "." in upper:
        code, ex = upper.rsplit(".", 1)
        # On SSE, 000xxx are always indices (equities are 60x/68x/90x)
        if ex == "SH" and re.fullmatch(r"000\d{3}", code):
            return True
        if ex == "SZ" and re.fullmatch(r"399\d{3}", code):
            return True
        if ex == "BJ" and re.fullmatch(r"899\d{3}", code):
            return True

    return False


def to_exchange_trade_date(ts: datetime | str, region: str) -> str:
    """
    Convert a UTC/aware/ISO timestamp to `YYYY-MM-DD` in the target exchange timezone.
    Handles US Daylight Saving Time (EDT UTC-4) and Standard Time (EST UTC-5) automatically.
    """
    profile = get_market_profile(region)
    if isinstance(ts, str):
        raw = ts.strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(raw)
        dt = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    elif isinstance(ts, datetime):
        dt = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
    else:
        raise TypeError(f"Unsupported timestamp type for trade-date conversion: {type(ts)!r}")
    return dt.astimezone(profile.zoneinfo()).strftime("%Y-%m-%d")


DEFAULT_REGION_BENCHMARK_MAP: dict[str, str] = {
    "CN": "000001.SH",
    "CN_A": "000001.SH",
    "HK": "HSI.HK",
    "CN_HK": "HSI.HK",
    "US": "SPX.US",
    "TW": "TWII.TW",
    "JP": "N225.JP",
    "KR": "KS11.KR",
}


def get_default_benchmark_symbol(region: str | None) -> str:
    """Return canonical default benchmark index symbol for a market region."""
    key = str(region or "CN").strip().upper()
    return DEFAULT_REGION_BENCHMARK_MAP.get(key, "000001.SH")


def check_index_price_plausibility(symbol: str, prices: Sequence[float]) -> bool:
    """
    Detect obvious stock-scale prices stored under an index symbol (e.g. 000001.SH < 500).
    Returns True if plausible, False if anomalous (and emits a clear WARNING).
    """
    upper = str(symbol or "").strip().upper()
    floor = MAJOR_INDEX_MIN_PLAUSIBLE_PRICE.get(upper)
    if floor is None or not prices:
        return True
    min_px = min(float(p) for p in prices)
    if min_px < floor:
        logger.warning(
            "Index price scale anomaly detected for %s: min close %.2f < %.1f "
            "(likely stock/index collision — re-fetch with overwrite recommended).",
            upper,
            min_px,
            floor,
        )
        return False
    return True
