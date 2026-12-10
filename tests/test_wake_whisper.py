"""Waking on "Jarvis" recognised by Whisper: the spotter on its own, then inside the voice loop.

Fake audio chunks carry a code in their first sample (see tests/test_voice.py): 0 = silence, 2 = speech.
"""

import asyncio

import numpy as np
import pytest

from config.settings import VoiceSettings
from tests.test_voice import SIL, SPEECH, FakeMic, FakeSpeaker, FakeSTT, FakeTTS, FakeVAD, ch
from voice.speech_to_text import Transcript
from voice.voice_loop import State, VoiceAssistant
from voice.wake_whisper import WhisperWake, starts_with_jarvis

pytestmark = pytest.mark.anyio
CFG = VoiceSettings(listen_timeout=1.0, follow_up=0.3, earcons=False)


class CountingSTT(FakeSTT):
    def __init__(self, *texts):
        super().__init__(*texts)
        self.calls = 0
        self.seconds: list[float] = []

    def transcribe(self, audio):
        self.calls += 1
        self.seconds.append(len(audio) / 16000)
        return super().transcribe(audio)


async def feed_all(spotter, codes):
    hits = []
    for c in codes:
        hit = await spotter.feed(ch(c))
        if hit is not None:
            hits.append(hit)
    return hits


@pytest.mark.parametrize("text,expected", [
    ("Jarvis.", True), ("Jarvis, open Notepad.", True), ("Hey Jarvis!", True), ("OK, Jarvis, what time is it", True),
    ("Hey, Jarvis.", True), ("Jervis open calculator", True),
    ("I told Jarvis about it", False), ("Travis, come here", False), ("Open notepad.", False), ("", False),
])
def test_starts_with_jarvis(text, expected):
    assert starts_with_jarvis(text) is expected


async def test_wakes_on_a_sentence_starting_with_jarvis():
    stt = CountingSTT("Jarvis, open notepad")
    spotter = WhisperWake(FakeVAD(), stt, window=1.5)
    hits = await feed_all(spotter, [SIL] * 5 + [SPEECH] * 30)
    assert len(hits) == 1 and stt.calls == 1
    hit = hits[0]
    assert hit.text == "Jarvis, open notepad" and not hit.finished       # still talking: the loop records the rest
    assert 1.4 <= stt.seconds[0] <= 2.2                                   # only the opening was checked


async def test_a_short_jarvis_is_checked_when_it_ends():
    stt = CountingSTT("Jarvis.")
    spotter = WhisperWake(FakeVAD(), stt, window=1.5)
    hits = await feed_all(spotter, [SPEECH] * 6 + [SIL] * 10)
    assert len(hits) == 1 and hits[0].finished


async def test_other_speech_is_checked_once_then_ignored_until_a_pause():
    stt = CountingSTT("So I was saying to him", "Jarvis, what's the time")
    spotter = WhisperWake(FakeVAD(), stt, window=1.5)
    hits = await feed_all(spotter, [SPEECH] * 60)                        # a long sentence for someone else
    assert hits == [] and stt.calls == 1
    hits = await feed_all(spotter, [SIL] * 10 + [SPEECH] * 25)           # a pause, then "Jarvis, ..."
    assert len(hits) == 1 and stt.calls == 2


async def test_a_blip_is_not_sent_to_whisper():
    stt = CountingSTT()
    spotter = WhisperWake(FakeVAD(), stt, window=1.5)
    assert await feed_all(spotter, [SPEECH] * 2 + [SIL] * 10) == []
    assert stt.calls == 0


# ---------------------------------------------------------------- inside the voice loop

def make(script, gate_texts, main_texts, handle, speaker=None):
    gate = CountingSTT(*gate_texts)
    main = CountingSTT(*main_texts)
    states = []
    a = VoiceAssistant(CFG, FakeMic(script), speaker or FakeSpeaker(), None,
                       WhisperWake(FakeVAD(), gate, window=1.5), FakeVAD(), main, FakeTTS(), handle,
                       on_state=lambda s, d: states.append(s))
    return a, gate, main, states


async def run_one(a, timeout=5):
    await asyncio.wait_for(a.run(max_conversations=1), timeout)
    for _ in range(400):
        if a.state is State.IDLE:
            break
        await asyncio.sleep(0.01)


async def test_one_breath_command():
    got = []

    async def handle(text):
        got.append(text)
        return "Opened Notepad."
    # "Jarvis, open notepad" in one breath (2 s), then quiet
    a, gate, main, states = make([SIL] * 3 + [SPEECH] * 25 + [SIL] * 40, ["Jarvis, open"],
                                 ["Jarvis, open notepad."], handle)
    await run_one(a)
    assert got == ["open notepad."]
    assert main.seconds[0] >= 2.0                                        # the whole sentence, not just the check
    assert State.LISTENING in states


async def test_bare_jarvis_gets_an_answer_without_a_second_transcription():
    got = []

    async def handle(text):
        got.append(text)
        return "Yes?"
    a, gate, main, _ = make([SPEECH] * 6 + [SIL] * 40, ["Jarvis."], [], handle)
    await run_one(a)
    assert got == ["Jarvis."] and main.calls == 0


async def test_speech_for_someone_else_never_reaches_jarvis():
    async def handle(text):
        raise AssertionError("should not be called")
    a, gate, main, _ = make([SPEECH] * 30 + [SIL] * 10 + [SPEECH] * 8 + [SIL] * 10,
                            ["We should go there tomorrow", "Yeah, sounds good."], [], handle)
    task = asyncio.create_task(a.run())
    for _ in range(300):                                                # both sentences checked
        if gate.calls == 2:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert a.conversations == 0 and gate.calls == 2


async def test_interrupting_carries_the_new_request():
    got = []

    async def handle(text):
        got.append(text)
        if len(got) == 1:
            await asyncio.sleep(5)                                      # a slow request...
        return "It's 5 PM."
    # wake + "open notepad", then while it thinks: "Jarvis, what's the time" in one breath
    script = [SPEECH] * 25 + [SIL] * 12 + [SPEECH] * 25 + [SIL] * 60
    a, gate, main, _ = make(script, ["Jarvis, open", "Jarvis, what's the"],
                            ["Jarvis, open notepad.", "Jarvis, what's the time?"], handle)
    await run_one(a, timeout=8)
    assert got == ["open notepad.", "what's the time?"]
