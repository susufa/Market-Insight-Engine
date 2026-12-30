"""Pydantic schemas for news AI analysis, daily briefs, and events."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ImportanceLevel = Literal["P0", "P1", "P2", "P3"]
CredibilityGrade = Literal["high", "medium", "low"]
SentimentPolarity = Literal["bullish", "neutral", "bearish"]
ReactionRegime = Literal["priced_in", "capital_resonance", "divergence_warning", "pending_market"]


class PricePointSnapshot(BaseModel):
    """Single trading day OHLCV + volume-ratio snapshot."""

    trade_date: str
    open: float | None = None
    close: float
    pct_change: float | None = None
    volume: float | None = None
    volume_ratio: float | None = None


class SymbolPriceReactionSnapshot(BaseModel):
    """Real local `T-1` / `T0` / `T+1` market feedback window for one linked ticker."""

    symbol: str
    region: str
    data_available: bool = False
    event_trade_date: str
    after_hours: bool = False
    t_minus_1: PricePointSnapshot | None = None
    t_0: PricePointSnapshot | None = None
    t_plus_1: PricePointSnapshot | None = None
    latest_close: float | None = None
    latest_trade_date: str | None = None
    t_plus_1_is_latest_fallback: bool = False
    note: str = ""


class NewsLLMStructuredOutput(BaseModel):
    """Strict 5-dimensional structured schema expected from the cloud LLM."""

    model_config = ConfigDict(extra="ignore")

    credibility_score: float = Field(ge=0.0, le=100.0)
    credibility_grade: CredibilityGrade = "medium"
    credibility_rationale: str = Field(default="", min_length=1)
    importance_level: ImportanceLevel = "P2"
    event_type: str = Field(default="常规资讯", min_length=1)
    sentiment: SentimentPolarity = "neutral"
    core_logic: str = Field(default="", min_length=1)
    risk_warnings: list[str] = Field(default_factory=list)
    affected_symbols: list[str] = Field(default_factory=list)
    affected_sectors: list[str] = Field(default_factory=list)
    reaction_regime: ReactionRegime = "pending_market"
    reaction_summary: str = Field(default="", min_length=1)

    @field_validator("credibility_score", mode="before")
    @classmethod
    def _coerce_score(cls, v: Any) -> float:
        num = float(v)
        if 0.0 < num <= 1.0:
            num = num * 100.0
        return round(max(0.0, min(100.0, num)), 1)

    @field_validator("credibility_grade", mode="before")
    @classmethod
    def _coerce_grade(cls, v: Any) -> str:
        low = str(v or "").strip().lower()
        return low if low in ("high", "medium", "low") else "medium"

    @field_validator("importance_level", mode="before")
    @classmethod
    def _coerce_importance(cls, v: Any) -> str:
        up = str(v or "").strip().upper()
        return up if up in ("P0", "P1", "P2", "P3") else "P2"

    @field_validator("sentiment", mode="before")
    @classmethod
    def _coerce_sentiment(cls, v: Any) -> str:
        low = str(v or "").strip().lower()
        return low if low in ("bullish", "neutral", "bearish") else "neutral"

    @field_validator("reaction_regime", mode="before")
    @classmethod
    def _coerce_regime(cls, v: Any) -> str:
        low = str(v or "").strip().lower()
        allowed = (
            "priced_in",
            "capital_resonance",
            "divergence_warning",
            "pending_market",
        )
        return low if low in allowed else "pending_market"

    @field_validator("risk_warnings", "affected_symbols", "affected_sectors", mode="before")
    @classmethod
    def _coerce_str_list(cls, v: Any) -> list[str]:
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        if isinstance(v, str) and v.strip():
            return [v.strip()]
        return []


class NewsAnalysisResult(BaseModel):
    """Complete cached/fresh 5-dimensional AI analysis response for one news item."""

    analysis_id: str
    news_id: str
    model_provider: str = ""
    model_name: str = ""
    credibility_score: float = Field(ge=0.0, le=100.0)
    credibility_grade: CredibilityGrade
    credibility_rationale: str
    importance_level: ImportanceLevel
    event_type: str
    sentiment: SentimentPolarity
    core_logic: str
    risk_warnings: list[str] = Field(default_factory=list)
    affected_symbols: list[str] = Field(default_factory=list)
    affected_sectors: list[str] = Field(default_factory=list)
    reaction_regime: ReactionRegime
    reaction_summary: str
    symbol_snapshots: list[SymbolPriceReactionSnapshot] = Field(default_factory=list)
    cached: bool = False
    tokens_used: int = 0
    latency_ms: float = 0.0
    used_fallback: bool = False
    failover_reason: str | None = None
    primary_model_provider: str | None = None
    primary_model_name: str | None = None
    created_at: str


class NewsBriefKeyEvent(BaseModel):
    """Structured highlight item inside the daily watchlist news brief."""

    model_config = ConfigDict(extra="ignore")

    title: str
    importance_level: ImportanceLevel = "P1"
    sentiment: SentimentPolarity = "neutral"
    related_symbols: list[str] = Field(default_factory=list)
    takeaway: str = ""


class NewsBriefMover(BaseModel):
    """Spotlight symbol noted inside the watchlist brief."""

    model_config = ConfigDict(extra="ignore")

    symbol: str
    reason: str = ""


class NewsBriefLLMOutput(BaseModel):
    """Strict structured JSON schema expected from Cloud LLM for daily brief."""

    model_config = ConfigDict(extra="ignore")

    headline_summary: str = Field(default="", min_length=1)
    overall_sentiment: SentimentPolarity = "neutral"
    key_events: list[NewsBriefKeyEvent] = Field(default_factory=list)
    movers_to_watch: list[NewsBriefMover] = Field(default_factory=list)
    risk_warnings: list[str] = Field(default_factory=list)


class NewsBriefResult(BaseModel):
    """Persisted & cached daily brief payload returned by `POST /api/v1/news/brief`."""

    brief_id: str
    target_date: str
    hours: int
    symbols: list[str] = Field(default_factory=list)
    news_count: int = 0
    latest_news_id: str = ""
    model_provider: str = ""
    model_name: str = ""
    headline_summary: str
    overall_sentiment: SentimentPolarity = "neutral"
    key_events: list[NewsBriefKeyEvent] = Field(default_factory=list)
    movers_to_watch: list[NewsBriefMover] = Field(default_factory=list)
    risk_warnings: list[str] = Field(default_factory=list)
    cached: bool = False
    tokens_used: int = 0
    used_fallback: bool = False
    failover_reason: str | None = None
    primary_model_provider: str | None = None
    primary_model_name: str | None = None
    created_at: str


class MajorNewsEventItem(BaseModel):
    """Single major news event pin rendered inside K-line marker cards."""

    news_id: str
    title: str
    source_name: str
    published_at: str
    trade_date: str
    importance_level: ImportanceLevel
    credibility_score: float
    sentiment: SentimentPolarity
    reaction_regime: ReactionRegime


class MajorNewsEventDay(BaseModel):
    """Per-trade-date aggregated major news marker payload."""

    trade_date: str
    highest_importance: ImportanceLevel
    dominant_sentiment: SentimentPolarity
    event_count: int
    events: list[MajorNewsEventItem]


class MajorNewsEventsResponse(BaseModel):
    """Response contract for `GET /api/v1/news/events`."""

    symbol: str
    min_importance: ImportanceLevel
    days: list[MajorNewsEventDay]
    total_events: int



__all__ = [
    "CredibilityGrade",
    "ImportanceLevel",
    "MajorNewsEventDay",
    "MajorNewsEventItem",
    "MajorNewsEventsResponse",
    "NewsAnalysisResult",
    "NewsBriefKeyEvent",
    "NewsBriefLLMOutput",
    "NewsBriefMover",
    "NewsBriefResult",
    "NewsLLMStructuredOutput",
    "PricePointSnapshot",
    "ReactionRegime",
    "SentimentPolarity",
    "SymbolPriceReactionSnapshot",
]
