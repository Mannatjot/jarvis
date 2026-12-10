"""Voice loop logic with scripted fakes: no microphone, speakers or models needed.

Fake audio chunks carry a code in their first sample:
  0 = silence, 1 = "Hey Jarvis", 2 = speech, 3 = a borderline wake score (0.4)
"""

import asyncio

import numpy as np
import pytest

from config.settings import VoiceSettings
from voice.audio_manager import tone
from voice.endpointing import Endpointer
from voice.speech_to_text import Transcript
from voice.text_to_speech import speakable
from voice.voice_loop import State, VoiceApprover, VoiceAssistant, is_dismissal, strip_wake_word, yes_or_no

SIL, WAKE, SPEECH, MAYBE = 0, 1, 2, 3


def ch(code: int) -> np.ndarray:
    return np.full(1280, code, np.int16)


def words(n=4):   # a short sentence followed by enough silence to end it
    return [SPEECH] * n + [SIL] * 12


# ---------------------------------------------------------------- pure helpers

def test_endpointer_waits_then_ends_on_silence():
    ep = Endpointer(start_timeout=2.0, end_silence=0.8)
    assert ep.feed(ch(SIL), 0.0) == "waiting"
    ep.feed(ch(SPEECH), 0.9)
    assert ep.feed(ch(SPEECH), 0.9) == "speech"
    for _ in range(9):
        assert ep.feed(ch(SIL), 0.1) == "speech"
    assert ep.feed(ch(SIL), 0.1) == "done"
    assert len(ep.audio()) >= 1280 * 12          # includes pre-roll


def test_endpointer_ignores_a_single_blip_and_times_out():
    ep = Endpointer(start_timeout=0.4)
    states = [ep.feed(ch(SIL), p) for p in (0.9, 0.1, 0.1, 0.1, 0.1)]
    assert states[-1] == "timeout"


def test_endpointer_cuts_very_long_speech():
    ep = Endpointer(start_timeout=1, max_utterance=1.0)
    states = [ep.feed(ch(SPEECH), 0.9) for _ in range(20)]
    assert "done" in states


@pytest.mark.parametrize("text,expected", [
    ("Yes.", True), ("yeah go ahead", True), ("Jarvis, do it", True), ("okay", True),
    ("No.", False), ("no wait", False), ("don't", False), ("yes... no, cancel", False),
    ("what?", None), ("banana", None),
])
def test_yes_or_no(text, expected):
    assert yes_or_no(text) is expected


def test_dismissal():
    assert is_dismissal("Thank you, Jarvis.", False)
    assert is_dismissal("never mind", False)
    assert not is_dismissal("stop", False)          # plain "stop" pauses the music...
    assert is_dismissal("stop", True)               # ...unless you just interrupted JARVIS
    assert not is_dismissal("thanks, now open spotify", False)


def test_speakable():
    assert speakable("**Volume** is now 30%.") == "Volume is now 30 percent."
    assert speakable("See https://example.com/x for more") == "See the link for more"


def test_tone_is_quiet_int16():
    t = tone((660, 880))
    assert t.dtype == np.int16 and 0 < np.abs(t).max() < 0.25 * 32767


# ---------------------------------------------------------------- fakes

class FakeMic:
    def __init__(self, script):
        self.script = list(script)
        self.reads = 0

    async def read(self):
        await asyncio.sleep(0.002)
        self.reads += 1
        return ch(self.script.pop(0)) if self.script else ch(SIL)   # a real mic never stops: silence

    def drain(self):
        pass


class FakeWake:
    def __init__(self):
        self.resets = 0

    def score(self, chunk):
        return {WAKE: 1.0, MAYBE: 0.4}.get(int(chunk[0]), 0.0)

    def reset(self):
        self.resets += 1


class FakeVAD:
    def prob(self, chunk):
        return 0.95 if chunk[0] == SPEECH else 0.02

    def reset(self):
        pass


class FakeSTT:
    def __init__(self, *texts):
        self.texts = list(texts)

    def transcribe(self, audio):
        t = self.texts.pop(0)
        if isinstance(t, Transcript):
            return t
        return Transcript(t, confident=True)


class FakeTTS:
    rate = 1000
    def __init__(self):
        self.said = []

    def synthesize(self, text):
        self.said.append(text)
        return np.zeros(10, np.int16)


class FakeSpeaker:
    def __init__(self, seconds=0.01):
        self.seconds = seconds
        self.stopped = 0
        self._stop = asyncio.Event()

    async def play(self, audio, rate):
        self._stop = asyncio.Event()
        try:
            await asyncio.wait_for(self._stop.wait(), self.seconds)
            return False
        except asyncio.TimeoutError:
            return True

    def stop(self):
        self.stopped += 1
        self._stop.set()


CFG = VoiceSettings(listen_timeout=1.0, follow_up=0.5, earcons=False)


def make(script, stt, handle, speaker=None):
    tts = FakeTTS()
    states = []
    a = VoiceAssistant(CFG, FakeMic(script), speaker or FakeSpeaker(), None, FakeWake(), FakeVAD(),
                       stt, tts, handle, on_state=lambda s, d: states.append(s))
    return a, tts, states


async def run_one(a, timeout=5):
    await asyncio.wait_for(a.run(max_conversations=1), timeout)
    # let the final follow-up window expire
    for _ in range(400):
        if a.state is State.IDLE:
            break
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------- loop behaviour

@pytest.mark.anyio
async def test_wake_listen_think_speak_then_follow_up_expires():
    seen = []
    async def handle(text):
        seen.append(text)
        return "Opened Calculator."
    a, tts, states = make([SIL, SIL, WAKE] + words() + [SIL] * 20, FakeSTT("Open the calculator."), handle)
    await run_one(a)
    assert seen == ["Open the calculator."] and tts.said == ["Opened Calculator."]
    assert states[:4] == [State.IDLE, State.LISTENING, State.THINKING, State.THINKING]
    assert State.SPEAKING in states and states[-1] is State.IDLE


@pytest.mark.anyio
async def test_no_wake_word_no_conversation():
    async def handle(text):
        raise AssertionError("should not be called")
    a, _, _ = make([SPEECH] * 30, FakeSTT(), handle)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(a.run(max_conversations=1), 0.3)
    assert a.conversations == 0


@pytest.mark.anyio
async def test_follow_up_without_wake_word():
    seen = []
    async def handle(text):
        seen.append(text)
        return f"ok {len(seen)}"
    a, tts, _ = make([WAKE] + words() + [SIL] * 3 + words() + [SIL] * 20,
                     FakeSTT("open spotify", "and set the volume to 30"), handle)
    await run_one(a)
    assert seen == ["open spotify", "and set the volume to 30"]


@pytest.mark.anyio
async def test_hey_jarvis_while_speaking_stops_it():
    seen = []
    async def handle(text):
        seen.append(text)
        return "a very long answer" if len(seen) == 1 else "short"
    speaker = FakeSpeaker(seconds=0.5)
    # while the first answer plays, the mic hears the wake word, then a new command
    a, tts, _ = make([WAKE] + words() + [SIL] * 5 + [WAKE] + words() + [SIL] * 20,
                     FakeSTT("tell me a story", "pause the music"), handle, speaker)
    await run_one(a)
    assert speaker.stopped >= 1 and seen == ["tell me a story", "pause the music"]


@pytest.mark.anyio
async def test_hey_jarvis_while_thinking_cancels_the_request():
    cancelled = []
    async def handle(text):
        if text == "slow question":
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.append(text)
                raise
        return "fast answer"
    a, tts, _ = make([WAKE] + words() + [SIL] * 3 + [WAKE] + words() + [SIL] * 20,
                     FakeSTT("slow question", "open steam"), handle)
    await run_one(a)
    assert cancelled == ["slow question"] and tts.said == ["fast answer"]


@pytest.mark.anyio
async def test_unclear_speech_asks_again_once():
    seen = []
    async def handle(text):
        seen.append(text)
        return "done"
    a, tts, _ = make([WAKE] + words() + words() + [SIL] * 20,
                     FakeSTT(Transcript("mmhm", confident=False), "open youtube"), handle)
    await run_one(a)
    assert tts.said[0] == "Sorry, say that again?" and seen == ["open youtube"]


@pytest.mark.anyio
async def test_thanks_ends_the_conversation():
    async def handle(text):
        raise AssertionError("should not be called")
    a, tts, _ = make([WAKE] + words() + [SIL] * 5, FakeSTT("Thank you Jarvis"), handle)
    await run_one(a)
    assert tts.said == ["You're welcome."]


@pytest.mark.anyio
async def test_timer_announcement_spoken_when_idle():
    async def handle(text):
        return ""
    a, tts, _ = make([SIL] * 5 + [WAKE] + [SIL] * 30, FakeSTT(), handle)
    a.announce("Your timer is done.")
    await run_one(a)
    assert tts.said[0] == "Your timer is done."


# ---------------------------------------------------------------- spoken approval

@pytest.mark.anyio
@pytest.mark.parametrize("answers,expected", [
    (["yes please"], True), (["no"], False), (["what", "yeah"], True), (["what", "huh"], False),
])
async def test_voice_confirm(answers, expected):
    a, tts, _ = make([SIL] + (words() + [SIL]) * len(answers), FakeSTT(*answers), None)
    ok = await VoiceApprover(a).confirm("Shut down the PC (in 30 seconds)?")
    assert ok is expected
    assert tts.said[0] == "Shut down the PC (in 30 seconds)? Say yes or no."


@pytest.mark.anyio
async def test_voice_confirm_silence_means_no():
    a, _, _ = make([SIL] * 200, FakeSTT(), None)
    assert await VoiceApprover(a).confirm("Restart?") is False


# ---------------------------------------------------------------- borderline wake word

@pytest.mark.anyio
async def test_borderline_wake_confirmed_by_whisper():
    seen = []
    async def handle(text):
        seen.append(text)
        return "ok"
    a, _, _ = make([SIL, MAYBE] + [SIL] * 6 + words() + [SIL] * 20, FakeSTT("Hey Jarvis.", "open notepad"), handle)
    await run_one(a)
    assert seen == ["open notepad"]


@pytest.mark.anyio
async def test_borderline_wake_rejected_when_whisper_hears_something_else():
    async def handle(text):
        raise AssertionError("should not wake")
    stt = FakeSTT("Hey Travis, how are you?")
    a, _, _ = make([SIL, MAYBE] + [SIL] * 40, stt, handle)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(a.run(max_conversations=1), 0.5)
    assert a.conversations == 0 and stt.texts == []        # Whisper was asked once


@pytest.mark.anyio
async def test_borderline_then_strong_score_wakes_without_whisper():
    async def handle(text):
        return "ok"
    stt = FakeSTT("open steam")                              # only the command gets transcribed
    a, _, _ = make([SIL, MAYBE, WAKE] + words() + [SIL] * 20, stt, handle)
    await run_one(a)
    assert stt.texts == []

@pytest.mark.parametrize("text,expected", [
    ("Jarvis, how is the weather in Punjab?", "how is the weather in Punjab?"),
    ("Hey Jarvis. Open Spotify.", "Open Spotify."), ("Jarvis.", ""), ("Hey, Jarvis!", ""),
    ("open jarvis folder", "open jarvis folder"), ("Hey there", "Hey there"),
])
def test_strip_wake_word(text, expected):
    assert strip_wake_word(text) == expected


@pytest.mark.anyio
async def test_bare_jarvis_is_answered_and_a_leading_jarvis_is_dropped():
    seen = []
    async def handle(text):
        seen.append(text)
        return "ok"
    a, tts, _ = make([WAKE] + words() + [SIL] * 3 + words() + [SIL] * 20,
                     FakeSTT("Jarvis.", "Jarvis, open notepad"), handle)
    await run_one(a)
    assert seen == ["Jarvis.", "open notepad"] and tts.said == ["ok", "ok"]