"""The n8n bridge against the real local n8n (set up with scripts/setup_n8n.py).

Run with:  pytest -m live tests/test_n8n_live.py
"""

import asyncio
import subprocess

import httpx
import pytest

from config.settings import load_settings
from core.tool_registry import ToolRegistry
from integrations.inbox import InboxServer
from integrations.n8n import N8nClient, build_n8n_tools, load_catalog, load_token
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover, FakeHelper

pytestmark = [pytest.mark.live]
S = load_settings()
TOKEN = load_token(S.n8n.token_path(S.paths.root))


def n8n_up() -> bool:
    try:
        return httpx.get(f"{S.n8n.url}/healthz", timeout=3, trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


if not n8n_up():
    pytest.skip("n8n is not running", allow_module_level=True)
if not TOKEN:
    pytest.skip("n8n is not set up for JARVIS (run scripts/setup_n8n.py)", allow_module_level=True)


def tools(tmp_path, token=TOKEN):
    client = N8nClient(S.n8n.url, token)
    reg = ToolRegistry(PermissionManager(FakeApprover(say_yes=False, click_yes=False)), AuditLogger(tmp_path))
    reg.register_all(build_n8n_tools(client, load_catalog()))
    return reg, client


@pytest.fixture
async def inbox():
    got: list[tuple[str, str]] = []
    server = InboxServer(S.n8n.inbox_port, TOKEN, lambda text, src: got.append((text, src)))
    try:
        await server.start()
    except OSError:
        pytest.skip(f"port {S.n8n.inbox_port} is busy (is JARVIS running?)")
    yield got
    await server.stop()


async def wait_for(got: list, seconds: float) -> bool:
    for _ in range(int(seconds * 10)):
        if got:
            return True
        await asyncio.sleep(0.1)
    return False


@pytest.mark.anyio
async def test_ping(tmp_path):
    reg, client = tools(tmp_path)
    try:
        r = await reg.execute("run_workflow", {"name": "ping"}, "llm")
    finally:
        await client.aclose()
    assert r.ok and r.message == "n8n is working."


@pytest.mark.anyio
async def test_wrong_token_is_refused_by_n8n(tmp_path):
    reg, client = tools(tmp_path, token="not-the-token")
    try:
        r = await reg.execute("run_workflow", {"name": "ping"}, "llm")
    finally:
        await client.aclose()
    assert not r.ok and "didn't accept" in r.message


@pytest.mark.anyio
async def test_text_stats(tmp_path):
    reg, client = tools(tmp_path)
    text = "The quick brown fox jumps over the lazy dog. The fox is quick! Foxes love jumping."
    try:
        r = await reg.execute("run_workflow", {"name": "text_stats", "inputs": {"text": text}}, "llm")
    finally:
        await client.aclose()
    assert r.ok, r.message
    assert r.data["result"]["words"] == 16 and r.data["result"]["sentences"] == 3
    assert "16 words in 3 sentences" in r.message and "quick" in r.message


@pytest.mark.anyio
async def test_reminder_comes_back_through_the_inbox(tmp_path, inbox):
    reg, client = tools(tmp_path)
    try:
        r = await reg.execute("run_workflow", {"name": "reminder",
                                               "inputs": {"message": "stretch your legs", "seconds": "2"}}, "llm")
        bad = await reg.execute("run_workflow", {"name": "reminder",
                                                 "inputs": {"message": "x", "seconds": "999999"}}, "llm")
    finally:
        await client.aclose()
    assert r.ok and "2 seconds" in r.message, r.message
    assert not bad.ok and "between 1 second and 24 hours" in bad.message
    assert inbox == []                                   # not yet: n8n waits in the background
    assert await wait_for(inbox, 20), "no notification from n8n"
    await asyncio.sleep(3)                               # the bad request must never notify
    assert inbox == [("Reminder: stretch your legs", "n8n")]


@pytest.mark.anyio
async def test_scheduled_morning_hello_runs_once_on_demand(inbox):
    r = await asyncio.to_thread(       # in a thread: the inbox on this event loop must answer n8n meanwhile
        subprocess.run, ["docker", "exec", "-e", "N8N_RUNNERS_BROKER_PORT=5699",   # the running n8n holds 5679
                        S.n8n.container, "n8n", "execute", "--id=jarvisMorning001"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-500:]
    assert await wait_for(inbox, 15)
    assert inbox[0][0].startswith("Good morning. It's ")


@pytest.mark.anyio
async def test_qwen_uses_n8n(tmp_path, inbox):
    try:
        httpx.get(f"{S.ollama.url}/api/version", timeout=2, trust_env=False)
    except httpx.HTTPError:
        pytest.skip("Ollama is not running")
    from core.orchestrator import Orchestrator
    jarvis = Orchestrator(S.model_copy(update={"paths": S.paths.model_copy(update={"data": tmp_path})}),
                          FakeApprover(say_yes=False, click_yes=False), helper=FakeHelper())
    tools_used = []
    jarvis.agent.on_event = lambda k, d: tools_used.append((d.get("tool"), d.get("args"))) if k == "tool_start" else None
    try:
        r1 = await jarvis.handle("Use my n8n text stats workflow on this text: "
                                 "Local models are fast. They keep data private.")
        r2 = await jarvis.handle("Have n8n remind me in 3 seconds to drink some water.")
    finally:
        await jarvis.aclose()
    assert "8 words" in r1.text and "2 sentences" in r1.text, (r1.text, tools_used)
    assert any(t == "run_workflow" and a.get("name") in ("reminder", "JARVIS Reminder") for t, a in tools_used), tools_used
    assert await wait_for(inbox, 20), (r2.text, tools_used)
    assert "water" in inbox[0][0].lower()
