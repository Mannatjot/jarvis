"""Puts the pieces together: router first (instant), then the AI agent.

One request at a time; a new request while one is running waits. Cancelling the
task that awaits handle() stops the current request (model call or tool), and so
does emergency_stop() (the global hotkey), which answers "Stopped." instead.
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
from core.router import Router, info_request, mail_summary_request, web_question
from core.timers import TimerService, build_timer_tools
from core.tool_registry import ToolRegistry
from integrations.inbox import InboxServer
from integrations.n8n import N8nClient, add_workflow_aliases, build_n8n_tools, load_catalog, load_token
from security.audit_logger import AuditLogger
from security.permission_manager import Approver, PermissionManager
from tools.applications import build_tools
from tools.browser import build_browser_tools
from tools.browser_backend import BrowserBackend
from tools.desktop import build_desktop_tools
from tools.desktop_backend import DesktopBackend
from tools.pc_helper import PcHelper
from tools.web_search import SearxClient

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reply:
    text: str
    via: str          # "router", "agent" or "stop"
    seconds: float


class Orchestrator:
    def __init__(self, settings: Settings, approver: Approver, *, notify=print,
                 on_event: EventSink | None = None, helper: PcHelper | None = None,
                 llm: OllamaClient | None = None, desktop: DesktopBackend | None = None,
                 browser: BrowserBackend | None = None):
        self.settings = settings
        self.audit = AuditLogger(settings.paths.data / "audit")
        self.registry = ToolRegistry(PermissionManager(approver), self.audit)
        self.helper = helper or PcHelper(settings.pc_helper.install_path, settings.pc_helper.port,
                                         timeout=settings.pc_helper.timeout,
                                         start_if_missing=settings.pc_helper.start_if_missing)
        self.timers = TimerService(notify)
        self.desktop = desktop or DesktopBackend()
        self.registry.register_all(build_tools(self.helper, verify_typed=self._verify_typed))
        self.registry.register_all(build_desktop_tools(self.desktop))
        bs = settings.browser
        self.browser = browser or BrowserBackend(           # Chrome starts on first use, not here
            bs.profile_path(settings.paths.root), bs.downloads_path(), browser=bs.browser, executable=bs.executable,
            headless=not bs.show_window, nav_timeout=bs.nav_timeout)
        ss = settings.search
        self.searx = SearxClient(ss.url, timeout=ss.timeout) if ss.engine == "searxng" else None
        self.registry.register_all(build_browser_tools(self.browser, max_chars=bs.max_read_chars,
                                                       allow_local=bs.allow_local_pages, searx=self.searx))
        self.registry.register_all(build_timer_tools(self.timers))
        self.notify = notify
        ns = settings.n8n
        self.n8n_token = load_token(ns.token_path(settings.paths.root)) if ns.enabled else None
        self.n8n: N8nClient | None = None
        self.inbox: InboxServer | None = None
        if ns.enabled:
            self.n8n = N8nClient(ns.url, self.n8n_token, timeout=ns.timeout)
            catalog = load_catalog()
            self.registry.register_all(build_n8n_tools(self.n8n, catalog))
            add_workflow_aliases(self.registry, catalog)
        self.llm = llm or OllamaClient(settings.ollama)
        self.router = Router(self.registry)
        self.agent = Agent(self.llm, self.registry, Conversation(settings.agent.history_turns),
                           max_rounds=settings.agent.max_rounds,
                           on_event=on_event or (lambda kind, data: None))
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._stopping = False
        self.stop_hooks: list = []          # e.g. stop speaking

    async def start_services(self) -> None:
        """Background services for the chat and voice modes: the inbox n8n sends notifications to."""
        if self.n8n is None or not self.n8n_token or self.inbox is not None:
            return
        inbox = InboxServer(self.settings.n8n.inbox_port, self.n8n_token, self._on_notification)
        try:
            await inbox.start()
        except OSError as e:
            log.warning("n8n inbox not started (port %s busy?): %s", self.settings.n8n.inbox_port, e)
            return
        self.inbox = inbox

    def _on_notification(self, text: str, source: str) -> None:
        # shown or spoken only: a notification is never run as a command
        self.audit.record("notification", source=source, text=text)
        self.notify(text)

    async def handle(self, text: str) -> Reply:
        async with self._lock:
            t0 = time.perf_counter()
            self._stopping = False
            self.desktop.stop_event.clear()
            self._task = asyncio.ensure_future(self._route(text))
            try:
                via, answer = await self._task
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if not self._stopping or (me is not None and me.cancelling()):
                    raise                   # cancelled from outside (Ctrl+C, barge-in): pass it on
                via, answer = "stop", "Stopped."
            finally:
                self._task = None
            reply = Reply(answer, via, time.perf_counter() - t0)
            log.info("%s in %.2fs: %r -> %r", via, reply.seconds, text, answer)
            return reply

    async def _route(self, text: str) -> tuple[str, str]:
        answer = await self.router.handle(text)
        if answer is not None:
            return "router", answer
        # weather, crypto, exchange rates, news, briefing: an n8n workflow answers from a proper data
        # source in about a second. If n8n or its data service is down, it goes on to a web search.
        if self.settings.n8n.enabled and (info := info_request(text)):
            result = await self.registry.execute(*info, "user")
            if not result.data.get("unreachable"):
                return "n8n", result.message
        if self.settings.n8n.enabled and (mail := mail_summary_request(text)):
            return "agent", await self.agent.handle(text, mail)   # read it, then summarise with no tools on offer
        q = web_question(text)                 # fresh facts: search first, then the model answers from it
        return "agent", await self.agent.handle(text, ("browser_search", {"query": q, "read_top": True}) if q else None)

    def emergency_stop(self) -> None:
        """Stop everything now. Call on the event loop (from another thread: loop.call_soon_threadsafe)."""
        self._stopping = True
        self.desktop.stop_event.set()
        running = self._task is not None and not self._task.done()
        if running:
            self._task.cancel()
        for hook in self.stop_hooks:
            try:
                hook()
            except Exception:
                log.exception("stop hook failed")
        self.audit.record("emergency_stop", cancelled_request=running)

    async def _verify_typed(self, window: str | None, text: str) -> bool | None:
        """After typing: is the text visible in that window? None if it can't be read."""
        try:
            w = await self.desktop.find_window(window)
            doc = await self.desktop.document_text(w) if w else None
        except Exception:
            log.debug("could not read back typed text", exc_info=True)
            return None
        if doc is None:
            return None
        def norm(s: str) -> str:
            return " ".join(s.split())
        return norm(text)[-60:] in norm(doc)

    async def aclose(self) -> None:
        self.timers.cancel_all()
        self.desktop.close()
        try:
            await self.browser.close()
        except Exception:
            log.debug("closing the browser failed", exc_info=True)
        if self.inbox is not None:
            await self.inbox.stop()
            self.inbox = None
        if self.n8n is not None:
            await self.n8n.aclose()
        if self.searx is not None:
            await self.searx.aclose()
        await self.helper.aclose()
        await self.llm.aclose()
