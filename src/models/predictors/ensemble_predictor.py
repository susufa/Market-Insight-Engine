"""
src/models/predictors/ensemble_predictor.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Dynamic Walk-Forward OOS weighted ensemble predictor (`ensemble_quant_model`, `0.6.7`).

Features:
- Normalized non-negative dynamic weights from historical OOS (`MAE`, `Interval Score`, `PICP 80%`).
- Automatically excludes degenerate models (insufficient OOS samples or worse than Naive baseline),
  with safe `naive_fallback=True` retaining the top-2 finite lowest-error models when all degrade.
- Fuses point forecasts, strictly normalized 3-state direction probabilities (`sum == 1.0`),
  ensemble dispersion + Conformal 80%/95% non-crossing bounds, and `ensemble_json_v1`.
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from core.security import resolve_safe_path
from core.version import APP_VERSION
from models.artifact_security import atomic_write_bytes, atomic_write_text, safe_read_bytes
from models.calibration.conformal import ConformalIntervalCalibrator, compute_winkler_interval_score
from models.predictors.base import (
    QuantPredictorAdapter,
    build_horizon_band_curves,
    extract_vol_vector,
)
from models.thresholds import (
    ThresholdMode,
    build_threshold_policy,
    compute_state_probabilities,
)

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
    """
    Compute non-negative dynamic ensemble weights from historical Walk-Forward OOS performance.

    Each candidate dict expects:
    - `model_family`: str
    - `model_id`: str | None (optional)
    - `oos_mae`: float
    - `interval_score`: float
    - `picp_80`: float (default 0.80)
    - `sample_count`: int
    """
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

    # Strict same-footprint zero-return Naive baseline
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


class EnsembleQuantPredictor(QuantPredictorAdapter):
    """
    Multi-model dynamic weighted ensemble predictor combining Walk-Forward OOS winners,
    automatically pruning degenerate models below Naive baseline with safe fallback.
    """

    model_family = "ensemble_quant_model"
    model_name = "ensemble_quant_model"
    serialization_format = "ensemble_json_v1"

    def __init__(
        self,
        *,
        horizon: int = 5,
        model_version: str = APP_VERSION,
        candidate_families: Sequence[str] | None = None,
        models_root: Path | None = None,
    ) -> None:
        super().__init__(horizon=horizon, model_version=model_version)
        fams = [str(f).strip() for f in (candidate_families or CORE_ENSEMBLE_BASE_FAMILIES)]
        self.candidate_families: list[str] = [
            f for f in dict.fromkeys(fams) if f and f != "ensemble_quant_model"
        ] or list(CORE_ENSEMBLE_BASE_FAMILIES)
        self.models_root = models_root
        self.member_adapters: dict[str, QuantPredictorAdapter] = {}
        self.member_weights: list[dict[str, Any]] = []
        self.excluded_models: list[dict[str, Any]] = []
        self.naive_fallback: bool = False
        self.naive_mae: float | None = None
        self.vol_reduction_pct: float = 0.0

    def get_params(self) -> dict[str, Any]:
        return {
            "candidate_families": list(self.candidate_families),
            "active_members": [
                {
                    "model_family": w["model_family"],
                    "weight": w["weight"],
                }
                for w in self.member_weights
            ],
            "naive_fallback": self.naive_fallback,
            "naive_mae": self.naive_mae,
            "vol_reduction_pct": self.vol_reduction_pct,
        }

    def _create_member(self, family: str) -> QuantPredictorAdapter:
        from models.predictors.factory import create_quant_predictor

        return create_quant_predictor(
            family,
            horizon=self.horizon,
            model_version=self.model_version,
            models_root=self.models_root,
        )

    def fit_fold(
        self,
        X: np.ndarray,
        y: np.ndarray,
        *,
        feature_names: list[str],
    ) -> None:
        """
        Fit candidate base models strictly on `(X, y)` using an internal chronological
        holdout to derive non-leaking dynamic weights, then refit active members on full fold.
        """
        self.feature_names = list(feature_names)
        n = len(y)
        if n < 20:
            raise ValueError(f"EnsembleQuantPredictor requires >= 20 samples in fold, got {n}.")

        split_end = max(12, int(n * 0.70))
        gap = min(self.horizon, max(1, (n - split_end) // 3))
        va_start = split_end + gap
        if va_start + 5 > n:
            va_start = max(10, n - 5)
            split_end = max(8, va_start - 1)

        X_tr_in, y_tr_in = X[:split_end], y[:split_end]
        X_va_in, y_va_in = X[va_start:], y[va_start:]
        vol_all = extract_vol_vector(X, self.feature_names)
        vol_tr_in = vol_all[:split_end] if vol_all is not None else None
        vol_va_in = vol_all[va_start:] if vol_all is not None else None

        member_preds: dict[str, np.ndarray] = {}
        member_bounds: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for fam in self.candidate_families:
            try:
                adapter = self._create_member(fam)
                adapter.fit_fold(X_tr_in, y_tr_in, feature_names=self.feature_names)
                p_va = adapter.predict_raw(X_va_in)
                p_tr = adapter.predict_raw(X_tr_in)
                f_std = float(np.std(y_tr_in, ddof=1)) if len(y_tr_in) > 1 else 0.02
                cal = ConformalIntervalCalibrator().fit(
                    y_tr_in, p_tr, vol_series=vol_tr_in, fallback_std=f_std
                )
                l80, u80, _, _ = cal.predict_bounds(p_va, vol=vol_va_in)
                member_preds[fam] = p_va
                member_bounds[fam] = (l80, u80)
            except Exception:
                continue

        if not member_preds:
            raise RuntimeError("No candidate base predictors succeeded during ensemble fold fit.")

        w_res = compute_weights_from_oos(
            y_va_in,
            member_preds,
            member_bounds_80=member_bounds,
            min_oos_samples=5,
        )
        self.member_weights = list(w_res["weights"])
        self.excluded_models = list(w_res["excluded"])
        self.naive_fallback = bool(w_res["naive_fallback"])
        self.naive_mae = w_res["naive_mae"]

        if not self.member_weights:
            first_fam = next(iter(member_preds))
            self.member_weights = [
                {
                    "model_family": first_fam,
                    "model_id": None,
                    "weight": 1.0,
                    "oos_mae": 0.0,
                    "interval_score": 0.0,
                    "picp_80": 0.80,
                    "sample_count": len(y_va_in),
                }
            ]

        self.member_adapters.clear()
        for row in self.member_weights:
            fam = str(row["model_family"])
            full_adapter = self._create_member(fam)
            oos_p = member_preds.get(fam)
            full_adapter.fit_and_calibrate(
                X=X,
                y=y,
                feature_names=self.feature_names,
                train_end=self.train_end or datetime.now(),
                oos_y_true=y_va_in if oos_p is not None and len(oos_p) >= 5 else None,
                oos_y_pred=oos_p if oos_p is not None and len(oos_p) >= 5 else None,
                oos_vol=vol_va_in,
            )
            self.member_adapters[fam] = full_adapter

    def bind_precomputed_members(
        self,
        *,
        feature_names: list[str],
        train_end: datetime,
        member_adapters: dict[str, QuantPredictorAdapter],
        weights_report: dict[str, Any],
        y_all: np.ndarray,
        oos_y_true: np.ndarray,
        oos_y_pred: np.ndarray,
        oos_vol: np.ndarray | None = None,
        vol_reduction_pct: float = 0.0,
    ) -> None:
        """
        Bind already-fitted final member adapters cleanly (used by `WalkForwardArena` and
        standalone ensemble training) and calibrate ensemble OOS conformal intervals.
        """
        self.feature_names = list(feature_names)
        self.train_end = train_end
        self.member_weights = list(weights_report.get("weights", []))
        self.excluded_models = list(weights_report.get("excluded", []))
        self.naive_fallback = bool(weights_report.get("naive_fallback", False))
        self.naive_mae = weights_report.get("naive_mae")
        self.vol_reduction_pct = round(float(vol_reduction_pct), 2)

        active_fams = {str(w["model_family"]) for w in self.member_weights}
        self.member_adapters = {
            fam: ad for fam, ad in member_adapters.items() if fam in active_fams
        }
        if not self.member_adapters:
            raise RuntimeError("Cannot bind EnsembleQuantPredictor with zero active members.")

        in_std = float(np.std(y_all, ddof=1)) if len(y_all) > 1 else 0.02
        if len(oos_y_true) >= 5:
            self.conformal.fit(
                oos_y_true,
                oos_y_pred,
                vol_series=oos_vol,
                fallback_std=in_std,
            )
            self.uncertainty_source = "conformal_ensemble_oos"
        else:
            preds = self.predict_raw(oos_y_pred)
            self.conformal.fit(y_all, preds, fallback_std=in_std)
            self.uncertainty_source = self.conformal.method

        self.threshold_policy = build_threshold_policy(
            y_all, horizon=self.horizon, mode=ThresholdMode.HORIZON_SCALED
        )
        self.effective_family = self.model_family
        self.fitted = True

    def predict_raw(self, X: np.ndarray) -> np.ndarray:
        if not self.member_adapters or not self.member_weights:
            raise RuntimeError("EnsembleQuantPredictor has no loaded members.")
        arr = np.atleast_2d(np.asarray(X, dtype=float))
        acc = np.zeros(arr.shape[0], dtype=float)
        w_tot = 0.0
        for row in self.member_weights:
            fam = str(row["model_family"])
            w = max(0.0, float(row.get("weight", 0.0)))
            adapter = self.member_adapters.get(fam)
            if adapter is None or w <= 0.0:
                continue
            member_p = np.asarray(adapter.predict_raw(arr), dtype=float)
            member_p = np.where(np.isfinite(member_p), member_p, 0.0)
            acc += w * member_p
            w_tot += w
        if w_tot > 1e-12:
            acc = acc / w_tot
        return np.asarray(acc, dtype=float)

    def raw_feature_importances(self) -> np.ndarray:
        n_feat = max(1, len(self.feature_names))
        agg = np.zeros(n_feat, dtype=float)
        w_tot = 0.0
        for row in self.member_weights:
            fam = str(row["model_family"])
            w = max(0.0, float(row.get("weight", 0.0)))
            adapter = self.member_adapters.get(fam)
            if adapter is None or w <= 0.0:
                continue
            imp = np.abs(np.asarray(adapter.raw_feature_importances(), dtype=float))
            if len(imp) != n_feat:
                continue
            s = float(np.sum(imp))
            if s > 1e-12:
                agg += w * (imp / s)
                w_tot += w
        if w_tot <= 1e-12:
            return np.ones(n_feat, dtype=float)
        return np.asarray(agg / w_tot, dtype=float)

    def predict_latest(
        self,
        X_last: np.ndarray,
        *,
        as_of: datetime,
        horizon: int | None = None,
    ) -> dict[str, Any]:
        """Compute fused point forecast, conformal+dispersion 80%/95% bands, and 3-state probs."""
        if not self.fitted or not self.member_adapters:
            raise RuntimeError("Predictor 'ensemble_quant_model' is not fitted.")
        eff_h = max(1, min(60, int(horizon or self.horizon)))
        X_mat = np.atleast_2d(np.asarray(X_last, dtype=float))
        row_last = X_mat[-1:]
        vol_vec = extract_vol_vector(row_last, self.feature_names)
        vol_latest = float(vol_vec[0]) if vol_vec is not None else None

        active_policy = (
            self.threshold_policy
            if self.threshold_policy.horizon == eff_h
            else build_threshold_policy(
                None,
                horizon=eff_h,
                mode=ThresholdMode.HORIZON_SCALED,
                base_pct=self.threshold_policy.base_pct,
                base_horizon=self.threshold_policy.base_horizon,
            )
        )

        member_pts: list[tuple[float, float]] = []
        member_r80: list[tuple[float, float]] = []
        member_r95: list[tuple[float, float]] = []
        member_probs: list[tuple[float, dict[str, float]]] = []

        for row in self.member_weights:
            fam = str(row["model_family"])
            w = max(0.0, float(row.get("weight", 0.0)))
            adapter = self.member_adapters.get(fam)
            if adapter is None or w <= 0.0:
                continue
            pt_i = float(adapter.predict_raw(row_last)[-1])
            if not np.isfinite(pt_i):
                pt_i = 0.0
            mlo80, mup80, mlo95, mup95 = adapter.conformal.predict_bounds(
                np.asarray([pt_i], dtype=float), vol=vol_latest
            )
            r80_i = max(1e-4, float((mup80[0] - mlo80[0]) * 0.5))
            r95_i = max(r80_i, float((mup95[0] - mlo95[0]) * 0.5))
            std_i = max(1e-4, r80_i / 1.2816)
            probs_i = compute_state_probabilities(pt_i, std_i, active_policy)
            member_pts.append((w, pt_i))
            member_r80.append((w, r80_i))
            member_r95.append((w, r95_i))
            member_probs.append((w, probs_i))

        if not member_pts:
            raise RuntimeError("No active weighted member produced a prediction.")

        w_sum = sum(w for w, _ in member_pts) or 1.0
        pt = sum(w * v for w, v in member_pts) / w_sum
        if not np.isfinite(pt):
            pt = 0.0

        # Ensemble disagreement variance + weighted member conformal widths + ensemble conformal
        disp_var = sum(w * ((v - pt) ** 2) for w, v in member_pts) / w_sum
        disp_std = math.sqrt(max(0.0, disp_var))
        avg_r80 = sum(w * r for w, r in member_r80) / w_sum
        avg_r95 = sum(w * r for w, r in member_r95) / w_sum

        ens_lo80, ens_up80, ens_lo95, ens_up95 = self.conformal.predict_bounds(
            np.asarray([pt], dtype=float), vol=vol_latest
        )
        cal_r80 = max(1e-4, float((ens_up80[0] - ens_lo80[0]) * 0.5))
        cal_r95 = max(cal_r80, float((ens_up95[0] - ens_lo95[0]) * 0.5))

        member_blend_r80 = math.hypot(avg_r80, 1.2816 * disp_std)
        member_blend_r95 = math.hypot(avg_r95, 1.9600 * disp_std)

        final_r80 = 0.65 * cal_r80 + 0.35 * member_blend_r80
        final_r95 = max(final_r80, 0.65 * cal_r95 + 0.35 * member_blend_r95)

        lo80 = pt - final_r80
        up80 = pt + final_r80
        lo95 = min(lo80, pt - final_r95)
        up95 = max(up80, pt + final_r95)

        probs = _blend_member_probabilities(member_probs)
        curves = build_horizon_band_curves(
            point_estimate=pt,
            lo80=lo80,
            up80=up80,
            lo95=lo95,
            up95=up95,
            horizon=eff_h,
        )

        imp_arr = np.abs(np.asarray(self.raw_feature_importances(), dtype=float))
        total_imp = float(np.sum(imp_arr)) + 1e-9
        feat_imp = {
            name: round(float(val / total_imp), 4)
            for name, val in zip(self.feature_names, imp_arr, strict=False)
        }
        top5 = dict(sorted(feat_imp.items(), key=lambda kv: kv[1], reverse=True)[:5])

        return {
            "point_estimate": round(pt, 5),
            "lower_bound": round(lo80, 5),
            "upper_bound": round(up80, 5),
            "lower_bound_95": round(lo95, 5),
            "upper_bound_95": round(up95, 5),
            "confidence": 0.80,
            "probabilities": probs,
            "threshold_policy": active_policy.model_dump(mode="json"),
            "uncertainty_source": self.uncertainty_source,
            "conformal_calibration": self.conformal.to_dict(),
            "band_80_lower": curves["band_80_lower"],
            "band_80_upper": curves["band_80_upper"],
            "band_95_lower": curves["band_95_lower"],
            "band_95_upper": curves["band_95_upper"],
            "point_curve": curves["point_curve"],
            "feature_importance": top5,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "model_family": self.model_family,
            "effective_family": self.effective_family,
            "fallback_used": self.naive_fallback,
            "fallback_reason": "naive_fallback" if self.naive_fallback else None,
            "ensemble_weights": list(self.member_weights),
            "ensemble_meta": {
                "naive_fallback": self.naive_fallback,
                "naive_mae": self.naive_mae,
                "excluded_models": list(self.excluded_models),
                "member_count": len(self.member_weights),
                "dispersion_std": round(disp_std, 6),
                "vol_reduction_pct": self.vol_reduction_pct,
            },
            "as_of": as_of,
        }

    def _save_model_payload(self, directory: Path) -> str:
        """
        Persist ensemble weights and every member adapter cleanly as flat non-pickle files
        inside `directory` (complying with `verify_manifest_and_files` strict flat layout).
        """
        fname = f"{self.model_name}_{self.model_version}.json"
        target = Path(resolve_safe_path(directory, fname, allow_symlinks=False))

        member_records: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="mie_ens_save_") as tmp_str:
            tmp_root = Path(tmp_str)
            for idx, row in enumerate(self.member_weights):
                fam = str(row["model_family"])
                adapter = self.member_adapters.get(fam)
                if adapter is None:
                    continue
                sub_dir = tmp_root / f"m_{idx}"
                sub_dir.mkdir(parents=True, exist_ok=True)
                primary_path = adapter.save_safe(sub_dir)
                meta_path = sub_dir / "adapter_meta.json"

                flat_meta_name = f"member_{idx:02d}_adapter_meta.json"
                flat_primary_name = f"member_{idx:02d}_{primary_path.name}"
                atomic_write_bytes(
                    Path(resolve_safe_path(directory, flat_meta_name, allow_symlinks=False)),
                    meta_path.read_bytes(),
                    allowed_root=directory,
                )
                atomic_write_bytes(
                    Path(resolve_safe_path(directory, flat_primary_name, allow_symlinks=False)),
                    primary_path.read_bytes(),
                    allowed_root=directory,
                )
                member_records.append(
                    {
                        "model_family": fam,
                        "model_id": row.get("model_id"),
                        "weight": row["weight"],
                        "oos_mae": row.get("oos_mae"),
                        "interval_score": row.get("interval_score"),
                        "picp_80": row.get("picp_80"),
                        "sample_count": row.get("sample_count"),
                        "adapter_meta_file": flat_meta_name,
                        "primary_file": flat_primary_name,
                        "original_primary_filename": primary_path.name,
                    }
                )

        payload = {
            "serialization_format": self.serialization_format,
            "model_family": self.model_family,
            "candidate_families": self.candidate_families,
            "member_weights": self.member_weights,
            "excluded_models": self.excluded_models,
            "naive_fallback": self.naive_fallback,
            "naive_mae": self.naive_mae,
            "vol_reduction_pct": self.vol_reduction_pct,
            "members": member_records,
        }
        atomic_write_text(
            target,
            json.dumps(payload, indent=2, ensure_ascii=False),
            allowed_root=directory,
        )
        return fname

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        target = Path(resolve_safe_path(directory, primary_filename, allow_symlinks=False))
        data = json.loads(safe_read_bytes(target, allowed_root=directory).decode("utf-8"))
        self.candidate_families = [str(f) for f in data.get("candidate_families", [])]
        self.member_weights = list(data.get("member_weights", []))
        self.excluded_models = list(data.get("excluded_models", []))
        self.naive_fallback = bool(data.get("naive_fallback", False))
        self.naive_mae = data.get("naive_mae")
        self.vol_reduction_pct = float(data.get("vol_reduction_pct", 0.0))

        self.member_adapters.clear()
        with tempfile.TemporaryDirectory(prefix="mie_ens_load_") as tmp_str:
            tmp_root = Path(tmp_str)
            for idx, mrec in enumerate(data.get("members", [])):
                fam = str(mrec["model_family"])
                flat_meta = str(mrec["adapter_meta_file"])
                flat_primary = str(mrec["primary_file"])
                orig_primary = str(mrec["original_primary_filename"])

                sub_dir = tmp_root / f"m_{idx}"
                sub_dir.mkdir(parents=True, exist_ok=True)
                meta_bytes = safe_read_bytes(
                    Path(resolve_safe_path(directory, flat_meta, allow_symlinks=False)),
                    allowed_root=directory,
                )
                primary_bytes = safe_read_bytes(
                    Path(resolve_safe_path(directory, flat_primary, allow_symlinks=False)),
                    allowed_root=directory,
                )
                shutil.rmtree(sub_dir, ignore_errors=True)
                sub_dir.mkdir(parents=True, exist_ok=True)
                (sub_dir / "adapter_meta.json").write_bytes(meta_bytes)
                (sub_dir / orig_primary).write_bytes(primary_bytes)

                adapter = self._create_member(fam)
                adapter.load_safe(sub_dir)
                self.member_adapters[fam] = adapter
