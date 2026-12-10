"""Loads the voice models once, for `main.py voice` and the floating JARVIS alike."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable
from typing import TypeVar
from dataclasses import dataclass

from config.settings import Settings

T = TypeVar("T")


@dataclass
class VoiceStack:
    wake: object        # voice.wake_whisper.WhisperWake, or voice.wake_word.WakeWord
    vad: object         # voice.wake_word.VoiceActivity
    stt: object         # voice.speech_to_text.SpeechToText
    tts: object         # voice.text_to_speech.TextToSpeech


async def in_daemon_thread(fn: Callable[[], T]) -> T:
    """Run a slow load on its own daemon thread. Unlike asyncio.to_thread, quitting while it runs
    doesn't wait for it: neither asyncio.run's shutdown nor Python's exit joins a daemon thread."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()

    def settle(ok: bool, value) -> None:
        if not future.done():
            future.set_result(value) if ok else future.set_exception(value)

    def work() -> None:
        try:
            result, ok = fn(), True
        except BaseException as e:                         # handed to the awaiting coroutine
            result, ok = e, False
        with contextlib.suppress(RuntimeError):            # the loop has closed: nobody is waiting
            loop.call_soon_threadsafe(settle, ok, result)

    threading.Thread(target=work, name="jarvis-load", daemon=True).start()
    return await future


async def load_voice(settings: Settings) -> VoiceStack:
    """Raises FileNotFoundError naming the missing model."""
    from voice.speech_to_text import SpeechToText
    from voice.text_to_speech import TextToSpeech
    from voice.wake_word import VoiceActivity, WakeWord

    from voice.wake_whisper import WhisperWake

    vs, models = settings.voice, settings.paths.models
    vad = VoiceActivity(models / "openwakeword")
    tts = TextToSpeech(models / "piper" / vs.tts_voice, vs.tts_speed)
    stt = SpeechToText(vs.whisper_model, models / "whisper", language=vs.whisper_language,
                       threads=vs.whisper_threads, beam_size=vs.whisper_beam_size)
    loads = [tts.load, stt.load]
    if vs.wake_engine == "whisper":
        gate = SpeechToText(vs.wake_whisper_model, models / "whisper", language=vs.whisper_language,
                            threads=vs.wake_whisper_threads, beam_size=1, quiet=True)
        loads.append(gate.load)
        wake = WhisperWake(VoiceActivity(models / "openwakeword"), gate, window=vs.wake_window)
    else:
        wake = WakeWord(models / "openwakeword", vs.wake_model)
    await asyncio.gather(*(in_daemon_thread(fn) for fn in loads))
    return VoiceStack(wake, vad, stt, tts)
