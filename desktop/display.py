"""
desktop/display.py
~~~~~~~~~~~~~~~~~~
Per-Monitor DPI Awareness v2 initialization, multi-monitor work-area detection,
proportional 5:3 Apple-style window sizing, Win32 physical pixel geometry helpers,
and non-blocking native window dragging (`PostMessageW`).
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Canonical 1080p reference ratios: 1600x900 on 1920x1080 (16:9 aspect ratio)
BASE_WIDTH_RATIO = 1600.0 / 1920.0  # 0.833333...
BASE_HEIGHT_RATIO = 900.0 / 1080.0  # 0.833333...
WINDOW_ASPECT_RATIO = 1600.0 / 900.0  # 16:9
APP_USER_MODEL_ID = "MarketInsightEngine.Desktop.App"

_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_PROCESS_PER_MONITOR_DPI_AWARE = 2
_MONITOR_DEFAULTTOPRIMARY = 1
_MONITOR_DEFAULTTONEAREST = 2
_MDT_EFFECTIVE_DPI = 0
_GA_ROOT = 2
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
_WM_NCLBUTTONDOWN = 0x00A1
_HTCAPTION = 2
_VK_LBUTTON = 0x01
RESIZE_DIRECTIONS: frozenset[str] = frozenset(
    {"n", "s", "e", "w", "ne", "nw", "se", "sw"}
)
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


def _default_fallback_metrics() -> MonitorMetrics:
    return MonitorMetrics(
        screen_width=1920,
        screen_height=1080,
        work_x=0,
        work_y=0,
        work_width=1920,
        work_height=1040,
        dpi_scale=1.0,
    )


def _configure_fn(lib: Any, name: str, argtypes: list[Any], restype: Any) -> None:
    fn = getattr(lib, name, None)
    if fn is not None and hasattr(fn, "argtypes"):
        with contextlib.suppress(Exception):
            fn.argtypes = argtypes
            fn.restype = restype


def _query_dpi_scale_for_monitor(user32: Any, hmon: Any, hwnd: int = 0) -> float:
    dpi_scale = 1.0
    with contextlib.suppress(Exception):
        shcore = ctypes.windll.shcore
        _configure_fn(
            shcore,
            "GetDpiForMonitor",
            [
                wintypes.HMONITOR,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint),
                ctypes.POINTER(ctypes.c_uint),
            ],
            ctypes.c_long,
        )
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

    if dpi_scale <= 1.0 and hwnd > 0:
        with contextlib.suppress(Exception):
            get_dpi_win = getattr(user32, "GetDpiForWindow", None)
            if callable(get_dpi_win):
                win_dpi = int(get_dpi_win(hwnd))
                if win_dpi >= 72:
                    dpi_scale = round(float(win_dpi) / 96.0, 4)

    return dpi_scale if dpi_scale > 0.0 else 1.0


def _metrics_from_hmonitor(user32: Any, hmon: Any, hwnd: int = 0) -> MonitorMetrics | None:
    if not hmon:
        return None
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return None

    screen_w = max(800, int(info.rcMonitor.right - info.rcMonitor.left))
    screen_h = max(600, int(info.rcMonitor.bottom - info.rcMonitor.top))
    work_x = int(info.rcWork.left)
    work_y = int(info.rcWork.top)
    work_w = max(800, int(info.rcWork.right - info.rcWork.left))
    work_h = max(560, int(info.rcWork.bottom - info.rcWork.top))
    dpi_scale = _query_dpi_scale_for_monitor(user32, hmon, hwnd=hwnd)

    return MonitorMetrics(
        screen_width=screen_w,
        screen_height=screen_h,
        work_x=work_x,
        work_y=work_y,
        work_width=work_w,
        work_height=work_h,
        dpi_scale=dpi_scale,
    )


def detect_primary_monitor_metrics() -> MonitorMetrics:
    """Query primary display physical resolution, work area, and effective DPI scale."""
    if sys.platform != "win32":
        return _default_fallback_metrics()

    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    hmon = user32.MonitorFromPoint(_POINT(0, 0), _MONITOR_DEFAULTTOPRIMARY)
    resolved = _metrics_from_hmonitor(user32, hmon, hwnd=0)
    if resolved is not None:
        return resolved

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


def detect_monitor_metrics_for_hwnd(hwnd: int) -> MonitorMetrics:
    """Query physical resolution, work area, and DPI scale for the monitor hosting `hwnd`."""
    if sys.platform != "win32" or hwnd <= 0:
        return detect_primary_monitor_metrics()

    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        hmon = user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        resolved = _metrics_from_hmonitor(user32, hmon, hwnd=hwnd)
        if resolved is not None:
            return resolved
    return detect_primary_monitor_metrics()


def detect_monitor_metrics_for_point(x: int, y: int) -> MonitorMetrics:
    """Query physical resolution, work area, and DPI scale for the monitor containing `(x, y)`."""
    if sys.platform != "win32":
        return detect_primary_monitor_metrics()

    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        pt = _POINT(int(x), int(y))
        hmon = user32.MonitorFromPoint(pt, _MONITOR_DEFAULTTONEAREST)
        resolved = _metrics_from_hmonitor(user32, hmon, hwnd=0)
        if resolved is not None:
            return resolved
    return detect_primary_monitor_metrics()


def enum_monitor_work_rects() -> list[tuple[int, int, int, int]]:
    """Enumerate physical `(work_x, work_y, work_width, work_height)` rects for active monitors."""
    if sys.platform != "win32":
        m = _default_fallback_metrics()
        return [(m.work_x, m.work_y, m.work_width, m.work_height)]

    rects: list[tuple[int, int, int, int]] = []
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        enum_proc_t = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(_RECT),
            wintypes.LPARAM,
        )

        def _cb(hmon: Any, _hdc: Any, _lprc: Any, _data: Any) -> bool:
            m = _metrics_from_hmonitor(user32, hmon, hwnd=0)
            if m is not None:
                rects.append((m.work_x, m.work_y, m.work_width, m.work_height))
            return True

        cb_ref: Callable[..., bool] = enum_proc_t(_cb)
        user32.EnumDisplayMonitors(0, 0, cb_ref, 0)

    if not rects:
        m = detect_primary_monitor_metrics()
        rects.append((m.work_x, m.work_y, m.work_width, m.work_height))
    return rects


def clamp_rect_to_monitors(
    rect: tuple[int, int, int, int],
    monitors: list[tuple[int, int, int, int]],
    *,
    min_visible_width: int = 160,
    min_titlebar_height: int = 40,
) -> tuple[int, int, int, int]:
    """
    Ensure the window's top drag/control strip remains reachable inside at least one
    visible monitor work area; otherwise translate back onto the nearest monitor.
    """
    x, y, w, h = rect
    if not monitors:
        return rect

    eff_w = max(1, int(w))
    eff_h = max(1, int(h))
    needed_overlap_w = min(eff_w, max(64, int(min_visible_width)))
    bar_h = min(eff_h, max(24, int(min_titlebar_height)))

    for wx, wy, ww, wh in monitors:
        overlap_w = min(x + eff_w, wx + ww) - max(x, wx)
        top_visible = y >= wy and y <= (wy + wh - bar_h)
        if overlap_w >= needed_overlap_w and top_visible:
            return (x, y, eff_w, eff_h)

    cx = x + eff_w / 2.0
    cy = y + eff_h / 2.0
    nearest = min(
        monitors,
        key=lambda m: (cx - (m[0] + m[2] / 2.0)) ** 2 + (cy - (m[1] + m[3] / 2.0)) ** 2,
    )
    wx, wy, ww, wh = nearest
    new_x = wx if eff_w >= ww else max(wx, min(x, wx + ww - eff_w))
    new_y = wy if eff_h >= wh else max(wy, min(y, wy + wh - eff_h))
    return (int(new_x), int(new_y), eff_w, eff_h)


def compute_drag_restore_rect(
    cursor_x: int,
    cursor_y: int,
    restore_width: int,
    restore_height: int,
    metrics: MonitorMetrics,
    *,
    cursor_ratio_x: float = 0.5,
    cursor_offset_y_css: int = 24,
) -> tuple[int, int, int, int]:
    """
    Compute proportional physical `(x, y, w, h)` under cursor when dragging a maximized window
    back to normal size, accounting for current monitor DPI and clamping above work-area top.
    """
    rw = max(640, min(int(restore_width), metrics.work_width))
    rh = max(480, min(int(restore_height), metrics.work_height))
    clamped_ratio = max(0.15, min(0.85, float(cursor_ratio_x)))
    eff_dpi = max(0.75, float(metrics.dpi_scale))
    raw_offset_phys = int(round(max(8, int(cursor_offset_y_css)) * eff_dpi))
    offset_y_phys = max(8, min(raw_offset_phys, min(96, max(16, rh // 4))))

    new_x = int(cursor_x) - int(round(rw * clamped_ratio))
    raw_y = int(cursor_y) - offset_y_phys
    max_y = max(metrics.work_y, metrics.work_y + metrics.work_height - 40)
    new_y = max(metrics.work_y, min(raw_y, max_y))
    return (new_x, new_y, rw, rh)


def _configure_user32_signatures(user32: Any) -> None:
    """Apply 64-bit-safe ctypes signatures only to real Win32 functions (skip test mocks)."""
    specs: tuple[tuple[str, list[Any], Any], ...] = (
        ("GetWindowRect", [wintypes.HWND, ctypes.POINTER(_RECT)], wintypes.BOOL),
        (
            "SetWindowPos",
            [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ],
            wintypes.BOOL,
        ),
        ("GetCursorPos", [ctypes.POINTER(_POINT)], wintypes.BOOL),
        ("IsZoomed", [wintypes.HWND], wintypes.BOOL),
        ("IsIconic", [wintypes.HWND], wintypes.BOOL),
        ("ShowWindow", [wintypes.HWND, ctypes.c_int], wintypes.BOOL),
        ("SetForegroundWindow", [wintypes.HWND], wintypes.BOOL),
        ("GetForegroundWindow", [], wintypes.HWND),
        (
            "GetWindowThreadProcessId",
            [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)],
            wintypes.DWORD,
        ),
        ("AttachThreadInput", [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL], wintypes.BOOL),
        ("ReleaseCapture", [], wintypes.BOOL),
        ("GetAncestor", [wintypes.HWND, wintypes.UINT], wintypes.HWND),
        ("GetWindowLongW", [wintypes.HWND, ctypes.c_int], ctypes.c_long),
        ("SetWindowLongW", [wintypes.HWND, ctypes.c_int, ctypes.c_long], ctypes.c_long),
        (
            "PostMessageW",
            [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM],
            wintypes.BOOL,
        ),
        ("GetAsyncKeyState", [ctypes.c_int], ctypes.c_short),
        ("MonitorFromPoint", [_POINT, wintypes.DWORD], wintypes.HMONITOR),
        ("MonitorFromWindow", [wintypes.HWND, wintypes.DWORD], wintypes.HMONITOR),
        ("GetMonitorInfoW", [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)], wintypes.BOOL),
        ("GetDpiForWindow", [wintypes.HWND], wintypes.UINT),
        ("GetSystemMetrics", [ctypes.c_int], ctypes.c_int),
    )
    for name, argtypes, restype in specs:
        _configure_fn(user32, name, argtypes, restype)


def compute_resized_rect(
    start_rect: tuple[int, int, int, int],
    start_cursor: tuple[int, int],
    cur_cursor: tuple[int, int],
    direction: str,
    *,
    min_width: int = 1024,
    min_height: int = 640,
    work_top: int | None = None,
) -> tuple[int, int, int, int]:
    """Compute physical `(x, y, w, h)` while dragging an edge or corner resize handle."""
    sx, sy, sw, sh = start_rect
    dx = int(cur_cursor[0]) - int(start_cursor[0])
    dy = int(cur_cursor[1]) - int(start_cursor[1])
    eff_min_w = max(1, int(min_width))
    eff_min_h = max(1, int(min_height))
    left, top, right, bottom = sx, sy, sx + sw, sy + sh

    if "e" in direction:
        right = max(left + eff_min_w, right + dx)
    if "w" in direction:
        left = min(right - eff_min_w, left + dx)
    if "s" in direction:
        bottom = max(top + eff_min_h, bottom + dy)
    if "n" in direction:
        top = min(bottom - eff_min_h, top + dy)
        if work_top is not None:
            top = max(int(work_top), min(bottom - eff_min_h, top))
    return (left, top, right - left, bottom - top)


def is_left_mouse_button_down() -> bool:
    """Return True if the physical primary mouse button is currently held down."""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        fn = getattr(user32, "GetAsyncKeyState", None)
        if callable(fn):
            return bool(int(fn(_VK_LBUTTON)) & 0x8000)
    return False


def get_window_rect_physical(hwnd: int) -> tuple[int, int, int, int] | None:
    """Read physical `(x, y, width, height)` for `hwnd` via Win32 `GetWindowRect`."""
    if sys.platform != "win32" or hwnd <= 0:
        return None
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    rect = _RECT()
    with contextlib.suppress(Exception):
        if bool(user32.GetWindowRect(hwnd, ctypes.byref(rect))):
            w = max(1, int(rect.right - rect.left))
            h = max(1, int(rect.bottom - rect.top))
            return (int(rect.left), int(rect.top), w, h)
    return None


def set_window_pos_physical(hwnd: int, x: int, y: int, w: int, h: int) -> bool:
    """Move and resize `hwnd` atomically in physical screen pixels via `SetWindowPos`."""
    if sys.platform != "win32" or hwnd <= 0:
        return False
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        return bool(
            user32.SetWindowPos(
                hwnd,
                0,
                int(x),
                int(y),
                max(1, int(w)),
                max(1, int(h)),
                _SWP_NOZORDER | _SWP_NOACTIVATE,
            )
        )
    return False


def get_cursor_pos_physical() -> tuple[int, int] | None:
    """Read physical screen `(x, y)` cursor coordinates via Win32 `GetCursorPos`."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    pt = _POINT()
    with contextlib.suppress(Exception):
        if bool(user32.GetCursorPos(ctypes.byref(pt))):
            return (int(pt.x), int(pt.y))
    return None


def is_window_zoomed(hwnd: int) -> bool:
    """Return True if Win32 `IsZoomed(hwnd)` reports native maximized state."""
    if sys.platform != "win32" or hwnd <= 0:
        return False
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        fn = getattr(user32, "IsZoomed", None)
        if callable(fn):
            return bool(fn(hwnd))
    return False


def is_window_iconic(hwnd: int) -> bool:
    """Return True if Win32 `IsIconic(hwnd)` reports minimized state."""
    if sys.platform != "win32" or hwnd <= 0:
        return False
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        fn = getattr(user32, "IsIconic", None)
        if callable(fn):
            return bool(fn(hwnd))
    return False


def resolve_root_hwnd(hwnd: int) -> int:
    """Resolve top-level owner/root HWND via Win32 `GetAncestor(hwnd, GA_ROOT)`."""
    if sys.platform != "win32" or hwnd <= 0:
        return hwnd
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        get_anc = getattr(user32, "GetAncestor", None)
        if callable(get_anc):
            root = int(get_anc(hwnd, _GA_ROOT) or 0)
            if root > 0:
                return root
    return hwnd


def dispatch_window_ui_thread(window: Any, callback: Callable[[], bool]) -> bool:
    """
    Marshal `callback` onto the WinForms STA UI thread via non-blocking `BeginInvoke`
    when invoked from a background WebView2 bridge thread; otherwise execute inline.
    """
    if window is None:
        return callback()
    invoke_req = False
    try:
        native = getattr(window, "native", None)
        invoke_req = bool(getattr(native, "InvokeRequired", False)) if native is not None else False
        begin_inv = getattr(native, "BeginInvoke", None) if native is not None else None
        if invoke_req and callable(begin_inv):
            from System import Action  # noqa: PLC0415

            begin_inv(Action(lambda: callback()))
            return True
    except Exception:
        if invoke_req:
            return False
    return callback()


def _release_active_thread_capture(user32: Any) -> None:
    """Release mouse capture across the calling thread and foreground WebView2 thread if needed."""
    attached_fg_tid = 0
    cur_tid = 0
    with contextlib.suppress(Exception):
        kernel32 = getattr(ctypes.windll, "kernel32", None)
        if kernel32 is not None:
            _configure_fn(kernel32, "GetCurrentThreadId", [], wintypes.DWORD)
        get_tid = getattr(kernel32, "GetCurrentThreadId", None)
        get_fg = getattr(user32, "GetForegroundWindow", None)
        get_wtpid = getattr(user32, "GetWindowThreadProcessId", None)
        attach = getattr(user32, "AttachThreadInput", None)
        if callable(get_tid) and callable(get_fg) and callable(get_wtpid) and callable(attach):
            cur_tid = int(get_tid() or 0)
            fg_hwnd = int(get_fg() or 0)
            if fg_hwnd > 0:
                fg_tid = int(get_wtpid(fg_hwnd, None) or 0)
                if (
                    fg_tid > 0
                    and cur_tid > 0
                    and fg_tid != cur_tid
                    and bool(attach(cur_tid, fg_tid, True))
                ):
                    attached_fg_tid = fg_tid
    try:
        user32.ReleaseCapture()
    finally:
        if attached_fg_tid and cur_tid:
            with contextlib.suppress(Exception):
                user32.AttachThreadInput(cur_tid, attached_fg_tid, False)


def begin_native_window_drag(hwnd: int) -> bool:
    """
    Hand off window movement to Windows DWM using `ReleaseCapture` + non-blocking
    `PostMessageW(root_hwnd, WM_NCLBUTTONDOWN, HTCAPTION, lparam)` (never `SendMessageW`).
    """
    if sys.platform != "win32" or hwnd <= 0:
        return False
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    with contextlib.suppress(Exception):
        if not is_left_mouse_button_down():
            return False
        target_hwnd = resolve_root_hwnd(hwnd)
        lparam = 0
        get_cursor = getattr(user32, "GetCursorPos", None)
        if callable(get_cursor):
            pt = _POINT()
            if bool(get_cursor(ctypes.byref(pt))):
                lparam = ((int(pt.y) & 0xFFFF) << 16) | (int(pt.x) & 0xFFFF)
        _release_active_thread_capture(user32)
        return bool(user32.PostMessageW(target_hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, lparam))
    return False


def clamp_window_to_visible_monitors(hwnd: int) -> bool:
    """Clamp `hwnd` back inside visible monitor work areas if off-screen or title-clipped."""
    if sys.platform != "win32" or hwnd <= 0:
        return False
    rect = get_window_rect_physical(hwnd)
    if rect is None:
        return False
    monitors = enum_monitor_work_rects()
    clamped = clamp_rect_to_monitors(rect, monitors)
    if clamped != rect:
        return set_window_pos_physical(hwnd, clamped[0], clamped[1], clamped[2], clamped[3])
    return True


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
    Compute centered proportional 1600/1920 × 900/1080 (16:9) desktop window geometry.

    Reference anchor:
    - 1920x1080 @ 100% -> 1600x900 physical & logical pixels
    - 2560x1440 @ 100% -> 2133x1200
    - 3840x2160 @ 100% -> 3200x1800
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

    # Preserve strict proportional ratio when work area height/width constrains target size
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


def ensure_frameless_taskbar_style(window: Any) -> bool:
    """Preserve `WS_MINIMIZEBOX | WS_SYSMENU` on frameless WinForms windows without thick border."""
    if sys.platform != "win32" or window is None:
        return False
    hwnd = _extract_hwnd(window)
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    _configure_user32_signatures(user32)
    style = int(user32.GetWindowLongW(hwnd, _GWL_STYLE))
    new_style = style | _WS_MINIMIZEBOX | _WS_SYSMENU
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
    _configure_user32_signatures(user32)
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
