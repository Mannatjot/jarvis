"""Microphone in, speaker out (sounddevice / PortAudio).

The microphone delivers 80 ms chunks of 16 kHz mono int16 audio (the frame size
openWakeWord expects) into an asyncio queue. The speaker plays int16 audio and can
be stopped mid-sentence (barge-in).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import threading

import numpy as np

log = logging.getLogger(__name__)

RATE = 16000
CHUNK = 1280          # 80 ms


class Microphone:
    def __init__(self, device: str | int | None = None, max_queue: int = 250):
        self.device = device
        self._q: asyncio.Queue[np.ndarray] | None = None
        self._stream = None
        self._max = max_queue
        self.overflows = 0

    async def __aenter__(self) -> "Microphone":
        import sounddevice as sd
        loop = asyncio.get_running_loop()
        self._q = asyncio.Queue(maxsize=self._max)

        def put(chunk: np.ndarray) -> None:
            if self._q.full():                   # we fell behind: drop the oldest audio, never block
                self._q.get_nowait()
                self.overflows += 1
            self._q.put_nowait(chunk)

        def callback(indata, frames, time_info, status):
            if status:
                log.debug("mic status: %s", status)
            loop.call_soon_threadsafe(put, indata[:, 0].copy())

        self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=CHUNK,
                                      device=self.device, callback=callback)
        self._stream.start()
        return self

    async def __aexit__(self, *exc) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()

    async def read(self) -> np.ndarray:
        return await self._q.get()

    def drain(self) -> None:
        """Throw away buffered audio (e.g. JARVIS's own voice picked up while speaking)."""
        while self._q is not None and not self._q.empty():
            self._q.get_nowait()


def _level(block: np.ndarray) -> float:
    """How loud a block of int16 audio is, 0..1 (RMS / 8000): drives the orb's speaking animation."""
    if block.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))
    return min(1.0, rms / 8000.0)


class Speaker:
    def __init__(self, device: str | int | None = None, on_level: Callable[[float], None] | None = None):
        self.device = device
        self.on_level = on_level          # called from the audio thread with each block's level
        self._stop = threading.Event()
        self.playing = False

    async def play(self, audio: np.ndarray, rate: int, on_level: Callable[[float], None] | None = None) -> bool:
        """Play to the end (True) or until stop() is called (False)."""
        on_level = on_level or self.on_level
        import sounddevice as sd
        if audio.size == 0:
            return True
        loop = asyncio.get_running_loop()
        done = asyncio.Event()
        self._stop.clear()
        pos = 0

        def callback(outdata, frames, time_info, status):
            nonlocal pos
            if self._stop.is_set():
                outdata.fill(0)
                raise sd.CallbackStop
            chunk = audio[pos:pos + frames]
            outdata[:len(chunk), 0] = chunk
            outdata[len(chunk):] = 0
            pos += frames
            if on_level is not None:
                on_level(_level(chunk))
            if pos >= len(audio):
                raise sd.CallbackStop

        def finished() -> None:          # PortAudio requires this to return None
            loop.call_soon_threadsafe(done.set)

        stream = sd.OutputStream(samplerate=rate, channels=1, dtype="int16", device=self.device,
                                 callback=callback, finished_callback=finished)
        self.playing = True
        try:
            with stream:
                await done.wait()
        finally:
            self.playing = False
            if on_level is not None:
                on_level(0.0)
        return not self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()


def tone(freqs: tuple[float, ...], ms: int = 90, rate: int = 22050, volume: float = 0.18) -> np.ndarray:
    """A short soft beep (one note per frequency), used as a listening cue."""
    parts = []
    for f in freqs:
        t = np.arange(int(rate * ms / 1000)) / rate
        env = np.minimum(1, np.minimum(t, t[::-1]) * 200)          # 5 ms fade in/out, no clicks
        parts.append(np.sin(2 * np.pi * f * t) * env)
    return (np.concatenate(parts) * volume * 32767).astype(np.int16)


LISTEN_TONE = tone((660, 880))
DONE_TONE = tone((880, 660))
