"""
desktop/single_instance.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Windows single-instance named mutex guard + foreground focus activation helper.
"""

from __future__ import annotations

import contextlib
import ctypes
import sys

_ERROR_ALREADY_EXISTS = 183
_SW_RESTORE = 9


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

        kernel32 = ctypes.windll.kernel32
        handle = int(kernel32.CreateMutexW(None, False, self.mutex_name))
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

        user32 = ctypes.windll.user32
        hwnd = int(user32.FindWindowW(None, window_title))
        if not hwnd:
            return False
        with contextlib.suppress(Exception):
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, _SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, _SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
        return True

    def release(self) -> None:
        """Release and close the Windows mutex handle idempotently."""
        if sys.platform == "win32" and self._handle:
            with contextlib.suppress(Exception):
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._handle))
        self._handle = 0
        self._acquired = False
