"""
src/models/arena.py
~~~~~~~~~~~~~~~~~~~
Same-footprint Walk-Forward Arena (`0.6.6`) comparing multiple quantitative model families
(`lightgbm`, `xgboost`, `hist_gbm`, `catboost`, `ridge`, `elasticnet_vol`, `ets_arima`)
under identical chronological splits, identical OOS date hashes, conformal interval calibration,
and zero-pickle safe artifact persistence.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import polars as pl

from core.exceptions import DataLeakageDetectedError
from core.security import resolve_safe_path, sanitize_path_component
from core.version import APP_VERSION
from models.artifact_security import (
    ArtifactFileRecord,
    ModelManifest,
    atomic_write_text,
    compute_sha256_file,
    verify_manifest_and_files,
)
from models.calibration.conformal import ConformalIntervalCalibrator, compute_winkler_interval_score
from models.feature_pipeline import (
    FEATURE_SCHEMA_HASH,
    FEATURE_SCHEMA_VERSION,
    QuantFeaturePipeline,
)
from models.metrics import MetricRegistry
from models.predictors.base import QuantPredictorAdapter, extract_vol_vector
from models.predictors.ensemble_predictor import (
    CORE_ENSEMBLE_BASE_FAMILIES,
    EnsembleQuantPredictor,
    compute_weights_from_oos,
)
from models.predictors.factory import (
    DEFAULT_ARENA_FAMILIES,
    create_quant_predictor,
    normalize_quant_family,
)
from models.thresholds import ThresholdMode, build_threshold_policy
from models.validation.leakage_guard import LeakageGuard
from models.validation.splitter import TimeSeriesSplitter


def persist_quant_adapter_safely(
    *,
    adapter: QuantPredictorAdapter,
    symbol: str,
    region: str,
    horizon: int,
    feat_names: list[str],
    metrics: dict[str, Any],
    train_start: datetime,
    train_end: datetime,
    staging_dir: Path,
    models_root: Path,
) -> dict[str, Any]:
    """Persist fitted `QuantPredictorAdapter` atomically inside `models_root` with SHA-256."""
    sym_slug = symbol.lower().replace(".", "_")
    fam_slug = str(adapter.model_family).replace(":", "_").strip("_-") or "model"
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    raw_model_id = f"mdl_{sym_slug}_{fam_slug[:20]}_{horizon}_{stamp}_{uuid4().hex[:6]}"
    if len(raw_model_id) > 64:
        raw_model_id = f"mdl_{fam_slug[:24]}_h{horizon}_{stamp}_{uuid4().hex[:6]}"
    model_id = sanitize_path_component(raw_model_id[:64].rstrip("_-"), field_name="model_id")

    stage_art_dir = staging_dir / model_id
    stage_art_dir.mkdir(parents=True, exist_ok=True)
    primary_path = adapter.save_safe(stage_art_dir)

    trained_at = datetime.now(UTC).isoformat()
    schema_meta: dict[str, Any] = {
        "model_id": model_id,
        "symbol": symbol,
        "region": region,
        "model_family": adapter.model_family,
        "effective_family": adapter.effective_family,
        "fallback_used": adapter.fallback_used,
        "fallback_reason": adapter.fallback_reason,
        "horizon": horizon,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "feature_schema_hash": FEATURE_SCHEMA_HASH,
        "feature_names": feat_names,
        "conformal": adapter.conformal.to_dict(),
        "metrics": metrics,
        "trained_at": trained_at,
    }
    schema_meta_path = Path(
        resolve_safe_path(stage_art_dir, "schema_meta.json", allow_symlinks=False)
    )
    atomic_write_text(
        schema_meta_path,
        json.dumps(schema_meta, indent=2, ensure_ascii=False),
        allowed_root=stage_art_dir,
    )

    files_map: dict[str, ArtifactFileRecord] = {}
    total_bytes = 0
    for fpath in sorted(stage_art_dir.iterdir()):
        if fpath.is_file() and fpath.name != "manifest.json":
            size_b = int(fpath.stat().st_size)
            total_bytes += size_b
            files_map[fpath.name] = ArtifactFileRecord(
                sha256=compute_sha256_file(fpath),
                size_bytes=max(1, size_b),
            )

    primary_sha256 = files_map[primary_path.name].sha256
    manifest = ModelManifest(
        model_id=model_id,
        model_name=adapter.model_name,
        model_version=adapter.model_version,
        scope="per_symbol",
        symbol=symbol,
        market=region,
        timeframe="1d",
        horizon=horizon,
        feature_names=feat_names,
        feature_schema_hash=FEATURE_SCHEMA_HASH,
        config_fingerprint=adapter.config_fingerprint(),
        serialization_format=adapter.serialization_format,
        params=adapter.get_params(),
        threshold_policy=adapter.threshold_policy.model_dump(mode="json"),
        uncertainty_source=adapter.uncertainty_source,
        residual_std=max(1e-4, float(adapter.conformal.radius_80 / 1.2816)),
        train_end=train_end.isoformat(),
        train_date_range=(train_start.isoformat(), train_end.isoformat()),
        evaluation_summary=metrics,
        created_at=trained_at,
        files=files_map,
    )
    manifest_path = Path(resolve_safe_path(stage_art_dir, "manifest.json", allow_symlinks=False))
    atomic_write_text(
        manifest_path,
        manifest.model_dump_json(indent=2),
        allowed_root=stage_art_dir,
    )

    models_root.mkdir(parents=True, exist_ok=True)
    final_dir = Path(resolve_safe_path(models_root, model_id, allow_symlinks=False))
    if final_dir.exists():
        shutil.rmtree(final_dir, ignore_errors=True)
    shutil.move(str(stage_art_dir), str(final_dir))

    verify_manifest_and_files(final_dir, allowed_root=models_root)
    final_primary_path = Path(resolve_safe_path(final_dir, primary_path.name, allow_symlinks=False))
    return {
        "model_id": model_id,
        "symbol": symbol,
        "model_name": adapter.model_name,
        "model_version": adapter.model_version,
        "model_family": adapter.model_family,
        "effective_family": adapter.effective_family,
        "fallback_used": adapter.fallback_used,
        "fallback_reason": adapter.fallback_reason,
        "horizon": horizon,
        "timeframe": "1d",
        "artifact_path": str(final_dir),
        "primary_artifact": str(final_primary_path),
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "sha256": primary_sha256,
        "file_size_bytes": total_bytes,
        "metrics": metrics,
        "created_at": trained_at,
    }


def _build_purged_splits(
    *,
    dates: list[datetime],
    horizon: int,
    symbol: str,
) -> list[tuple[list[int], list[int]]]:
    n_samples = len(dates)
    if n_samples < 12:
        raise ValueError(
            f"Insufficient valid samples ({n_samples}) after warmup for '{symbol}' @ h={horizon}."
        )
    min_train = max(12, min(int(n_samples * 0.50), max(24, n_samples - horizon - 8)))
    remaining = max(0, n_samples - min_train - horizon)
    splits: list[tuple[list[int], list[int]]] = []
    if remaining >= 4:
        test_size = max(4, min(20, remaining // 3 or remaining))
        step_size = max(4, test_size)
        splitter = TimeSeriesSplitter(
            min_train_size=min_train,
            test_size=test_size,
            step_size=step_size,
            gap_size=horizon,
            mode="expanding",
            label_horizon=horizon,
        )
        splits = list(splitter.split(n_samples))
    if not splits:
        eff_train = max(10, n_samples - horizon - 3)
        if eff_train >= 8 and eff_train + horizon < n_samples:
            splits = [(list(range(0, eff_train)), list(range(eff_train + horizon, n_samples)))]
    if not splits:
        raise ValueError(
            f"Unable to construct purged walk-forward split (n={n_samples}, h={horizon})."
        )

    for tr_idx, va_idx in splits:
        LeakageGuard.assert_purged_walk_forward_split(tr_idx, va_idx, dates, horizon=horizon)
    return splits


def _safe_ic(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    if len(y_true) < 3:
        return 0.0
    std_t = float(np.std(y_true))
    std_p = float(np.std(y_pred))
    if std_t < 1e-12 or std_p < 1e-12:
        return 0.0
    val = float(np.corrcoef(y_true, y_pred)[0, 1])
    if not np.isfinite(val):
        return 0.0
    return round(max(-1.0, min(1.0, val)), 4)


def run_walk_forward_arena_sync(
    *,
    panel_df: pl.DataFrame,
    benchmark_df: pl.DataFrame | None,
    symbol: str,
    region: str,
    benchmark_symbol: str | None,
    horizon: int,
    families: list[str] | tuple[str, ...] | None,
    staging_dir: Path,
    models_root: Path,
    cancel_check: Callable[[], None] | None = None,
    on_model_step: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """
    Evaluate all selected model families on the EXACT same Walk-Forward splits and OOS date set,
    calibrating 80%/95% conformal intervals cleanly without lookahead and persisting safe artifacts.
    """
    t0 = time.perf_counter()
    clean_families: list[str] = []
    for raw_fam in families or DEFAULT_ARENA_FAMILIES:
        fam = normalize_quant_family(raw_fam)
        if fam not in clean_families:
            clean_families.append(fam)
    if len(clean_families) < 1:
        clean_families = list(DEFAULT_ARENA_FAMILIES)

    if cancel_check:
        cancel_check()

    pipeline = QuantFeaturePipeline(horizon=horizon, standardize=False)
    X, y, dates, feat_names = pipeline.extract_training_dataset(
        panel_df,
        benchmark_bars=benchmark_df,
        fit_scaler=False,
    )
    LeakageGuard.assert_no_target_in_features(feat_names)
    splits = _build_purged_splits(dates=dates, horizon=horizon, symbol=symbol)
    vol_all = extract_vol_vector(X, feat_names)

    # Canonical OOS index footprint shared strictly across EVERY competitor
    canonical_oos_indices = [idx for _, va_idx in splits for idx in va_idx]
    canonical_oos_dates = [dates[i].isoformat() for i in canonical_oos_indices]
    canonical_oos_hash = hashlib.sha256(
        "|".join(canonical_oos_dates).encode("utf-8")
    ).hexdigest()[:16]
    window_start = dates[canonical_oos_indices[0]].isoformat()
    window_end = dates[canonical_oos_indices[-1]].isoformat()
    train_start_dt = dates[0]
    train_end_dt = dates[-1]
    policy = build_threshold_policy(y, horizon=horizon, mode=ThresholdMode.HORIZON_SCALED)

    entries: list[dict[str, Any]] = []
    persisted_models: list[dict[str, Any]] = []

    include_ensemble = "ensemble_quant_model" in clean_families
    requested_singles = [f for f in clean_families if f != "ensemble_quant_model"]
    if include_ensemble and len(requested_singles) < 2:
        private_members = [f for f in CORE_ENSEMBLE_BASE_FAMILIES if f not in requested_singles]
        eval_families = [*requested_singles, *private_members]
    else:
        eval_families = list(requested_singles)
    public_singles = set(requested_singles)

    member_pool = list(requested_singles) if len(requested_singles) >= 2 else list(eval_families)
    total_steps = len(eval_families) + (1 if include_ensemble else 0)

    # Cached OOS trajectories across exact same purged splits so ensemble combines with zero leakage
    fold_preds_by_fam: dict[str, list[np.ndarray]] = {}
    fold_lo80_by_fam: dict[str, list[np.ndarray]] = {}
    fold_up80_by_fam: dict[str, list[np.ndarray]] = {}
    fold_lo95_by_fam: dict[str, list[np.ndarray]] = {}
    fold_up95_by_fam: dict[str, list[np.ndarray]] = {}
    oos_pred_all_by_fam: dict[str, np.ndarray] = {}
    oos_lo80_all_by_fam: dict[str, np.ndarray] = {}
    oos_up80_all_by_fam: dict[str, np.ndarray] = {}
    final_adapter_by_fam: dict[str, QuantPredictorAdapter] = {}
    persisted_id_by_fam: dict[str, str] = {}

    for m_idx, fam in enumerate(eval_families):
        if cancel_check:
            cancel_check()
        if on_model_step:
            on_model_step(m_idx, total_steps, fam)

        m_t0 = time.perf_counter()
        oos_y_chunks: list[np.ndarray] = []
        oos_pred_chunks: list[np.ndarray] = []
        lo80_chunks: list[np.ndarray] = []
        up80_chunks: list[np.ndarray] = []
        lo95_chunks: list[np.ndarray] = []
        up95_chunks: list[np.ndarray] = []
        model_oos_dates: list[str] = []

        for tr_idx, va_idx in splits:
            if cancel_check:
                cancel_check()
            fold_adapter = create_quant_predictor(
                fam, horizon=horizon, model_version=APP_VERSION, models_root=models_root
            )
            fold_adapter.fit_fold(X[tr_idx], y[tr_idx], feature_names=feat_names)
            y_pred_va = fold_adapter.predict_raw(X[va_idx])

            # Strictly in-fold conformal residual estimation (no peeking into validation fold)
            y_pred_tr = fold_adapter.predict_raw(X[tr_idx])
            vol_tr = vol_all[tr_idx] if vol_all is not None else None
            vol_va = vol_all[va_idx] if vol_all is not None else None
            fold_cal = ConformalIntervalCalibrator().fit(
                y[tr_idx],
                y_pred_tr,
                vol_series=vol_tr,
                fallback_std=float(np.std(y[tr_idx], ddof=1)) if len(tr_idx) > 1 else 0.02,
            )
            l80, u80, l95, u95 = fold_cal.predict_bounds(y_pred_va, vol=vol_va)

            oos_y_chunks.append(y[va_idx])
            oos_pred_chunks.append(y_pred_va)
            lo80_chunks.append(l80)
            up80_chunks.append(u80)
            lo95_chunks.append(l95)
            up95_chunks.append(u95)
            model_oos_dates.extend(dates[i].isoformat() for i in va_idx)

        model_oos_hash = hashlib.sha256("|".join(model_oos_dates).encode("utf-8")).hexdigest()[:16]
        if (
            len(model_oos_dates) != len(canonical_oos_dates)
            or model_oos_hash != canonical_oos_hash
        ):
            raise DataLeakageDetectedError(
                f"Arena fairness mismatch for '{fam}': "
                f"{model_oos_hash} != {canonical_oos_hash}"
            )

        y_true_all = np.concatenate(oos_y_chunks)
        y_pred_all = np.concatenate(oos_pred_chunks)
        lo80_all = np.concatenate(lo80_chunks)
        up80_all = np.concatenate(up80_chunks)
        lo95_all = np.concatenate(lo95_chunks)
        up95_all = np.concatenate(up95_chunks)
        oos_vol_all = vol_all[canonical_oos_indices] if vol_all is not None else None

        fold_preds_by_fam[fam] = oos_pred_chunks
        fold_lo80_by_fam[fam] = lo80_chunks
        fold_up80_by_fam[fam] = up80_chunks
        fold_lo95_by_fam[fam] = lo95_chunks
        fold_up95_by_fam[fam] = up95_chunks
        oos_pred_all_by_fam[fam] = y_pred_all
        oos_lo80_all_by_fam[fam] = lo80_all
        oos_up80_all_by_fam[fam] = up80_all

        reg_m = MetricRegistry.compute_regression(y_true_all, y_pred_all)
        dir_m = MetricRegistry.compute_direction(y_true_all, y_pred_all, policy=policy)
        ic_val = _safe_ic(y_true_all, y_pred_all)
        strat_m = MetricRegistry.compute_strategy_reference(
            y_true_all, y_pred_all, horizon=horizon
        )

        # Evaluate raw interval metrics from strictly out-of-sample fold bounds
        picp_80 = float(np.mean((y_true_all >= lo80_all) & (y_true_all <= up80_all)))
        picp_95 = float(np.mean((y_true_all >= lo95_all) & (y_true_all <= up95_all)))
        is_80 = compute_winkler_interval_score(y_true_all, lo80_all, up80_all, alpha=0.20)
        is_95 = compute_winkler_interval_score(y_true_all, lo95_all, up95_all, alpha=0.05)

        # Fit final calibrated model over full training set with OOS conformal calibration
        final_adapter = create_quant_predictor(
            fam, horizon=horizon, model_version=APP_VERSION, models_root=models_root
        )
        final_adapter.fit_and_calibrate(
            X=X,
            y=y,
            feature_names=feat_names,
            train_end=train_end_dt,
            oos_y_true=y_true_all,
            oos_y_pred=y_pred_all,
            oos_vol=oos_vol_all,
        )
        final_adapter_by_fam[fam] = final_adapter

        if fam not in public_singles:
            continue

        calibrated_eval = final_adapter.conformal.evaluate_oos(
            y_true_all, y_pred_all, vol_series=oos_vol_all
        )

        model_metrics: dict[str, Any] = {
            "mae": round(float(reg_m.mae), 5),
            "rmse": round(float(reg_m.rmse), 5),
            "ic": ic_val,
            "dir_acc": round(float(dir_m.sign_win_rate), 4),
            "three_class_accuracy": round(float(dir_m.directional_accuracy), 4),
            "macro_f1": round(float(dir_m.macro_f1), 4),
            "picp_80": round(picp_80, 4),
            "picp_95": round(picp_95, 4),
            "interval_score": round(is_80, 5),
            "interval_score_80": round(is_80, 5),
            "interval_score_95": round(is_95, 5),
            "calibrated_picp_80": calibrated_eval["picp_80"],
            "calibrated_picp_95": calibrated_eval["picp_95"],
            "sharpe": round(float(strat_m.sharpe_approx), 4),
            "folds": len(splits),
            "oos_samples": int(len(y_true_all)),
            "train_samples": int(len(y)),
            "oos_dates_hash": canonical_oos_hash,
            "benchmark_symbol": benchmark_symbol,
            "benchmark_fallback": bool(pipeline.last_metadata.get("benchmark_fallback", False)),
            "duration_ms": round((time.perf_counter() - m_t0) * 1000.0, 2),
        }

        persisted = persist_quant_adapter_safely(
            adapter=final_adapter,
            symbol=symbol,
            region=region,
            horizon=horizon,
            feat_names=feat_names,
            metrics=model_metrics,
            train_start=train_start_dt,
            train_end=train_end_dt,
            staging_dir=staging_dir,
            models_root=models_root,
        )
        persisted_models.append(persisted)
        persisted_id_by_fam[fam] = persisted["model_id"]

        entries.append(
            {
                "model_id": persisted["model_id"],
                "model_family": fam,
                "effective_family": persisted["effective_family"],
                "model_name": persisted["model_name"],
                "fallback_used": persisted["fallback_used"],
                "fallback_reason": persisted["fallback_reason"],
                "sha256": persisted["sha256"],
                "statistical_baseline": fam == "ets_arima",
                **model_metrics,
            }
        )

    if include_ensemble:
        if cancel_check:
            cancel_check()
        if on_model_step:
            on_model_step(len(eval_families), total_steps, "ensemble_quant_model")

        e_t0 = time.perf_counter()
        ens_y_chunks: list[np.ndarray] = []
        ens_pred_chunks: list[np.ndarray] = []
        ens_lo80_chunks: list[np.ndarray] = []
        ens_up80_chunks: list[np.ndarray] = []
        ens_lo95_chunks: list[np.ndarray] = []
        ens_up95_chunks: list[np.ndarray] = []
        ens_oos_dates: list[str] = []

        for k, (_tr_idx, va_idx) in enumerate(splits):
            if cancel_check:
                cancel_check()
            # Strictly causal weighting: fold 0 uses equal prior; fold k>=1 uses only folds 0..k-1
            if k == 0:
                eq_w = 1.0 / len(member_pool)
                step_weights = dict.fromkeys(member_pool, eq_w)
            else:
                past_y = np.concatenate([y[splits[j][1]] for j in range(k)])
                past_preds = {f: np.concatenate(fold_preds_by_fam[f][:k]) for f in member_pool}
                past_b80 = {
                    f: (
                        np.concatenate(fold_lo80_by_fam[f][:k]),
                        np.concatenate(fold_up80_by_fam[f][:k]),
                    )
                    for f in member_pool
                }
                w_rep = compute_weights_from_oos(
                    past_y,
                    past_preds,
                    member_bounds_80=past_b80,
                    min_oos_samples=5,
                )
                step_weights = {
                    str(w["model_family"]): float(w["weight"]) for w in w_rep.get("weights", [])
                }
                if not step_weights:
                    eq_w = 1.0 / len(member_pool)
                    step_weights = dict.fromkeys(member_pool, eq_w)

            w_sum = sum(step_weights.values()) or 1.0
            n_val = len(va_idx)
            ens_va = np.zeros(n_val, dtype=float)
            avg_r80 = np.zeros(n_val, dtype=float)
            avg_r95 = np.zeros(n_val, dtype=float)

            for fam, w_val in step_weights.items():
                wn = w_val / w_sum
                p_va = np.asarray(fold_preds_by_fam[fam][k], dtype=float)
                l80_va = np.asarray(fold_lo80_by_fam[fam][k], dtype=float)
                u80_va = np.asarray(fold_up80_by_fam[fam][k], dtype=float)
                l95_va = np.asarray(fold_lo95_by_fam[fam][k], dtype=float)
                u95_va = np.asarray(fold_up95_by_fam[fam][k], dtype=float)
                ens_va += wn * p_va
                avg_r80 += wn * np.maximum(1e-4, 0.5 * (u80_va - l80_va))
                avg_r95 += wn * np.maximum(1e-4, 0.5 * (u95_va - l95_va))

            disp_var = np.zeros(n_val, dtype=float)
            for fam, w_val in step_weights.items():
                wn = w_val / w_sum
                p_va = np.asarray(fold_preds_by_fam[fam][k], dtype=float)
                disp_var += wn * ((p_va - ens_va) ** 2)
            disp_std = np.sqrt(np.maximum(0.0, disp_var))

            r80_k = np.hypot(avg_r80, 1.2816 * disp_std)
            r95_k = np.maximum(r80_k, np.hypot(avg_r95, 1.9600 * disp_std))
            if k >= 1 and ens_y_chunks:
                past_ens_y = np.concatenate(ens_y_chunks)
                past_ens_p = np.concatenate(ens_pred_chunks)
                past_ens_vol = (
                    np.concatenate([vol_all[splits[j][1]] for j in range(k)])
                    if vol_all is not None
                    else None
                )
                vol_va_k = vol_all[va_idx] if vol_all is not None else None
                cal_k = ConformalIntervalCalibrator().fit(
                    past_ens_y,
                    past_ens_p,
                    vol_series=past_ens_vol,
                    fallback_std=float(np.std(past_ens_y, ddof=1))
                    if len(past_ens_y) > 1
                    else 0.02,
                )
                cl80, cu80, cl95, cu95 = cal_k.predict_bounds(ens_va, vol=vol_va_k)
                r80_k = 0.65 * (0.5 * (cu80 - cl80)) + 0.35 * r80_k
                r95_k = np.maximum(r80_k, 0.65 * (0.5 * (cu95 - cl95)) + 0.35 * r95_k)

            lo80_k = ens_va - r80_k
            up80_k = ens_va + r80_k
            lo95_k = np.minimum(lo80_k, ens_va - r95_k)
            up95_k = np.maximum(up80_k, ens_va + r95_k)

            ens_y_chunks.append(y[va_idx])
            ens_pred_chunks.append(ens_va)
            ens_lo80_chunks.append(lo80_k)
            ens_up80_chunks.append(up80_k)
            ens_lo95_chunks.append(lo95_k)
            ens_up95_chunks.append(up95_k)
            ens_oos_dates.extend(dates[i].isoformat() for i in va_idx)

        ens_oos_hash = hashlib.sha256("|".join(ens_oos_dates).encode("utf-8")).hexdigest()[:16]
        if len(ens_oos_dates) != len(canonical_oos_dates) or ens_oos_hash != canonical_oos_hash:
            raise DataLeakageDetectedError(
                f"Arena fairness mismatch for 'ensemble_quant_model': "
                f"{ens_oos_hash} != {canonical_oos_hash}"
            )

        y_true_all = np.concatenate(ens_y_chunks)
        ens_pred_all = np.concatenate(ens_pred_chunks)
        ens_lo80_all = np.concatenate(ens_lo80_chunks)
        ens_up80_all = np.concatenate(ens_up80_chunks)
        ens_lo95_all = np.concatenate(ens_lo95_chunks)
        ens_up95_all = np.concatenate(ens_up95_chunks)
        oos_vol_all = vol_all[canonical_oos_indices] if vol_all is not None else None

        final_weights_report = compute_weights_from_oos(
            y_true_all,
            {f: oos_pred_all_by_fam[f] for f in member_pool},
            member_bounds_80={
                f: (oos_lo80_all_by_fam[f], oos_up80_all_by_fam[f]) for f in member_pool
            },
            member_ids=persisted_id_by_fam,
            min_oos_samples=5,
        )

        single_err_stds = [
            float(np.std(y_true_all - oos_pred_all_by_fam[f])) for f in member_pool
        ]
        mean_single_err_std = float(np.mean(single_err_stds)) if single_err_stds else 0.0
        ens_err_std = float(np.std(y_true_all - ens_pred_all))
        vol_red_pct = (
            ((mean_single_err_std - ens_err_std) / mean_single_err_std) * 100.0
            if mean_single_err_std > 1e-12
            else 0.0
        )

        final_ens = EnsembleQuantPredictor(
            horizon=horizon,
            model_version=APP_VERSION,
            candidate_families=member_pool,
            models_root=models_root,
        )
        final_ens.bind_precomputed_members(
            feature_names=feat_names,
            train_end=train_end_dt,
            member_adapters=final_adapter_by_fam,
            weights_report=final_weights_report,
            y_all=y,
            oos_y_true=y_true_all,
            oos_y_pred=ens_pred_all,
            oos_vol=oos_vol_all,
            vol_reduction_pct=vol_red_pct,
        )

        reg_m = MetricRegistry.compute_regression(y_true_all, ens_pred_all)
        dir_m = MetricRegistry.compute_direction(y_true_all, ens_pred_all, policy=policy)
        ic_val = _safe_ic(y_true_all, ens_pred_all)
        strat_m = MetricRegistry.compute_strategy_reference(
            y_true_all, ens_pred_all, horizon=horizon
        )
        picp_80 = float(np.mean((y_true_all >= ens_lo80_all) & (y_true_all <= ens_up80_all)))
        picp_95 = float(np.mean((y_true_all >= ens_lo95_all) & (y_true_all <= ens_up95_all)))
        is_80 = compute_winkler_interval_score(y_true_all, ens_lo80_all, ens_up80_all, alpha=0.20)
        is_95 = compute_winkler_interval_score(y_true_all, ens_lo95_all, ens_up95_all, alpha=0.05)
        calibrated_eval = final_ens.conformal.evaluate_oos(
            y_true_all, ens_pred_all, vol_series=oos_vol_all
        )

        ens_metrics: dict[str, Any] = {
            "mae": round(float(reg_m.mae), 5),
            "rmse": round(float(reg_m.rmse), 5),
            "ic": ic_val,
            "dir_acc": round(float(dir_m.sign_win_rate), 4),
            "three_class_accuracy": round(float(dir_m.directional_accuracy), 4),
            "macro_f1": round(float(dir_m.macro_f1), 4),
            "picp_80": round(picp_80, 4),
            "picp_95": round(picp_95, 4),
            "interval_score": round(is_80, 5),
            "interval_score_80": round(is_80, 5),
            "interval_score_95": round(is_95, 5),
            "calibrated_picp_80": calibrated_eval["picp_80"],
            "calibrated_picp_95": calibrated_eval["picp_95"],
            "sharpe": round(float(strat_m.sharpe_approx), 4),
            "folds": len(splits),
            "oos_samples": int(len(y_true_all)),
            "train_samples": int(len(y)),
            "oos_dates_hash": canonical_oos_hash,
            "benchmark_symbol": benchmark_symbol,
            "benchmark_fallback": bool(pipeline.last_metadata.get("benchmark_fallback", False)),
            "vol_reduction_pct": round(vol_red_pct, 2),
            "naive_fallback": final_ens.naive_fallback,
            "member_weights": final_ens.member_weights,
            "duration_ms": round((time.perf_counter() - e_t0) * 1000.0, 2),
        }

        ens_persisted = persist_quant_adapter_safely(
            adapter=final_ens,
            symbol=symbol,
            region=region,
            horizon=horizon,
            feat_names=feat_names,
            metrics=ens_metrics,
            train_start=train_start_dt,
            train_end=train_end_dt,
            staging_dir=staging_dir,
            models_root=models_root,
        )
        persisted_models.append(ens_persisted)
        entries.append(
            {
                "model_id": ens_persisted["model_id"],
                "model_family": "ensemble_quant_model",
                "effective_family": ens_persisted["effective_family"],
                "model_name": ens_persisted["model_name"],
                "fallback_used": ens_persisted["fallback_used"],
                "fallback_reason": ens_persisted["fallback_reason"],
                "sha256": ens_persisted["sha256"],
                "statistical_baseline": False,
                **ens_metrics,
            }
        )

    # Compare vs statistical baseline & compute transparent deterministic composite_score
    stat_row = next((e for e in entries if e["model_family"] == "ets_arima"), None)
    base_mae = float(stat_row["mae"]) if stat_row else float(np.median([e["mae"] for e in entries]))
    base_is = (
        float(stat_row["interval_score_80"])
        if stat_row
        else float(np.median([e["interval_score_80"] for e in entries]))
    )
    min_mae = max(1e-6, min(float(e["mae"]) for e in entries))
    min_is = max(1e-6, min(float(e["interval_score_80"]) for e in entries))

    for row in entries:
        mae_v = max(1e-6, float(row["mae"]))
        is_v = max(1e-6, float(row["interval_score_80"]))
        mae_score = min(1.0, min_mae / mae_v)
        is_score = min(1.0, min_is / is_v)
        cal_80 = max(0.0, 1.0 - abs(float(row["picp_80"]) - 0.80) / 0.40)
        dir_score = max(0.0, min(1.0, float(row["dir_acc"])))
        f1_score = max(0.0, min(1.0, float(row["macro_f1"])))
        ic_norm = max(0.0, min(1.0, 0.5 + 0.5 * float(row["ic"])))

        composite = (
            26.0 * mae_score
            + 22.0 * dir_score
            + 16.0 * f1_score
            + 14.0 * ic_norm
            + 12.0 * cal_80
            + 10.0 * is_score
        )
        row["composite_score"] = round(composite, 2)
        row["beats_stat_baseline"] = (
            bool(mae_v < base_mae)
            if not row["statistical_baseline"]
            else False
        )
        row["mae_improvement_pct"] = round(((base_mae - mae_v) / max(base_mae, 1e-6)) * 100.0, 2)
        row["interval_score_improvement_pct"] = round(
            ((base_is - is_v) / max(base_is, 1e-6)) * 100.0, 2
        )

    entries.sort(
        key=lambda r: (-float(r["composite_score"]), float(r["mae"]), str(r["model_family"]))
    )
    for rank_idx, row in enumerate(entries, start=1):
        row["rank"] = rank_idx

    champion = entries[0]
    arena_id = f"arn_{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}_{uuid4().hex[:8]}"
    return {
        "arena_id": arena_id,
        "symbol": symbol,
        "horizon": int(horizon),
        "window_start": window_start,
        "window_end": window_end,
        "fold_count": len(splits),
        "gap_size": int(horizon),
        "oos_sample_count": len(canonical_oos_dates),
        "oos_dates_hash": canonical_oos_hash,
        "identical_oos_verified": True,
        "benchmark_symbol": benchmark_symbol,
        "champion_model_id": champion["model_id"],
        "champion_family": champion["model_family"],
        "leaderboard": entries,
        "persisted_models": persisted_models,
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "created_at": datetime.now(UTC).isoformat(),
    }


def export_arena_markdown(arena_run: dict[str, Any]) -> str:
    """Render an auditable Markdown benchmark report for a persisted Walk-Forward Arena run."""
    gap_used = arena_run.get("gap_size", arena_run["horizon"])
    verified = arena_run.get("identical_oos_verified", True)
    lines = [
        f"# Walk-Forward Arena Report — {arena_run['symbol']} ({arena_run['horizon']}D)",
        "",
        f"- **Arena ID**: `{arena_run['arena_id']}`",
        f"- **Champion**: `{arena_run.get('champion_family')}` "
        f"(`{arena_run.get('champion_model_id')}`)",
        f"- **OOS Window**: `{arena_run['window_start']}` -> `{arena_run['window_end']}`",
        f"- **OOS Samples / Folds**: `{arena_run['oos_sample_count']}` samples / "
        f"`{arena_run['fold_count']}` purged folds (`gap={gap_used}`)",
        f"- **Fairness Footprint Hash**: `{arena_run['oos_dates_hash']}` "
        f"(`identical_oos_verified={verified}`)",
        "",
        "| Rank | Family | Effective | Score | MAE | RMSE | DirAcc | "
        "Macro-F1 | IC | PICP 80% | PICP 95% | Interval Score | vs ETS-ARIMA MAE |",
        "| :---: | :--- | :--- | :---: | :---: | :---: | :---: | "
        ":---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for row in arena_run.get("leaderboard", []):
        lines.append(
            f"| #{row['rank']} | `{row['model_family']}` | `{row['effective_family']}` | "
            f"{row['composite_score']:.2f} | {row['mae']:.5f} | {row['rmse']:.5f} | "
            f"{row['dir_acc'] * 100:.1f}% | {row['macro_f1']:.3f} | {row['ic']:.4f} | "
            f"{row['picp_80'] * 100:.1f}% | {row['picp_95'] * 100:.1f}% | "
            f"{row['interval_score_80']:.5f} | {row['mae_improvement_pct']:+.2f}% |"
        )
    ens_row = next(
        (
            r
            for r in arena_run.get("leaderboard", [])
            if r.get("model_family") == "ensemble_quant_model"
        ),
        None,
    )
    if ens_row and ens_row.get("member_weights"):
        lines.append("")
        parts = [
            f"`{w['model_family']}`={float(w['weight']) * 100:.1f}%"
            for w in ens_row["member_weights"]
        ]
        lines.append(
            f"- **Dynamic Ensemble Composition**: {', '.join(parts)} "
            f"(naive_fallback={bool(ens_row.get('naive_fallback', False))}, "
            f"vol_reduction={float(ens_row.get('vol_reduction_pct', 0.0)):+.2f}%)"
        )
    lines.append("")
    lines.append(
        "> Compliance notice: All metrics and intervals are for quantitative engineering "
        "and academic research only and do not constitute investment advice."
    )
    return "\n".join(lines) + "\n"
