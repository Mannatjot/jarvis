"""Real voice models on synthetic speech: Piper says a sentence, which is fed in
80 ms chunks to the real wake word model, Silero VAD and Whisper. No microphone
or speakers are used. The end-to-end tests run only read-only requests.

Run with:  pytest -m live tests/test_voice_live.py
"""

import asyncio

import httpx
import numpy as np
import pytest
from scipy.signal import resample_poly

from config.settings import load_settings
from voice.speech_to_text import SpeechToText
from voice.text_to_speech import TextToSpeech
from voice.voice_loop import VoiceAssistant
from voice.wake_word import VoiceActivity, WakeWord

pytestmark = [pytest.mark.live]
S = load_settings()
M = S.paths.models

if not (M / "openwakeword" / "hey_jarvis_v0.1.onnx").exists():
    pytest.skip("voice models not downloaded", allow_module_level=True)


@pytest.fixture(scope="module")
def models():
    tts = TextToSpeech(M / "piper" / S.voice.tts_voice)
    stt = SpeechToText(S.voice.whisper_model, M / "whisper", language=S.voice.whisper_language,
                       threads=S.voice.whisper_threads)
    stt.load()
    return tts, stt


def speech_16k(tts: TextToSpeech, text: str) -> np.ndarray:
    a = tts.synthesize(text)
    return resample_poly(a.astype(np.float32), 160, 221).astype(np.int16)


class AudioMic:
    """Plays a recording into the assistant in 80 ms chunks, then quiet room noise."""
    def __init__(self, audio: np.ndarray, lead_seconds: float = 1.0):
        rng = np.random.default_rng(1)
        lead = rng.normal(0, 60, int(16000 * lead_seconds)).astype(np.int16)
        self.audio = np.concatenate([lead, audio])
        self.pos = 0
        self.rng = rng
        self.t0, self.n = None, 0

    async def read(self):
        # Like a real microphone: chunk n is not available before n x 80 ms; late readers get it from the buffer.
        loop = asyncio.get_running_loop()
        if self.t0 is None:
            self.t0 = loop.time()
        self.n += 1
        await asyncio.sleep(max(0.0, self.t0 + self.n * 0.08 - loop.time()))
        if self.pos < len(self.audio):
            chunk = self.audio[self.pos:self.pos + 1280]
            self.pos += 1280
            if len(chunk) == 1280:
                return chunk
        return self.rng.normal(0, 60, 1280).astype(np.int16)

    def drain(self):
        pass


class SilentSpeaker:
    async def play(self, audio, rate):
        return True

    def stop(self):
        pass


async def converse(audio, models, handle, timeout=30, follow_up=1.0):
    tts, stt = models
    cfg = S.voice.model_copy(update={"earcons": False, "follow_up": follow_up})
    a = VoiceAssistant(cfg, AudioMic(audio), SilentSpeaker(), None,
                       WakeWord(M / "openwakeword", cfg.wake_model), VoiceActivity(M / "openwakeword"),
                       stt, tts, handle)
    await asyncio.wait_for(a.run(max_conversations=1), timeout)
    return a


@pytest.mark.anyio
async def test_hey_jarvis_command_is_heard_correctly(models):
    heard = []
    async def handle(text):
        heard.append(text)
        return "Okay."
    audio = speech_16k(models[0], "Hey Jarvis. Open the calculator and set the volume to thirty.")
    await converse(audio, models, handle)
    assert len(heard) == 1
    text = heard[0].lower()
    assert "calculator" in text and ("30" in text or "thirty" in text), heard


@pytest.mark.anyio
async def test_speech_without_wake_word_is_ignored(models):
    async def handle(text):
        raise AssertionError(f"should not have woken up, heard {text!r}")
    audio = speech_16k(models[0], "Open the calculator and set the volume to thirty. What is the weather like.")
    with pytest.raises(asyncio.TimeoutError):
        await converse(audio, models, handle, timeout=6)


def _up(url):
    try:
        httpx.get(url, timeout=2, trust_env=False)
        return True
    except httpx.HTTPError:
        return False


@pytest.mark.anyio
async def test_spoken_question_end_to_end_through_router_and_qwen(models):
    """Real chain: wake word -> Whisper -> Orchestrator (router + Qwen + helper) -> reply.
    Only read-only requests: reading the volume and a general-knowledge question."""
    if not _up(f"{S.ollama.url}/api/version"):
        pytest.skip("Ollama is not running")
    from core.orchestrator import Orchestrator
    from tests.fakes import FakeApprover
    jarvis = Orchestrator(S, FakeApprover(say_yes=False, click_yes=False))
    replies = []

    async def handle(text):
        r = await jarvis.handle(text)
        replies.append((text, r.via, r.text))
        return r.text
    try:
        tts = models[0]
        gap = np.zeros(int(16000 * 0.6), np.int16)
        # the follow-up starts after the reply has been spoken (the mic buffer is emptied after JARVIS
        # speaks, so its own voice isn't heard); "The volume is at 92 percent" alone takes ~2 s
        audio = np.concatenate([speech_16k(tts, "Hey Jarvis. What's the volume?"), np.zeros(int(16000 * 3.5), np.int16),
                                speech_16k(tts, "What is the capital of Australia?"), gap])
        await converse(audio, models, handle, timeout=60, follow_up=4.0)
    finally:
        await jarvis.aclose()
    assert replies[0][1] == "router" and "volume is at" in replies[0][2].lower(), replies
    assert len(replies) == 2 and "canberra" in replies[1][2].lower(), replies


@pytest.mark.anyio
@pytest.mark.parametrize("phrase,expected", [("Hey Jarvis.", True), ("Hey Travis, how are you?", False),
                                             ("Hey guys, welcome back.", False)])
async def test_whisper_double_check_of_borderline_wake(models, phrase, expected):
    from collections import deque
    tts, stt = models
    a = VoiceAssistant(S.voice, AudioMic(np.zeros(0, np.int16), lead_seconds=0), SilentSpeaker(), None,
                       WakeWord(M / "openwakeword", S.voice.wake_model), VoiceActivity(M / "openwakeword"),
                       stt, tts, lambda t: None)
    audio = speech_16k(tts, phrase)
    recent = deque((audio[i:i + 1280] for i in range(0, len(audio) - 1279, 1280)), maxlen=25)
    a.cfg = S.voice.model_copy(update={"wake_threshold": 0.999})   # force the Whisper path
    assert await a._maybe_wake(recent) is expected

# ---------------------------------------------------------------- the Whisper wake engine (the default)

@pytest.fixture(scope="module")
def gate():
    g = SpeechToText(S.voice.wake_whisper_model, M / "whisper", language=S.voice.whisper_language,
                     threads=S.voice.wake_whisper_threads, beam_size=1, quiet=True)
    g.load()
    return g


async def converse_whisper(audio, models, gate, handle, timeout=30, follow_up=1.0):
    from voice.wake_whisper import WhisperWake
    tts, stt = models
    cfg = S.voice.model_copy(update={"earcons": False, "follow_up": follow_up})
    a = VoiceAssistant(cfg, AudioMic(audio), SilentSpeaker(), None,
                       WhisperWake(VoiceActivity(M / "openwakeword"), gate, window=cfg.wake_window),
                       VoiceActivity(M / "openwakeword"), stt, tts, handle)
    await asyncio.wait_for(a.run(max_conversations=1), timeout)
    return a


@pytest.mark.anyio
@pytest.mark.parametrize("phrase", ["Jarvis, open the calculator and set the volume to thirty.",
                                    "Hey Jarvis, open the calculator and set the volume to thirty."])
async def test_whisper_wake_one_breath_command(models, gate, phrase):
    heard = []

    async def handle(text):
        heard.append(text)
        return "Okay."
    await converse_whisper(speech_16k(models[0], phrase), models, gate, handle)
    assert len(heard) == 1
    text = heard[0].lower()
    assert "calculator" in text and ("30" in text or "thirty" in text) and "jarvis" not in text, heard


@pytest.mark.anyio
@pytest.mark.parametrize("phrase", ["Open the calculator and set the volume to thirty. What is the weather like.",
                                    "Travis, how are you doing today?", "I was telling Jarvis about it yesterday."])
async def test_whisper_wake_ignores_speech_for_someone_else(models, gate, phrase):
    async def handle(text):
        raise AssertionError(f"should not have woken up, heard {text!r}")
    with pytest.raises(asyncio.TimeoutError):
        await converse_whisper(speech_16k(models[0], phrase), models, gate, handle, timeout=8)
