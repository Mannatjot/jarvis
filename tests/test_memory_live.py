"""Phase 8 memory with the real model (qwen2.5:7b through Ollama). Each test uses its own memory file.

  pytest -m live tests/test_memory_live.py
"""

import tempfile
from pathlib import Path

import httpx
import pytest

from config.settings import load_settings
from tests.fakes import FakeApprover, FakeHelper

pytestmark = [pytest.mark.live, pytest.mark.anyio]
S = load_settings()


@pytest.fixture(autouse=True, scope="module")
def ollama_up():
    try:
        httpx.get(f"{S.ollama.url}/api/version", timeout=2, trust_env=False)
    except httpx.HTTPError:
        pytest.skip("Ollama is not running")


def jarvis(say_yes=True):
    from core.orchestrator import Orchestrator
    d = Path(tempfile.mkdtemp())
    s = S.model_copy(update={"paths": S.paths.model_copy(update={"data": d})})
    approver = FakeApprover(say_yes=say_yes, click_yes=False)
    j = Orchestrator(s, approver, helper=FakeHelper({"open-app": {"ok": True, "name": "Spotify"}}))
    used = []
    j.agent.on_event = lambda k, d: used.append((d.get("tool"), d.get("args"))) if k == "tool_start" else None
    return j, approver, used


async def test_the_model_answers_from_memory():
    j, _, _ = jarvis()
    try:
        j.memory.add("I like jazz", "preference")
        j.memory.add("I'm working on my thesis report, due Friday", "task")
        music = await j.handle("What kind of music do I like?")
        work = await j.handle("What am I working on at the moment?")
    finally:
        await j.aclose()
    assert "jazz" in music.text.lower() and "thesis" in work.text.lower(), (music.text, work.text)


async def test_the_model_saves_only_after_a_yes():
    j, approver, used = jarvis(say_yes=False)
    try:
        r = await j.handle("I always want short answers from you from now on, store that as a preference.")
        items = j.memory.items()
    finally:
        await j.aclose()
    assert approver.asked and approver.asked[0].startswith("Remember: "), (r.text, used)
    assert items == [] and r.text == "You said no, so I didn't do it."


async def test_no_false_promise_to_remember():
    j, _, _ = jarvis()
    try:
        r = await j.handle("I just moved to Pune.")
        saved = j.memory.items()
    finally:
        await j.aclose()
    assert saved or not j._MEMORY_CLAIM.search(r.text), r.text


async def test_what_did_we_do_today():
    j, _, used = jarvis()
    try:
        for t in ["open spotify", "volume 30", "what's the time"]:
            await j.handle(t)
        r = await j.handle("What did we do today?")
    finally:
        await j.aclose()
    assert ("recall", {"day": "today"}) in used and "spotify" in r.text.lower(), (r.text, used)


async def test_the_model_opens_a_saved_place():
    j, _, used = jarvis()
    opened = []

    async def opener(kind, target):
        from core.tool_registry import ToolResult
        opened.append(target)
        return ToolResult(True, f"Opened {target}.")
    j._open_target = opener
    from tools.memory_tools import build_memory_tools
    j.registry._tools["open_place"] = [t for t in build_memory_tools(j.memory, opener) if t.name == "open_place"][0]
    try:
        j.memory.save_place("thesis", r"E:\Projects\Thesis")
        await j.handle("Can you pull up my thesis stuff?")
    finally:
        await j.aclose()
    assert opened == [r"E:\Projects\Thesis"], used
