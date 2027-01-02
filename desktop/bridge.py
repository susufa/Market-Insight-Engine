"""
desktop/bridge.py
~~~~~~~~~~~~~~~~~
PyWebView `JsApi` bridge exposing desktop window controls, runtime Bearer token injection,
window state persistence, system tray minimization, coalesced native notifications,
deterministic clean exit, and native Explorer log/data folder opening.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from desktop.display import (
    RESIZE_DIRECTIONS,
    WindowGeometry,
    _configure_user32_signatures,
    _extract_hwnd,
    begin_native_window_drag,
    clamp_rect_to_monitors,
    clamp_window_to_visible_monitors,
    compute_drag_restore_rect,
    compute_resized_rect,
    detect_monitor_metrics_for_hwnd,
    detect_primary_monitor_metrics,
    dispatch_window_ui_thread,
    ensure_frameless_taskbar_style,
    enum_monitor_work_rects,
    get_cursor_pos_physical,
    get_window_rect_physical,
    is_left_mouse_button_down,
    is_window_iconic,
    is_window_zoomed,
    resolve_root_hwnd,
    set_window_pos_physical,
    strip_resizable_frame,
)
from desktop.server import EmbeddedBackendServer
from desktop.tray import NotificationCoalescer, SystemTrayController
from desktop.window_state import (
    MIN_WINDOW_HEIGHT,
    MIN_WINDOW_WIDTH,
    PersistedWindowState,
    compute_preset_rect_physical,
    load_window_state,
    resolve_window_state_path,
    save_window_state,
)

logger = logging.getLogger("desktop.bridge")


class JsApi:
    """Bridge exposed at `window.pywebview.api` inside the WebView2 desktop container."""

    def __init__(
        self,
        *,
        server: EmbeddedBackendServer,
        default_geometry: WindowGeometry,
        on_shutdown: Callable[[], None],
        window_state_path: Path | None = None,
        initial_state: PersistedWindowState | None = None,
        tray: SystemTrayController | None = None,
        on_retry_startup: Callable[[], bool] | None = None,
    ) -> None:
        self._server = server
        self._default_geometry = default_geometry
        self._on_shutdown = on_shutdown
        self._on_retry_startup = on_retry_startup
        self._tray = tray
        self._window_state_path = window_state_path or resolve_window_state_path()
        self._persisted_state = (
            initial_state.normalized()
            if initial_state is not None
            else load_window_state(self._window_state_path)
        )
        self._window: Any = None
        # Track actual runtime maximize state separately from persisted startup preference (DSK-02).
        self._is_maximized = False
        self._restore_geometry: tuple[int, int, int, int] | None = (
            (
                self._persisted_state.x,
                self._persisted_state.y,
                self._persisted_state.width,
                self._persisted_state.height,
            )
            if (
                self._persisted_state.x is not None
                and self._persisted_state.y is not None
                and self._persisted_state.width is not None
                and self._persisted_state.height is not None
            )
            else None
        )
        self._state_lock = threading.RLock()
        self._closing = False
        self._shutdown_thread: threading.Thread | None = None
        self._resize_stop: threading.Event | None = None

    def attach_window(self, window: Any) -> None:
        """Bind active pywebview Window handle after creation."""
        with self._state_lock:
            self._window = window

    def attach_tray(self, tray: SystemTrayController | None) -> None:
        """Bind active `SystemTrayController` after window creation."""
        with self._state_lock:
            self._tray = tray

    @property
    def data_dir(self) -> Path:
        return self._server._settings.data_root.resolve()

    def _persist_locked(self) -> bool:
        """Save current window geometry & preferences atomically (caller holds `_state_lock`)."""
        if self._restore_geometry is not None:
            rx, ry, rw, rh = self._restore_geometry
            self._persisted_state.x = rx
            self._persisted_state.y = ry
            self._persisted_state.width = max(MIN_WINDOW_WIDTH, rw)
            self._persisted_state.height = max(MIN_WINDOW_HEIGHT, rh)
        self._persisted_state.is_maximized = self._is_maximized
        return save_window_state(self._window_state_path, self._persisted_state)

    def persist_window_state(self) -> bool:
        """Snapshot live window rect (if normal) and write `window_state.json` atomically."""
        with self._state_lock:
            hwnd = _extract_hwnd(self._window)
            if hwnd > 0 and not self._is_maximized:
                rect = get_window_rect_physical(hwnd)
                if (
                    rect is not None
                    and rect[0] > -16000
                    and rect[1] > -16000
                    and rect[2] >= 400
                    and rect[3] >= 300
                ):
                    self._restore_geometry = rect
            return self._persist_locked()

    def _is_trusted_origin(self) -> bool:
        """Verify active WebView URL belongs to our local embedded backend origin (DSK-08)."""
        win = self._window
        if win is None or not hasattr(win, "get_current_url"):
            return True
        try:
            cur_url = str(win.get_current_url() or "").strip()
        except Exception:
            return False
        if not cur_url:
            return True
        from urllib.parse import urlsplit

        parsed = urlsplit(cur_url)
        allowed_hosts = {self._server.host.lower(), "127.0.0.1", "localhost"}
        return (
            parsed.scheme in ("http", "https")
            and (parsed.hostname or "").lower() in allowed_hosts
            and (parsed.port == self._server.port)
        )

    def get_desktop_context(self) -> dict[str, Any]:
        """Return runtime session token, window state, preferences, and local directories."""
        with self._state_lock:
            tray_avail = bool(self._tray is not None and self._tray.available)
            token = self._server.api_token if self._is_trusted_origin() else ""
            return {
                "is_desktop": True,
                "api_token": token,
                "is_maximized": self._is_maximized,
                "close_to_tray": bool(self._persisted_state.close_to_tray),
                "resizable": bool(self._persisted_state.resizable),
                "size_preset": self._persisted_state.size_preset,
                "tray_available": tray_avail,
                "window_size": {
                    "width": self._default_geometry.width,
                    "height": self._default_geometry.height,
                    "physical_width": self._default_geometry.physical_width,
                    "physical_height": self._default_geometry.physical_height,
                },
                "logs_dir": str(self._server.logs_dir),
                "data_dir": str(self.data_dir),
            }

    def update_desktop_preferences(self, prefs: dict[str, Any]) -> dict[str, Any]:
        """Update and persist desktop shell preferences (`close_to_tray`, `resizable`)."""
        with self._state_lock:
            if "close_to_tray" in prefs:
                self._persisted_state.close_to_tray = bool(prefs["close_to_tray"])
            if "resizable" in prefs:
                self._persisted_state.resizable = bool(prefs["resizable"])
                win = self._window
                if win is not None:
                    if not self._persisted_state.resizable:
                        self._cancel_active_resize_locked()
                        with contextlib.suppress(Exception):
                            strip_resizable_frame(win)
                    else:
                        with contextlib.suppress(Exception):
                            ensure_frameless_taskbar_style(win)
            self._persist_locked()
            return {
                "ok": True,
                "close_to_tray": bool(self._persisted_state.close_to_tray),
                "resizable": bool(self._persisted_state.resizable),
                "size_preset": self._persisted_state.size_preset,
            }

    def apply_window_preset(self, preset: str) -> dict[str, Any]:
        """Resize and center the window to a named size preset (`compact`/`standard`/`large`)."""
        with self._state_lock:
            self._cancel_active_resize_locked()
            win = self._window
            hwnd = _extract_hwnd(win)
            metrics = (
                detect_monitor_metrics_for_hwnd(hwnd)
                if hwnd > 0
                else detect_primary_monitor_metrics()
            )
            rect = compute_preset_rect_physical(preset, metrics)
            if rect is None:
                return {"ok": False, "error": f"unknown_preset:{preset}"}
            tx, ty, tw, th = rect
            self._is_maximized = False
            self._restore_geometry = rect
            self._persisted_state.size_preset = preset
            self._apply_window_rect(win, hwnd, tx, ty, tw, th, metrics.dpi_scale)
            self._persist_locked()
            eff_dpi = max(0.75, float(metrics.dpi_scale))
            return {
                "ok": True,
                "preset": preset,
                "is_maximized": False,
                "width": max(640, int(round(tw / eff_dpi))),
                "height": max(480, int(round(th / eff_dpi))),
            }

    def minimize_window(self) -> dict[str, Any]:
        """Minimize the desktop window cleanly."""
        with self._state_lock:
            win = self._window
        if win is not None:
            with contextlib.suppress(Exception):
                win.minimize()
        return {"ok": True}

    def minimize_to_tray(self) -> dict[str, Any]:
        """Persist window state, ensure tray icon is active, and hide the window."""
        self.persist_window_state()
        with self._state_lock:
            win = self._window
            tray = self._tray
        tray_started = False
        if tray is not None and tray.available:
            tray_started = tray.is_running or tray.start()
        if not tray_started:
            # Keep window visible when tray cannot be activated (DSK-05).
            return {"ok": False, "tray_active": False}
        if win is not None:
            with contextlib.suppress(Exception):
                win.hide()
        return {"ok": True, "tray_active": True}

    def restore_from_tray(self) -> dict[str, Any]:
        """Show and bring the desktop window back to foreground without unmaximizing it."""
        with self._state_lock:
            win = self._window
            was_maximized = self._is_maximized
        if win is not None:
            hwnd = _extract_hwnd(win)
            if sys.platform == "win32" and hwnd > 0:
                import ctypes  # noqa: PLC0415

                with contextlib.suppress(Exception):
                    user32 = ctypes.windll.user32
                    _configure_user32_signatures(user32)
                    is_iconic = bool(user32.IsIconic(hwnd))
                    user32.ShowWindow(hwnd, 9 if is_iconic else 5)
                    user32.SetForegroundWindow(hwnd)
            else:
                with contextlib.suppress(Exception):
                    win.show()
                if not was_maximized:
                    with contextlib.suppress(Exception):
                        win.restore()
        self.sync_window_state()
        return {"ok": True, "is_maximized": self._is_maximized}

    def retry_startup(self) -> dict[str, Any]:
        """Invoke the launcher startup retry callback from inline Splash error UI."""
        cb = self._on_retry_startup
        if cb is None:
            return {"ok": False, "reason": "no_retry_handler"}
        return {"ok": bool(cb())}

    def _fallback_restore_rect(self) -> tuple[int, int, int, int]:
        g = self._default_geometry
        eff_dpi = max(0.75, float(g.dpi_scale))
        return (
            int(round(g.x * eff_dpi)),
            int(round(g.y * eff_dpi)),
            max(640, int(g.physical_width)),
            max(480, int(g.physical_height)),
        )

    def _apply_window_rect(
        self,
        win: Any,
        hwnd: int,
        x: int,
        y: int,
        w: int,
        h: int,
        dpi_scale: float,
    ) -> None:
        if hwnd > 0 and set_window_pos_physical(hwnd, x, y, w, h):
            if not self._persisted_state.resizable:
                with contextlib.suppress(Exception):
                    strip_resizable_frame(win)
            return
        if win is not None:
            eff_dpi = max(0.75, float(dpi_scale))
            with contextlib.suppress(Exception):
                win.move(int(round(x / eff_dpi)), int(round(y / eff_dpi)))
                win.resize(max(600, int(round(w / eff_dpi))), max(420, int(round(h / eff_dpi))))
                if not self._persisted_state.resizable:
                    strip_resizable_frame(win)

    def toggle_maximize(self) -> dict[str, Any]:
        """
        Toggle smoothly between in-place restore geometry and the taskbar-deducted
        work area of the monitor currently hosting the desktop window.
        """
        with self._state_lock:
            self._cancel_active_resize_locked()
            win = self._window
            hwnd = _extract_hwnd(win)
            metrics = (
                detect_monitor_metrics_for_hwnd(hwnd)
                if hwnd > 0
                else detect_primary_monitor_metrics()
            )
            eff_dpi = max(0.75, float(metrics.dpi_scale))
            next_max = not self._is_maximized

            if next_max:
                if hwnd > 0:
                    cur = get_window_rect_physical(hwnd)
                    if cur is not None and cur[2] >= 400 and cur[3] >= 300 and cur[0] > -16000:
                        self._restore_geometry = cur
                tx, ty, tw, th = (
                    metrics.work_x,
                    metrics.work_y,
                    metrics.work_width,
                    metrics.work_height,
                )
                self._apply_window_rect(win, hwnd, tx, ty, tw, th, eff_dpi)
                res_w = max(600, int(round(tw / eff_dpi)))
                res_h = max(420, int(round(th / eff_dpi)))
            else:
                if self._restore_geometry is not None:
                    rx, ry, rw, rh = self._restore_geometry
                    monitors = (
                        enum_monitor_work_rects()
                        if hwnd > 0
                        else [
                            (
                                metrics.work_x,
                                metrics.work_y,
                                metrics.work_width,
                                metrics.work_height,
                            )
                        ]
                    )
                    tx, ty, tw, th = clamp_rect_to_monitors((rx, ry, rw, rh), monitors)
                    self._apply_window_rect(win, hwnd, tx, ty, tw, th, eff_dpi)
                    if hwnd > 0:
                        clamp_window_to_visible_monitors(hwnd)
                    res_w = max(600, int(round(tw / eff_dpi)))
                    res_h = max(420, int(round(th / eff_dpi)))
                else:
                    tx, ty, tw, th = self._fallback_restore_rect()
                    g_dpi = max(0.75, float(self._default_geometry.dpi_scale))
                    self._apply_window_rect(win, hwnd, tx, ty, tw, th, g_dpi)
                    if hwnd > 0:
                        clamp_window_to_visible_monitors(hwnd)
                    res_w = self._default_geometry.width
                    res_h = self._default_geometry.height

            self._is_maximized = next_max
            if hwnd > 0:
                self._persist_locked()
            return {
                "ok": True,
                "is_maximized": self._is_maximized,
                "width": res_w,
                "height": res_h,
            }

    def _cancel_active_resize_locked(self) -> None:
        if self._resize_stop is not None:
            self._resize_stop.set()
            self._resize_stop = None

    def start_window_resize(self, direction: str) -> dict[str, Any]:
        """Resize frameless window smoothly along any edge or corner using physical cursor delta."""
        norm_dir = str(direction or "").strip().lower()
        if norm_dir not in RESIZE_DIRECTIONS:
            return {"ok": False, "reason": "invalid_direction"}
        with self._state_lock:
            if not self._persisted_state.resizable or self._is_maximized or self._closing:
                return {"ok": False, "reason": "resize_disabled"}
            win = self._window
            hwnd = _extract_hwnd(win)
            if hwnd <= 0:
                return {"ok": False, "reason": "no_hwnd"}
            if is_window_iconic(hwnd) or is_window_zoomed(hwnd):
                return {"ok": False, "reason": "resize_disabled"}
            start_rect = get_window_rect_physical(hwnd)
            start_cursor = get_cursor_pos_physical()
            if start_rect is None or start_cursor is None:
                return {"ok": False, "reason": "geometry_unavailable"}
            metrics = detect_monitor_metrics_for_hwnd(hwnd)
            min_w = min(metrics.work_width, MIN_WINDOW_WIDTH)
            min_h = min(metrics.work_height, MIN_WINDOW_HEIGHT)
            self._cancel_active_resize_locked()
            stop_ev = threading.Event()
            self._resize_stop = stop_ev

        def _track_resize() -> None:
            last_rect = start_rect
            try:
                while not stop_ev.is_set():
                    if not is_left_mouse_button_down():
                        break
                    cur = get_cursor_pos_physical()
                    if cur is not None:
                        next_rect = compute_resized_rect(
                            start_rect,
                            start_cursor,
                            cur,
                            norm_dir,
                            min_width=min_w,
                            min_height=min_h,
                            work_top=metrics.work_y,
                        )
                        if next_rect != last_rect:
                            if stop_ev.is_set():
                                break
                            nx, ny, nw, nh = next_rect
                            if not set_window_pos_physical(hwnd, nx, ny, nw, nh):
                                break
                            last_rect = next_rect
                    time.sleep(0.008)
            finally:
                with self._state_lock:
                    is_active = self._resize_stop is stop_ev
                    if is_active:
                        self._resize_stop = None
                    if (
                        is_active
                        and not stop_ev.is_set()
                        and not self._closing
                        and not self._is_maximized
                        and last_rect != start_rect
                        and last_rect[0] > -16000
                        and last_rect[1] > -16000
                    ):
                        self._restore_geometry = last_rect
                        self._persisted_state.size_preset = "custom"
                        self._persist_locked()

        threading.Thread(
            target=_track_resize,
            name="mie-window-resize",
            daemon=True,
        ).start()
        return {"ok": True, "direction": norm_dir}

    def start_window_drag(
        self,
        cursor_ratio_x: float = 0.5,
        cursor_offset_y: int = 24,
    ) -> dict[str, Any]:
        """
        Restore a maximized window proportionally under the pointer (in physical pixels)
        if needed, then hand off native drag to Win32 via non-blocking `PostMessageW`.
        """
        with self._state_lock:
            self._cancel_active_resize_locked()
            win = self._window
            hwnd = _extract_hwnd(win)
            if hwnd > 0 and is_window_iconic(hwnd):
                return {"ok": False, "is_maximized": self._is_maximized}
            if self._is_maximized or (hwnd > 0 and is_window_zoomed(hwnd)):
                rx, ry, rw, rh = self._restore_geometry or self._fallback_restore_rect()
                metrics = (
                    detect_monitor_metrics_for_hwnd(hwnd)
                    if hwnd > 0
                    else detect_primary_monitor_metrics()
                )
                cursor = get_cursor_pos_physical() if hwnd > 0 else None
                if cursor is not None:
                    cx, cy = cursor
                else:
                    clamped_r = max(0.15, min(0.85, float(cursor_ratio_x)))
                    cx = metrics.work_x + int(round(metrics.work_width * clamped_r))
                    cy = metrics.work_y + max(8, int(cursor_offset_y))

                new_x, new_y, new_w, new_h = compute_drag_restore_rect(
                    cx,
                    cy,
                    rw,
                    rh,
                    metrics,
                    cursor_ratio_x=cursor_ratio_x,
                    cursor_offset_y_css=cursor_offset_y,
                )
                self._apply_window_rect(
                    win, hwnd, new_x, new_y, new_w, new_h, metrics.dpi_scale
                )
                self._restore_geometry = (new_x, new_y, new_w, new_h)
                self._is_maximized = False

            drag_ok = (
                dispatch_window_ui_thread(win, lambda: begin_native_window_drag(hwnd))
                if hwnd > 0
                else False
            )
            root_hwnd = resolve_root_hwnd(hwnd) if hwnd > 0 else 0
            logger.debug(
                "start_window_drag hwnd=%s root_hwnd=%s maximized=%s ok=%s",
                hwnd,
                root_hwnd,
                self._is_maximized,
                drag_ok,
            )
            return {
                "ok": drag_ok,
                "is_maximized": self._is_maximized,
            }

    def sync_window_state(self) -> dict[str, Any]:
        """Reconcile tracked maximize state against Win32 `IsZoomed` and monitor work rect."""
        with self._state_lock:
            hwnd = _extract_hwnd(self._window)
            if hwnd > 0:
                if is_window_iconic(hwnd):
                    return {"ok": True, "is_maximized": self._is_maximized}
                zoomed = is_window_zoomed(hwnd)
                rect = get_window_rect_physical(hwnd)
                metrics = detect_monitor_metrics_for_hwnd(hwnd)
                matches_work = False
                if rect is not None:
                    rx, ry, rw, rh = rect
                    matches_work = (
                        abs(rx - metrics.work_x) <= 12
                        and abs(ry - metrics.work_y) <= 12
                        and abs(rw - metrics.work_width) <= 24
                        and abs(rh - metrics.work_height) <= 24
                    )
                self._is_maximized = bool(zoomed or matches_work)
                if (
                    not self._is_maximized
                    and rect is not None
                    and rect[0] > -16000
                    and rect[1] > -16000
                    and rect[2] >= 400
                    and rect[3] >= 300
                ):
                    self._restore_geometry = rect
                self._persist_locked()
            return {
                "ok": True,
                "is_maximized": self._is_maximized,
            }

    def open_logs_dir(self) -> dict[str, Any]:
        """Open local `logs/` directory in Windows File Explorer (creates dir if absent)."""
        logs_dir = self._server.logs_dir
        logs_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(logs_dir))
        return {"ok": True, "path": str(logs_dir)}

    def open_data_dir(self) -> dict[str, Any]:
        """Open local `data/` directory in Windows File Explorer (creates dir if absent)."""
        target = self.data_dir
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(target))
        return {"ok": True, "path": str(target)}

    def send_desktop_notification(
        self,
        title: str,
        message: str,
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """Bridge wrapper dispatching a coalesced lightweight Win32 tray balloon notification."""
        with self._state_lock:
            tray = self._tray
        if os.environ.get("PYTEST_CURRENT_TEST") or (
            os.environ.get("MIE_DISABLE_DESKTOP_NOTIFY") == "1"
        ):
            return {"ok": False, "sent": False, "reason": "suppressed_in_test_or_headless"}
        if tray is not None and tray.available:
            if not tray.is_running:
                tray.start(timeout_seconds=1.0)
            if tray.is_running:
                return tray.notify(title, message, symbol=symbol)
        return send_desktop_notification(title, message, symbol=symbol)

    def close_window(self, force: bool = False) -> dict[str, Any]:
        """
        Either minimize to tray (when `close_to_tray` is enabled and not `force`),
        or hide window immediately (0ms visual exit) and run deterministic backend teardown.
        """
        with self._state_lock:
            if (
                not force
                and self._persisted_state.close_to_tray
                and self._tray is not None
                and self._tray.available
            ):
                do_tray = True
            else:
                do_tray = False

        if do_tray:
            res = self.minimize_to_tray()
            return {"ok": bool(res.get("ok", True)), "action": "minimized_to_tray"}

        with self._state_lock:
            if self._closing:
                return {"ok": True}
            self._closing = True
            self._cancel_active_resize_locked()
            win = self._window
            tray = self._tray
            if _extract_hwnd(win) > 0:
                self._persist_locked()

        if win is not None:
            with contextlib.suppress(Exception):
                win.hide()

        def _teardown_and_destroy() -> None:
            try:
                if tray is not None:
                    with contextlib.suppress(Exception):
                        tray.stop()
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


def _log_notification_sink(title: str, body: str) -> bool:
    """Lightweight fallback sink when tray HWND is unavailable (never cold-starts PowerShell)."""
    logger.info("Desktop notification (tray inactive): %s — %s", title, body)
    return True


_FALLBACK_COALESCER = NotificationCoalescer(_log_notification_sink, debounce_seconds=1.2)


def send_desktop_notification(
    title: str,
    message: str,
    symbol: str | None = None,
) -> dict[str, Any]:
    """
    Lightweight coalesced notification fallback (`v0.10.6`).

    No longer cold-starts `powershell.exe` (0.8–2s subprocess spike). When `SystemTrayController`
    is active, `JsApi.send_desktop_notification()` routes straight to native Win32 `NIF_INFO`.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("MIE_DISABLE_DESKTOP_NOTIFY") == "1":
        return {"ok": False, "sent": False, "reason": "suppressed_in_test_or_headless"}

    if sys.platform != "win32":
        return {"ok": False, "sent": False, "reason": "unsupported_platform"}

    batched = _FALLBACK_COALESCER.enqueue(title, message, symbol=symbol)
    return {
        "ok": batched > 0,
        "sent": batched > 0,
        "reason": "coalesced_fallback",
        "batched": batched,
    }
