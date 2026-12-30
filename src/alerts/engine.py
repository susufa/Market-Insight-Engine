"""
src/alerts/engine.py
~~~~~~~~~~~~~~~~~~~~
Local 4-rule Alert Engine with cooldown de-duplication, pub/sub SSE hub,
and optional non-blocking Windows desktop notification bridge (`v0.9.9`).

Supported rule types:
- `price_breakout`: latest close crosses `target_price` (`above` | `below`)
- `daily_pct_change`: latest bar day pct change meets `threshold_pct` (`up` | `down` | `both`)
- `high_impact_news`: recent symbol/global news with `importance_level` >= `min_importance`
- `ai_direction_flip`: strictly read-only registered model lookup detecting direction flip
- `indicator_signal`: technical indicator rule reusing `IndicatorEngine` (RSI/MACD/MA20)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from core.entities import Timeframe
from core.market_profile import is_index_symbol

logger = logging.getLogger("alerts.engine")

RuleType = Literal[
    "price_breakout",
    "daily_pct_change",
    "high_impact_news",
    "ai_direction_flip",
    "indicator_signal",
]
VALID_RULE_TYPES: tuple[RuleType, ...] = (
    "price_breakout",
    "daily_pct_change",
    "high_impact_news",
    "ai_direction_flip",
    "indicator_signal",
)

_IMPORTANCE_RANK: dict[str, int] = {
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
    "p3": 1,
    "p2": 2,
    "p1": 3,
    "p0": 4,
}


class AlertEventHub:
    """In-process bounded pub/sub fan-out hub feeding `/api/v1/market/stream` SSE."""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._max_queue_size = max(8, int(max_queue_size))
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event: dict[str, Any]) -> int:
        delivered = 0
        for q in list(self._subscribers):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            try:
                q.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:
                continue
        return delivered


_GLOBAL_HUB = AlertEventHub()


def get_alert_event_hub() -> AlertEventHub:
    return _GLOBAL_HUB


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _in_cooldown(last_triggered_at: str | None, cooldown_minutes: int, now: datetime) -> bool:
    if cooldown_minutes <= 0 or not last_triggered_at:
        return False
    prev = _parse_iso_utc(last_triggered_at)
    if prev is None:
        return False
    return (now - prev) < timedelta(minutes=cooldown_minutes)


DirectionProvider = Callable[[str, int], Awaitable[str | None]]
DesktopNotifier = Callable[[str, str, str | None], dict[str, Any]]

_DEFAULT_DESKTOP_NOTIFIER: DesktopNotifier | None = None


def set_default_desktop_notifier(notifier: DesktopNotifier | None) -> None:
    """Bind the active desktop tray notifier so alerts display real OS balloons (DSK-04)."""
    global _DEFAULT_DESKTOP_NOTIFIER
    _DEFAULT_DESKTOP_NOTIFIER = notifier


class AlertEngine:
    """Evaluates persisted alert rules against local storage without implicit ML training."""

    def __init__(
        self,
        storage: Any,
        *,
        hub: AlertEventHub | None = None,
        direction_provider: DirectionProvider | None = None,
        notifier: DesktopNotifier | None = None,
    ) -> None:
        self.storage = storage
        self.hub = hub or get_alert_event_hub()
        self._direction_provider = direction_provider
        self._notifier = notifier

    async def _default_read_only_direction(self, symbol: str, horizon: int) -> str | None:
        """Strictly read-only direction lookup using an existing registered model (ALR-04)."""
        sqlite = getattr(self.storage, "sqlite", None)
        if sqlite is None:
            return None
        entry: dict[str, Any] | None = None
        if hasattr(sqlite, "get_default_model_registry"):
            try:
                entry = await sqlite.get_default_model_registry(symbol=symbol, horizon=horizon)
            except Exception:
                entry = None
        if entry is None and hasattr(sqlite, "list_model_registry"):
            try:
                rows = await sqlite.list_model_registry(
                    symbol=symbol, horizon=horizon, status="ready", limit=1
                )
                entry = rows[0] if rows else None
            except Exception:
                entry = None
        if entry is None and hasattr(sqlite, "list_models"):
            try:
                models = await sqlite.list_models(symbol=symbol, horizon=horizon)
                entry = next(
                    (
                        m
                        for m in models
                        if str(m.get("status", "")).lower() in ("active", "production", "ready")
                    ),
                    models[0] if models else None,
                )
            except Exception:
                entry = None
        if not entry:
            return None

        summary = entry.get("latest_direction") or entry.get("direction")
        if summary:
            norm = str(summary).strip().lower()
            if norm in ("bullish", "bearish", "neutral"):
                return norm

        # Real read-only inference via registered artifact (never triggers training).
        try:
            from core.data_view import aload_data_view  # noqa: PLC0415
            from core.entities import AdjustType  # noqa: PLC0415
            from models.artifact_cache import predict_with_registered_model  # noqa: PLC0415

            dv = await aload_data_view(
                self.storage,
                symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.QFQ,
                years=2,
            )
            if not dv.bars or len(dv.bars) < 30:
                return None
            res = await predict_with_registered_model(
                storage=self.storage,
                symbol=symbol,
                horizon=horizon,
                bars=list(dv.bars),
                model_id=str(entry.get("model_id") or "") or None,
            )
            if res is None:
                return None
            raw_dir = str(res.get("direction") or "").strip().lower()
            if raw_dir in ("bullish", "bearish", "neutral"):
                return raw_dir
            pred_ret = float(res.get("predicted_return", 0.0) or 0.0)
            if pred_ret > 0.002:
                return "bullish"
            if pred_ret < -0.002:
                return "bearish"
            return "neutral"
        except Exception as exc:
            logger.debug("Read-only AI direction lookup skipped for %s: %s", symbol, exc)
            return None

    async def _read_recent_bars(self, symbol: str, days: int = 20) -> list[dict[str, Any]]:
        end = datetime.now(UTC)
        start = end - timedelta(days=max(10, days))
        try:
            df = await self.storage.read_bars(symbol, Timeframe.D1, start, end)
        except Exception:
            return []
        if df is None or getattr(df, "is_empty", lambda: True)():
            return []
        if "ts" in df.columns:
            df = df.sort("ts")
        tail_df = df.tail(5)
        rows: list[dict[str, Any]] = []
        for r in tail_df.iter_rows(named=True):
            rows.append(
                {
                    "ts": str(r.get("ts") or ""),
                    "close": float(r["close"]) if r.get("close") is not None else 0.0,
                }
            )
        return rows

    async def _emit_event(
        self,
        *,
        rule: dict[str, Any],
        symbol: str,
        severity: str,
        title: str,
        message: str,
        observed_value: str,
        payload: dict[str, Any],
        now_iso: str,
    ) -> dict[str, Any] | None:
        sqlite = self.storage.sqlite
        rule_id = str(rule["rule_id"])
        cooldown_min = int(rule.get("cooldown_minutes", 60))
        if hasattr(sqlite, "try_emit_alert_event"):
            event = await sqlite.try_emit_alert_event(
                event_id=f"alrt_{uuid.uuid4().hex[:12]}",
                rule_id=rule_id,
                symbol=symbol,
                rule_type=str(rule["rule_type"]),
                severity=severity,
                title=title,
                message=message,
                observed_value=observed_value,
                payload=payload,
                triggered_at=now_iso,
                cooldown_minutes=cooldown_min,
            )
            if event is None:
                return None
        else:
            event = await sqlite.insert_alert_event(
                event_id=f"alrt_{uuid.uuid4().hex[:12]}",
                rule_id=rule_id,
                symbol=symbol,
                rule_type=str(rule["rule_type"]),
                severity=severity,
                title=title,
                message=message,
                observed_value=observed_value,
                payload=payload,
                triggered_at=now_iso,
            )
            await sqlite.update_alert_rule_state(
                rule_id,
                last_triggered_at=now_iso,
                last_observed_value=observed_value,
            )
        unread_count = 0
        if hasattr(sqlite, "count_unread_alert_events"):
            try:
                unread_count = int(await sqlite.count_unread_alert_events())
            except Exception as count_err:
                logger.warning(
                    "Failed counting unread alert events after emit: %s",
                    count_err,
                    exc_info=True,
                )
        hub_event = dict(event)
        hub_event["_unread_count"] = unread_count
        self.hub.publish(hub_event)
        if rule.get("desktop_notify"):
            try:
                fn = self._notifier or _DEFAULT_DESKTOP_NOTIFIER
                if fn is None:
                    from desktop.bridge import send_desktop_notification  # noqa: PLC0415

                    fn = send_desktop_notification
                fn(title, message, symbol)
            except Exception as notify_err:
                logger.debug("Desktop notify skipped for %s: %s", symbol, notify_err)
        # Per plan 0.3: global webhook off blocks all outbound; legacy rules lacking
        # `webhook_notify` default to True for backward compatibility.
        raw_params = rule.get("params")
        rule_params = raw_params if isinstance(raw_params, dict) else {}
        wh_opt = rule.get("webhook_notify")
        if wh_opt is None:
            wh_opt = rule_params.get("webhook_notify", True)
        if bool(wh_opt):
            try:
                from alerts.webhook import send_webhook_message  # noqa: PLC0415

                await send_webhook_message(
                    title=title,
                    message=message,
                    symbol=symbol,
                    force_send=False,
                )
            except Exception as wh_err:
                logger.warning(
                    "Webhook alert dispatch failed for %s: %s", symbol, type(wh_err).__name__
                )
        return dict(event)

    async def evaluate_rule(
        self,
        rule: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        if not rule.get("enabled"):
            return None
        cur_now = now or datetime.now(UTC)
        now_iso = cur_now.strftime("%Y-%m-%dT%H:%M:%SZ")
        cooldown_min = int(rule.get("cooldown_minutes", 60))
        if _in_cooldown(rule.get("last_triggered_at"), cooldown_min, cur_now):
            return None

        symbol = str(rule["symbol"]).strip().upper()
        rule_type = str(rule["rule_type"])
        params = dict(rule.get("params") or {})
        last_obs = rule.get("last_observed_value")

        if rule_type == "price_breakout":
            target_price = float(params.get("target_price") or 0.0)
            direction = str(params.get("direction") or "above").strip().lower()
            if target_price <= 0 or symbol == "*":
                return None
            bars = await self._read_recent_bars(symbol)
            if not bars:
                return None
            latest_close = float(bars[-1]["close"])
            if latest_close <= 0:
                return None
            hit = (latest_close >= target_price) if direction == "above" else (
                latest_close <= target_price
            )
            if not hit:
                return None
            obs = f"{latest_close:.4f}"
            cmp_word = ">=" if direction == "above" else "<="
            label = "Price Breakout" if not is_index_symbol(symbol) else "Index Breakout"
            return await self._emit_event(
                rule=rule,
                symbol=symbol,
                severity="warning",
                title=f"{symbol} {label}",
                message=f"{symbol} close {latest_close:.2f} {cmp_word} target {target_price:.2f}",
                observed_value=obs,
                payload={
                    "direction": direction,
                    "target_price": target_price,
                    "close": latest_close,
                    "ts": bars[-1]["ts"],
                },
                now_iso=now_iso,
            )

        if rule_type == "daily_pct_change":
            threshold = abs(float(params.get("threshold_pct") or 0.0))
            direction = str(params.get("direction") or "both").strip().lower()
            if threshold <= 0 or symbol == "*":
                return None
            bars = await self._read_recent_bars(symbol)
            if len(bars) < 2:
                return None
            prev_close = float(bars[-2]["close"])
            latest_close = float(bars[-1]["close"])
            if prev_close <= 0:
                return None
            pct = ((latest_close - prev_close) / prev_close) * 100.0
            if direction == "up":
                hit = pct >= threshold
            elif direction == "down":
                hit = pct <= -threshold
            else:
                hit = abs(pct) >= threshold
            if not hit:
                return None
            obs = f"{pct:+.2f}%"
            sev = "critical" if abs(pct) >= max(threshold * 1.5, 5.0) else "warning"
            return await self._emit_event(
                rule=rule,
                symbol=symbol,
                severity=sev,
                title=f"{symbol} Daily Move {obs}",
                message=(
                    f"{symbol} moved {obs} "
                    f"(threshold {threshold:.2f}%, close {latest_close:.2f})"
                ),
                observed_value=obs,
                payload={
                    "pct_change": round(pct, 4),
                    "threshold_pct": threshold,
                    "direction": direction,
                    "prev_close": prev_close,
                    "close": latest_close,
                    "ts": bars[-1]["ts"],
                },
                now_iso=now_iso,
            )

        if rule_type == "high_impact_news":
            min_imp = str(params.get("min_importance") or "high").strip().lower()
            min_rank = _IMPORTANCE_RANK.get(min_imp, 3)
            lookback_hours = max(1, min(168, int(params.get("lookback_hours") or 24)))
            since_iso = (cur_now - timedelta(hours=lookback_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
            sqlite = self.storage.sqlite
            if not hasattr(sqlite, "list_recent_news_with_analysis_for_symbol"):
                return None
            items = await sqlite.list_recent_news_with_analysis_for_symbol(
                symbol, since_iso=since_iso, limit=20
            )
            matched: dict[str, Any] | None = None
            for it in items:
                imp = str(it.get("importance_level") or "").strip().lower()
                if _IMPORTANCE_RANK.get(imp, 0) >= min_rank:
                    matched = it
                    break
            if matched is None:
                return None
            nid = str(matched["news_id"])
            if last_obs == nid:
                return None
            imp_label = str(matched.get("importance_level") or "high").upper()
            sev = "critical" if imp_label == "CRITICAL" else "warning"
            return await self._emit_event(
                rule=rule,
                symbol=symbol,
                severity=sev,
                title=f"{symbol} High-Impact News ({imp_label})",
                message=str(matched.get("title") or "")[:240],
                observed_value=nid,
                payload={
                    "news_id": nid,
                    "importance_level": imp_label,
                    "sentiment_polarity": matched.get("sentiment_polarity") or "",
                    "source_name": matched.get("source_name") or "",
                    "published_at": matched.get("published_at") or "",
                },
                now_iso=now_iso,
            )

        if rule_type == "ai_direction_flip":
            if symbol == "*":
                return None
            horizon = max(1, min(60, int(params.get("horizon") or 5)))
            provider = self._direction_provider or self._default_read_only_direction
            cur_dir = await provider(symbol, horizon)
            if not cur_dir:
                return None
            norm_cur = str(cur_dir).strip().lower()
            if not last_obs:
                # Establish initial baseline silently without firing a false flip.
                await self.storage.sqlite.update_alert_rule_state(
                    str(rule["rule_id"]),
                    last_observed_value=norm_cur,
                )
                return None
            norm_prev = str(last_obs).strip().lower()
            if norm_cur == norm_prev:
                return None
            # Emit flip event and persist new baseline
            return await self._emit_event(
                rule=rule,
                symbol=symbol,
                severity="info",
                title=f"{symbol} AI Direction Flip ({norm_prev} -> {norm_cur})",
                message=(
                    f"{symbol} {horizon}D model forecast flipped "
                    f"from {norm_prev} to {norm_cur}."
                ),
                observed_value=norm_cur,
                payload={
                    "previous_direction": norm_prev,
                    "current_direction": norm_cur,
                    "horizon": horizon,
                },
                now_iso=now_iso,
            )

        if rule_type == "indicator_signal":
            if symbol == "*":
                return None
            condition = str(params.get("condition") or "").strip().lower()
            raw_threshold = params.get("threshold")
            end = cur_now
            start = end - timedelta(days=180)
            try:
                df = await self.storage.read_bars(symbol, Timeframe.D1, start, end)
            except Exception:
                return None
            if df is None or getattr(df, "is_empty", lambda: True)() or len(df) < 25:
                return None
            from analysis.indicators.engine import IndicatorEngine  # noqa: PLC0415

            ind_df = IndicatorEngine().compute_all(df)
            tail = ind_df.tail(2).to_dicts()
            if len(tail) < 2:
                return None
            prev_row, last_row = tail[0], tail[1]
            hit = False
            obs = ""
            msg = ""

            def _parse_threshold(val: Any, default: float) -> float:
                if val is None:
                    return default
                try:
                    return float(val)
                except (TypeError, ValueError):
                    return default

            if condition == "rsi_overbought":
                thr = _parse_threshold(raw_threshold, 70.0)
                val = last_row.get("rsi_14")
                if val is not None and float(val) >= thr:
                    hit, obs = True, f"RSI14={float(val):.1f}"
                    msg = f"{symbol} RSI(14) {float(val):.1f} >= {thr:.1f} (overbought)"
            elif condition == "rsi_oversold":
                thr = _parse_threshold(raw_threshold, 30.0)
                val = last_row.get("rsi_14")
                if val is not None and float(val) <= thr:
                    hit, obs = True, f"RSI14={float(val):.1f}"
                    msg = f"{symbol} RSI(14) {float(val):.1f} <= {thr:.1f} (oversold)"
            elif condition == "macd_golden_cross":
                pd, pa = prev_row.get("macd_dif"), prev_row.get("macd_dea")
                ld, la = last_row.get("macd_dif"), last_row.get("macd_dea")
                if (
                    pd is not None
                    and pa is not None
                    and ld is not None
                    and la is not None
                    and float(pd) <= float(pa)
                    and float(ld) > float(la)
                ):
                    hit, obs = True, f"DIF={float(ld):.3f}>DEA={float(la):.3f}"
                    msg = f"{symbol} MACD golden cross ({obs})"
            elif condition == "macd_death_cross":
                pd, pa = prev_row.get("macd_dif"), prev_row.get("macd_dea")
                ld, la = last_row.get("macd_dif"), last_row.get("macd_dea")
                if (
                    pd is not None
                    and pa is not None
                    and ld is not None
                    and la is not None
                    and float(pd) >= float(pa)
                    and float(ld) < float(la)
                ):
                    hit, obs = True, f"DIF={float(ld):.3f}<DEA={float(la):.3f}"
                    msg = f"{symbol} MACD death cross ({obs})"
            elif condition == "ma20_break_above":
                pc, pm = prev_row.get("close"), prev_row.get("ma_20")
                lc, lm = last_row.get("close"), last_row.get("ma_20")
                if (
                    pc is not None
                    and pm is not None
                    and lc is not None
                    and lm is not None
                    and float(pc) <= float(pm)
                    and float(lc) > float(lm)
                ):
                    hit, obs = True, f"Close={float(lc):.2f}>MA20={float(lm):.2f}"
                    msg = f"{symbol} broke above MA20 ({obs})"
            elif condition == "ma20_break_below":
                pc, pm = prev_row.get("close"), prev_row.get("ma_20")
                lc, lm = last_row.get("close"), last_row.get("ma_20")
                if (
                    pc is not None
                    and pm is not None
                    and lc is not None
                    and lm is not None
                    and float(pc) >= float(pm)
                    and float(lc) < float(lm)
                ):
                    hit, obs = True, f"Close={float(lc):.2f}<MA20={float(lm):.2f}"
                    msg = f"{symbol} broke below MA20 ({obs})"
            if not hit:
                return None
            return await self._emit_event(
                rule=rule,
                symbol=symbol,
                severity="warning",
                title=f"{symbol} {condition}",
                message=msg,
                observed_value=obs,
                payload={
                    "condition": condition,
                    "threshold": raw_threshold,
                    "ts": str(last_row.get("ts") or ""),
                },
                now_iso=now_iso,
            )

        return None

    async def evaluate_for_symbols(
        self,
        symbols: list[str] | None = None,
        *,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        sqlite = getattr(self.storage, "sqlite", None)
        if sqlite is None or not hasattr(sqlite, "list_alert_rules"):
            return []
        rules: list[dict[str, Any]] = []
        if symbols:
            seen: set[str] = set()
            for sym in symbols:
                norm = str(sym or "").strip().upper()
                if not norm:
                    continue
                for r in await sqlite.list_alert_rules(symbol=norm, enabled_only=True):
                    rid = str(r["rule_id"])
                    if rid not in seen:
                        seen.add(rid)
                        rules.append(r)
        else:
            rules = await sqlite.list_alert_rules(enabled_only=True)

        import time  # noqa: PLC0415

        from core.metrics import get_metrics_registry  # noqa: PLC0415

        t0 = time.perf_counter()
        emitted: list[dict[str, Any]] = []
        for rule in rules:
            try:
                ev = await self.evaluate_rule(rule, now=now)
                if ev is not None:
                    emitted.append(ev)
            except Exception as exc:
                logger.warning(
                    "Alert rule evaluation failed (rule_id=%s): %s",
                    rule.get("rule_id"),
                    exc,
                )
        reg = get_metrics_registry()
        reg.observe_latency("alerts.eval_ms", (time.perf_counter() - t0) * 1000.0)
        if emitted:
            reg.inc_counter("alerts.triggered_total", len(emitted))
        return emitted


_GLOBAL_ENGINE: AlertEngine | None = None


def get_alert_engine(storage: Any) -> AlertEngine:
    global _GLOBAL_ENGINE
    if _GLOBAL_ENGINE is None or _GLOBAL_ENGINE.storage is not storage:
        _GLOBAL_ENGINE = AlertEngine(storage=storage, hub=get_alert_event_hub())
    return _GLOBAL_ENGINE
