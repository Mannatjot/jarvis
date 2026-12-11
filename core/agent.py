"""The AI agent: Qwen decides, the tool registry acts.

Loop (at most `max_rounds` model calls):
  1. Send the conversation and the allowed tool schemas to the model.
  2. No tool calls -> its text is the answer.
  3. Tool calls -> each goes through ToolRegistry.execute (validation, permissions,
     audit). Results go back to the model as tool messages.
  4. If every call worked and the model said nothing, answer with the tool results
     directly instead of a second model call (saves 1 to 3 seconds). Not for results
     marked final=False (web pages, screen contents): the model answers from those.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from core.conversation import Conversation
from core.ollama_client import OllamaClient, OllamaError
from core.tool_registry import ToolRegistry, ToolResult
from security.audit_logger import prefetch_scope

log = logging.getLogger(__name__)

EventSink = Callable[[str, dict[str, Any]], None]


def _no_events(kind: str, data: dict[str, Any]) -> None:
    pass


class Agent:
    def __init__(self, llm: OllamaClient, registry: ToolRegistry, conversation: Conversation,
                 *, max_rounds: int = 3, on_event: EventSink = _no_events):
        self.llm = llm
        self.registry = registry
        self.conversation = conversation
        self.max_rounds = max_rounds
        self.on_event = on_event

    async def handle(self, text: str, first_call: tuple[str, dict] | None = None) -> str:
        """first_call: a tool to run before the model's first turn, as if the model had called it
        (used for web questions, so the answer comes from real search results)."""
        conv = self.conversation
        conv.start_turn(text)
        # After a prefetched web search the model only has to answer from what was read. Offered tools
        # there, qwen2.5:7b made stray calls (downloads, typing into the page) instead of answering.
        tools = None if first_call else self.registry.llm_schemas()
        results: list[ToolResult] = []
        try:
            if first_call:
                name, args = first_call
                conv.add({"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": name, "arguments": args}}]})
                self.on_event("tool_start", {"tool": name, "args": args})
                with prefetch_scope():          # picked from the user's words, not by the model
                    result = await self.registry.execute(name, args, "llm")
                self.on_event("tool_done", {"tool": name, "ok": result.ok, "message": result.message})
                conv.add({"role": "tool", "tool_name": name, "content": result.message})
                if result.data.get("outside"):
                    conv.mark_outside()
                results.append(result)
            for round_no in range(self.max_rounds):
                if any(r.data.get("untrusted") for r in results):
                    tools = None       # someone else's words (an email) are in the context: answer, don't act
                self.on_event("thinking", {"round": round_no + 1})
                # the last round gets no tools, so the model has to answer in words
                offer = tools if round_no < self.max_rounds - 1 else None
                reply = await self.llm.chat(conv.messages(), tools=offer)

                if not reply.tool_calls:
                    answer = reply.content or self._summary([r for r in results if r.final]) or \
                        "Sorry, I didn't get that."
                    conv.add({"role": "assistant", "content": answer})
                    return answer

                conv.add({"role": "assistant", "content": reply.content, "tool_calls": [
                    {"function": {"name": c.name, "arguments": c.arguments}} for c in reply.tool_calls]})
                round_results = []
                for call in reply.tool_calls:
                    self.on_event("tool_start", {"tool": call.name, "args": call.arguments})
                    result = await self.registry.execute(call.name, call.arguments, "llm", call.parse_error,
                                                         after_outside=conv.has_outside())
                    self.on_event("tool_done", {"tool": call.name, "ok": result.ok, "message": result.message})
                    conv.add({"role": "tool", "tool_name": call.name, "content": result.message})
                    if result.data.get("outside"):
                        conv.mark_outside()         # someone else's words are in the history from now on
                    round_results.append(result)
                results += round_results

                if any(r.data.get("declined") for r in round_results):
                    # the user said no: say so plainly and stop (left to itself, the model made up reasons)
                    answer = next(r.message for r in round_results if r.data.get("declined"))
                    conv.add({"role": "assistant", "content": answer})
                    return answer

                if all(r.ok and r.final for r in round_results) and not reply.content:
                    answer = self._summary(round_results)
                    conv.add({"role": "assistant", "content": answer})
                    return answer
            answer = self._summary([r for r in results if r.final]) or "I couldn't finish that."
            conv.add({"role": "assistant", "content": answer})
            return answer
        except OllamaError as e:
            log.warning("agent: %s", e)
            conv.drop_last_turn()
            return e.user_message
        except BaseException:
            conv.drop_last_turn()   # cancelled or crashed: don't leave half a turn in the history
            raise

    @staticmethod
    def _summary(results: list[ToolResult]) -> str:
        return " ".join(r.message for r in results).strip()
