"""Puts the pieces together: router first (instant), then the AI agent.

One request at a time; a new request while one is running waits. Cancelling the
task that awaits handle() stops the current request (model call or tool).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from config.settings import Settings
from core.agent import Agent, EventSink
from core.conversation import Conversation
from core.ollama_client import OllamaClient
from core.router import Router
from core.timers import TimerService, build_timer_tools
from core.tool_registry import ToolRegistry
from security.audit_logger import AuditLogger
from security.permission_manager import Approver, PermissionManager
from tools.applications import build_tools
from tools.pc_helper import PcHelper

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reply:
    text: str
    via: str          # "router" or "agent"
    seconds: float


class Orchestrator:
    def __init__(self, settings: Settings, approver: Approver, *, notify=print,
                 on_event: EventSink | None = None, helper: PcHelper | None = None,
                 llm: OllamaClient | None = None):
        self.settings = settings
        self.audit = AuditLogger(settings.paths.data / "audit")
        self.registry = ToolRegistry(PermissionManager(approver), self.audit)
        self.helper = helper or PcHelper(settings.pc_helper.install_path, settings.pc_helper.port,
                                         timeout=settings.pc_helper.timeout,
                                         start_if_missing=settings.pc_helper.start_if_missing)
        self.timers = TimerService(notify)
        self.registry.register_all(build_tools(self.helper))
        self.registry.register_all(build_timer_tools(self.timers))
        self.llm = llm or OllamaClient(settings.ollama)
        self.router = Router(self.registry)
        self.agent = Agent(self.llm, self.registry, Conversation(settings.agent.history_turns),
                           max_rounds=settings.agent.max_rounds,
                           on_event=on_event or (lambda kind, data: None))
        self._lock = asyncio.Lock()

    async def handle(self, text: str) -> Reply:
        async with self._lock:
            t0 = time.perf_counter()
            answer = await self.router.handle(text)
            via = "router"
            if answer is None:
                answer = await self.agent.handle(text)
                via = "agent"
            reply = Reply(answer, via, time.perf_counter() - t0)
            log.info("%s in %.2fs: %r -> %r", via, reply.seconds, text, answer)
            return reply

    async def aclose(self) -> None:
        self.timers.cancel_all()
        await self.helper.aclose()
        await self.llm.aclose()
