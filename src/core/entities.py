"""
core/entities.py
~~~~~~~~~~~~~~~~
Canonical domain entities for Market Insight Engine.

These are the ONLY representations allowed to cross module boundaries.
Adapters must convert external data into these types BEFORE passing data
to any storage, analysis, or model layer.

Design rules
------------
- All monetary / price fields are plain Python `float` (no Decimal) for
  vectorised computation efficiency.  Precision is validated on ingestion.
- Timestamps are always timezone-aware UTC internally; display conversion
  to local market timezone is a presentation concern.
- Never add external-library-specific types here (no pandas, polars, torch).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from core.exceptions import InvalidRequestError
from core.market_profile import (
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
    is_index_symbol,
)
from core.security import validate_symbol

# =========================================================================== #
# Enumerations
# =========================================================================== #


class Market(StrEnum):
    """Supported markets (expand as needed)."""

    CN_A = "CN_A"  # China A-share (SSE + SZSE)
    CN_HK = "CN_HK"  # Hong Kong (HKEX)
    US = "US"  # United States (NYSE / NASDAQ)
    TW = "TW"  # Taiwan (TWSE / TPEx)
    JP = "JP"  # Japan (TSE)
    KR = "KR"  # South Korea (KRX / KOSDAQ)
    INDEX = "INDEX"  # Cross-market index bucket


ListingRegion = Literal["CN", "HK", "TW", "JP", "KR", "US"]

_EXCHANGE_SUFFIX_REGION: dict[str, ListingRegion] = {
    "SH": "CN",
    "SZ": "CN",
    "BJ": "CN",
    "HK": "HK",
    "TW": "TW",
    "TWO": "TW",
    "T": "JP",
    "KS": "KR",
    "KQ": "KR",
    "US": "US",
    "NASDAQ": "US",
    "NYSE": "US",
    "N": "US",
    "O": "US",
}


def classify_listing_region(
    symbol: str,
    market: Market | str | None = None,
) -> ListingRegion:
    """Classify a security into one of 6 regions strictly by listing exchange."""
    upper = str(symbol or "").strip().upper()
    if "." in upper:
        suffix = upper.rsplit(".", 1)[-1]
        if suffix in _EXCHANGE_SUFFIX_REGION:
            return _EXCHANGE_SUFFIX_REGION[suffix]
    mkt_val = market.value if isinstance(market, Market) else str(market or "").strip().upper()
    if mkt_val == "US":
        return "US"
    if mkt_val == "CN_HK":
        return "HK"
    return "CN"


class AssetType(StrEnum):
    STOCK = "stock"
    INDEX = "index"
    ETF = "etf"
    FUND = "fund"
    SECTOR = "sector"  # Industry / concept sector aggregate


class AdjustType(StrEnum):
    """Price adjustment (复权) type."""

    NONE = "none"  # 不复权 – raw historical prices
    QFQ = "qfq"  # 前复权 – forward-adjusted (most recent price as anchor)
    HFQ = "hfq"  # 后复权 – backward-adjusted (IPO price as anchor)


class DataOrigin(StrEnum):
    """Data provenance and authenticity origin."""

    REAL_PROVIDER = "real_provider"  # Directly from authenticated market data provider
    MANUAL_IMPORT = "manual_import"  # Manually imported verified historical data
    SYNTHETIC_TEST = "synthetic_test"  # Explicitly generated synthetic / mock data for tests
    UNKNOWN = "unknown"  # Unverified / indeterminate origin


def parse_data_origin(raw_val: object) -> DataOrigin:
    txt = str(raw_val or "unknown").strip()
    if txt.startswith("DataOrigin."):
        txt = txt.split(".", 1)[1].lower()
    try:
        return DataOrigin(txt)
    except ValueError:
        return DataOrigin.UNKNOWN


class Timeframe(StrEnum):
    """Bar / K-line aggregation frequency."""

    D1 = "1d"
    W1 = "1w"
    MN1 = "1M"
    Q1 = "1Q"
    Y1 = "1Y"
    # Intraday minute-level contracts (on-demand 0.6.x expansion)
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    M60 = "60m"
    H1 = "1h"

    def is_intraday(self) -> bool:
        """Return True when this timeframe represents sub-daily bars."""
        return self in INTRADAY_TIMEFRAMES


INTRADAY_TIMEFRAMES: frozenset[Timeframe] = frozenset(
    {
        Timeframe.M1,
        Timeframe.M5,
        Timeframe.M15,
        Timeframe.M30,
        Timeframe.M60,
        Timeframe.H1,
    }
)


class ListingStatus(StrEnum):
    LISTED = "listed"
    DELISTED = "delisted"
    SUSPENDED = "suspended"
    UNKNOWN = "unknown"


class DataQualityStatus(StrEnum):
    PASS = "PASS"  # Passed all quality checks → Production zone
    WARNING = "WARNING"  # Minor issues; usable with caveats
    REJECT = "REJECT"  # Fatal issues → Quarantine zone


# =========================================================================== #
# Core Domain Entities
# =========================================================================== #


_KNOWN_SECURITY_ENGLISH_MAP: dict[str, tuple[str, str, str]] = {
    "600519.SH": ("Kweichow Moutai", "gzmt", "白酒"),
    "000858.SZ": ("Wuliangye", "wly", "白酒"),
    "601318.SH": ("Ping An", "zgpa", "金融保险"),
    "600036.SH": ("China Merchants Bank", "zsyh", "银行"),
    "300750.SZ": ("CATL", "ndsd", "新能源"),
    "000001.SZ": ("Ping An Bank", "payh", "银行"),
    "000333.SZ": ("Midea Group", "mdjt", "家电"),
    "002594.SZ": ("BYD", "byd", "新能源汽车"),
    "00700.HK": ("Tencent", "txkg", "互联网"),
    "0700.HK": ("Tencent", "txkg", "互联网"),
    "09988.HK": ("Alibaba", "albb", "电商云计算"),
    "000001.SH": ("SSE Composite", "szzs", "宽基指数"),
    "399001.SZ": ("SZSE Component", "szcz", "宽基指数"),
}

_GBK_PINYIN_CUTOFFS: tuple[tuple[int, str], ...] = (
    (0xB0C5, "a"),
    (0xB2C1, "b"),
    (0xB4EE, "c"),
    (0xB6EA, "d"),
    (0xB7A2, "e"),
    (0xB8C1, "f"),
    (0xB9FE, "g"),
    (0xBBF7, "h"),
    (0xBFA6, "j"),
    (0xC0AC, "k"),
    (0xC2E8, "l"),
    (0xC4C3, "m"),
    (0xC5B6, "n"),
    (0xC5BE, "o"),
    (0xC6DA, "p"),
    (0xC8BB, "q"),
    (0xC8F6, "r"),
    (0xCBFA, "s"),
    (0xCDDA, "t"),
    (0xCEF4, "w"),
    (0xD1B9, "x"),
    (0xD4D1, "y"),
    (0xD7FA, "z"),
)


def compute_pinyin_initials(name: str, symbol: str = "") -> str:
    """Compute lowercase Pinyin / ASCII initials for instant fuzzy security lookup."""
    sym_upper = symbol.upper().strip()
    if sym_upper in _KNOWN_SECURITY_ENGLISH_MAP:
        return _KNOWN_SECURITY_ENGLISH_MAP[sym_upper][1]
    out: list[str] = []
    for ch in name.strip():
        if ch.isascii():
            if ch.isalnum():
                out.append(ch.lower())
            continue
        try:
            raw = ch.encode("gbk")
        except UnicodeEncodeError:
            continue
        if len(raw) == 2:
            code = (raw[0] << 8) + raw[1]
            if 0xB0A1 <= code <= 0xD7F9:
                letter = "z"
                for cutoff, py in _GBK_PINYIN_CUTOFFS:
                    if code < cutoff:
                        letter = py
                        break
                out.append(letter)
    return "".join(out) or sym_upper.split(".", 1)[0].lower()


def infer_security_en_name(name: str, symbol: str, en_name: str = "") -> str:
    """Provide clean English name/abbreviation fallback when upstream omits en_name."""
    if en_name.strip():
        return en_name.strip()
    sym_upper = symbol.upper().strip()
    if sym_upper in _KNOWN_SECURITY_ENGLISH_MAP:
        return _KNOWN_SECURITY_ENGLISH_MAP[sym_upper][0]
    if all(ord(ch) < 128 for ch in name.strip()) and name.strip():
        return name.strip()
    return sym_upper.split(".", 1)[0]


def infer_security_industry(symbol: str, industry: str = "") -> str:
    """Return supplied industry tag or known canonical fallback."""
    if industry.strip():
        return industry.strip()
    sym_upper = symbol.upper().strip()
    if sym_upper in _KNOWN_SECURITY_ENGLISH_MAP:
        return _KNOWN_SECURITY_ENGLISH_MAP[sym_upper][2]
    return ""


class Security(BaseModel):
    """Canonical representation of a listed security / index / sector."""

    model_config = {"frozen": True}

    symbol: str = Field(
        ...,
        description="Normalised symbol, e.g. '600519.SH', '0700.HK', 'AAPL.US'",
        min_length=1,
        max_length=20,
    )
    name: str = Field(..., description="Human-readable display name", min_length=1)
    en_name: str = Field(default="", description="English name or ticker abbreviation")
    pinyin_initials: str = Field(default="", description="Lowercase Pinyin initials for lookup")
    industry: str = Field(default="", description="Industry classification label")
    market: Market
    asset_type: AssetType
    listing_status: ListingStatus = ListingStatus.UNKNOWN
    listed_date: datetime | None = None
    delisted_date: datetime | None = None
    currency: str = Field(default="CNY", min_length=3, max_length=3)
    region: str = Field(default="", description="Exchange listing region: CN/HK/US/TW/JP/KR")
    exchange: str = Field(default="", description="Primary exchange code: SSE/SZSE/BSE/HKEX/US/...")

    @model_validator(mode="after")
    def populate_search_metadata(self) -> Security:
        if not self.en_name.strip():
            object.__setattr__(self, "en_name", infer_security_en_name(self.name, self.symbol))
        if not self.pinyin_initials.strip():
            object.__setattr__(
                self, "pinyin_initials", compute_pinyin_initials(self.name, self.symbol)
            )
        if not self.industry.strip():
            inferred_ind = infer_security_industry(self.symbol)
            if inferred_ind:
                object.__setattr__(self, "industry", inferred_ind)
        resolved_region = (
            self.region.strip().upper()
            if self.region.strip()
            else infer_listing_region(self.symbol, self.market.value)
        )
        object.__setattr__(self, "region", resolved_region)
        if not self.exchange.strip():
            object.__setattr__(self, "exchange", infer_exchange_code(self.symbol))
        if "currency" not in self.model_fields_set and resolved_region != "CN":
            object.__setattr__(self, "currency", get_market_profile(resolved_region).currency)
        return self

    @field_validator("symbol")
    @classmethod
    def symbol_uppercase(cls, v: str) -> str:
        try:
            return validate_symbol(v)
        except InvalidRequestError as exc:
            raise ValueError(str(exc)) from exc

    @property
    def is_index(self) -> bool:
        return is_index_symbol(self.symbol, self.asset_type.value)


class MarketBar(BaseModel):
    """
    A single OHLCV bar (K-line) in canonical form.

    Storage invariant: the bottom-layer Parquet store ONLY holds
    adj_type=NONE (raw / unadjusted) bars.  Adjusted series are
    computed dynamically from AdjustmentEvent records at query time.
    """

    model_config = {"frozen": True}

    # Identity
    symbol: str
    timeframe: Timeframe
    adj_type: AdjustType = AdjustType.NONE

    # Time  (UTC, timezone-aware)
    ts: datetime = Field(..., description="Bar open timestamp in UTC")

    # OHLCV
    open: float = Field(..., gt=0, description="Opening price")
    high: float = Field(..., gt=0, description="Highest price")
    low: float = Field(..., gt=0, description="Lowest price")
    close: float = Field(..., gt=0, description="Closing price")
    volume: float = Field(..., ge=0, description="Volume in shares / contracts")
    amount: float = Field(..., ge=0, description="Turnover in currency units")

    # Provenance
    source_id: str = Field(..., description="Adapter identifier, e.g. 'akshare'")
    data_origin: DataOrigin = Field(
        default=DataOrigin.UNKNOWN,
        description="Authenticity origin (real_provider, manual_import, synthetic_test, unknown)",
    )
    source_interface: str = Field(
        default="",
        description="Underlying API or interface name, e.g. 'akshare:stock_zh_a_daily'",
    )
    checksum: str = Field(
        default="",
        description="Payload or record SHA-256 fingerprint for auditability",
    )
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("symbol")
    @classmethod
    def validate_bar_symbol(cls, v: str) -> str:
        try:
            return validate_symbol(v)
        except InvalidRequestError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("ts", "fetched_at", mode="before")
    @classmethod
    def ensure_utc(cls, v: datetime | str) -> datetime:
        if isinstance(v, str):
            raw = v.strip().replace("Z", "+00:00")
            parsed = datetime.fromisoformat(raw)
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        if v.tzinfo is None:
            raise ValueError("Datetime must be timezone-aware (UTC required).")
        return v.astimezone(UTC)

    @model_validator(mode="after")
    def validate_ohlc_geometry(self) -> MarketBar:
        """
        Geometric and volume consistency checks:
        1. High ≥ max(Open, Close) and Low ≤ min(Open, Close).
        2. When volume == 0 (e.g. halted/suspended trading session):
           - Turnover amount must also be 0.
           - Open == High == Low == Close (no price variation possible with zero trades).
        """
        if self.high < max(self.open, self.close):
            raise ValueError(
                f"High ({self.high}) must be ≥ max(open, close) ({max(self.open, self.close)})"
            )
        if self.low > min(self.open, self.close):
            raise ValueError(
                f"Low ({self.low}) must be ≤ min(open, close) ({min(self.open, self.close)})"
            )
        if self.volume == 0:
            if self.amount != 0:
                raise ValueError(
                    f"Turnover amount must be 0 when volume is 0, got amount={self.amount}"
                )
            if not (self.open == self.high == self.low == self.close):
                raise ValueError(
                    f"When volume is 0 (e.g. halted/suspended), Open, High, Low, and Close "
                    f"must be identical, got O={self.open}, H={self.high}, "
                    f"L={self.low}, C={self.close}"
                )
        return self


class AdjustmentEvent(BaseModel):
    """
    A corporate action that affects the price series (ex-dividend / split).
    Used to dynamically compute QFQ / HFQ series without mutating raw bars.
    """

    model_config = {"frozen": True}

    symbol: str
    ex_date: datetime  # Ex-right / ex-dividend date (UTC midnight)
    # Cash dividend per share (in security's currency)
    cash_dividend: float = Field(default=0.0, ge=0)
    # Bonus shares ratio (e.g. 0.5 means 5 bonus shares per 10 held)
    bonus_ratio: float = Field(default=0.0, ge=0)
    # Rights issue ratio and price
    rights_ratio: float = Field(default=0.0, ge=0)
    rights_price: float = Field(default=0.0, ge=0)
    source_id: str = ""


# =========================================================================== #
# Data Quality
# =========================================================================== #


class QualityViolation(BaseModel):
    """A single rule violation found during data quality checks."""

    rule: str  # e.g. "OHLC_GEOMETRY", "DUPLICATE_DATE"
    severity: DataQualityStatus
    description: str
    affected_rows: int = 0


class DataQualityReport(BaseModel):
    """Aggregated quality assessment for a batch of bars."""

    id: UUID = Field(default_factory=uuid4)
    symbol: str
    timeframe: Timeframe
    source_id: str
    checked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    total_rows: int = 0
    status: DataQualityStatus = DataQualityStatus.PASS
    violations: list[QualityViolation] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _derive_status(self) -> DataQualityReport:
        """Derive overall status from worst violation severity."""
        if any(v.severity == DataQualityStatus.REJECT for v in self.violations):
            self.status = DataQualityStatus.REJECT
        elif (
            any(v.severity == DataQualityStatus.WARNING for v in self.violations)
            and self.status == DataQualityStatus.PASS
        ):
            self.status = DataQualityStatus.WARNING
        return self


# =========================================================================== #
# Data Provenance & Revision Audit Entities (Step6)
# =========================================================================== #


class RawResponseArchive(BaseModel):
    """
    Audit record for raw external data source responses.
    Ensures complete, cryptographic traceability from external API to MarketBar.
    """

    model_config = {"frozen": True}

    id: str = Field(default_factory=lambda: str(uuid4()))
    provider_name: str
    source_interface: str
    request_ts: datetime
    request_params: dict[str, str] = Field(default_factory=dict)
    response_status: str = "SUCCESS"  # "SUCCESS", "EMPTY", "ERROR"
    response_ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    raw_response_hash: str
    normalized_data_hash: str
    symbol: str
    market: Market
    row_count: int = 0
    raw_payload_path: str = ""
    transformation_version: str = "v1.0"


class DataRevisionRecord(BaseModel):
    """
    Audit record for historical data revisions / retrospective adjustments.
    """

    model_config = {"frozen": True}

    id: str = Field(default_factory=lambda: str(uuid4()))
    symbol: str
    timeframe: Timeframe
    revised_ts_count: int
    sample_diffs: list[dict[str, str]] = Field(default_factory=list)
    old_fingerprint: str
    new_fingerprint: str
    revised_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reason: str = "retrospective_update"
