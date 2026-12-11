"""JARVIS's long-term memory: one SQLite file on this PC (data/memory.db by default).

What it keeps:
  items          what the user asked JARVIS to remember: preferences, facts, task context,
                 saved places ("projects" -> E:\\Projects) and custom commands ("good night" -> ...)
  usage          how often each app, folder and website was opened (to guess misheard names)
  conversations  every exchange, with passwords, codes and long numbers hidden first

Nothing here is ever sent anywhere. Secrets are refused (memory/secrets.py). The user can list,
change and remove every item; `python main.py memory` does it from a terminal.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from memory.secrets import redact, secret_reason

KINDS = ("preference", "fact", "task", "place", "command")

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',        -- place name or command phrase (lower case); '' otherwise
    text TEXT NOT NULL,                   -- the memory itself; for a command, what it does
    target TEXT NOT NULL DEFAULT '',      -- for a place: the folder, file or web address
    source TEXT NOT NULL DEFAULT 'user',  -- 'user' (said it) or 'ai' (the model saved it, after a yes)
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    uses INTEGER NOT NULL DEFAULT 0,
    last_used TEXT
);
CREATE INDEX IF NOT EXISTS items_kind ON items(kind);
CREATE TABLE IF NOT EXISTS usage (
    kind TEXT NOT NULL,                   -- app, folder, website
    target TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    last_used TEXT NOT NULL,
    PRIMARY KEY (kind, target)
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    user_text TEXT NOT NULL,
    reply TEXT NOT NULL,
    via TEXT NOT NULL DEFAULT '',
    tools TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS conversations_at ON conversations(at);
"""


class MemoryRefused(ValueError):
    """Not stored: a secret, empty, or too long. The message is user-readable."""


@dataclass(frozen=True)
class Item:
    id: int
    kind: str
    name: str
    text: str
    target: str
    source: str
    created: str
    updated: str

    def describe(self) -> str:
        if self.kind == "place":
            return f"place “{self.name}”: {self.target}"
        if self.kind == "command":
            return f"command “{self.name}”: {self.text}"
        return f"{self.kind}: {self.text}"


@dataclass(frozen=True)
class Turn:
    at: str
    user_text: str
    reply: str
    via: str
    tools: list[str]
    rid: str = ""          # the request id its actions carry in the audit log
    channel: str = ""      # "voice" or "typed"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", text.lower())).strip()


_STOP = {"the", "a", "an", "my", "i", "me", "is", "are", "to", "of", "and", "in", "on", "for", "that", "this", "it",
         "what", "do", "you", "about", "remember", "know", "with", "at", "be", "was", "we", "did"}


def _words(text: str) -> set[str]:
    return {w for w in _key(text).split() if w not in _STOP and len(w) > 1}


class MemoryStore:
    MAX_TEXT = 500

    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            have = {r["name"] for r in self._db.execute("PRAGMA table_info(conversations)")}
            for col in ("rid", "channel"):          # older memory files
                if col not in have:
                    self._db.execute(f"ALTER TABLE conversations ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            self._db.commit()
        self.last_item: int | None = None       # "forget that": the item most recently saved, shown or found

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _rows(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    @staticmethod
    def _item(row: sqlite3.Row) -> Item:
        return Item(row["id"], row["kind"], row["name"], row["text"], row["target"], row["source"],
                    row["created"], row["updated"])

    @classmethod
    def _check(cls, *texts: str) -> None:
        for t in texts:
            if not t.strip():
                raise MemoryRefused("There's nothing to remember.")
            if len(t) > cls.MAX_TEXT:
                raise MemoryRefused(f"That's too long to remember ({cls.MAX_TEXT} characters at most).")
            if (why := secret_reason(t)):
                raise MemoryRefused(why)

    # ---------------------------------------------------------------- preferences, facts, task context

    def add(self, text: str, kind: str = "fact", source: str = "user") -> Item:
        text = re.sub(r"\s+", " ", text).strip().rstrip(".")
        if kind not in ("preference", "fact", "task"):
            raise ValueError(kind)
        self._check(text)
        for it in self.items(kind):                     # the same thing again: don't store it twice
            if _key(it.text) == _key(text):
                self.last_item = it.id
                return it
        now = _now()
        cur = self._exec("INSERT INTO items(kind, text, source, created, updated) VALUES (?,?,?,?,?)",
                         (kind, text, source, now, now))
        self.last_item = cur.lastrowid
        return self.get(cur.lastrowid)

    def get(self, item_id: int) -> Item | None:
        rows = self._rows("SELECT * FROM items WHERE id=?", (item_id,))
        return self._item(rows[0]) if rows else None

    def items(self, kind: str | None = None) -> list[Item]:
        if kind:
            rows = self._rows("SELECT * FROM items WHERE kind=? ORDER BY id", (kind,))
        else:
            rows = self._rows("SELECT * FROM items ORDER BY id")
        return [self._item(r) for r in rows]

    def update(self, item_id: int, text: str) -> Item:
        it = self.get(item_id)
        if it is None:
            raise MemoryRefused(f"There's no memory number {item_id}.")
        text = re.sub(r"\s+", " ", text).strip().rstrip(".")
        self._check(text)
        if it.kind == "place":
            self._exec("UPDATE items SET target=?, updated=? WHERE id=?", (text, _now(), item_id))
        else:
            self._exec("UPDATE items SET text=?, updated=? WHERE id=?", (text, _now(), item_id))
        self.last_item = item_id
        return self.get(item_id)

    def remove(self, item_id: int) -> Item | None:
        it = self.get(item_id)
        if it:
            self._exec("DELETE FROM items WHERE id=?", (item_id,))
            if self.last_item == item_id:
                self.last_item = None
        return it

    def search(self, query: str, limit: int = 8) -> list[Item]:
        """Items sharing words with the query, best first."""
        q = _words(query)
        if not q:
            return []
        scored = []
        for it in self.items():
            w = _words(f"{it.name} {it.text} {it.target} {it.kind}")
            hits = len(q & w) + sum(1 for a in q for b in w if a != b and len(a) > 3 and (a in b or b in a)) * 0.5
            if hits:
                scored.append((hits, it.id, it))
        scored.sort(key=lambda s: (-s[0], -s[1]))
        return [it for _, _, it in scored[:limit]]

    # ---------------------------------------------------------------- places ("remember this folder as projects")

    def save_place(self, name: str, target: str, source: str = "user") -> Item:
        name, target = _key(name), target.strip()
        self._check(name, target)
        now = _now()
        old = self.place(name)
        if old:
            self._exec("UPDATE items SET target=?, updated=? WHERE id=?", (target, now, old.id))
            self.last_item = old.id
            return self.get(old.id)
        cur = self._exec("INSERT INTO items(kind, name, text, target, source, created, updated) VALUES "
                         "('place',?,?,?,?,?,?)", (name, name, target, source, now, now))
        self.last_item = cur.lastrowid
        return self.get(cur.lastrowid)

    def place(self, name: str) -> Item | None:
        key = re.sub(r"^(?:my|the) ", "", _key(name))
        for it in self.items("place"):
            if it.name == key or re.sub(r"^(?:my|the) ", "", it.name) == key:
                return it
        return None

    # ---------------------------------------------------------------- custom commands ("when I say X, do Y")

    def add_command(self, phrase: str, action: str, source: str = "user") -> Item:
        phrase, action = _key(phrase), re.sub(r"\s+", " ", action).strip()
        self._check(phrase, action)
        if _key(action) == phrase:
            raise MemoryRefused("A command can't just repeat itself.")
        now = _now()
        old = self.command(phrase)
        if old:
            self._exec("UPDATE items SET text=?, updated=? WHERE id=?", (action, now, old.id))
            self.last_item = old.id
            return self.get(old.id)
        cur = self._exec("INSERT INTO items(kind, name, text, source, created, updated) VALUES "
                         "('command',?,?,?,?,?)", (phrase, action, source, now, now))
        self.last_item = cur.lastrowid
        return self.get(cur.lastrowid)

    def command(self, said: str) -> Item | None:
        key = _key(re.sub(r"^(?:hey |ok |okay )?jarvis\b[, ]*", "", said.strip(), flags=re.I))
        for it in self.items("command"):
            if it.name == key:
                return it
        return None

    def used(self, item_id: int) -> None:
        self._exec("UPDATE items SET uses=uses+1, last_used=? WHERE id=?", (_now(), item_id))

    # ---------------------------------------------------------------- frequently used apps, folders, sites

    def note_use(self, kind: str, target: str) -> None:
        target = target.strip()
        if not target or secret_reason(target):
            return
        self._exec("INSERT INTO usage(kind, target, count, last_used) VALUES (?,?,1,?) "
                   "ON CONFLICT(kind, target) DO UPDATE SET count=count+1, last_used=excluded.last_used",
                   (kind, target.lower() if kind == "app" else target, _now()))

    def frequent(self, kind: str, limit: int = 6) -> list[tuple[str, int]]:
        rows = self._rows("SELECT target, count FROM usage WHERE kind=? ORDER BY count DESC, last_used DESC LIMIT ?",
                          (kind, limit))
        return [(r["target"], r["count"]) for r in rows]

    # ---------------------------------------------------------------- conversations

    def log_turn(self, user_text: str, reply: str, via: str = "", tools: list[str] | None = None,
                 rid: str = "", channel: str = "") -> None:
        self._exec("INSERT INTO conversations(at, user_text, reply, via, tools, rid, channel) VALUES (?,?,?,?,?,?,?)",
                   (_now(), redact(user_text)[:1000], redact(reply)[:2000], via, json.dumps(tools or []), rid, channel))

    def turns(self, start: datetime, end: datetime, limit: int = 200) -> list[Turn]:
        rows = self._rows("SELECT * FROM conversations WHERE at >= ? AND at < ? ORDER BY id LIMIT ?",
                          (start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds"), limit))
        return [self._turn(r) for r in rows]

    def search_turns(self, query: str, limit: int = 6) -> list[Turn]:
        q = _words(query)
        if not q:
            return []
        rows = self._rows("SELECT * FROM conversations ORDER BY id DESC LIMIT 2000")
        scored = []
        for r in rows:
            w = _words(r["user_text"] + " " + r["reply"])
            hits = len(q & w)
            if hits:
                scored.append((hits, r["id"], r))
        scored.sort(key=lambda s: (-s[0], -s[1]))
        return [self._turn(r) for _, _, r in scored[:limit]]

    @staticmethod
    def _turn(r: sqlite3.Row) -> Turn:
        return Turn(r["at"], r["user_text"], r["reply"], r["via"], json.loads(r["tools"]), r["rid"], r["channel"])

    # ---------------------------------------------------------------- what the model is told

    def prompt_note(self, max_chars: int = 1200) -> str:
        """A short block for the system prompt. Stable between changes, so Ollama's cache keeps working."""
        lines = []
        for kind, label in (("preference", "Preferences"), ("task", "Current tasks"), ("fact", "Facts")):
            its = self.items(kind)[-12:]
            if its:
                lines.append(f"{label}: " + "; ".join(it.text for it in its) + ".")
        places = self.items("place")
        if places:
            lines.append("Saved places (open with open_place): " + "; ".join(f"{p.name} = {p.target}" for p in places[-15:]) + ".")
        commands = self.items("command")
        if commands:
            lines.append("The user's own commands: " + "; ".join(f"“{c.name}” does: {c.text}" for c in commands[-10:]) + ".")
        apps = [t for t, _ in self.frequent("app", 8)]
        if apps:
            lines.append("Apps the user opens most: " + ", ".join(apps) + ".")
        folders = [t for t, _ in self.frequent("folder", 5)]
        if folders:
            lines.append("Folders the user opens most: " + ", ".join(folders) + ".")
        text = "\n".join(lines)
        return text[:max_chars].rsplit("\n", 1)[0] if len(text) > max_chars else text


# ---------------------------------------------------------------- days ("what did we do yesterday")

_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def day_range(text: str, now: datetime | None = None) -> tuple[datetime, datetime, str] | None:
    """'yesterday' -> (start, end, 'yesterday'). Weekdays mean the last one (today if it's today).
    Also: today, day before yesterday, this week, last week, '9 december', 'december 9'."""
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    s = re.sub(r"\s+", " ", re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", (text or "today").lower())).strip(" ?.")
    s = re.sub(r"^(on|the|last|this past) ", lambda m: "" if m[1] != "last" else "last ", s)
    if s in ("", "today", "this morning", "this evening", "tonight"):
        return today, today + timedelta(days=1), "today"
    if s in ("yesterday", "last night"):
        return today - timedelta(days=1), today, "yesterday"
    if s == "day before yesterday":
        return today - timedelta(days=2), today - timedelta(days=1), "the day before yesterday"
    if s in ("this week", "the past week", "past week", "last 7 days"):
        return today - timedelta(days=6), today + timedelta(days=1), "this past week"
    if s == "last week":
        start = today - timedelta(days=today.weekday() + 7)
        return start, start + timedelta(days=7), "last week"
    m = re.fullmatch(r"(last )?(mon|tues|wednes|thurs|fri|satur|sun)day", s)
    if m:
        back = (today.weekday() - _DAYS.index(m[2] + "day")) % 7
        if m[1] and back == 0:
            back = 7
        d = today - timedelta(days=back)
        return d, d + timedelta(days=1), d.strftime("%A %d %B").replace(" 0", " ")
    m = re.fullmatch(r"(\d{1,2}) ([a-z]{3})[a-z]*|([a-z]{3})[a-z]* (\d{1,2})", s)
    if m:
        day, mon = (int(m[1]), m[2]) if m[1] else (int(m[4]), m[3])
        if mon in _MONTHS:
            try:
                d = today.replace(month=_MONTHS.index(mon) + 1, day=day)
            except ValueError:
                return None
            if d > today:
                d = d.replace(year=d.year - 1)
            return d, d + timedelta(days=1), d.strftime("%A %d %B").replace(" 0", " ")
    return None
