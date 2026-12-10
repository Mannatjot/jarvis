"""Loads the voice models once, for `main.py voice` and the floating JARVIS alike."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from config.settings import Settings


@dataclass
class VoiceStack:
    wake: object        # voice.wake_word.WakeWord
    vad: object         # voice.wake_word.VoiceActivity
    stt: object         # voice.speech_to_text.SpeechToText
    tts: object         # voice.text_to_speech.TextToSpeech


async def load_voice(settings: Settings) -> VoiceStack:
    """Raises FileNotFoundError naming the missing model."""
    from voice.speech_to_text import SpeechToText
    from voice.text_to_speech import TextToSpeech
    from voice.wake_word import VoiceActivity, WakeWord

    vs, models = settings.voice, settings.paths.models
    wake = WakeWord(models / "openwakeword", vs.wake_model)
    vad = VoiceActivity(models / "openwakeword")
    tts = TextToSpeech(models / "piper" / vs.tts_voice, vs.tts_speed)
    stt = SpeechToText(vs.whisper_model, models / "whisper", language=vs.whisper_language,
                       threads=vs.whisper_threads, beam_size=vs.whisper_beam_size)
    await asyncio.gather(asyncio.to_thread(tts.load), asyncio.to_thread(stt.load))
    return VoiceStack(wake, vad, stt, tts)
