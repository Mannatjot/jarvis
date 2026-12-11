"""Desktop tools: see windows, click named controls, scroll, mouse, open files and folders.

Safety (checked live, just before each action, on what would REALLY be hit):
  - JARVIS's own windows (its approval dialogs!), sign-in and UAC prompts, the lock
    screen and Windows Security can never be clicked or scrolled            -> FORBIDDEN
  - Controls named like Delete, Send, Buy, Pay, Install, Yes, OK, Allow, ...  -> MANUAL (click a dialog)
  - Controls named Save, Close, Exit                                         -> CONFIRM
  - Clicking in a terminal, right-clicking in one (that pastes)              -> MANUAL
  - Double-clicking a file in File Explorer (opens/runs it)                  -> CONFIRM
  - Opening programs and scripts (.exe, .bat, .ps1, ...)                     -> MANUAL
Which tools the AI may use at all is in config/permissions.py.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator

from config.permissions import Risk
from core.tool_registry import Args, NoArgs, Tool, ToolResult
from tools.desktop_backend import DesktopBackend, ScreenState, StopRequested, WinInfo
from tools.foreground import TERMINALS

PROTECTED_PROCESSES = {"consent", "credentialuibroker", "lockapp", "logonui", "sechealthui", "securityhealthhost",
                       "useraccountcontrolsettings", "passwordonwakesettingflyout"}
PROTECTED_TITLES = {"jarvis", "windows security", "user account control"}

_MANUAL_WORDS = re.compile(
    r"\b(delete|remove|erase|trash|recycle|empty|wipe|format|uninstall|install|send|submit|post|publish|share|"
    r"buy|pay|purchase|order|checkout|check out|transfer|donate|subscribe|unsubscribe|sign ?out|log ?out|sign ?in|"
    r"log ?in|shut ?down|restart|reboot|run|allow|grant|accept|agree|confirm|yes|ok|okay|replace|overwrite|"
    r"don'?t save|discard|reset|end task|kill|terminate|permanently|clear|block|report|call|dial|reply|forward|"
    r"tweet|upload|download|apply|continue|proceed|approve|authori[sz]e|unlock|disable|turn off)\b")
_CONFIRM_WORDS = re.compile(r"\b(save|save as|close|exit|quit|move|rename|cut|paste)\b")
_RUNNABLE = {".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi",
             ".msp", ".scr", ".pif", ".lnk", ".reg", ".hta", ".cpl", ".jar", ".py", ".pyw", ".sh", ".appref-ms",
             ".url", ".application", ".msc", ".inf", ".dll", ".sys", ".gadget", ".iso", ".img", ".vhd", ".vhdx",
             # also run code or change the system when opened
             ".chm", ".rdp", ".msix", ".msixbundle", ".appx", ".appxbundle", ".appinstaller", ".diagcab",
             ".settingcontent-ms", ".search-ms", ".searchconnector-ms", ".library-ms", ".xll", ".xla", ".xlam",
             ".docm", ".dotm", ".xlsm", ".xltm", ".pptm", ".potm", ".ppam", ".ppsm", ".sldm", ".slk", ".ws", ".wsc",
             ".sct", ".iqy", ".cer", ".crt", ".der", ".p7b", ".pfx", ".msu", ".mst", ".accde", ".accdb", ".mdb",
             ".mde", ".theme", ".themepack", ".deskthemepack", ".scf", ".mof", ".ins", ".isp", ".job", ".xbap",
             ".vb", ".vbscript", ".psc1", ".ps1xml", ".cmdline", ".appref", ".website", ".desktop"}


# ---------------------------------------------------------------- argument schemas

class WindowArg(Args):
    window: str | None = Field(None, max_length=80, description="App or window title; leave out for the window in front")


class ClickArgs(Args):
    name: str = Field(min_length=1, max_length=80, description="The visible name of the button, menu, tab, link or item")
    window: str | None = Field(None, max_length=80, description="App or window title; leave out for the window in front")
    button: Literal["left", "double", "right"] = "left"


class ScrollArgs(Args):
    direction: Literal["up", "down"]
    amount: int = Field(3, ge=1, le=10, description="How far, 1 (a little) to 10 (a lot)")
    window: str | None = Field(None, max_length=80)


class MouseArgs(Args):
    action: Literal["move", "click", "double", "right"]
    x: int | None = Field(None, ge=0, le=20000)
    y: int | None = Field(None, ge=0, le=20000)


class PathArgs(Args):
    path: str = Field(min_length=2, max_length=400, description="A full path to a folder or file on this PC")

    @field_validator("path")
    @classmethod
    def _local(cls, v: str) -> str:
        v = os.path.expandvars(os.path.expanduser(v.strip().strip('"')))
        if v.startswith(("\\\\", "//")) or "://" in v:
            raise ValueError("only folders and files on this PC can be opened, not network or web paths")
        if not re.match(r"^[a-zA-Z]:[\\/]", v):
            raise ValueError("give a full path starting with a drive letter, like C:\\Users\\...")
        return str(Path(v))


# ---------------------------------------------------------------- helpers

def protected(w: WinInfo, own_pid: int) -> bool:
    return w.pid == own_pid or w.process in PROTECTED_PROCESSES or w.title.strip().lower() in PROTECTED_TITLES


def control_risk(name: str) -> tuple[Risk, str] | None:
    low = name.lower()
    if _MANUAL_WORDS.search(low):
        return Risk.MANUAL, f"The control is called “{name}”, which can change or send something for good."
    if _CONFIRM_WORDS.search(low):
        return Risk.CONFIRM, f"The control is called “{name}”."
    return None


def path_risk(p: Path) -> tuple[Risk, str] | None:
    if p.is_dir():
        return None
    name = p.name.rstrip(" .")                     # Windows ignores trailing dots and spaces: "x.exe." runs x.exe
    if ":" in name:                                # an alternate data stream ("x.exe::$DATA")
        return Risk.MANUAL, f"{p} names a hidden part of a file; opening it can run it."
    if Path(name).suffix.lower() in _RUNNABLE:
        return Risk.MANUAL, f"{p} is a program or script; opening it runs it."
    return Risk.CONFIRM, f"Open the file {p}."


def app_name(w: WinInfo) -> str:
    return w.process.replace("applicationframehost", "app") or "window"


def say_state(s: ScreenState, controls: int = 15, text: int = 300) -> str:
    parts = [f"In front: {s.window.title} ({app_name(s.window)})."]
    if s.focused:
        parts.append(f"Focused: {s.focused}.")
    if s.controls:
        parts.append("Controls: " + ", ".join(c.name for c in s.controls[:controls]) + ".")
    if s.text.strip():
        t = re.sub(r"\s+", " ", s.text).strip()
        parts.append(f"Text: “{t[:text]}{'…' if len(t) > text else ''}”")
    return " ".join(parts)


# ---------------------------------------------------------------- tools

def build_desktop_tools(desk: DesktopBackend) -> list[Tool]:

    async def target(name: str | None) -> WinInfo | None:
        return await desk.find_window(name)

    def missing(name: str | None) -> ToolResult:
        return ToolResult(False, f"{name} isn't open." if name else "There's no window to work with.")

    def guarded(fn):
        async def run(a):
            try:
                return await fn(a)
            except StopRequested:
                return ToolResult(False, "Stopped.")
            except Exception as e:
                if type(e).__name__ == "FailSafeException":
                    return ToolResult(False, "Stopped: the mouse hit a screen corner (the safety failsafe).")
                raise
        return run

    # ---------------- see

    async def list_windows(_: NoArgs) -> ToolResult:
        wins = [w for w in await desk.windows() if w.pid != desk.own_pid]
        if not wins:
            return ToolResult(True, "No windows are open.")
        shown = [f"{app_name(w)} ({w.title[:50]})" for w in wins[:12]]
        return ToolResult(True, "Open windows: " + "; ".join(shown) + ".",
                          {"windows": [w.__dict__ for w in wins]})

    async def read_screen(a: WindowArg) -> ToolResult:
        w = await target(a.window)
        if not w:
            return missing(a.window)
        if protected(w, desk.own_pid):
            return ToolResult(False, "I don't read that window.")
        s = await desk.describe(w)
        return ToolResult(True, say_state(s), {"title": w.title, "controls": [c.__dict__ for c in s.controls],
                                               "text": s.text, "outside": True}, final=False)

    # ---------------- act

    # the window each click was checked (and approved) for: the click goes there or nowhere
    checked: dict[tuple, int] = {}

    async def click_check(a: ClickArgs) -> tuple[Risk, str] | None:
        w = await target(a.window)
        if not w:
            return None                                   # the handler says it isn't open
        checked[(a.window, a.name, a.button)] = w.handle
        if protected(w, desk.own_pid):
            return Risk.FORBIDDEN, f"“{w.title}” is a protected window (JARVIS itself or a security prompt)."
        if w.process in TERMINALS:
            return Risk.MANUAL, f"{w.title or w.process} is a terminal, where clicks can paste and run commands."
        r = await desk.resolve(w, a.name)
        if r.control is None:
            return None
        risk = control_risk(r.control.name)
        if risk:
            return risk
        if a.button == "double" and w.process == "explorer" and r.control.control_type in ("ListItem", "DataItem"):
            return Risk.CONFIRM, f"Double-clicking “{r.control.name}” opens it, and programs would run."
        return None

    async def click_control(a: ClickArgs) -> ToolResult:
        w = await target(a.window)
        if not w:
            return missing(a.window)
        was = checked.pop((a.window, a.name, a.button), None)
        if was is not None and was != w.handle:
            return ToolResult(False, f"The window changed while I waited ({w.title} is in front now), "
                                     "so I didn't click anything.")
        r = await desk.click(w, a.name, {"left": "click", "double": "double", "right": "right"}[a.button])
        if r.control is None:
            hint = f" I can see: {', '.join(r.candidates)}." if r.candidates else ""
            return ToolResult(False, f"I can't find “{a.name}” in {w.title}.{hint}")
        await asyncio.sleep(0.4)
        now = await desk.find_window(None)
        how = {"left": "Clicked", "double": "Double-clicked", "right": "Right-clicked"}[a.button]
        after = f" Now in front: {now.title}." if now and now.handle != w.handle else ""
        return ToolResult(True, f"{how} {r.control.name}.{after}",
                          {"control": r.control.__dict__, "window": w.title, "front": now.title if now else ""})

    async def scroll_check(a: ScrollArgs) -> tuple[Risk, str] | None:
        w = await target(a.window)
        if w and protected(w, desk.own_pid):
            return Risk.FORBIDDEN, f"“{w.title}” is a protected window."
        return None

    async def scroll(a: ScrollArgs) -> ToolResult:
        w = await target(a.window)
        if not w:
            return missing(a.window)
        await desk.scroll(w, a.direction, a.amount)
        return ToolResult(True, f"Scrolled {a.direction} in {app_name(w)}.")

    async def mouse_check(a: MouseArgs) -> tuple[Risk, str] | None:
        w = await desk.window_at(a.x, a.y)
        if w is None:
            return None
        if protected(w, desk.own_pid):
            return Risk.FORBIDDEN, f"That spot is on a protected window (“{w.title}”)."
        if w.process in TERMINALS and a.action != "move":
            return Risk.MANUAL, f"That spot is on a terminal ({w.title}); clicks there can paste and run commands."
        return None

    async def mouse(a: MouseArgs) -> ToolResult:
        if (a.x is None) != (a.y is None):
            return ToolResult(False, "I need both an x and a y position.")
        if a.x is not None:
            width, height = await desk.screen_size()
            if a.x >= width or a.y >= height:
                return ToolResult(False, f"That's off the screen; it is {width} by {height}.")
        if a.action == "move" and a.x is None:
            return ToolResult(False, "Where to? Say a position, like 500 300.")
        await desk.mouse(a.action, a.x, a.y)
        where = f" at {a.x}, {a.y}" if a.x is not None else ""
        return ToolResult(True, {"move": f"Moved the mouse{where or ''}.", "click": f"Clicked{where}.",
                                 "double": f"Double-clicked{where}.", "right": f"Right-clicked{where}."}[a.action])

    async def open_check(a: PathArgs) -> tuple[Risk, str] | None:
        p = Path(a.path)
        return path_risk(p) if p.exists() else None

    async def open_path(a: PathArgs) -> ToolResult:
        p = Path(a.path)
        if not p.exists():
            return ToolResult(False, f"{p} doesn't exist.")
        if p.is_dir():
            await asyncio.to_thread(subprocess.Popen, ["explorer.exe", str(p)])
            return ToolResult(True, f"Opened the {p.name or p} folder.")
        await asyncio.to_thread(os.startfile, str(p))
        return ToolResult(True, f"Opened {p.name}.")

    def where(w: str | None) -> str:
        return f" in {w}" if w else ""

    return [
        Tool("list_windows", "List the windows that are open.", NoArgs, list_windows),
        Tool("read_screen", "Read a window: its title, the buttons, menus, tabs and items you can click, and its "
             "text. Use it to see what is on screen before clicking.", WindowArg, read_screen),
        Tool("click_control", "Click a button, menu, tab, link or list item by its visible name. Read the screen "
             "first to know the names.", ClickArgs, guarded(click_control),
             lambda a: f"{ {'left': 'Click', 'double': 'Double-click', 'right': 'Right-click'}[a.button]} "
                       f"“{a.name}”{where(a.window)}",
             precheck=click_check),
        Tool("scroll", "Scroll a window up or down.", ScrollArgs, guarded(scroll),
             lambda a: f"Scroll {a.direction}{where(a.window)}", precheck=scroll_check),
        Tool("mouse", "Move the mouse or click at a screen position.", MouseArgs, guarded(mouse),
             lambda a: f"{a.action.capitalize()} the mouse" + (f" at {a.x}, {a.y}" if a.x is not None else ""),
             precheck=mouse_check),
        Tool("open_path", "Open a folder in File Explorer, or a file with its usual app, by full path.", PathArgs,
             open_path, lambda a: f"Open {a.path}", precheck=open_check),
    ]
