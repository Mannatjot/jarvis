"""Each action is linked to the request that caused it, with who chose it and a readable summary
(for the dashboard's Activity screen)."""

import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from security.audit_logger import AuditLogger, new_rid, prefetch_scope, request_scope
from tests.fakes import FakeLLM, text_reply, tool_reply
from tests.test_memory import jarvis


def _entries(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_record_stamps_rid_and_chosen(tmp_path):
    a = AuditLogger(tmp_path)
    with request_scope("r1"):
        a.record("executed", source="user", tool="x")
    a.record("executed", source="user", tool="y")
    first, second = _entries(a.path)
    assert first["rid"] == "r1" and first["chosen"] == "you"
    assert "rid" not in second


def test_prefetch_is_your_question(tmp_path):
    a = AuditLogger(tmp_path)
    with prefetch_scope():
        a.record("executed", source="llm", tool="web_search")
    a.record("executed", source="llm", tool="open_app")
    a.record("notification", source="n8n", text="hi")
    a.record("emergency_stop", cancelled_request=True)
    e = _entries(a.path)
    assert [x.get("chosen") for x in e] == ["your question", "the AI", "n8n", None]


def test_new_rid_is_unique():
    assert len({new_rid() for _ in range(500)}) == 500


@pytest.mark.anyio
async def test_registry_records_summary(tmp_path):
    j, _ = jarvis(tmp_path)
    try:
        await j.registry.execute("set_volume", {"level": 40}, "user")
        e = _entries(j.audit.path)[-1]
        assert e["event"] == "executed" and e["summary"] == j.registry._tools["set_volume"].describe(
            j.registry._tools["set_volume"].params(level=40))
        assert e["summary"]
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_handle_links_turn_and_actions(tmp_path):
    j, _ = jarvis(tmp_path)
    try:
        await j.handle("volume 40", channel="typed")
        e = [x for x in _entries(j.audit.path) if x["event"] == "executed"][-1]
        turn = j.memory.turns(datetime.now() - timedelta(minutes=1), datetime.now() + timedelta(minutes=1))[-1]
        assert e["rid"] and turn.rid == e["rid"] and turn.channel == "typed" and e["chosen"] == "you"
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_agent_prefetch_marked(tmp_path):
    llm = FakeLLM(tool_reply(("list_timers", {})), text_reply("No timers."))
    j, _ = jarvis(tmp_path, llm)
    try:
        await j.agent.handle("any timers?", first_call=("list_timers", {}))
        e = [x for x in _entries(j.audit.path) if x["event"] == "executed"]
        assert [x["chosen"] for x in e] == ["your question", "the AI"]
    finally:
        await j.aclose()


def test_old_db_gets_columns(tmp_path):
    from memory.database import MemoryStore
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, "
              "user_text TEXT NOT NULL, reply TEXT NOT NULL, via TEXT NOT NULL DEFAULT '', "
              "tools TEXT NOT NULL DEFAULT '[]')")
    c.execute("INSERT INTO conversations(at, user_text, reply) VALUES (?, 'old', 'yes')",
              (datetime.now().isoformat(timespec="seconds"),))
    c.commit()
    c.close()
    s = MemoryStore(db)
    s.log_turn("hi", "hello", "router", [], rid="a", channel="voice")
    turns = s.turns(datetime.now() - timedelta(minutes=1), datetime.now() + timedelta(minutes=1))
    assert [(t.user_text, t.rid, t.channel) for t in turns] == [("old", "", ""), ("hi", "a", "voice")]
    s.close()


def test_tests_never_write_real_audit(tmp_path):
    from config.settings import Settings
    from core.orchestrator import Orchestrator
    from tests.fakes import FakeApprover, FakeHelper
    real = Settings()
    j = Orchestrator(real, FakeApprover(), helper=FakeHelper(), llm=FakeLLM())
    assert not j.audit.path.resolve().is_relative_to((real.paths.data / "audit").resolve())


@pytest.mark.anyio
async def test_emergency_stop_records_the_request_it_stopped(tmp_path):
    import asyncio
    j, _ = jarvis(tmp_path)
    try:
        j._task = asyncio.ensure_future(asyncio.sleep(10))
        j._rid = "r9"
        j.emergency_stop()
        e = _entries(j.audit.path)[-1]
        assert e["event"] == "emergency_stop" and e["rid"] == "r9" and e["cancelled_request"] is True
    finally:
        await j.aclose()
