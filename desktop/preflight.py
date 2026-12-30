"""
desktop/preflight.py
~~~~~~~~~~~~~~~~~~~~
First-run environment self-checks before creating the WebView2 desktop window:
1. Writable permissions for `APP_ROOT/data` and `APP_ROOT/logs`
2. Disk free-space validation (< 500 MB warning, < 50 MB hard block)
3. Windows WebView2 Runtime registry detection with actionable Chinese guide
4. Primary monitor physical resolution & DPI scale recording to `logs/launcher_boot.log`
5. Friendly Win32 `MessageBoxW` dialogs for fatal GUI-mode startup failures
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from desktop.display import MonitorMetrics, detect_primary_monitor_metrics

_WEBVIEW2_CLIENT_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
_WEBVIEW2_REG_SUBKEYS = (
    rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}",
    rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_GUID}",
)
_MB_ICONERROR = 0x00000010
_MB_ICONWARNING = 0x00000030


def _preflight_locale() -> str:
    raw = os.getenv("MIE_LOCALE", "").strip().lower()
    if raw.startswith("en"):
        return "en-US"
    if "tw" in raw or "hk" in raw or "hant" in raw:
        return "zh-TW"
    return "zh-CN"


def _pf_text(zh_cn: str, zh_tw: str, en_us: str) -> str:
    loc = _preflight_locale()
    if loc == "en-US":
        return en_us
    if loc == "zh-TW":
        return zh_tw
    return zh_cn


class PreflightCheckError(RuntimeError):
    """Raised when a mandatory runtime prerequisite prevents safe desktop launch."""

    def __init__(self, message: str, *, title: str | None = None) -> None:
        super().__init__(message)
        self.title = title or _pf_text(
            "Market Insight Engine 启动检查失败",
            "Market Insight Engine 啟動檢查失敗",
            "Market Insight Engine Preflight Failed",
        )


@dataclass(frozen=True, slots=True)
class PreflightReport:
    """Structured result emitted by `run_preflight()`."""

    app_root: Path
    data_dir: Path
    logs_dir: Path
    boot_log_path: Path
    free_disk_mb: float
    webview2_version: str | None
    monitor: MonitorMetrics
    warnings: tuple[str, ...] = field(default_factory=tuple)


def resolve_app_root(anchor: str | Path | None = None) -> Path:
    """Resolve `APP_ROOT` cleanly from `MIE_APP_ROOT`, frozen executable, or source layout."""
    if anchor is not None:
        return Path(anchor).expanduser().resolve()
    env_root = os.getenv("MIE_APP_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def write_boot_log(app_root: Path, message: str, *, level: str = "INFO") -> Path:
    """Append a structured line to `<APP_ROOT>/logs/launcher_boot.log` cleanly."""
    logs_dir = app_root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "launcher_boot.log"
    ts = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
    safe_msg = message.replace("\r", " ").replace("\n", " | ").strip()
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"[{ts}] [{level.upper()}] {safe_msg}\n")
    return log_path


def show_fatal_error_dialog(title: str, message: str, *, warning_only: bool = False) -> None:
    """Display a native Win32 modal MessageBox for no-console desktop builds."""
    if sys.platform != "win32":
        return
    flags = _MB_ICONWARNING if warning_only else _MB_ICONERROR
    with contextlib.suppress(Exception):
        ctypes.windll.user32.MessageBoxW(0, str(message), str(title), flags)


def check_directory_writable(directory: Path) -> None:
    """Ensure `directory` exists and accepts create/write/unlink operations."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".mie_write_probe_{os.getpid()}.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except Exception as exc:
        raise PreflightCheckError(
            _pf_text(
                f"目录无写入权限，无法继续启动：\n{directory}\n\n"
                f"请检查文件夹只读属性或安全软件拦截（详情：{exc}）。",
                f"目錄無寫入權限，無法繼續啟動：\n{directory}\n\n"
                f"請檢查資料夾唯讀屬性或安全軟體攔截（詳情：{exc}）。",
                f"Directory is not writable:\n{directory}\n\n"
                f"Please check read-only attributes or security software ({exc}).",
            )
        ) from exc


def check_disk_space(
    path: Path,
    *,
    warn_mb: float = 500.0,
    min_block_mb: float = 50.0,
) -> tuple[float, str | None]:
    """Validate available disk space on the volume hosting `path`."""
    probe_target = path if path.exists() else path.parent
    usage = shutil.disk_usage(probe_target)
    free_mb = round(usage.free / (1024.0 * 1024.0), 1)
    if free_mb < min_block_mb:
        raise PreflightCheckError(
            _pf_text(
                "磁盘可用空间严重不足"
                f"（当前仅剩 {free_mb:.1f} MB，最低要求 {min_block_mb:.0f} MB）：\n"
                f"{probe_target}\n\n请清理磁盘空间后再启动 Market Insight Engine。",
                "磁碟可用空間嚴重不足"
                f"（目前僅剩 {free_mb:.1f} MB，最低需求 {min_block_mb:.0f} MB）：\n"
                f"{probe_target}\n\n請清理磁碟空間後再啟動 Market Insight Engine。",
                f"Insufficient free disk space ({free_mb:.1f} MB free, "
                f"minimum {min_block_mb:.0f} MB):\n"
                f"{probe_target}\n\n"
                "Please free up disk space before launching Market Insight Engine.",
            )
        )
    if free_mb < warn_mb:
        return (
            free_mb,
            _pf_text(
                f"磁盘剩余空间较低（{free_mb:.1f} MB < {warn_mb:.0f} MB），"
                "建议适时预留充足存储空间。",
                f"磁碟剩餘空間較低（{free_mb:.1f} MB < {warn_mb:.0f} MB），"
                "建議適時預留充足儲存空間。",
                f"Low free disk space ({free_mb:.1f} MB < {warn_mb:.0f} MB).",
            ),
        )
    return free_mb, None


def check_webview2_runtime() -> str | None:
    """
    Detect installed Microsoft Edge WebView2 Runtime version via Windows Registry.

    Returns the installed semantic version string (e.g. '130.0.2849.80'), or `None` if absent.
    """
    if sys.platform != "win32":
        return "non_windows"

    import winreg  # noqa: PLC0415

    for root_hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey in _WEBVIEW2_REG_SUBKEYS:
            try:
                with winreg.OpenKey(root_hive, subkey) as key:
                    pv, _ = winreg.QueryValueEx(key, "pv")
                    ver = str(pv or "").strip()
                    if ver and ver != "0.0.0.0":
                        return ver
            except OSError:
                continue
    return None


def run_preflight(
    app_root: Path | None = None,
    *,
    require_webview2: bool = True,
    notify_gui: bool = True,
    warn_disk_mb: float = 500.0,
    block_disk_mb: float = 50.0,
    on_stage: Callable[[str], None] | None = None,
) -> PreflightReport:
    """
    Execute all desktop preflight checks, write `logs/launcher_boot.log`,
    and raise `PreflightCheckError` (showing `MessageBoxW` when `notify_gui=True`) on failure.
    """
    root = resolve_app_root(app_root)
    data_dir = root / "data"
    logs_dir = root / "logs"
    warnings: list[str] = []

    try:
        if on_stage is not None:
            on_stage("preflight")
        # 1. Directory write permissions (`data/` first, then `logs/`)
        check_directory_writable(data_dir)
        check_directory_writable(logs_dir)
        boot_log = write_boot_log(root, f"Preflight started (APP_ROOT={root})")

        # 2. Disk space verification
        free_mb, disk_warn = check_disk_space(
            root, warn_mb=warn_disk_mb, min_block_mb=block_disk_mb
        )
        if disk_warn:
            warnings.append(disk_warn)
            write_boot_log(root, disk_warn, level="WARNING")

        # 3. WebView2 Runtime detection
        wv2_ver = check_webview2_runtime()
        if require_webview2 and not wv2_ver:
            raise PreflightCheckError(
                _pf_text(
                    "未检测到 Microsoft Edge WebView2 Runtime，桌面窗口无法启动。\n\n"
                    "请访问微软官方页面下载安装 Evergreen Bootstrapper（免费轻量组件）：\n"
                    "https://developer.microsoft.com/microsoft-edge/webview2/\n\n"
                    "安装完成后重新双击 MIE_Launcher.exe 即可。",
                    "未偵測到 Microsoft Edge WebView2 Runtime，桌面視窗無法啟動。\n\n"
                    "請前往微軟官方頁面下載安裝 Evergreen Bootstrapper：\n"
                    "https://developer.microsoft.com/microsoft-edge/webview2/\n\n"
                    "安裝完成後重新開啟 MIE_Launcher.exe 即可。",
                    "Microsoft Edge WebView2 Runtime was not detected.\n\n"
                    "Download and install the Evergreen Bootstrapper from:\n"
                    "https://developer.microsoft.com/microsoft-edge/webview2/\n\n"
                    "Then relaunch MIE_Launcher.exe.",
                ),
                title=_pf_text(
                    "缺少 WebView2 运行时组件",
                    "缺少 WebView2 執行階段元件",
                    "Missing WebView2 Runtime",
                ),
            )

        # 4. Primary monitor physical resolution & DPI scaling
        monitor = detect_primary_monitor_metrics()
        write_boot_log(
            root,
            (
                f"Preflight OK: free_disk={free_mb:.1f}MB webview2={wv2_ver or 'none'} "
                f"screen={monitor.screen_width}x{monitor.screen_height} "
                f"work={monitor.work_width}x{monitor.work_height} "
                f"dpi_scale={monitor.dpi_scale:.2f}"
            ),
        )
        return PreflightReport(
            app_root=root,
            data_dir=data_dir,
            logs_dir=logs_dir,
            boot_log_path=boot_log,
            free_disk_mb=free_mb,
            webview2_version=wv2_ver,
            monitor=monitor,
            warnings=tuple(warnings),
        )
    except PreflightCheckError as exc:
        with contextlib.suppress(Exception):
            write_boot_log(root, f"{exc.title}: {exc}", level="ERROR")
        if notify_gui:
            show_fatal_error_dialog(exc.title, str(exc))
        raise
