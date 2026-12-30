"""
src/api/v1/alerts.py
~~~~~~~~~~~~~~~~~~~~
REST endpoints for the local 4-rule Alert Engine (`v0.9.9`).
All routes strictly enforce `Depends(require_auth)`.
"""

from __future__ import annotations

import math
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from alerts.engine import RuleType, get_alert_engine
from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from core.security import validate_symbol

router = APIRouter(
    prefix="/alerts",
    tags=["Alerts"],
    dependencies=[Depends(require_auth)],
)


class AlertRuleCreateRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=32)
    rule_type: RuleType
    params: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    cooldown_minutes: int = Field(default=60, ge=0, le=10080)
    desktop_notify: bool = False
    webhook_notify: bool | None = None
    note: str = Field(default="", max_length=200)


class AlertRuleUpdateRequest(BaseModel):
    enabled: bool | None = None
    params: dict[str, Any] | None = None
    cooldown_minutes: int | None = Field(default=None, ge=0, le=10080)
    desktop_notify: bool | None = None
    webhook_notify: bool | None = None
    note: str | None = Field(default=None, max_length=200)


class AlertRuleItem(BaseModel):
    rule_id: str
    symbol: str
    rule_type: str
    enabled: bool
    params: dict[str, Any]
    cooldown_minutes: int
    desktop_notify: bool
    webhook_notify: bool = True
    last_triggered_at: str | None = None
    last_observed_value: str | None = None
    note: str = ""
    created_at: str
    updated_at: str


class AlertRulesResponse(BaseModel):
    rules: list[AlertRuleItem] = Field(default_factory=list)


class AlertEventItem(BaseModel):
    event_id: str
    rule_id: str | None = None
    symbol: str
    rule_type: str
    severity: str
    title: str
    message: str
    observed_value: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    is_read: bool
    triggered_at: str
    read_at: str | None = None


class AlertEventsResponse(BaseModel):
    events: list[AlertEventItem] = Field(default_factory=list)
    unread_count: int = 0
    total: int = 0


class AlertEvaluateRequest(BaseModel):
    symbols: list[str] | None = None


class AlertEvaluateResponse(BaseModel):
    evaluated: bool = True
    triggered_count: int = 0
    events: list[AlertEventItem] = Field(default_factory=list)


class AlertAckResponse(BaseModel):
    ok: bool = True
    updated_count: int = 0
    unread_count: int = 0


def _rule_row_to_item(row: dict[str, Any]) -> AlertRuleItem:
    raw_params = row.get("params")
    params = raw_params if isinstance(raw_params, dict) else {}
    wh = row.get("webhook_notify")
    if wh is None:
        wh = params.get("webhook_notify", True)
    return AlertRuleItem(**{**row, "webhook_notify": bool(wh)})


def _validate_rule_params(rule_type: RuleType, params: dict[str, Any]) -> dict[str, Any]:
    if rule_type == "price_breakout":
        target = params.get("target_price")
        try:
            target_f = float(target)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422, detail="price_breakout requires numeric target_price."
            ) from exc
        if not math.isfinite(target_f) or target_f <= 0:
            raise HTTPException(status_code=422, detail="target_price must be finite and > 0.")
        direction = str(params.get("direction") or "above").strip().lower()
        if direction not in ("above", "below"):
            raise HTTPException(status_code=422, detail="direction must be 'above' or 'below'.")
        out_p: dict[str, Any] = {"target_price": round(target_f, 4), "direction": direction}
        if "webhook_notify" in params:
            out_p["webhook_notify"] = bool(params["webhook_notify"])
        return out_p

    if rule_type == "daily_pct_change":
        thr = params.get("threshold_pct")
        try:
            thr_f = abs(float(thr))  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422, detail="daily_pct_change requires numeric threshold_pct."
            ) from exc
        if not math.isfinite(thr_f) or thr_f <= 0 or thr_f > 100:
            raise HTTPException(status_code=422, detail="threshold_pct must be finite in (0, 100].")
        direction = str(params.get("direction") or "both").strip().lower()
        if direction not in ("both", "up", "down"):
            raise HTTPException(
                status_code=422, detail="direction must be 'both', 'up', or 'down'."
            )
        out_d: dict[str, Any] = {"threshold_pct": round(thr_f, 4), "direction": direction}
        if "webhook_notify" in params:
            out_d["webhook_notify"] = bool(params["webhook_notify"])
        return out_d

    if rule_type == "high_impact_news":
        min_imp = str(params.get("min_importance") or "high").strip().lower()
        if min_imp not in ("high", "critical"):
            raise HTTPException(
                status_code=422, detail="min_importance must be 'high' or 'critical'."
            )
        try:
            lookback = int(params.get("lookback_hours") or 24)
        except (TypeError, ValueError):
            lookback = 24
        out_n: dict[str, Any] = {
            "min_importance": min_imp,
            "lookback_hours": max(1, min(168, lookback)),
        }
        if "webhook_notify" in params:
            out_n["webhook_notify"] = bool(params["webhook_notify"])
        return out_n

    if rule_type == "ai_direction_flip":
        try:
            horizon = int(params.get("horizon") or 5)
        except (TypeError, ValueError):
            horizon = 5
        out_a: dict[str, Any] = {"horizon": max(1, min(60, horizon))}
        if "webhook_notify" in params:
            out_a["webhook_notify"] = bool(params["webhook_notify"])
        return out_a

    if rule_type == "indicator_signal":
        allowed = (
            "rsi_overbought",
            "rsi_oversold",
            "macd_golden_cross",
            "macd_death_cross",
            "ma20_break_above",
            "ma20_break_below",
        )
        condition = str(params.get("condition") or "").strip().lower()
        if condition not in allowed:
            raise HTTPException(
                status_code=422,
                detail=f"indicator_signal condition must be one of {', '.join(allowed)}.",
            )
        out: dict[str, Any] = {"condition": condition}
        if condition in ("rsi_overbought", "rsi_oversold"):
            default_thr = 70.0 if condition == "rsi_overbought" else 30.0
            raw_thr = params.get("threshold")
            try:
                thr = float(raw_thr if raw_thr is not None else default_thr)
            except (TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=422, detail="indicator_signal threshold must be numeric."
                ) from exc
            if not math.isfinite(thr):
                raise HTTPException(
                    status_code=422, detail="indicator_signal threshold must be finite."
                )
            out["threshold"] = max(1.0, min(99.0, thr))
        if "webhook_notify" in params:
            out["webhook_notify"] = bool(params["webhook_notify"])
        return out

    raise HTTPException(status_code=422, detail=f"Unsupported rule_type '{rule_type}'.")


def _normalize_rule_symbol(raw_symbol: str, rule_type: RuleType) -> str:
    clean = str(raw_symbol or "").strip().upper()
    if clean == "*" and rule_type == "high_impact_news":
        return "*"
    return validate_symbol(clean)


@router.get("/rules", response_model=AlertRulesResponse, dependencies=[Depends(rate_limit_read)])
async def list_rules(
    symbol: str | None = Query(default=None, max_length=32),
    enabled_only: bool = Query(default=False),
) -> AlertRulesResponse:
    storage = await get_storage()
    norm_sym = symbol.strip().upper() if symbol else None
    rows = await storage.sqlite.list_alert_rules(symbol=norm_sym, enabled_only=enabled_only)
    return AlertRulesResponse(rules=[_rule_row_to_item(r) for r in rows])


@router.post(
    "/rules",
    response_model=AlertRuleItem,
    status_code=201,
    dependencies=[Depends(rate_limit_write)],
)
async def create_rule(req: AlertRuleCreateRequest) -> AlertRuleItem:
    storage = await get_storage()
    norm_sym = _normalize_rule_symbol(req.symbol, req.rule_type)
    raw_params = dict(req.params)
    if req.webhook_notify is not None:
        raw_params["webhook_notify"] = bool(req.webhook_notify)
    clean_params = _validate_rule_params(req.rule_type, raw_params)
    created = await storage.sqlite.create_alert_rule(
        rule_id=f"ar_{uuid.uuid4().hex[:12]}",
        symbol=norm_sym,
        rule_type=req.rule_type,
        params=clean_params,
        enabled=req.enabled,
        cooldown_minutes=req.cooldown_minutes,
        desktop_notify=req.desktop_notify,
        note=req.note,
    )
    return _rule_row_to_item(created)


@router.patch(
    "/rules/{rule_id}",
    response_model=AlertRuleItem,
    dependencies=[Depends(rate_limit_write)],
)
async def update_rule(rule_id: str, req: AlertRuleUpdateRequest) -> AlertRuleItem:
    storage = await get_storage()
    existing = await storage.sqlite.get_alert_rule(rule_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Alert rule '{rule_id}' not found.")
    clean_params: dict[str, Any] | None = None
    if req.params is not None or req.webhook_notify is not None:
        rtype: RuleType = existing["rule_type"]
        merged_params = dict(existing.get("params") or {})
        if req.params is not None:
            merged_params = dict(req.params)
            ex_params = existing.get("params") or {}
            if "webhook_notify" not in merged_params and "webhook_notify" in ex_params:
                merged_params["webhook_notify"] = ex_params["webhook_notify"]
        if req.webhook_notify is not None:
            merged_params["webhook_notify"] = bool(req.webhook_notify)
        clean_params = _validate_rule_params(rtype, merged_params)
    updated = await storage.sqlite.update_alert_rule(
        rule_id,
        enabled=req.enabled,
        params=clean_params,
        cooldown_minutes=req.cooldown_minutes,
        desktop_notify=req.desktop_notify,
        note=req.note,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Alert rule '{rule_id}' not found.")
    return _rule_row_to_item(updated)


@router.delete(
    "/rules/{rule_id}",
    response_model=AlertAckResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def delete_rule(rule_id: str) -> AlertAckResponse:
    storage = await get_storage()
    deleted = await storage.sqlite.delete_alert_rule(rule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Alert rule '{rule_id}' not found.")
    unread = await storage.sqlite.count_unread_alert_events()
    return AlertAckResponse(ok=True, updated_count=1, unread_count=unread)


@router.get("/events", response_model=AlertEventsResponse, dependencies=[Depends(rate_limit_read)])
async def list_events(
    unread_only: bool = Query(default=False),
    symbol: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AlertEventsResponse:
    storage = await get_storage()
    rows, total = await storage.sqlite.list_alert_events(
        unread_only=unread_only,
        symbol=symbol,
        limit=limit,
        offset=offset,
    )
    unread = await storage.sqlite.count_unread_alert_events()
    return AlertEventsResponse(
        events=[AlertEventItem(**r) for r in rows],
        unread_count=unread,
        total=total,
    )


@router.post(
    "/events/{event_id}/read",
    response_model=AlertAckResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def mark_event_read(event_id: str) -> AlertAckResponse:
    storage = await get_storage()
    changed = await storage.sqlite.mark_alert_event_read(event_id)
    if not changed:
        raise HTTPException(status_code=404, detail=f"Alert event '{event_id}' not found.")
    unread = await storage.sqlite.count_unread_alert_events()
    return AlertAckResponse(ok=True, updated_count=1, unread_count=unread)


@router.post(
    "/events/read-all",
    response_model=AlertAckResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def mark_all_events_read() -> AlertAckResponse:
    storage = await get_storage()
    changed = await storage.sqlite.mark_all_alert_events_read()
    return AlertAckResponse(ok=True, updated_count=changed, unread_count=0)


@router.post(
    "/evaluate",
    response_model=AlertEvaluateResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def evaluate_alerts(req: AlertEvaluateRequest | None = None) -> AlertEvaluateResponse:
    storage = await get_storage()
    engine = get_alert_engine(storage)
    emitted = await engine.evaluate_for_symbols(req.symbols if req else None)
    return AlertEvaluateResponse(
        evaluated=True,
        triggered_count=len(emitted),
        events=[AlertEventItem(**ev) for ev in emitted],
    )


class WebhookConfigUpdateRequest(BaseModel):
    enabled: bool | None = None
    channel: str | None = None
    url: str | None = None
    secret: str | None = None
    chat_id: str | None = None


@router.get("/webhook", dependencies=[Depends(rate_limit_read)])
def get_webhook_settings() -> dict[str, Any]:
    """Return masked local webhook notification settings (default disabled)."""
    from alerts.webhook import get_public_webhook_config  # noqa: PLC0415

    return get_public_webhook_config()


@router.put("/webhook", dependencies=[Depends(rate_limit_write)])
def update_webhook_settings(req: WebhookConfigUpdateRequest) -> dict[str, Any]:
    """Save local optional webhook settings with secrets encrypted in SecretVault."""
    from alerts.webhook import save_webhook_config  # noqa: PLC0415

    try:
        return save_webhook_config(req.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/webhook/test", dependencies=[Depends(rate_limit_write)])
async def test_webhook_settings() -> dict[str, Any]:
    """Send a test message using the currently saved webhook configuration."""
    from alerts.webhook import send_webhook_message  # noqa: PLC0415

    return await send_webhook_message(
        title="Market Insight Engine 测试通知",
        message="本地可选 Webhook 连通性测试成功。",
        symbol="TEST",
        force_send=True,
    )
