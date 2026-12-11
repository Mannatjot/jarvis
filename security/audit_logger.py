"""Append-only audit trail of every action JARVIS was asked to take.

One JSON object per line in data/audit/audit.jsonl: when, who asked (user or llm),
which tool, the arguments, the decision, and the outcome. Proposed destructive
operations are recorded even when they are refused.
"""

from __future__ import annotations

import contextvars
import itertools
import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

_MAX_STR = 500

# The request being handled (its id goes on every entry recorded meanwhile), and whether the tool now
# running was picked by code from the user's own words (a web search for a web question) rather than
# chosen by the AI. Context variables, so tools don't have to pass them along.
_REQUEST: contextvars.ContextVar[str] = contextvars.ContextVar("jarvis_request", default="")
_PREFETCH: contextvars.ContextVar[bool] = contextvars.ContextVar("jarvis_prefetch", default=False)
_COUNT = itertools.count()


def new_rid() -> str:
    """A short id for one request, unique in this run and across runs."""
    return f"{int(time.time() * 1000):x}-{next(_COUNT):x}"


@contextmanager
def request_scope(rid: str):
    token = _REQUEST.set(rid)
    try:
        yield
    finally:
        _REQUEST.reset(token)


@contextmanager
def prefetch_scope():
    token = _PREFETCH.set(True)
    try:
        yield
    finally:
        _PREFETCH.reset(token)


def _chosen(source: str) -> str:
    if source == "user":
        return "you"
    if source == "llm":
        return "your question" if _PREFETCH.get() else "the AI"
    return source


def _clip(value: Any) -> Any:
    if isinstance(value, str):
        from memory.secrets import redact          # passwords, codes and keys never reach the log
        value = redact(value)
        return value if len(value) <= _MAX_STR else value[:_MAX_STR] + f"... (+{len(value) - _MAX_STR} chars)"
    if isinstance(value, dict):
        return {str(k): _clip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip(v) for v in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _clip(str(value))


class AuditLogger:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "audit.jsonl"
        self._lock = threading.Lock()

    def record(self, event: str, **fields: Any) -> None:
        entry = {"ts": datetime.now().isoformat(timespec="seconds"), "event": event, **_clip(fields)}
        if _REQUEST.get():
            entry["rid"] = _REQUEST.get()
        if isinstance(fields.get("source"), str) and "chosen" not in fields:
            entry["chosen"] = _chosen(fields["source"])
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def tail(self, n: int = 20) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        return [json.loads(x) for x in lines if x.strip()]
