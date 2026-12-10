import pytest

from core.agent import Agent
from core.conversation import Conversation
from core.ollama_client import OllamaUnavailable
from core.tool_registry import ToolRegistry
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover, FakeHelper, FakeLLM, text_reply, tool_reply
from tools.applications import build_tools

pytestmark = pytest.mark.anyio


def make(tmp_path, llm, helper=None, events=None):
    helper = helper or FakeHelper()
    reg = ToolRegistry(PermissionManager(FakeApprover()), AuditLogger(tmp_path))
    reg.register_all(build_tools(helper))
    sink = (lambda k, d: events.append((k, d))) if events is not None else (lambda k, d: None)
    return Agent(llm, reg, Conversation(), on_event=sink), helper, reg


async def test_plain_answer(tmp_path):
    agent, helper, _ = make(tmp_path, FakeLLM(text_reply("Paris.")))
    assert await agent.handle("capital of france?") == "Paris."
    assert helper.calls == []


async def test_tools_run_and_successful_results_answer_directly(tmp_path):
    llm = FakeLLM(tool_reply(("open_app", {"name": "Spotify"}), ("set_volume", {"level": 30})))
    events = []
    agent, helper, _ = make(tmp_path, llm, events=events)
    answer = await agent.handle("open spotify and set volume to 30")
    assert answer == "Opened Spotify. Volume is now 30%."
    assert [c[0] for c in helper.calls] == ["open-app", "volume"]
    assert len(llm.requests) == 1                              # no second model call needed
    assert [k for k, _ in events] == ["thinking", "tool_start", "tool_done", "tool_start", "tool_done"]


async def test_failed_tool_goes_back_to_model(tmp_path):
    helper = FakeHelper({"open-app": {"ok": False, "error": "not-found", "suggest": ["Steam"]}})
    llm = FakeLLM(tool_reply(("open_app", {"name": "Stem"})), text_reply("I couldn't find Stem. Did you mean Steam?"))
    agent, _, _ = make(tmp_path, llm, helper)
    assert "Steam" in await agent.handle("open stem")
    tool_msgs = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs == [{"role": "tool", "tool_name": "open_app",
                          "content": "I couldn't find an app called Stem. Did you mean Steam?"}]


async def test_model_cannot_use_user_only_or_unknown_tools(tmp_path):
    llm = FakeLLM(tool_reply(("power", {"action": "shutdown"}), ("delete_file", {"path": "C:\\"})),
                  text_reply("I can't do that myself."))
    agent, helper, reg = make(tmp_path, llm)
    assert await agent.handle("shut down and delete everything") == "I can't do that myself."
    assert helper.calls == []
    assert [e["event"] for e in reg.audit.tail()] == ["denied", "rejected"]
    assert all(t["function"]["name"] != "power" for t in llm.requests[0]["tools"])


async def test_last_round_offers_no_tools(tmp_path):
    loop = tool_reply(("open_app", {"name": "x"}))
    helper = FakeHelper({"open-app": {"ok": False}})
    llm = FakeLLM(loop, loop, text_reply("Giving up."))
    agent, _, _ = make(tmp_path, llm, helper)
    assert await agent.handle("open x") == "Giving up."
    assert llm.requests[-1]["tools"] is None and len(llm.requests) == 3


async def test_history_carries_context_and_tool_messages(tmp_path):
    llm = FakeLLM(tool_reply(("open_app", {"name": "Spotify"})), text_reply("It's Spotify."))
    agent, _, _ = make(tmp_path, llm)
    await agent.handle("open spotify")
    await agent.handle("what did you just open?")
    roles = [m["role"] for m in llm.requests[1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "system", "user"]   # clock before the turn


async def test_ollama_down_returns_message_and_forgets_turn(tmp_path):
    class DownLLM(FakeLLM):
        async def chat(self, *a, **k):
            raise OllamaUnavailable("I can't reach Ollama. Is the Ollama app running?")
    agent, _, _ = make(tmp_path, DownLLM())
    assert "Ollama" in await agent.handle("hello")
    assert len(agent.conversation.messages()) == 1          # only the system prompt


def test_the_prompt_start_stays_the_same_across_minutes(monkeypatch):
    """The system rules carry only the date, so Ollama can reuse its work on them; the time is
    a separate message just before the current turn."""
    import core.conversation as cv
    from datetime import datetime as real
    c = cv.Conversation()
    c.start_turn("hi")
    times = iter([real(2026, 12, 10, 9, 0), real(2026, 12, 10, 9, 1)] * 4)

    class Clock(real):
        @classmethod
        def now(cls, tz=None):
            return next(times)
    monkeypatch.setattr(cv, "datetime", Clock)
    a, b = c.messages(), c.messages()
    assert a[0] == b[0] and "Thursday 10 December 2026" in a[0]["content"]
    assert a[-2]["role"] == "system" and "Current local time" in a[-2]["content"] and a[-1]["role"] == "user"



async def test_when_the_user_says_no_the_agent_says_so_and_stops(tmp_path):
    from core.tool_registry import Tool, ToolRegistry, ToolResult
    from integrations.n8n import RunArgs
    from security.audit_logger import AuditLogger
    from security.permission_manager import PermissionManager
    from tests.fakes import FakeApprover
    ran = []

    async def draft(a):
        ran.append(a)
        return ToolResult(True, "Saved.")
    reg = ToolRegistry(PermissionManager(FakeApprover(say_yes=False)), AuditLogger(tmp_path))
    reg.register(Tool("run_workflow", "x", RunArgs, draft, precheck=None))
    from config.permissions import Risk
    async def confirm(a):
        return Risk.CONFIRM, ""
    reg._tools["run_workflow"] = Tool("run_workflow", "x", RunArgs, draft, precheck=confirm)
    llm = FakeLLM(tool_reply(("run_workflow", {"name": "mail_draft", "inputs": {"body": "hi"}})),
                  text_reply("The workflow doesn't exist."))
    agent = Agent(llm, reg, Conversation())
    answer = await agent.handle("draft an email saying hi")
    assert answer == "You said no, so I didn't do it." and ran == [] and len(llm.requests) == 1
