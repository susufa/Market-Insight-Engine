"""
desktop/single_instance.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Windows single-instance named mutex guard + foreground focus activation helper.
"""

from __future__ import annotations

import contextlib
import ctypes
import sys
from ctypes import wintypes
from typing import Any

_ERROR_ALREADY_EXISTS = 183
_SW_SHOW = 5
_SW_RESTORE = 9


def _configure_kernel32_signatures() -> Any:
    """Declare explicit Win64 argtypes/restype for kernel32 mutex APIs (DSK-01)."""
    kernel32 = ctypes.windll.kernel32
    if hasattr(kernel32.CreateMutexW, "argtypes"):
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
    if hasattr(kernel32.GetLastError, "argtypes"):
        kernel32.GetLastError.argtypes = []
        kernel32.GetLastError.restype = wintypes.DWORD
    if hasattr(kernel32.CloseHandle, "argtypes"):
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _configure_user32_signatures() -> Any:
    """Declare explicit Win64 argtypes/restype for user32 window activation APIs (DSK-01)."""
    user32 = ctypes.windll.user32
    if hasattr(user32.FindWindowW, "argtypes"):
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
    if hasattr(user32.IsIconic, "argtypes"):
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
    if hasattr(user32.ShowWindow, "argtypes"):
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
    if hasattr(user32.SetForegroundWindow, "argtypes"):
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
    return user32


class SingleInstanceGuard:
    """
    Ensure only one MIE Desktop instance owns SQLite WAL & background tasks.
    When a second instance launches, restores/focuses the existing window and exits cleanly.
    """

    def __init__(
        self, mutex_name: str = r"Local\MarketInsightEngine_Desktop_SingleInstance"
    ) -> None:
        self.mutex_name = mutex_name
        self._handle: int = 0
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        """Acquire the named Windows mutex; returns False if another instance holds it."""
        if sys.platform != "win32":
            self._acquired = True
            return True

        kernel32 = _configure_kernel32_signatures()
        handle = int(kernel32.CreateMutexW(None, False, self.mutex_name) or 0)
        if handle == 0:
            self._acquired = False
            return False

        last_err = int(kernel32.GetLastError())
        self._handle = handle
        if last_err == _ERROR_ALREADY_EXISTS:
            self._acquired = False
            self.release()
            return False

        self._acquired = True
        return True

    def focus_existing_window(self, window_title: str) -> bool:
        """Locate an existing MIE Desktop HWND by title and bring it to foreground."""
        if sys.platform != "win32" or not window_title:
            return False

        user32 = _configure_user32_signatures()
        hwnd = int(user32.FindWindowW(None, window_title) or 0)
        if not hwnd:
            return False
        with contextlib.suppress(Exception):
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, _SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, _SW_SHOW)
            user32.SetForegroundWindow(hwnd)
        return True

    def release(self) -> None:
        """Release and close the Windows mutex handle idempotently."""
        if sys.platform == "win32" and self._handle:
            with contextlib.suppress(Exception):
                kernel32 = _configure_kernel32_signatures()
                kernel32.CloseHandle(wintypes.HANDLE(self._handle))
        self._handle = 0
        self._acquired = False
