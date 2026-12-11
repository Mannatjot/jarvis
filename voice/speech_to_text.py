"""Local speech recognition with faster-whisper on the CPU (int8).

The GPU is left to Qwen: it already needs most of the 6 GB. Whisper 'small' turns
a 5-second sentence into text in about 1.3 s on this PC; 'base' in about 0.5 s.
"""

from __future__ import annotations

from memory.secrets import redact

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)
# faster-whisper logs a line per call; the wake check runs on every sentence said near the mic
logging.getLogger("faster_whisper").setLevel(logging.WARNING)

# Whisper invents these from silence or noise.
_HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "subscribe", "please subscribe", "bye", "bye.", "okay", ".", "...",
}
# Words Whisper tends to mishear; a hint makes it expect them.
_HINT = "Jarvis, Spotify, Steam, YouTube, Notepad, Chrome, volume, GTA V, WhatsApp, Discord."


@dataclass(frozen=True)
class Transcript:
    text: str
    confident: bool
    no_speech_prob: float = 0.0
    avg_logprob: float = 0.0
    seconds: float = 0.0


class SpeechToText:
    def __init__(self, model: str, download_root: Path, *, language: str = "en", threads: int = 4,
                 beam_size: int = 1, quiet: bool = False):
        """quiet: never log what was heard (the wake check hears everything said near the microphone)."""
        self.model_name, self.download_root = model, download_root
        self.quiet = quiet
        self.language = language or None
        self.threads, self.beam_size = threads, beam_size
        self._model = None

    def load(self) -> None:
        if self._model is None:
            from faster_whisper import WhisperModel
            t = time.perf_counter()
            self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8",
                                       cpu_threads=self.threads, download_root=str(self.download_root),
                                       local_files_only=True)   # offline: scripts/download_models.py fetched it
            log.info("whisper %s loaded in %.1fs", self.model_name, time.perf_counter() - t)

    def transcribe(self, audio: np.ndarray) -> Transcript:
        """audio: 16 kHz mono int16. Blocking: call it from a worker thread."""
        self.load()
        t = time.perf_counter()
        f32 = audio.astype(np.float32) / 32768.0
        segments, _info = self._model.transcribe(
            f32, language=self.language, beam_size=self.beam_size, initial_prompt=_HINT,
            condition_on_previous_text=False, without_timestamps=True, vad_filter=False)
        segments = list(segments)
        text = " ".join(s.text.strip() for s in segments).strip()
        no_speech = max((s.no_speech_prob for s in segments), default=1.0)
        logprob = min((s.avg_logprob for s in segments), default=-10.0)
        clean = re.sub(r"\s+", " ", text)
        confident = (clean.lower().strip(" .!?,") not in _HALLUCINATIONS
                     and not (no_speech > 0.6 and logprob < -0.8) and logprob > -1.2)
        result = Transcript(clean, confident, no_speech, logprob, time.perf_counter() - t)
        if not self.quiet:
            log.info("heard %r (confident=%s, no_speech=%.2f, logprob=%.2f, %.2fs)",
                     redact(clean), confident, no_speech, logprob, result.seconds)   # no spoken passwords in logs
        return result
