"""
desktop/__init__.py
~~~~~~~~~~~~~~~~~~~
Native Windows WebView2 desktop shell package for Market Insight Engine (0.4.7).
"""

from __future__ import annotations

from desktop.display import (
    APP_USER_MODEL_ID,
    WINDOW_ASPECT_RATIO,
    MonitorMetrics,
    WindowGeometry,
    apply_window_icon,
    compute_window_geometry,
    compute_workarea_geometry,
    detect_primary_monitor_metrics,
    enable_per_monitor_dpi_awareness,
    resolve_desktop_icon_path,
    set_process_app_user_model_id,
    strip_resizable_frame,
)
from desktop.preflight import PreflightCheckError, PreflightReport, run_preflight
from desktop.single_instance import SingleInstanceGuard

__all__ = [
    "APP_USER_MODEL_ID",
    "MonitorMetrics",
    "PreflightCheckError",
    "PreflightReport",
    "SingleInstanceGuard",
    "WINDOW_ASPECT_RATIO",
    "WindowGeometry",
    "apply_window_icon",
    "compute_window_geometry",
    "compute_workarea_geometry",
    "detect_primary_monitor_metrics",
    "enable_per_monitor_dpi_awareness",
    "resolve_desktop_icon_path",
    "run_preflight",
    "set_process_app_user_model_id",
    "strip_resizable_frame",
]
