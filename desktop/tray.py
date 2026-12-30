"""
desktop/tray.py
~~~~~~~~~~~~~~~
Zero-dependency Windows System Tray (`Shell_NotifyIconW`) + coalesced native balloon
notifications (`NIF_INFO`) eliminating cold-start `powershell.exe` subprocess spikes.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("desktop.tray")

_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_COMMAND = 0x0111
_WM_USER = 0x0400
_WM_TRAYICON = _WM_USER + 20
_WM_QUIT_TRAY = _WM_USER + 21
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002

_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004
_NIF_INFO = 0x00000010
_NIIF_INFO = 0x00000001

_MF_STRING = 0x00000000
_MF_SEPARATOR = 0x00000800
_TPM_LEFTALIGN = 0x0000
_TPM_BOTTOMALIGN = 0x0020
_TPM_RETURNCMD = 0x0100
_TPM_RIGHTBUTTON = 0x0002

_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010
_IDI_APPLICATION = 32512

_CMD_SHOW = 1001
_CMD_QUIT = 1002
_TRAY_ICON_ID = 1


@dataclass(frozen=True, slots=True)
class QueuedNotification:
    title: str
    message: str
    symbol: str | None = None
    created_at: float = 0.0


def _truncate_utf16(text: str, max_units: int) -> str:
    """Truncate text cleanly to <= `max_units` UTF-16 code units without splitting surrogates."""
    if max_units <= 0 or not text:
        return ""
    units = 0
    out: list[str] = []
    for ch in text:
        ch_units = 2 if ord(ch) > 0xFFFF else 1
        if units + ch_units > max_units:
            break
        out.append(ch)
        units += ch_units
    return "".join(out)


def format_coalesced_notification(
    items: list[QueuedNotification],
    *,
    locale: str = "zh-CN",
) -> tuple[str, str]:
    """Merge 1..N notifications into a concise native balloon `(title, body)` pair."""
    if not items:
        return ("Market Insight Engine", "")
    if len(items) == 1:
        it = items[0]
        prefix = f"[{it.symbol.upper()}] " if it.symbol else ""
        title = _truncate_utf16(f"{prefix}{it.title}".strip(), 63) or "Market Insight Engine"
        body = _truncate_utf16((it.message or "").strip(), 255)
        return (title, body)

    uniq_syms: list[str] = []
    for it in items:
        if it.symbol:
            s = it.symbol.upper()
            if s not in uniq_syms:
                uniq_syms.append(s)
    loc = locale.lower()
    if loc.startswith("en"):
        title = _truncate_utf16(f"Market Insight Engine · {len(items)} alerts", 63)
        more_tpl = "…{n} more"
        open_p, close_p = " (", ")"
    elif "tw" in loc or "hk" in loc or "hant" in loc:
        title = _truncate_utf16(f"Market Insight Engine · {len(items)} 則提醒", 63)
        more_tpl = "…另 {n} 則"
        open_p, close_p = "（", "）"
    else:
        title = _truncate_utf16(f"Market Insight Engine · {len(items)} 条提醒", 63)
        more_tpl = "…另 {n} 条"
        open_p, close_p = "（", "）"
    lines: list[str] = []
    for it in items[:3]:
        sym = f"{it.symbol.upper()} " if it.symbol else ""
        snippet = (it.title or it.message or "").strip().replace("\n", " ")[:48]
        lines.append(f"• {sym}{snippet}".strip())
    if len(items) > 3:
        extra = more_tpl.format(n=len(items) - 3)
        if uniq_syms:
            extra += f"{open_p}{', '.join(uniq_syms[:3])}{close_p}"
        lines.append(extra)
    return (title, _truncate_utf16("\n".join(lines), 255))


class NotificationCoalescer:
    """Debounces and merges burst alert notifications before invoking a lightweight sink."""

    def __init__(
        self,
        dispatch_fn: Callable[[str, str], bool],
        *,
        debounce_seconds: float = 1.2,
        max_batch: int = 20,
        locale: str = "zh-CN",
    ) -> None:
        self._dispatch_fn = dispatch_fn
        self._debounce_seconds = max(0.05, float(debounce_seconds))
        self._max_batch = max(1, int(max_batch))
        self._locale = locale
        self._lock = threading.Lock()
        self._pending: list[QueuedNotification] = []
        self._timer: threading.Timer | None = None
        self._closed = False

    def enqueue(self, title: str, message: str, symbol: str | None = None) -> int:
        """Queue a notification and schedule a debounced flush; returns pending batch size."""
        item = QueuedNotification(
            title=str(title or "Market Insight Engine").strip(),
            message=str(message or "").strip(),
            symbol=(str(symbol).strip().upper() if symbol else None),
            created_at=time.monotonic(),
        )
        flush_now = False
        with self._lock:
            if self._closed:
                return 0
            self._pending.append(item)
            count = len(self._pending)
            if count >= self._max_batch:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                flush_now = True
            elif self._timer is None:
                timer = threading.Timer(self._debounce_seconds, self.flush)
                timer.daemon = True
                self._timer = timer
                timer.start()
        if flush_now:
            self.flush()
        return count

    def flush(self) -> bool:
        """Immediately emit all pending notifications as a single merged message."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if not self._pending:
                return False
            batch = self._pending
            self._pending = []
        title, body = format_coalesced_notification(batch, locale=self._locale)
        try:
            return bool(self._dispatch_fn(title, body))
        except Exception as exc:
            logger.warning("Notification dispatch failed: %s", exc)
            return False

    def stop(self) -> None:
        """Cancel pending debounce timers cleanly during shutdown."""
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._pending.clear()


if sys.platform == "win32":
    from ctypes import wintypes

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
        ]

    _WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    def _configure_win32_tray_signatures() -> tuple[Any, Any, Any]:
        """Declare explicit Win64 argtypes/restype to prevent HANDLE/HWND truncation (DSK-01)."""
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.PostMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPVOID]
        user32.LoadIconW.restype = wintypes.HICON
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR
        ]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        user32.SetMenuDefaultItem.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
        ]
        user32.TrackPopupMenu.restype = wintypes.BOOL
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
        return user32, kernel32, shell32


class SystemTrayController:
    """
    Lightweight Win32 system tray icon controller with Show/Quit menu and native
    `NIF_INFO` balloon notifications. Gracefully degrades to a no-op outside Windows.
    """

    def __init__(
        self,
        *,
        tooltip: str = "Market Insight Engine",
        icon_path: Path | None = None,
        on_show: Callable[[], None],
        on_quit: Callable[[], None],
        locale: str = "zh-CN",
    ) -> None:
        self._tooltip = tooltip[:127]
        self._icon_path = icon_path
        self._on_show = on_show
        self._on_quit = on_quit
        self._locale = locale
        self._hwnd: int = 0
        self._hicon: int = 0
        self._hicon_owned: bool = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._started = False
        self._active = False
        self._wndproc_ref: Any = None
        self._lock = threading.Lock()
        self._coalescer = NotificationCoalescer(
            self._send_balloon_immediate,
            debounce_seconds=1.2,
            locale=locale,
        )

    @property
    def available(self) -> bool:
        return sys.platform == "win32"

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._active and self._hwnd > 0

    def _menu_labels(self) -> tuple[str, str]:
        loc = self._locale.lower()
        if loc.startswith("en"):
            return ("Show Window", "Quit & Stop Engine")
        if "tw" in loc or "hk" in loc or "hant" in loc:
            return ("顯示主視窗", "結束並停止服務")
        return ("显示主窗口", "退出并停止服务")

    def start(self, *, timeout_seconds: float = 2.0) -> bool:
        """Start the hidden Win32 message window and register the tray icon."""
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._started:
                return self._active
            self._started = True
            self._ready.clear()
            thread = threading.Thread(
                target=self._run_message_loop,
                name="mie-tray-loop",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        return self._ready.wait(timeout=timeout_seconds) and self._active

    def stop(self) -> None:
        """Remove tray icon, stop notification coalescer, and exit Win32 message loop."""
        self._coalescer.stop()
        with self._lock:
            hwnd = self._hwnd
            thread = self._thread
            self._hwnd = 0
            self._active = False
            self._started = False
            self._thread = None
        if sys.platform == "win32" and hwnd:
            with contextlib.suppress(Exception):
                ctypes.windll.user32.PostMessageW(hwnd, _WM_QUIT_TRAY, 0, 0)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def notify(self, title: str, message: str, symbol: str | None = None) -> dict[str, Any]:
        """Queue a lightweight coalesced Win32 tray balloon notification."""
        if not self.is_running:
            return {"ok": False, "sent": False, "reason": "tray_inactive"}
        pending = self._coalescer.enqueue(title, message, symbol=symbol)
        return {
            "ok": pending > 0,
            "sent": pending > 0,
            "reason": "coalesced_balloon",
            "batched": pending,
        }

    def _send_balloon_immediate(self, title: str, message: str) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            hwnd = self._hwnd
            active = self._active
        if not hwnd or not active:
            return False
        try:
            _, _, shell32 = _configure_win32_tray_signatures()
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = _TRAY_ICON_ID
            nid.uFlags = _NIF_INFO | _NIF_TIP
            nid.szTip = _truncate_utf16(self._tooltip, 127)
            nid.szInfoTitle = _truncate_utf16(title, 63)
            nid.szInfo = _truncate_utf16(message, 255)
            nid.dwInfoFlags = _NIIF_INFO
            return bool(shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid)))
        except Exception as exc:
            logger.warning("Shell_NotifyIconW balloon failed: %s", exc)
            return False

    def _remove_icon(self, hwnd: int) -> None:
        with contextlib.suppress(Exception):
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = _TRAY_ICON_ID
            ctypes.windll.shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(nid))

    def _show_context_menu(self, hwnd: int) -> None:
        user32 = ctypes.windll.user32
        show_lbl, quit_lbl = self._menu_labels()
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, _MF_STRING, _CMD_SHOW, show_lbl)
            user32.AppendMenuW(menu, _MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, _MF_STRING, _CMD_QUIT, quit_lbl)
            with contextlib.suppress(Exception):
                user32.SetMenuDefaultItem(menu, _CMD_SHOW, 0)
            pt = _POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = int(
                user32.TrackPopupMenu(
                    menu,
                    _TPM_LEFTALIGN | _TPM_BOTTOMALIGN | _TPM_RETURNCMD | _TPM_RIGHTBUTTON,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
                or 0
            )
            if cmd == _CMD_SHOW:
                threading.Thread(target=self._on_show, name="mie-tray-show", daemon=True).start()
            elif cmd == _CMD_QUIT:
                threading.Thread(target=self._on_quit, name="mie-tray-quit", daemon=True).start()
        finally:
            user32.DestroyMenu(menu)

    def _run_message_loop(self) -> None:
        user32, kernel32, shell32 = _configure_win32_tray_signatures()
        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"MIE_TrayWindow_{id(self)}"

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_TRAYICON:
                ev = int(lparam) & 0xFFFF
                if ev in (_WM_LBUTTONDBLCLK, _WM_LBUTTONUP):
                    threading.Thread(
                        target=self._on_show, name="mie-tray-show", daemon=True
                    ).start()
                    return 0
                if ev == _WM_RBUTTONUP:
                    self._show_context_menu(hwnd)
                    return 0
            elif msg in (_WM_QUIT_TRAY, _WM_CLOSE):
                self._remove_icon(hwnd)
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == _WM_DESTROY:
                self._remove_icon(hwnd)
                user32.PostQuitMessage(0)
                return 0
            elif msg == _WM_COMMAND:
                cmd = int(wparam) & 0xFFFF
                if cmd == _CMD_SHOW:
                    threading.Thread(
                        target=self._on_show, name="mie-tray-show", daemon=True
                    ).start()
                    return 0
                if cmd == _CMD_QUIT:
                    threading.Thread(
                        target=self._on_quit, name="mie-tray-quit", daemon=True
                    ).start()
                    return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = _WNDPROC(_wnd_proc)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = int(
            user32.CreateWindowExW(
                0, class_name, class_name, 0, 0, 0, 0, 0, 0, 0, hinst, None
            )
            or 0
        )
        if not hwnd:
            self._ready.set()
            return

        hicon = 0
        hicon_owned = False
        if self._icon_path is not None and self._icon_path.is_file():
            with contextlib.suppress(Exception):
                hicon = int(
                    user32.LoadImageW(
                        None, str(self._icon_path), _IMAGE_ICON, 16, 16, _LR_LOADFROMFILE
                    )
                    or 0
                )
                if hicon:
                    hicon_owned = True
        if not hicon:
            with contextlib.suppress(Exception):
                hicon = int(user32.LoadIconW(0, ctypes.c_void_p(_IDI_APPLICATION)) or 0)

        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = _TRAY_ICON_ID
        nid.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
        nid.uCallbackMessage = _WM_TRAYICON
        nid.hIcon = hicon
        nid.szTip = _truncate_utf16(self._tooltip, 127)
        added = bool(shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)))
        if not added:
            logger.warning("Shell_NotifyIconW(NIM_ADD) failed for hwnd=%s", hwnd)
            if hicon_owned and hicon:
                with contextlib.suppress(Exception):
                    user32.DestroyIcon(hicon)
            user32.DestroyWindow(hwnd)
            self._ready.set()
            return

        with self._lock:
            self._hwnd = hwnd
            self._hicon = hicon
            self._hicon_owned = hicon_owned
            self._active = True
        self._ready.set()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._remove_icon(hwnd)
            with self._lock:
                self._active = False
                self._hwnd = 0
                old_hicon = self._hicon
                old_owned = self._hicon_owned
                self._hicon = 0
                self._hicon_owned = False
            if old_owned and old_hicon:
                with contextlib.suppress(Exception):
                    user32.DestroyIcon(old_hicon)
            with contextlib.suppress(Exception):
                user32.UnregisterClassW(class_name, hinst)
