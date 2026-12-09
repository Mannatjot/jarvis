"""Local speech with Piper (ONNX, CPU): a sentence takes about 0.1 s to synthesise."""

from __future__ import annotations

import logging
import re
import warnings
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)


def speakable(text: str) -> str:
    """Remove things that sound wrong read aloud (markdown, links, symbols)."""
    t = re.sub(r"https?://\S+", "the link", text)
    t = re.sub(r"[*_`#>|]+", "", t)
    t = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = t.replace("%", " percent").replace("&", " and ").replace("\\", " ")
    return re.sub(r"\s+", " ", t).strip()


class TextToSpeech:
    def __init__(self, voice_path: Path, speed: float = 1.0):
        self.voice_path, self.speed = voice_path, speed
        self._voice = None
        self.rate = 22050

    def load(self) -> None:
        if self._voice is None:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                from piper import PiperVoice
            if not self.voice_path.exists():
                raise FileNotFoundError(f"Piper voice not found: {self.voice_path}")
            self._voice = PiperVoice.load(str(self.voice_path))
            self.rate = self._voice.config.sample_rate

    def synthesize(self, text: str) -> np.ndarray:
        """Blocking: call it from a worker thread. Returns int16 audio at self.rate."""
        self.load()
        from piper import SynthesisConfig
        cfg = SynthesisConfig(length_scale=1.0 / self.speed)
        chunks = [c.audio_int16_array for c in self._voice.synthesize(speakable(text), syn_config=cfg)]
        return np.concatenate(chunks) if chunks else np.zeros(0, np.int16)
