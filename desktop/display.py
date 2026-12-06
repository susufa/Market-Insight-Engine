"""
desktop/display.py
~~~~~~~~~~~~~~~~~~
Per-Monitor DPI Awareness v2 initialization, primary monitor work-area detection,
proportional 5:3 Apple-style window sizing, and Win32 resize-border removal.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Canonical 1080p reference ratios: 1600x960 on 1920x1080 (5:3 aspect ratio)
BASE_WIDTH_RATIO = 1600.0 / 1920.0  # 0.833333...
BASE_HEIGHT_RATIO = 960.0 / 1080.0  # 0.888888...
WINDOW_ASPECT_RATIO = 1600.0 / 960.0  # 5:3
APP_USER_MODEL_ID = "MarketInsightEngine.Desktop.App"

_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_PROCESS_PER_MONITOR_DPI_AWARE = 2
_MONITOR_DEFAULTTOPRIMARY = 1
_MDT_EFFECTIVE_DPI = 0
_GWL_STYLE = -16
_WS_THICKFRAME = 0x00040000
_WS_MAXIMIZEBOX = 0x00010000
_WS_MINIMIZEBOX = 0x00020000
_WS_SYSMENU = 0x00080000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010
_WM_SETICON = 0x0080
_ICON_SMALL = 0
_ICON_BIG = 1
_SM_CXICON = 11
_SM_CYICON = 12
_SM_CXSMICON = 49
_SM_CYSMICON = 50


@dataclass(frozen=True, slots=True)
class MonitorMetrics:
    """Physical screen metrics and taskbar-deducted work area for the primary monitor."""

    screen_width: int
    screen_height: int
    work_x: int
    work_y: int
    work_width: int
    work_height: int
    dpi_scale: float = 1.0


@dataclass(frozen=True, slots=True)
class WindowGeometry:
    """Computed logical coordinates (for pywebview) and physical pixel targets."""

    width: int
    height: int
    x: int
    y: int
    physical_width: int
    physical_height: int
    aspect_ratio: float
    dpi_scale: float


def enable_per_monitor_dpi_awareness() -> str:
    """
    Enable Per-Monitor DPI Awareness v2 on Windows before creating any GUI window.
    Falls back cleanly to Per-Monitor v1 or System DPI awareness on older builds.
    """
    if sys.platform != "win32":
        return "non_windows"

    user32 = ctypes.windll.user32
    with contextlib.suppress(Exception):
        set_ctx = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_ctx is not None:
            ok = bool(set_ctx(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
            if ok:
                return "per_monitor_v2"

    with contextlib.suppress(Exception):
        shcore = ctypes.windll.shcore
        res = int(shcore.SetProcessDpiAwareness(_PROCESS_PER_MONITOR_DPI_AWARE))
        if res == 0:
            return "per_monitor_v1"

    with contextlib.suppress(Exception):
        user32.SetProcessDPIAware()
        return "system_aware"

    return "unchanged"


def detect_primary_monitor_metrics() -> MonitorMetrics:
    """Query primary display physical resolution, work area, and effective DPI scale."""
    if sys.platform != "win32":
        return MonitorMetrics(
            screen_width=1920,
            screen_height=1080,
            work_x=0,
            work_y=0,
            work_width=1920,
            work_height=1040,
            dpi_scale=1.0,
        )

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", ctypes.c_uint),
        ]

    user32 = ctypes.windll.user32
    hmon = user32.MonitorFromPoint(_POINT(0, 0), _MONITOR_DEFAULTTOPRIMARY)
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        sw = int(user32.GetSystemMetrics(0)) or 1920
        sh = int(user32.GetSystemMetrics(1)) or 1080
        return MonitorMetrics(
            screen_width=sw,
            screen_height=sh,
            work_x=0,
            work_y=0,
            work_width=sw,
            work_height=max(600, sh - 40),
            dpi_scale=1.0,
        )

    screen_w = max(800, int(info.rcMonitor.right - info.rcMonitor.left))
    screen_h = max(600, int(info.rcMonitor.bottom - info.rcMonitor.top))
    work_x = int(info.rcWork.left)
    work_y = int(info.rcWork.top)
    work_w = max(800, int(info.rcWork.right - info.rcWork.left))
    work_h = max(560, int(info.rcWork.bottom - info.rcWork.top))

    dpi_scale = 1.0
    with contextlib.suppress(Exception):
        shcore = ctypes.windll.shcore
        dpi_x = ctypes.c_uint(96)
        dpi_y = ctypes.c_uint(96)
        rc = int(
            shcore.GetDpiForMonitor(
                hmon,
                _MDT_EFFECTIVE_DPI,
                ctypes.byref(dpi_x),
                ctypes.byref(dpi_y),
            )
        )
        if rc == 0 and dpi_x.value >= 72:
            dpi_scale = round(float(dpi_x.value) / 96.0, 4)

    if dpi_scale <= 0.0:
        dpi_scale = 1.0

    return MonitorMetrics(
        screen_width=screen_w,
        screen_height=screen_h,
        work_x=work_x,
        work_y=work_y,
        work_width=work_w,
        work_height=work_h,
        dpi_scale=dpi_scale,
    )


def compute_window_geometry(
    screen_width: int,
    screen_height: int,
    *,
    work_x: int = 0,
    work_y: int = 0,
    work_width: int | None = None,
    work_height: int | None = None,
    dpi_scale: float = 1.0,
    work_margin_px: int = 0,
) -> WindowGeometry:
    """
    Compute centered proportional 5:3 desktop window geometry.

    Reference anchor:
    - 1920x1080 @ 100% -> 1600x960 physical & logical pixels
    - 2560x1440 @ 100% -> 2133x1280
    - 3840x2160 @ 100% -> 3200x1920
    - Any higher DPI scale converts physical target pixels into pywebview logical units
      (`logical = round(physical / dpi_scale)`) and shrinks proportionally if needed so the
      window strictly fits within `(work_width, work_height)` without clipping the taskbar.
    """
    eff_dpi = max(0.75, float(dpi_scale))
    eff_work_w = max(640, (work_width if work_width is not None else screen_width) - work_margin_px)
    eff_work_h = max(
        480, (work_height if work_height is not None else screen_height) - work_margin_px
    )

    target_phys_w = float(screen_width) * BASE_WIDTH_RATIO
    target_phys_h = float(screen_height) * BASE_HEIGHT_RATIO

    # Preserve strict 5:3 ratio when work area height/width constrains target size
    if target_phys_w > eff_work_w or target_phys_h > eff_work_h:
        fit = min(eff_work_w / target_phys_w, eff_work_h / target_phys_h)
        target_phys_w *= fit
        target_phys_h *= fit

    phys_w = max(640, int(round(target_phys_w)))
    phys_h = max(480, int(round(target_phys_h)))
    # Re-clamp exact integer dimensions inside work area
    phys_w = min(phys_w, eff_work_w)
    phys_h = min(phys_h, eff_work_h)

    phys_x = work_x + max(0, (eff_work_w - phys_w) // 2)
    phys_y = work_y + max(0, (eff_work_h - phys_h) // 2)

    logical_w = max(600, int(round(phys_w / eff_dpi)))
    logical_h = max(420, int(round(phys_h / eff_dpi)))
    logical_x = int(round(phys_x / eff_dpi))
    logical_y = int(round(phys_y / eff_dpi))

    return WindowGeometry(
        width=logical_w,
        height=logical_h,
        x=logical_x,
        y=logical_y,
        physical_width=phys_w,
        physical_height=phys_h,
        aspect_ratio=round(phys_w / max(1, phys_h), 4),
        dpi_scale=eff_dpi,
    )


def compute_workarea_geometry(metrics: MonitorMetrics) -> WindowGeometry:
    """Compute logical coordinates covering the exact taskbar-free monitor work area."""
    eff_dpi = max(0.75, float(metrics.dpi_scale))
    logical_w = max(600, int(round(metrics.work_width / eff_dpi)))
    logical_h = max(420, int(round(metrics.work_height / eff_dpi)))
    logical_x = int(round(metrics.work_x / eff_dpi))
    logical_y = int(round(metrics.work_y / eff_dpi))
    return WindowGeometry(
        width=logical_w,
        height=logical_h,
        x=logical_x,
        y=logical_y,
        physical_width=metrics.work_width,
        physical_height=metrics.work_height,
        aspect_ratio=round(metrics.work_width / max(1, metrics.work_height), 4),
        dpi_scale=eff_dpi,
    )


def _extract_hwnd(window: Any) -> int:
    """Resolve underlying Win32 HWND integer from a `pywebview` Window instance."""
    if window is None:
        return 0
    with contextlib.suppress(Exception):
        native = getattr(window, "native", None)
        if native is not None and getattr(native, "Handle", None) is not None:
            return int(native.Handle.ToInt64())
    return 0


def set_process_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """
    Bind explicit Windows AppUserModelID before GUI window creation so the taskbar
    pins Market Insight Engine under its own icon rather than grouping with `pythonw.exe`.
    """
    if sys.platform != "win32":
        return False
    with contextlib.suppress(Exception):
        shell32 = ctypes.windll.shell32
        rc = int(shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id)))
        return rc == 0
    return False


def resolve_desktop_icon_path(app_root: Path | None = None) -> Path | None:
    """Locate packaged `mie_icon.ico` converted from project favicon SVG."""
    candidates: list[Path] = []
    env_root = os.getenv("MIE_APP_ROOT", "").strip()
    if app_root is not None:
        candidates.append(app_root / "desktop" / "assets" / "mie_icon.ico")
    if env_root:
        candidates.append(
            Path(env_root).expanduser().resolve() / "desktop" / "assets" / "mie_icon.ico"
        )
    desktop_dir = Path(__file__).resolve().parent
    candidates.extend(
        [
            desktop_dir / "assets" / "mie_icon.ico",
            desktop_dir.parent / ".cache" / "build" / "mie_icon.ico",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def apply_window_icon(window: Any, icon_path: Path | None = None) -> bool:
    """Load `mie_icon.ico` and apply both `ICON_SMALL` and `ICON_BIG` via Win32 `WM_SETICON`."""
    if sys.platform != "win32" or window is None:
        return False
    hwnd = _extract_hwnd(window)
    ico = icon_path or resolve_desktop_icon_path()
    if not hwnd or ico is None or not ico.is_file():
        return False

    user32 = ctypes.windll.user32
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.SendMessageW.restype = ctypes.c_ssize_t

    sm_w = max(16, int(user32.GetSystemMetrics(_SM_CXSMICON) or 16))
    sm_h = max(16, int(user32.GetSystemMetrics(_SM_CYSMICON) or 16))
    bg_w = max(32, int(user32.GetSystemMetrics(_SM_CXICON) or 32))
    bg_h = max(32, int(user32.GetSystemMetrics(_SM_CYICON) or 32))

    h_small = user32.LoadImageW(None, str(ico), _IMAGE_ICON, sm_w, sm_h, _LR_LOADFROMFILE)
    h_big = user32.LoadImageW(None, str(ico), _IMAGE_ICON, bg_w, bg_h, _LR_LOADFROMFILE)
    applied = False
    if h_small:
        user32.SendMessageW(hwnd, _WM_SETICON, _ICON_SMALL, h_small)
        applied = True
    if h_big:
        user32.SendMessageW(hwnd, _WM_SETICON, _ICON_BIG, h_big)
        applied = True
    return applied


def compute_frameless_window_style(style: int) -> int:
    """
    Strip resize borders and maximize box while explicitly preserving
    `WS_MINIMIZEBOX | WS_SYSMENU` so Windows taskbar click-to-minimize/restore works.
    """
    return (style & ~(_WS_THICKFRAME | _WS_MAXIMIZEBOX)) | _WS_MINIMIZEBOX | _WS_SYSMENU


def strip_resizable_frame(window: Any) -> bool:
    """
    Verify and clear `WS_THICKFRAME | WS_MAXIMIZEBOX` while keeping `WS_MINIMIZEBOX | WS_SYSMENU`
    on the underlying Win32 HWND so edges cannot be dragged to resize while taskbar minimize works.
    """
    if sys.platform != "win32" or window is None:
        return False

    hwnd = _extract_hwnd(window)
    if not hwnd:
        return False

    user32 = ctypes.windll.user32
    style = int(user32.GetWindowLongW(hwnd, _GWL_STYLE))
    new_style = compute_frameless_window_style(style)
    if new_style != style:
        user32.SetWindowLongW(hwnd, _GWL_STYLE, new_style)
        user32.SetWindowPos(
            hwnd,
            0,
            0,
            0,
            0,
            0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        )
    return True
