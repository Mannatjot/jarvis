"""The controlled tool-execution layer.

Every action, whether the AI model asked for it or the user said it directly, goes
through ToolRegistry.execute():

    allowlist (config/permissions.py) -> schema validation -> content rules
      -> permission check (may ask the user) -> run with a timeout -> audit log

Nothing the model writes is ever executed as code or shell text: it can only name
a registered tool and pass arguments that fit that tool's schema.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict

from config.permissions import READS_ONLY, TOOL_POLICY, Policy, Risk
from security.action_validator import validate
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager, Source, stricter

log = logging.getLogger(__name__)


class Args(BaseModel):
    """Base class for tool arguments: unknown fields are an error, not ignored."""
    model_config = ConfigDict(extra="forbid")


class NoArgs(Args):
    pass


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    message: str                       # short, speakable; also what the model sees
    data: dict[str, Any] = field(default_factory=dict)
    final: bool = True                 # False: information for the model to answer from, not to read out


Handler = Callable[[Any], Awaitable[ToolResult]]

_SOURCE: ContextVar[str] = ContextVar("tool_source", default="")


def current_source() -> str:
    """Who asked for the tool running now: "user" or "llm" ("" outside a tool)."""
    return _SOURCE.get()
# Looks at the live PC state before running (e.g. which window keystrokes would land in)
# and may demand stricter approval: returns (risk, reason) or None.
Precheck = Callable[[Any], Awaitable["tuple[Risk, str] | None"]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[BaseModel]
    handler: Handler
    summary: Callable[[Any], str] | None = None   # "Shut down the PC" for approval prompts
    timeout: float = 20.0
    precheck: Precheck | None = None

    def describe(self, args: BaseModel) -> str:
        if self.summary:
            return self.summary(args)
        shown = ", ".join(f"{k}={v!r}" for k, v in args.model_dump().items())
        return f"{self.name}({shown})"


def _clean_schema(node: Any) -> Any:
    """Pydantic schemas carry 'title' keys the model doesn't need; drop them."""
    if isinstance(node, dict):
        return {k: _clean_schema(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_clean_schema(v) for v in node]
    return node


class ToolRegistry:
    def __init__(self, permissions: PermissionManager, audit: AuditLogger,
                 policy: dict[str, Policy] | None = None):
        self.permissions = permissions
        self.audit = audit
        self.policy = TOOL_POLICY if policy is None else policy
        self._tools: dict[str, Tool] = {}
        # Other names for a tool call, shown to the model as tools of their own: ("text_stats", {...}) runs
        # as run_workflow(name="text_stats", inputs={...}). Everything still goes through execute() on
        # the real tool: allowlist, validation, prechecks, approvals and the audit log.
        self._aliases: dict[str, tuple[dict, str, Callable[[dict], dict]]] = {}
        # called after each tool that actually ran: (name, args, result). Used to count often-used apps.
        self.on_executed: Callable[[str, dict, "ToolResult"], None] | None = None

    def add_alias(self, name: str, description: str, parameters: dict, target: str,
                  to_args: Callable[[dict], dict]) -> None:
        if name in self._tools or name in self._aliases:
            raise ValueError(f"{name!r} is already a tool or alias.")
        if target not in self._tools or not self.policy[target].llm:
            raise ValueError(f"alias {name!r}: {target!r} isn't a registered tool the model may use.")
        schema = {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}
        self._aliases[name] = (schema, target, to_args)

    def register(self, tool: Tool) -> None:
        if tool.name not in self.policy:
            raise ValueError(f"Tool {tool.name!r} is not in the allowlist (config/permissions.py).")
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} is registered twice.")
        self._tools[tool.name] = tool

    def register_all(self, tools: list[Tool]) -> None:
        for t in tools:
            self.register(t)

    def names(self) -> list[str]:
        return list(self._tools)

    def llm_schemas(self) -> list[dict]:
        """Ollama/OpenAI-style tool list: only tools the model may use."""
        out = []
        rules = getattr(self.permissions, "rules", None)
        blocked = (lambda name: rules.ai_off(name)) if rules else (lambda name: False)
        for t in self._tools.values():
            if not self.policy[t.name].llm or blocked(t.name):     # the user's Permissions too
                continue
            out.append({"type": "function", "function": {
                "name": t.name, "description": t.description,
                "parameters": _clean_schema(t.params.model_json_schema()),
            }})
        out += [schema for schema, target, _ in self._aliases.values() if not blocked(target)]
        return out

    async def execute(self, name: str, raw_args: dict[str, Any] | None, source: Source,
                      parse_error: str | None = None, after_outside: bool = False) -> ToolResult:
        """after_outside: the AI has read someone else's text this turn (a page, the screen, the news, mail,
        the calendar), so whatever it picks now asks first, unless it only reads."""
        if name in self._aliases and parse_error is None:
            _, target, to_args = self._aliases[name]
            return await self.execute(target, to_args(dict(raw_args or {})), source, after_outside=after_outside)
        tool = self._tools.get(name)
        if tool is None:
            self.audit.record("rejected", source=source, tool=name, args=raw_args, why="unknown tool")
            return ToolResult(False, f"There is no tool called {name}.")

        token = _SOURCE.set(source)    # prechecks and handlers can ask who called (reset when done)
        try:
            return await self._run(name, tool, raw_args, source, parse_error, after_outside)
        finally:
            _SOURCE.reset(token)

    async def _run(self, name: str, tool: "Tool", raw_args, source: Source, parse_error, after_outside: bool):
        verdict = validate(name, tool.params, raw_args, parse_error)
        if not verdict.ok:
            self.audit.record("rejected", source=source, tool=name, args=raw_args, why=verdict.error)
            return ToolResult(False, verdict.error)
        args = verdict.args
        summary = tool.describe(args)

        policy = self.policy[name]
        escalate_to, reasons = verdict.escalate_to, [verdict.reason] if verdict.reason else []
        note = ""
        if after_outside and source == "llm" and name not in READS_ONLY:
            escalate_to = stricter(Risk.CONFIRM, escalate_to)
            reasons.append("The AI chose this after reading outside text (a web page, the screen, news, mail "
                           "or your calendar).")
            note = "The AI chose this after reading outside text."
        if tool.precheck:
            try:
                extra = await asyncio.wait_for(tool.precheck(args), timeout=tool.timeout)
            except asyncio.TimeoutError:
                self.audit.record("rejected", source=source, tool=name, args=args.model_dump(), summary=summary,
                                  why="safety check timed out")
                return ToolResult(False, "I couldn't check that it's safe, so I didn't do it: " + summary)
            if extra:
                escalate_to = stricter(extra[0], escalate_to)
                reasons.append(extra[1])
        reason = " ".join(reasons)
        if escalate_to:
            self.audit.record("escalated", source=source, tool=name, args=args.model_dump(), summary=summary,
                              to=escalate_to.value, why=reason)
        decision = await self.permissions.authorize(name, policy, source, summary, escalate_to, reason, note)
        if not decision.allowed:
            self.audit.record("denied", source=source, tool=name, args=args.model_dump(), summary=summary,
                              risk=decision.risk.value, how=decision.how, why=decision.message)
            return ToolResult(False, decision.message or "Not allowed.",
                              {"declined": decision.how in ("declined", "gui-declined")})

        try:
            result = await asyncio.wait_for(tool.handler(args), timeout=tool.timeout)
        except asyncio.TimeoutError:
            result = ToolResult(False, f"{summary} took too long and was stopped.")
        except asyncio.CancelledError:
            self.audit.record("cancelled", source=source, tool=name, args=args.model_dump(), summary=summary)
            raise
        except Exception as e:   # a broken tool must not take JARVIS down
            log.exception("tool %s failed", name)
            result = ToolResult(False, f"That failed: {getattr(e, 'user_message', None) or e}")

        self.audit.record("executed", source=source, tool=name, args=args.model_dump(), summary=summary,
                          risk=decision.risk.value, how=decision.how, ok=result.ok, result=result.message)
        if self.on_executed:
            try:
                self.on_executed(name, args.model_dump(), result)
            except Exception:
                log.exception("on_executed hook failed")
        return result
