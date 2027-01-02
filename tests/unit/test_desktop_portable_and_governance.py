"""
tests/unit/test_desktop_portable_and_governance.py
Consolidated domain test suite merged from:
  - test_desktop_window_045.py
  - test_portable_046.py
  - test_v0106_desktop_native.py
  - test_governance_and_manifest_0910.py
  - test_release_matrix_068.py
  - test_security_privacy_audit_077.py
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import shutil
import socket
import struct
import sys
import time
import urllib.request
import uuid
import zipfile
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_api
import api.v1.market as market_module
from acquisition.service import AsyncRawArchiveQueue
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config import get_settings
from config.logging_config import configure_logging, shutdown_logging
from config.settings import Settings
from core.entities import AdjustType, DataOrigin, MarketBar, Security, Timeframe
from core.executors import (
    compute_cpu_throttle_sleep_seconds,
    resolve_compute_worker_count,
)
from core.log_stream import clear_registered_secrets, get_log_buffer
from core.version import APP_VERSION
from desktop.bridge import JsApi, send_desktop_notification
from desktop.display import (
    _GWL_STYLE,
    _HTCAPTION,
    _MDT_EFFECTIVE_DPI,
    _MONITOR_DEFAULTTONEAREST,
    _SWP_FRAMECHANGED,
    _WM_NCLBUTTONDOWN,
    _WS_MAXIMIZEBOX,
    _WS_MINIMIZEBOX,
    _WS_SYSMENU,
    _WS_THICKFRAME,
    MonitorMetrics,
    WindowGeometry,
    begin_native_window_drag,
    clamp_rect_to_monitors,
    clamp_window_to_visible_monitors,
    compute_drag_restore_rect,
    compute_frameless_window_style,
    compute_window_geometry,
    compute_workarea_geometry,
    detect_monitor_metrics_for_hwnd,
    dispatch_window_ui_thread,
    resolve_root_hwnd,
    strip_resizable_frame,
)
from desktop.launcher import build_splash_html
from desktop.launcher_stub import (
    build_launch_env,
    resolve_python_runtime,
    resolve_stub_app_root,
    validate_external_tree,
)
from desktop.preflight import (
    PreflightCheckError,
    check_directory_writable,
    check_disk_space,
    run_preflight,
)
from desktop.server import EmbeddedBackendServer, find_free_port
from desktop.single_instance import SingleInstanceGuard
from desktop.tray import NotificationCoalescer, QueuedNotification, format_coalesced_notification
from desktop.window_state import (
    MIN_WINDOW_HEIGHT,
    MIN_WINDOW_WIDTH,
    PersistedWindowState,
    compute_preset_rect_physical,
    load_window_state,
    resolve_startup_geometry,
    save_window_state,
)
from models.artifact_security import ArtifactFileRecord, ModelManifest, collect_dependency_versions
from models.training_manager import reset_training_manager
from scripts.build_portable_release import (
    REPO_ROOT,
    convert_svg_to_ico,
    resolve_favicon_svg_text,
    run_build,
    validate_portable_purity,
)
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import DiskQuotaExceededError, ParquetStorageManager
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, SQLiteMetadataManager

# ==========================================================================
# Merged from test_desktop_window_045.py
# ==========================================================================

@pytest.mark.parametrize(
    ("screen_w", "screen_h", "work_h", "dpi", "exp_phys", "exp_logical"),
    [
        (1920, 1080, 1040, 1.0, (1600, 900), (1600, 900)),
        (2560, 1440, 1392, 1.0, (2133, 1200), (2133, 1200)),
        (3840, 2160, 2100, 1.0, (3200, 1800), (3200, 1800)),
        (3840, 2160, 2080, 2.0, (3200, 1800), (1600, 900)),
        (1920, 1080, 1030, 1.25, (1600, 900), (1280, 720)),
    ],
)
def test_compute_window_geometry_proportional_and_dpi(
    screen_w: int,
    screen_h: int,
    work_h: int,
    dpi: float,
    exp_phys: tuple[int, int],
    exp_logical: tuple[int, int],
) -> None:
    """Verify 1600/1920 × 900/1080 (16:9) proportion across 1080p, 2K, 4K, and High-DPI monitors."""
    geom = compute_window_geometry(
        screen_w,
        screen_h,
        work_x=0,
        work_y=0,
        work_width=screen_w,
        work_height=work_h,
        dpi_scale=dpi,
    )
    assert (geom.physical_width, geom.physical_height) == exp_phys
    assert (geom.width, geom.height) == exp_logical
    assert geom.aspect_ratio == pytest.approx(16.0 / 9.0, abs=0.01)
    assert geom.physical_width <= screen_w
    assert geom.physical_height <= work_h


def test_compute_window_geometry_clamps_tall_taskbar_preserving_aspect() -> None:
    """When monitor work height is unusually small, window shrinks proportionally keeping 16:9."""
    geom = compute_window_geometry(
        1920,
        1080,
        work_x=0,
        work_y=0,
        work_width=1920,
        work_height=720,
        dpi_scale=1.0,
    )
    assert geom.physical_height <= 720
    assert geom.physical_width <= 1920
    assert geom.physical_width == 1280
    assert geom.physical_height == 720
    assert geom.aspect_ratio == pytest.approx(16.0 / 9.0, abs=1e-3)


def test_compute_workarea_geometry_respects_offset_and_dpi() -> None:
    """Maximized work-area geometry maps physical work rect cleanly to logical pywebview units."""
    metrics = MonitorMetrics(
        screen_width=2560,
        screen_height=1440,
        work_x=60,
        work_y=0,
        work_width=2500,
        work_height=1380,
        dpi_scale=1.25,
    )
    work_geom = compute_workarea_geometry(metrics)
    assert work_geom.x == 48
    assert work_geom.y == 0
    assert work_geom.width == 2000
    assert work_geom.height == 1104
    assert (work_geom.physical_width, work_geom.physical_height) == (2500, 1380)


def test_single_instance_guard_lifecycle() -> None:
    """First mutex holder succeeds; second holder on Windows is rejected until first releases."""
    mutex_name = rf"Local\MIE_Test_SingleInstance_{uuid.uuid4().hex}"
    g1 = SingleInstanceGuard(mutex_name)
    g2 = SingleInstanceGuard(mutex_name)
    try:
        assert g1.acquire() is True
        assert g1.acquired is True
        if sys.platform == "win32":
            assert g2.acquire() is False
            assert g2.acquired is False
        g1.release()
        assert g1.acquired is False

        g3 = SingleInstanceGuard(mutex_name)
        try:
            assert g3.acquire() is True
        finally:
            g3.release()
    finally:
        g2.release()
        g1.release()


def test_embedded_backend_server_and_js_bridge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Boot embedded FastAPI server on ephemeral port, inspect JsApi, and verify clean port exit."""
    from config.settings import get_settings

    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", "")
    get_settings.cache_clear()
    port = find_free_port("127.0.0.1")
    assert port > 1024

    server = EmbeddedBackendServer(host="127.0.0.1", port=port)
    shutdown_calls: list[bool] = []
    geom = WindowGeometry(
        width=1600,
        height=960,
        x=160,
        y=40,
        physical_width=1600,
        physical_height=960,
        aspect_ratio=round(5.0 / 3.0, 4),
        dpi_scale=1.0,
    )
    api = JsApi(
        server=server,
        default_geometry=geom,
        on_shutdown=lambda: shutdown_calls.append(True),
    )

    try:
        server.start(timeout_seconds=12.0)
        assert server.ui_desktop_url == f"http://127.0.0.1:{port}/ui/?desktop=1"

        with urllib.request.urlopen(f"{server.base_url}/api/v1/system/health", timeout=2.0) as resp:
            assert resp.status == 200

        ctx = api.get_desktop_context()
        assert ctx["is_desktop"] is True
        assert ctx["api_token"] == server.api_token
        assert ctx["window_size"]["width"] == 1600
        assert ctx["window_size"]["height"] == 960
        assert ctx["is_maximized"] is False

        toggled = api.toggle_maximize()
        assert toggled["is_maximized"] is True
        restored = api.toggle_maximize()
        assert restored["is_maximized"] is False
        assert restored["width"] == 1600
        assert restored["height"] == 960

        opened_paths: list[str] = []
        if hasattr(os, "startfile"):
            monkeypatch.setattr(os, "startfile", lambda p: opened_paths.append(str(p)))
        # Redirect logs_dir check safely without launching Explorer
        monkeypatch.setattr(server._settings, "data_root", tmp_path / "data")
        log_res: dict[str, Any] = api.open_logs_dir()
        assert log_res["ok"] is True
        assert Path(log_res["path"]).exists()
        if sys.platform == "win32":
            assert opened_paths == [log_res["path"]]
    finally:
        server.shutdown(timeout_seconds=6.0)
        from config.settings import get_settings

        get_settings.cache_clear()

    # Confirm port has been cleanly released
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_strip_resizable_frame_preserves_taskbar_minimize_style(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`strip_resizable_frame()` strips resize/max bits while keeping taskbar minimize."""
    initial_style = _WS_THICKFRAME | _WS_MAXIMIZEBOX | 0x10000000  # WS_VISIBLE
    computed = compute_frameless_window_style(initial_style)
    assert (computed & _WS_THICKFRAME) == 0
    assert (computed & _WS_MAXIMIZEBOX) == 0
    assert (computed & _WS_MINIMIZEBOX) == _WS_MINIMIZEBOX
    assert (computed & _WS_SYSMENU) == _WS_SYSMENU

    if sys.platform != "win32":
        return

    style_box = [initial_style]
    swp_flags: list[int] = []

    class _FakeUser32:
        def GetWindowLongW(self, _hwnd: int, idx: int) -> int:
            assert idx == _GWL_STYLE
            return style_box[0]

        def SetWindowLongW(self, _hwnd: int, idx: int, val: int) -> int:
            assert idx == _GWL_STYLE
            prev = style_box[0]
            style_box[0] = val
            return prev

        def SetWindowPos(
            self,
            _hwnd: int,
            _after: int,
            _x: int,
            _y: int,
            _cx: int,
            _cy: int,
            flags: int,
        ) -> int:
            swp_flags.append(flags)
            return 1

    class _FakeHandle:
        def ToInt64(self) -> int:
            return 987654

    class _FakeNative:
        Handle = _FakeHandle()

    class _FakeWin:
        native = _FakeNative()

    import ctypes

    monkeypatch.setattr(ctypes.windll, "user32", _FakeUser32())
    assert strip_resizable_frame(_FakeWin()) is True
    assert (style_box[0] & _WS_THICKFRAME) == 0
    assert (style_box[0] & _WS_MAXIMIZEBOX) == 0
    assert (style_box[0] & _WS_MINIMIZEBOX) == _WS_MINIMIZEBOX
    assert (style_box[0] & _WS_SYSMENU) == _WS_SYSMENU
    assert swp_flags and (swp_flags[0] & _SWP_FRAMECHANGED) == _SWP_FRAMECHANGED


def test_js_api_close_window_hides_immediately_and_releases_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """`close_window()` hides synchronously (0ms exit) then tears down backend & port async."""
    from config.settings import get_settings

    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_META_DB_PATH", "")
    get_settings.cache_clear()
    port = find_free_port("127.0.0.1")
    server = EmbeddedBackendServer(host="127.0.0.1", port=port)
    server.start(timeout_seconds=12.0)

    events: list[str] = []

    class _FakeWindow:
        def hide(self) -> None:
            events.append("hide")

        def destroy(self) -> None:
            events.append("destroy")

    def _shutdown() -> None:
        server.shutdown(timeout_seconds=6.0)
        events.append("shutdown")

    geom = WindowGeometry(
        width=1600,
        height=960,
        x=160,
        y=40,
        physical_width=1600,
        physical_height=960,
        aspect_ratio=round(5.0 / 3.0, 4),
        dpi_scale=1.0,
    )
    api = JsApi(server=server, default_geometry=geom, on_shutdown=_shutdown)
    api.attach_window(_FakeWindow())

    res = api.close_window()
    assert res == {"ok": True}
    assert events[0] == "hide"

    assert api._shutdown_thread is not None
    api._shutdown_thread.join(timeout=8.0)
    assert events == ["hide", "shutdown", "destroy"]
    from config.settings import get_settings

    get_settings.cache_clear()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_splash_html_pure_black_and_self_contained() -> None:
    html = build_splash_html()
    assert "#000000" in html
    assert "#C8F135" in html
    assert "正在唤醒本地引擎" in html
    assert "fonts.googleapis.com" not in html


@pytest.mark.parametrize(
    ("dpi_val", "expected_scale"),
    [(96, 1.0), (120, 1.25), (144, 1.5), (192, 2.0)],
)
def test_detect_monitor_metrics_for_hwnd_multi_monitor_and_dpi(
    monkeypatch: pytest.MonkeyPatch,
    dpi_val: int,
    expected_scale: float,
) -> None:
    """`detect_monitor_metrics_for_hwnd` queries host monitor rect and DPI scale cleanly."""
    if sys.platform != "win32":
        metrics = detect_monitor_metrics_for_hwnd(12345)
        assert metrics.dpi_scale == 1.0
        return

    import ctypes

    seen_flags: list[int] = []

    class _FakeUser32:
        def MonitorFromWindow(self, hwnd: int, flags: int) -> int:
            assert hwnd == 4242
            seen_flags.append(flags)
            return 9001

        def GetMonitorInfoW(self, hmon: int, info_ptr: Any) -> int:
            assert hmon == 9001
            info = info_ptr._obj
            info.rcMonitor.left, info.rcMonitor.top = 1920, 0
            info.rcMonitor.right, info.rcMonitor.bottom = 4480, 1440
            info.rcWork.left, info.rcWork.top = 1920, 0
            info.rcWork.right, info.rcWork.bottom = 4480, 1392
            return 1

    class _FakeShcore:
        def GetDpiForMonitor(
            self,
            hmon: int,
            dpi_type: int,
            dpi_x_ptr: Any,
            dpi_y_ptr: Any,
        ) -> int:
            assert hmon == 9001
            assert dpi_type == _MDT_EFFECTIVE_DPI
            dpi_x_ptr._obj.value = dpi_val
            dpi_y_ptr._obj.value = dpi_val
            return 0

    monkeypatch.setattr(ctypes.windll, "user32", _FakeUser32())
    monkeypatch.setattr(ctypes.windll, "shcore", _FakeShcore())

    metrics = detect_monitor_metrics_for_hwnd(4242)
    assert seen_flags == [_MONITOR_DEFAULTTONEAREST]
    assert metrics.screen_width == 2560
    assert metrics.screen_height == 1440
    assert metrics.work_x == 1920
    assert metrics.work_y == 0
    assert metrics.work_width == 2560
    assert metrics.work_height == 1392
    assert metrics.dpi_scale == pytest.approx(expected_scale, abs=1e-4)


def test_compute_drag_restore_rect_clamps_ratio_y_and_scales_offset() -> None:
    """Maximized drag restore anchors proportionally below pointer at monitor DPI."""
    metrics = MonitorMetrics(
        screen_width=2560,
        screen_height=1440,
        work_x=1920,
        work_y=40,
        work_width=2560,
        work_height=1400,
        dpi_scale=1.5,
    )
    # Ratio < 0.15 clamps to 0.15; offset_y 24 CSS px * 1.5 DPI = 36 phys px
    rx, ry, rw, rh = compute_drag_restore_rect(
        cursor_x=2500,
        cursor_y=90,
        restore_width=1600,
        restore_height=960,
        metrics=metrics,
        cursor_ratio_x=0.05,
        cursor_offset_y_css=24,
    )
    assert (rw, rh) == (1600, 960)
    assert rx == 2500 - int(round(1600 * 0.15))
    assert ry == 90 - 36

    # Ratio > 0.85 clamps to 0.85 and top edge never goes above metrics.work_y
    rx2, ry2, _, _ = compute_drag_restore_rect(
        cursor_x=4000,
        cursor_y=45,
        restore_width=1600,
        restore_height=960,
        metrics=metrics,
        cursor_ratio_x=0.98,
        cursor_offset_y_css=30,
    )
    assert rx2 == 4000 - int(round(1600 * 0.85))
    assert ry2 == 40


def test_clamp_rect_to_monitors_rescues_offscreen_window() -> None:
    """Off-screen or titlebar-clipped rects snap back onto nearest visible monitor."""
    monitors = [(0, 0, 1920, 1040), (1920, 0, 2560, 1392)]
    assert clamp_rect_to_monitors((2100, 120, 1600, 960), monitors) == (2100, 120, 1600, 960)
    rescued = clamp_rect_to_monitors((5200, -150, 1600, 960), monitors)
    assert rescued == (1920 + 2560 - 1600, 0, 1600, 960)


def test_begin_native_window_drag_uses_nonblocking_postmessage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`begin_native_window_drag` calls ReleaseCapture + PostMessageW and NEVER SendMessageW."""
    if sys.platform != "win32":
        assert begin_native_window_drag(0) is False
        return

    import ctypes

    calls: list[tuple[Any, ...]] = []

    left_down = True

    class _FakeUser32:
        def GetAsyncKeyState(self, _vk: int) -> int:
            return 0x8000 if left_down else 0

        def ReleaseCapture(self) -> int:
            calls.append(("ReleaseCapture",))
            return 1

        def PostMessageW(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            calls.append(("PostMessageW", hwnd, msg, wparam, lparam))
            return 1

        def SendMessageW(self, *_args: Any) -> int:
            raise AssertionError("Blocking SendMessageW must NOT be used for window drag")

    monkeypatch.setattr(ctypes.windll, "user32", _FakeUser32())
    assert begin_native_window_drag(7788) is True
    assert calls == [
        ("ReleaseCapture",),
        ("PostMessageW", 7788, _WM_NCLBUTTONDOWN, _HTCAPTION, 0),
    ]
    calls.clear()
    left_down = False
    assert begin_native_window_drag(7788) is False
    assert calls == []


def test_js_api_multimonitor_maximize_drag_restore_and_sync(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """
    Verify secondary-monitor maximize, in-place restore, maximized drag-restore,
    visible-monitor clamping, and `sync_window_state()` calibration.
    """
    import desktop.bridge as bridge_mod

    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    server = EmbeddedBackendServer(host="127.0.0.1", port=find_free_port("127.0.0.1"))
    geom = WindowGeometry(
        width=1600,
        height=960,
        x=160,
        y=40,
        physical_width=1600,
        physical_height=960,
        aspect_ratio=round(5.0 / 3.0, 4),
        dpi_scale=1.0,
    )
    api = JsApi(server=server, default_geometry=geom, on_shutdown=lambda: None)

    class _Handle:
        def ToInt64(self) -> int:
            return 5566

    class _Native:
        Handle = _Handle()

    class _Win:
        native = _Native()

    api.attach_window(_Win())

    sec_metrics = MonitorMetrics(
        screen_width=2560,
        screen_height=1440,
        work_x=1920,
        work_y=0,
        work_width=2560,
        work_height=1392,
        dpi_scale=1.25,
    )
    rect_state = [(2100, 120, 1600, 960)]
    clamp_calls: list[int] = []
    drag_calls: list[int] = []
    zoom_state = [False]
    cursor_pos = [(3000, 18)]

    monkeypatch.setattr(bridge_mod, "detect_monitor_metrics_for_hwnd", lambda _h: sec_metrics)
    monkeypatch.setattr(
        bridge_mod, "get_window_rect_physical", lambda _h: rect_state[0]
    )

    def _fake_set_pos(_h: int, x: int, y: int, w: int, h: int) -> bool:
        rect_state[0] = (x, y, w, h)
        return True

    monkeypatch.setattr(bridge_mod, "set_window_pos_physical", _fake_set_pos)
    monkeypatch.setattr(bridge_mod, "strip_resizable_frame", lambda _w: True)
    monkeypatch.setattr(
        bridge_mod,
        "enum_monitor_work_rects",
        lambda: [(0, 0, 1920, 1040), (1920, 0, 2560, 1392)],
    )
    monkeypatch.setattr(
        bridge_mod,
        "clamp_window_to_visible_monitors",
        lambda h: (clamp_calls.append(h), True)[1],
    )
    monkeypatch.setattr(bridge_mod, "get_cursor_pos_physical", lambda: cursor_pos[0])
    monkeypatch.setattr(
        bridge_mod,
        "begin_native_window_drag",
        lambda h: (drag_calls.append(h), True)[1],
    )
    monkeypatch.setattr(bridge_mod, "is_window_zoomed", lambda _h: zoom_state[0])

    # 1. Maximize on secondary monitor (should fill secondary work rect, not primary)
    max_res = api.toggle_maximize()
    assert max_res["is_maximized"] is True
    assert rect_state[0] == (1920, 0, 2560, 1392)
    assert api._restore_geometry == (2100, 120, 1600, 960)

    # 2. Restore in-place to original physical coordinates on secondary monitor
    rest_res = api.toggle_maximize()
    assert rest_res["is_maximized"] is False
    assert rect_state[0] == (2100, 120, 1600, 960)
    assert clamp_calls == [5566]

    # 3. Normal drag delegates natively without changing maximized flag
    drag1 = api.start_window_drag(0.5, 20)
    assert drag1 == {"ok": True, "is_maximized": False}
    assert drag_calls == [5566]

    # 4. Maximize again, then drag-restore proportionally below pointer
    api.toggle_maximize()
    assert rect_state[0] == (1920, 0, 2560, 1392)
    drag2 = api.start_window_drag(0.5, 24)
    assert drag2 == {"ok": True, "is_maximized": False}
    assert rect_state[0][2:] == (1600, 960)
    assert rect_state[0][0] == 3000 - 800
    assert rect_state[0][1] == 0  # 18 - round(24*1.25)=18-30 -> clamped to work_y=0
    assert drag_calls == [5566, 5566]

    # 5. sync_window_state reconciles external snap/zoom and normal rect
    zoom_state[0] = True
    assert api.sync_window_state() == {"ok": True, "is_maximized": True}
    zoom_state[0] = False
    rect_state[0] = (1920, 0, 2560, 1392)
    assert api.sync_window_state() == {"ok": True, "is_maximized": True}
    rect_state[0] = (2200, 140, 1600, 960)
    assert api.sync_window_state() == {"ok": True, "is_maximized": False}
    assert api._restore_geometry == (2200, 140, 1600, 960)


def test_clamp_window_to_visible_monitors_moves_invalid_hwnd_rect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`clamp_window_to_visible_monitors` writes clamped position when window drifted offscreen."""
    if sys.platform != "win32":
        assert clamp_window_to_visible_monitors(0) is False
        return

    import desktop.display as disp_mod

    moved: list[tuple[int, int, int, int, int]] = []
    monkeypatch.setattr(disp_mod, "get_window_rect_physical", lambda _h: (-2800, 40, 1200, 800))
    monkeypatch.setattr(disp_mod, "enum_monitor_work_rects", lambda: [(0, 0, 1920, 1040)])
    monkeypatch.setattr(
        disp_mod,
        "set_window_pos_physical",
        lambda h, x, y, w, h2: (moved.append((h, x, y, w, h2)), True)[1],
    )
    assert clamp_window_to_visible_monitors(999) is True
    assert moved == [(999, 0, 40, 1200, 800)]


def test_resolve_root_hwnd_and_dispatch_ui_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify GA_ROOT top-level HWND resolution and non-blocking WinForms STA UI dispatch."""
    import types

    executed: list[str] = []
    assert dispatch_window_ui_thread(None, lambda: (executed.append("inline"), True)[1]) is True
    assert executed == ["inline"]

    dispatched: list[Any] = []
    fake_system = types.ModuleType("System")
    fake_system.Action = lambda fn: ("Action", fn)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "System", fake_system)

    class _FakeNative:
        InvokeRequired = True

        def BeginInvoke(self, action: Any) -> None:
            dispatched.append(action)

    class _FakeWin:
        native = _FakeNative()

    assert dispatch_window_ui_thread(_FakeWin(), lambda: (executed.append("sta"), True)[1]) is True
    assert len(dispatched) == 1
    assert dispatched[0][0] == "Action"
    assert executed == ["inline"]
    dispatched[0][1]()
    assert executed == ["inline", "sta"]

    if sys.platform == "win32":
        import ctypes

        monkeypatch.setattr(
            ctypes.windll.user32,
            "GetAncestor",
            lambda _h, flags: 8800 if flags == 2 else 0,
        )
        assert resolve_root_hwnd(1234) == 8800
        monkeypatch.setattr(ctypes.windll.user32, "GetAncestor", lambda _h, _f: 0)
        assert resolve_root_hwnd(1234) == 1234


# ==========================================================================
# Merged from test_portable_046.py
# ==========================================================================

_DiskUsage = namedtuple("_DiskUsage", ("total", "used", "free"))


def _isolate_app_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    app_root: Path | None = None,
) -> Path:
    root = app_root or (tmp_path / "app_root")
    data_root = root / "data"
    cache_root = root / ".cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.delenv("MIE_WEB_DIST_DIR", raising=False)
    monkeypatch.delenv("MIE_CUSTOM_THEME_PATH", raising=False)
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    market_module._storage_engine = None
    return root


def test_custom_theme_hot_reload_and_missing_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`GET /ui/custom-theme.css` serves live edits with `no-cache` and empty CSS when missing."""
    root = _isolate_app_env(monkeypatch, tmp_path)
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "web" / "dist").mkdir(parents=True, exist_ok=True)
    (root / "web" / "dist" / "index.html").write_text(
        "<!doctype html><html><head></head><body>ok</body></html>",
        encoding="utf-8",
    )

    css_file = root / "config" / "custom_theme.css"
    app = create_app()
    with TestClient(app) as client:
        # Missing file must gracefully return 200 empty CSS without breaking UI
        missing_resp = client.get("/ui/custom-theme.css")
        assert missing_resp.status_code == 200
        assert missing_resp.headers["content-type"].startswith("text/css")
        assert missing_resp.headers["cache-control"] == "no-cache"
        assert missing_resp.text == ""

        # Edit CSS on disk -> reflected immediately without restarting or rebuilding exe
        css_file.write_text(':root { --accent: #FF6B00; }\n', encoding="utf-8")
        live_resp = client.get("/ui/custom-theme.css")
        assert live_resp.status_code == 200
        assert "--accent: #FF6B00" in live_resp.text

        css_file.write_text(':root { --accent: #38BDF8; }\n', encoding="utf-8")
        updated_resp = client.get("/ui/custom-theme.css")
        assert updated_resp.status_code == 200
        assert "--accent: #38BDF8" in updated_resp.text

        # External hot-swapped web/dist/ is also mounted directly from APP_ROOT
        ui_resp = client.get("/ui/")
        assert ui_resp.status_code == 200
        assert "<body>ok</body>" in ui_resp.text


def test_preflight_disk_space_thresholds_and_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify writable check, disk space warning (<500MB), and hard block (<50MB)."""
    target_dir = tmp_path / "writable_check"
    check_directory_writable(target_dir)
    assert target_dir.is_dir()

    # Healthy disk (> 2 GB)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**11, used=10**10, free=3 * 1024**3)
    )
    free_mb, warn = check_disk_space(tmp_path)
    assert free_mb >= 3000.0
    assert warn is None

    # Low disk warning (< 500 MB, >= 50 MB)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**10, used=9**9, free=300 * 1024**2)
    )
    free_mb, warn = check_disk_space(tmp_path)
    assert 299.0 <= free_mb <= 301.0
    assert warn is not None and "500" in warn

    # Critical disk block (< 50 MB)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**10, used=10**10, free=20 * 1024**2)
    )
    with pytest.raises(PreflightCheckError, match="50 MB"):
        check_disk_space(tmp_path)


def test_preflight_webview2_detection_and_boot_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing WebView2 blocks cleanly with Chinese guidance; present WebView2 logs boot metrics."""
    app_root = tmp_path / "portable_preflight"
    app_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**11, used=10**10, free=5 * 1024**3)
    )
    monkeypatch.setattr(
        "desktop.preflight.detect_primary_monitor_metrics",
        lambda: MonitorMetrics(1920, 1080, 0, 0, 1920, 1040, 1.0),
    )

    # Missing WebView2 -> raises PreflightCheckError & records logs/launcher_boot.log
    monkeypatch.setattr("desktop.preflight.check_webview2_runtime", lambda: None)
    with pytest.raises(PreflightCheckError, match="WebView2"):
        run_preflight(app_root=app_root, require_webview2=True, notify_gui=False)
    boot_log = app_root / "logs" / "launcher_boot.log"
    assert boot_log.is_file()
    assert "WebView2" in boot_log.read_text(encoding="utf-8")

    # Present WebView2 -> succeeds cleanly
    monkeypatch.setattr("desktop.preflight.check_webview2_runtime", lambda: "130.0.2849.80")
    report = run_preflight(app_root=app_root, require_webview2=True, notify_gui=False)
    assert report.webview2_version == "130.0.2849.80"
    assert report.monitor.screen_width == 1920
    assert "Preflight OK" in boot_log.read_text(encoding="utf-8")


def test_launcher_stub_app_root_and_runtime_priority(tmp_path: Path) -> None:
    """Stub launcher resolves root, prioritizes python-embed, and injects MIE_APP_ROOT."""
    fake_exe = tmp_path / "portable" / "MIE_Launcher.exe"
    fake_exe.parent.mkdir(parents=True, exist_ok=True)
    fake_exe.write_bytes(b"stub")

    resolved_frozen = resolve_stub_app_root(fake_exe, frozen=True)
    assert resolved_frozen == fake_exe.parent.resolve()

    resolved_src = resolve_stub_app_root(frozen=False)
    assert (resolved_src / "desktop" / "launcher_stub.py").is_file()

    # External tree validation
    missing_before = validate_external_tree(tmp_path / "empty_portable")
    assert missing_before == ["src/", "desktop/", "web/dist/"]

    app_root = fake_exe.parent
    for rel in ("src", "desktop", "web/dist"):
        (app_root / rel).mkdir(parents=True, exist_ok=True)
    assert validate_external_tree(app_root) == []

    # Runtime resolution priority: embed > .cache/.venv
    venv_pyw = app_root / ".cache" / ".venv" / "Scripts" / "pythonw.exe"
    venv_pyw.parent.mkdir(parents=True, exist_ok=True)
    venv_pyw.write_bytes(b"venv")
    assert resolve_python_runtime(app_root, prefer_console=False) == venv_pyw

    embed_pyw = app_root / "runtime" / "python-embed" / "pythonw.exe"
    embed_pyw.parent.mkdir(parents=True, exist_ok=True)
    embed_pyw.write_bytes(b"embed")
    assert resolve_python_runtime(app_root, prefer_console=False) == embed_pyw

    embed_py = app_root / "runtime" / "python-embed" / "python.exe"
    embed_py.write_bytes(b"embed-con")
    assert resolve_python_runtime(app_root, prefer_console=True) == embed_py

    env = build_launch_env(app_root, base_env={"PATH": "C:\\Windows"})
    assert env["MIE_APP_ROOT"] == str(app_root)
    assert env["PYTHONPATH"].startswith(f"{app_root}{';' if sys.platform == 'win32' else ':'}")


@pytest.mark.asyncio
async def test_reserved_05x_models_dir_schema_v4_and_ml_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `data/models/`, SQLite Schema V4 `model_registry` CRUD, and `/api/v1/ml/status`."""
    root = _isolate_app_env(monkeypatch, tmp_path)
    settings = get_settings()
    settings.ensure_data_dirs()
    assert settings.models_dir == root / "data" / "models"
    assert settings.models_dir.is_dir()

    mgr = SQLiteMetadataManager(db_path=settings.meta_db)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION
        assert LATEST_SCHEMA_VERSION == 19

        rec = await mgr.upsert_model_registry(
            model_id="mdl_600519_lgbm_h5",
            symbol="600519.SH",
            model_name="lightgbm_quant",
            model_version="0.5.0-alpha",
            horizon=5,
            timeframe="1d",
            artifact_path=str(settings.models_dir / "mdl_600519_lgbm_h5.pkl"),
            metrics_json={"rmse": 0.014, "ic": 0.12},
            status="ready",
        )
        assert rec["model_id"] == "mdl_600519_lgbm_h5"
        assert await mgr.count_model_registry() == 1

        listed = await mgr.list_model_registry(symbol="600519.SH", model_name="lightgbm_quant")
        assert len(listed) == 1
        assert listed[0]["metrics_json"] == {"rmse": 0.014, "ic": 0.12}
    finally:
        await mgr.close()

    # Verify HTTP /api/v1/ml/status returns expected contract & count
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/v1/ml/status")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "active"
        assert payload["version"] == APP_VERSION
        assert payload["models_dir"] == str(settings.models_dir)
        assert payload["registered_models"] == 1


def test_build_portable_release_dry_run_icon_and_purity(tmp_path: Path) -> None:
    """Validate verbatim SVG->ICO conversion, `--dry-run` plan, and portable purity validator."""
    svg_text, _src = resolve_favicon_svg_text(REPO_ROOT)
    assert "#C8F135" in svg_text and "#000000" in svg_text

    ico_out = tmp_path / "test_icon.ico"
    convert_svg_to_ico(svg_text, ico_out)
    assert ico_out.is_file() and ico_out.stat().st_size > 1000
    # ICONDIR header: reserved=0, type=1 (ICO), image_count >= 5
    _reserved, ico_type, frame_count = struct.unpack("<HHH", ico_out.read_bytes()[:6])
    assert ico_type == 1
    assert frame_count >= 5

    # Run dry_run build check (verifies dist/index.html & source layout cleanly)
    if (REPO_ROOT / "web" / "dist" / "index.html").is_file():
        plan = run_build(dry_run=True, output_dir=tmp_path / "dist_rel", repo_root=REPO_ROOT)
        assert plan.version == APP_VERSION
        assert ".venv" in plan.excluded_patterns
        assert "__pycache__" in plan.excluded_patterns

    # Purity validator rejects forbidden entries (parquet / weights / cache) & passes clean tree
    clean_stage = tmp_path / "stage"
    for rel in ("src/core", "desktop", "config", "web/dist", "data/models/custom", "logs"):
        (clean_stage / rel).mkdir(parents=True, exist_ok=True)
    (clean_stage / "src" / "core" / "version.py").write_text("x = 1", encoding="utf-8")
    (clean_stage / "data" / "models" / "custom" / "example_momentum_plugin.py.template").write_text(
        "# template\n", encoding="utf-8"
    )
    assert validate_portable_purity(clean_stage) == []

    (clean_stage / "data" / "models" / "leak.pkl").write_bytes(b"bad")
    assert any("data/models" in v.replace("\\", "/") for v in validate_portable_purity(clean_stage))
    (clean_stage / "data" / "models" / "leak.pkl").unlink()

    (clean_stage / "src" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (clean_stage / "src" / "__pycache__" / "mod.pyc").write_bytes(b"0")
    violations = validate_portable_purity(clean_stage)
    assert violations and any("__pycache__" in v for v in violations)


# ==========================================================================
# Merged from test_v0106_desktop_native.py
# ==========================================================================

def _base_geom() -> WindowGeometry:
    return WindowGeometry(
        width=1600,
        height=900,
        x=160,
        y=66,
        physical_width=1600,
        physical_height=900,
        aspect_ratio=round(16.0 / 9.0, 4),
        dpi_scale=1.0,
    )


def test_staged_splash_html_localized_and_inline_recovery() -> None:
    zh = build_splash_html("zh-CN")
    assert "#000000" in zh
    assert "#C8F135" in zh
    assert "正在唤醒本地引擎" in zh
    assert "stage-preflight" in zh
    assert "stage-engine" in zh
    assert "stage-database" in zh
    assert "btn-retry" in zh
    assert "btn-logs" in zh
    assert "btn-quit" in zh
    assert "retry_startup" in zh
    assert "open_logs_dir" in zh
    assert "fonts.googleapis.com" not in zh

    en = build_splash_html("en-US")
    assert "Waking local engine" in en
    assert "Retry Startup" in en

    tw = build_splash_html("zh-TW")
    assert "正在喚醒本機引擎" in tw


def test_preflight_emits_stage_callback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stages: list[str] = []
    monkeypatch.setattr("desktop.preflight.check_webview2_runtime", lambda: "130.0.0.1")
    run_preflight(
        app_root=tmp_path, require_webview2=True, notify_gui=False, on_stage=stages.append
    )
    assert stages == ["preflight"]


def test_window_state_persistence_bounds_and_multimonitor_clamp(tmp_path: Path) -> None:
    state_file = tmp_path / ".cache" / "runtime" / "window_state.json"

    # Missing file falls back cleanly
    default_st = load_window_state(state_file)
    assert default_st.close_to_tray is False
    assert default_st.resizable is True

    # Save & reload enforcing min bounds
    st = PersistedWindowState(
        x=200,
        y=100,
        width=500,  # below MIN_WINDOW_WIDTH
        height=300,  # below MIN_WINDOW_HEIGHT
        is_maximized=True,
        close_to_tray=True,
        resizable=False,
        size_preset="compact",
    )
    assert save_window_state(state_file, st) is True
    loaded = load_window_state(state_file)
    assert loaded.width == MIN_WINDOW_WIDTH
    assert loaded.height == MIN_WINDOW_HEIGHT
    assert loaded.is_maximized is True
    assert loaded.close_to_tray is True
    assert loaded.resizable is False
    assert loaded.size_preset == "compact"

    # Corrupt JSON falls back gracefully
    state_file.write_text("{not valid json", encoding="utf-8")
    assert load_window_state(state_file).size_preset == "standard"

    # Multi-monitor off-screen rescue
    offscreen = PersistedWindowState(x=9000, y=-500, width=1600, height=960, is_maximized=False)
    monitors = [(0, 0, 1920, 1040)]
    metrics = MonitorMetrics(1920, 1080, 0, 0, 1920, 1040, 1.0)
    geom, start_max = resolve_startup_geometry(offscreen, _base_geom(), monitors, metrics)
    assert start_max is False
    assert 0 <= geom.x <= 1920 - geom.width
    assert 0 <= geom.y <= 1040 - geom.height

    # Preset rects stay within work area
    preset_rect = compute_preset_rect_physical("large", metrics)
    assert preset_rect is not None
    assert preset_rect[2] == 1920
    assert preset_rect[3] == 1040


def test_js_api_v0106_extensions_and_tray_close_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    from config.settings import get_settings

    get_settings.cache_clear()
    server = EmbeddedBackendServer(host="127.0.0.1", port=find_free_port("127.0.0.1"))
    state_path = tmp_path / "cache" / "runtime" / "window_state.json"

    events: list[str] = []

    class _FakeTray:
        available = True
        is_running = False

        def start(self, timeout_seconds: float = 1.0) -> bool:  # noqa: ARG002
            self.is_running = True
            events.append("tray_start")
            return True

        def stop(self) -> None:
            self.is_running = False
            events.append("tray_stop")

        def notify(self, title: str, message: str, symbol: str | None = None) -> dict[str, Any]:
            events.append(f"notify:{symbol}:{title}:{message}")
            return {"ok": True, "sent": True, "reason": "coalesced_balloon"}

    class _FakeWin:
        def hide(self) -> None:
            events.append("win_hide")

        def show(self) -> None:
            events.append("win_show")

        def restore(self) -> None:
            events.append("win_restore")

        def move(self, _x: int, _y: int) -> None:
            events.append("win_move")

        def resize(self, w: int, h: int) -> None:
            events.append(f"win_resize:{w}x{h}")

        def destroy(self) -> None:
            events.append("win_destroy")

    retry_calls: list[bool] = []
    api = JsApi(
        server=server,
        default_geometry=_base_geom(),
        on_shutdown=lambda: events.append("shutdown"),
        window_state_path=state_path,
        tray=_FakeTray(),  # type: ignore[arg-type]
        on_retry_startup=lambda: (retry_calls.append(True), True)[1],
    )
    api.attach_window(_FakeWin())

    try:
        ctx = api.get_desktop_context()
        assert ctx["tray_available"] is True
        assert ctx["close_to_tray"] is False
        assert ctx["resizable"] is True
        assert Path(ctx["data_dir"]) == (tmp_path / "data").resolve()

        # Open data dir
        opened: list[str] = []
        if hasattr(os, "startfile"):
            monkeypatch.setattr(os, "startfile", lambda p: opened.append(str(p)))
        data_res = api.open_data_dir()
        assert data_res["ok"] is True
        assert Path(data_res["path"]).is_dir()
        if sys.platform == "win32":
            assert opened == [data_res["path"]]

        # Retry startup hook
        assert api.retry_startup() == {"ok": True}
        assert retry_calls == [True]

        # Preset resize persists state
        preset_res = api.apply_window_preset("compact")
        assert preset_res["ok"] is True
        assert preset_res["preset"] == "compact"
        assert state_path.is_file()
        assert json.loads(state_path.read_text(encoding="utf-8"))["size_preset"] == "compact"

        # Enable close_to_tray -> soft close hides to tray instead of shutting down
        pref_res = api.update_desktop_preferences({"close_to_tray": True, "resizable": True})
        assert pref_res["close_to_tray"] is True
        soft_close = api.close_window(force=False)
        assert soft_close == {"ok": True, "action": "minimized_to_tray"}
        assert "tray_start" in events
        assert "shutdown" not in events

        # Restore from tray
        api.restore_from_tray()
        assert "win_show" in events

        # Force exit tears down tray, backend, and destroys window
        api.close_window(force=True)
        assert api._shutdown_thread is not None
        api._shutdown_thread.join(timeout=5.0)
        assert "tray_stop" in events
        assert "shutdown" in events
        assert "win_destroy" in events
    finally:
        get_settings.cache_clear()


def test_notification_coalescer_batches_and_avoids_powershell() -> None:
    emitted: list[tuple[str, str]] = []
    coalescer = NotificationCoalescer(
        lambda title, body: (emitted.append((title, body)), True)[1],
        debounce_seconds=0.12,
        max_batch=10,
    )
    try:
        coalescer.enqueue("突破 MA20", "收盘价 185.20", symbol="AAPL.US")
        coalescer.enqueue("RSI 超买", "RSI14 = 74.1", symbol="NVDA.US")
        coalescer.enqueue("金叉", "MACD 翻红", symbol="MSFT.US")
        coalescer.enqueue("放量", "成交量 2.3x", symbol="TSLA.US")
        time.sleep(0.25)
        assert len(emitted) == 1
        title, body = emitted[0]
        assert "4 条提醒" in title
        assert "AAPL.US" in body
        assert "…另 1 条" in body
    finally:
        coalescer.stop()

    single_title, single_body = format_coalesced_notification(
        [QueuedNotification(title="止盈触发", message="现价高于目标价", symbol="600519.SH")]
    )
    assert single_title.startswith("[600519.SH]")
    assert "止盈触发" in single_title
    assert "现价高于目标价" in single_body

    # Under pytest, notification bridge never spawns powershell.exe
    res = send_desktop_notification("Test", "Hello", symbol="SPX.US")
    assert res["sent"] is False
    assert res["reason"] == "suppressed_in_test_or_headless"


@pytest.mark.asyncio
async def test_market_sse_cancellation_leaks_zero_pending_hub_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling `/api/v1/market/stream` cancels & awaits mkt_hub_get / alert_hub_get."""
    import asyncio
    import gc

    from alerts.engine import get_alert_event_hub
    from api.market_stream_hub import MarketStreamHub
    from api.v1 import market_watchlist as mw

    hub = MarketStreamHub()
    alert_hub = get_alert_event_hub()
    monkeypatch.setattr(mw, "get_market_stream_hub", lambda: hub)

    async def _noop_storage() -> Any:
        return object()

    async def _noop_quotes(_st: Any, _syms: list[str]) -> list[dict[str, Any]]:
        return []

    async def _noop_indices() -> dict[str, Any]:
        return {"items": []}

    monkeypatch.setattr(mw, "_facade_storage", _noop_storage)
    monkeypatch.setattr(mw, "_collect_quote_snapshots", _noop_quotes)
    monkeypatch.setattr(mw, "get_global_indices_summary", _noop_indices)

    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    resp = await mw.stream_market_updates(
        request=_FakeRequest(),  # type: ignore[arg-type]
        symbols="000001.SH",
        include_indices=False,
        include_alerts=True,
        interval_ms=5000,
        max_events=None,
    )
    gen = resp.body_iterator

    async def _consume() -> None:
        async for _chunk in gen:
            await asyncio.sleep(0)

    consumer = asyncio.create_task(_consume())
    await asyncio.sleep(0.15)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer

    await gen.aclose()
    gc.collect()
    leaked = [
        t.get_name()
        for t in asyncio.all_tasks()
        if t.get_name() in ("mkt_hub_get", "alert_hub_get") and not t.done()
    ]
    assert leaked == []
    assert hub.subscriber_count == 0
    _ = alert_hub
    await hub.shutdown()


# ==========================================================================
# Merged from test_governance_and_manifest_0910.py
# ==========================================================================

def test_max_cpu_percent_scales_workers_and_throttle() -> None:
    low_cfg = Settings(env="test", max_worker_threads=8, max_cpu_percent=25.0)
    high_cfg = Settings(env="test", max_worker_threads=8, max_cpu_percent=100.0)
    assert resolve_compute_worker_count(low_cfg) < resolve_compute_worker_count(high_cfg)
    assert compute_cpu_throttle_sleep_seconds(low_cfg) > compute_cpu_throttle_sleep_seconds(
        high_cfg
    )
    assert compute_cpu_throttle_sleep_seconds(high_cfg) == 0.0


def test_async_raw_archive_queue_writes_and_flushes(tmp_path: Path) -> None:
    q = AsyncRawArchiveQueue(max_size=16)
    target = tmp_path / "raw" / "sample.json.gz"
    assert q.enqueue(target, '{"hello": "world"}') is True
    assert q.flush(timeout_seconds=5.0) is True
    assert target.is_file()
    assert q.written_count == 1


def test_intraday_session_batch_coalesces_writes(tmp_path: Path) -> None:
    mgr = ParquetStorageManager(
        staging_dir=tmp_path / "staging",
        production_dir=tmp_path / "production",
        quarantine_dir=tmp_path / "quarantine",
        parquet_dir=tmp_path / "parquet",
    )
    base = datetime(2026, 12, 17, 1, 30, tzinfo=UTC)
    bars_a = [
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.M5,
            adj_type=AdjustType.NONE,
            ts=base + timedelta(minutes=5 * i),
            open=1500.0 + i,
            high=1505.0 + i,
            low=1498.0 + i,
            close=1502.0 + i,
            volume=1000.0,
            amount=1500000.0,
            source_id="test",
            data_origin=DataOrigin.SYNTHETIC_TEST,
        )
        for i in range(3)
    ]
    bars_b = [
        MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.M5,
            adj_type=AdjustType.NONE,
            ts=base + timedelta(minutes=5 * (i + 3)),
            open=1503.0 + i,
            high=1508.0 + i,
            low=1500.0 + i,
            close=1506.0 + i,
            volume=1200.0,
            amount=1800000.0,
            source_id="test",
            data_origin=DataOrigin.SYNTHETIC_TEST,
        )
        for i in range(2)
    ]
    assert mgr.enqueue_intraday_batch("600519.SH", Timeframe.M5, "2026-12-17", bars_a) == 3
    assert mgr.enqueue_intraday_batch("600519.SH", Timeframe.M5, "2026-12-17", bars_b) == 5
    # Both batches coalesce into a SINGLE atomic partition write
    assert mgr.flush_intraday_batches() == 1
    out_path = mgr.intraday_partition_path("600519.SH", Timeframe.M5, "2026-12-17")
    assert out_path.is_file()


def test_disk_quota_hard_limit_triggers_cleanup_and_raises_507(tmp_path: Path) -> None:
    mgr = ParquetStorageManager(
        staging_dir=tmp_path / "staging",
        production_dir=tmp_path / "production",
        quarantine_dir=tmp_path / "quarantine",
        parquet_dir=tmp_path / "parquet",
    )
    called = {"count": 0}

    def _cleanup() -> int:
        called["count"] += 1
        return 0  # Unable to reclaim enough bytes

    with pytest.raises(DiskQuotaExceededError) as exc_info:
        mgr.check_disk_quota_or_raise(
            quota_gb=1.0,
            hard_pct=95.0,
            used_bytes_override=int(0.98 * (1024**3)),
            emergency_cleanup=_cleanup,
        )
    assert called["count"] == 1
    assert exc_info.value.used_pct >= 95.0


def test_model_manifest_includes_reproducibility_metadata() -> None:
    deps = collect_dependency_versions()
    assert "python" in deps
    assert "polars" in deps
    assert "numpy" in deps
    manifest = ModelManifest(
        model_id="mdl_test_0910",
        model_name="lightgbm_quant_model",
        model_version="0.9.10",
        horizon=5,
        feature_schema_hash="abcdef1234567890",
        config_fingerprint="1234567890abcdef",
        serialization_format="lgbm_text_v1",
        residual_std=0.02,
        random_seed=42,
        benchmark_adj_type="qfq",
        created_at=datetime.now(UTC).isoformat(),
        files={
            "model.txt": ArtifactFileRecord(sha256="a" * 64, size_bytes=128),
        },
    )
    assert manifest.app_version == "0.9.10"
    assert manifest.random_seed == 42
    assert manifest.benchmark_adj_type == "qfq"
    assert "python" in manifest.dependencies


# ==========================================================================
# Merged from test_release_matrix_068.py
# ==========================================================================

def _make_daily_series(
    symbol: str, *, count: int = 160, base_price: float = 100.0, seed: int = 1
) -> list[MarketBar]:
    rng = np.random.default_rng(seed)
    start = datetime(2024, 1, 2, tzinfo=UTC)
    bars: list[MarketBar] = []
    price = base_price
    for i in range(count):
        ts = start + timedelta(days=i)
        ret = 0.001 + 0.006 * np.sin(i * 0.21) + float(rng.normal(0.0, 0.005))
        o = round(price * (1.0 + 0.001 * np.cos(i)), 4)
        c = round(max(1.5, price * (1.0 + ret)), 4)
        h = round(max(o, c) * 1.015, 4)
        lo = round(min(o, c) * 0.985, 4)
        v = round(800_000.0 + (i % 13) * 55_000.0, 2)
        bars.append(
            MarketBar(
                symbol=symbol,
                ts=ts,
                timeframe=Timeframe.D1,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=v,
                amount=round(v * c, 2),
                source_id="test_matrix",
            )
        )
        price = c
    return bars


def _make_intraday_series(
    symbol: str, *, days_ago: int = 1, bars_count: int = 24, base_price: float = 100.0
) -> list[MarketBar]:
    base_dt = (datetime.now(UTC) - timedelta(days=days_ago)).replace(
        hour=9, minute=35, second=0, microsecond=0
    )
    out: list[MarketBar] = []
    price = base_price
    for idx in range(bars_count):
        ts = base_dt + timedelta(minutes=5 * idx)
        c = round(price * (1.0 + 0.0015 * np.sin(idx * 0.4)), 4)
        out.append(
            MarketBar(
                symbol=symbol,
                ts=ts,
                timeframe=Timeframe.M5,
                open=price,
                high=round(max(price, c) * 1.004, 4),
                low=round(min(price, c) * 0.996, 4),
                close=c,
                volume=50_000.0 + idx * 1_000.0,
                amount=round((50_000.0 + idx * 1_000.0) * c, 2),
                source_id="test_intraday",
            )
        )
        price = c
    return out


def test_six_markets_intraday_ensemble_plugin_and_concurrency_stress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    get_settings.cache_clear()
    reset_training_manager()

    import api.v1.market as market_api
    import api.v1.prediction as prediction_api

    market_api._storage_engine = None
    market_api._bars_cache.clear()
    prediction_api._registries.clear()
    prediction_api._eval_services.clear()
    prediction_api._execution_manager = None

    regional_tickers = [
        ("600519.SH", "CN", 1500.0, 11),
        ("000001.SH", "CN", 3200.0, 12),
        ("0700.HK", "HK", 410.0, 13),
        ("NVDA.US", "US", 135.0, 14),
        ("SPX.US", "US", 5900.0, 15),
        ("2330.TW", "TW", 1050.0, 16),
        ("7203.JP", "JP", 2700.0, 17),
        ("005930.KS", "KR", 56000.0, 18),
    ]

    async def _seed_all() -> None:
        eng = CompositeStorageEngine(data_root=data_root)
        await eng.initialise()
        try:
            for sym, _, px, sd in regional_tickers:
                await eng.write_bars(_make_daily_series(sym, count=160, base_price=px, seed=sd))
                if not sym.startswith(("000001.SH", "SPX.US")):
                    await eng.write_bars(_make_intraday_series(sym, days_ago=1, base_price=px))
            # Seed expired 5m slice (60 days old) for hot-zone pruning verification
            await eng.write_bars(
                _make_intraday_series("600519.SH", days_ago=60, bars_count=8, base_price=1450.0)
            )
        finally:
            await eng.close()

    asyncio.run(_seed_all())

    try:
        from api.app import create_app

        app = create_app()
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            # 1. All 6 global markets must be live_supported=True + accurate counts
            prof_res = client.get("/api/v1/market/profiles")
            assert prof_res.status_code == 200
            profiles = {p["region"]: p for p in prof_res.json()["profiles"]}
            assert set(profiles.keys()) == {"CN", "HK", "US", "TW", "JP", "KR"}
            assert all(p["live_supported"] is True for p in profiles.values())

            cnt_res = client.get("/api/v1/market/securities/counts")
            assert cnt_res.status_code == 200
            assert cnt_res.json()["total"] >= 8

            # 2. Verify intraday isolation from cold/ & HTTP 422 batch intraday guard
            intraday_files = list((data_root / "parquet" / "intraday").rglob("*.parquet"))
            assert len(intraday_files) >= 6
            cold_dir = data_root / "parquet" / "cold"
            if cold_dir.exists():
                for p in cold_dir.rglob("*.parquet"):
                    assert "intraday" not in p.name.lower()

            batch_guard = client.post(
                "/api/v1/acquisition/tasks",
                json={
                    "symbols": ["600519.SH", "NVDA.US"],
                    "scope": "symbols",
                    "timeframe": "5m",
                    "date_mode": "incremental",
                },
            )
            assert batch_guard.status_code == 422

            prune_res = client.post("/api/v1/system/storage/intraday/prune")
            assert prune_res.status_code == 200
            assert prune_res.json()["status"] in ("completed", "ok")

            # Verify 5m bars query + stats endpoint cleanly across regions
            for sym in ("600519.SH", "0700.HK", "NVDA.US", "2330.TW", "7203.JP", "005930.KS"):
                r_5m = client.get(f"/api/v1/market/bars?symbol={sym}&timeframe=5m&limit=50")
                assert r_5m.status_code == 200
                assert len(r_5m.json()) >= 10

            # 3. Enable example_momentum_plugin.py -> AST audit -> Multi-market Arena + Ensemble
            scan0 = client.post("/api/v1/ml/plugins/scan").json()
            tpl_path = Path(scan0["template_file"])
            active_py = tpl_path.parent / "example_momentum_plugin.py"
            active_py.write_text(tpl_path.read_text(encoding="utf-8"), encoding="utf-8")

            scan1 = client.post("/api/v1/ml/plugins/scan").json()
            assert scan1["verified_count"] >= 1
            trust_cn = client.post("/api/v1/ml/plugins/example_momentum_plugin/trust")
            assert trust_cn.status_code == 200
            assert trust_cn.json()["trust_status"] == "trusted"

            arena_cn = client.post(
                "/api/v1/ml/arena/run",
                json={
                    "symbol": "600519.SH",
                    "horizon": 5,
                    "families": [
                        "lightgbm",
                        "xgboost",
                        "ridge",
                        "elasticnet_vol",
                        "ets_arima",
                        "custom:example_momentum_plugin",
                        "ensemble_quant_model",
                    ],
                    "set_champion_default": True,
                },
            )
            assert arena_cn.status_code == 202
            tid_cn = arena_cn.json()["task_id"]

            # Queue second single training task and test cooperative cancel under load
            trn_cancel = client.post(
                "/api/v1/ml/train",
                json={"symbol": "NVDA.US", "horizons": [5], "model_family": "ridge"},
            )
            assert trn_cancel.status_code == 202
            cancel_resp = client.post(
                f"/api/v1/ml/tasks/{trn_cancel.json()['task_id']}/cancel"
            )
            assert cancel_resp.status_code == 200

            # Fire concurrent HTTP reads while Arena computes (verify zero SQLite locked errors)
            read_urls = [
                "/api/v1/system/storage/stats",
                "/api/v1/ml/tasks",
                "/api/v1/ml/models",
                "/api/v1/market/bars?symbol=600519.SH&timeframe=1d&limit=30",
                "/api/v1/market/bars?symbol=NVDA.US&timeframe=1d&limit=30",
                "/api/v1/market/profiles",
            ]
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs = [pool.submit(client.get, url) for url in read_urls * 2]
                for fut in futs:
                    assert fut.result().status_code == 200

            deadline = time.monotonic() + 60.0
            snap = None
            while time.monotonic() < deadline:
                snap = client.get(f"/api/v1/ml/tasks/{tid_cn}").json()
                if snap["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)
            assert snap is not None and snap["status"] == "completed", snap

            lb = client.get("/api/v1/ml/arena/leaderboard?symbol=600519.SH&horizon=5").json()
            assert lb["identical_oos_verified"] is True
            assert len(lb["leaderboard"]) == 7

            ens_row = next(
                r for r in lb["leaderboard"] if r["model_family"] == "ensemble_quant_model"
            )
            assert abs(sum(w["weight"] for w in ens_row["member_weights"]) - 1.0) < 1e-5

            exp_json = client.get("/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=json")
            assert exp_json.status_code == 200
            assert json.loads(exp_json.text)["arena_id"] == lb["arena_id"]

            exp_md = client.get(
                "/api/v1/ml/arena/export?symbol=600519.SH&horizon=5&format=markdown"
            )
            assert exp_md.status_code == 200
            assert "Dynamic Ensemble Composition" in exp_md.text

            fc = client.get(
                f"/api/v1/prediction/forecast?symbol=600519.SH"
                f"&horizon=5&model_id={ens_row['model_id']}"
            )
            assert fc.status_code == 200
            assert len(fc.json()["ensemble_weights"]) >= 1
    finally:
        reset_training_manager()
        market_api._storage_engine = None
        market_api._bars_cache.clear()
        prediction_api._registries.clear()
        prediction_api._eval_services.clear()
        prediction_api._execution_manager = None
        get_settings.cache_clear()


# ==========================================================================
# Merged from test_security_privacy_audit_077.py
# ==========================================================================

CANARY_FINNHUB = "fh-canary-key-987654"
CANARY_ALPHAVANTAGE = "av-canary-key-112233"
CANARY_MARKETAUX = "mx-canary-key-445566"
CANARY_LLM_PRIMARY = "sk-primary-canary-778899"
CANARY_LLM_FALLBACK = "sk-fallback-canary-665544"
CANARY_CASH = "884321.95"
CANARY_TRADE_NOTE = "PRIVATE_CANARY_HOLDING_NOTE_999"

ALL_CANARIES = (
    CANARY_FINNHUB,
    CANARY_ALPHAVANTAGE,
    CANARY_MARKETAUX,
    CANARY_LLM_PRIMARY,
    CANARY_LLM_FALLBACK,
    CANARY_CASH,
    CANARY_TRADE_NOTE,
)


def _setup_isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "audit_app"
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(root / ".cache"))
    monkeypatch.setenv("MIE_RATE_LIMIT_WRITE_MAX", "100")
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()
    clear_registered_secrets()
    get_log_buffer().clear()
    market_api._storage_engine = None
    return root


def _seed_bars(symbol: str, *, count: int = 120) -> list[MarketBar]:
    now = datetime.now(UTC)
    bars: list[MarketBar] = []
    for i in range(count):
        dt = now - timedelta(days=count - i)
        px = round(1400.0 + i * 2.0, 4)
        bars.append(
            MarketBar(
                symbol=symbol,
                timeframe=Timeframe.D1,
                adj_type=AdjustType.NONE,
                ts=dt,
                open=px * 0.995,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=1_100_000.0,
                amount=1_100_000.0 * px,
                source_id="audit_seed",
                data_origin=DataOrigin.REAL_PROVIDER,
                checksum=f"audit-{symbol}-{i}",
            )
        )
    return bars


def _assert_zero_canaries(blob: str, *, context: str) -> None:
    for secret in ALL_CANARIES:
        assert secret not in blob, f"Canary '{secret}' leaked inside {context}!"


def test_canary_zero_leakage_across_logs_exports_and_endpoints(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = _setup_isolated_env(monkeypatch, tmp_path)
    cfg = get_settings()
    cfg.ensure_data_dirs()

    async def _seed() -> None:
        storage = await market_api.get_storage()
        assert isinstance(storage, CompositeStorageEngine)
        try:
            await storage.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SSE",
                        industry="Food & Beverage",
                    )
                ]
            )
            await storage.write_bars(_seed_bars("600519.SH"), overwrite_existing=True)
            raw_u = "https://finnhub.io/api/v1/news?id=077audit"
            await storage.sqlite.upsert_news_items(
                [
                    {
                        "news_id": "nw_audit_077",
                        "url_hash": hashlib.sha256(raw_u.encode("utf-8")).hexdigest(),
                        "title": "贵州茅台审计测试关联资讯",
                        "summary": "权威披露信息。",
                        "source_name": "Finnhub",
                        "source_tier": "tier1_wire",
                        "category": "finance",
                        "published_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "related_symbols": ["600519.SH"],
                        "raw_url": raw_u,
                        "provider_id": "finnhub",
                        "language": "zh-CN",
                    }
                ]
            )
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed())
    configure_logging(level="DEBUG", log_dir=root / "logs")

    try:
        app = create_app()
        with TestClient(app) as client:
            # 1. Write 3 News API keys (finnhub, alphavantage, marketaux)
            for pid, key in (
                ("finnhub", CANARY_FINNHUB),
                ("alphavantage", CANARY_ALPHAVANTAGE),
                ("marketaux", CANARY_MARKETAUX),
            ):
                r = client.put(
                    f"/api/v1/news/providers/{pid}",
                    json={"enabled": True, "api_key": key},
                )
                assert r.status_code == 200
                _assert_zero_canaries(r.text, context=f"PUT /news/providers/{pid}")

            # 2. Write Primary + Fallback LLM keys
            r_llm = client.put(
                "/api/v1/llm/config",
                json={
                    "provider_preset": "openai",
                    "base_url": "https://primary.canary.local/v1",
                    "model_name": "gpt-canary",
                    "api_key": CANARY_LLM_PRIMARY,
                    "enabled": True,
                    "fallback_enabled": True,
                    "fallback_provider_preset": "deepseek",
                    "fallback_base_url": "https://api.deepseek.com/v1",
                    "fallback_model_name": "deepseek-chat",
                    "fallback_api_key": CANARY_LLM_FALLBACK,
                    "primary_failover_timeout_seconds": 5.0,
                },
            )
            assert r_llm.status_code == 200
            _assert_zero_canaries(r_llm.text, context="PUT /llm/config")

            # 3. Mock network requests: trigger URLs containing keys + timeout primary -> fallback
            async def _fake_get(
                self_client: httpx.AsyncClient, url: str, **kwargs: Any
            ) -> httpx.Response:
                del self_client, kwargs
                if "finnhub.io" in url:
                    return httpx.Response(
                        status_code=200,
                        json=[
                            {
                                "id": 7701,
                                "headline": "Finnhub canary live headline",
                                "summary": "Test summary",
                                "url": "https://finnhub.io/news/7701",
                                "datetime": int(datetime.now(UTC).timestamp()),
                                "related": "600519.SH",
                            }
                        ],
                        request=httpx.Request("GET", f"{url}?token={CANARY_FINNHUB}"),
                    )
                if "alphavantage.co" in url:
                    return httpx.Response(
                        status_code=200,
                        json={"feed": []},
                        request=httpx.Request("GET", f"{url}?apikey={CANARY_ALPHAVANTAGE}"),
                    )
                return httpx.Response(
                    status_code=200,
                    json={"data": []},
                    request=httpx.Request("GET", f"{url}?api_token={CANARY_MARKETAUX}"),
                )

            async def _fake_post(
                self_client: httpx.AsyncClient, url: str, **kwargs: Any
            ) -> httpx.Response:
                del self_client
                raw_body = json.dumps(
                    kwargs.get("json") or kwargs.get("content") or {}, ensure_ascii=False
                )
                if "primary.canary.local" in url:
                    # Simulate upstream error with canary secret embedded in exception message!
                    raise httpx.ConnectError(
                        f"Failed connecting with Bearer {CANARY_LLM_PRIMARY} to {url}",
                        request=httpx.Request("POST", url),
                    )
                if "_LLMHealthBrief" in raw_body or "position_diagnosis" in raw_body:
                    payload: dict[str, Any] = {
                        "headline": "审计持仓结构稳健，请继续保持风险边界。",
                        "health_level": "healthy",
                        "position_diagnosis": "资金使用比例低，现金安全垫充足。",
                        "holding_cards": [
                            {"symbol": "600519.SH", "takeaway": "趋势平稳", "risk_flags": []}
                        ],
                        "risk_highlights": [],
                    }
                else:
                    payload = {
                        "credibility_score": 82,
                        "credibility_grade": "high",
                        "credibility_rationale": "Audited",
                        "importance_level": "P1",
                        "event_type": "公告",
                        "sentiment": "neutral",
                        "core_logic": "测试核验",
                        "risk_warnings": [],
                        "affected_symbols": ["600519.SH"],
                        "affected_sectors": ["Food & Beverage"],
                        "reaction_regime": "pending_market",
                        "reaction_summary": "测试对比",
                    }
                raw_json = json.dumps(payload, ensure_ascii=False)
                return httpx.Response(
                    status_code=200,
                    json={
                        "choices": [{"message": {"content": raw_json}}],
                        "usage": {"total_tokens": 99},
                    },
                    request=httpx.Request("POST", url),
                )

            monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)
            monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)

            # Test news providers + LLM connection (triggers primary fail + fallback)
            for pid in ("finnhub", "alphavantage", "marketaux"):
                client.post(f"/api/v1/news/providers/{pid}/test")
            assert (
                client.post("/api/v1/llm/test-connection", json={"slot": "primary"}).status_code
                == 200
            )
            assert (
                client.post("/api/v1/llm/test-connection", json={"slot": "fallback"}).status_code
                == 200
            )

            # Analyze news (triggers failover logging with scrubbed exception text)
            ana_resp = client.post("/api/v1/news/nw_audit_077/analyze", json={"force": True})
            assert ana_resp.status_code == 200
            _assert_zero_canaries(ana_resp.text, context="POST /news/{id}/analyze")

            # 4. Private Portfolio Account + Trade + Summary
            acc = client.post(
                "/api/v1/portfolio/accounts",
                json={
                    "name": "Canary Vault",
                    "base_currency": "CNY",
                    "initial_cash": CANARY_CASH,
                    "notes": CANARY_TRADE_NOTE,
                },
            )
            assert acc.status_code == 200
            aid = acc.json()["account_id"]

            tr = client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "BUY",
                    "symbol": "600519.SH",
                    "price": "1500",
                    "quantity": "10",
                    "fee": "5",
                    "trade_date": "2026-12-01",
                    "notes": CANARY_TRADE_NOTE,
                },
            )
            assert tr.status_code == 200
            assert client.get(f"/api/v1/portfolio/summary?account_id={aid}").status_code == 200
            hb = client.post(
                "/api/v1/portfolio/health-brief",
                json={"account_id": aid, "language": "zh-CN"},
            )
            assert hb.status_code == 200
            _assert_zero_canaries(hb.text, context="POST /portfolio/health-brief")

            # Emit intentional warning with all 5 API keys to test dynamic secret scrubber
            audit_logger = logging.getLogger("api.audit_probe")
            audit_logger.warning(
                "Probe keys=%s,%s,%s,%s,%s",
                CANARY_FINNHUB,
                CANARY_ALPHAVANTAGE,
                CANARY_MARKETAUX,
                CANARY_LLM_PRIMARY,
                CANARY_LLM_FALLBACK,
            )

            # 5. Check read-only endpoints return ONLY masked secrets (never plaintext)
            for ep in ("/api/v1/news/config", "/api/v1/news/providers", "/api/v1/llm/config"):
                res_ro = client.get(ep)
                assert res_ro.status_code == 200
                _assert_zero_canaries(res_ro.text, context=f"GET {ep}")
            llm_ro = client.get("/api/v1/llm/config").json()
            assert "***" in str(llm_ro.get("masked_key") or "")
            assert "***" in str(llm_ro.get("fallback_masked_key") or "")

            # 6. Check in-memory ring buffer GET /api/v1/system/logs
            logs_res = client.get("/api/v1/system/logs?limit=500")
            assert logs_res.status_code == 200
            _assert_zero_canaries(logs_res.text, context="GET /api/v1/system/logs")

            # 7. Check diagnostic export .zip and .txt
            exp_zip = client.post(
                "/api/v1/system/logs/export", json={"format": "zip", "limit": 500}
            )
            assert exp_zip.status_code == 200
            with zipfile.ZipFile(io.BytesIO(exp_zip.content), "r") as zf:
                names = zf.namelist()
                for n in names:
                    assert not n.startswith("data/config/")
                    assert "portfolio" not in n.lower()
                    content = zf.read(n).decode("utf-8", errors="replace")
                    _assert_zero_canaries(content, context=f"export zip member {n}")
                    assert "portfolio_accounts" not in content
                    assert "portfolio_trades" not in content

            exp_txt = client.post(
                "/api/v1/system/logs/export", json={"format": "txt", "limit": 500}
            )
            assert exp_txt.status_code == 200
            _assert_zero_canaries(exp_txt.text, context="export txt")

            # 8. Confirm security boundaries (local LLM & web search engines stay 422 blocked)
            bad_local = client.put(
                "/api/v1/llm/config",
                json={"provider_type": "local", "provider_preset": "custom", "enabled": True},
            )
            assert bad_local.status_code == 422

            for forbidden_search in ("google", "bing", "baidu", "serpapi", "tavily"):
                bad_news = client.put(
                    f"/api/v1/news/providers/{forbidden_search}",
                    json={"enabled": True, "api_key": "k-blocked"},
                )
                assert bad_news.status_code == 422

        # 9. Flush & verify rotating disk log files logs/mie_*.log have 0 canary occurrences
        shutdown_logging()
        log_files = list((root / "logs").glob("mie_*.log"))
        assert log_files, "Expected rotating disk log file under logs/mie_*.log"
        for lf in log_files:
            _assert_zero_canaries(lf.read_text(encoding="utf-8", errors="replace"), context=lf.name)
    finally:
        shutdown_logging()


def test_complete_offline_and_zero_api_key_graceful_degradation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_isolated_env(monkeypatch, tmp_path)

    async def _seed_offline_market() -> None:
        storage = await market_api.get_storage()
        try:
            await storage.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market="CN_A",
                        asset_type="stock",
                        listing_status="listed",
                        currency="CNY",
                        region="CN",
                        exchange="SSE",
                        industry="Food & Beverage",
                    )
                ]
            )
            await storage.write_bars(_seed_bars("600519.SH", count=120), overwrite_existing=True)
        finally:
            await storage.close()
            market_api._storage_engine = None

    asyncio.run(_seed_offline_market())

    # Simulate total network outage on all external HTTP requests
    async def _always_offline(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise httpx.ConnectError("Simulated total offline environment")

    monkeypatch.setattr(httpx.AsyncClient, "get", _always_offline)
    monkeypatch.setattr(httpx.AsyncClient, "post", _always_offline)
    monkeypatch.setattr(httpx.AsyncClient, "request", _always_offline)

    app = create_app()
    with TestClient(app) as client:
        # 1. Core market bars & 0.6.x quantitative baseline prediction operate cleanly offline
        bars_res = client.get("/api/v1/market/bars?symbol=600519.SH&timeframe=1d")
        assert bars_res.status_code == 200
        assert len(bars_res.json().get("bars") or []) >= 95

        pred_res = client.get(
            "/api/v1/prediction/forecast?symbol=600519.SH&model_name=ridge_linear_baseline&horizon=5"
        )
        assert pred_res.status_code == 200
        assert "point_estimate" in pred_res.json()

        # 2. Private Portfolio account + BUY + DIVIDEND + summary + CSV/JSON work offline
        acc = client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Offline Vault", "base_currency": "CNY", "initial_cash": "50000"},
        )
        assert acc.status_code == 200
        aid = acc.json()["account_id"]

        assert (
            client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "BUY",
                    "symbol": "600519.SH",
                    "price": "1500",
                    "quantity": "15",
                    "fee": "5",
                    "trade_date": "2026-12-01",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/portfolio/trades",
                json={
                    "account_id": aid,
                    "trade_type": "DIVIDEND",
                    "symbol": "600519.SH",
                    "price": "300",
                    "quantity": "1",
                    "fee": "0",
                    "trade_date": "2026-12-02",
                },
            ).status_code
            == 200
        )
        summary = client.get(f"/api/v1/portfolio/summary?account_id={aid}")
        assert summary.status_code == 200
        s_json = summary.json()
        assert any(a["alert_type"] == "single_stock_concentration" for a in s_json["risk_alerts"])
        assert client.get("/api/v1/portfolio/export?format=csv").status_code == 200
        assert client.get("/api/v1/portfolio/export?format=json").status_code == 200

        # 3. Zero-key health brief & news brief gracefully triage to llm_invalid_api (never 500)
        brief_no_key = client.post("/api/v1/portfolio/health-brief", json={"account_id": aid})
        assert brief_no_key.status_code == 422
        assert brief_no_key.json().get("error_code") == "llm_invalid_api"

        # 4. Configured LLM when completely offline triages cleanly to llm_network_proxy_required
        assert (
            client.put(
                "/api/v1/llm/config",
                json={
                    "provider_preset": "openai",
                    "base_url": "https://api.openai.com/v1",
                    "model_name": "gpt-4o-mini",
                    "api_key": "sk-offline-test-key",
                    "enabled": True,
                },
            ).status_code
            == 200
        )
        brief_offline = client.post("/api/v1/portfolio/health-brief", json={"account_id": aid})
        assert brief_offline.status_code == 503
        assert brief_offline.json().get("error_code") == "llm_network_proxy_required"
