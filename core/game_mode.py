"""Game mode: notice when a full-screen app (a game, a full-screen video) is in front, so JARVIS can keep
Qwen off the GPU while it is. Also: JARVIS's own CPU priority, below normal, so a game always wins.

Why: in the user's GTA session Qwen held 4.1 of the 6 GB of VRAM, GTA stuttered and Qwen took 47 s.
"""

from __future__ import annotations

import asyncio
import ctypes
import inspect
import logging
import os
from collections.abc import Callable
from ctypes import wintypes

log = logging.getLogger(__name__)

WS_CAPTION = 0x00C00000                     # a title bar: ordinary (even maximised) windows have one
_NOT_APPS = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}   # the desktop and taskbar


def is_fullscreen(rect: tuple[int, int, int, int], monitor: tuple[int, int, int, int], style: int) -> bool:
    """A window covering its whole monitor without a title bar: an exclusive or borderless full-screen app."""
    left, top, right, bottom = rect
    m_left, m_top, m_right, m_bottom = monitor
    covers = left <= m_left and top <= m_top and right >= m_right and bottom >= m_bottom
    return covers and (style & WS_CAPTION) != WS_CAPTION


def _process_name(pid: int) -> str:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    handle = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        k32.CloseHandle(handle)


def fullscreen_app_in_front() -> str | None:
    """The program name of the full-screen app in front (e.g. "GTA5.exe"), or None."""
    import win32api
    import win32con
    import win32gui
    import win32process
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd or win32gui.GetClassName(hwnd) in _NOT_APPS:
        return None
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    if pid == os.getpid():                                    # JARVIS's own panel
        return None
    monitor = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST))["Monitor"]
    if not is_fullscreen(win32gui.GetWindowRect(hwnd), monitor, win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)):
        return None
    return _process_name(pid) or win32gui.GetWindowText(hwnd) or "a full-screen app"


class GameWatch:
    """Checks every `every` seconds (a few microseconds each) and reports only changes."""

    def __init__(self, detector: Callable[[], str | None], on_change: Callable, every: float = 2.0):
        self.detector, self.on_change, self.every = detector, on_change, every
        self.current: str | None = None

    async def run(self) -> None:
        while True:
            try:
                name = self.detector()
            except Exception:                                 # a window closing mid-check, access denied...
                log.debug("game check failed", exc_info=True)
                name = None
            if name != self.current:
                self.current = name
                result = self.on_change(name)
                if inspect.isawaitable(result):
                    await result
            await asyncio.sleep(self.every)


def lower_priority() -> None:
    """Run JARVIS (and the PC helper it starts, which inherits it) below normal CPU priority."""
    import win32api
    import win32process
    win32process.SetPriorityClass(win32api.GetCurrentProcess(), win32process.BELOW_NORMAL_PRIORITY_CLASS)
