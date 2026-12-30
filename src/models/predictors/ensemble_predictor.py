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

import math
import shutil
import tempfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from core.security import resolve_safe_path, sanitize_path_component
from core.version import APP_VERSION
from models.artifact_security import (
    atomic_write_bytes,
    load_json_payload,
    safe_read_bytes,
    save_json_payload,
)
from models.calibration.conformal import ConformalIntervalCalibrator
from models.predictors.base import (
    QuantPredictorAdapter,
    build_horizon_band_curves,
    extract_vol_vector,
)
from models.predictors.ensemble_weights import (
    CORE_ENSEMBLE_BASE_FAMILIES,
    _blend_member_probabilities,
    compute_dynamic_ensemble_weights,
    compute_weights_from_oos,
)
from models.thresholds import (
    ThresholdMode,
    build_threshold_policy,
    compute_state_probabilities,
)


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
        gap = max(1, int(self.horizon))
        va_start = split_end + gap
        if va_start + 5 > n:
            raise ValueError(
                f"Insufficient samples ({n}) for purged internal ensemble split "
                f"with horizon={self.horizon} (requires >= {split_end + gap + 5} samples; "
                "purge gap is never shrunk below horizon)."
            )

        X_tr_in, y_tr_in = X[:split_end], y[:split_end]
        X_va_in, y_va_in = X[va_start:], y[va_start:]
        vol_all = extract_vol_vector(X, self.feature_names)
        vol_tr_in = vol_all[:split_end] if vol_all is not None else None
        vol_va_in = vol_all[va_start:] if vol_all is not None else None

        member_preds: dict[str, np.ndarray] = {}
        member_bounds: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        member_errors: dict[str, str] = {}
        for fam in self.candidate_families:
            try:
                adapter = self._create_member(fam)
                adapter.fit_fold(X_tr_in, y_tr_in, feature_names=self.feature_names)
                p_va = adapter.predict_raw(X_va_in)
                # Use held-out residual calibration when enough internal OOS rows exist
                cal_y_src = y_va_in if len(y_va_in) >= 5 else y_tr_in
                cal_p_src = p_va if len(y_va_in) >= 5 else adapter.predict_raw(X_tr_in)
                cal_vol_src = vol_va_in if len(y_va_in) >= 5 else vol_tr_in
                f_std = float(np.std(y_tr_in, ddof=1)) if len(y_tr_in) > 1 else 0.02
                cal = ConformalIntervalCalibrator().fit(
                    cal_y_src, cal_p_src, vol_series=cal_vol_src, fallback_std=f_std
                )
                l80, u80, _, _ = cal.predict_bounds(p_va, vol=vol_va_in)
                member_preds[fam] = p_va
                member_bounds[fam] = (l80, u80)
            except Exception as exc:
                member_errors[fam] = f"{type(exc).__name__}: {exc}"
                continue

        if not member_preds:
            raise RuntimeError(
                f"No candidate base predictors succeeded during ensemble fold fit: {member_errors}"
            )

        w_res = compute_weights_from_oos(
            y_va_in,
            member_preds,
            member_bounds_80=member_bounds,
            min_oos_samples=5,
        )
        self.member_weights = list(w_res["weights"])
        self.excluded_models = list(w_res["excluded"])
        for fam, err_msg in member_errors.items():
            self.excluded_models.append({"model_family": fam, "reason": f"fit_failed: {err_msg}"})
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
        if len(oos_y_true) >= 5 and len(oos_y_pred) == len(oos_y_true):
            self.conformal.fit(
                oos_y_true,
                oos_y_pred,
                vol_series=oos_vol,
                fallback_std=in_std,
            )
            self.uncertainty_source = "conformal_ensemble_oos"
        else:
            # ML-05: Never feed 1D prediction vector `oos_y_pred` into `predict_raw(X)`!
            self.conformal.fit(
                np.asarray(y_all, dtype=float),
                np.zeros_like(np.asarray(y_all, dtype=float)),
                fallback_std=in_std,
            )
            self.uncertainty_source = "fallback_small_sample"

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
        return save_json_payload(directory, fname, payload, indent=2, ensure_ascii=False)

    def _load_model_payload(self, directory: Path, primary_filename: str) -> None:
        data = load_json_payload(directory, primary_filename)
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
                orig_primary = sanitize_path_component(
                    str(mrec["original_primary_filename"]),
                    field_name="original_primary_filename",
                )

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
                orig_path = resolve_safe_path(sub_dir, orig_primary, allow_symlinks=False)
                orig_path.write_bytes(primary_bytes)

                adapter = self._create_member(fam)
                adapter.load_safe(sub_dir)
                self.member_adapters[fam] = adapter

__all__ = [
    "CORE_ENSEMBLE_BASE_FAMILIES",
    "EnsembleQuantPredictor",
    "compute_dynamic_ensemble_weights",
    "compute_weights_from_oos",
]
