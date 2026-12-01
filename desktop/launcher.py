"""
desktop/launcher.py
~~~~~~~~~~~~~~~~~~~
Entry point for Market Insight Engine Desktop (`pywebview` + WebView2).

Supports:
- Default: Single-instance guard + DPI v2 + embedded FastAPI server + frameless fixed-ratio window
- `--web-only`: Start embedded FastAPI server and launch default browser without WebView2 window
- `--self-test`: Probe pywebview & geometry, start server briefly, and confirm clean port release
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import signal
import subprocess
import sys
import threading
import webbrowser
from typing import Any, TextIO, cast

from desktop.bridge import JsApi
from desktop.display import (
    APP_USER_MODEL_ID,
    apply_window_icon,
    compute_window_geometry,
    enable_per_monitor_dpi_awareness,
    resolve_desktop_icon_path,
    set_process_app_user_model_id,
    strip_resizable_frame,
)
from desktop.preflight import (
    PreflightCheckError,
    resolve_app_root,
    run_preflight,
    show_fatal_error_dialog,
    write_boot_log,
)
from desktop.server import EmbeddedBackendServer
from desktop.single_instance import SingleInstanceGuard

WINDOW_TITLE = "Market Insight Engine"
logger = logging.getLogger("desktop.launcher")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Market Insight Engine Desktop Launcher")
    parser.add_argument(
        "--web-only",
        action="store_true",
        help="Start embedded FastAPI backend and open UI in the default system browser.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run a short non-blocking desktop capability & lifecycle smoke check and exit.",
    )
    return parser.parse_args(argv)


def _run_self_test() -> int:
    import webview  # noqa: F401

    dpi_mode = enable_per_monitor_dpi_awareness()
    report = run_preflight(require_webview2=False, notify_gui=False)
    metrics = report.monitor
    geom = compute_window_geometry(
        metrics.screen_width,
        metrics.screen_height,
        work_x=metrics.work_x,
        work_y=metrics.work_y,
        work_width=metrics.work_width,
        work_height=metrics.work_height,
        dpi_scale=metrics.dpi_scale,
    )
    server = EmbeddedBackendServer()
    try:
        server.start(timeout_seconds=12.0)
        js_api = JsApi(server=server, default_geometry=geom, on_shutdown=lambda: None)
        ctx = js_api.get_desktop_context()
        assert ctx["is_desktop"] is True
        assert "api_token" in ctx
        assert resolve_desktop_icon_path(report.app_root) is not None
        print(
            f"SELF_TEST_OK dpi={dpi_mode} screen={metrics.screen_width}x{metrics.screen_height} "
            f"geom={geom.width}x{geom.height}@{geom.x},{geom.y} "
            f"ratio={geom.aspect_ratio:.4f} port={server.port}"
        )
    finally:
        server.shutdown(timeout_seconds=8.0)
    return 0


def _run_web_only() -> int:
    run_preflight(require_webview2=False, notify_gui=False)
    server = EmbeddedBackendServer()
    stop_ev = threading.Event()

    from typing import Any as _Any

    def _sig_handler(_signum: int, _frame: _Any) -> None:
        stop_ev.set()

    with contextlib.suppress(Exception):
        signal.signal(signal.SIGINT, _sig_handler)
        signal.signal(signal.SIGTERM, _sig_handler)

    try:
        server.start(timeout_seconds=15.0)
        print(f"MIE Web Server listening at {server.ui_web_url} (Ctrl+C to exit)")
        webbrowser.open(server.ui_web_url)
        while not stop_ev.is_set():
            stop_ev.wait(timeout=0.5)
    finally:
        server.shutdown(timeout_seconds=8.0)
    return 0


def _ensure_windowless_std_streams() -> None:
    """Guarantee valid writable stdio objects under `pythonw.exe` where std streams are `None`."""
    if sys.stdout is None:
        sys.stdout = cast(TextIO, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = cast(TextIO, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115


_SUBPROCESS_PATCH_INSTALLED = False


def install_no_console_subprocess_patch() -> bool:
    """
    Ensure child processes spawned on Windows in GUI mode inherit `CREATE_NO_WINDOW`
    unless callers explicitly request `CREATE_NEW_CONSOLE`, preventing terminal flash.
    """
    global _SUBPROCESS_PATCH_INSTALLED
    if sys.platform != "win32" or _SUBPROCESS_PATCH_INSTALLED:
        return False

    orig_init = subprocess.Popen.__init__
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    detached_process = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)

    def _patched_popen_init(
        self: subprocess.Popen[Any],
        *args: Any,
        **kwargs: Any,
    ) -> None:
        flags = int(kwargs.get("creationflags", 0) or 0)
        if not (flags & (create_new_console | detached_process)):
            kwargs["creationflags"] = flags | create_no_window
        orig_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _patched_popen_init  # type: ignore[method-assign]
    _SUBPROCESS_PATCH_INSTALLED = True
    return True


def main(argv: list[str] | None = None) -> int:
    _ensure_windowless_std_streams()
    args = _parse_args(argv)
    if args.self_test:
        return _run_self_test()
    if args.web_only:
        return _run_web_only()

    install_no_console_subprocess_patch()
    set_process_app_user_model_id(APP_USER_MODEL_ID)
    enable_per_monitor_dpi_awareness()

    try:
        report = run_preflight(require_webview2=True, notify_gui=True)
    except PreflightCheckError:
        return 1

    guard = SingleInstanceGuard()
    if not guard.acquire():
        guard.focus_existing_window(WINDOW_TITLE)
        return 0

    try:
        import webview
    except Exception as exc:
        msg = (
            "桌面端运行依赖 `pywebview` 导入失败，请检查 "
            "`runtime/python-embed` 或 `.cache/.venv` 环境：\n"
            f"{exc}"
        )
        with contextlib.suppress(Exception):
            write_boot_log(report.app_root, msg, level="ERROR")
        show_fatal_error_dialog("Market Insight Engine 依赖缺失", msg)
        guard.release()
        return 1

    metrics = report.monitor
    geom = compute_window_geometry(
        metrics.screen_width,
        metrics.screen_height,
        work_x=metrics.work_x,
        work_y=metrics.work_y,
        work_width=metrics.work_width,
        work_height=metrics.work_height,
        dpi_scale=metrics.dpi_scale,
    )

    server = EmbeddedBackendServer()
    cleanup_lock = threading.Lock()
    cleaned_up = False

    def _cleanup_all() -> None:
        nonlocal cleaned_up
        with cleanup_lock:
            if cleaned_up:
                return
            cleaned_up = True
        with contextlib.suppress(Exception):
            server.shutdown(timeout_seconds=8.0)
        with contextlib.suppress(Exception):
            guard.release()

    def _handle_signal(_signum: int, _frame: object) -> None:
        _cleanup_all()

    with contextlib.suppress(Exception):
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        server.start(timeout_seconds=15.0)
        js_api = JsApi(server=server, default_geometry=geom, on_shutdown=_cleanup_all)

        window = webview.create_window(
            title=WINDOW_TITLE,
            url=server.ui_desktop_url,
            js_api=js_api,
            width=geom.width,
            height=geom.height,
            x=geom.x,
            y=geom.y,
            frameless=True,
            easy_drag=False,
            resizable=False,
            background_color="#0A0C09",
            text_select=True,
        )
        if window is None:
            raise RuntimeError("pywebview.create_window returned None")
        js_api.attach_window(window)

        icon_path = resolve_desktop_icon_path(report.app_root)

        def _on_shown() -> None:
            strip_resizable_frame(window)
            apply_window_icon(window, icon_path)

        def _on_closing() -> None:
            _cleanup_all()

        window.events.shown += _on_shown
        window.events.closing += _on_closing

        start_kwargs: dict[str, Any] = {"gui": "edgechromium", "debug": False}
        if icon_path is not None:
            start_kwargs["icon"] = str(icon_path)
        webview.start(**start_kwargs)
    except Exception as exc:
        err_msg = f"桌面窗口启动失败：\n{exc}\n\n请查看启动日志：{report.boot_log_path}"
        with contextlib.suppress(Exception):
            write_boot_log(resolve_app_root(), err_msg, level="ERROR")
        show_fatal_error_dialog("Market Insight Engine 启动异常", err_msg)
        return 1
    finally:
        _cleanup_all()

    return 0


if __name__ == "__main__":
    sys.exit(main())
