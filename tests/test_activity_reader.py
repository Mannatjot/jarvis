"""The Activity reader: what was asked, what JARVIS answered, and the actions each request caused."""

import json
import sqlite3
from datetime import date, datetime

import pytest

from memory.database import MemoryStore
from ui.activity import PROBLEM_OUTCOMES, ActivityReader

DAY = date(2026, 12, 11)


def at(hms: str, day: date = DAY) -> str:
    return f"{day.isoformat()}T{hms}"


@pytest.fixture
def files(tmp_path):
    db = tmp_path / "memory.db"
    MemoryStore(db).close()                       # the real schema
    return db, tmp_path / "audit.jsonl"


def turn(db, when, said, reply="OK.", rid="", channel="typed", via="router"):
    c = sqlite3.connect(db)
    c.execute("INSERT INTO conversations(at, user_text, reply, via, tools, rid, channel) VALUES (?,?,?,?,?,?,?)",
              (when, said, reply, via, "[]", rid, channel))
    c.commit()
    c.close()


def audit(path, *entries, newline=True):
    with path.open("a", encoding="utf-8") as f:
        for i, e in enumerate(entries):
            f.write(json.dumps(e) + ("\n" if newline or i < len(entries) - 1 else ""))


def ex(ts, tool="set_volume", ok=True, how="auto", rid=None, source="user", **kw):
    e = {"ts": ts, "event": "executed", "source": source, "tool": tool, "args": {"level": 40}, "risk": "safe",
         "how": how, "ok": ok, "result": "Volume is now 40%." if ok else "That failed: no helper"}
    if rid:
        e["rid"] = rid
    e.update(kw)
    return e


def test_joins_by_rid(files):
    db, log = files
    turn(db, at("10:00:09"), "volume 40", rid="r1")
    turn(db, at("10:00:20"), "hello", rid="r2")
    audit(log, ex(at("10:00:15"), rid="r1", chosen="you", summary="Set volume to 40%"))
    entries = ActivityReader(db, log).day(DAY)
    assert [e.said for e in entries] == ["hello", "volume 40"]          # newest first
    assert entries[0].actions == []
    a = entries[1].actions[0]
    assert (a.summary, a.outcome, a.chosen_by, a.detail) == ("Set volume to 40%", "done", "you", "Volume is now 40%.")
    assert entries[1].kind == "request" and entries[1].channel == "typed" and not entries[1].problem


def test_joins_old_entries_by_time(files):
    db, log = files
    turn(db, at("10:00:09"), "volume 40")
    audit(log, ex(at("10:00:05")), ex(at("09:54:00")))
    entries = ActivityReader(db, log).day(DAY)
    assert [(e.kind, len(e.actions)) for e in entries] == [("request", 1), ("orphan", 1)]
    assert entries[1].said == "(no request recorded)"


def test_escalated_merges_into_decision(files):
    db, log = files
    turn(db, at("10:01:00"), "shut down", rid="r1")
    audit(log,
          {"ts": at("10:00:50"), "event": "escalated", "source": "user", "tool": "power", "args": {},
           "to": "confirm", "why": "Shutting down closes everything.", "rid": "r1"},
          {"ts": at("10:00:55"), "event": "denied", "source": "user", "tool": "power", "args": {},
           "risk": "confirm", "how": "declined", "why": "You said no, so I didn't do it.", "rid": "r1"})
    (e,) = ActivityReader(db, log).day(DAY)
    (a,) = e.actions
    assert a.outcome == "declined" and "Shutting down closes everything." in a.detail and not e.problem


@pytest.mark.parametrize("entry, outcome", [
    (ex(at("10:00:00")), "done"),
    (ex(at("10:00:00"), how="confirmed"), "confirmed"),
    (ex(at("10:00:00"), how="gui-approved"), "clicked"),
    (ex(at("10:00:00"), ok=False), "failed"),
    ({"ts": at("10:00:00"), "event": "denied", "source": "llm", "tool": "x", "args": {}, "how": "declined",
      "why": "no"}, "declined"),
    ({"ts": at("10:00:00"), "event": "denied", "source": "llm", "tool": "x", "args": {}, "how": "gui-declined",
      "why": "no"}, "click-refused"),
    ({"ts": at("10:00:00"), "event": "denied", "source": "llm", "tool": "x", "args": {}, "how": "denied",
      "why": "Not allowed"}, "blocked"),
    ({"ts": at("10:00:00"), "event": "rejected", "source": "llm", "tool": "x", "args": {}, "why": "bad"},
     "rejected"),
    ({"ts": at("10:00:00"), "event": "cancelled", "source": "user", "tool": "x", "args": {}}, "stopped"),
    ({"ts": at("10:00:00"), "event": "emergency_stop", "cancelled_request": True}, "stopped"),
])
def test_outcomes_mapping(files, entry, outcome):
    db, log = files
    audit(log, entry)
    (e,) = ActivityReader(db, log).day(DAY)
    assert e.actions[0].outcome == outcome
    assert e.problem == (outcome in PROBLEM_OUTCOMES)


def test_notification_entry(files):
    db, log = files
    audit(log, {"ts": at("19:06:38"), "event": "notification", "source": "n8n", "text": "Heads up: the internet stopped answering."})
    (e,) = ActivityReader(db, log).day(DAY)
    assert (e.kind, e.said, e.channel, e.actions) == ("notification", "Heads up: the internet stopped answering.", "n8n", [])


def test_orphans_grouped(files):
    db, log = files
    audit(log, ex(at("10:00:00")), ex(at("10:00:30")), ex(at("10:05:00")))
    entries = ActivityReader(db, log).day(DAY)
    assert [len(e.actions) for e in entries] == [1, 2]


def test_problems_only(files):
    db, log = files
    turn(db, at("10:00:10"), "say no", rid="a")
    turn(db, at("10:01:10"), "broken", rid="b")
    turn(db, at("10:02:10"), "long one", reply="Stopped.", rid="c", via="stop")
    audit(log, {"ts": at("10:00:05"), "event": "denied", "source": "user", "tool": "power", "args": {},
                "how": "declined", "why": "no", "rid": "a"},
          ex(at("10:01:05"), ok=False, rid="b"))
    r = ActivityReader(db, log)
    assert [e.said for e in r.day(DAY, problems_only=True)] == ["long one", "broken"]
    assert len(r.day(DAY)) == 3


def test_old_chosen_by_guess(files):
    db, log = files
    turn(db, at("10:00:30"), "what's the news")
    audit(log, ex(at("10:00:10"), tool="web_search", source="llm"), ex(at("10:00:20"), tool="open_app", source="llm"))
    (e,) = ActivityReader(db, log).day(DAY)
    assert [a.chosen_by for a in e.actions] == ["your question", "the AI"]


def test_summary_fallback_for_old_entries(files):
    db, log = files
    audit(log, ex(at("10:00:00"), tool="open_app", args={"name": "Spotify"}))
    (e,) = ActivityReader(db, log).day(DAY)
    assert e.actions[0].summary == "Open app: Spotify"


def test_newest_first_and_day_filter(files):
    db, log = files
    turn(db, at("09:00:00"), "early")
    turn(db, at("18:00:00"), "late")
    turn(db, at("12:00:00", date(2026, 12, 10)), "yesterday")
    audit(log, ex(at("12:00:00", date(2026, 12, 10))))
    r = ActivityReader(db, log)
    assert [e.said for e in r.day(DAY)] == ["late", "early"]
    assert [e.said for e in r.day(date(2026, 12, 10))] == ["yesterday"]


def test_partial_last_line_waits(files):
    db, log = files
    line = json.dumps(ex(at("10:00:00")))
    log.write_text(line[:30], encoding="utf-8")
    r = ActivityReader(db, log)
    assert r.day(DAY) == []
    with log.open("a", encoding="utf-8") as f:
        f.write(line[30:] + "\n")
    assert len(r.day(DAY)) == 1


def test_missing_or_replaced_audit(files):
    db, log = files
    r = ActivityReader(db, log)
    assert r.day(DAY) == []                       # no file yet
    audit(log, *[ex(at(f"10:{m:02d}:00")) for m in range(0, 50, 2)])
    assert sum(len(e.actions) for e in r.day(DAY)) == 25
    log.write_text(json.dumps(ex(at("11:00:00"), result="new file")) + "\n", encoding="utf-8")
    (e,) = r.day(DAY)
    assert e.actions[0].detail == "new file"


def test_no_conversation_log(tmp_path):
    log = tmp_path / "audit.jsonl"
    audit(log, ex(at("10:00:00")))
    (e,) = ActivityReader(tmp_path / "missing.db", log).day(DAY)
    assert e.kind == "orphan" and not (tmp_path / "missing.db").exists()


def test_corrupt_line_skipped(files):
    db, log = files
    log.write_text("{not json\n" + json.dumps(ex(at("10:00:00"))) + "\n", encoding="utf-8")
    assert len(ActivityReader(db, log).day(DAY)) == 1


def test_db_opened_read_only(files, monkeypatch):
    db, log = files
    turn(db, at("10:00:00"), "hi")
    seen = []
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: seen.append((a, k)) or real(*a, **k))
    ActivityReader(db, log).day(DAY)
    assert seen and all("mode=ro" in str(a[0]) and k.get("uri") for a, k in seen)


def test_old_db_without_new_columns(tmp_path):
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY, at TEXT, user_text TEXT, reply TEXT, "
              "via TEXT, tools TEXT)")
    c.execute("INSERT INTO conversations(at, user_text, reply, via, tools) VALUES (?, 'old', 'yes', 'router', '[]')",
              (at("10:00:00"),))
    c.commit()
    c.close()
    (e,) = ActivityReader(db, tmp_path / "audit.jsonl").day(DAY)
    assert e.said == "old" and e.channel == ""


def test_changed(files):
    db, log = files
    r = ActivityReader(db, log)
    assert r.changed()
    assert not r.changed()
    audit(log, ex(at("10:00:00")))
    assert r.changed() and not r.changed()
    turn(db, at("10:00:01"), "hi")
    assert r.changed()


def test_long_texts_are_kept_for_the_window(files):
    db, log = files
    turn(db, at("10:00:00"), "q", reply="r" * 2000)
    (e,) = ActivityReader(db, log).day(DAY)
    assert e.answer == "r" * 2000 and isinstance(e.at, datetime)


# ---------------------------------------------------------------- final review fixes

def test_action_of_an_unlogged_request_is_not_given_to_the_next(files):
    db, log = files
    turn(db, at("10:00:30"), "the next request", rid="r2")
    audit(log, ex(at("10:00:10"), rid="r1"))            # r1 was cancelled from outside: no turn logged
    entries = ActivityReader(db, log).day(DAY)
    assert [(e.kind, len(e.actions)) for e in entries] == [("request", 0), ("orphan", 1)]


def test_emergency_stop_when_nothing_ran_is_not_put_on_the_next_request(files):
    db, log = files
    turn(db, at("10:00:30"), "later", rid="r2")
    audit(log, {"ts": at("10:00:10"), "event": "emergency_stop", "cancelled_request": False})
    entries = ActivityReader(db, log).day(DAY)
    assert entries[0].said == "later" and entries[0].actions == [] and not entries[0].problem


def test_emergency_stop_with_rid_joins_its_request(files):
    db, log = files
    turn(db, at("10:00:30"), "long one", reply="Stopped.", rid="r1", via="stop")
    audit(log, {"ts": at("10:00:20"), "event": "emergency_stop", "cancelled_request": True, "rid": "r1"})
    (e,) = ActivityReader(db, log).day(DAY)
    assert e.actions[0].outcome == "stopped"
