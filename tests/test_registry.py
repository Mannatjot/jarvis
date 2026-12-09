import asyncio

import pytest

from config.permissions import Policy, Risk
from core.tool_registry import Args, NoArgs, Tool, ToolRegistry, ToolResult
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover, FakeHelper
from tools.applications import build_tools

pytestmark = pytest.mark.anyio


def make_registry(tmp_path, approver=None, policy=None):
    return ToolRegistry(PermissionManager(approver or FakeApprover()), AuditLogger(tmp_path), policy)


def test_tool_must_be_in_allowlist(tmp_path):
    reg = make_registry(tmp_path, policy={})
    async def h(_): return ToolResult(True, "x")
    with pytest.raises(ValueError, match="allowlist"):
        reg.register(Tool("sneaky", "d", NoArgs, h))


def test_all_real_tools_are_allowlisted(tmp_path):
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(FakeHelper()))      # raises if any isn't in config/permissions.py


def test_llm_sees_only_llm_tools_without_titles(tmp_path):
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(FakeHelper()))
    schemas = reg.llm_schemas()
    names = {s["function"]["name"] for s in schemas}
    assert "open_app" in names and "set_volume" in names
    assert not names & {"power", "type_text", "press_keys", "close_app", "close_window", "lock_pc"}
    assert "title" not in str(schemas)
    open_app = next(s for s in schemas if s["function"]["name"] == "open_app")["function"]["parameters"]
    assert open_app["required"] == ["name"] and open_app.get("additionalProperties") is False


async def test_execute_runs_and_audits(tmp_path):
    helper = FakeHelper()
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(helper))
    r = await reg.execute("open_app", {"name": "spotify"}, "llm")
    assert r.ok and r.message == "Opened Spotify."
    assert helper.calls == [("open-app", {"name": "spotify"})]
    (entry,) = reg.audit.tail()
    assert entry["event"] == "executed" and entry["source"] == "llm" and entry["ok"] is True


async def test_unknown_tool_and_bad_args_never_reach_helper(tmp_path):
    helper = FakeHelper()
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(helper))
    assert not (await reg.execute("delete_file", {"path": "C:\\"}, "llm")).ok
    r = await reg.execute("set_volume", {"level": 500}, "llm")
    assert not r.ok and "level" in r.message
    assert helper.calls == []
    assert [e["event"] for e in reg.audit.tail()] == ["rejected", "rejected"]


async def test_llm_cannot_call_user_only_tool(tmp_path):
    helper = FakeHelper()
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(helper))
    r = await reg.execute("power", {"action": "shutdown"}, "llm")
    assert not r.ok and helper.calls == []
    assert reg.audit.tail(1)[0]["event"] == "denied"


async def test_power_needs_a_yes(tmp_path):
    helper = FakeHelper()
    ap = FakeApprover(say_yes=False)
    reg = make_registry(tmp_path, ap)
    reg.register_all(build_tools(helper))
    r = await reg.execute("power", {"action": "shutdown"}, "user")
    assert not r.ok and helper.calls == [] and ap.asked == ["Shut down the PC (in 30 seconds)?"]
    ap.say_yes = True
    assert (await reg.execute("power", {"action": "shutdown"}, "user")).ok
    assert helper.calls == [("power", {"cmd": "shutdown", "confirmed": True})]


async def test_typing_a_delete_command_needs_a_click(tmp_path):
    helper = FakeHelper()
    ap = FakeApprover(say_yes=True, click_yes=False)
    reg = make_registry(tmp_path, ap)
    reg.register_all(build_tools(helper))
    r = await reg.execute("type_text", {"text": "rd /s /q C:\\Users\\me\\Documents"}, "user")
    assert not r.ok and helper.calls == []
    assert "C:\\Users\\me\\Documents" in ap.dialogs[0]          # the exact path is shown
    assert [e["event"] for e in reg.audit.tail()] == ["escalated", "denied"]


@pytest.fixture
def front(monkeypatch):
    """Pretend a given window is in front, and make app switching instant."""
    import tools.applications as apps
    from tools.foreground import Window
    state = {"w": Window("Untitled - Notepad", "notepad")}
    monkeypatch.setattr(apps, "foreground", lambda: state["w"])
    async def no_wait(_): pass
    monkeypatch.setattr(apps.asyncio, "sleep", no_wait)
    return state


async def test_keystrokes_into_a_terminal_need_a_click(tmp_path, front):
    from tools.foreground import Window
    front["w"] = Window("Windows PowerShell", "powershell")
    helper, ap = FakeHelper(), FakeApprover(say_yes=True, click_yes=False)
    reg = make_registry(tmp_path, ap)
    reg.register_all(build_tools(helper))
    assert not (await reg.execute("type_text", {"text": "hello"}, "user")).ok
    assert not (await reg.execute("press_keys", {"keys": "enter"}, "user")).ok
    assert helper.calls == [] and len(ap.dialogs) == 2 and "terminal" in ap.dialogs[0]
    ap.click_yes = True
    assert (await reg.execute("type_text", {"text": "hello"}, "user")).ok
    assert helper.calls == [("type", {"text": "hello"})]


async def test_naming_a_terminal_as_target_needs_a_click(tmp_path, front):
    helper, ap = FakeHelper(), FakeApprover(click_yes=False)
    reg = make_registry(tmp_path, ap)
    reg.register_all(build_tools(helper))
    assert not (await reg.execute("type_text", {"text": "dir", "window": "command prompt"}, "user")).ok
    assert helper.calls == [] and "command prompt is a terminal" in ap.dialogs[0]


async def test_type_into_app_switches_first(tmp_path, front):
    helper = FakeHelper({"switch-to": {"ok": True, "name": "Notepad"}})
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(helper))
    r = await reg.execute("type_text", {"text": "hello", "window": "notepad"}, "user")
    assert r.ok and r.message == "Typed it into notepad."
    assert [c[0] for c in helper.calls] == ["switch-to", "type"]


async def test_type_into_app_that_never_appears_types_nothing(tmp_path, front):
    helper = FakeHelper({"switch-to": {"ok": False}, "open-app": {"ok": True, "name": "Notepad"}})
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(helper))
    r = await reg.execute("type_text", {"text": "hello", "window": "notepad"}, "user")
    assert not r.ok and "didn't type" in r.message
    assert "type" not in [c[0] for c in helper.calls]


async def test_type_refuses_if_terminal_took_focus(tmp_path, front):
    from tools.foreground import Window
    helper = FakeHelper({"switch-to": {"ok": True}})
    reg = make_registry(tmp_path)
    reg.register_all(build_tools(helper))
    r = await reg.execute("type_text", {"text": "hello", "window": "notepad"}, "user")
    assert r.ok   # baseline with Notepad in front
    front["w"] = Window("C:\\WINDOWS\\system32\\cmd.exe", "cmd")
    r = await reg.execute("type_text", {"text": "hello", "window": "notepad"}, "user")
    assert not r.ok and "terminal is in front" in r.message


async def test_tool_timeout_and_crash_become_results(tmp_path):
    reg = make_registry(tmp_path, policy={"slow": Policy(Risk.SAFE, True), "broken": Policy(Risk.SAFE, True)})

    async def slow(_):
        await asyncio.sleep(5)
        return ToolResult(True, "never")

    async def broken(_):
        raise RuntimeError("boom")

    reg.register(Tool("slow", "d", NoArgs, slow, timeout=0.05))
    reg.register(Tool("broken", "d", NoArgs, broken))
    assert "too long" in (await reg.execute("slow", {}, "user")).message
    r = await reg.execute("broken", {}, "user")
    assert not r.ok and "boom" in r.message


class Q(Args):
    q: str


async def test_schema_forbids_extra_fields(tmp_path):
    reg = make_registry(tmp_path, policy={"t": Policy(Risk.SAFE, True)})
    async def h(a): return ToolResult(True, a.q)
    reg.register(Tool("t", "d", Q, h))
    assert not (await reg.execute("t", {"q": "x", "cmd": "del *"}, "llm")).ok
