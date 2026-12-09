"""Timers and reminders, plus the duration parser shared with the router."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import Field

from core.tool_registry import Args, NoArgs, Tool, ToolResult

_UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
          "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
          "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
          "forty-five": 45, "fifty": 50, "sixty": 60, "ninety": 90}
_PART = re.compile(r"\b(\d+(?:\.\d+)?|half an?|" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")\s*"
                   r"(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\b")


def parse_duration(text: str) -> int | None:
    """'5 minutes', 'an hour and 30 minutes', '90 seconds', 'half an hour' -> seconds."""
    text = text.lower()
    total = 0.0
    for num, unit in _PART.findall(text):
        if num.startswith("half"):
            n = 0.5
        else:
            n = float(_WORDS[num]) if num in _WORDS else float(num)
        total += n * _UNITS[unit]
    if total == 0 and re.search(r"\bhalf an? hour\b", text):
        total = 1800
    return int(total) if total > 0 else None


def say_duration(seconds: int) -> str:
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    parts = [f"{h} hour{'s' * (h != 1)}" if h else "", f"{m} minute{'s' * (m != 1)}" if m else "",
             f"{s} second{'s' * (s != 1)}" if s else ""]
    parts = [p for p in parts if p]
    return " and ".join(parts) if len(parts) <= 2 else f"{parts[0]}, {parts[1]} and {parts[2]}"


@dataclass
class _Timer:
    label: str
    due: float
    task: asyncio.Task = field(repr=False)


class TimerService:
    def __init__(self, notify: Callable[[str], None]):
        self.notify = notify
        self._timers: list[_Timer] = []

    def add(self, seconds: int, label: str = "") -> None:
        async def run():
            try:
                await asyncio.sleep(seconds)
                self.notify(f"Reminder: {label}." if label else "Your timer is done.")
            finally:
                self._timers[:] = [t for t in self._timers if t.task is not asyncio.current_task()]
        self._timers.append(_Timer(label, time.monotonic() + seconds, asyncio.create_task(run())))

    def pending(self) -> list[tuple[str, int]]:
        now = time.monotonic()
        return [(t.label, max(0, int(t.due - now))) for t in self._timers]

    def cancel_all(self) -> int:
        n = len(self._timers)
        for t in self._timers:
            t.task.cancel()
        self._timers.clear()
        return n


class TimerArgs(Args):
    seconds: int = Field(ge=1, le=7 * 24 * 3600, description="Length in seconds")
    label: str = Field("", max_length=200, description="What to remind the user about; empty for a plain timer")


def build_timer_tools(timers: TimerService) -> list[Tool]:
    async def set_timer(a: TimerArgs) -> ToolResult:
        timers.add(a.seconds, a.label)
        what = f"I'll remind you to {a.label} in" if a.label else "Timer set for"
        return ToolResult(True, f"{what} {say_duration(a.seconds)}.")

    async def list_timers(_: NoArgs) -> ToolResult:
        p = timers.pending()
        if not p:
            return ToolResult(True, "No timers are running.")
        return ToolResult(True, " ".join(f"{label or 'Timer'}: {say_duration(left)} left." for label, left in p))

    async def cancel_timers(_: NoArgs) -> ToolResult:
        n = timers.cancel_all()
        return ToolResult(True, "All timers cancelled." if n else "No timers were running.")

    return [
        Tool("set_timer", "Set a countdown timer, or a reminder that goes off after some seconds.", TimerArgs, set_timer),
        Tool("list_timers", "Say which timers are running.", NoArgs, list_timers),
        Tool("cancel_timers", "Cancel all timers and reminders.", NoArgs, cancel_timers),
    ]
