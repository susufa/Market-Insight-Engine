"""
src/acquisition/task_status.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Task status telemetry aggregation extracted from `acquisition.task_manager`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def build_acquisition_task_status(
    task_rec: dict[str, Any],
    items: list[dict[str, Any]],
    checkpoints: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute progress, throughput, ETA, failed items, and active symbol telemetry."""
    chk_by_sym = {c["symbol"]: c for c in checkpoints}
    task_rec["items"] = items

    completed_count = sum(1 for it in items if str(it.get("status", "")).upper() == "SUCCESS")
    skipped_count = sum(1 for it in items if str(it.get("status", "")).upper() == "SKIPPED")
    failed_count = sum(1 for it in items if str(it.get("status", "")).upper() == "FAILED")

    total = int(task_rec["total_symbols"])
    done = completed_count + skipped_count + failed_count
    task_rec["progress_percent"] = (done / total * 100.0) if total > 0 else 100.0

    elapsed_seconds: float | None = None
    started_raw = task_rec.get("started_at") or task_rec.get("created_at")
    if started_raw:
        try:
            start_dt = datetime.fromisoformat(str(started_raw))
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=UTC)
            finished_raw = task_rec.get("finished_at")
            if finished_raw:
                end_dt = datetime.fromisoformat(str(finished_raw))
                if end_dt.tzinfo is None:
                    end_dt = end_dt.replace(tzinfo=UTC)
            else:
                end_dt = datetime.now(UTC)
            elapsed_seconds = max(0.0, round((end_dt - start_dt).total_seconds(), 2))
        except ValueError:
            elapsed_seconds = None

    task_status = str(task_rec.get("status", "")).upper()
    terminal_statuses = {
        "SUCCESS",
        "FAILED",
        "CANCELLED",
        "PARTIAL_SUCCESS",
        "INTERRUPTED",
        "PAUSED",
    }
    if task_status in terminal_statuses:
        eta_seconds: float | None = 0.0 if task_status != "PAUSED" else None
    elif done > 0 and total > done and elapsed_seconds is not None and elapsed_seconds > 0:
        eta_seconds = round((elapsed_seconds / done) * (total - done), 2)
    else:
        eta_seconds = None

    symbols_per_minute: float | None = None
    if done > 0 and elapsed_seconds is not None and elapsed_seconds > 0.2:
        symbols_per_minute = round((done / elapsed_seconds) * 60.0, 2)

    failed_items: list[dict[str, Any]] = []
    for it in items:
        if str(it.get("status", "")).upper() == "FAILED":
            sym = str(it["symbol"])
            chk = chk_by_sym.get(sym, {})
            failed_items.append(
                {
                    "symbol": sym,
                    "error_message": (
                        it.get("error_message") or chk.get("last_error") or "Unknown error"
                    ),
                    "attempts": int(chk.get("attempts", 1)),
                }
            )

    current_symbol: str | None = None
    if task_status not in terminal_statuses:
        for item in items:
            if str(item.get("status", "")).upper() == "RUNNING":
                current_symbol = str(item["symbol"])
                break
        if current_symbol is None:
            for item in items:
                if str(item.get("status", "")).upper() == "PENDING":
                    current_symbol = str(item["symbol"])
                    break

    task_rec["completed_count"] = completed_count
    task_rec["skipped_count"] = skipped_count
    task_rec["failed_count"] = failed_count
    task_rec["skipped_symbols"] = skipped_count
    task_rec["symbols_per_minute"] = symbols_per_minute
    task_rec["failed_items"] = failed_items
    task_rec["elapsed_seconds"] = elapsed_seconds
    task_rec["eta_seconds"] = eta_seconds
    task_rec["current_symbol"] = current_symbol
    return task_rec


__all__ = ["build_acquisition_task_status"]
