"""The backend thread behind the orb: the bridge's signals, typed commands, on-screen approvals,
the mic retry, the Qwen warm-up, Stop and shutdown. Fakes only: no mic, speakers or models."""

import asyncio
import contextlib
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from config.settings import Paths, Settings
from core.ollama_client import OllamaUnavailable
from core.orchestrator import Reply
from tests.fakes import FakeHelper, FakeLLM, text_reply
from tests.test_voice import SIL, FakeMic, FakeSpeaker, FakeSTT, FakeTTS, FakeVAD, FakeWake
from ui.backend import Backend, map_event
from ui.bridge import Bridge
from voice.stack import VoiceStack
from voice.voice_loop import State


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Record:
    """Collects every bridge signal, in the order they came."""
    def __init__(self, bridge):
        self.events = []
        for name in ("state", "heard", "reply", "notice", "level", "ask", "asked_done", "mic_status"):
            getattr(bridge, name).connect(lambda *a, n=name: self.events.append((n, *a)), Qt.DirectConnection)

    def of(self, name):
        return [e[1:] for e in self.events if e[0] == name]


class FakeLoad:
    def __init__(self, error=None):
        self.error, self.loads = error, 0

    async def load(self):
        self.loads += 1
        if self.error:
            raise self.error
        return 0.1


class FakeJarvis:
    def __init__(self, approver, *, delay=0.0, ask=None, llm=None):
        self.approver, self.delay, self.ask = approver, delay, ask
        self.lock = asyncio.Lock()
        self.stop_hooks, self.stopped, self.closed, self.answers = [], 0, False, []
        self.llm = llm or FakeLoad()

    async def handle(self, text, channel=""):
        async with self.lock:
            if self.ask:
                self.answers.append(await self.approver.confirm(self.ask))
            await asyncio.sleep(self.delay)
            return Reply(f"Done: {text}", "router", 0.0)

    def emergency_stop(self):
        self.stopped += 1
        for h in self.stop_hooks:
            h()

    async def start_services(self):
        pass

    async def aclose(self):
        self.closed = True


def backend(bridge, jarvis_kwargs=None, **kw):
    made = {}

    def make_jarvis(settings, approver, notify, on_event):
        made["jarvis"] = FakeJarvis(approver, **(jarvis_kwargs or {}))
        made["notify"] = notify
        return made["jarvis"]

    async def no_voice(settings):
        return None
    kw.setdefault("make_voice", no_voice)
    b = Backend(Settings(), bridge, make_jarvis=make_jarvis, hotkeys=False, **kw)
    b.start()
    return b, made


def test_map_event():
    assert map_event("tool_start", {"tool": "open_app", "args": {"name": "spotify"}}) == ("executing", "Opening spotify")
    assert map_event("tool_start", {"tool": "browser_search", "args": {"query": "x"}}) == ("executing", "Searching the web")
    assert map_event("tool_start", {"tool": "zap", "args": {}}) == ("executing", "Working: zap")
    assert map_event("tool_done", {"tool": "zap", "ok": False, "message": "x" * 200}) == ("error", "x" * 80)
    assert map_event("tool_done", {"tool": "zap", "ok": True, "message": "fine"}) is None
    assert map_event("thinking", {}) is None


def test_typed_command_round_trip(app, tmp_path):
    from core.orchestrator import Orchestrator
    bridge = Bridge()
    rec = Record(bridge)
    s = Settings(paths=Paths(data=tmp_path, logs=tmp_path))
    s = s.model_copy(update={"n8n": s.n8n.model_copy(update={"enabled": False})})

    def make_jarvis(settings, approver, notify, on_event):
        return Orchestrator(s, approver, notify=notify, on_event=on_event,
                            helper=FakeHelper({"volume": {"ok": True, "level": 30, "muted": False}}),
                            llm=FakeLLM(text_reply("Hi.")))

    async def no_voice(settings):
        return None
    b = Backend(s, bridge, make_jarvis=make_jarvis, make_voice=no_voice, hotkeys=False)
    b.start()
    try:
        b.type_text("volume 30")
        assert wait_until(lambda: rec.of("reply"))
        assert rec.of("heard") == [("volume 30",)] and "30" in rec.of("reply")[0][0]
        states = [s[0] for s in rec.of("state")]
        assert states[0] == "thinking" and states[-1] == "idle"
    finally:
        b.shutdown()


def test_button_answers_typed_question(app):
    bridge = Bridge()
    rec = Record(bridge)
    b, made = backend(bridge, {"ask": "Mute the PC?"})
    try:
        b.type_text("mute")
        assert wait_until(lambda: rec.of("ask"))
        question, qid = rec.of("ask")[0]
        assert question == "Mute the PC?"
        b.answer(qid, True)
        assert wait_until(lambda: rec.of("reply"))
        assert made["jarvis"].answers == [True] and rec.of("asked_done") == [(qid,)]
    finally:
        b.shutdown()


class FakeVoiceApprover:
    def __init__(self, answer, after):
        self.answer, self.after, self.asked = answer, after, []
        self.assistant = object()

    async def confirm(self, question):
        self.asked.append(question)
        await asyncio.sleep(self.after)
        return self.answer


def test_voice_or_button_first_wins(app):
    from ui.approver import UiApprover
    bridge = Bridge()
    rec = Record(bridge)

    async def run():
        a = UiApprover(bridge, timeout=5)
        a.voice = FakeVoiceApprover(answer=True, after=0.05)        # spoken yes comes first
        assert await a.confirm("Add the event?") is True
        a.voice = FakeVoiceApprover(answer=True, after=5)           # a click on No comes first
        task = asyncio.create_task(a.confirm("Add the event?"))
        await asyncio.sleep(0.05)
        a.answer(rec.of("ask")[-1][1], False)
        assert await task is False
    asyncio.run(run())
    assert len(rec.of("asked_done")) == 2


def test_typed_question_is_buttons_only_and_times_out_no(app):
    from ui.approver import UiApprover, typed_request
    bridge = Bridge()

    async def run():
        a = UiApprover(bridge, timeout=0.1)
        a.voice = FakeVoiceApprover(answer=True, after=0.01)
        with typed_request():
            assert await a.confirm("Delete it?") is False          # no click within the time: No
        assert a.voice.asked == []                                 # never asked by voice
    asyncio.run(run())


def test_shutdown_answers_pending_no(app):
    bridge = Bridge()
    rec = Record(bridge)
    b, made = backend(bridge, {"ask": "Shut down the PC?"})
    b.type_text("shut down")
    assert wait_until(lambda: rec.of("ask"))
    t0 = time.monotonic()
    b.shutdown(timeout=5)
    assert time.monotonic() - t0 < 5 and not b.thread.is_alive()
    assert made["jarvis"].answers == [False] and made["jarvis"].closed


def test_typed_while_voice_busy(app):
    bridge = Bridge()
    rec = Record(bridge)
    b, made = backend(bridge, {"delay": 0.3})
    try:
        asyncio.run_coroutine_threadsafe(b._handle_voice("slow one"), b.loop)
        time.sleep(0.05)
        b.type_text("quick one")
        assert wait_until(lambda: len(rec.of("reply")) == 2)
        assert [r[0] for r in rec.of("reply")] == ["Done: slow one", "Done: quick one"]
    finally:
        b.shutdown()


def test_mic_failure_retries(app):
    bridge = Bridge()
    rec = Record(bridge)
    attempts = []

    @contextlib.asynccontextmanager
    async def flaky_mic():
        attempts.append(1)
        if len(attempts) <= 2:
            raise OSError("No microphone")
        yield FakeMic([SIL] * 2000)

    async def voice(settings):
        return VoiceStack(FakeWake(), FakeVAD(), FakeSTT(), FakeTTS())
    b, _ = backend(bridge, make_voice=voice, mic_factory=flaky_mic, retry_every=0.05,
                   make_speaker=lambda: FakeSpeaker())
    try:
        assert wait_until(lambda: (True, "") in rec.of("mic_status"))
        bad = [m for m in rec.of("mic_status") if not m[0]]
        assert bad and "No microphone" in bad[0][1] and len(attempts) == 3
        assert ("error", bad[0][1]) in rec.of("state")
    finally:
        b.shutdown()


def test_warm_up_failure_is_quiet(app):
    bridge = Bridge()
    rec = Record(bridge)
    llm = FakeLoad(OllamaUnavailable("Ollama isn't running."))
    b, _ = backend(bridge, {"llm": llm})

    async def not_loaded():
        return False
    b.model_loaded = not_loaded
    try:
        for _ in range(3):
            b.loop.call_soon_threadsafe(b._on_voice_state, State.LISTENING, "")
            time.sleep(0.05)
        assert wait_until(lambda: llm.loads >= 1)
        time.sleep(0.1)
        assert len(rec.of("notice")) == 1 and "Ollama" in rec.of("notice")[0][0]
    finally:
        b.shutdown()


def test_stop_calls_emergency_stop(app):
    bridge = Bridge()
    b, made = backend(bridge)
    try:
        b.stop()
        assert wait_until(lambda: made["jarvis"].stopped == 1)
    finally:
        b.shutdown()


def test_notifications_reach_the_bridge(app):
    bridge = Bridge()
    rec = Record(bridge)
    b, made = backend(bridge)
    try:
        b.loop.call_soon_threadsafe(made["notify"], "Your timer is done.")
        assert wait_until(lambda: rec.of("notice") == [("Your timer is done.",)])
    finally:
        b.shutdown()


def test_no_warm_up_during_a_game(app):
    """Loading Qwen on every "Jarvis" took 4 GB of VRAM from GTA mid-game."""
    bridge = Bridge()
    llm = FakeLoad()
    b, made = backend(bridge, {"llm": llm})

    async def not_loaded():
        return False
    b.model_loaded = not_loaded
    try:
        made["jarvis"].game_mode = "GTA5.exe"
        b.loop.call_soon_threadsafe(b._on_voice_state, State.LISTENING, "")
        time.sleep(0.2)
        assert llm.loads == 0
        made["jarvis"].game_mode = None
        b.loop.call_soon_threadsafe(b._on_voice_state, State.LISTENING, "")
        assert wait_until(lambda: llm.loads == 1)
    finally:
        b.shutdown()
