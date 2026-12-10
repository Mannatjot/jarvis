"""Emergency stop: a global hotkey (default Ctrl+Alt+Q) that works in any app.

Pressing it cancels the running request (model call or tool), stops speech and
makes desktop actions refuse to start. The PyAutoGUI failsafe (mouse into a
screen corner) is a second, independent stop for mouse actions.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes

log = logging.getLogger(__name__)

_MODS = {"ctrl": 0x2, "control": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8}
_NAMED_KEYS = {"pause": 0x13, "escape": 0x1B, "esc": 0x1B, "end": 0x23, "home": 0x24, "space": 0x20,
               "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "scrolllock": 0x91}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012


def parse_hotkey(text: str) -> tuple[int, int]:
    """'ctrl+alt+q' -> (modifiers, virtual key code)."""
    parts = [p.strip().lower() for p in text.replace("-", "+").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    *mods, key = parts
    m = 0
    for p in mods:
        if p not in _MODS:
            raise ValueError(f"unknown modifier {p!r}")
        m |= _MODS[p]
    if len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key in _NAMED_KEYS:
        vk = _NAMED_KEYS[key]
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x6F + int(key[1:])
    else:
        raise ValueError(f"unknown key {key!r}")
    if m == 0 and vk not in (0x13, 0x91):
        raise ValueError("use at least one of ctrl/alt/shift/win, so it isn't pressed by accident")
    return m, vk


class HotkeyListener:
    def __init__(self, hotkey: str, on_press: Callable[[], None]):
        self.mods, self.vk = parse_hotkey(hotkey)
        self.hotkey = hotkey
        self.on_press = on_press
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self.registered = threading.Event()
        self.failed = threading.Event()

    def start(self) -> bool:
        """Returns False if Windows refused the hotkey (another app owns it)."""
        if sys.platform != "win32":
            return False
        self._thread = threading.Thread(target=self._loop, name="emergency-stop", daemon=True)
        self._thread.start()
        while not (self.registered.is_set() or self.failed.is_set()):
            self.registered.wait(0.05)
        return self.registered.is_set()

    def stop(self) -> None:
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _loop(self) -> None:
        user32 = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, 1, self.mods | MOD_NOREPEAT, self.vk):
            log.warning("could not register the emergency stop hotkey %s", self.hotkey)
            self.failed.set()
            return
        self.registered.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    log.warning("EMERGENCY STOP pressed")
                    try:
                        self.on_press()
                    except Exception:
                        log.exception("emergency stop handler failed")
        finally:
            user32.UnregisterHotKey(None, 1)
