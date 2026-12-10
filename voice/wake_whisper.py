"""Waking on "Jarvis", recognised by Whisper instead of a wake word model.

The stock "hey_jarvis" model was trained on synthetic American voices and scored the user's real voice
0.00-0.15, while Whisper transcribed every phrase correctly. So: a voice activity detector (Silero, about
1 ms per 80 ms chunk) runs all the time, and only when someone speaks does Whisper check the opening
`window` seconds. A sentence starting with "Jarvis" wakes JARVIS and is handed over whole, so
"Jarvis, open notepad" works in one breath. Anything else is ignored until the speaker pauses.

Cost: almost nothing in a quiet room; one Whisper check (about 0.45 s with `base`) per sentence
anybody says near the microphone.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)

CHUNK_SECONDS = 0.08
# How Whisper may spell "Jarvis", optionally after "hey", "ok" and so on: only at the start.
_START = re.compile(r"^\W*(?:(?:hey|hi|hello|ok|okay|yo)\W+)?"
                    r"(?:jarvis|jarvi|jarvas|jarves|jervis|javis|jarviss|charvis|jarbis)\b", re.IGNORECASE)


def starts_with_jarvis(text: str) -> bool:
    return bool(_START.match(text or ""))


@dataclass
class WakeHit:
    audio: np.ndarray       # the sentence so far, from just before it started
    text: str               # what the check heard
    finished: bool          # the sentence had already ended


class WhisperWake:
    def __init__(self, vad, stt, *, window: float = 1.5, end_silence: float = 0.5, min_speech: float = 0.24,
                 on: float = 0.5, off: float = 0.3, pre_roll: int = 4):
        self.vad, self.stt = vad, stt
        self.on, self.off = on, off
        self.pre_roll = pre_roll
        self.window = max(1, int(window / CHUNK_SECONDS)) + pre_roll
        self.end = max(1, int(end_silence / CHUNK_SECONDS))
        self.min_voiced = max(1, int(min_speech / CHUNK_SECONDS))
        self.reset()

    def reset(self) -> None:
        self.state = "quiet"                 # quiet -> speech -> (check) -> quiet, or skip until a pause
        self._pre: deque[np.ndarray] = deque(maxlen=self.pre_roll + 2)
        self._chunks: list[np.ndarray] = []
        self._run = 0                        # speech chunks in a row (quiet), silent chunks in a row (speech, skip)
        self._voiced = 0
        self.vad.reset()

    async def feed(self, chunk: np.ndarray) -> WakeHit | None:
        p = self.vad.prob(chunk)
        if self.state == "quiet":
            self._pre.append(chunk)
            self._run = self._run + 1 if p >= self.on else 0
            if self._run >= 2:
                self.state, self._chunks, self._voiced, self._run = "speech", list(self._pre), 2, 0
            return None
        if self.state == "skip":
            self._run = self._run + 1 if p < self.off else 0
            if self._run >= self.end:
                self._quiet()
            return None
        self._chunks.append(chunk)
        if p < self.off:
            self._run += 1
        else:
            self._run, self._voiced = 0, self._voiced + 1
        ended = self._run >= self.end
        if not ended and len(self._chunks) < self.window:
            return None
        if self._voiced < self.min_voiced:               # a cough or a click: not worth a check
            self._quiet()
            return None
        audio = np.concatenate(self._chunks)
        text = (await asyncio.to_thread(self.stt.transcribe, audio)).text.strip()
        if starts_with_jarvis(text):
            self._quiet()
            return WakeHit(audio, text, ended)
        if ended:
            self._quiet()
        else:
            self.state, self._chunks, self._run = "skip", [], 0
        return None

    def _quiet(self) -> None:
        self.state, self._chunks, self._run, self._voiced = "quiet", [], 0, 0
        self._pre.clear()
