"""Puts the pieces together: router first (instant), then the AI agent.

One request at a time; a new request while one is running waits. Cancelling the
task that awaits handle() stops the current request (model call or tool), and so
does emergency_stop() (the global hotkey), which answers "Stopped." instead.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

from config.settings import Settings
from core.agent import Agent, EventSink
from core.conversation import Conversation
from core.ollama_client import OllamaClient
from core.game_mode import GameWatch, fullscreen_app_in_front
from core.router import Router, history_request, info_request, mail_summary_request, web_question
from core.timers import TimerService, build_timer_tools
from core.tool_registry import ToolRegistry, current_source
from integrations.inbox import InboxServer
from integrations.n8n import N8nClient, add_workflow_aliases, build_n8n_tools, load_catalog, load_token
from memory.database import MemoryStore
from security.audit_logger import AuditLogger, new_rid, request_scope
from security.permission_manager import Approver, PermissionManager
from memory.secrets import redact
from security.tighter_rules import TighterRules
from tools.system_monitor import build_monitor_tools
from tools.applications import build_tools
from tools.browser import build_browser_tools
from tools.browser_backend import BrowserBackend
from tools.desktop import build_desktop_tools
from tools.desktop_backend import DesktopBackend
from tools.memory_tools import build_memory_tools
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
        self.approver = approver
        self.audit = AuditLogger(settings.paths.data / "audit")
        self.rules = TighterRules(settings.paths.data / "permissions.json")    # the dashboard's Permissions
        self.registry = ToolRegistry(PermissionManager(approver, self.rules), self.audit)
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
            headless=not bs.show_window, nav_timeout=bs.nav_timeout, block_private=not bs.allow_local_pages)
        ss = settings.search
        self.searx = SearxClient(ss.url, timeout=ss.timeout) if ss.engine == "searxng" else None
        self.registry.register_all(build_browser_tools(self.browser, max_chars=bs.max_read_chars,
                                                       allow_local=bs.allow_local_pages, searx=self.searx))
        self.registry.register_all(build_timer_tools(self.timers))
        self.registry.register_all(build_monitor_tools())      # RAM, CPU, GPU, battery, disks: read-only
        self.notify = notify
        ns = settings.n8n
        self.n8n_token = load_token(ns.token_path(settings.paths.root)) if ns.enabled else None
        self.n8n: N8nClient | None = None
        self.inbox: InboxServer | None = None
        self._helper_start: asyncio.Future | None = None
        # game mode: a full-screen app is in front (its program name), so Qwen stays off the GPU
        self.game_mode: str | None = None
        self.game_detector = fullscreen_app_in_front
        self.game_check_every = 2.0
        self._game_watch: asyncio.Future | None = None
        if ns.enabled:
            self.n8n = N8nClient(ns.url, self.n8n_token, timeout=ns.timeout)
            catalog = load_catalog()
            self.registry.register_all(build_n8n_tools(self.n8n, catalog))
            add_workflow_aliases(self.registry, catalog)
        ms = settings.memory
        self.memory: MemoryStore | None = None
        if ms.enabled:
            self.memory = MemoryStore(ms.path(settings.paths.root, settings.paths.data))
            self.registry.register_all(build_memory_tools(
                self.memory, self._open_target, page_now=lambda: self.browser.current_url if self.browser.started else ""))
        self._turn_tools: list[str] = []
        self._turn_saved: list[str] = []      # tools that ran and succeeded this turn
        self.registry.on_executed = self._executed
        self.llm = llm or OllamaClient(settings.ollama)
        mem = self.memory
        self.router = Router(self.registry, is_place=(lambda n: mem.place(n) is not None) if mem else None)
        note = (lambda: mem.prompt_note(ms.prompt_chars)) if mem and ms.prompt_chars else None
        self.agent = Agent(self.llm, self.registry, Conversation(settings.agent.history_turns, max_chars=7000, note=note),   # rules + 64 tools take ~5300 of 8192 tokens
                           max_rounds=settings.agent.max_rounds,
                           on_event=on_event or (lambda kind, data: None))
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._rid = ""                        # the request running now (its actions carry this id)
        self._stopping = False
        self._stops = 0                     # counts emergency stops (requests waiting in line check it)
        self.stop_hooks: list = []          # e.g. stop speaking

    async def start_services(self) -> None:
        """Background services for the chat and voice modes: the PC helper (started now, so the first
        "open notepad" doesn't wait for PowerShell), and the inbox n8n sends notifications to."""
        ensure = getattr(self.helper, "ensure_running", None)
        if ensure is not None and self._helper_start is None:
            self._helper_start = asyncio.ensure_future(ensure())     # kept: asyncio holds tasks weakly
        if self._game_watch is None:
            watch = GameWatch(self.game_detector, self.set_game_mode, self.game_check_every)
            self._game_watch = asyncio.ensure_future(watch.run())
        if self.n8n is None or not self.n8n_token or self.inbox is not None:
            return
        inbox = InboxServer(self.settings.n8n.inbox_port, self.n8n_token, self._on_notification)
        try:
            await inbox.start()
        except OSError as e:
            log.warning("n8n inbox not started (port %s busy?): %s", self.settings.n8n.inbox_port, e)
            return
        self.inbox = inbox

    async def _open_target(self, kind: str, target: str):
        """Opens a saved place through the normal tools, with their checks (a program -> approval)."""
        source = current_source() or "user"   # as whoever asked for the place: the AI's choice stays the AI's
        if kind == "website":
            return await self.registry.execute("open_website", {"url": target}, source)
        return await self.registry.execute("open_path", {"path": target}, source)

    def _executed(self, name: str, args: dict, result) -> None:
        """After each tool that ran: note it for the conversation log, and count apps and folders opened."""
        self._turn_tools.append(name)
        if result.ok:
            self._turn_saved.append(name)
        if not (self.memory and result.ok):
            return
        if name == "open_app":
            self.memory.note_use("app", str(args.get("name", "")))
        elif name == "open_folder":
            self.memory.note_use("folder", str(args.get("name", "")))
        elif name == "open_path":
            self.memory.note_use("folder", str(args.get("path", "")))
        elif name == "open_website":
            self.memory.note_use("website", str(args.get("url", "")))

    def _on_notification(self, text: str, source: str) -> None:
        # shown or spoken only: a notification is never run as a command
        self.audit.record("notification", source=source, text=text)
        self.notify(text)

    async def handle(self, text: str, channel: str = "") -> Reply:
        """channel: "voice" or "typed", for the dashboard's history."""
        stops = self._stops                     # an emergency stop also drops requests waiting in line
        async with self._lock:
            if self._stops != stops:
                self.audit.record("dropped", text=text, why="emergency stop while it waited")
                return Reply("Stopped.", "stop", 0.0)
            t0 = time.perf_counter()
            self._stopping = False
            self.desktop.stop_event.clear()
            self._turn_tools, self._turn_saved = [], []
            rid = self._rid = new_rid()
            with request_scope(rid):            # the task copies it: every action it records carries rid
                self._task = asyncio.ensure_future(self._route(text))
            try:
                via, answer = await self._task
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if not self._stopping or (me is not None and me.cancelling()):
                    raise                   # cancelled from outside (Ctrl+C, barge-in): pass it on
                via, answer = "stop", "Stopped."
            finally:
                self._task, self._rid = None, ""
            reply = Reply(answer, via, time.perf_counter() - t0)
            log.info("%s in %.2fs: %r -> %r", via, reply.seconds, redact(text), redact(answer))
            if self.memory and self.settings.memory.log_conversations:
                try:
                    self.memory.log_turn(text, answer, via, self._turn_tools, rid=rid, channel=channel)
                except Exception:
                    log.exception("could not log the conversation turn")
            return reply

    async def _route(self, text: str, expanded: bool = False) -> tuple[str, str]:
        # the user's own commands ("good night" -> "lock the pc and mute"): run what it stands for, as if
        # they had said it (with all the usual checks). One level only: a command can't call another.
        if self.memory and not expanded and (cmd := self.memory.command(text)):
            self.memory.used(cmd.id)
            return await self._route(cmd.text, expanded=True)
        answer = await self.router.handle(text)
        if answer is not None:
            return "router", answer
        # weather, crypto, exchange rates, news, briefing: an n8n workflow answers from a proper data
        # source in about a second. If n8n or its data service is down, it goes on to a web search.
        if self.settings.n8n.enabled and (info := info_request(text)):
            result = await self.registry.execute(*info, "user")
            if not result.data.get("unreachable"):
                return "n8n", result.message
        if self.memory and (day := history_request(text)):
            return "agent", await self._agent(text, day)    # read that day's log, then sum it up, no tools
        if self.settings.n8n.enabled and (mail := mail_summary_request(text)):
            return "agent", await self._agent(text, mail)   # read it, then summarise with no tools on offer
        q = web_question(text)                 # fresh facts: search first, then the model answers from it
        answer = await self._agent(text, ("browser_search", {"query": q, "read_top": True}) if q else None)
        return "agent", self._honest_about_actions(self._honest_about_memory(answer))

    _MEMORY_CLAIM = re.compile(r"\b(?:i'?ll|i will|i'?ve|i have|i'?m going to|i shall)\s+(?:now\s+|make sure to\s+|definitely\s+)?"
                               r"(?:remember|keep (?:that|this|it) in mind|save[ds]?|saved|note[ds]?|noted|store[ds]?|stored|"
                               r"make a note|call you)\b|\bnoted\b|\bsaved (?:that|this|it)\b", re.I)
    _SAVERS = {"remember", "save_memory", "remember_place", "save_place", "add_command", "update_memory"}

    def _honest_about_memory(self, answer: str) -> str:
        """The model said it would remember something but no memory tool ran: take the claim out and
        say so plainly. (qwen2.5 did this even when told not to.)"""
        if not self.memory or not self._MEMORY_CLAIM.search(answer) or self._SAVERS & set(self._turn_saved):
            return answer
        kept = [x for x in re.split(r"(?<=[.!?])\s+", answer.strip()) if x and not self._MEMORY_CLAIM.search(x)]
        honest = " ".join(kept + ["That isn't in my memory yet: say “remember that …” if you want me to keep it."])
        self.agent.conversation.replace_last_answer(honest)
        return honest

    # "Setting the volume to 40%." / "I've opened Spotify" / "Okay, launching Steam now": a sentence that
    # STARTS by reporting a PC action (after an optional "ok", "sure", "done" and "I've"/"I'm").
    _ACTION_CLAIM = re.compile(
        r"^(?:(?:ok(?:ay)?|sure|done|alright|all right|got it)\W+)*(?:i(?:'ve| have|'m| am|'ll| will)?\s+)?(?:now\s+|just\s+)?"
        r"(?:set(?:ting)?|turn(?:ed|ing)|open(?:ed|ing)|launch(?:ed|ing)|clos(?:ed|ing)|play(?:ed|ing)|paus(?:ed|ing)|"
        r"mut(?:ed|ing)|unmut(?:ed|ing)|lock(?:ed|ing)|start(?:ed|ing)|stopp(?:ed|ing)|skipp(?:ed|ing)|"
        r"increas(?:ed|ing)|decreas(?:ed|ing)|rais(?:ed|ing)|lower(?:ed|ing)|switch(?:ed|ing)|minimi[sz](?:ed|ing)|"
        r"maximi[sz](?:ed|ing)|creat(?:ed|ing)|add(?:ed|ing)|sen(?:t|ding)|delet(?:ed|ing)|mov(?:ed|ing)|"
        r"click(?:ed|ing)|typ(?:ed|ing)|press(?:ed|ing)|shut(?:ting)? down|restart(?:ed|ing))\b(?!\s+hours)", re.I)

    def _honest_about_actions(self, answer: str) -> str:
        """The model said it did something on the PC but no tool ran (seen: "Setting the volume to 40%."
        with 0 tool calls, while a game held the GPU). Never let that stand: say plainly nothing happened."""
        if self._turn_tools:
            return answer
        sentences = [x for x in re.split(r"(?<=[.!?])\s+", answer.strip()) if x]
        if not any(self._ACTION_CLAIM.search(x) for x in sentences):
            return answer
        honest = "Sorry, I didn't actually do that: nothing ran on your PC. Please say it again."
        self.agent.conversation.replace_last_answer(honest)
        log.warning("model claimed an action without a tool: %r", answer[:120])
        return honest

    # ------------------------------------------------------------------ game mode

    GAME_QUESTION = "That needs the AI model, which will slow your game for a few seconds. Go ahead?"
    GAME_DECLINED = "OK, I'll leave it. Ask me again after your game."

    async def set_game_mode(self, app: str | None) -> None:
        """A full-screen app came to the front (its name) or went away (None)."""
        if app == self.game_mode:
            return
        self.game_mode = app
        log.info("game mode %s", f"on ({app})" if app else "off")
        if app:
            await self._free_gpu()

    async def _free_gpu(self) -> None:
        unload = getattr(self.llm, "unload", None)
        if unload is None:
            return
        try:
            await unload()
        except Exception as e:                            # Ollama not running: nothing to free
            log.debug("unloading the model failed: %s", e)

    async def _agent(self, text: str, prefetch=None) -> str:
        """Qwen. During a game it asks first (the user's choice), and frees the GPU again afterwards."""
        if not self.game_mode:
            return await self.agent.handle(text, prefetch)
        if not await self.approver.confirm(self.GAME_QUESTION):
            return self.GAME_DECLINED
        try:
            return await self.agent.handle(text, prefetch)
        finally:
            await self._free_gpu()

    def emergency_stop(self) -> None:
        """Stop everything now. Call on the event loop (from another thread: loop.call_soon_threadsafe)."""
        self._stopping = True
        self._stops += 1
        self.desktop.stop_event.set()
        running = self._task is not None and not self._task.done()
        if running:
            self._task.cancel()
        for hook in self.stop_hooks:
            try:
                hook()
            except Exception:
                log.exception("stop hook failed")
        # recorded outside the request's context: name the request it stopped, so the dashboard shows it there
        self.audit.record("emergency_stop", cancelled_request=running, **({"rid": self._rid} if running and self._rid else {}))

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
        if self._game_watch is not None:
            self._game_watch.cancel()
        if self._helper_start is not None and not self._helper_start.done():
            self._helper_start.cancel()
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
        if self.memory is not None:
            self.memory.close()
            self.memory = None
        await self.llm.aclose()
