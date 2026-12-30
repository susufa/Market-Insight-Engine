"""
src/models/arena_report.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Safe artifact persistence and Markdown report rendering extracted from `models.arena`.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.security import resolve_safe_path, sanitize_path_component
from models.artifact_security import (
    ArtifactFileRecord,
    ModelManifest,
    atomic_write_text,
    compute_sha256_file,
    verify_manifest_and_files,
)
from models.feature_pipeline import FEATURE_SCHEMA_HASH, FEATURE_SCHEMA_VERSION
from models.predictors.base import QuantPredictorAdapter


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
    adj_type: str = "qfq",
    data_snapshot_epoch: int | None = None,
    write_epoch: int | None = None,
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
        "adj_type": adj_type,
        "data_snapshot_epoch": data_snapshot_epoch,
        "write_epoch": write_epoch,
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
    raw_seed = adapter.get_params().get("random_state")
    manifest = ModelManifest(
        model_id=model_id,
        model_name=adapter.model_name,
        model_version=adapter.model_version,
        scope="per_symbol",
        symbol=symbol,
        market=region,
        timeframe="1d",
        adj_type=adj_type,
        benchmark_adj_type=adj_type,
        random_seed=42 if raw_seed is None else int(raw_seed),
        data_snapshot_epoch=data_snapshot_epoch,
        write_epoch=write_epoch,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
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
        "adj_type": adj_type,
        "data_snapshot_epoch": data_snapshot_epoch,
        "write_epoch": write_epoch,
        "artifact_path": str(final_dir),
        "primary_artifact": str(final_primary_path),
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "sha256": primary_sha256,
        "file_size_bytes": total_bytes,
        "metrics": metrics,
        "created_at": trained_at,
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


__all__ = ["export_arena_markdown", "persist_quant_adapter_safely"]
