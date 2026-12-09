"""The tool allowlist: every tool JARVIS can run, and who may run it.

A tool that is not listed here cannot be registered (fail closed). Read this file
to know exactly what JARVIS is able to do on the PC.

Risk levels
  SAFE       runs straight away
  CONFIRM    asks first; a spoken or typed "yes" is enough
  MANUAL     needs a click on a visible Windows dialog; voice can never approve it
  FORBIDDEN  never runs

llm=False means only the user's own direct command (the fast-path router) may run
the tool; the AI model is not even shown it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Risk(str, Enum):
    SAFE = "safe"
    CONFIRM = "confirm"
    MANUAL = "manual"
    FORBIDDEN = "forbidden"


@dataclass(frozen=True)
class Policy:
    risk: Risk
    llm: bool          # may the AI model call it?


TOOL_POLICY: dict[str, Policy] = {
    # apps, games, music: visible and easy to undo
    "open_app":       Policy(Risk.SAFE, llm=True),
    "play":           Policy(Risk.SAFE, llm=True),
    "media_control":  Policy(Risk.SAFE, llm=True),
    "now_playing":    Policy(Risk.SAFE, llm=True),
    "get_volume":     Policy(Risk.SAFE, llm=True),
    "set_volume":     Policy(Risk.SAFE, llm=True),
    "change_volume":  Policy(Risk.SAFE, llm=True),
    "mute":           Policy(Risk.SAFE, llm=True),
    "open_folder":    Policy(Risk.SAFE, llm=True),
    "open_website":   Policy(Risk.SAFE, llm=True),
    "web_search":     Policy(Risk.SAFE, llm=True),
    "switch_to":      Policy(Risk.SAFE, llm=True),
    "screenshot":     Policy(Risk.SAFE, llm=True),
    "set_timer":      Policy(Risk.SAFE, llm=True),
    "list_timers":    Policy(Risk.SAFE, llm=True),
    "cancel_timers":  Policy(Risk.SAFE, llm=True),

    # your own direct commands only: they act on whatever window is in front
    "window_control": Policy(Risk.SAFE, llm=False),     # minimise / maximise / restore
    "close_window":   Policy(Risk.SAFE, llm=False),     # can lose unsaved work in that window
    "close_app":      Policy(Risk.SAFE, llm=False),
    "show_desktop":   Policy(Risk.SAFE, llm=False),
    "type_text":      Policy(Risk.SAFE, llm=False),     # escalated to MANUAL if it looks destructive
    "press_keys":     Policy(Risk.SAFE, llm=False),     # escalated to MANUAL for Delete keys
    "lock_pc":        Policy(Risk.SAFE, llm=False),
    "power":          Policy(Risk.CONFIRM, llm=False),  # shutdown / restart / sleep / sign out
    "cancel_shutdown": Policy(Risk.SAFE, llm=False),
}
