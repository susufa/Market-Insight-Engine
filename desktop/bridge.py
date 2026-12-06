"""
desktop/bridge.py
~~~~~~~~~~~~~~~~~
PyWebView `JsApi` bridge exposing desktop window controls, runtime Bearer token injection,
deterministic clean exit, and native Explorer log-folder opening.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

from desktop.display import (
    WindowGeometry,
    compute_workarea_geometry,
    detect_primary_monitor_metrics,
    strip_resizable_frame,
)
from desktop.server import EmbeddedBackendServer

logger = logging.getLogger("desktop.bridge")


class JsApi:
    """Bridge exposed at `window.pywebview.api` inside the WebView2 desktop container."""

    def __init__(
        self,
        *,
        server: EmbeddedBackendServer,
        default_geometry: WindowGeometry,
        on_shutdown: Callable[[], None],
    ) -> None:
        self._server = server
        self._default_geometry = default_geometry
        self._on_shutdown = on_shutdown
        self._window: Any = None
        self._is_maximized = False
        self._state_lock = threading.RLock()
        self._closing = False
        self._shutdown_thread: threading.Thread | None = None

    def attach_window(self, window: Any) -> None:
        """Bind active pywebview Window handle after creation."""
        with self._state_lock:
            self._window = window

    def get_desktop_context(self) -> dict[str, Any]:
        """Return runtime session token, window state, dimensions, and logs directory."""
        with self._state_lock:
            return {
                "is_desktop": True,
                "api_token": self._server.api_token,
                "is_maximized": self._is_maximized,
                "window_size": {
                    "width": self._default_geometry.width,
                    "height": self._default_geometry.height,
                    "physical_width": self._default_geometry.physical_width,
                    "physical_height": self._default_geometry.physical_height,
                },
                "logs_dir": str(self._server.logs_dir),
            }

    def minimize_window(self) -> dict[str, Any]:
        """Minimize the desktop window cleanly."""
        with self._state_lock:
            win = self._window
        if win is not None:
            with contextlib.suppress(Exception):
                win.minimize()
        return {"ok": True}

    def toggle_maximize(self) -> dict[str, Any]:
        """
        Toggle smoothly between fixed proportional 5:3 default geometry and
        the primary monitor's taskbar-deducted work area.
        """
        with self._state_lock:
            win = self._window
            next_max = not self._is_maximized
            target: WindowGeometry
            if next_max:
                metrics = detect_primary_monitor_metrics()
                target = compute_workarea_geometry(metrics)
            else:
                target = self._default_geometry

            if win is not None:
                with contextlib.suppress(Exception):
                    win.move(target.x, target.y)
                    win.resize(target.width, target.height)
                    strip_resizable_frame(win)

            self._is_maximized = next_max
            return {
                "is_maximized": self._is_maximized,
                "width": target.width,
                "height": target.height,
            }

    def open_logs_dir(self) -> dict[str, Any]:
        """Open local `logs/` directory in Windows File Explorer (creates dir if absent)."""
        logs_dir = self._server.logs_dir
        logs_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(logs_dir))
        return {"ok": True, "path": str(logs_dir)}

    def close_window(self) -> dict[str, Any]:
        """
        Hide window immediately (0ms visual exit), then run deterministic backend
        teardown, WAL flush, port release, and window destruction asynchronously.
        """
        with self._state_lock:
            if self._closing:
                return {"ok": True}
            self._closing = True
            win = self._window

        if win is not None:
            with contextlib.suppress(Exception):
                win.hide()

        def _teardown_and_destroy() -> None:
            try:
                self._on_shutdown()
            finally:
                if win is not None:
                    with contextlib.suppress(Exception):
                        win.destroy()

        thread = threading.Thread(
            target=_teardown_and_destroy,
            name="mie-desktop-shutdown",
            daemon=False,
        )
        with self._state_lock:
            self._shutdown_thread = thread
        thread.start()
        return {"ok": True}
