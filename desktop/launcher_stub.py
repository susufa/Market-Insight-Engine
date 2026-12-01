"""
desktop/launcher_stub.py
~~~~~~~~~~~~~~~~~~~~~~~~
Ultra-thin portable launcher stub (`MIE_Launcher.exe` entrypoint).

STRICT STANDARD-LIBRARY ONLY:
- Zero imports from `src/`, `desktop/`, `config/`, or third-party wheels.
- Keeps compiled `MIE_Launcher.exe` lightweight while loading external plaintext
  `src/`, `desktop/`, `config/`, and `web/dist/` on disk so updates never require
  recompiling the `.exe` launcher.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

_MB_ICONERROR = 0x00000010
_CREATE_NO_WINDOW = 0x08000000


def resolve_stub_app_root(
    executable: str | Path | None = None,
    *,
    frozen: bool | None = None,
) -> Path:
    """Resolve `APP_ROOT` whether running frozen via PyInstaller or directly from source."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        exe_path = Path(executable) if executable is not None else Path(sys.executable)
        return exe_path.expanduser().resolve().parent
    return Path(__file__).resolve().parent.parent


def validate_external_tree(app_root: Path) -> list[str]:
    """Verify external plaintext `src/`, `desktop/`, and `web/dist/` directories exist."""
    required: tuple[tuple[str, Path], ...] = (
        ("src/", app_root / "src"),
        ("desktop/", app_root / "desktop"),
        ("web/dist/", app_root / "web" / "dist"),
    )
    return [label for label, target in required if not target.is_dir()]


def resolve_python_runtime(app_root: Path, *, prefer_console: bool = False) -> Path | None:
    """
    Locate external Python runtime strictly in priority order:
    1. Portable embeddable runtime (`runtime/python-embed/pythonw.exe` or `python.exe`)
    2. Development virtual environment (`.cache/.venv/Scripts/pythonw.exe` or `python.exe`)
    """
    primary_name = "python.exe" if prefer_console else "pythonw.exe"
    fallback_name = "python.exe"

    candidates = [
        app_root / "runtime" / "python-embed" / primary_name,
        app_root / "runtime" / "python-embed" / fallback_name,
        app_root / ".cache" / ".venv" / "Scripts" / primary_name,
        app_root / ".cache" / ".venv" / "Scripts" / fallback_name,
        app_root / ".cache" / ".venv" / "bin" / "python",
    ]
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file():
            return candidate
    return None


def build_launch_env(
    app_root: Path,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Inject `MIE_APP_ROOT` and external `PYTHONPATH` (`APP_ROOT` & `APP_ROOT/src`)."""
    env = dict(os.environ if base_env is None else base_env)
    env["MIE_APP_ROOT"] = str(app_root)
    existing_pp = env.get("PYTHONPATH", "").strip()
    parts = [str(app_root), str(app_root / "src")]
    if existing_pp:
        parts.append(existing_pp)
    # Preserve order while deduplicating identical entries
    deduped = list(dict.fromkeys(parts))
    env["PYTHONPATH"] = os.pathsep.join(deduped)
    return env


def _append_boot_log(app_root: Path, message: str, *, level: str = "INFO") -> None:
    with contextlib.suppress(Exception):
        logs_dir = app_root / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
        line = f"[{ts}] [{level}] [stub] {message.replace(chr(10), ' | ')}\n"
        with (logs_dir / "launcher_boot.log").open("a", encoding="utf-8") as fh:
            fh.write(line)


def _show_error_box(title: str, message: str) -> None:
    if sys.platform != "win32":
        sys.stderr.write(f"{title}: {message}\n")
        return
    with contextlib.suppress(Exception):
        ctypes.windll.user32.MessageBoxW(0, str(message), str(title), _MB_ICONERROR)


def main(argv: list[str] | None = None) -> int:
    """Thin launcher entry: verify external workspace & spawn `pythonw -m desktop.launcher`."""
    passthrough = list(sys.argv[1:] if argv is None else argv)
    app_root = resolve_stub_app_root()

    missing = validate_external_tree(app_root)
    if missing:
        msg = (
            "检测到便携运行目录缺失必要组件：\n"
            + ", ".join(missing)
            + f"\n\n应用根目录：{app_root}\n请重新解压完整便携包或检查目录结构。"
        )
        _append_boot_log(app_root, msg, level="ERROR")
        _show_error_box("Market Insight Engine 目录不完整", msg)
        return 2

    prefer_console = any(
        flag in passthrough for flag in ("--self-test", "--web-only", "-h", "--help")
    )
    runtime = resolve_python_runtime(app_root, prefer_console=prefer_console)
    if runtime is None:
        msg = (
            "未找到内置 Python 运行时：\n"
            f"- {app_root / 'runtime' / 'python-embed' / 'pythonw.exe'}\n"
            f"- {app_root / '.cache' / '.venv' / 'Scripts' / 'pythonw.exe'}\n\n"
            "请确认 runtime/python-embed/ 完整或已创建 .cache/.venv。"
        )
        _append_boot_log(app_root, msg, level="ERROR")
        _show_error_box("未找到 Python 运行时", msg)
        return 3

    cmd = [str(runtime), "-m", "desktop.launcher", *passthrough]
    env = build_launch_env(app_root)
    _append_boot_log(app_root, f"Launching runtime={runtime} args={passthrough}")

    kwargs: dict[str, object] = {"cwd": str(app_root), "env": env}
    if sys.platform == "win32" and not prefer_console:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs["creationflags"] = _CREATE_NO_WINDOW
        kwargs["startupinfo"] = startupinfo
        kwargs["stdin"] = subprocess.DEVNULL
        kwargs["stdout"] = subprocess.DEVNULL
        kwargs["stderr"] = subprocess.DEVNULL

    try:
        completed = subprocess.run(cmd, check=False, **kwargs)  # type: ignore[call-overload]
        if completed.returncode != 0 and not prefer_console:
            _append_boot_log(
                app_root,
                f"Desktop process exited with non-zero code {completed.returncode}.",
                level="ERROR",
            )
            boot_log = app_root / "logs" / "launcher_boot.log"
            _show_error_box(
                "Market Insight Engine 异常退出",
                f"应用退出码为 {completed.returncode}。\n请查看日志：{boot_log}",
            )
        return int(completed.returncode)
    except Exception as exc:
        err_msg = f"无法拉起桌面主进程：\n{exc}\n\n目标解释器：{runtime}"
        _append_boot_log(app_root, err_msg, level="ERROR")
        _show_error_box("Market Insight Engine 启动失败", err_msg)
        return 1


if __name__ == "__main__":
    sys.exit(main())
