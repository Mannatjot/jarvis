"""A visible Windows Yes/No dialog for approvals that voice can never give.

Uses the system MessageBox (no extra packages). The dialog stays on top, defaults
to "No", and answers "No" by itself after `timeout_s` seconds, so an unattended
PC never approves anything.
"""

from __future__ import annotations

import ctypes
import sys

IDYES = 6
_MB_YESNO = 0x4
_MB_ICONWARNING = 0x30
_MB_DEFBUTTON2 = 0x100
_MB_SYSTEMMODAL = 0x1000
_MB_SETFOREGROUND = 0x10000
_MB_TOPMOST = 0x40000


def ask_yes_no(title: str, message: str, timeout_s: int = 60) -> bool:
    """Blocks until the user clicks, or until the timeout (counts as No)."""
    if sys.platform != "win32":
        return False
    flags = _MB_YESNO | _MB_ICONWARNING | _MB_DEFBUTTON2 | _MB_SYSTEMMODAL | _MB_SETFOREGROUND | _MB_TOPMOST
    user32 = ctypes.windll.user32
    box = getattr(user32, "MessageBoxTimeoutW", None)   # undocumented but present since XP
    if box is not None:
        box.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint,
                        ctypes.c_ushort, ctypes.c_uint]
        box.restype = ctypes.c_int
        return box(None, message, title, flags, 0, max(1, timeout_s) * 1000) == IDYES
    return user32.MessageBoxW(None, message, title, flags) == IDYES
