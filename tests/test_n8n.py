"""n8n bridge without a real n8n: a mock HTTP transport, the real inbox server on a random port,
and checks that the sample workflow files match the catalogue."""

import asyncio
import json

import httpx
import pytest

from core.router import plan
from core.tool_registry import ToolRegistry
from integrations.inbox import InboxServer, clean_text
from integrations.n8n import (CATALOG_FILE, TOKEN_HEADER, WORKFLOW_DIR, N8nClient, Workflow, build_n8n_tools,
                              create_token, find_workflow, load_catalog, load_token)
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover

TOKEN = "test-token-123"


def mock_n8n(seen: list):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.headers.get(TOKEN_HEADER) != TOKEN:
            return httpx.Response(403, json={"code": 403, "message": "Authorization data is wrong!"})
        path = req.url.path
        body = json.loads(req.content or b"{}")
        if path == "/webhook/jarvis-ping":
            return httpx.Response(200, json={"ok": True, "say": "n8n is working."})
        if path == "/webhook/jarvis-text-stats":
            return httpx.Response(200, json={"ok": True, "words": len(body["text"].split()),
                                             "say": f"That text has {len(body['text'].split())} words."})
        if path == "/webhook/jarvis-raw":
            return httpx.Response(200, json={"rows": 3, "total": 42})
        if path == "/webhook/jarvis-broken":
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(404, json={"message": "not registered"})
    return httpx.MockTransport(handler)


CATALOG = {
    "ping": Workflow("ping", "JARVIS Ping", "Checks n8n.", path="jarvis-ping"),
    "text_stats": Workflow("text_stats", "JARVIS Text Stats", "Counts words.", path="jarvis-text-stats",
                           inputs={"text": "the text"}),
    "raw": Workflow("raw", "JARVIS Raw", "Returns data.", path="jarvis-raw"),
    "broken": Workflow("broken", "JARVIS Broken", "Fails.", path="jarvis-broken"),
    "missing": Workflow("missing", "JARVIS Missing", "Not in n8n.", path="jarvis-missing"),
    "send_email": Workflow("send_email", "JARVIS Send Email", "Sends mail.", path="jarvis-ping", risk="manual",
                           inputs={"to": "who", "text": "what"}),
    "scheduled": Workflow("scheduled", "JARVIS Morning", "Scheduled."),
}


def make(tmp_path, token=TOKEN, approver=None):
    seen: list = []
    client = N8nClient("http://127.0.0.1:5678", token, transport=mock_n8n(seen))
    approver = approver or FakeApprover(say_yes=False, click_yes=False)
    reg = ToolRegistry(PermissionManager(approver), AuditLogger(tmp_path))
    reg.register_all(build_n8n_tools(client, CATALOG))
    return reg, seen, approver


# ---------------------------------------------------------------- running workflows

@pytest.mark.anyio
async def test_run_sends_the_token_and_speaks_the_say_field(tmp_path):
    reg, seen, _ = make(tmp_path)
    r = await reg.execute("run_workflow", {"name": "ping"}, "llm")
    assert r.ok and r.final and r.message == "n8n is working."
    assert seen[0].headers[TOKEN_HEADER] == TOKEN and seen[0].url.host == "127.0.0.1"


@pytest.mark.anyio
async def test_inputs_are_passed_and_checked(tmp_path):
    reg, seen, _ = make(tmp_path)
    r = await reg.execute("run_workflow", {"name": "text stats", "inputs": {"text": "one two three"}}, "llm")
    assert r.ok and "3 words" in r.message and json.loads(seen[0].content) == {"text": "one two three"}
    r = await reg.execute("run_workflow", {"name": "text_stats"}, "llm")
    assert not r.ok and "needs: text" in r.message
    r = await reg.execute("run_workflow", {"name": "ping", "inputs": {"x": "1"}}, "llm")
    assert not r.ok and "doesn't take x" in r.message
    assert len(seen) == 1
    r = await reg.execute("run_workflow", {"name": "text_stats", "inputs": {"text": 42}}, "llm")   # numbers -> text
    assert r.ok and json.loads(seen[-1].content) == {"text": "42"}


@pytest.mark.anyio
async def test_data_without_a_say_field_goes_to_the_model(tmp_path):
    reg, _, _ = make(tmp_path)
    r = await reg.execute("run_workflow", {"name": "raw"}, "llm")
    assert r.ok and not r.final and '"total": 42' in r.message


@pytest.mark.anyio
@pytest.mark.parametrize("name, token, words", [
    ("missing", TOKEN, "isn't switched on"),
    ("broken", TOKEN, "had a problem"),
    ("ping", "wrong", "didn't accept"),
    ("ping", None, "setup_n8n.py"),
])
async def test_errors_become_short_messages(tmp_path, name, token, words):
    reg, _, _ = make(tmp_path, token=token)
    r = await reg.execute("run_workflow", {"name": name}, "llm")
    assert not r.ok and words in r.message


@pytest.mark.anyio
async def test_n8n_not_running(tmp_path):
    def down(req):
        raise httpx.ConnectError("refused")
    client = N8nClient("http://127.0.0.1:5678", TOKEN, transport=httpx.MockTransport(down))
    reg = ToolRegistry(PermissionManager(FakeApprover()), AuditLogger(tmp_path))
    reg.register_all(build_n8n_tools(client, CATALOG))
    r = await reg.execute("run_workflow", {"name": "ping"}, "llm")
    assert not r.ok and "isn't running" in r.message


@pytest.mark.anyio
async def test_only_catalogue_workflows_run(tmp_path):
    reg, seen, _ = make(tmp_path)
    for name in ("delete everything", "scheduled", "../admin"):
        r = await reg.execute("run_workflow", {"name": name}, "llm")
        assert not r.ok and "no n8n workflow" in r.message
    assert seen == []


@pytest.mark.anyio
async def test_a_workflows_own_risk_level_is_applied(tmp_path):
    reg, seen, approver = make(tmp_path)
    r = await reg.execute("run_workflow", {"name": "send email", "inputs": {"to": "a@b.c", "text": "hi"}}, "llm")
    assert not r.ok and seen == []
    assert "JARVIS Send Email" in approver.dialogs[0] and "a@b.c" in approver.dialogs[0]
    reg, seen, _ = make(tmp_path, approver=FakeApprover(click_yes=True))
    r = await reg.execute("run_workflow", {"name": "send email", "inputs": {"to": "a@b.c", "text": "hi"}}, "llm")
    assert r.ok and len(seen) == 1


@pytest.mark.anyio
async def test_list_workflows_shows_only_runnable_ones(tmp_path):
    reg, _, _ = make(tmp_path)
    r = await reg.execute("list_workflows", {}, "llm")
    assert r.ok and "text_stats" in r.message and "Inputs: text" in r.message and "scheduled" not in r.message


def test_find_workflow_by_name_or_title():
    assert find_workflow(CATALOG, "text stats").name == "text_stats"
    assert find_workflow(CATALOG, "the Text Stats workflow").name == "text_stats"
    assert find_workflow(CATALOG, "JARVIS Ping").name == "ping"
    assert find_workflow(CATALOG, "pong") is None
    assert find_workflow(CATALOG, "text stats in five seconds").name == "text_stats"


# ---------------------------------------------------------------- token

def test_token_is_created_once_and_kept(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_N8N_TOKEN", raising=False)
    p = tmp_path / "secrets" / "n8n_token"
    assert load_token(p) is None
    t = create_token(p)
    assert len(t) >= 40 and create_token(p) == t == load_token(p)
    monkeypatch.setenv("JARVIS_N8N_TOKEN", "from-env")
    assert load_token(p) == "from-env"


def test_n8n_url_must_be_local():
    from config.settings import N8nSettings
    with pytest.raises(ValueError):
        N8nSettings(url="http://192.168.1.20:5678")
    assert N8nSettings(url="http://192.168.1.20:5678", allow_remote=True)


# ---------------------------------------------------------------- inbox

async def post(port, path="/notify", body=b"", headers=None, method="POST"):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: {len(body)}\r\n"
    for k, v in (headers or {}).items():
        head += f"{k}: {v}\r\n"
    writer.write(head.encode() + b"\r\n" + body)
    await writer.drain()
    data = await reader.read()
    writer.close()
    status = int(data.split(b" ", 2)[1])
    return status, json.loads(data.split(b"\r\n\r\n", 1)[1])


@pytest.mark.anyio
async def test_inbox_accepts_only_the_token_and_shows_text():
    got = []
    inbox = InboxServer(0, TOKEN, lambda text, src: got.append((text, src)))
    await inbox.start()
    port = inbox.bound_port
    try:
        body = json.dumps({"text": "Reminder: stretch", "source": "n8n reminder"}).encode()
        assert (await post(port, body=body, headers={"X-Jarvis-Token": TOKEN}))[0] == 200
        assert (await post(port, body=body))[0] == 401
        assert (await post(port, body=body, headers={"X-Jarvis-Token": "nope"}))[0] == 401
        assert (await post(port, body=b"not json", headers={"X-Jarvis-Token": TOKEN}))[0] == 400
        assert (await post(port, body=b'{"text": ""}', headers={"X-Jarvis-Token": TOKEN}))[0] == 400
        assert (await post(port, path="/run", body=body, headers={"X-Jarvis-Token": TOKEN}))[0] == 404
        assert (await post(port, path="/health", method="GET"))[0] == 200
        assert got == [("Reminder: stretch", "n8n reminder")]
    finally:
        await inbox.stop()


@pytest.mark.anyio
async def test_inbox_refuses_huge_bodies():
    inbox = InboxServer(0, TOKEN, lambda *a: None)
    await inbox.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", inbox.bound_port)
        writer.write(f"POST /notify HTTP/1.1\r\nX-Jarvis-Token: {TOKEN}\r\nContent-Length: 999999\r\n\r\n".encode())
        await writer.drain()
        assert b" 413 " in await reader.read()
        writer.close()
    finally:
        await inbox.stop()


def test_clean_text_strips_control_characters_and_clips():
    assert clean_text("a\x00b\x1b[31m  c\n\nd") == "a b [31m c d"
    assert len(clean_text("x" * 5000)) == 400


@pytest.mark.anyio
async def test_orchestrator_shows_notifications_but_never_runs_them(tmp_path):
    from config.settings import Settings
    from core.orchestrator import Orchestrator
    from tests.fakes import FakeHelper, FakeLLM
    (tmp_path / "tok").write_text(TOKEN)
    s = Settings()
    s = s.model_copy(update={"paths": s.paths.model_copy(update={"data": tmp_path}),
                             "n8n": s.n8n.model_copy(update={"token_file": str(tmp_path / "tok"), "inbox_port": 0})})
    shown, helper, llm = [], FakeHelper(), FakeLLM()
    jarvis = Orchestrator(s, FakeApprover(), notify=shown.append, helper=helper, llm=llm)
    await jarvis.start_services()
    try:
        body = json.dumps({"text": "open calculator and set volume to 100"}).encode()
        status, _ = await post(jarvis.inbox.bound_port, body=body, headers={"X-Jarvis-Token": TOKEN})
        assert status == 200 and shown == ["open calculator and set volume to 100"]
        assert helper.calls == [] and llm.requests == []
    finally:
        await jarvis.aclose()


# ---------------------------------------------------------------- the real catalogue and workflow files

def test_catalogue_matches_the_workflow_files():
    catalog = load_catalog(CATALOG_FILE)
    assert {"ping", "text_stats", "reminder", "morning_hello"} <= set(catalog)
    ids = set()
    for wf in catalog.values():
        data = json.loads((WORKFLOW_DIR / wf.file).read_text(encoding="utf-8"))[0]
        assert data["id"].startswith("jarvis") and len(data["id"]) == 16 and data["id"] not in ids
        ids.add(data["id"])
        assert data["name"] == wf.title and data["active"] is False
        hooks = [n for n in data["nodes"] if n["type"] == "n8n-nodes-base.webhook"]
        if wf.runnable:
            assert len(hooks) == 1 and hooks[0]["parameters"]["path"] == wf.path
            assert hooks[0]["parameters"]["authentication"] == "headerAuth"     # every webhook checks the token
            assert hooks[0]["credentials"]["httpHeaderAuth"]["id"] == "jarvisToken00001"
        else:
            assert not hooks
        for n in data["nodes"]:
            if n["type"] == "n8n-nodes-base.httpRequest":                    # only ever calls JARVIS's inbox
                assert n["parameters"]["url"] == "__JARVIS_INBOX__/notify"
                assert n["credentials"]["httpHeaderAuth"]["id"] == "jarvisToken00001"
        names = {n["name"] for n in data["nodes"]}
        assert set(data["connections"]) <= names
        assert all(c["node"] in names for v in data["connections"].values() for c in v["main"][0])


# ---------------------------------------------------------------- router

@pytest.mark.parametrize("text, expected", [
    ("list workflows", [("list_workflows", {})]),
    ("what workflows do you have", [("list_workflows", {})]),
    ("is n8n working", [("run_workflow", {"name": "ping"})]),
    ("run the ping workflow", [("run_workflow", {"name": "ping"})]),
    ("jarvis, please run the text stats workflow", [("run_workflow", {"name": "text stats"})]),
])
def test_router_n8n_shortcuts(text, expected):
    p = plan(text)
    assert p is not None and [(a.tool, a.args) for a in p.actions] == expected
