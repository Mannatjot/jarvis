"""PC tools backed by the existing helper: apps, games, music, volume, folders,
websites, windows, keyboard and power. Which of these the AI may use is decided
in config/permissions.py, not here."""

from __future__ import annotations

import asyncio
import re
from typing import Literal
from urllib.parse import quote_plus, urlparse

from pydantic import Field, field_validator

from config.permissions import Risk
from core.tool_registry import Args, NoArgs, Tool, ToolResult
from tools.foreground import foreground, is_terminal_name, is_terminal_window
from tools.pc_helper import PcHelper

# Spoken site names -> addresses ("open youtube").
SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com",
    "chatgpt": "https://chatgpt.com", "github": "https://github.com", "netflix": "https://www.netflix.com",
    "wikipedia": "https://www.wikipedia.org", "amazon": "https://www.amazon.in", "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "linkedin": "https://www.linkedin.com", "reddit": "https://www.reddit.com",
    "twitter": "https://x.com", "x": "https://x.com", "whatsapp web": "https://web.whatsapp.com",
    "google maps": "https://maps.google.com", "maps": "https://maps.google.com", "claude": "https://claude.ai",
}
SEARCH_URLS = {
    "google": "https://www.google.com/search?q={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "amazon": "https://www.amazon.in/s?k={q}",
}


# ---------------------------------------------------------------- argument schemas

class AppName(Args):
    name: str = Field(min_length=1, max_length=80, description="The app or game name, e.g. 'Spotify', 'Steam', 'GTA V'")


class PlayArgs(Args):
    query: str = Field(min_length=1, max_length=120, description="What to play, e.g. 'believer imagine dragons' or 'gta 5'")
    kind: Literal["song", "game", "any"] = Field(
        "any", description="song = Spotify only, game = installed games only, any = a game if one matches, else Spotify")


class MediaArgs(Args):
    action: Literal["play", "pause", "next", "previous"]


class VolumeArgs(Args):
    level: int = Field(ge=0, le=100, description="Volume from 0 to 100")


class VolumeStep(Args):
    direction: Literal["up", "down"]
    step: int = Field(10, ge=1, le=50, description="How many percent to change, default 10")


class MuteArgs(Args):
    muted: bool = Field(description="true to mute, false to unmute")


class FolderArgs(Args):
    name: str = Field(min_length=1, max_length=40, description=(
        "desktop, documents, downloads, pictures, music, videos, screenshots, recycle bin, or a drive like 'c drive'"))


class UrlArgs(Args):
    url: str = Field(max_length=2000, description="A full http or https address")

    @field_validator("url")
    @classmethod
    def _web_only(cls, v: str) -> str:
        v = v.strip()
        p = urlparse(v)
        if p.scheme not in ("http", "https") or not p.netloc or any(c.isspace() for c in v):
            raise ValueError("only http or https web addresses can be opened")
        return v


class SearchArgs(Args):
    query: str = Field(min_length=1, max_length=200)
    site: Literal["google", "youtube", "wikipedia", "amazon"] = "google"


class WindowArgs(Args):
    action: Literal["minimize", "maximize", "restore"]


class TypeArgs(Args):
    text: str = Field(min_length=1, max_length=1000)
    window: str | None = Field(None, max_length=80, description="App to type into; it is brought to the front first")


class KeysArgs(Args):
    keys: str = Field(min_length=1, max_length=40, description="e.g. 'control c', 'enter', 'alt tab'")


class PowerArgs(Args):
    action: Literal["shutdown", "restart", "sleep", "signout"]


_POWER_TEXT = {"shutdown": "Shut down the PC (in 30 seconds)", "restart": "Restart the PC (in 30 seconds)",
               "sleep": "Put the PC to sleep", "signout": "Sign out of Windows (unsaved work will be lost)"}


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


# what people call an app -> its program name
_PROGRAMS = {"vscode": "code", "vs code": "code", "visual studio code": "code", "word": "winword",
             "excel": "excel", "powerpoint": "powerpnt", "file explorer": "explorer", "outlook": "outlook",
             "teams": "ms-teams", "edge": "msedge", "onenote": "onenote"}


def _is_window_of(w, name: str | None) -> bool:
    """Is window w the app you named? (checked before typing into it). The title must have the name as
    whole words: "word" is not the Chrome tab "Reset your password"."""
    name = re.sub(r"(?i)^\s*microsoft\s+", "", name or "")
    q, proc = _squash(name), _squash(w.process)
    if _squash(_PROGRAMS.get(name.strip().lower(), "")) == proc != "":
        return True
    if len(q) < 2:
        return False
    if q == proc or (len(q) >= 3 and (q in proc or proc.startswith(q))):
        return True
    words = r"\W+".join(re.escape(x) for x in re.findall(r"[a-z0-9]+", (name or "").lower()))
    return bool(words) and re.search(rf"(?<![a-z0-9]){words}(?![a-z0-9])", (w.title or "").lower()) is not None


# ---------------------------------------------------------------- tools

# Start-menu shortcuts that change things as soon as they start ("VLC - reset preferences and cache
# files", "Uninstall Node.js", "Disk Cleanup", an installer): a click on a dialog, never just a word.
_CHANGES_THINGS = re.compile(r"\b(?:un-?install\w*|remove|reset|repair|clean ?up|cleaner|clean|wipe|erase|format|"
                             r"delete|factory|restore|recovery|setup|installer|install)\b", re.I)


def build_tools(helper: PcHelper, verify_typed=None) -> list[Tool]:
    """verify_typed(window, text) -> True / False / None (can't tell) reads the window back after typing."""
    call = helper.call

    async def shortcut_check(a: AppName):
        if _CHANGES_THINGS.search(a.name):
            return Risk.MANUAL, ("That shortcut may change something as soon as it starts (uninstall, reset, "
                                 "clean up or install).")
        return None

    async def open_app(a: AppName) -> ToolResult:
        r = await call("open-app", {"name": a.name})
        if r.get("ok"):
            if r.get("kind") == "game":
                return ToolResult(True, f"Launching {r.get('name', a.name)}.", r)
            return ToolResult(True, f"Opened {r.get('name', a.name)}.", r)
        sug = [s for s in r.get("suggest") or [] if s]
        extra = f" Did you mean {' or '.join(sug[:3])}?" if sug else ""
        return ToolResult(False, f"I couldn't find an app called {a.name}.{extra}", r)

    async def play(a: PlayArgs) -> ToolResult:
        force = {"song": "spotify", "game": "game"}.get(a.kind)
        r = await call("play", {"query": a.query, "force": force})
        if r.get("ok") and r.get("kind") == "game":
            return ToolResult(True, f"Launching {r.get('name', a.query)}.", r)
        if r.get("ok"):
            return ToolResult(True, f"Playing {r.get('title') or a.query} on Spotify.", r)
        err = r.get("error")
        if err == "no-game":
            return ToolResult(False, f"I couldn't find a game called {a.query} on this PC.", r)
        if err == "spotify-missing":
            return ToolResult(False, "I couldn't open Spotify. Is it installed?", r)
        return ToolResult(False, f"I opened {a.query} in Spotify but couldn't press play.", r)

    async def media_control(a: MediaArgs) -> ToolResult:
        r = await call("media-ctl", {"cmd": "prev" if a.action == "previous" else a.action})
        if r.get("error") == "spotify-missing":
            return ToolResult(False, "I couldn't open Spotify. Is it installed?", r)
        state = r.get("state", "")
        msg = {"already-paused": "Nothing's playing.", "already-playing": "It's already playing."}.get(
            state, {"play": "Playing.", "pause": "Paused.", "next": "Skipping.", "previous": "Going back."}[a.action])
        return ToolResult(bool(r.get("ok", True)), msg, r)

    async def now_playing(_: NoArgs) -> ToolResult:
        r = await call("now-playing")
        if not r.get("ok") or r.get("none") or not r.get("title"):
            return ToolResult(True, "Nothing's playing right now.", r)
        by = f" by {r['artist']}" if r.get("artist") else ""
        return ToolResult(True, f"{'Playing' if r.get('playing') else 'Paused on'} {r['title']}{by}.", r)

    async def get_volume(_: NoArgs) -> ToolResult:
        r = await call("volume", {"cmd": "get"})
        return ToolResult(bool(r.get("ok")), f"The volume is at {r.get('level')} percent"
                          + (", and muted." if r.get("muted") else "."), r)

    async def set_volume(a: VolumeArgs) -> ToolResult:
        r = await call("volume", {"cmd": "set", "level": a.level})
        return ToolResult(bool(r.get("ok")), f"Volume is now {r.get('level')}%.", r)

    async def change_volume(a: VolumeStep) -> ToolResult:
        r = await call("volume", {"cmd": a.direction, "step": a.step})
        return ToolResult(bool(r.get("ok")), f"Volume is now {r.get('level')}%.", r)

    async def mute(a: MuteArgs) -> ToolResult:
        r = await call("volume", {"cmd": "mute" if a.muted else "unmute"})
        return ToolResult(bool(r.get("ok")), "Muted." if a.muted else "Unmuted.", r)

    async def open_folder(a: FolderArgs) -> ToolResult:
        r = await call("open-folder", {"name": a.name})
        if r.get("ok"):
            return ToolResult(True, f"Opened {r.get('name') or a.name}.", r)
        return ToolResult(False, f"There's no folder called {a.name}.", r)

    async def home_network_check(a: UrlArgs):
        from tools.browser_backend import is_private_url
        if await asyncio.to_thread(is_private_url, a.url):
            return Risk.CONFIRM, "That address is on this PC or your home network."
        return None

    async def open_website(a: UrlArgs) -> ToolResult:
        r = await call("open-url", {"url": a.url})
        host = urlparse(a.url).netloc.removeprefix("www.")
        return ToolResult(bool(r.get("ok")), f"Opened {host}." if r.get("ok") else "I couldn't open that page.", r)

    async def web_search(a: SearchArgs) -> ToolResult:
        url = SEARCH_URLS[a.site].format(q=quote_plus(a.query))
        r = await call("open-url", {"url": url})
        return ToolResult(bool(r.get("ok")), f"Searching {a.site} for {a.query}." if r.get("ok")
                          else "I couldn't open the search.", r)

    async def switch_to(a: AppName) -> ToolResult:
        r = await call("switch-to", {"name": a.name})
        if r.get("ok"):
            return ToolResult(True, f"Switched to {r.get('name') or a.name}.", r)
        return ToolResult(False, f"{a.name} isn't open.", r)

    async def screenshot(_: NoArgs) -> ToolResult:
        r = await call("screenshot")
        return ToolResult(bool(r.get("ok")), "Screenshot saved in Pictures, under Screenshots."
                          if r.get("ok") else "I couldn't take a screenshot.", r)

    async def window_control(a: WindowArgs) -> ToolResult:
        r = await call("window", {"cmd": a.action})
        done = {"minimize": "Minimised.", "maximize": "Maximised.", "restore": "Restored."}[a.action]
        return ToolResult(bool(r.get("ok")), done if r.get("ok") else "There's no window to do that to.", r)

    async def close_window(_: NoArgs) -> ToolResult:
        r = await call("window", {"cmd": "close"})
        if r.get("error") == "is-jarvis":
            return ToolResult(False, "That's my own window.", r)
        return ToolResult(bool(r.get("ok")), f"Closed {r.get('title') or 'it'}." if r.get("ok")
                          else "There's no window to close.", r)

    async def close_app(a: AppName) -> ToolResult:
        if re.fullmatch(r"(?i)\s*(jarvis|yourself|you)\s*", a.name):
            return ToolResult(False, "To close me, use my tray icon.")
        r = await call("close-app", {"name": a.name})
        return ToolResult(bool(r.get("ok")), f"Closed {a.name}." if r.get("ok") else f"{a.name} doesn't seem to be open.", r)

    async def show_desktop(_: NoArgs) -> ToolResult:
        r = await call("desktop", {"cmd": "show"})
        return ToolResult(bool(r.get("ok")), "Here's your desktop.", r)

    async def bring_to_front(name: str) -> str | None:
        """Switch to the app, opening it if needed. Returns its name, or None if it never came up."""
        r = await call("switch-to", {"name": name})
        if r.get("ok"):
            return r.get("name") or name
        opened = await call("open-app", {"name": name})
        if not opened.get("ok"):
            return None
        for _ in range(16):                       # new windows take a moment
            await asyncio.sleep(0.5)
            r = await call("switch-to", {"name": name})
            if r.get("ok"):
                await asyncio.sleep(0.4)          # let it take keyboard focus
                return r.get("name") or name
        return None

    async def type_text(a: TypeArgs) -> ToolResult:
        shown = None
        if a.window:
            shown = await bring_to_front(a.window)
            if not shown:
                return ToolResult(False, f"I couldn't bring up {a.window}, so I didn't type anything.")
        where = foreground()
        if a.window and is_terminal_window(where) and not is_terminal_name(a.window):
            return ToolResult(False, "A terminal is in front instead of the app you named, so I didn't type anything.")
        if a.window and not _is_window_of(where, a.window):         # what you named, not what the helper found
            return ToolResult(False, f"{where.title or 'Another window'} is in front instead of {a.window}, "
                                     "so I didn't type anything.")
        r = await call("type", {"text": a.text})
        into = f" into {a.window}" if a.window else ""
        if not r.get("ok"):
            return ToolResult(False, "That's too long to type in one go.", r)
        seen = await verify_typed(a.window, a.text) if verify_typed else None
        check = {True: " I can see it there.", False: " But I can't see it in the window, so please check.",
                 None: ""}[seen]
        return ToolResult(True, f"Typed it{into}.{check}", {**r, "verified": seen})

    async def keystroke_check(a) -> tuple[Risk, str] | None:
        keys = getattr(a, "keys", None)
        if keys and re.fullmatch(r"(?i)\s*(?:ctrl|control)\s*\+?\s*d\s*", keys):
            w = foreground()
            if (w.process or "").lower() == "explorer":
                return Risk.MANUAL, "Ctrl+D in File Explorer sends the selected files to the Recycle Bin."
        target = getattr(a, "window", None)
        if target:
            if is_terminal_name(target):
                return Risk.MANUAL, f"{target} is a terminal, where typed text can run commands."
            return None
        w = foreground()
        if is_terminal_window(w):
            return Risk.MANUAL, (f"The window in front is a terminal ({w.title or w.process}), "
                                 "where keystrokes can run commands.")
        return None

    async def press_keys(a: KeysArgs) -> ToolResult:
        r = await call("press", {"keys": a.keys})
        return ToolResult(bool(r.get("ok")), f"Pressed {a.keys}." if r.get("ok") else f"I don't know a key called {a.keys}.", r)

    async def lock_pc(_: NoArgs) -> ToolResult:
        r = await call("power", {"cmd": "lock"})
        return ToolResult(bool(r.get("ok")), "Locking your PC.", r)

    async def power(a: PowerArgs) -> ToolResult:
        # Only reached after PermissionManager got a yes (Risk.CONFIRM).
        r = await call("power", {"cmd": a.action, "confirmed": True})
        msg = {"shutdown": "Shutting down in 30 seconds. Say cancel shutdown to stop it.",
               "restart": "Restarting in 30 seconds. Say cancel shutdown to stop it.",
               "sleep": "Going to sleep.", "signout": "Signing out."}[a.action]
        return ToolResult(bool(r.get("ok")), msg if r.get("ok") else "That didn't work.", r)

    async def cancel_shutdown(_: NoArgs) -> ToolResult:
        r = await call("power", {"cmd": "cancel"})
        return ToolResult(bool(r.get("ok")), "Cancelled. Your PC will stay on.", r)

    return [
        Tool("open_app", "Open an installed app or game on the user's Windows PC by name.", AppName, open_app,
             lambda a: f"Open {a.name}", precheck=shortcut_check),
        Tool("play", "Play a song, artist, album or playlist on Spotify, or launch an installed game.", PlayArgs, play,
             lambda a: f"Play {a.query}", timeout=30),
        Tool("media_control", "Control the music or video that's playing: play, pause, next, previous.", MediaArgs,
             media_control),
        Tool("now_playing", "Say which song or video is playing right now.", NoArgs, now_playing),
        Tool("get_volume", "Read the current speaker volume.", NoArgs, get_volume),
        Tool("set_volume", "Set the speaker volume to a percentage from 0 to 100.", VolumeArgs, set_volume,
             lambda a: f"Set the volume to {a.level}%"),
        Tool("change_volume", "Turn the volume up or down by a step.", VolumeStep, change_volume),
        Tool("mute", "Mute or unmute the speakers.", MuteArgs, mute),
        Tool("open_folder", "Open one of the user's folders in File Explorer.", FolderArgs, open_folder,
             lambda a: f"Open the {a.name} folder"),
        Tool("open_website", "Show a web page to the user in their own browser. You get nothing back from it; "
             "to read a page yourself use browser_open.", UrlArgs,
             open_website, lambda a: f"Open {a.url}", precheck=home_network_check),
        Tool("web_search", "Show search results to the user in their own browser (Google, YouTube, Wikipedia, "
             "Amazon), only when they ask to see them. You get no results back; to answer a question "
             "use browser_search.",
             SearchArgs, web_search, lambda a: f"Search {a.site} for {a.query}"),
        Tool("switch_to", "Bring an app that is already open to the front.", AppName, switch_to),
        Tool("screenshot", "Take a screenshot and save it in Pictures\\Screenshots.", NoArgs, screenshot),
        Tool("window_control", "Minimise, maximise or restore the window in front.", WindowArgs, window_control),
        Tool("close_window", "Close the window in front.", NoArgs, close_window, lambda a: "Close the window in front"),
        Tool("close_app", "Close an app by name.", AppName, close_app, lambda a: f"Close {a.name}"),
        Tool("show_desktop", "Minimise all windows.", NoArgs, show_desktop),
        Tool("type_text", "Type text into an app, or into the window in front.", TypeArgs, type_text,
             lambda a: f"Type this into {a.window or 'the window in front'}: “{a.text}”",
             timeout=30, precheck=keystroke_check),
        Tool("press_keys", "Press a key or shortcut.", KeysArgs, press_keys, lambda a: f"Press {a.keys}",
             precheck=keystroke_check),
        Tool("lock_pc", "Lock the PC.", NoArgs, lock_pc),
        Tool("power", "Shut down, restart, sleep or sign out.", PowerArgs, power, lambda a: _POWER_TEXT[a.action]),
        Tool("cancel_shutdown", "Cancel a pending shutdown or restart.", NoArgs, cancel_shutdown),
    ]
