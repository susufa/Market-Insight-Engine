"""
src/models/artifact_cache.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Bounded thread-safe LRU warm cache for SHA-256 verified ML artifacts, unified
model catalog builder, and registry-backed causal inference helper.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from config import Settings, get_settings
from core.entities import MarketBar, Timeframe
from core.exceptions import ModelIntegrityError
from core.executors import get_runtime_executors
from core.market_profile import infer_listing_region
from core.security import resolve_safe_path, sanitize_path_component, validate_symbol
from core.version import APP_VERSION
from models.artifact_security import (
    compute_sha256_file,
    safe_read_bytes,
    verify_manifest_and_files,
)
from models.baselines.linear import MovingAverageLinearPredictor
from models.feature_pipeline import (
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
    QuantFeaturePipeline,
    resolve_benchmark_for_symbol,
)
from models.ml.lgbm_predictor import LightGBMPredictor
from models.predictors.base import build_horizon_band_curves
from models.predictors.factory import create_quant_predictor, normalize_quant_family
from models.registry import ModelRegistry
from storage.composite_engine import CompositeStorageEngine

logger = logging.getLogger("ml_training_manager")


@dataclass
class _CachedRegisteredArtifact:
    fingerprint: tuple[Any, ...]
    kind: str  # "adapter" or "legacy"
    model: Any
    schema_meta: dict[str, Any]
    created_at: str
    family: str


class _RegisteredArtifactCache:
    """Bounded thread-safe LRU warm cache keyed by model_id with (mtime_ns, size) invalidation."""

    def __init__(self, max_entries: int = 64) -> None:
        self._max_entries = max(4, int(max_entries))
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, _CachedRegisteredArtifact] = OrderedDict()
        self._hits = 0
        self._misses = 0

    def get(self, model_id: str, fingerprint: tuple[Any, ...]) -> _CachedRegisteredArtifact | None:
        with self._lock:
            entry = self._entries.get(model_id)
            if entry is None:
                self._misses += 1
                return None
            if entry.fingerprint != fingerprint:
                self._entries.pop(model_id, None)
                self._misses += 1
                return None
            self._entries.move_to_end(model_id)
            self._hits += 1
            return entry

    def set(self, model_id: str, entry: _CachedRegisteredArtifact) -> None:
        with self._lock:
            self._entries[model_id] = entry
            self._entries.move_to_end(model_id)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def invalidate(self, model_id: str | None = None) -> None:
        with self._lock:
            if model_id is None:
                self._entries.clear()
            else:
                self._entries.pop(model_id, None)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._entries),
                "max_entries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
            }


_REGISTERED_ARTIFACT_CACHE = _RegisteredArtifactCache(max_entries=64)


def invalidate_artifact_cache(model_id: str | None = None) -> None:
    """Evict one or all cached registered model artifacts from warm RAM cache."""
    _REGISTERED_ARTIFACT_CACHE.invalidate(model_id)


def get_artifact_cache_stats() -> dict[str, int]:
    """Return telemetry counters for the warm registered model cache."""
    return _REGISTERED_ARTIFACT_CACHE.stats()


def _load_verified_artifact_cached(
    *,
    model_id: str,
    art_dir: Path,
    models_root: Path,
    entry: dict[str, Any],
    horizon: int,
) -> tuple[str, Any, dict[str, Any], str, str] | None:
    """
    Resolve `(kind, predictor_or_adapter, schema_meta, created_at, family)` with LRU cache.
    Any `(mtime_ns, size)` or expected SHA-256 change triggers disk SHA-256 verification.
    """
    manifest_path = Path(resolve_safe_path(art_dir, "manifest.json", allow_symlinks=False))
    if not manifest_path.is_file():
        return None
    m_stat = manifest_path.stat()
    expected_sha = str(entry.get("sha256") or "").strip().lower()
    family = str(entry.get("model_family") or "ridge").strip()

    schema_path = Path(resolve_safe_path(art_dir, "schema_meta.json", allow_symlinks=False))
    adapter_meta_path = Path(
        resolve_safe_path(art_dir, "adapter_meta.json", allow_symlinks=False)
    )
    fingerprint: tuple[Any, ...]

    if adapter_meta_path.is_file():
        a_stat = adapter_meta_path.stat()
        schema_bytes = safe_read_bytes(schema_path, allowed_root=art_dir)
        schema_meta = json.loads(schema_bytes.decode("utf-8"))
        adapter_meta = json.loads(
            safe_read_bytes(adapter_meta_path, allowed_root=art_dir).decode("utf-8")
        )
        primary_name = str(adapter_meta["primary_filename"])
        primary_path = Path(resolve_safe_path(art_dir, primary_name, allow_symlinks=False))
        p_stat = primary_path.stat()
        fingerprint = (
            str(art_dir),
            m_stat.st_mtime_ns,
            m_stat.st_size,
            a_stat.st_mtime_ns,
            a_stat.st_size,
            p_stat.st_mtime_ns,
            p_stat.st_size,
            expected_sha,
            int(horizon),
            family,
        )
        cached = _REGISTERED_ARTIFACT_CACHE.get(model_id, fingerprint)
        if cached is not None:
            return cached.kind, cached.model, cached.schema_meta, cached.created_at, cached.family

        manifest = verify_manifest_and_files(art_dir, allowed_root=models_root)
        if schema_meta.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
            return None
        actual_sha = compute_sha256_file(primary_path).lower()
        if expected_sha and actual_sha != expected_sha:
            raise ModelIntegrityError(
                f"SHA-256 mismatch for registered model '{model_id}': "
                f"expected {expected_sha[:12]}, got {actual_sha[:12]}."
            )
        adapter = create_quant_predictor(
            family,
            horizon=horizon,
            model_version=str(entry.get("model_version") or APP_VERSION),
            models_root=models_root,
        )
        adapter.load_safe(art_dir)
        created_at = str(entry.get("created_at") or manifest.created_at)
        _REGISTERED_ARTIFACT_CACHE.set(
            model_id,
            _CachedRegisteredArtifact(
                fingerprint=fingerprint,
                kind="adapter",
                model=adapter,
                schema_meta=schema_meta,
                created_at=created_at,
                family=family,
            ),
        )
        return "adapter", adapter, schema_meta, created_at, family

    # Legacy v0.6.5 compatibility adapter path (LightGBMPredictor / MovingAverageLinearPredictor)
    # retained strictly for backward-compatible artifact deserialization; see models/predictors/.
    predictor: LightGBMPredictor | MovingAverageLinearPredictor
    if family in ("lgbm", "lightgbm"):
        predictor = LightGBMPredictor(
            model_version=str(entry.get("model_version") or APP_VERSION),
            horizon=horizon,
        )
        primary_name = f"{predictor.model_name}_{predictor.model_version}.txt"
    else:
        predictor = MovingAverageLinearPredictor(
            model_version=str(entry.get("model_version") or APP_VERSION),
            horizon=horizon,
        )
        primary_name = f"{predictor.model_name}_{predictor.model_version}.json"

    primary_path = Path(resolve_safe_path(art_dir, primary_name, allow_symlinks=False))
    p_stat = primary_path.stat()
    fingerprint = (
        str(art_dir),
        m_stat.st_mtime_ns,
        m_stat.st_size,
        p_stat.st_mtime_ns,
        p_stat.st_size,
        expected_sha,
        int(horizon),
        family,
    )
    cached = _REGISTERED_ARTIFACT_CACHE.get(model_id, fingerprint)
    if cached is not None:
        return cached.kind, cached.model, cached.schema_meta, cached.created_at, cached.family

    manifest = verify_manifest_and_files(art_dir, allowed_root=models_root)
    schema_meta = json.loads(safe_read_bytes(schema_path, allowed_root=art_dir).decode("utf-8"))
    if schema_meta.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
        return None
    actual_sha = compute_sha256_file(primary_path).lower()
    if expected_sha and actual_sha != expected_sha:
        raise ModelIntegrityError(
            f"SHA-256 mismatch for registered model '{model_id}': "
            f"expected {expected_sha[:12]}, got {actual_sha[:12]}."
        )
    predictor.load(art_dir)
    created_at = str(entry.get("created_at") or manifest.created_at)
    _REGISTERED_ARTIFACT_CACHE.set(
        model_id,
        _CachedRegisteredArtifact(
            fingerprint=fingerprint,
            kind="legacy",
            model=predictor,
            schema_meta=schema_meta,
            created_at=created_at,
            family=family,
        ),
    )
    return "legacy", predictor, schema_meta, created_at, family


def _predict_registered_sync(
    *,
    entry: dict[str, Any],
    bars: list[MarketBar],
    benchmark_bars: Sequence[MarketBar] | pl.DataFrame | None,
    horizon: int,
    models_root: Path,
) -> dict[str, Any] | None:
    """
    Verify integrity (with `(mtime_ns, size)` warm LRU cache) and run causal `QuantFeaturePipeline`
    inference using either a `0.6.6` multi-family adapter or legacy `0.6.5` artifact.
    """
    try:
        model_id = str(entry["model_id"])
        art_dir = Path(
            resolve_safe_path(
                models_root,
                sanitize_path_component(model_id, field_name="model_id"),
                allow_symlinks=False,
            )
        )
        if not art_dir.is_dir():
            logger.warning("Registered model dir missing for %s; falling back.", model_id)
            return None

        loaded = _load_verified_artifact_cached(
            model_id=model_id,
            art_dir=art_dir,
            models_root=models_root,
            entry=entry,
            horizon=horizon,
        )
        if loaded is None:
            return None
        kind, model_obj, schema_meta, created_at, family = loaded

        pipeline = QuantFeaturePipeline(horizon=horizon, standardize=False)
        X_last, as_of, feat_names = pipeline.extract_inference_snapshot(
            bars, benchmark_bars=benchmark_bars
        )
        if len(feat_names) != len(FEATURE_NAMES):
            return None

        adj_type = str(schema_meta.get("adj_type") or "qfq")
        data_epoch = schema_meta.get("data_snapshot_epoch")
        write_epoch = schema_meta.get("write_epoch", data_epoch)

        if kind == "adapter":
            pred = model_obj.predict_latest(X_last, as_of=as_of, horizon=horizon)
            pred["loaded_from_artifact"] = True
            pred["active_model_id"] = model_id
            pred["trained_at"] = created_at
            pred["adj_type"] = adj_type
            pred["data_snapshot_epoch"] = data_epoch
            pred["write_epoch"] = write_epoch
            pred["feature_schema_version"] = str(
                schema_meta.get("feature_schema_version") or FEATURE_SCHEMA_VERSION
            )
            return dict(pred)

        pred = model_obj.predict(X_last, as_of=as_of, horizon=horizon, timeframe=Timeframe.D1)
        curves = build_horizon_band_curves(
            point_estimate=float(pred["point_estimate"]),
            lo80=float(pred["lower_bound"]),
            up80=float(pred["upper_bound"]),
            lo95=float(pred["lower_bound_95"]),
            up95=float(pred["upper_bound_95"]),
            horizon=horizon,
        )
        pred.update(curves)
        pred["loaded_from_artifact"] = True
        pred["active_model_id"] = model_id
        pred["model_family"] = family
        pred["effective_family"] = family
        pred["trained_at"] = created_at
        pred["adj_type"] = adj_type
        pred["data_snapshot_epoch"] = data_epoch
        pred["write_epoch"] = write_epoch
        pred["feature_schema_version"] = str(
            schema_meta.get("feature_schema_version") or FEATURE_SCHEMA_VERSION
        )
        return dict(pred)
    except Exception as exc:
        logger.warning("Registered model inference failed for %s: %s", entry.get("model_id"), exc)
        return None


async def build_unified_model_catalog(
    *,
    storage: CompositeStorageEngine,
    registry: ModelRegistry | None = None,
    symbol: str | None = None,
    model_family: str | None = None,
    horizon: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """
    Build one unified read-only model catalog merging SQLite `model_registry` rows with
    verified on-disk manifests so `/ml/models` and `/prediction/artifacts` stay 100% consistent.
    """
    clean_sym = validate_symbol(symbol) if symbol else None
    clean_fam = normalize_quant_family(model_family) if model_family else None
    safe_limit = max(1, min(500, int(limit)))
    current_epoch = int(getattr(storage, "write_epoch", 0))

    rows = await storage.sqlite.list_model_registry(
        symbol=clean_sym,
        model_family=clean_fam,
        horizon=horizon,
        limit=safe_limit,
    )
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        raw_metrics = row.get("metrics_json")
        if isinstance(raw_metrics, str):
            with contextlib.suppress(Exception):
                raw_metrics = json.loads(raw_metrics)
        metrics_dict = raw_metrics if isinstance(raw_metrics, dict) else {}
        item = dict(row)
        item["adj_type"] = str(metrics_dict.get("adj_type") or item.get("adj_type") or "qfq")
        item["target_mode"] = str(
            metrics_dict.get("target_mode") or item.get("target_mode") or "close_to_close"
        )
        item["last_feature_date"] = metrics_dict.get("last_feature_date") or item.get("train_end")
        item["last_label_visible_date"] = metrics_dict.get("last_label_visible_date") or item.get(
            "train_end"
        )
        item["train_end"] = metrics_dict.get("train_end") or item.get("train_end")
        item["model_available_at"] = (
            metrics_dict.get("model_available_at") or item.get("created_at")
        )
        item["benchmark_symbol"] = metrics_dict.get("benchmark_symbol")
        item["benchmark_fallback"] = metrics_dict.get("benchmark_fallback")
        item["breadth_fallback"] = metrics_dict.get("breadth_fallback")
        item["data_snapshot_epoch"] = metrics_dict.get(
            "data_snapshot_epoch", metrics_dict.get("write_epoch", current_epoch)
        )
        item["write_epoch"] = metrics_dict.get("write_epoch", item["data_snapshot_epoch"])
        item["oos_metrics"] = metrics_dict
        item["integrity_ok"] = True
        by_id[str(row["model_id"])] = item

    if registry is not None:
        for art in registry.list_saved_artifacts():
            if not art.get("integrity_ok", False):
                continue
            mid = str(art.get("model_id") or "")
            if not mid:
                continue
            art_sym = str(art.get("symbol") or "").upper()
            if clean_sym and art_sym != clean_sym:
                continue
            if horizon is not None and int(art.get("horizon") or 0) != int(horizon):
                continue
            inferred_fam = str(art.get("model_name") or "ridge")
            with contextlib.suppress(ValueError):
                inferred_fam = normalize_quant_family(inferred_fam)
            if clean_fam and inferred_fam != clean_fam:
                continue

            if mid in by_id:
                existing = by_id[mid]
                existing["integrity_ok"] = True
                if art.get("adj_type"):
                    existing["adj_type"] = art["adj_type"]
                if art.get("data_snapshot_epoch") is not None:
                    existing["data_snapshot_epoch"] = art["data_snapshot_epoch"]
                if art.get("write_epoch") is not None:
                    existing["write_epoch"] = art["write_epoch"]
                continue

            eval_sum = art.get("evaluation_summary")
            metrics_dict = eval_sum if isinstance(eval_sum, dict) else {}
            by_id[mid] = {
                "model_id": mid,
                "symbol": art.get("symbol"),
                "model_name": str(art.get("model_name") or ""),
                "model_version": str(art.get("model_version") or APP_VERSION),
                "horizon": int(art.get("horizon") or 5),
                "timeframe": str(art.get("timeframe") or "1d"),
                "adj_type": str(art.get("adj_type") or "qfq"),
                "data_snapshot_epoch": art.get("data_snapshot_epoch", current_epoch),
                "write_epoch": art.get("write_epoch", current_epoch),
                "artifact_path": str(art.get("artifact_path") or ""),
                "model_family": inferred_fam,
                "feature_schema_version": str(
                    art.get("feature_schema_version") or FEATURE_SCHEMA_VERSION
                ),
                "sha256": str(art.get("sha256") or ""),
                "file_size_bytes": int(art.get("file_size_bytes") or 0),
                "is_default": False,
                "metrics_json": metrics_dict,
                "oos_metrics": metrics_dict,
                "status": "ready",
                "integrity_ok": True,
                "created_at": str(art.get("created_at") or datetime.now(UTC).isoformat()),
                "updated_at": str(art.get("created_at") or datetime.now(UTC).isoformat()),
            }

    merged = sorted(
        by_id.values(),
        key=lambda x: str(x.get("created_at") or ""),
        reverse=True,
    )
    return merged[:safe_limit]


async def predict_with_registered_model(
    *,
    storage: CompositeStorageEngine,
    symbol: str,
    horizon: int,
    bars: list[MarketBar],
    requested_model: str | None = None,
    model_id: str | None = None,
    model_family: str | None = None,
    target_mode: str | None = None,
    settings: Settings | None = None,
    benchmark_cache: dict[str, pl.DataFrame | None] | None = None,
) -> dict[str, Any] | None:
    """
    Look up registered model by explicit `model_id`, explicit `model_family`, or default
    for `(symbol, horizon)` in SQLite and run SHA-256 verified inference on `inference_executor`.
    When `model_id` is explicitly provided, strict exact matching is enforced (no silent swap).
    """
    eff_settings = settings or get_settings()
    entry: dict[str, Any] | None = None
    eff_target_filter = str(target_mode).strip().lower() if target_mode else None

    if model_id:
        clean_id = sanitize_path_component(model_id, field_name="model_id")
        cand = await storage.sqlite.get_model_registry_entry(clean_id)
        if cand is None or cand.get("symbol") != symbol:
            return None
        if int(cand.get("horizon") or 0) != int(horizon):
            return None
        if eff_target_filter:
            raw_m = cand.get("metrics_json")
            if isinstance(raw_m, str):
                with contextlib.suppress(Exception):
                    raw_m = json.loads(raw_m)
            cand_tm = str(
                (raw_m if isinstance(raw_m, dict) else {}).get("target_mode") or "close_to_close"
            ).lower()
            if cand_tm != eff_target_filter:
                return None
        entry = cand

    if entry is None and model_id:
        return None

    if entry is None and model_family:
        with contextlib.suppress(ValueError):
            fam = normalize_quant_family(model_family)
            entry = await storage.sqlite.get_default_model_registry(
                symbol=symbol, horizon=horizon, model_family=fam
            )
            if entry is None:
                rows = await storage.sqlite.list_model_registry(
                    symbol=symbol, horizon=horizon, model_family=fam, status="ready", limit=1
                )
                entry = rows[0] if rows else None

    if entry is None:
        family_filter: str | None = None
        req = str(requested_model or "").strip().lower()
        if req:
            with contextlib.suppress(ValueError):
                family_filter = normalize_quant_family(req)
        entry = await storage.sqlite.get_default_model_registry(
            symbol=symbol, horizon=horizon, model_family=family_filter
        )
        if entry is None and family_filter is not None:
            entry = await storage.sqlite.get_default_model_registry(
                symbol=symbol, horizon=horizon, model_family=None
            )

    if entry is None:
        return None

    region = infer_listing_region(symbol)
    bench_df: pl.DataFrame | None = None
    if benchmark_cache is not None and region in benchmark_cache:
        bench_df = benchmark_cache[region]
    else:
        for cand_sym in resolve_benchmark_for_symbol(symbol, region=region):
            cand_df = await storage.aread_panel(symbols=[cand_sym], timeframe="1d", adj_type="qfq")
            if cand_df.is_empty():
                cand_df = await storage.aread_panel(
                    symbols=[cand_sym], timeframe="1d", adj_type="none"
                )
            if not cand_df.is_empty():
                bench_df = cand_df
                break
        if benchmark_cache is not None:
            benchmark_cache[region] = bench_df

    loop = asyncio.get_running_loop()
    infer_pool = get_runtime_executors().inference_executor
    return await loop.run_in_executor(
        infer_pool,
        functools.partial(
            _predict_registered_sync,
            entry=entry,
            bars=bars,
            benchmark_bars=bench_df,
            horizon=horizon,
            models_root=eff_settings.models_dir,
        ),
    )
