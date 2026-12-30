"""
src/models/training_retention.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Model artifact retention pruning helper extracted from `models.training_task_manager`.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import numpy as np

from core.security import validate_symbol
from models.training_task_state import DEFAULT_MODEL_RETENTION_KEEP_LATEST


def _oos_rank_key(item: dict[str, Any]) -> tuple[float, float]:
    raw_m = item.get("metrics_json")
    m = (
        json.loads(raw_m)
        if isinstance(raw_m, str)
        else (raw_m if isinstance(raw_m, dict) else {})
    )
    mae, dir_acc = m.get("mae"), m.get("dir_acc")
    mae_val = (
        float(mae)
        if isinstance(mae, (int, float)) and np.isfinite(mae)
        else float("inf")
    )
    acc_val = (
        -float(dir_acc)
        if isinstance(dir_acc, (int, float)) and np.isfinite(dir_acc)
        else 0.0
    )
    return (mae_val, acc_val)


async def prune_models_for_scope(
    storage: Any,
    *,
    delete_model_fn: Callable[[Any, str], Awaitable[bool]],
    symbol: str | None = None,
    keep_latest: int = DEFAULT_MODEL_RETENTION_KEEP_LATEST,
) -> dict[str, Any]:
    """Enforce retention per `(symbol, model_family, horizon)` keeping default/best/latest."""
    safe_keep = max(1, int(keep_latest))
    rows = await storage.sqlite.list_model_registry(
        symbol=validate_symbol(symbol) if symbol else None,
        status="ready",
        limit=500,
    )
    groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for row in rows:
        key = (
            str(row.get("symbol") or "GLOBAL"),
            str(row.get("model_family") or "unknown").lower(),
            int(row.get("horizon") or 5),
        )
        groups.setdefault(key, []).append(row)

    pruned_ids: list[str] = []
    freed_bytes = 0
    kept_count = 0

    for _grp_key, grp_rows in groups.items():
        ordered = sorted(
            grp_rows,
            key=lambda r: (str(r.get("created_at") or ""), str(r.get("model_id") or "")),
            reverse=True,
        )
        keep_ids: set[str] = {str(r["model_id"]) for r in ordered[:safe_keep]}
        for r in ordered:
            if r.get("is_default"):
                keep_ids.add(str(r["model_id"]))
        best_row = min(ordered, key=_oos_rank_key)
        keep_ids.add(str(best_row["model_id"]))

        kept_count += len(keep_ids)
        for r in ordered:
            mid = str(r["model_id"])
            if mid in keep_ids:
                continue
            size_b = int(r.get("file_size_bytes") or 0)
            if await delete_model_fn(storage, mid):
                pruned_ids.append(mid)
                freed_bytes += max(0, size_b)

    return {
        "pruned_count": len(pruned_ids),
        "kept_count": kept_count,
        "freed_bytes": freed_bytes,
        "pruned_model_ids": pruned_ids,
    }


__all__ = ["prune_models_for_scope"]
