"""
src/models/registry_artifacts.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Disk artifact save/list/delete helpers extracted from `models.registry.ModelRegistry`.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.exceptions import ModelIntegrityError
from core.security import resolve_safe_path, restrict_local_owner_acl, sanitize_path_component
from models.artifact_security import (
    MANIFEST_FILENAME,
    ArtifactFileRecord,
    ModelManifest,
    atomic_write_text,
    compute_sha256_file,
    is_safe_serialization_format,
    verify_manifest_and_files,
)
from models.entities import ModelEvaluationSummary, ModelIdentity
from models.feature_pipeline import FEATURE_NAMES, FEATURE_SCHEMA_VERSION


def save_model_artifact_atomic(
    *,
    model: Any,
    identity: ModelIdentity,
    artifact_dir: Path,
    root: Path,
    eval_summary: ModelEvaluationSummary | None,
    train_date_range: tuple[str, str] | None,
    adj_type: str,
    data_snapshot_epoch: int | None,
    write_epoch: int | None,
) -> Path:
    """Stage weights + manifest atomically and swap into `artifact_dir`."""
    artifact_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = artifact_dir.parent / f".tmp_stage_{uuid4().hex[:10]}"
    backup_dir = artifact_dir.parent / f".tmp_bak_{uuid4().hex[:10]}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    try:
        saved_path = model.save(stage_dir)
        if not saved_path.exists():
            raise ModelIntegrityError("Model failed to produce artifact weight file.")

        files_map: dict[str, ArtifactFileRecord] = {}
        for child in sorted(stage_dir.iterdir()):
            if child.name == MANIFEST_FILENAME or child.name.startswith(".tmp_"):
                continue
            if child.is_symlink() or not child.is_file():
                raise ModelIntegrityError(f"Unsafe artifact entry detected: '{child.name}'.")
            files_map[child.name] = ArtifactFileRecord(
                sha256=compute_sha256_file(child),
                size_bytes=child.stat().st_size,
            )

        ser_fmt = str(getattr(model, "serialization_format", "json_params_v1"))
        if not is_safe_serialization_format(ser_fmt):
            raise ModelIntegrityError(
                f"Model '{identity.model_name}' declares unsupported "
                f"or unsafe serialization format '{ser_fmt}'."
            )
        policy_obj = getattr(model, "_threshold_policy", None)
        policy_dict = (
            policy_obj.model_dump(mode="json")
            if policy_obj is not None and hasattr(policy_obj, "model_dump")
            else {}
        )
        residual_std = float(getattr(model, "_residual_std", getattr(model, "_std", 0.02)))
        train_end_dt = getattr(model, "_train_end", None)
        params = dict(getattr(model, "_params", {}))
        if hasattr(model, "_alpha"):
            params["alpha"] = float(model._alpha)

        raw_seed = params.get("random_state")
        if raw_seed is None:
            raw_seed = params.get("seed")
        feat_names = list(getattr(model, "_feature_names", FEATURE_NAMES) or FEATURE_NAMES)
        manifest = ModelManifest(
            model_id=identity.model_id,
            model_name=identity.model_name,
            model_version=identity.model_version,
            scope=identity.scope.value,
            symbol=identity.symbol,
            market=identity.market,
            timeframe=identity.timeframe,
            adj_type=adj_type,
            benchmark_adj_type=adj_type,
            random_seed=42 if raw_seed is None else int(raw_seed),
            data_snapshot_epoch=data_snapshot_epoch,
            write_epoch=write_epoch,
            feature_schema_version=FEATURE_SCHEMA_VERSION,
            horizon=identity.horizon,
            feature_names=feat_names,
            feature_schema_hash=identity.feature_schema_hash,
            config_fingerprint=identity.config_fingerprint,
            serialization_format=ser_fmt,
            params=params,
            threshold_policy=policy_dict,
            uncertainty_source=str(getattr(model, "_uncertainty_source", "uncalibrated")),
            residual_std=max(1e-4, residual_std),
            train_end=train_end_dt.isoformat() if train_end_dt else None,
            train_date_range=train_date_range,
            evaluation_summary=(
                eval_summary.model_dump(mode="json") if eval_summary else None
            ),
            created_at=datetime.now(UTC).isoformat(),
            files=files_map,
        )

        staged_manifest = resolve_safe_path(stage_dir, MANIFEST_FILENAME, allow_symlinks=False)
        atomic_write_text(
            staged_manifest,
            manifest.model_dump_json(indent=2),
            allowed_root=root,
        )
        verify_manifest_and_files(stage_dir, allowed_root=root)

        if artifact_dir.exists():
            artifact_dir.replace(backup_dir)
        try:
            stage_dir.replace(artifact_dir)
        except Exception:
            if backup_dir.exists() and not artifact_dir.exists():
                backup_dir.replace(artifact_dir)
            raise
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        restrict_local_owner_acl(artifact_dir, recursive=True)
        return Path(resolve_safe_path(artifact_dir, MANIFEST_FILENAME, allow_symlinks=False))
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        if backup_dir.exists() and artifact_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)


def list_saved_artifacts_on_disk(artifacts_dir: Path) -> list[dict[str, Any]]:
    """Enumerate persisted artifacts on disk along with manifest integrity status."""
    results: list[dict[str, Any]] = []
    root = artifacts_dir.resolve()
    if not root.exists():
        return results

    for manifest_path in sorted(root.rglob(MANIFEST_FILENAME)):
        artifact_dir = manifest_path.parent
        # Skip custom/ ONNX plugin manifests (`ML-10`) and staging dirs
        rel = artifact_dir.resolve().relative_to(root)
        if any(p.startswith(".tmp_") for p in rel.parts) or (
            rel.parts and rel.parts[0] == "custom"
        ):
            continue
        if artifact_dir.is_symlink() or manifest_path.is_symlink():
            continue
        try:
            manifest = verify_manifest_and_files(artifact_dir, allowed_root=root)
            first_file = next(iter(manifest.files.values()), None)
            results.append(
                {
                    "model_id": manifest.model_id,
                    "model_name": manifest.model_name,
                    "model_version": manifest.model_version,
                    "scope": manifest.scope,
                    "symbol": manifest.symbol,
                    "timeframe": manifest.timeframe,
                    "adj_type": getattr(manifest, "adj_type", "qfq"),
                    "data_snapshot_epoch": getattr(manifest, "data_snapshot_epoch", None),
                    "write_epoch": getattr(manifest, "write_epoch", None),
                    "feature_schema_version": getattr(
                        manifest, "feature_schema_version", FEATURE_SCHEMA_VERSION
                    ),
                    "horizon": manifest.horizon,
                    "uncertainty_source": manifest.uncertainty_source,
                    "sha256": first_file.sha256 if first_file else "",
                    "file_size_bytes": sum(f.size_bytes for f in manifest.files.values()),
                    "artifact_path": str(artifact_dir),
                    "evaluation_summary": manifest.evaluation_summary,
                    "created_at": manifest.created_at,
                    "integrity_ok": True,
                }
            )
        except ModelIntegrityError as exc:
            results.append(
                {
                    "model_id": artifact_dir.name,
                    "integrity_ok": False,
                    "error": str(exc),
                }
            )
    return results


def delete_artifact_by_id_from_disk(artifacts_dir: Path, model_id: str) -> tuple[bool, str]:
    """Delete artifact directory matching `model_id` safely inside `artifacts_dir`."""
    clean_id = sanitize_path_component(model_id, field_name="model_id")
    root = artifacts_dir.resolve()
    for manifest_path in sorted(root.rglob(MANIFEST_FILENAME)):
        artifact_dir = manifest_path.parent
        if artifact_dir.is_symlink() or manifest_path.is_symlink():
            continue
        rel = artifact_dir.resolve().relative_to(root)
        if not rel.parts or rel.parts[0] == "custom":
            continue
        try:
            raw = manifest_path.read_text(encoding="utf-8")
            manifest = ModelManifest.model_validate_json(raw)
        except Exception:
            continue
        if manifest.model_id == clean_id:
            verified_dir = resolve_safe_path(root, *rel.parts, allow_symlinks=False)
            shutil.rmtree(verified_dir)
            return True, clean_id
    return False, clean_id



def find_artifact_manifest_by_id(artifacts_dir: Path, model_id: str) -> ModelManifest:
    """Locate persisted manifest matching `model_id` safely inside `artifacts_dir`."""
    clean_id = sanitize_path_component(model_id, field_name="model_id")
    root = artifacts_dir.resolve()
    for manifest_path in sorted(root.rglob(MANIFEST_FILENAME)):
        if any(part.startswith(".tmp_") for part in manifest_path.parts):
            continue
        artifact_dir = manifest_path.parent
        if artifact_dir.is_symlink() or manifest_path.is_symlink():
            continue
        manifest = verify_manifest_and_files(artifact_dir, allowed_root=root)
        if manifest.model_id == clean_id:
            return manifest
    raise FileNotFoundError(f"Saved model artifact '{clean_id}' not found.")



def load_saved_evaluation_summary_from_disk(
    artifact_dir: Path,
    root: Path,
    identity: ModelIdentity,
) -> ModelEvaluationSummary | None:
    """Read verified evaluation summary from disk manifest without fitting."""
    from models.feature_pipeline import FEATURE_SCHEMA_HASH

    if not (artifact_dir / MANIFEST_FILENAME).exists():
        return None
    try:
        manifest = verify_manifest_and_files(
            artifact_dir,
            allowed_root=root,
            expected_model_name=identity.model_name,
            expected_symbol=identity.symbol,
            expected_horizon=identity.horizon,
            expected_timeframe=identity.timeframe,
            expected_feature_schema_hash=FEATURE_SCHEMA_HASH,
        )
        if manifest.evaluation_summary:
            return ModelEvaluationSummary.model_validate(manifest.evaluation_summary)
    except Exception:
        return None
    return None


__all__ = [
    "load_saved_evaluation_summary_from_disk",
    "find_artifact_manifest_by_id",
    "delete_artifact_by_id_from_disk",
    "list_saved_artifacts_on_disk",
    "save_model_artifact_atomic",
]
