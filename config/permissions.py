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


# Read-only tools that send nothing anywhere: after the AI has read outside text (a web page, the screen,
# news, mail or calendar) these still run straight away; every other tool the AI picks asks first.
READS_ONLY = frozenset({"browser_read", "browser_elements", "browser_tabs", "read_screen", "list_windows",
                        "system_status", "list_timers", "now_playing", "get_volume", "list_memories", "recall",
                        "list_workflows"})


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
    "system_status":  Policy(Risk.SAFE, llm=True),      # read-only: RAM, CPU, GPU, battery, disks, top apps

    # desktop (tools/desktop.py): each checks live what it would really hit and escalates;
    # protected windows (JARVIS itself, sign-in, UAC, Windows Security) are FORBIDDEN
    "list_windows":   Policy(Risk.SAFE, llm=True),
    "read_screen":    Policy(Risk.SAFE, llm=True),
    "click_control":  Policy(Risk.SAFE, llm=True),      # Delete/Send/Buy/Yes/OK... -> MANUAL; Save/Close -> CONFIRM
    "scroll":         Policy(Risk.SAFE, llm=True),
    "open_path":      Policy(Risk.SAFE, llm=True),      # a file -> CONFIRM; a program or script -> MANUAL

    # JARVIS's own browser (tools/browser.py), separate profile; checked live on the real element:
    # local/home-network pages and password/card fields FORBIDDEN; form submits, Buy/Send/Sign in... MANUAL
    "browser_search":   Policy(Risk.SAFE, llm=True),
    "browser_open":     Policy(Risk.SAFE, llm=True),
    "browser_read":     Policy(Risk.SAFE, llm=True),
    "browser_elements": Policy(Risk.SAFE, llm=True),
    "browser_click":    Policy(Risk.SAFE, llm=True),
    "browser_fill":     Policy(Risk.SAFE, llm=True),
    "browser_back":     Policy(Risk.SAFE, llm=True),
    "browser_tabs":     Policy(Risk.SAFE, llm=True),
    "browser_download": Policy(Risk.MANUAL, llm=True),  # always a click on the dialog

    # n8n (integrations/n8n.py): only workflows in integrations/workflows/catalog.toml; each one's own
    # risk there (confirm/manual) is applied by the precheck
    "list_workflows":   Policy(Risk.SAFE, llm=True),
    "run_workflow":     Policy(Risk.SAFE, llm=True),

    # memory (tools/memory_tools.py): your own words are saved at once; the AI saving something on its
    # own asks first (so web pages and emails can't plant lasting instructions); forgetting asks first
    "remember":       Policy(Risk.SAFE, llm=False),
    "remember_place": Policy(Risk.SAFE, llm=False),
    "save_memory":    Policy(Risk.CONFIRM, llm=True),
    "save_place":     Policy(Risk.CONFIRM, llm=True),
    "add_command":    Policy(Risk.CONFIRM, llm=True),    # a standing rule: always asks, whoever made it
    "list_memories":  Policy(Risk.SAFE, llm=True),
    "recall":         Policy(Risk.SAFE, llm=True),
    "open_place":     Policy(Risk.SAFE, llm=True),       # opens through open_path / open_website and their checks
    "forget_memory":  Policy(Risk.SAFE, llm=True),       # escalated to CONFIRM once it's clear which item goes
    "update_memory":  Policy(Risk.SAFE, llm=False),      # escalated to CONFIRM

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
    "mouse":          Policy(Risk.SAFE, llm=False),     # raw positions; right-click on a terminal -> MANUAL
}
