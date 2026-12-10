"""The n8n bridge against the real local n8n (set up with scripts/setup_n8n.py).

Run with:  pytest -m live tests/test_n8n_live.py
"""

import asyncio
import re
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


def tools(tmp_path, token=TOKEN, say_yes=False):
    client = N8nClient(S.n8n.url, token, timeout=60)
    reg = ToolRegistry(PermissionManager(FakeApprover(say_yes=say_yes, click_yes=False)), AuditLogger(tmp_path))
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
    assert await wait_for(inbox, 30)
    assert re.match(r"Good (morning|afternoon|evening)\. It's \w+day \d+ \w+\. ", inbox[0][0]), inbox
    assert "Top headlines:" in inbox[0][0]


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
    assert any(t == "reminder" or (t == "run_workflow" and a.get("name") in ("reminder", "JARVIS Reminder"))
               for t, a in tools_used), tools_used          # by its own name, or through run_workflow
    assert await wait_for(inbox, 20), (r2.text, tools_used)
    assert "water" in inbox[0][0].lower()


# ---------------------------------------------------------------- the information workflows (live public data)

async def run(reg, name, **inputs):
    return await reg.execute("run_workflow", {"name": name, "inputs": inputs}, "llm")


@pytest.mark.anyio
async def test_information_workflows(tmp_path):
    reg, client = tools(tmp_path)
    try:
        weather = await run(reg, "weather", place="Delhi")
        fx = await run(reg, "exchange_rate", **{"from": "usd"}, to="inr", amount="10")
        coin = await run(reg, "crypto_price", coin="btc", currency="usd")
        news = await run(reg, "news", topic="cricket")
        health = await run(reg, "health")
        nowhere = await run(reg, "weather", place="Qwxzzy Nowhereville")
    finally:
        await client.aclose()
    assert weather.ok and re.search(r"In Delhi it's -?\d+°C", weather.message), weather.message
    assert fx.ok and 0 < fx.data["result"]["rate"] and "10 USD is" in fx.message, fx.message
    assert coin.ok and coin.data["result"]["prices"]["usd"] > 0, coin.message
    assert news.ok and len(news.data["result"]["items"]) >= 1 and news.message.startswith("Latest on cricket:")
    assert health.ok and all(health.data["result"]["status"].values()), health.message
    assert not nowhere.ok and "couldn't find a place" in nowhere.message


# ---------------------------------------------------------------- lists kept inside n8n: add, list, remove

@pytest.mark.anyio
async def test_routine_add_list_remove(tmp_path):
    reg, client = tools(tmp_path, say_yes=True)               # removing asks yes/no first
    try:
        added = await run(reg, "routine_add", text="live test routine", time="3:17 am", days="sundays")
        listed = await run(reg, "routines")
        number = next(r["id"] for r in listed.data["result"]["routines"] if r["text"] == "live test routine")
        removed = await run(reg, "routine_remove", number=str(number))
        after = await run(reg, "routines")
        bad = await run(reg, "routine_add", text="x", time="25:61")
    finally:
        await client.aclose()
    assert added.ok and "Every Sun at 3:17 AM" in added.message, added.message
    assert removed.ok and "live test routine" in removed.message
    assert all(r["text"] != "live test routine" for r in after.data["result"]["routines"])
    assert not bad.ok and "I need a time" in bad.message


@pytest.mark.anyio
async def test_a_routine_fires_through_the_inbox(tmp_path, inbox):
    """The every-minute check in n8n finds the routine and tells JARVIS (takes up to two minutes)."""
    from datetime import datetime, timedelta
    reg, client = tools(tmp_path, say_yes=True)
    when = datetime.now() + timedelta(seconds=75)
    try:
        added = await run(reg, "routine_add", text="live routine ticker test", time=when.strftime("%H:%M"))
        assert added.ok, added.message
        assert await wait_for(inbox, 150), "the routine never fired"
    finally:
        listed = await run(reg, "routines")
        for r in listed.data["result"]["routines"]:
            if r["text"] == "live routine ticker test":
                await run(reg, "routine_remove", number=str(r["id"]))
        await client.aclose()
    assert inbox == [("Reminder: live routine ticker test.", "n8n")]


@pytest.mark.anyio
async def test_page_watch_add_list_remove(tmp_path):
    reg, client = tools(tmp_path, say_yes=True)
    try:
        added = await run(reg, "watch_add", url="https://example.com/", contains="Example Domain", label="live test page")
        listed = await run(reg, "watches")
        number = next(w["id"] for w in listed.data["result"]["watches"] if w["label"] == "live test page")
        removed = await run(reg, "watch_remove", number=str(number))
        local = await run(reg, "watch_add", url="http://192.168.1.1/")             # refused before n8n is asked
        sneaky = await client.run(load_catalog()["watch_add"], {"url": "http://127.0.0.1:8766/notify"})   # n8n refuses too
    finally:
        await client.aclose()
    assert added.ok and "It already shows" in added.message, added.message
    assert removed.ok and "Stopped watching live test page" in removed.message
    assert not local.ok and "not ones on this PC" in local.message
    assert sneaky["ok"] is False and "cannot be watched" in sneaky["say"]


@pytest.mark.anyio
async def test_price_alert_add_list_remove(tmp_path):
    reg, client = tools(tmp_path, say_yes=True)
    try:
        added = await run(reg, "alert_add", asset="bitcoin", direction="below", price="1", currency="usd")
        already = await run(reg, "alert_add", asset="bitcoin", direction="above", price="1", currency="usd")
        listed = await run(reg, "alerts")
        number = next(a["id"] for a in listed.data["result"]["alerts"] if a.get("coin") == "bitcoin" and a["price"] == 1)
        removed = await run(reg, "alert_remove", number=str(number))
    finally:
        await client.aclose()
    assert added.ok and "Bitcoin goes below 1 USD" in added.message, added.message
    assert not already.ok and "already above" in already.message
    assert removed.ok


@pytest.mark.anyio
async def test_removing_needs_a_yes(tmp_path):
    reg, client = tools(tmp_path, say_yes=False)
    try:
        r = await run(reg, "routine_remove", number="999")
    finally:
        await client.aclose()
    assert not r.ok and "999" not in r.message                 # refused before n8n was asked


@pytest.mark.anyio
async def test_qwen_sets_up_a_routine(tmp_path):
    """A phrasing the router doesn't know: the model has to pick routine_add and fill the inputs."""
    try:
        httpx.get(f"{S.ollama.url}/api/version", timeout=2, trust_env=False)
    except httpx.HTTPError:
        pytest.skip("Ollama is not running")
    from core.orchestrator import Orchestrator
    jarvis = Orchestrator(S.model_copy(update={"paths": S.paths.model_copy(update={"data": tmp_path})}),
                          FakeApprover(say_yes=True, click_yes=False), helper=FakeHelper())
    tools_used = []
    jarvis.agent.on_event = lambda k, d: tools_used.append((d.get("tool"), d.get("args"))) if k == "tool_start" else None
    try:
        r = await jarvis.handle("Could you set up a repeating reminder so that on Sundays at 8 in the morning "
                                "I'm told to water the plants?")
        listed = await jarvis.registry.execute("run_workflow", {"name": "routines"}, "user")
        mine = [x for x in listed.data["result"]["routines"] if "plant" in x["text"].lower()]
        for x in mine:
            await jarvis.registry.execute("run_workflow", {"name": "routine_remove", "inputs": {"number": str(x["id"])}}, "user")
    finally:
        await jarvis.aclose()
    assert mine and mine[0]["time"] == "08:00" and mine[0]["days"] == ["sun"], (r.text, tools_used, mine)
