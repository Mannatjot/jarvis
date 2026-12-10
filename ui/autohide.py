"""When the orb fades out: after `hide_after` seconds of idle, with the panel closed, no question waiting
and the mouse not over it."""

from __future__ import annotations

import time
from collections.abc import Callable


class AutoHide:
    def __init__(self, hide_after: float, clock: Callable[[], float] = time.monotonic):
        self.hide_after = hide_after
        self._clock = clock
        self._since: float | None = None

    def note(self, state: str, panel_open: bool, hovered: bool) -> None:
        if state == "idle" and not panel_open and not hovered:
            if self._since is None:
                self._since = self._clock()
        else:
            self._since = None

    def should_hide(self) -> bool:
        return self._since is not None and self._clock() - self._since >= self.hide_after

    def reset(self) -> None:
        self._since = None
