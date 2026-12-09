"""Decides when the user started and finished a sentence, from per-chunk speech
probabilities. Pure logic (no models), so it is easy to test.

  waiting -> speech once `min_speech` chunks in a row look like speech
  speech  -> done once `end_silence` chunks in a row look like silence
  waiting -> timeout if nobody speaks within `start_timeout` chunks
  speech  -> done (cut) at `max_chunks`

A little audio from before speech started (pre-roll) is kept so the first word isn't clipped.
"""

from __future__ import annotations

from collections import deque

import numpy as np

CHUNK_SECONDS = 0.08


class Endpointer:
    def __init__(self, start_timeout: float, end_silence: float = 0.8, max_utterance: float = 15.0,
                 min_speech: int = 2, pre_roll: int = 4, on: float = 0.5, off: float = 0.3):
        self.start_timeout = max(1, int(start_timeout / CHUNK_SECONDS))
        self.end_silence = max(1, int(end_silence / CHUNK_SECONDS))
        self.max_chunks = max(1, int(max_utterance / CHUNK_SECONDS))
        self.min_speech, self.on, self.off = min_speech, on, off
        self._pre: deque[np.ndarray] = deque(maxlen=pre_roll + min_speech)
        self._chunks: list[np.ndarray] = []
        self._waited = 0
        self._run = 0           # consecutive speech chunks (waiting) or silence chunks (speech)
        self.state = "waiting"

    def feed(self, chunk: np.ndarray, speech_prob: float) -> str:
        if self.state in ("done", "timeout"):
            return self.state
        if self.state == "waiting":
            self._pre.append(chunk)
            self._waited += 1
            self._run = self._run + 1 if speech_prob >= self.on else 0
            if self._run >= self.min_speech:
                self.state = "speech"
                self._chunks = list(self._pre)
                self._run = 0
            elif self._waited >= self.start_timeout:
                self.state = "timeout"
            return self.state
        self._chunks.append(chunk)
        self._run = self._run + 1 if speech_prob < self.off else 0
        if self._run >= self.end_silence or len(self._chunks) >= self.max_chunks:
            self.state = "done"
        return self.state

    def audio(self) -> np.ndarray:
        return np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.int16)
