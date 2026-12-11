"""What JARVIS did, day by day, for the dashboard's Activity screen.

Joins the conversation log (data/memory.db, opened read-only) with the action log
(data/audit/audit.jsonl) into one entry per request: what was said, the answer, and each action with
its outcome and who chose it. Reads only; never writes either file. No Qt here.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

PROBLEM_OUTCOMES = {"failed", "blocked", "rejected", "stopped"}
NO_REQUEST = "(no request recorded)"
JOIN_WINDOW = timedelta(minutes=5)      # an old action belongs to a turn logged at most this long after it
ORPHAN_GAP = timedelta(seconds=60)      # unlinked actions closer than this are one entry
ESCALATION_GAP = timedelta(seconds=10)
# tools the agent runs from the user's own words before the model answers (older entries have no "chosen")
_PREFETCH = {"web_search", "browser_search", "recall"}
_PREFETCH_WORKFLOWS = {"mail_read"}
_TS = re.compile(rb'"ts":\s*"(\d{4}-\d\d-\d\d)')


@dataclass
class Action:
    at: datetime
    tool: str
    summary: str
    outcome: str        # done confirmed clicked failed declined click-refused blocked rejected stopped
    chosen_by: str      # "you", "your question", "the AI", "n8n"
    detail: str
    risk: str = ""
    rid: str = ""
    _guess: bool = field(default=False, repr=False)     # chosen_by was not recorded: may be a prefetch
    _prefetchable: bool = field(default=False, repr=False)
    _by_time: bool = field(default=True, repr=False)     # may be matched to a request by time


@dataclass
class Entry:
    at: datetime
    kind: str           # "request", "notification" or "orphan"
    said: str
    channel: str        # "voice", "typed", "n8n" or ""
    answer: str
    actions: list[Action] = field(default_factory=list)
    problem: bool = False


def _time(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def _summary(e: dict) -> str:
    if e.get("summary"):
        return str(e["summary"])
    text = str(e.get("tool", "")).replace("_", " ").strip().capitalize() or "Action"
    args = e.get("args")
    if isinstance(args, dict):
        for v in args.values():
            if isinstance(v, (str, int, float)) and str(v).strip():
                v = str(v).strip()
                return f"{text}: {v[:60] + '…' if len(v) > 60 else v}"
    return text


def _outcome(e: dict) -> str | None:
    ev, how = e.get("event"), e.get("how")
    if ev == "executed":
        if not e.get("ok", True):
            return "failed"
        return {"confirmed": "confirmed", "gui-approved": "clicked"}.get(how, "done")
    if ev == "denied":
        return {"declined": "declined", "gui-declined": "click-refused"}.get(how, "blocked")
    return {"rejected": "rejected", "cancelled": "stopped", "emergency_stop": "stopped"}.get(ev)


def _chosen(e: dict) -> tuple[str, bool]:
    if e.get("chosen"):
        return str(e["chosen"]), False
    src = e.get("source")
    if src == "llm":
        return "the AI", True
    if src in (None, "user"):
        return "you", False
    return str(src), False


def _action(e: dict, at: datetime) -> Action:
    if e.get("event") == "emergency_stop":
        a = Action(at, "emergency_stop", "Emergency stop", "stopped", "you", "Everything JARVIS was doing was stopped.",
                   rid=str(e.get("rid", "")))
        a._by_time = bool(e.get("cancelled_request"))     # nothing was running: it belongs to no request
        return a
    chosen, guess = _chosen(e)
    detail = str(e.get("result", "")) if e.get("event") == "executed" else str(e.get("why", ""))
    tool = str(e.get("tool", ""))
    args = e.get("args") if isinstance(e.get("args"), dict) else {}
    prefetchable = tool in _PREFETCH or (tool == "run_workflow" and args.get("name") in _PREFETCH_WORKFLOWS)
    return Action(at, tool, _summary(e), _outcome(e) or "done", chosen, detail, str(e.get("risk", "")),
                  str(e.get("rid", "")), guess, prefetchable)


class ActivityReader:
    def __init__(self, memory_path: Path, audit_path: Path):
        self.memory_path = Path(memory_path)
        self.audit_path = Path(audit_path)
        self._offset = 0
        self._days: dict[str, list[int]] = {}
        self._seen: tuple[int, int] | None = None

    # ------------------------------------------------------------ the action log, read incrementally

    def _reset(self) -> None:
        self._offset, self._days = 0, {}

    def _index(self) -> None:
        """Index the lines appended since last time, by day. A last line without its newline is still
        being written: it is left for next time."""
        try:
            size = self.audit_path.stat().st_size
        except OSError:
            self._reset()
            return
        if size < self._offset:          # replaced by a new file
            self._reset()
        if size == self._offset:
            return
        with self.audit_path.open("rb") as f:
            f.seek(self._offset)
            chunk = f.read(size - self._offset)
        end = chunk.rfind(b"\n")
        if end < 0:
            return
        pos = 0
        while pos <= end:
            nl = chunk.index(b"\n", pos)
            m = _TS.search(chunk, pos, min(nl, pos + 200))
            if m:
                self._days.setdefault(m[1].decode(), []).append(self._offset + pos)
            pos = nl + 1
        self._offset += end + 1

    def _audit_day(self, d: date) -> list[dict]:
        self._index()
        offsets = self._days.get(d.isoformat(), [])
        out = []
        if not offsets:
            return out
        try:
            with self.audit_path.open("rb") as f:
                for off in offsets:
                    f.seek(off)
                    try:
                        e = json.loads(f.readline().decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if isinstance(e, dict):
                        out.append(e)
        except OSError as e:
            log.warning("could not read the action log: %s", e)
        return out

    # ------------------------------------------------------------ the conversation log, read-only

    def _connect(self) -> sqlite3.Connection | None:
        if not self.memory_path.exists():
            return None
        return sqlite3.connect(f"file:{self.memory_path.resolve().as_posix()}?mode=ro", uri=True, timeout=1)

    def _turns(self, d: date) -> list[dict]:
        try:
            db = self._connect()
            if db is None:
                return []
            try:
                db.row_factory = sqlite3.Row
                cols = {r["name"] for r in db.execute("PRAGMA table_info(conversations)")}
                if not cols:
                    return []
                extra = ", ".join(c if c in cols else f"'' AS {c}" for c in ("rid", "channel"))
                rows = db.execute(f"SELECT at, user_text, reply, via, {extra} FROM conversations "
                                  "WHERE at >= ? AND at < ? ORDER BY id",
                                  (d.isoformat(), (d + timedelta(days=1)).isoformat())).fetchall()
                return [dict(r) for r in rows]
            finally:
                db.close()
        except sqlite3.Error as e:
            log.warning("could not read the conversation log: %s", e)
            return []

    def _max_turn(self) -> int:
        try:
            db = self._connect()
            if db is None:
                return 0
            try:
                return db.execute("SELECT COALESCE(MAX(id), 0) FROM conversations").fetchone()[0]
            finally:
                db.close()
        except sqlite3.Error:
            return -1

    # ------------------------------------------------------------ public

    def changed(self) -> bool:
        """Has anything been recorded since the last call? (True the first time.)"""
        try:
            size = self.audit_path.stat().st_size
        except OSError:
            size = -1
        now = (size, self._max_turn())
        changed, self._seen = now != self._seen, now
        return changed

    def day(self, d: date, problems_only: bool = False) -> list[Entry]:
        entries: list[Entry] = []
        turns: list[Entry] = []
        by_rid: dict[str, Entry] = {}
        for t in self._turns(d):
            at = _time(t["at"])
            if at is None:
                continue
            e = Entry(at, "request", t["user_text"], t["channel"] or "", t["reply"],
                      problem=t["via"] == "stop")
            turns.append(e)
            if t["rid"]:
                by_rid[t["rid"]] = e

        actions: list[Action] = []
        pending: list[tuple[dict, datetime]] = []          # escalations waiting for their decision
        for raw in self._audit_day(d):
            at = _time(raw.get("ts", ""))
            if at is None:
                continue
            ev = raw.get("event")
            if ev == "notification":
                entries.append(Entry(at, "notification", str(raw.get("text", "")), "n8n", ""))
                continue
            if ev == "escalated":
                pending.append((raw, at))
                continue
            if _outcome(raw) is None:
                continue
            a = _action(raw, at)
            for i, (esc, eat) in enumerate(pending):
                same = esc.get("tool") == raw.get("tool") and (
                    (esc.get("rid") and esc.get("rid") == raw.get("rid"))
                    or (not esc.get("rid") and at - eat <= ESCALATION_GAP))
                if same:
                    why = str(esc.get("why", "")).strip()
                    a.detail = f"{why} {a.detail}".strip() if why else a.detail
                    del pending[i]
                    break
            actions.append(a)

        orphans: list[Action] = []
        for a in actions:
            if a.rid:                   # a request that logged no turn (cancelled from outside) stays apart
                home = by_rid.get(a.rid)
            elif a._by_time:            # older entries: the first turn logged soon after
                home = next((t for t in turns if timedelta(0) <= t.at - a.at <= JOIN_WINDOW), None)
            else:
                home = None
            if home is None:
                orphans.append(a)
            else:
                home.actions.append(a)

        for t in turns:
            first_ai = next((a for a in t.actions if a.chosen_by == "the AI"), None)
            if first_ai is not None and first_ai._guess and first_ai._prefetchable:
                first_ai.chosen_by = "your question"
        entries += turns

        group: list[Action] = []
        for a in orphans + [None]:
            if group and (a is None or a.at - group[-1].at >= ORPHAN_GAP):
                entries.append(Entry(group[0].at, "orphan", NO_REQUEST, "", "", group))
                group = []
            if a is not None:
                group.append(a)

        for e in entries:
            e.problem = e.problem or any(a.outcome in PROBLEM_OUTCOMES for a in e.actions)
        entries.sort(key=lambda e: e.at, reverse=True)
        return [e for e in entries if e.problem] if problems_only else entries
