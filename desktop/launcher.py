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
    detect_primary_monitor_metrics,
    enable_per_monitor_dpi_awareness,
    resolve_desktop_icon_path,
    set_process_app_user_model_id,
    strip_resizable_frame,
)
from desktop.preflight import (
    PreflightCheckError,
    check_webview2_runtime,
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


def build_splash_html() -> str:
    """
    Build zero-dependency, pure-matte `#000000` Splash screen HTML rendered immediately
    within `<200ms` while `EmbeddedBackendServer` wakes up concurrently in the background.
    """
    return """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: #000000; color: #FFFFFF; overflow: hidden;
    font-family:
      "Inter", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI",
      system-ui, sans-serif;
    user-select: none;
    display: grid; place-items: center;
  }
  .wrap {
    display: flex; flex-direction: column; align-items: center; gap: 18px;
    width: min(360px, 84vw); text-align: center;
  }
  .logo { width: 58px; height: 58px; display: block; }
  .title { font-size: 16px; font-weight: 600; letter-spacing: 0.02em; color: #FFFFFF; }
  .sub {
    font-family: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
    font-size: 11px; letter-spacing: 0.14em; text-transform: uppercase; color: #949494;
  }
  .track {
    width: 220px; height: 2px; background: #222222; border-radius: 99px;
    overflow: hidden; position: relative;
  }
  .bar {
    position: absolute; inset-block: 0; left: 0; width: 42%;
    background: #C8F135; border-radius: 99px;
    animation: slide 1.05s cubic-bezier(0.2, 0.7, 0.2, 1) infinite;
  }
  @keyframes slide {
    0% { transform: translateX(-110%); }
    100% { transform: translateX(260%); }
  }
  .err {
    display: none; margin-top: 8px; padding: 10px 14px; border-radius: 8px;
    border: 1px solid #FF5252; background: #140808; color: #FFFFFF;
    font-size: 12px; line-height: 1.5; text-align: left; white-space: pre-wrap;
  }
</style>
</head>
<body>
  <div class="wrap">
    <svg
      class="logo"
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 24 24"
      fill="none"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
    >
      <rect
        x="1.2" y="1.2" width="21.6" height="21.6" rx="5.2"
        fill="#000000" stroke="#C8F135" stroke-width="2"
      />
      <rect x="4.8" y="13.5" width="2.4" height="5.2" rx="0.8" fill="#2A3614" stroke="none" />
      <rect x="8.8" y="10.2" width="2.4" height="8.5" rx="0.8" fill="#2A3614" stroke="none" />
      <rect x="12.8" y="12.0" width="2.4" height="6.7" rx="0.8" fill="#2A3614" stroke="none" />
      <rect x="16.8" y="8.8" width="2.4" height="9.9" rx="0.8" fill="#3D5218" stroke="none" />
      <path d="M4.8 17.2 L9.4 11.4 L13.4 14.3 L18.8 6.4" stroke="#FFFFFF" stroke-width="2.6" />
      <circle cx="18.8" cy="6.4" r="2.4" fill="#C8F135" stroke="none" />
    </svg>
    <div id="splash-status" class="title">正在唤醒本地引擎…</div>
    <div class="track" id="splash-track"><div class="bar"></div></div>
    <div class="sub">Market Insight Engine</div>
    <div id="splash-error" class="err"></div>
  </div>
</body>
</html>"""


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

    app_root = resolve_app_root()
    if check_webview2_runtime() is None:
        msg = (
            "未检测到 Microsoft Edge WebView2 Runtime。\n\n"
            "桌面客户端依赖系统内建 WebView2 运行时，"
            "请从微软官方安装 Evergreen Bootstrapper 后重试：\n"
            "https://developer.microsoft.com/microsoft-edge/webview2/"
        )
        with contextlib.suppress(Exception):
            write_boot_log(app_root, msg, level="ERROR")
        show_fatal_error_dialog("Market Insight Engine 缺少 WebView2", msg)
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
            write_boot_log(app_root, msg, level="ERROR")
        show_fatal_error_dialog("Market Insight Engine 依赖缺失", msg)
        guard.release()
        return 1

    metrics = detect_primary_monitor_metrics()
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
    stop_requested = threading.Event()
    window_shown_event = threading.Event()

    def _cleanup_all() -> None:
        nonlocal cleaned_up
        stop_requested.set()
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

    js_api: JsApi | None = None
    try:
        js_api = JsApi(server=server, default_geometry=geom, on_shutdown=_cleanup_all)

        # Immediately open frameless pure-black Splash window (<200ms perceived startup)
        window = webview.create_window(
            title=WINDOW_TITLE,
            html=build_splash_html(),
            js_api=js_api,
            width=geom.width,
            height=geom.height,
            x=geom.x,
            y=geom.y,
            frameless=True,
            easy_drag=False,
            resizable=False,
            background_color="#000000",
            text_select=True,
        )
        if window is None:
            raise RuntimeError("pywebview.create_window returned None")
        js_api.attach_window(window)

        icon_path = resolve_desktop_icon_path(app_root)

        def _on_shown() -> None:
            strip_resizable_frame(window)
            apply_window_icon(window, icon_path)
            window_shown_event.set()

        def _on_closing() -> None:
            with contextlib.suppress(Exception):
                window.hide()
            _cleanup_all()

        window.events.shown += _on_shown
        window.events.closing += _on_closing

        def _wakeup_backend_and_transition() -> None:
            try:
                run_preflight(app_root=app_root, require_webview2=True, notify_gui=False)
                if stop_requested.is_set():
                    return
                server.start(timeout_seconds=15.0)
                if stop_requested.is_set():
                    return
                window_shown_event.wait(timeout=5.0)
                if not stop_requested.is_set():
                    window.load_url(server.ui_desktop_url)
            except PreflightCheckError as exc:
                err_text = str(exc)
                with contextlib.suppress(Exception):
                    write_boot_log(app_root, err_text, level="ERROR")
                if not stop_requested.is_set():
                    show_fatal_error_dialog(exc.title, err_text)
                _cleanup_all()
                with contextlib.suppress(Exception):
                    window.destroy()
            except Exception as exc:
                boot_log = app_root / "logs" / "launcher_boot.log"
                err_msg = f"本地引擎唤醒失败：\n{exc}\n\n请查看启动日志：{boot_log}"
                with contextlib.suppress(Exception):
                    write_boot_log(app_root, err_msg, level="ERROR")
                if not stop_requested.is_set():
                    import json as _json  # noqa: PLC0415

                    with contextlib.suppress(Exception):
                        err_json = _json.dumps(err_msg)
                        window.evaluate_js(
                            "(() => {"
                            " const s = document.getElementById('splash-status');"
                            " const t = document.getElementById('splash-track');"
                            " const e = document.getElementById('splash-error');"
                            " if (s) s.textContent = '本地引擎启动失败';"
                            " if (t) t.style.display = 'none';"
                            f" if (e) {{ e.style.display = 'block'; e.textContent = {err_json}; }}"
                            " })()"
                        )
                    show_fatal_error_dialog("Market Insight Engine 启动异常", err_msg)
                _cleanup_all()
                with contextlib.suppress(Exception):
                    window.destroy()

        threading.Thread(
            target=_wakeup_backend_and_transition,
            name="mie-backend-wakeup",
            daemon=True,
        ).start()

        start_kwargs: dict[str, Any] = {"gui": "edgechromium", "debug": False}
        if icon_path is not None:
            start_kwargs["icon"] = str(icon_path)
        webview.start(**start_kwargs)
    except Exception as exc:
        boot_log = app_root / "logs" / "launcher_boot.log"
        err_msg = f"桌面窗口启动失败：\n{exc}\n\n请查看启动日志：{boot_log}"
        with contextlib.suppress(Exception):
            write_boot_log(app_root, err_msg, level="ERROR")
        show_fatal_error_dialog("Market Insight Engine 启动异常", err_msg)
        return 1
    finally:
        if js_api is not None and js_api._shutdown_thread is not None:
            with contextlib.suppress(Exception):
                js_api._shutdown_thread.join(timeout=8.0)
        _cleanup_all()

    return 0


if __name__ == "__main__":
    sys.exit(main())
