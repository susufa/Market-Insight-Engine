"""
desktop/window_state.py
~~~~~~~~~~~~~~~~~~~~~~~
Persistent desktop window geometry, size presets, and resident-tray preferences
stored atomically at `.cache/runtime/window_state.json`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from desktop.display import (
    MonitorMetrics,
    WindowGeometry,
    clamp_rect_to_monitors,
    detect_primary_monitor_metrics,
)

logger = logging.getLogger("desktop.window_state")

MIN_WINDOW_WIDTH = 1024
MIN_WINDOW_HEIGHT = 640

SIZE_PRESETS: dict[str, tuple[int, int]] = {
    "compact": (1280, 720),
    "standard": (1600, 1000),
    "large": (1920, 1080),
}


@dataclass(slots=True)
class PersistedWindowState:
    """Serialized window geometry and desktop shell preferences."""

    x: int | None = None
    y: int | None = None
    width: int | None = None
    height: int | None = None
    is_maximized: bool = False
    close_to_tray: bool = False
    resizable: bool = True
    size_preset: str = "standard"

    def normalized(self) -> PersistedWindowState:
        """Return a sanitized copy enforcing minimum dimensions and valid preset names."""
        w = int(self.width) if self.width is not None and self.width > 0 else None
        h = int(self.height) if self.height is not None and self.height > 0 else None
        if w is not None:
            w = max(MIN_WINDOW_WIDTH, w)
        if h is not None:
            h = max(MIN_WINDOW_HEIGHT, h)
        x = int(self.x) if self.x is not None and int(self.x) > -16000 else None
        y = int(self.y) if self.y is not None and int(self.y) > -16000 else None
        preset = self.size_preset if self.size_preset in (*SIZE_PRESETS, "custom") else "standard"
        return PersistedWindowState(
            x=x,
            y=y,
            width=w,
            height=h,
            is_maximized=bool(self.is_maximized),
            close_to_tray=bool(self.close_to_tray),
            resizable=bool(self.resizable),
            size_preset=preset,
        )


def resolve_window_state_path(app_root: Path | None = None) -> Path:
    """Resolve `.cache/runtime/window_state.json` respecting `MIE_CACHE_ROOT` if set."""
    env_cache = os.getenv("MIE_CACHE_ROOT", "").strip()
    if env_cache:
        cache_root = Path(env_cache).expanduser().resolve()
    elif app_root is not None:
        cache_root = app_root.resolve() / ".cache"
    else:
        cache_root = Path(__file__).resolve().parent.parent / ".cache"
    return cache_root / "runtime" / "window_state.json"


def load_window_state(path: Path) -> PersistedWindowState:
    """Load persisted desktop window state; falls back to defaults on missing/invalid JSON."""
    if not path.is_file():
        return PersistedWindowState()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return PersistedWindowState()
        return PersistedWindowState(
            x=raw.get("x") if isinstance(raw.get("x"), (int, float)) else None,
            y=raw.get("y") if isinstance(raw.get("y"), (int, float)) else None,
            width=raw.get("width") if isinstance(raw.get("width"), (int, float)) else None,
            height=raw.get("height") if isinstance(raw.get("height"), (int, float)) else None,
            is_maximized=bool(raw.get("is_maximized", False)),
            close_to_tray=bool(raw.get("close_to_tray", False)),
            resizable=bool(raw.get("resizable", True)),
            size_preset=str(raw.get("size_preset", "standard")),
        ).normalized()
    except Exception as exc:
        logger.warning("Failed to load window state from %s: %s", path, exc)
        return PersistedWindowState()


def save_window_state(path: Path, state: PersistedWindowState) -> bool:
    """Persist window state atomically via sibling temp file + `os.replace`."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(state.normalized()), indent=2, ensure_ascii=False)
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(payload + "\n", encoding="utf-8")
        os.replace(tmp_path, path)
        return True
    except Exception as exc:
        logger.warning("Failed to save window state to %s: %s", path, exc, exc_info=True)
        return False


def resolve_startup_geometry(
    state: PersistedWindowState,
    fallback: WindowGeometry,
    monitors: list[tuple[int, int, int, int]],
    primary_metrics: MonitorMetrics | None = None,
) -> tuple[WindowGeometry, bool]:
    """
    Reconcile saved physical geometry against currently connected monitors.

    Returns `(geometry, should_maximize)`. Falls back gracefully when monitors changed
    or saved dimensions are absent/corrupted.
    """
    norm = state.normalized()
    if norm.x is None or norm.y is None or norm.width is None or norm.height is None:
        return fallback, norm.is_maximized

    active_monitors = monitors or [
        (
            (primary_metrics or detect_primary_monitor_metrics()).work_x,
            (primary_metrics or detect_primary_monitor_metrics()).work_y,
            (primary_metrics or detect_primary_monitor_metrics()).work_width,
            (primary_metrics or detect_primary_monitor_metrics()).work_height,
        )
    ]

    cx, cy, cw, ch = clamp_rect_to_monitors(
        (norm.x, norm.y, norm.width, norm.height),
        active_monitors,
    )

    # Pick nearest monitor work area so saved window never exceeds current screen bounds
    mid_x = cx + cw / 2.0
    mid_y = cy + ch / 2.0
    wx, wy, ww, wh = min(
        active_monitors,
        key=lambda m: (mid_x - (m[0] + m[2] / 2.0)) ** 2 + (mid_y - (m[1] + m[3] / 2.0)) ** 2,
    )
    eff_w = (
        min(max(MIN_WINDOW_WIDTH, cw), max(MIN_WINDOW_WIDTH, ww))
        if ww >= MIN_WINDOW_WIDTH
        else ww
    )
    eff_h = (
        min(max(MIN_WINDOW_HEIGHT, ch), max(MIN_WINDOW_HEIGHT, wh))
        if wh >= MIN_WINDOW_HEIGHT
        else wh
    )
    eff_x = max(wx, min(cx, wx + max(0, ww - eff_w)))
    eff_y = max(wy, min(cy, wy + max(0, wh - eff_h)))

    eff_dpi = max(0.75, float(primary_metrics.dpi_scale if primary_metrics else fallback.dpi_scale))
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            from desktop.display import detect_monitor_metrics_for_point  # noqa: PLC0415

            sec_m = detect_monitor_metrics_for_point(int(mid_x), int(mid_y))
            if sec_m is not None and sec_m.dpi_scale > 0:
                eff_dpi = max(0.75, float(sec_m.dpi_scale))
    logical_w = max(640, int(round(eff_w / eff_dpi)))
    logical_h = max(480, int(round(eff_h / eff_dpi)))
    logical_x = int(round(eff_x / eff_dpi))
    logical_y = int(round(eff_y / eff_dpi))

    return (
        WindowGeometry(
            width=logical_w,
            height=logical_h,
            x=logical_x,
            y=logical_y,
            physical_width=int(eff_w),
            physical_height=int(eff_h),
            aspect_ratio=round(eff_w / max(1, eff_h), 4),
            dpi_scale=eff_dpi,
        ),
        norm.is_maximized,
    )


def compute_preset_rect_physical(
    preset: str,
    metrics: MonitorMetrics,
) -> tuple[int, int, int, int] | None:
    """Compute a centered physical `(x, y, w, h)` rect for a named size preset."""
    target = SIZE_PRESETS.get(preset)
    if target is None:
        return None
    tw, th = target
    eff_w = (
        min(max(MIN_WINDOW_WIDTH, tw), metrics.work_width)
        if metrics.work_width >= MIN_WINDOW_WIDTH
        else metrics.work_width
    )
    eff_h = (
        min(max(MIN_WINDOW_HEIGHT, th), metrics.work_height)
        if metrics.work_height >= MIN_WINDOW_HEIGHT
        else metrics.work_height
    )
    eff_x = metrics.work_x + max(0, (metrics.work_width - eff_w) // 2)
    eff_y = metrics.work_y + max(0, (metrics.work_height - eff_h) // 2)
    return (int(eff_x), int(eff_y), int(eff_w), int(eff_h))
