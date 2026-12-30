"""
src/api/v1/market_drawings.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Lightweight chart drawing persistence endpoints (`v0.10.5`, B-5):
horizontal support/resistance lines, trendlines, and percentage rulers.
"""

from __future__ import annotations

import math
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator

from api.auth import require_auth
from api.rate_limit import rate_limit_write
from api.v1.market_common import _facade_storage
from core.entities import Timeframe
from core.exceptions import InvalidRequestError, NotFoundError
from core.security import validate_symbol

router = APIRouter()

DrawingType = Literal["hline", "trendline", "ruler"]
_VALID_TIMEFRAMES = frozenset(tf.value for tf in Timeframe)


def _validate_drawing_tf(raw: str) -> str:
    clean = str(raw or "").strip()
    if clean not in _VALID_TIMEFRAMES:
        raise InvalidRequestError(
            f"Unsupported drawing timeframe '{raw}'. Expected one of: "
            f"{', '.join(sorted(_VALID_TIMEFRAMES))}."
        )
    return clean


class ChartDrawingPoint(BaseModel):
    ts: str = Field(..., min_length=1, max_length=64)
    price: float

    @field_validator("price")
    @classmethod
    def _validate_finite_price(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("price must be finite")
        return value


class ChartDrawingRecord(BaseModel):
    drawing_id: str
    symbol: str
    timeframe: str
    drawing_type: DrawingType
    points: list[ChartDrawingPoint]
    style: dict[str, Any] = Field(default_factory=dict)
    note: str = ""
    created_at: str
    updated_at: str
    needs_review: bool = False


class ChartDrawingListResponse(BaseModel):
    symbol: str
    timeframe: str
    drawings: list[ChartDrawingRecord]


class ChartDrawingUpsertRequest(BaseModel):
    drawing_id: str | None = Field(default=None, max_length=64)
    symbol: str = Field(..., min_length=1, max_length=64)
    timeframe: str = Field("1d", min_length=1, max_length=16)
    drawing_type: DrawingType
    points: list[ChartDrawingPoint] = Field(..., min_length=1, max_length=10)
    style: dict[str, Any] = Field(default_factory=dict)
    note: str = Field("", max_length=120)


    @field_validator("style")
    @classmethod
    def _validate_style_size(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 16:
            raise ValueError("style may contain at most 16 entries")
        return value


@router.get("/drawings", response_model=ChartDrawingListResponse)
async def list_drawings(
    symbol: str = Query(..., min_length=1, max_length=64),
    timeframe: str = Query("1d", min_length=1, max_length=16),
) -> ChartDrawingListResponse:
    """List persisted drawings for `(symbol, timeframe)`."""
    clean_symbol = validate_symbol(symbol)
    clean_tf = _validate_drawing_tf(timeframe)
    storage = await _facade_storage()
    rows = await storage.sqlite.list_chart_drawings(clean_symbol, clean_tf)
    return ChartDrawingListResponse(
        symbol=clean_symbol,
        timeframe=clean_tf,
        drawings=[ChartDrawingRecord(**r) for r in rows],
    )


@router.post(
    "/drawings",
    response_model=ChartDrawingRecord,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def upsert_drawing(req: ChartDrawingUpsertRequest) -> ChartDrawingRecord:
    """Create or update a persisted chart drawing."""
    clean_symbol = validate_symbol(req.symbol)
    clean_tf = _validate_drawing_tf(req.timeframe)
    if req.drawing_type in ("trendline", "ruler") and len(req.points) < 2:
        raise InvalidRequestError(f"{req.drawing_type} requires at least 2 anchor points.")
    storage = await _facade_storage()
    saved = await storage.sqlite.upsert_chart_drawing(
        drawing_id=req.drawing_id,
        symbol=clean_symbol,
        timeframe=clean_tf,
        drawing_type=req.drawing_type,
        points=[p.model_dump() for p in req.points],
        style=req.style,
        note=req.note,
    )
    return ChartDrawingRecord(**saved)


@router.delete(
    "/drawings/{drawing_id}",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_drawing(drawing_id: str) -> dict[str, Any]:
    """Delete a persisted chart drawing by id."""
    storage = await _facade_storage()
    removed = await storage.sqlite.delete_chart_drawing(drawing_id)
    if not removed:
        raise NotFoundError("ChartDrawing", drawing_id)
    return {"deleted": True, "drawing_id": drawing_id}


@router.delete(
    "/drawings",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def clear_drawings(
    symbol: str = Query(..., min_length=1, max_length=64),
    timeframe: str = Query("1d", min_length=1, max_length=16),
    include_needs_review: bool = Query(False),
) -> dict[str, Any]:
    """Clear all persisted drawings for `(symbol, timeframe)`."""
    clean_symbol = validate_symbol(symbol)
    clean_tf = _validate_drawing_tf(timeframe)
    storage = await _facade_storage()
    deleted_count = await storage.sqlite.clear_chart_drawings(
        clean_symbol, clean_tf, include_needs_review=include_needs_review
    )
    return {"deleted_count": deleted_count, "symbol": clean_symbol, "timeframe": clean_tf}
