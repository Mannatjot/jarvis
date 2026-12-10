"""Hooks the floating orb needs from the voice loop: summon without the wake word, wake word off
(the mic closed while idle), and the speech level of what JARVIS is saying."""

import asyncio
import contextlib

import numpy as np
import pytest

from config.settings import VoiceSettings
from tests.test_voice import SIL, SPEECH, WAKE, FakeMic, FakeSpeaker, FakeSTT, FakeTTS, FakeVAD, FakeWake, words
from voice.audio_manager import _level
from voice.voice_loop import State, VoiceAssistant

pytestmark = pytest.mark.anyio
CFG = VoiceSettings(listen_timeout=1.0, follow_up=0.3, earcons=False)


class CountingWake(FakeWake):
    def __init__(self):
        super().__init__()
        self.scored = 0

    def score(self, chunk):
        self.scored += 1
        return super().score(chunk)


def assistant(mic, stt, handle, *, wake=None, mic_factory=None, cfg=CFG):
    states = []
    a = VoiceAssistant(cfg, mic, FakeSpeaker(), None, wake or CountingWake(), FakeVAD(), stt, FakeTTS(), handle,
                       on_state=lambda s, d: states.append(s), mic_factory=mic_factory)
    return a, states


async def test_summon_starts_a_conversation():
    heard = []

    async def handle(text):
        heard.append(text)
        return "It's 5 PM."
    # the mic hears only silence at first: no wake word. Then speech, after the summon.
    a, states = assistant(FakeMic([SIL] * 10 + words() + [SIL] * 20), FakeSTT("What time is it?"), handle)
    asyncio.get_running_loop().call_later(0.01, a.summon)
    await asyncio.wait_for(a.run(max_conversations=1), 5)
    assert heard == ["What time is it?"] and State.LISTENING in states


async def test_wake_word_still_works_alongside_summon():
    async def handle(text):
        return "Done."
    a, _ = assistant(FakeMic([SIL, WAKE] + words() + [SIL] * 20), FakeSTT("Mute."), handle)
    await asyncio.wait_for(a.run(max_conversations=1), 5)
    assert a.conversations == 1


async def test_wake_disabled_skips_scoring_and_opens_the_mic_only_to_talk():
    opened, closed = [], []
    wake = CountingWake()

    @contextlib.asynccontextmanager
    async def mic_factory():
        opened.append(1)
        try:
            yield FakeMic(words() + [SIL] * 20)
        finally:
            closed.append(1)

    async def handle(text):
        return "Done."
    cfg = CFG.model_copy(update={"wake_enabled": False})
    a, _ = assistant(None, FakeSTT("Mute."), handle, wake=wake, mic_factory=mic_factory, cfg=cfg)
    task = asyncio.create_task(a.run(max_conversations=1))
    await asyncio.sleep(0.1)
    assert opened == [] and wake.scored == 0             # idle with the wake word off: mic closed
    a.summon()
    await asyncio.wait_for(task, 5)
    assert wake.scored == 0 and opened == [1] and closed == [1]


async def test_turning_the_wake_word_off_closes_the_mic():
    opened, closed = [], []

    @contextlib.asynccontextmanager
    async def mic_factory():
        opened.append(1)
        try:
            yield FakeMic([SIL] * 400)
        finally:
            closed.append(1)

    async def handle(text):
        return "Done."
    a, _ = assistant(None, FakeSTT(), handle, mic_factory=mic_factory)
    task = asyncio.create_task(a.run())
    await asyncio.sleep(0.05)
    assert opened == [1] and closed == []                # wake word on: listening all the time
    a.set_wake(False)
    await asyncio.sleep(0.05)
    assert closed == [1]
    a.set_wake(True)
    await asyncio.sleep(0.05)
    assert opened == [1, 1]
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert closed == [1, 1]


async def test_announcement_is_spoken_with_the_wake_word_off():
    cfg = CFG.model_copy(update={"wake_enabled": False})

    async def handle(text):
        return "x"
    a, states = assistant(FakeMic([SIL] * 400), FakeSTT(), handle, cfg=cfg)
    task = asyncio.create_task(a.run())
    await asyncio.sleep(0.02)
    a.announce("Your timer is done.")
    for _ in range(100):
        if a.tts.said:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert a.tts.said == ["Your timer is done."] and State.SPEAKING in states



def test_turning_the_wake_word_on_forgets_old_audio():
    """The wake model's buffer still holds audio from before it was switched off."""
    wake = CountingWake()
    a, _ = assistant(None, FakeSTT(), None, wake=wake)
    before = wake.resets
    a.set_wake(False)
    a.set_wake(True)
    assert wake.resets == before + 1

def test_speaker_levels():
    t = np.arange(1024)
    sine = (8000 * np.sin(t / 5)).astype(np.int16)
    assert 0.65 < _level(sine) < 0.75
    assert _level(np.zeros(1024, np.int16)) == 0.0
    assert _level(np.full(1024, 32000, np.int16)) == 1.0
    assert _level(np.zeros(0, np.int16)) == 0.0


async def test_load_voice_reports_a_missing_model(tmp_path):
    from config.settings import Paths, Settings
    from voice.stack import load_voice
    s = Settings(paths=Paths(models=tmp_path))
    with pytest.raises(FileNotFoundError):
        await load_voice(s)


# ---------------------------------------------------------------- loading the models

def test_model_loading_runs_off_the_loop_and_returns_results():
    from voice.stack import in_daemon_thread
    assert asyncio.run(in_daemon_thread(lambda: 42)) == 42
    with pytest.raises(ZeroDivisionError):
        asyncio.run(in_daemon_thread(lambda: 1 / 0))


def test_quitting_during_model_loading_does_not_wait_for_it():
    """Quit right after start used to wait ~5 s for Whisper to finish loading."""
    import threading
    import time
    from voice.stack import in_daemon_thread
    release = threading.Event()

    async def main():
        task = asyncio.ensure_future(in_daemon_thread(lambda: release.wait(10)))
        await asyncio.sleep(0.1)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    start = time.monotonic()
    asyncio.run(main())
    took = time.monotonic() - start
    release.set()
    assert took < 2


def test_whisper_loads_offline(monkeypatch, tmp_path):
    """No check with huggingface.co at each start: the model is already on disk."""
    import sys
    import types
    from voice.speech_to_text import SpeechToText
    seen = {}
    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = lambda *a, **k: seen.update(k) or object()
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    SpeechToText("small", tmp_path).load()
    assert seen.get("local_files_only") is True


class _Loaded:
    def __init__(self, *a, **k):
        self.args, self.kwargs, self.loaded = a, k, False

    def load(self):
        self.loaded = True

    def reset(self):
        pass


@pytest.mark.parametrize("engine", ["whisper", "openwakeword"])
async def test_load_voice_picks_the_wake_engine(monkeypatch, engine):
    import voice.speech_to_text as stt_mod
    import voice.text_to_speech as tts_mod
    import voice.wake_word as ww_mod
    from config.settings import Settings
    from voice.stack import load_voice
    from voice.wake_whisper import WhisperWake
    for mod, name in ((stt_mod, "SpeechToText"), (tts_mod, "TextToSpeech"), (ww_mod, "WakeWord"),
                      (ww_mod, "VoiceActivity")):
        monkeypatch.setattr(mod, name, type(name, (_Loaded,), {}))
    s = Settings(voice=VoiceSettings(wake_engine=engine))
    stack = await load_voice(s)
    if engine == "whisper":
        assert isinstance(stack.wake, WhisperWake)
        assert stack.wake.stt.args[0] == "base" and stack.wake.stt.loaded     # the small fast model checks
        assert stack.wake.stt.kwargs["threads"] == 1                            # 3x less CPU per check than 4
        assert stack.wake.stt.kwargs["quiet"] is True                           # overheard speech is not logged
        assert stack.wake.vad is not stack.vad                                 # its own detector state
    else:
        assert type(stack.wake).__name__ == "WakeWord"


def test_whisper_is_the_default_wake_engine():
    assert VoiceSettings().wake_engine == "whisper" and VoiceSettings().wake_whisper_model == "base"


async def test_listen_beep_is_not_garbage_collected_while_playing(caplog):
    """The log showed 'Task was destroyed but it is pending! ... Speaker.play()': the beep was cut off."""
    import gc

    class SlowCue:
        async def play(self, audio, rate):
            await asyncio.get_running_loop().create_future()      # like a speaker waiting on its audio thread

    a, _ = assistant(None, FakeSTT(), None, cfg=CFG.model_copy(update={"earcons": True}))
    a.cue_speaker = SlowCue()
    a._cue(np.zeros(10, np.int16))
    await asyncio.sleep(0.01)
    gc.collect()
    await asyncio.sleep(0.01)
    assert "Task was destroyed" not in caplog.text


def test_the_wake_check_never_writes_what_it_overheard_to_the_log(monkeypatch, tmp_path, caplog):
    """It transcribes every sentence anyone says near the mic: those must not end up in jarvis.log."""
    import logging
    import sys
    import types
    from voice.speech_to_text import SpeechToText

    class Seg:
        text, no_speech_prob, avg_logprob = "my bank pin is in the drawer", 0.01, -0.2

    class Model:
        def __init__(self, *a, **k):
            pass

        def transcribe(self, *a, **k):
            return [Seg()], None
    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = Model
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    caplog.set_level(logging.INFO)
    assert SpeechToText("base", tmp_path, quiet=True).transcribe(np.zeros(1280, np.int16)).text.startswith("my bank")
    assert "bank" not in caplog.text
    SpeechToText("small", tmp_path).transcribe(np.zeros(1280, np.int16))     # what you say TO Jarvis is still logged
    assert "bank" in caplog.text
