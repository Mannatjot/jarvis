"""What window is in front: used to check where keystrokes would land."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

# Windows where typed text can run commands.
TERMINALS = {"cmd", "powershell", "pwsh", "windowsterminal", "wt", "conhost", "openconsole", "wsl", "bash",
             "mintty", "ubuntu", "python", "py", "pythonw", "powershell_ise", "git-bash", "wezterm-gui",
             "alacritty", "anaconda prompt"}
TERMINAL_WORDS = ("terminal", "powershell", "command prompt", "cmd", "wsl", "bash", "console", "shell", "prompt")


@dataclass(frozen=True)
class Window:
    title: str
    process: str      # lower-case exe name without .exe, "" if unknown


def foreground() -> Window:
    if sys.platform != "win32":
        return Window("", "")
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    name = ""
    h = kernel32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            size = wintypes.DWORD(1024)
            path = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                name = Path(path.value).stem.lower()
        finally:
            kernel32.CloseHandle(h)
    return Window(buf.value, name)


def is_terminal_window(w: Window) -> bool:
    return w.process in TERMINALS


def is_terminal_name(app_name: str) -> bool:
    n = app_name.lower().strip()
    return n in TERMINALS or any(word in n for word in TERMINAL_WORDS)
