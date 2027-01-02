"""
desktop/launcher.py
~~~~~~~~~~~~~~~~~~~
Entry point for Market Insight Engine Desktop (`pywebview` + WebView2).

Supports:
- Default: Single-instance guard + DPI v2 + persisted window geometry + staged Splash
  with inline retry/log recovery + Win32 system tray resident mode + embedded FastAPI server
- `--web-only`: Start embedded FastAPI server and launch default browser without WebView2 window
- `--self-test`: Probe pywebview & geometry, start server briefly, and confirm clean port release
"""

from __future__ import annotations

import argparse
import contextlib
import json
import locale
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
    ensure_frameless_taskbar_style,
    enum_monitor_work_rects,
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
from desktop.tray import SystemTrayController
from desktop.window_state import (
    MIN_WINDOW_HEIGHT,
    MIN_WINDOW_WIDTH,
    load_window_state,
    resolve_startup_geometry,
    resolve_window_state_path,
)

WINDOW_TITLE = "Market Insight Engine"
logger = logging.getLogger("desktop.launcher")

_SPLASH_I18N: dict[str, dict[str, str]] = {
    "zh-CN": {
        "waking": "正在唤醒本地引擎…",
        "preflight": "正在执行环境预检…",
        "engine": "正在启动本地服务引擎…",
        "database": "正在预热数据库与缓存…",
        "ready": "引擎就绪，正在进入终端…",
        "stagePreflight": "预检",
        "stageEngine": "引擎启动",
        "stageDatabase": "数据库就绪",
        "failTitle": "本地引擎启动失败",
        "timeoutTitle": "本地引擎启动超时（15s）",
        "retry": "重试启动",
        "openLogs": "打开日志目录",
        "quit": "退出",
    },
    "zh-TW": {
        "waking": "正在喚醒本機引擎…",
        "preflight": "正在執行環境預檢…",
        "engine": "正在啟動本機服務引擎…",
        "database": "正在預熱資料庫與快取…",
        "ready": "引擎就緒，正在進入終端…",
        "stagePreflight": "預檢",
        "stageEngine": "引擎啟動",
        "stageDatabase": "資料庫就緒",
        "failTitle": "本機引擎啟動失敗",
        "timeoutTitle": "本機引擎啟動逾時（15s）",
        "retry": "重試啟動",
        "openLogs": "開啟日誌目錄",
        "quit": "結束",
    },
    "en-US": {
        "waking": "Waking local engine…",
        "preflight": "Running preflight checks…",
        "engine": "Starting local backend engine…",
        "database": "Warming database & caches…",
        "ready": "Engine ready, opening terminal…",
        "stagePreflight": "Preflight",
        "stageEngine": "Engine",
        "stageDatabase": "Database",
        "failTitle": "Local engine failed to start",
        "timeoutTitle": "Engine startup timed out (15s)",
        "retry": "Retry Startup",
        "openLogs": "Open Logs",
        "quit": "Quit",
    },
}


def detect_system_locale() -> str:
    """Detect preferred UI locale (`zh-CN`, `zh-TW`, `en-US`) for pre-React Splash & Tray."""
    env_lang = (os.getenv("MIE_LOCALE") or os.getenv("LANG") or "").strip().lower()
    if env_lang:
        if "en" in env_lang:
            return "en-US"
        if "tw" in env_lang or "hk" in env_lang or "hant" in env_lang:
            return "zh-TW"
        if "zh" in env_lang or "cn" in env_lang:
            return "zh-CN"
    with contextlib.suppress(Exception):
        loc_name = (locale.getlocale()[0] or "").lower()
        if loc_name.startswith("en"):
            return "en-US"
        if (
            "traditional" in loc_name
            or "taiwan" in loc_name
            or "hong kong" in loc_name
            or "zh_tw" in loc_name
        ):
            return "zh-TW"
    return "zh-CN"


def _splash_strings(loc: str | None = None) -> dict[str, str]:
    key = loc or detect_system_locale()
    return _SPLASH_I18N.get(key, _SPLASH_I18N["zh-CN"])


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
    ensure_polars_runtime_initialized()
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
        assert "data_dir" in ctx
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

    def _sig_handler(_signum: int, _frame: Any) -> None:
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


def ensure_polars_runtime_initialized(max_threads: int = 4) -> bool:
    """Pre-initialize Polars' Rust/Rayon runtime on the main thread before .NET CLR / pywebview."""
    if not os.environ.get("POLARS_MAX_THREADS", "").strip():
        os.environ["POLARS_MAX_THREADS"] = str(max(1, int(max_threads)))
    try:
        import polars as _pl  # noqa: PLC0415

        _pl.DataFrame({"_": [0]}).sort("_")
    except Exception as exc:  # pragma: no cover - optional runtime guard
        logger.debug("Polars pre-initialization skipped: %s", exc)
        return False
    return True


_SUBPROCESS_PATCH_INSTALLED = False


def install_no_console_subprocess_patch() -> bool:
    """Ensure child processes spawned on Windows in GUI mode inherit `CREATE_NO_WINDOW`."""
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


def build_splash_html(loc: str | None = None) -> str:
    """
    Build zero-dependency, pure-matte `#000000` staged Splash screen HTML rendered
    within `<200ms` with localized stage progress and inline failure recovery controls.
    """
    resolved_locale = loc or detect_system_locale()
    s = _splash_strings(resolved_locale)
    i18n_json = json.dumps(_SPLASH_I18N, ensure_ascii=False)
    return f"""<!doctype html>
<html lang="{resolved_locale}">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
  *, *::before, *::after {{ box-sizing: border-box; }}
  html, body {{
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: #000000; color: #FFFFFF; overflow: hidden;
    font-family:
      "Inter", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI",
      system-ui, sans-serif;
    user-select: none;
    display: grid; place-items: center;
  }}
  .wrap {{
    display: flex; flex-direction: column; align-items: center; gap: 16px;
    width: min(440px, 88vw); text-align: center;
  }}
  .logo {{ width: 58px; height: 58px; display: block; }}
  .title {{ font-size: 16px; font-weight: 600; letter-spacing: 0.02em; color: #FFFFFF; }}
  .stages {{
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: center;
  }}
  .stage {{
    padding: 4px 10px; border-radius: 999px; font-size: 12px;
    border: 1px solid #262626; color: #7A7A7A; background: #0C0C0C;
    transition: border-color 180ms ease, color 180ms ease, background 180ms ease;
  }}
  .stage[data-state="active"] {{
    border-color: #C8F135; color: #C8F135; background: #141A08;
  }}
  .stage[data-state="done"] {{
    border-color: #3D5218; color: #E2E8F0; background: #101607;
  }}
  .stage[data-state="error"] {{
    border-color: #FF5252; color: #FF8A8A; background: #1B0A0A;
  }}
  .sub {{
    font-family: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
    font-size: 12px; letter-spacing: 0.12em; text-transform: uppercase; color: #949494;
  }}
  .track {{
    width: 240px; height: 2px; background: #222222; border-radius: 99px;
    overflow: hidden; position: relative;
  }}
  .bar {{
    position: absolute; inset-block: 0; left: 0; width: 42%;
    background: #C8F135; border-radius: 99px;
    animation: slide 1.05s cubic-bezier(0.2, 0.7, 0.2, 1) infinite;
  }}
  @keyframes slide {{
    0% {{ transform: translateX(-110%); }}
    100% {{ transform: translateX(260%); }}
  }}
  .err {{
    display: none; width: 100%; margin-top: 4px; padding: 12px 14px; border-radius: 8px;
    border: 1px solid #FF5252; background: #140808; color: #FFFFFF;
    font-size: 12px; line-height: 1.55; text-align: left; white-space: pre-wrap;
    word-break: break-word; max-height: 160px; overflow-y: auto; user-select: text;
  }}
  .actions {{
    display: none; gap: 10px; justify-content: center; flex-wrap: wrap; margin-top: 4px;
  }}
  .btn {{
    cursor: pointer; padding: 7px 14px; border-radius: 8px; font-size: 12px; font-weight: 600;
    border: 1px solid #333333; background: #141414; color: #FFFFFF;
  }}
  .btn:hover {{ background: #222222; }}
  .btn-primary {{
    border-color: #C8F135; background: #C8F135; color: #000000;
  }}
  .btn-primary:hover {{ background: #D7FA5C; }}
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
    <div id="splash-status" class="title">{s["waking"]}</div>
    <div class="stages" id="splash-stages">
      <span class="stage" id="stage-preflight" data-state="active">{s["stagePreflight"]}</span>
      <span class="stage" id="stage-engine" data-state="pending">{s["stageEngine"]}</span>
      <span class="stage" id="stage-database" data-state="pending">{s["stageDatabase"]}</span>
    </div>
    <div class="track" id="splash-track"><div class="bar"></div></div>
    <div class="sub">Market Insight Engine</div>
    <div id="splash-error" class="err"></div>
    <div id="splash-actions" class="actions">
      <button type="button" class="btn btn-primary" id="btn-retry">{s["retry"]}</button>
      <button type="button" class="btn" id="btn-logs">{s["openLogs"]}</button>
      <button type="button" class="btn" id="btn-quit">{s["quit"]}</button>
    </div>
  </div>
  <script>
    const DICT = {i18n_json};
    const ORDER = ['preflight', 'engine', 'database'];
    function pickLocale() {{
      const resolved = '{resolved_locale}'.trim();
      if (resolved === 'en-US' || resolved === 'zh-TW' || resolved === 'zh-CN') return resolved;
      const l = (navigator.language || 'zh-CN').toLowerCase();
      if (l.startsWith('en')) return 'en-US';
      if (l.includes('tw') || l.includes('hk') || l.includes('hant')) return 'zh-TW';
      return 'zh-CN';
    }}
    const S = DICT[pickLocale()] || DICT['{resolved_locale}'] || DICT['zh-CN'];
    window.__mieSetStage = function(stage, customText) {{
      const status = document.getElementById('splash-status');
      const track = document.getElementById('splash-track');
      const err = document.getElementById('splash-error');
      const actions = document.getElementById('splash-actions');
      if (track) track.style.display = 'block';
      if (err) err.style.display = 'none';
      if (actions) actions.style.display = 'none';
      if (status) status.textContent = customText || S[stage] || S.waking;
      const idx = stage === 'ready' ? ORDER.length : ORDER.indexOf(stage);
      ORDER.forEach((key, i) => {{
        const el = document.getElementById('stage-' + key);
        if (!el) return;
        if (idx >= 0 && i < idx) el.setAttribute('data-state', 'done');
        else if (i === idx) el.setAttribute('data-state', 'active');
        else el.setAttribute('data-state', 'pending');
      }});
    }};
    window.__mieShowError = function(title, message, failStage) {{
      const status = document.getElementById('splash-status');
      const track = document.getElementById('splash-track');
      const err = document.getElementById('splash-error');
      const actions = document.getElementById('splash-actions');
      if (status) status.textContent = title || S.failTitle;
      if (track) track.style.display = 'none';
      if (err) {{ err.style.display = 'block'; err.textContent = message || ''; }}
      if (actions) actions.style.display = 'flex';
      if (failStage) {{
        const el = document.getElementById('stage-' + failStage);
        if (el) el.setAttribute('data-state', 'error');
      }}
    }};
    document.getElementById('btn-retry')?.addEventListener('click', () => {{
      window.__mieSetStage('preflight', S.preflight);
      window.pywebview?.api?.retry_startup?.();
    }});
    document.getElementById('btn-logs')?.addEventListener('click', () => {{
      window.pywebview?.api?.open_logs_dir?.();
    }});
    document.getElementById('btn-quit')?.addEventListener('click', () => {{
      window.pywebview?.api?.close_window?.(true);
    }});
  </script>
</body>
</html>"""


def update_splash_stage(window: Any, stage: str, custom_text: str | None = None) -> None:
    """Push a live stage transition to the Splash UI without blocking startup."""
    with contextlib.suppress(Exception):
        js = (
            "window.__mieSetStage && window.__mieSetStage("
            f"{json.dumps(stage)}, {json.dumps(custom_text)});"
        )
        window.evaluate_js(js)


def show_splash_error(
    window: Any,
    title: str,
    message: str,
    *,
    fail_stage: str | None = None,
) -> None:
    """Display an inline recoverable error panel inside the Splash window (never auto-destroy)."""
    with contextlib.suppress(Exception):
        js = (
            "window.__mieShowError && window.__mieShowError("
            f"{json.dumps(title)}, {json.dumps(message)}, {json.dumps(fail_stage)});"
        )
        window.evaluate_js(js)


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

    ensure_polars_runtime_initialized()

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

    loc = detect_system_locale()
    strings = _splash_strings(loc)
    metrics = detect_primary_monitor_metrics()
    # Strictly default desktop startup resolution to 1600x1000 centered in work area
    # (clamped only when the physical monitor work area is smaller than 1600x1000).
    from desktop.display import WindowGeometry  # noqa: PLC0415

    eff_dpi = max(0.75, float(metrics.dpi_scale))
    std_w = min(1600, metrics.work_width) if metrics.work_width >= 1024 else metrics.work_width
    std_h = min(1000, metrics.work_height) if metrics.work_height >= 640 else metrics.work_height
    std_x = metrics.work_x + max(0, (metrics.work_width - std_w) // 2)
    std_y = metrics.work_y + max(0, (metrics.work_height - std_h) // 2)
    fallback_geom = WindowGeometry(
        width=max(600, int(round(std_w / eff_dpi))),
        height=max(420, int(round(std_h / eff_dpi))),
        x=int(round(std_x / eff_dpi)),
        y=int(round(std_y / eff_dpi)),
        physical_width=int(std_w),
        physical_height=int(std_h),
        aspect_ratio=round(std_w / max(1, std_h), 4),
        dpi_scale=eff_dpi,
    )
    state_path = resolve_window_state_path(app_root)
    saved_state = load_window_state(state_path)
    # Apply default strict 1600x1000 only when no manual saved geometry exists (DSK-03).
    has_saved_geom = (
        saved_state.width is not None
        and saved_state.height is not None
        and saved_state.width > 0
        and saved_state.height > 0
    )
    if (
        saved_state.size_preset == "standard"
        and not saved_state.is_maximized
        and not has_saved_geom
    ):
        saved_state.width = int(std_w)
        saved_state.height = int(std_h)
        saved_state.x = int(std_x)
        saved_state.y = int(std_y)
    geom, start_maximized = resolve_startup_geometry(
        saved_state,
        fallback_geom,
        enum_monitor_work_rects(),
        metrics,
    )

    server = EmbeddedBackendServer()
    cleanup_lock = threading.Lock()
    cleaned_up = False
    stop_requested = threading.Event()
    window_shown_event = threading.Event()
    wakeup_lock = threading.Lock()
    wakeup_running = False
    tray_ref: list[SystemTrayController | None] = [None]
    js_api: JsApi | None = None

    def _cleanup_all() -> None:
        nonlocal cleaned_up
        stop_requested.set()
        with cleanup_lock:
            if cleaned_up:
                return
            cleaned_up = True
        if js_api is not None:
            with contextlib.suppress(Exception):
                js_api.persist_window_state()
        if tray_ref[0] is not None:
            with contextlib.suppress(Exception):
                from alerts.engine import set_default_desktop_notifier  # noqa: PLC0415

                set_default_desktop_notifier(None)
            with contextlib.suppress(Exception):
                tray_ref[0].stop()
        with contextlib.suppress(Exception):
            server.shutdown(timeout_seconds=8.0)
        with contextlib.suppress(Exception):
            guard.release()

    def _handle_signal(_signum: int, _frame: object) -> None:
        # Defer cleanup off the signal-handler frame to avoid re-entrant lock deadlocks (DSK-09).
        stop_requested.set()
        threading.Thread(target=_cleanup_all, name="mie-signal-cleanup", daemon=True).start()

    with contextlib.suppress(Exception):
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        window_box: list[Any] = [None]

        def _spawn_wakeup() -> bool:
            nonlocal wakeup_running
            with wakeup_lock:
                if wakeup_running or stop_requested.is_set():
                    return False
                wakeup_running = True

            def _wakeup_backend_and_transition() -> None:
                nonlocal wakeup_running
                active_stage = "preflight"
                win = window_box[0]

                def _on_stage(stage: str) -> None:
                    nonlocal active_stage
                    active_stage = stage
                    if win is not None and not stop_requested.is_set():
                        update_splash_stage(win, stage, strings.get(stage))

                try:
                    window_shown_event.wait(timeout=3.0)
                    _on_stage("preflight")
                    run_preflight(
                        app_root=app_root,
                        require_webview2=True,
                        notify_gui=False,
                        on_stage=_on_stage,
                    )
                    if stop_requested.is_set():
                        return
                    server.start(timeout_seconds=15.0, on_stage=_on_stage)
                    if stop_requested.is_set():
                        return
                    _on_stage("ready")
                    if win is not None and not stop_requested.is_set():
                        setattr(win, "_mie_splash_active", False)  # noqa: B010
                        win.load_url(server.ui_desktop_url)
                except PreflightCheckError as exc:
                    err_text = str(exc)
                    with contextlib.suppress(Exception):
                        write_boot_log(app_root, err_text, level="ERROR")
                    if win is not None and not stop_requested.is_set():
                        show_splash_error(win, exc.title, err_text, fail_stage=active_stage)
                except TimeoutError as exc:
                    boot_log = app_root / "logs" / "launcher_boot.log"
                    err_msg = f"{exc}\n\nLogs: {boot_log}"
                    with contextlib.suppress(Exception):
                        write_boot_log(app_root, err_msg, level="ERROR")
                    if win is not None and not stop_requested.is_set():
                        show_splash_error(
                            win, strings["timeoutTitle"], err_msg, fail_stage=active_stage
                        )
                except Exception as exc:
                    boot_log = app_root / "logs" / "launcher_boot.log"
                    err_msg = f"{exc}\n\nLogs: {boot_log}"
                    with contextlib.suppress(Exception):
                        write_boot_log(app_root, err_msg, level="ERROR")
                    if win is not None and not stop_requested.is_set():
                        show_splash_error(
                            win, strings["failTitle"], err_msg, fail_stage=active_stage
                        )
                finally:
                    with wakeup_lock:
                        wakeup_running = False

            threading.Thread(
                target=_wakeup_backend_and_transition,
                name="mie-backend-wakeup",
                daemon=True,
            ).start()
            return True

        def _on_tray_show() -> None:
            if js_api is not None:
                js_api.restore_from_tray()

        def _on_tray_quit() -> None:
            if js_api is not None:
                js_api.close_window(force=True)
            else:
                _cleanup_all()

        icon_path = resolve_desktop_icon_path(app_root)
        tray = SystemTrayController(
            tooltip=WINDOW_TITLE,
            icon_path=icon_path,
            locale=loc,
            on_show=_on_tray_show,
            on_quit=_on_tray_quit,
        )
        tray_ref[0] = tray

        js_api = JsApi(
            server=server,
            default_geometry=geom,
            on_shutdown=_cleanup_all,
            window_state_path=state_path,
            initial_state=saved_state,
            tray=tray,
            on_retry_startup=_spawn_wakeup,
        )

        # Immediately open frameless pure-black Splash window (<200ms perceived startup)
        window = webview.create_window(
            title=WINDOW_TITLE,
            html=build_splash_html(loc),
            js_api=js_api,
            width=geom.width,
            height=geom.height,
            x=geom.x,
            y=geom.y,
            frameless=True,
            easy_drag=False,
            resizable=bool(saved_state.resizable),
            min_size=(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
            background_color="#000000",
            text_select=True,
        )
        if window is None:
            raise RuntimeError("pywebview.create_window returned None")
        setattr(window, "_mie_splash_active", True)  # noqa: B010
        window_box[0] = window
        js_api.attach_window(window)

        def _on_shown() -> None:
            if saved_state.resizable:
                ensure_frameless_taskbar_style(window)
            else:
                strip_resizable_frame(window)
            apply_window_icon(window, icon_path)
            if start_maximized and js_api is not None and not js_api._is_maximized:
                with contextlib.suppress(Exception):
                    js_api.toggle_maximize()
            if tray.available:
                with contextlib.suppress(Exception):
                    if tray.start(timeout_seconds=1.5):
                        from alerts.engine import set_default_desktop_notifier  # noqa: PLC0415

                        set_default_desktop_notifier(tray.notify)
            window_shown_event.set()

        def _on_closing() -> bool:
            if js_api is not None and js_api._closing:
                return True
            if js_api is not None:
                with contextlib.suppress(Exception):
                    js_api.persist_window_state()
                with js_api._state_lock:
                    should_tray = bool(
                        js_api._persisted_state.close_to_tray
                        and js_api._tray is not None
                        and js_api._tray.available
                    )
                if should_tray:
                    js_api.minimize_to_tray()
                    return False
                # Route native Alt+F4 / taskbar close through the frontend close guard
                # when the workspace is mounted; fall back to clean forced exit otherwise.
                if not getattr(window, "_mie_splash_active", False):
                    try:
                        handled = window.evaluate_js(
                            "Boolean(window.__MIE_NATIVE_CLOSE_HANDLER__ && "
                            "(window.__MIE_NATIVE_CLOSE_HANDLER__(), true))"
                        )
                        if handled:
                            return False
                    except Exception:
                        pass
                js_api.close_window(force=True)
                return False
            with contextlib.suppress(Exception):
                window.hide()
            _cleanup_all()
            return True

        window.events.shown += _on_shown
        window.events.closing += _on_closing

        _spawn_wakeup()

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
