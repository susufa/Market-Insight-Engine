"""
tests/unit/test_desktop_window_045.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit and lifecycle tests for Market Insight Engine 0.4.5 desktop shell:
- Proportional 5:3 geometry scaling and DPI/work-area fitting across 1080p/2K/4K
- Single-instance mutex guard acquisition & release
- Embedded FastAPI backend startup, /health readiness, JsApi context bridge, and port release
"""

from __future__ import annotations

import os
import socket
import sys
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pytest

from desktop.bridge import JsApi
from desktop.display import (
    _GWL_STYLE,
    _SWP_FRAMECHANGED,
    _WS_MAXIMIZEBOX,
    _WS_MINIMIZEBOX,
    _WS_SYSMENU,
    _WS_THICKFRAME,
    MonitorMetrics,
    WindowGeometry,
    compute_frameless_window_style,
    compute_window_geometry,
    compute_workarea_geometry,
    strip_resizable_frame,
)
from desktop.launcher import build_splash_html
from desktop.server import EmbeddedBackendServer, find_free_port
from desktop.single_instance import SingleInstanceGuard


@pytest.mark.parametrize(
    ("screen_w", "screen_h", "work_h", "dpi", "exp_phys", "exp_logical"),
    [
        (1920, 1080, 1040, 1.0, (1600, 960), (1600, 960)),
        (2560, 1440, 1392, 1.0, (2133, 1280), (2133, 1280)),
        (3840, 2160, 2100, 1.0, (3200, 1920), (3200, 1920)),
        (3840, 2160, 2080, 2.0, (3200, 1920), (1600, 960)),
        (1920, 1080, 1030, 1.25, (1600, 960), (1280, 768)),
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
    """Verify 5:3 Apple-style window proportion across 1080p, 2K, 4K, and High-DPI monitors."""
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
    assert geom.aspect_ratio == pytest.approx(5.0 / 3.0, abs=0.01)
    assert geom.physical_width <= screen_w
    assert geom.physical_height <= work_h


def test_compute_window_geometry_clamps_tall_taskbar_preserving_aspect() -> None:
    """When monitor work height is unusually small, window shrinks proportionally keeping 5:3."""
    geom = compute_window_geometry(
        1920,
        1080,
        work_x=0,
        work_y=0,
        work_width=1920,
        work_height=900,
        dpi_scale=1.0,
    )
    assert geom.physical_height <= 900
    assert geom.physical_width <= 1920
    assert geom.physical_width == 1500
    assert geom.physical_height == 900
    assert geom.aspect_ratio == pytest.approx(5.0 / 3.0, abs=1e-3)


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


def test_js_api_close_window_hides_immediately_and_releases_server() -> None:
    """`close_window()` hides synchronously (0ms exit) then tears down backend & port async."""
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

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_splash_html_pure_black_and_self_contained() -> None:
    html = build_splash_html()
    assert "#000000" in html
    assert "#C8F135" in html
    assert "正在唤醒本地引擎" in html
    assert "fonts.googleapis.com" not in html
