"""Rules the user set in the dashboard's Permissions screen (data/permissions.json).

They can only make JARVIS stricter: an action can be made to ask first, need a click or never run, and
the AI can be kept from choosing it. The permission manager combines them with config/permissions.py
through stricter(), so nothing here can loosen what the code allows. Read again whenever the file
changes, so a change applies to the next request without a restart. A broken file never loosens
anything: the last good rules stay in force.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path

from config.permissions import TOOL_POLICY, Risk

log = logging.getLogger(__name__)

_LEVELS = {Risk.CONFIRM.value: Risk.CONFIRM, Risk.MANUAL.value: Risk.MANUAL, Risk.FORBIDDEN.value: Risk.FORBIDDEN}


class TighterRules:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._seen: tuple[int, int] | None = None
        self._levels: dict[str, Risk] = {}
        self._ai_off: frozenset[str] = frozenset()
        self.problem = ""
        self.loaded_ok = False      # the file was read fine at least once (or there is none)

    def _refresh(self) -> None:
        with self._lock:
            try:
                st = self.path.stat()
            except FileNotFoundError:
                self._seen, self._levels, self._ai_off, self.problem = None, {}, frozenset(), ""
                self.loaded_ok = True
                return
            except OSError as e:
                self._report(f"Can't read {self.path.name} right now, so the rules from before stay in force: {e}")
                return
            key = (st.st_mtime_ns, st.st_size)
            if key == self._seen:
                return
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
                stricter = data.get("stricter", {})
                ai_off = data.get("ai_off", [])
                if not isinstance(stricter, dict) or not isinstance(ai_off, list):
                    raise ValueError("'stricter' must be an object and 'ai_off' a list")
                if not all(isinstance(v, str) for v in stricter.values()) or \
                        not all(isinstance(t, str) for t in ai_off):
                    raise ValueError("levels and tool names must be text")
                # unknown tools and levels are ignored; "safe" can't make anything stricter
                levels = {t: _LEVELS[v] for t, v in stricter.items()
                          if isinstance(t, str) and t in TOOL_POLICY and isinstance(v, str) and v in _LEVELS}
                off = frozenset(t for t in ai_off if isinstance(t, str) and t in TOOL_POLICY)
            except OSError as e:          # held open by another program for a moment: read again next time
                self._report(f"Can't read {self.path.name} right now, so the rules from before stay in force: {e}")
                return
            except Exception as e:        # any mistake in the file; never crash a request over it
                self._report(f"{self.path.name} has a mistake, so the rules from before stay in force: {e}")
                return
            self._seen, self._levels, self._ai_off, self.problem = key, levels, off, ""
            self.loaded_ok = True

    def _report(self, message: str) -> None:
        """The file wasn't read: nothing changes (the last good rules stay), and it is tried again next time."""
        if message != self.problem:
            log.warning("permission rules: %s", message)
        self.problem = message

    def level(self, tool: str) -> Risk | None:
        self._refresh()
        return self._levels.get(tool)

    def ai_off(self, tool: str) -> bool:
        self._refresh()
        return tool in self._ai_off

    def snapshot(self) -> tuple[dict[str, Risk], frozenset[str]]:
        self._refresh()
        return dict(self._levels), self._ai_off

    def save(self, levels: dict[str, Risk], ai_off: set[str]) -> None:
        """Write the rules (a temp file, then replace: a reader never sees half a file)."""
        data = {"version": 1,
                "stricter": {t: r.value for t, r in sorted(levels.items()) if r in _LEVELS.values()},
                "ai_off": sorted(ai_off)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".permissions-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        self._refresh()
