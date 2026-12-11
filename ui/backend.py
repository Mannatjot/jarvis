"""JARVIS's backend for the floating orb: the existing Orchestrator and VoiceAssistant, run unchanged on
their own thread with their own asyncio loop. They report to the UI through the Bridge's signals; the
UI calls in through the methods below, which are safe to call from the Qt thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Awaitable, Callable

from config.settings import Settings
from core.ollama_client import OllamaError
from ui.approver import UiApprover, typed_request
from ui.bridge import Bridge
from voice.voice_loop import State, VoiceApprover, VoiceAssistant

log = logging.getLogger(__name__)

_LABELS = {
    "open_app": "Opening {name}", "open_folder": "Opening {name}", "open_website": "Opening {url}",
    "open_path": "Opening {path}", "open_place": "Opening {name}", "play": "Playing {query}",
    "browser_search": "Searching the web", "web_search": "Searching the web", "browser_open": "Opening a page",
    "browser_read": "Reading the page", "browser_click": "Clicking on the page", "browser_fill": "Filling in a field",
    "set_volume": "Setting the volume", "change_volume": "Changing the volume", "mute": "Muting",
    "set_timer": "Setting a timer", "screenshot": "Taking a screenshot", "read_screen": "Reading the screen",
    "click_control": "Clicking", "type_text": "Typing", "recall": "Remembering", "save_memory": "Saving to memory",
    "run_workflow": "Running {name}", "switch_to": "Switching to {name}",
}


def map_event(kind: str, data: dict) -> tuple[str, str] | None:
    """The orchestrator's tool events as orb states: a tool starting is 'executing' with a short label,
    a tool failing is a short 'error' flash."""
    if kind == "tool_start":
        tool = str(data.get("tool", ""))
        args = data.get("args") or {}
        label = _LABELS.get(tool)
        if label is None:
            return "executing", f"Working: {tool}"
        try:
            return "executing", label.format(**{k: str(v) for k, v in args.items()})
        except (KeyError, IndexError):
            return "executing", label.split(" {")[0]
    if kind == "tool_done" and not data.get("ok", True):
        return "error", str(data.get("message", ""))[:80]
    return None


class Backend:
    def __init__(self, settings: Settings, bridge: Bridge, *,
                 make_jarvis: Callable | None = None,
                 make_voice: Callable[[Settings], Awaitable] | None = None,
                 make_speaker: Callable[[], object] | None = None,
                 mic_factory: Callable[[], contextlib.AbstractAsyncContextManager] | None = None,
                 retry_every: float = 10.0, question_timeout: float = 60.0, hotkeys: bool = True):
        self.settings = settings
        self.bridge = bridge
        self.device = settings.voice.input_device
        self._make_jarvis = make_jarvis or self._default_jarvis
        self._make_voice = make_voice or self._default_voice
        self._make_speaker = make_speaker or self._default_speaker
        self._mic_factory = mic_factory
        self.retry_every = retry_every
        self.question_timeout = question_timeout
        self.hotkeys = hotkeys
        self.model_loaded: Callable[[], Awaitable[bool]] = self._ollama_has_model
        self.thread = threading.Thread(target=self._thread_main, name="jarvis-backend", daemon=True)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.jarvis = None
        self.assistant: VoiceAssistant | None = None
        self.approver: UiApprover | None = None
        self._ready = threading.Event()
        self._stopping: asyncio.Event | None = None
        self._voice_task: asyncio.Task | None = None
        self._voice_stack = None
        self._tasks: set[asyncio.Task] = set()
        self._warming: asyncio.Task | None = None
        self._warned = False
        self._mic_ok: bool | None = None
        self._hotkey = None

    # ---------------------------------------------------------------- called from the UI thread

    def start(self) -> None:
        self.thread.start()
        if not self._ready.wait(15):
            raise RuntimeError("JARVIS's backend didn't start")

    def summon(self) -> None:
        self._call(lambda: self.assistant and self.assistant.summon())

    def type_text(self, text: str) -> None:
        self._call(lambda: self._spawn(self._typed(text)))

    def stop(self) -> None:
        self._call(self._stop_now)

    def answer(self, qid: int, yes: bool) -> None:
        self._call(lambda: self.approver and self.approver.answer(qid, yes))

    def set_wake(self, enabled: bool) -> None:
        self._call(lambda: self.assistant and self.assistant.set_wake(enabled))

    def set_mic(self, device: str | int | None) -> None:
        def change():
            self.device = device
            self._restart_voice()
        self._call(change)

    def shutdown(self, timeout: float = 5) -> None:
        if self.loop is not None and self.thread.is_alive():
            self._call(lambda: self._stopping.set())
            self.thread.join(timeout)

    def _call(self, fn: Callable[[], object]) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(fn)

    # ---------------------------------------------------------------- the backend thread

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception:
            log.exception("JARVIS's backend stopped")
            self.bridge.state.emit("error", "JARVIS hit a problem. Restart it from the tray.")
        finally:
            self._ready.set()

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._stopping = asyncio.Event()
        self.approver = UiApprover(self.bridge, timeout=self.question_timeout)
        self.jarvis = self._make_jarvis(self.settings, self.approver, self._notify, self._on_event)
        self._ready.set()
        try:
            await self.jarvis.start_services()
            if self.hotkeys:
                self._start_hotkey()
            self._voice_task = asyncio.create_task(self._run_voice())
            await self._stopping.wait()
        finally:
            await self._close()

    async def _close(self) -> None:
        if self._hotkey is not None:
            self._hotkey.stop()
        if self.approver is not None:
            self.approver.cancel_all()                       # open questions answer No
        if self._tasks:                                      # let requests finish with that No
            await asyncio.wait(list(self._tasks), timeout=2)
        for task in [*self._tasks, self._voice_task, self._warming]:
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        with contextlib.suppress(Exception):
            await self.jarvis.aclose()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ---------------------------------------------------------------- requests

    async def _typed(self, text: str) -> None:
        self.bridge.heard.emit(text)
        self.bridge.state.emit("thinking", text)
        with typed_request():
            reply = await self.jarvis.handle(text, channel="typed")
        self.bridge.reply.emit(reply.text)
        if self.settings.ui.speak_typed_replies and self.assistant is not None:
            self.assistant.announce(reply.text)
        if self.assistant is None or self.assistant.state is State.IDLE:
            self.bridge.state.emit("idle", "")

    async def _handle_voice(self, text: str) -> str:
        self.bridge.heard.emit(text)
        reply = await self.jarvis.handle(text, channel="voice")
        self.bridge.reply.emit(reply.text)
        return reply.text

    def _stop_now(self) -> None:
        if self.approver is not None:
            self.approver.cancel_all()
        self.jarvis.emergency_stop()

    def _notify(self, text: str) -> None:
        """Timers and n8n notifications: shown in the bubble, and spoken when the voice is running."""
        self.bridge.notice.emit(text)
        if self.assistant is not None:
            self.assistant.announce(text)

    def _on_event(self, kind: str, data: dict) -> None:
        mapped = map_event(kind, data)
        if mapped is not None:
            self.bridge.state.emit(*mapped)

    # ---------------------------------------------------------------- voice

    async def _run_voice(self) -> None:
        if self._voice_stack is None:
            try:
                self._voice_stack = await self._make_voice(self.settings)
            except FileNotFoundError as e:
                self._mic_problem(f"A voice model is missing: {e}")
                return
        stack = self._voice_stack
        if stack is None:                                   # typed only (tests, or voice switched off)
            return
        speaker, cue = self._make_speaker(), self._make_speaker()
        self.assistant = VoiceAssistant(self.settings.voice, None, speaker, cue, stack.wake, stack.vad, stack.stt,
                                        stack.tts, self._handle_voice, on_state=self._on_voice_state,
                                        mic_factory=self._open_mic,
                                        wake_only=lambda: self.jarvis.game_mode is not None)
        self.approver.voice = VoiceApprover(self.assistant)
        self.jarvis.stop_hooks.append(speaker.stop)
        try:
            while not self._stopping.is_set():
                try:
                    await self.assistant.run()
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as e:                       # usually the microphone: unplugged, in use, denied
                    log.warning("voice loop stopped: %s", e)
                    self._mic_problem(f"Microphone problem: {e}")
                    await asyncio.sleep(self.retry_every)
        finally:
            with contextlib.suppress(ValueError):
                self.jarvis.stop_hooks.remove(speaker.stop)

    def _restart_voice(self) -> None:
        async def restart():
            if self._voice_task is not None:
                self._voice_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._voice_task
            self._voice_task = asyncio.create_task(self._run_voice())
        self._spawn(restart())

    @contextlib.asynccontextmanager
    async def _open_mic(self):
        factory = self._mic_factory or self._default_mic
        async with factory() as mic:
            if self._mic_ok is not True:
                self._mic_ok = True
                self.bridge.mic_status.emit(True, "")
            yield mic

    def _mic_problem(self, message: str) -> None:
        self._mic_ok = False
        self.bridge.mic_status.emit(False, message)
        self.bridge.state.emit("error", message)

    def _on_voice_state(self, state: State, detail: str) -> None:
        self.bridge.state.emit(state.value, detail)
        if state is State.LISTENING and (self._warming is None or self._warming.done()):
            self._warming = asyncio.ensure_future(self._warm_llm())

    async def _warm_llm(self) -> None:
        """Load Qwen while the user is still talking, so it isn't held on the GPU all day. Not during a
        game: that took 4 GB of VRAM from GTA (Qwen loads only if the user agrees, see Orchestrator._agent)."""
        if getattr(self.jarvis, "game_mode", None):
            return
        try:
            if not await self.model_loaded():
                await self.jarvis.llm.load()
        except OllamaError as e:
            log.warning("couldn't warm up the model: %s", e)
            if not self._warned:
                self._warned = True
                self.bridge.notice.emit(f"{e.user_message} Simple commands still work.")
        except Exception:
            log.exception("model warm-up failed")

    async def _ollama_has_model(self) -> bool:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=2, trust_env=False) as http:
                r = await http.get(f"{self.settings.ollama.url}/api/ps")
                names = [m.get("name", "") for m in r.json().get("models", [])]
        except Exception:
            return False
        want = self.settings.ollama.model
        return any(n == want or n.split(":")[0] == want.split(":")[0] and want.endswith(n.split(":")[-1]) for n in names)

    # ---------------------------------------------------------------- defaults for the real thing

    def _default_jarvis(self, settings, approver, notify, on_event):
        from core.orchestrator import Orchestrator
        return Orchestrator(settings, approver, notify=notify, on_event=on_event)

    async def _default_voice(self, settings):
        from voice.stack import load_voice
        return await load_voice(settings)

    def _default_speaker(self):
        from voice.audio_manager import Speaker
        return Speaker(self.settings.voice.output_device, on_level=self.bridge.level.emit)

    def _default_mic(self):
        from voice.audio_manager import Microphone
        return Microphone(self.device)

    def _start_hotkey(self) -> None:
        from core.emergency_stop import HotkeyListener
        key = self.settings.desktop.emergency_hotkey
        try:
            listener = HotkeyListener(key, lambda: self.loop.call_soon_threadsafe(self._stop_now))
        except ValueError as e:
            log.warning("emergency hotkey %r is not valid: %s", key, e)
            return
        if listener.start():
            self._hotkey = listener
        else:
            log.warning("emergency hotkey %s is taken by another app", key)
