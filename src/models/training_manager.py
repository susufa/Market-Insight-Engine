"""
src/models/training_manager.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Backward-compatible Facade re-exporting the modularised ML training pipeline:
- `models.artifact_cache`: warm LRU artifact cache, catalog & inference
- `models.trainer_pipeline`: shared feature panel & single-horizon training
- `models.training_task_manager`: async scheduler & retention manager
"""

from __future__ import annotations

from models.artifact_cache import (
    _REGISTERED_ARTIFACT_CACHE,
    _CachedRegisteredArtifact,
    _load_verified_artifact_cached,
    _predict_registered_sync,
    _RegisteredArtifactCache,
    build_unified_model_catalog,
    get_artifact_cache_stats,
    invalidate_artifact_cache,
    predict_with_registered_model,
)
from models.trainer_pipeline import (
    MIN_VALID_BARS_FOR_TRAINING,
    TRAINING_STAGES,
    _cleanup_stage_dir,
    _slice_horizon_dataset_from_panel,
    _train_single_horizon_sync,
    extract_shared_feature_panel,
    normalize_model_family,
)
from models.training_task_manager import (
    DEFAULT_MAX_QUEUED_TRAINING_TASKS,
    DEFAULT_MODEL_RETENTION_KEEP_LATEST,
    DEFAULT_TRAINING_TASK_TTL_SECONDS,
    TrainingCancelledError,
    TrainingQueueFullError,
    TrainingTaskManager,
    _ActiveTrainingState,
)

_DEFAULT_TRAINING_MANAGER: TrainingTaskManager | None = None


def get_training_manager() -> TrainingTaskManager:
    global _DEFAULT_TRAINING_MANAGER
    if _DEFAULT_TRAINING_MANAGER is None:
        _DEFAULT_TRAINING_MANAGER = TrainingTaskManager()
    return _DEFAULT_TRAINING_MANAGER


def reset_training_manager() -> None:
    global _DEFAULT_TRAINING_MANAGER
    if _DEFAULT_TRAINING_MANAGER is not None:
        _DEFAULT_TRAINING_MANAGER.shutdown()
        _DEFAULT_TRAINING_MANAGER = None


async def reset_training_manager_async(*, timeout_seconds: float = 5.0) -> None:
    """Async shutdown awaiting terminal state persistence before closing storage."""
    global _DEFAULT_TRAINING_MANAGER
    if _DEFAULT_TRAINING_MANAGER is not None:
        mgr = _DEFAULT_TRAINING_MANAGER
        _DEFAULT_TRAINING_MANAGER = None
        await mgr.shutdown_async(timeout_seconds=timeout_seconds)


__all__ = [
    "DEFAULT_MAX_QUEUED_TRAINING_TASKS",
    "DEFAULT_MODEL_RETENTION_KEEP_LATEST",
    "DEFAULT_TRAINING_TASK_TTL_SECONDS",
    "MIN_VALID_BARS_FOR_TRAINING",
    "TRAINING_STAGES",
    "TrainingCancelledError",
    "TrainingQueueFullError",
    "TrainingTaskManager",
    "_ActiveTrainingState",
    "_CachedRegisteredArtifact",
    "_REGISTERED_ARTIFACT_CACHE",
    "_RegisteredArtifactCache",
    "_cleanup_stage_dir",
    "_load_verified_artifact_cached",
    "_predict_registered_sync",
    "_slice_horizon_dataset_from_panel",
    "_train_single_horizon_sync",
    "build_unified_model_catalog",
    "extract_shared_feature_panel",
    "get_artifact_cache_stats",
    "get_training_manager",
    "invalidate_artifact_cache",
    "normalize_model_family",
    "predict_with_registered_model",
    "reset_training_manager",
]
