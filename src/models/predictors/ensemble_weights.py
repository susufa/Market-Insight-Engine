"""
src/models/predictors/ensemble_weights.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Dynamic OOS ensemble weighting and probability blending extracted from `ensemble_predictor.py`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from models.calibration.conformal import compute_winkler_interval_score

CORE_ENSEMBLE_BASE_FAMILIES: tuple[str, ...] = (
    "lightgbm",
    "xgboost",
    "hist_gbm",
    "ridge",
    "elasticnet_vol",
    "ets_arima",
)


def _normalize_weights_exact(raw_scores: list[float]) -> list[float]:
    """Normalize positive scores to exact sum `1.0` with non-negative weights."""
    if not raw_scores:
        return []
    total = sum(max(0.0, s) for s in raw_scores)
    if total <= 1e-12:
        eq = 1.0 / len(raw_scores)
        weights = [round(eq, 6) for _ in raw_scores]
    else:
        weights = [round(max(0.0, s) / total, 6) for s in raw_scores]
    diff = round(1.0 - sum(weights), 6)
    if weights:
        max_idx = max(range(len(weights)), key=lambda i: weights[i])
        weights[max_idx] = round(max(0.0, weights[max_idx] + diff), 6)
    return weights


def compute_dynamic_ensemble_weights(
    candidates: Sequence[dict[str, Any]],
    *,
    naive_mae: float | None = None,
    min_oos_samples: int = 5,
    temperature: float = 0.25,
) -> dict[str, Any]:
    """Compute non-negative dynamic ensemble weights from historical Walk-Forward OOS."""
    valid_finite: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for item in candidates:
        fam = str(item.get("model_family", "")).strip()
        if not fam or fam == "ensemble_quant_model":
            continue
        cnt = int(item.get("sample_count", 0))
        mae = float(item.get("oos_mae", float("nan")))
        is_80 = float(item.get("interval_score", item.get("interval_score_80", float("nan"))))
        picp_80 = float(item.get("picp_80", 0.80))
        if cnt < min_oos_samples:
            excluded.append(
                {
                    "model_family": fam,
                    "model_id": item.get("model_id"),
                    "reason": "insufficient_oos_samples",
                    "oos_mae": None if not math.isfinite(mae) else round(mae, 5),
                }
            )
            continue
        if (
            not math.isfinite(mae)
            or mae < 0.0
            or not math.isfinite(is_80)
            or is_80 < 0.0
            or not math.isfinite(picp_80)
        ):
            excluded.append(
                {
                    "model_family": fam,
                    "model_id": item.get("model_id"),
                    "reason": "non_finite_metrics",
                    "oos_mae": None,
                }
            )
            continue
        valid_finite.append(
            {
                "model_family": fam,
                "model_id": item.get("model_id"),
                "oos_mae": mae,
                "interval_score": is_80,
                "picp_80": picp_80,
                "sample_count": cnt,
            }
        )

    eff_naive_mae = (
        float(naive_mae)
        if naive_mae is not None and math.isfinite(naive_mae) and naive_mae > 0.0
        else None
    )

    beating_naive: list[dict[str, Any]] = []
    failed_naive: list[dict[str, Any]] = []
    for cand in valid_finite:
        if eff_naive_mae is not None and cand["oos_mae"] >= eff_naive_mae:
            failed_naive.append(cand)
        else:
            beating_naive.append(cand)

    naive_fallback = False
    if beating_naive:
        selected = list(beating_naive)
        for bad in failed_naive:
            excluded.append(
                {
                    "model_family": bad["model_family"],
                    "model_id": bad.get("model_id"),
                    "reason": "worse_than_naive",
                    "oos_mae": round(bad["oos_mae"], 5),
                }
            )
    elif valid_finite:
        naive_fallback = True
        ordered = sorted(
            valid_finite,
            key=lambda c: (float(c["oos_mae"]), float(c["interval_score"]), str(c["model_family"])),
        )
        selected = ordered[:2]
        for trimmed in ordered[2:]:
            excluded.append(
                {
                    "model_family": trimmed["model_family"],
                    "model_id": trimmed.get("model_id"),
                    "reason": "worse_than_naive_excluded",
                    "oos_mae": round(trimmed["oos_mae"], 5),
                }
            )
    else:
        return {
            "weights": [],
            "excluded": excluded,
            "naive_fallback": True,
            "naive_mae": round(eff_naive_mae, 5) if eff_naive_mae is not None else None,
        }

    ref_mae = max(1e-6, float(np.median([c["oos_mae"] for c in selected])))
    ref_is = max(1e-6, float(np.median([c["interval_score"] for c in selected])))
    temp = max(0.05, float(temperature))

    losses: list[float] = []
    for cand in selected:
        mae_term = float(cand["oos_mae"]) / ref_mae
        is_term = float(cand["interval_score"]) / ref_is
        picp_pen = abs(float(cand["picp_80"]) - 0.80)
        losses.append(0.60 * mae_term + 0.30 * is_term + 0.10 * picp_pen)

    min_loss = min(losses)
    raw_weights = [math.exp(-max(0.0, loss - min_loss) / temp) for loss in losses]
    norm_weights = _normalize_weights_exact(raw_weights)

    member_weights: list[dict[str, Any]] = []
    for cand, w in zip(selected, norm_weights, strict=False):
        member_weights.append(
            {
                "model_family": cand["model_family"],
                "model_id": cand.get("model_id"),
                "weight": float(w),
                "oos_mae": round(float(cand["oos_mae"]), 5),
                "interval_score": round(float(cand["interval_score"]), 5),
                "picp_80": round(float(cand["picp_80"]), 4),
                "sample_count": int(cand["sample_count"]),
            }
        )
    member_weights.sort(key=lambda r: (-float(r["weight"]), str(r["model_family"])))
    return {
        "weights": member_weights,
        "excluded": excluded,
        "naive_fallback": naive_fallback,
        "naive_mae": round(eff_naive_mae, 5) if eff_naive_mae is not None else None,
    }


def compute_weights_from_oos(
    y_true: np.ndarray,
    member_preds: dict[str, np.ndarray],
    *,
    member_bounds_80: Mapping[str, tuple[np.ndarray, np.ndarray]] | None = None,
    member_ids: Mapping[str, str | None] | None = None,
    min_oos_samples: int = 5,
) -> dict[str, Any]:
    """Evaluate member OOS arrays against a strict zero-return Naive baseline on `y_true`."""
    yt = np.asarray(y_true, dtype=float)
    finite_y = np.isfinite(yt)
    if int(np.sum(finite_y)) == 0:
        return {
            "weights": [],
            "excluded": [],
            "naive_fallback": True,
            "naive_mae": None,
        }

    naive_mae = float(np.mean(np.abs(yt[finite_y])))
    fallback_rad = max(1e-4, 1.2816 * float(np.std(yt[finite_y])))
    candidates: list[dict[str, Any]] = []

    for fam, pred_arr in member_preds.items():
        if fam == "ensemble_quant_model":
            continue
        yp = np.asarray(pred_arr, dtype=float)
        if len(yp) != len(yt):
            candidates.append(
                {
                    "model_family": fam,
                    "model_id": (member_ids or {}).get(fam),
                    "oos_mae": float("nan"),
                    "interval_score": float("nan"),
                    "picp_80": 0.0,
                    "sample_count": 0,
                }
            )
            continue
        valid = finite_y & np.isfinite(yp)
        n_valid = int(np.sum(valid))
        if n_valid < min_oos_samples:
            candidates.append(
                {
                    "model_family": fam,
                    "model_id": (member_ids or {}).get(fam),
                    "oos_mae": float("nan"),
                    "interval_score": float("nan"),
                    "picp_80": 0.0,
                    "sample_count": n_valid,
                }
            )
            continue

        yt_v = yt[valid]
        yp_v = yp[valid]
        mae_v = float(np.mean(np.abs(yt_v - yp_v)))

        if member_bounds_80 and fam in member_bounds_80:
            lo80_arr, up80_arr = member_bounds_80[fam]
            lo_v = np.asarray(lo80_arr, dtype=float)[valid]
            up_v = np.asarray(up80_arr, dtype=float)[valid]
            is_80 = compute_winkler_interval_score(yt_v, lo_v, up_v, alpha=0.20)
            picp_80 = float(np.mean((yt_v >= lo_v) & (yt_v <= up_v)))
        else:
            lo_v = yp_v - fallback_rad
            up_v = yp_v + fallback_rad
            is_80 = compute_winkler_interval_score(yt_v, lo_v, up_v, alpha=0.20)
            picp_80 = float(np.mean((yt_v >= lo_v) & (yt_v <= up_v)))

        candidates.append(
            {
                "model_family": fam,
                "model_id": (member_ids or {}).get(fam),
                "oos_mae": mae_v,
                "interval_score": is_80,
                "picp_80": picp_80,
                "sample_count": n_valid,
            }
        )

    return compute_dynamic_ensemble_weights(
        candidates,
        naive_mae=naive_mae,
        min_oos_samples=min_oos_samples,
    )


def _blend_member_probabilities(
    member_probs: Sequence[tuple[float, dict[str, float]]],
) -> dict[str, float]:
    """Fuse non-negative member `[up, flat, down]` distributions to exact sum `1.0`."""
    up = 0.0
    flat = 0.0
    down = 0.0
    w_sum = 0.0
    for w, probs in member_probs:
        weight = max(0.0, float(w))
        if weight <= 0.0:
            continue
        p_up = max(0.0, float(probs.get("up", 0.0)))
        p_flat = max(0.0, float(probs.get("flat", 0.0)))
        p_down = max(0.0, float(probs.get("down", 0.0)))
        tot = p_up + p_flat + p_down
        if tot <= 1e-12:
            continue
        up += weight * (p_up / tot)
        flat += weight * (p_flat / tot)
        down += weight * (p_down / tot)
        w_sum += weight

    if w_sum <= 1e-12:
        return {"up": 0.3333, "flat": 0.3334, "down": 0.3333}

    vals = [max(0.0, up / w_sum), max(0.0, flat / w_sum), max(0.0, down / w_sum)]
    norm = sum(vals) or 1.0
    rounded = [round(v / norm, 4) for v in vals]
    rem = round(1.0 - sum(rounded), 4)
    max_idx = max(range(3), key=lambda i: rounded[i])
    rounded[max_idx] = round(max(0.0, min(1.0, rounded[max_idx] + rem)), 4)
    return {"up": rounded[0], "flat": rounded[1], "down": rounded[2]}


__all__ = [
    "CORE_ENSEMBLE_BASE_FAMILIES",
    "_blend_member_probabilities",
    "_normalize_weights_exact",
    "compute_dynamic_ensemble_weights",
    "compute_weights_from_oos",
]
