"""Test doubles: nothing here touches the real PC, Ollama or the helper."""

from __future__ import annotations

from core.ollama_client import ChatResult, ToolCall


class FakeApprover:
    def __init__(self, say_yes: bool = True, click_yes: bool = True):
        self.say_yes, self.click_yes = say_yes, click_yes
        self.asked: list[str] = []
        self.dialogs: list[str] = []

    async def confirm(self, question: str) -> bool:
        self.asked.append(question)
        return self.say_yes

    async def confirm_gui(self, title: str, message: str) -> bool:
        self.dialogs.append(message)
        return self.click_yes


class FakeHelper:
    """Records helper calls and returns canned replies per action."""

    def __init__(self, replies: dict | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.replies = {"open-app": {"ok": True, "name": "Spotify"}, "volume": {"ok": True, "level": 30},
                        **(replies or {})}

    async def call(self, action: str, body: dict | None = None) -> dict:
        self.calls.append((action, body or {}))
        reply = self.replies.get(action, {"ok": True})
        return reply(body or {}) if callable(reply) else dict(reply)

    async def aclose(self) -> None:
        pass


def tool_reply(*calls: tuple[str, dict], content: str = "") -> ChatResult:
    return ChatResult(content=content, tool_calls=[ToolCall(n, a) for n, a in calls])


def text_reply(content: str) -> ChatResult:
    return ChatResult(content=content)


class FakeLLM:
    def __init__(self, *script: ChatResult):
        self.script = list(script)
        self.requests: list[dict] = []

    async def chat(self, messages, tools=None, **kw) -> ChatResult:
        self.requests.append({"messages": [dict(m) for m in messages], "tools": tools})
        if not self.script:
            raise AssertionError("FakeLLM ran out of scripted replies")
        return self.script.pop(0)

    async def aclose(self) -> None:
        pass
