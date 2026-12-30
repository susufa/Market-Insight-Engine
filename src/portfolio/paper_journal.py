"""
src/portfolio/paper_journal.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Append-only forward paper trading journal (`v0.11.3` 3C).

Design guarantees:
- Strictly separated from real portfolio ledger tables (`paper_*` in SQLite v19).
- Immutable signals uniquely keyed by `(strategy_version, symbol, signal_date)`.
- Idempotent fill recording linked to `signal_id` via `idempotency_key`.
- Interrupt/restart recovery replays recorded fills without fabricating past signals
  and marks expired unfilled signals as `MISSED`.
- Calendar gap, duplicate date, stale data, and overlapping-date price revisions
  automatically freeze new executable targets with explicit audit log; unfreezing
  records an audited reason without rewriting historical records.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import uuid4

from core.exceptions import InvalidRequestError
from storage.composite_engine import CompositeStorageEngine


def compute_strategy_version(
    *,
    strategy_name: str,
    params: dict[str, Any],
    model_id: str | None = None,
) -> str:
    """Derive deterministic strategy version tag from name, params, and model ID."""
    payload = json.dumps(
        {"name": strategy_name, "params": params, "model_id": model_id or ""},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"{strategy_name}_{hashlib.sha256(payload).hexdigest()[:10]}"


def compute_bars_digest_map(bars: Sequence[dict[str, Any]]) -> dict[str, str]:
    """Compute per-date canonical price/volume digest for revision detection."""
    by_date: dict[str, str] = {}
    for b in bars:
        d_str = str(b.get("trade_date") or "")[:10]
        if not d_str:
            continue
        payload = (
            f"{float(b.get('open', 0.0)):.6f},{float(b.get('high', 0.0)):.6f},"
            f"{float(b.get('low', 0.0)):.6f},{float(b.get('close', 0.0)):.6f},"
            f"{float(b.get('volume', 0.0)):.2f}"
        )
        by_date[d_str] = hashlib.sha256(payload.encode("ascii")).hexdigest()[:16]
    return by_date


class PaperTradingJournal:
    """Mainline standalone forward paper trading journal (no live order routing)."""

    def __init__(self, storage: CompositeStorageEngine) -> None:
        self.storage = storage

    async def get_state(self, strategy_version: str) -> dict[str, Any]:
        return await self.storage.sqlite.get_paper_journal_state(strategy_version)

    async def record_signal(
        self,
        *,
        strategy_version: str,
        symbol: str,
        signal_date: str,
        data_digest: str,
        target_weight: float,
        params: dict[str, Any] | None = None,
        model_id: str | None = None,
        planned_entry_date: str | None = None,
        planned_exit_date: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """
        Persist immutable paper signal for `(strategy_version, symbol, signal_date)`.
        Re-running returns the existing decision untouched. Raises if strategy is frozen
        when trying to record a brand-new signal.
        """
        clean_sym = symbol.strip().upper()
        clean_date = signal_date.strip()[:10]
        existing_list = await self.storage.sqlite.list_paper_signals(
            strategy_version=strategy_version, symbol=clean_sym, limit=5000
        )
        for row in existing_list:
            if row["signal_date"] == clean_date:
                return row, False

        state = await self.get_state(strategy_version)
        if state["frozen"]:
            raise InvalidRequestError(
                f"Paper strategy '{strategy_version}' is FROZEN due to data integrity issue: "
                f"{state['freeze_reason']}. "
                "Unfreeze with audit reason before recording new signals."
            )

        sig_id = (
            "psig_"
            + hashlib.sha256(
                f"{strategy_version}|{clean_sym}|{clean_date}".encode()
            ).hexdigest()[:16]
        )
        return await self.storage.sqlite.insert_paper_signal_idempotent(
            signal_id=sig_id,
            strategy_version=strategy_version,
            symbol=clean_sym,
            signal_date=clean_date,
            data_digest=data_digest,
            model_id=model_id,
            params=dict(params or {}),
            target_weight=float(target_weight),
            planned_entry_date=planned_entry_date,
            planned_exit_date=planned_exit_date,
            status="PENDING",
        )

    async def record_fill(
        self,
        *,
        signal_id: str,
        idempotency_key: str,
        trade_date: str,
        side: str,
        quantity: float,
        price: float,
        fee: float = 0.0,
        status: str = "FILLED",
        reason: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Record idempotent simulated fill referencing an existing immutable signal."""
        existing_fills = await self.storage.sqlite.list_paper_fills(limit=10000)
        for f in existing_fills:
            if f["idempotency_key"] == idempotency_key:
                return f, False

        sig = await self.storage.sqlite.get_paper_signal(signal_id)
        if sig is None:
            raise InvalidRequestError(f"Paper signal '{signal_id}' not found.")

        state = await self.get_state(sig["strategy_version"])
        if state["frozen"] and status.upper() == "FILLED":
            raise InvalidRequestError(
                f"Paper strategy '{sig['strategy_version']}' is FROZEN; "
                "cannot execute new fills until audited unfreeze."
            )

        fill_id = f"pfill_{uuid4().hex[:16]}"
        return await self.storage.sqlite.insert_paper_fill_idempotent(
            fill_id=fill_id,
            idempotency_key=idempotency_key,
            signal_id=signal_id,
            strategy_version=sig["strategy_version"],
            symbol=sig["symbol"],
            trade_date=trade_date.strip()[:10],
            side=side.upper(),
            quantity=float(quantity),
            price=float(price),
            fee=float(fee),
            status=status.upper(),
            reason=reason,
        )

    async def replay_positions(self, strategy_version: str) -> dict[str, dict[str, float]]:
        """Deterministically reconstruct simulated holdings from append-only `paper_fills`."""
        fills = await self.storage.sqlite.list_paper_fills(
            strategy_version=strategy_version, limit=10000
        )
        positions: dict[str, dict[str, float]] = {}
        for f in fills:
            if f["status"] != "FILLED":
                continue
            sym = f["symbol"]
            entry = positions.setdefault(sym, {"quantity": 0.0, "total_fees": 0.0})
            qty = float(f["quantity"])
            if f["side"] == "BUY":
                entry["quantity"] += qty
            elif f["side"] == "SELL":
                entry["quantity"] = max(0.0, entry["quantity"] - qty)
            entry["total_fees"] += float(f["fee"])
        return {
            sym: {"quantity": round(v["quantity"], 6), "total_fees": round(v["total_fees"], 4)}
            for sym, v in positions.items()
            if v["quantity"] > 1e-9 or v["total_fees"] > 0.0
        }

    async def mark_missed_signals(
        self,
        *,
        strategy_version: str,
        current_date: str,
    ) -> list[str]:
        """
        Recovery after downtime: mark expired unfilled signals whose `planned_entry_date`
        (or `signal_date`) strictly precedes `current_date` as `MISSED`. Never fabricates
        past executions.
        """
        cutoff = current_date.strip()[:10]
        signals = await self.storage.sqlite.list_paper_signals(
            strategy_version=strategy_version, status="PENDING", limit=5000
        )
        missed_ids: list[str] = []
        for sig in signals:
            due_date = str(sig.get("planned_entry_date") or sig["signal_date"])[:10]
            if due_date < cutoff:
                await self.storage.sqlite.update_paper_signal_status(sig["signal_id"], "MISSED")
                missed_ids.append(sig["signal_id"])
        return missed_ids

    async def check_data_integrity_and_maybe_freeze(
        self,
        *,
        strategy_version: str,
        bars: Sequence[dict[str, Any]],
        expected_trading_dates: Sequence[str] | None = None,
        as_of_date: str | None = None,
    ) -> dict[str, Any]:
        """
        Verify date uniqueness, calendar continuity, freshness, and ALL overlapping-date
        price/volume digests (detecting even middle-date price revisions).
        Freezes new executable targets on any anomaly while preserving read access.
        """
        state = await self.get_state(strategy_version)
        prev_digests: dict[str, str] = dict(state.get("last_data_digest") or {})
        anomalies: list[str] = []
        affected_dates: set[str] = set()

        seen_dates: set[str] = set()
        dup_dates: list[str] = []
        for b in bars:
            d_str = str(b.get("trade_date") or "")[:10]
            if not d_str:
                continue
            if d_str in seen_dates:
                dup_dates.append(d_str)
                affected_dates.add(d_str)
            seen_dates.add(d_str)
        if dup_dates:
            anomalies.append(f"duplicate_dates:{sorted(set(dup_dates))}")

        if expected_trading_dates:
            missing = sorted({d[:10] for d in expected_trading_dates} - seen_dates)
            if missing:
                anomalies.append(f"missing_trading_dates:{missing[:10]}")
                affected_dates.update(missing)

        if as_of_date and seen_dates:
            latest_bar = max(seen_dates)
            try:
                gap_days = (
                    date.fromisoformat(as_of_date[:10]) - date.fromisoformat(latest_bar)
                ).days
                if gap_days > 5:
                    anomalies.append(f"stale_data:latest={latest_bar},as_of={as_of_date[:10]}")
                    affected_dates.add(latest_bar)
            except ValueError:
                pass

        cur_digests = compute_bars_digest_map(bars)
        revised_dates = sorted(
            d for d in set(prev_digests.keys()) & set(cur_digests.keys())
            if prev_digests[d] != cur_digests[d]
        )
        if revised_dates:
            anomalies.append(f"price_revision_detected:{revised_dates[:10]}")
            affected_dates.update(revised_dates)

        merged_digests = {**prev_digests, **cur_digests}
        if anomalies:
            reason = "; ".join(anomalies)
            affected_sorted = sorted(affected_dates)
            affected_range = {
                "start": affected_sorted[0] if affected_sorted else "",
                "end": affected_sorted[-1] if affected_sorted else "",
                "dates": affected_sorted[:50],
                "anomalies": anomalies,
            }
            return await self.storage.sqlite.upsert_paper_journal_state(
                strategy_version=strategy_version,
                frozen=True,
                freeze_reason=reason,
                affected_range=affected_range,
                last_data_digest=prev_digests or cur_digests,
                audit_event={
                    "event_id": f"paud_{uuid4().hex[:16]}",
                    "event_type": "FREEZE",
                    "reason": reason,
                    "details": affected_range,
                },
            )

        return await self.storage.sqlite.upsert_paper_journal_state(
            strategy_version=strategy_version,
            frozen=state["frozen"],
            freeze_reason=state["freeze_reason"],
            affected_range=state["affected_range"],
            last_data_digest=merged_digests,
        )

    async def unfreeze_strategy(
        self,
        *,
        strategy_version: str,
        reason: str,
        reviewed_by: str = "operator",
        new_data_digest: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Clear freeze flag after operator review with explicit append-only audit entry."""
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvalidRequestError("Unfreeze reason is required for audit trail.")
        state = await self.get_state(strategy_version)
        return await self.storage.sqlite.upsert_paper_journal_state(
            strategy_version=strategy_version,
            frozen=False,
            freeze_reason="",
            affected_range={},
            last_data_digest=(
                new_data_digest if new_data_digest is not None else state["last_data_digest"]
            ),
            audit_event={
                "event_id": f"paud_{uuid4().hex[:16]}",
                "event_type": "UNFREEZE",
                "reason": clean_reason,
                "details": {
                    "reviewed_by": reviewed_by,
                    "previous_freeze_reason": state["freeze_reason"],
                },
            },
        )
