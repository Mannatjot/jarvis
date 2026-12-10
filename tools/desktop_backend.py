"""Windows UI Automation (pywinauto) and mouse/scroll (PyAutoGUI), on one worker thread.

Qwen is text-only, so it "sees" windows through UI Automation: titles, the names
of buttons, menus, tabs and list items, and the text of the document. It clicks
controls by name, not by pixel position.

PyAutoGUI's failsafe stays ON: slamming the mouse into a screen corner aborts any
mouse action with FailSafeException.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger(__name__)

# Control types a user would click.
CLICKABLE = {"Button", "MenuItem", "TabItem", "ListItem", "Hyperlink", "CheckBox", "RadioButton", "TreeItem",
             "SplitButton", "DataItem", "ComboBox", "Text", "Image", "Edit", "Document"}
_SKIP_NAMES = {"", "minimize", "maximize", "restore", "system", "close"}


@dataclass(frozen=True)
class WinInfo:
    handle: int
    title: str
    process: str       # lower-case exe name without .exe
    pid: int


@dataclass(frozen=True)
class Control:
    name: str
    control_type: str


@dataclass
class ScreenState:
    window: WinInfo
    focused: str = ""
    controls: list[Control] = field(default_factory=list)
    text: str = ""


@dataclass(frozen=True)
class Resolved:
    """What a click would actually hit."""
    window: WinInfo
    control: Control | None
    candidates: tuple[str, ...] = ()


class StopRequested(Exception):
    pass


def _process_name(pid: int) -> str:
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        return Path(buf.value).stem.lower() if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(h)


def _init_thread() -> None:
    import comtypes
    comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)


class DesktopBackend:
    """Blocking UIA work runs on a single COM thread; the async methods are what tools call."""

    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="desktop", initializer=_init_thread)
        self.stop_event = threading.Event()
        self.own_pid = os.getpid()

    async def _run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------ async API

    async def windows(self) -> list[WinInfo]:
        return await self._run(self._windows)

    async def find_window(self, name: str | None) -> WinInfo | None:
        return await self._run(self._find_window, name)

    async def describe(self, win: WinInfo, max_controls: int = 40, max_text: int = 1500) -> ScreenState:
        return await self._run(self._describe, win, max_controls, max_text)

    async def resolve(self, win: WinInfo, name: str) -> Resolved:
        return await self._run(self._resolve, win, name)

    async def click(self, win: WinInfo, name: str, mode: Literal["click", "double", "right"]) -> Resolved:
        return await self._run(self._click, win, name, mode)

    async def scroll(self, win: WinInfo, direction: Literal["up", "down"], amount: int) -> None:
        await self._run(self._scroll, win, direction, amount)

    async def mouse(self, action: Literal["move", "click", "double", "right"], x: int | None, y: int | None) -> None:
        await self._run(self._mouse, action, x, y)

    async def window_at(self, x: int | None, y: int | None) -> WinInfo | None:
        return await self._run(self._window_at, x, y)

    async def screen_size(self) -> tuple[int, int]:
        return await self._run(self._screen_size)

    async def document_text(self, win: WinInfo) -> str | None:
        return await self._run(self._document_text, win)

    # ------------------------------------------------------------ worker-thread code

    def _desktop(self):
        from pywinauto import Desktop
        return Desktop(backend="uia")

    def _info(self, w) -> WinInfo:
        ei = w.element_info
        return WinInfo(int(ei.handle or 0), w.window_text() or "", _process_name(ei.process_id), int(ei.process_id))

    def _windows(self) -> list[WinInfo]:
        out = []
        for w in self._desktop().windows():
            try:
                if w.is_visible() and w.window_text() and w.element_info.control_type == "Window":
                    out.append(self._info(w))
            except Exception:                         # windows come and go
                continue
        return out                                    # top of the z-order first

    def _find_window(self, name: str | None) -> WinInfo | None:
        from tools.foreground import TERMINALS
        wins = self._windows()
        if not name:
            # the window the user is working in: skip terminals (JARVIS itself may run in one) and our own
            for w in wins:
                if w.process not in TERMINALS and w.pid != self.own_pid:
                    return w
            return None
        n = name.lower().strip()
        n = re.sub(r"\s+(app|window|application)$", "", n)
        for test in (lambda w: w.process == n.replace(" ", ""),
                     lambda w: w.title.lower() == n,
                     lambda w: w.title.lower().endswith(f" - {n}") or w.title.lower().startswith(f"{n} - "),
                     lambda w: n in w.title.lower(),
                     lambda w: n.replace(" ", "") in w.process):
            for w in wins:
                if test(w):
                    return w
        return None

    def _wrapper(self, win: WinInfo):
        from pywinauto.controls.uiawrapper import UIAWrapper
        from pywinauto.uia_element_info import UIAElementInfo
        return UIAWrapper(UIAElementInfo(win.handle))

    def _elements(self, win: WinInfo):
        w = self._wrapper(win)
        for e in w.descendants():
            try:
                ei = e.element_info
                if ei.visible and ei.enabled:
                    yield e, ei
            except Exception:
                continue

    def _describe(self, win: WinInfo, max_controls: int, max_text: int) -> ScreenState:
        state = ScreenState(win)
        seen: set[tuple[str, str]] = set()
        for e, ei in self._elements(win):
            ct, name = ei.control_type, (ei.name or "").strip()
            if ct in ("Document", "Edit") and not state.text:
                if getattr(ei, "is_password", False) or _is_password(e):
                    continue
                state.text = _text_of(e)[:max_text]
            if ct in CLICKABLE and ct not in ("Text", "Image") and name.lower() not in _SKIP_NAMES:
                key = (ct, name)
                if key not in seen and len(state.controls) < max_controls:
                    seen.add(key)
                    state.controls.append(Control(name[:60], ct))
        try:
            from pywinauto.uia_defines import IUIA
            f = IUIA().iuia.GetFocusedElement()
            state.focused = (f.CurrentName or "")[:60]
        except Exception:
            pass
        return state

    def _match(self, win: WinInfo, name: str):
        want = name.lower().strip()
        want = re.sub(r"\s+(button|tab|menu|link|icon|option|item)$", "", want)
        best: list[tuple[int, Any, Any]] = []
        names: list[str] = []
        for e, ei in self._elements(win):
            if ei.control_type not in CLICKABLE:
                continue
            n = (ei.name or "").strip()
            low = n.lower()
            if not low or low in _SKIP_NAMES:
                continue
            names.append(n)
            base = re.sub(r"\s*\(.*?\)\s*$", "", low)          # "bold (ctrl+b)" -> "bold"
            rank = 0 if want in (low, base) else 1 if low.startswith(want) or base.startswith(want) else \
                2 if re.search(rf"\b{re.escape(want)}\b", low) else None
            if rank is not None:
                best.append((rank, e, ei))
        best.sort(key=lambda t: t[0])
        return best, names

    def _resolve(self, win: WinInfo, name: str) -> Resolved:
        best, names = self._match(win, name)
        if not best:
            close = [n for n in names if any(w in n.lower() for w in name.lower().split())][:5]
            return Resolved(win, None, tuple(close or names[:8]))
        _, _, ei = best[0]
        return Resolved(win, Control((ei.name or "").strip(), ei.control_type))

    def _click(self, win: WinInfo, name: str, mode: str) -> Resolved:
        self._check_stop()
        best, names = self._match(win, name)
        if not best:
            return Resolved(win, None, tuple(names[:8]))
        _, e, ei = best[0]
        target = Resolved(win, Control((ei.name or "").strip(), ei.control_type))
        if mode == "click":
            for how in ("invoke", "select", "toggle"):
                try:
                    getattr(e, how)()
                    return target
                except Exception:
                    continue
        self._focus(win)
        self._check_stop()
        if mode == "double":
            e.click_input(double=True)
        elif mode == "right":
            e.click_input(button="right")
        else:
            e.click_input()
        return target

    def _focus(self, win: WinInfo) -> None:
        try:
            self._wrapper(win).set_focus()
        except Exception as ex:
            log.debug("set_focus failed: %s", ex)

    def _scroll(self, win: WinInfo, direction: str, amount: int) -> str:
        """Scroll the biggest scrollable area with UI Automation (works in the background and no
        matter which control has focus); if nothing offers that, use the mouse wheel."""
        self._check_stop()
        best, area = None, 0
        for e, ei in self._elements(win):
            try:
                if not e.iface_scroll.CurrentVerticallyScrollable:
                    continue
                r = ei.rectangle
                a = max(0, r.right - r.left) * max(0, r.bottom - r.top)
                if a > area:
                    best, area = e, a
            except Exception:
                continue
        if best is not None:
            try:
                best.scroll(direction, "line", 3 * amount)
                return "uia"
            except Exception as ex:
                log.debug("UIA scroll failed, using the wheel: %s", ex)
        import pyautogui
        r = self._wrapper(win).rectangle()
        self._focus(win)
        x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        pyautogui.scroll(5 * amount * (1 if direction == "up" else -1), x=x, y=y)
        return "wheel"

    def _mouse(self, action: str, x: int | None, y: int | None) -> None:
        import pyautogui
        self._check_stop()
        if action == "move":
            pyautogui.moveTo(x, y, duration=0.2)
        elif action == "click":
            pyautogui.click(x, y)
        elif action == "double":
            pyautogui.doubleClick(x, y)
        elif action == "right":
            pyautogui.rightClick(x, y)

    def _window_at(self, x: int | None, y: int | None) -> WinInfo | None:
        import ctypes
        from ctypes import wintypes
        import pyautogui
        if x is None or y is None:
            x, y = pyautogui.position()
        user32 = ctypes.windll.user32
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        hwnd = user32.GetAncestor(hwnd, 2) if hwnd else 0          # GA_ROOT: the top-level window
        if not hwnd:
            return None
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return WinInfo(int(hwnd), buf.value, _process_name(pid.value), int(pid.value))

    def _screen_size(self) -> tuple[int, int]:
        import pyautogui
        s = pyautogui.size()
        return int(s.width), int(s.height)

    def _document_text(self, win: WinInfo) -> str | None:
        for e, ei in self._elements(win):
            if ei.control_type in ("Document", "Edit") and not _is_password(e):
                return _text_of(e)
        return None

    def _check_stop(self) -> None:
        if self.stop_event.is_set():
            raise StopRequested()


def _text_of(e) -> str:
    """The contents of an edit box or document (not its label)."""
    for read in (lambda: e.iface_value.CurrentValue,
                 lambda: e.iface_text.DocumentRange.GetText(-1),
                 lambda: e.window_text()):
        try:
            v = read()
            if v is not None:
                return str(v)
        except Exception:
            continue
    return ""


def _is_password(e) -> bool:
    try:
        return bool(e.element_info.element.CurrentIsPassword)
    except Exception:
        return False
