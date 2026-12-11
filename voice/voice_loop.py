"""The voice assistant: wake word -> listen -> think -> speak -> follow-up.

Two wake engines: voice/wake_whisper.WhisperWake (the default) wakes on a sentence starting with "Jarvis"
and hands the whole sentence over ("Jarvis, open notepad" in one breath); voice/wake_word.WakeWord is the
openWakeWord "hey_jarvis" model, with a Whisper double-check for borderline scores.

States (shown to the user as the indicator):
  idle       only the wake detector runs (about 2 % of one CPU core in a quiet room)
  listening  recording until you stop talking (Silero VAD)
  thinking   Whisper, then the router or Qwen and tools
  speaking   Piper voice

Interruptions: saying "Jarvis, ..." while JARVIS is thinking cancels the request; while it is
speaking it stops talking. Either way it listens again straight away (with the Whisper engine, what
followed "Jarvis" is the next request).

After answering, it listens for a follow-up for a few seconds without the wake
word. Silence, "thanks", "never mind" etc. end the conversation.
"""

from __future__ import annotations

from memory.secrets import redact

import asyncio
import contextlib
import logging
import re
from collections import deque
from collections.abc import Awaitable, Callable
from enum import Enum
from typing import Any

import numpy as np

from config.settings import VoiceSettings
from core.router import normalize
from security.gui_confirm import ask_yes_no
from voice.audio_manager import DONE_TONE, LISTEN_TONE
from voice.endpointing import Endpointer
from voice.speech_to_text import Transcript
from voice.wake_whisper import WakeHit

log = logging.getLogger(__name__)


class State(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"


_DISMISS = {"thanks", "thank you", "thanks a lot", "that's all", "that is all", "never mind", "nevermind",
            "nothing", "no thanks", "no thank you", "cancel", "shut up", "be quiet", "quiet", "goodbye", "bye",
            "ok thanks", "okay thanks", "that's it", "all good", "no", "nope"}
_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|confirm|confirmed|affirmative|go ahead|do it|please do|ok|okay|correct|"
                  r"of course|go for it)\b")
_NO = re.compile(r"\b(no|nope|nah|don't|do not|cancel|stop|never ?mind|negative|wait|not)\b")


# How Whisper may spell "Jarvis" when it hears it.
_JARVIS = re.compile(r"\b(jarvis|jarvi|jarvas|jarves|jervis|javis|jarviss|charvis|jarbis)\b")
_RECENT_CHUNKS = 25       # 2 s of audio kept for the Whisper double-check
_PEAK_CHUNKS = 4          # 0.32 s more listening before deciding


_LEADING_WAKE = re.compile(r"^\W*(?:(?:hey|hi|hello|ok|okay|yo)\W+)?" + _JARVIS.pattern + r"\W*", re.IGNORECASE)


def strip_wake_word(text: str) -> str:
    """People repeat the wake word: "Jarvis, open Spotify" -> "open Spotify"; "Hey Jarvis." -> ""."""
    return _LEADING_WAKE.sub("", text, count=1).strip()


# A yes must be nothing but a yes: "Okay, let's roll" from a game or a film is not an approval.
_YES_WORDS = {"yes", "yeah", "yep", "yup", "sure", "confirm", "confirmed", "affirmative", "go", "ahead", "do", "it",
              "please", "ok", "okay", "correct", "that's", "right", "absolutely", "definitely", "fine", "jarvis",
              "sir", "thanks", "thank", "you", "for", "of", "course", "thing"}


def yes_or_no(text: str) -> bool | None:
    """'Yes please' -> True, 'no, wait' -> False, anything else -> None. 'No' wins over 'yes'."""
    s = normalize(text)
    if _NO.search(s):
        return False
    words = re.findall(r"[a-z']+", s)
    if _YES.search(s) and len(words) <= 5 and all(w in _YES_WORDS for w in words):
        return True
    return None


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def is_echo(heard: str, spoken: str) -> bool:
    """Did the microphone just hear JARVIS itself reading out "Jarvis, ..." (an email subject, a page)?"""
    said = _words(spoken)
    if not any(_JARVIS.fullmatch(w) for w in said):
        return False
    rest = _words(strip_wake_word(heard))[:3]
    if not rest:
        return True
    n = len(rest)
    return any(_JARVIS.fullmatch(said[i]) and said[i + 1:i + 1 + n] == rest for i in range(len(said)))


def is_dismissal(text: str, after_interrupt: bool) -> bool:
    s = normalize(text).strip(" ,")
    return s in _DISMISS or (after_interrupt and s in {"stop", "stop it", "stop talking", "enough"})


Handler = Callable[[str], Awaitable[str]]
StateSink = Callable[[State, str], None]


class VoiceAssistant:
    def __init__(self, cfg: VoiceSettings, mic, speaker, cue_speaker, wake, vad, stt, tts, handle: Handler,
                 *, on_state: StateSink = lambda s, d: None,
                 mic_factory: Callable[[], contextlib.AbstractAsyncContextManager] | None = None,
                 wake_only: Callable[[], bool] = lambda: False):
        self.cfg = cfg
        self.mic, self.speaker, self.cue_speaker = mic, speaker, cue_speaker
        self.wake, self.vad, self.stt, self.tts = wake, vad, stt, tts
        self.handle = handle
        self.on_state = on_state
        # during a game (game mode) the speakers carry other people's words: no follow-up without "Jarvis"
        self.wake_only = wake_only
        self._spoken = ""                   # what JARVIS is saying now (so it doesn't obey its own voice)
        self.state = State.IDLE
        self.mic_lock = asyncio.Lock()      # the approver borrows the microphone mid-request
        self._announcements: asyncio.Queue[str] = asyncio.Queue()
        self.conversations = 0
        # The floating orb: summon without the wake word, and the wake word switched off. With a
        # mic_factory the microphone is opened only while it's needed (all the time with the wake
        # word on; just for the conversation with it off).
        self.wake_enabled = cfg.wake_enabled
        self.mic_factory = mic_factory
        self._mic_cm: contextlib.AbstractAsyncContextManager | None = None
        self._summoned = False
        self._poke = asyncio.Event()        # summon, announce or a wake-word switch while waiting with the mic off
        # Whisper wake (voice/wake_whisper.py): it hands over the whole sentence that started with "Jarvis".
        self.spotter = wake if callable(getattr(wake, "feed", None)) else None
        self._barge: WakeHit | None = None  # "Jarvis, ..." said over JARVIS: the next request
        self._cues: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ public

    def announce(self, text: str) -> None:
        """Say something when idle (timers, reminders)."""
        self._announcements.put_nowait(text)
        self._poke.set()

    def summon(self) -> None:
        """Start a conversation as if the wake word had been heard (tray click, hotkey). Call on the loop."""
        self._summoned = True
        self._poke.set()

    def set_wake(self, enabled: bool) -> None:
        """Switch the wake word on or off while running. Call on the loop."""
        if enabled and not self.wake_enabled:
            self.wake.reset()                       # its buffer still holds audio from before it was off
        self.wake_enabled = enabled
        self._poke.set()

    async def run(self, max_conversations: int | None = None) -> None:
        self._set(State.IDLE)
        self.wake.reset()
        recent: deque[np.ndarray] = deque(maxlen=_RECENT_CHUNKS)
        try:
            while max_conversations is None or self.conversations < max_conversations:
                first: WakeHit | None = None
                while not self._announcements.empty():
                    await self._open_mic()           # it listens for "Hey Jarvis" to stop the announcement
                    await self.say(self._announcements.get_nowait(), watch=True)
                    self._back_to_idle()
                    recent.clear()
                if not self.wake_enabled:
                    await self._close_mic()
                    if not self._summoned:
                        self._poke.clear()
                        if self._announcements.empty() and not self._summoned and not self.wake_enabled:
                            await self._poke.wait()
                        continue
                else:
                    await self._open_mic()
                    if not self._summoned and self.spotter is not None:
                        hit = await self.spotter.feed(await self.mic.read())
                        if hit is None and not self._summoned:
                            continue
                        if hit is not None:
                            log.info("wake word (Whisper heard %r)", redact(hit.text))
                            first = hit
                    elif not self._summoned:
                        chunk = await self.mic.read()
                        recent.append(chunk)
                        if not self._summoned:
                            score = self.wake.score(chunk)
                            if score < self.cfg.wake_threshold:
                                if not (self.cfg.wake_confirm and score >= self.cfg.wake_confirm):
                                    continue
                                if not await self._maybe_wake(recent):
                                    continue
                            log.info("wake word (%.2f)", score)
                summoned, self._summoned = self._summoned, False
                if summoned:
                    log.info("summoned")
                    first = None
                    await self._open_mic()
                    self.mic.drain()                 # nothing said before the summon counts
                self.conversations += 1
                recent.clear()
                try:
                    await self.conversation(first)
                finally:
                    self._back_to_idle()
        finally:
            await self._close_mic()

    async def _open_mic(self) -> None:
        if self.mic_factory is not None and self._mic_cm is None:
            cm = self.mic_factory()
            self.mic = await cm.__aenter__()
            self._mic_cm = cm

    async def _close_mic(self) -> None:
        if self.mic_factory is not None and self._mic_cm is not None:
            cm, self._mic_cm = self._mic_cm, None
            await cm.__aexit__(None, None, None)

    async def _maybe_wake(self, recent: deque) -> bool:
        """A score between wake_confirm and wake_threshold: maybe 'Hey Jarvis', maybe 'Hey Travis'.
        Listen a moment longer (the score often keeps rising), then let Whisper decide."""
        for _ in range(_PEAK_CHUNKS):
            chunk = await self.mic.read()
            recent.append(chunk)
            if self.wake.score(chunk) >= self.cfg.wake_threshold:
                return True
        heard = await asyncio.to_thread(self.stt.transcribe, np.concatenate(recent))
        ok = bool(_JARVIS.search(heard.text.lower()))
        log.info("possible wake word; Whisper heard %r -> %s", redact(heard.text), "wake" if ok else "ignore")
        self.wake.reset()
        if not ok:
            recent.clear()
        return ok

    # ------------------------------------------------------------------ steps

    async def conversation(self, first: WakeHit | None = None) -> None:
        if first is None:
            self._cue(LISTEN_TONE)
        pending = first
        follow_up = after_interrupt = retried = False
        while True:
            if pending is None:
                pending = self._take_barge()
            if pending is not None:
                heard, pending = await self._finish(pending), None
            else:
                heard = await self.listen(self.cfg.follow_up if follow_up else self.cfg.listen_timeout)
            if heard is None:                                  # nobody spoke
                return
            if not heard.confident or not heard.text:
                if follow_up:
                    return                                     # probably background noise
                if retried:
                    await self.say("Sorry, I didn't catch that.", watch=False)
                    return
                retried = True
                await self.say("Sorry, say that again?", watch=False)
                continue
            # "Jarvis, open Spotify" -> "open Spotify". A bare "Jarvis" still gets an answer, so you
            # can hear that it is listening.
            text = strip_wake_word(heard.text) or heard.text
            if is_dismissal(text, after_interrupt):
                if normalize(text).startswith("thank"):
                    await self.say("You're welcome.", watch=False)
                else:
                    self._cue(DONE_TONE)
                return
            reply, barged = await self._race(self.handle(text), State.THINKING, text)
            if barged:                                         # "Hey Jarvis" while thinking: cancelled
                self._cue(LISTEN_TONE)
                follow_up, after_interrupt, retried = False, True, False
                continue
            barged = await self.say(reply or "Done.", watch=True)
            if barged:
                self._cue(LISTEN_TONE)
            follow_up, after_interrupt, retried = not barged, barged, False
            if follow_up and self.wake_only():
                return

    async def listen(self, timeout: float) -> Transcript | None:
        self._set(State.LISTENING)
        ep = Endpointer(timeout, self.cfg.end_silence, self.cfg.max_utterance)
        self.vad.reset()
        while ep.state in ("waiting", "speech"):
            chunk = await self.mic.read()
            ep.feed(chunk, self.vad.prob(chunk))
        if ep.state == "timeout":
            return None
        self._set(State.THINKING, "recognising speech")
        return await asyncio.to_thread(self.stt.transcribe, ep.audio())

    async def say(self, text: str, *, watch: bool) -> bool:
        """Speak. With watch=True, 'Hey Jarvis' stops it; returns True if it was interrupted."""
        if not text:
            return False
        audio = await asyncio.to_thread(self.tts.synthesize, text)
        self._spoken = text
        if watch:
            _, barged = await self._race(self.speaker.play(audio, self.tts.rate), State.SPEAKING, text)
        else:
            self._set(State.SPEAKING, text)
            await self.speaker.play(audio, self.tts.rate)
            barged = False
        if self._barge is None:                                # keep the rest of "Jarvis, ..." said over it
            self.mic.drain()                                   # drop JARVIS's own voice from the mic buffer
        return barged

    # ------------------------------------------------------------------ helpers

    async def _race(self, work: Awaitable[Any], state: State, detail: str) -> tuple[Any, bool]:
        """Run `work` while listening for the wake word. Returns (result, interrupted)."""
        self._set(state, detail)
        if not self.wake_enabled:                   # wake word off: no wake model at all (the orb's Stop works)
            return await work, False
        task = asyncio.ensure_future(work)
        watcher = asyncio.ensure_future(self._wait_for_wake())
        try:
            done, _ = await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            task.cancel()
            watcher.cancel()
            raise
        if task in done:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
            return task.result(), False
        log.info("interrupted while %s", state.value)
        self.speaker.stop()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        return None, True

    async def _wait_for_wake(self) -> None:
        self.wake.reset()
        while True:
            async with self.mic_lock:
                chunk = await self.mic.read()
            if self.spotter is not None:
                hit = await self.spotter.feed(chunk)
                if hit is not None and self.state is State.SPEAKING and is_echo(hit.text, self._spoken):
                    log.info("ignored JARVIS's own voice: %r", redact(hit.text))
                    self.wake.reset()
                    continue
                if hit is not None:
                    log.info("interrupted: Whisper heard %r", redact(hit.text))
                    self._barge = hit
                    return
                continue
            if self.wake.score(chunk) >= self.cfg.wake_threshold_busy:
                self.wake.reset()
                return

    def _take_barge(self) -> WakeHit | None:
        """A "Jarvis, ..." said over JARVIS becomes the next request, unless it was just "Jarvis"."""
        hit, self._barge = self._barge, None
        if hit is not None and (not hit.finished or strip_wake_word(hit.text)):
            return hit
        return None

    async def _finish(self, hit: WakeHit) -> Transcript:
        """The sentence that woke JARVIS: record to its end, then transcribe all of it."""
        self._set(State.LISTENING)
        if hit.finished and not strip_wake_word(hit.text):
            return Transcript(hit.text, confident=True)    # just "Jarvis": the check already heard it all
        chunks, quiet = [hit.audio], 0
        n = len(hit.audio) // 1280
        end = max(1, int(self.cfg.end_silence / 0.08))
        cap = int(self.cfg.max_utterance / 0.08)
        self.vad.reset()
        while not hit.finished and quiet < end and n < cap:
            chunk = await self.mic.read()
            chunks.append(chunk)
            n += 1
            quiet = quiet + 1 if self.vad.prob(chunk) < 0.3 else 0
        self._set(State.THINKING, "recognising speech")
        return await asyncio.to_thread(self.stt.transcribe, np.concatenate(chunks))

    def _cue(self, sound) -> None:
        if self.cfg.earcons and self.cue_speaker is not None:
            # keep a reference until it ends: asyncio only holds tasks weakly, and a beep waiting on the
            # audio thread was garbage-collected mid-play ("Task was destroyed but it is pending")
            task = asyncio.ensure_future(self.cue_speaker.play(sound, 22050))
            self._cues.add(task)
            task.add_done_callback(self._cues.discard)

    def _back_to_idle(self) -> None:
        self._barge = None
        self.wake.reset()
        self.mic.drain()
        self._set(State.IDLE)

    def _set(self, state: State, detail: str = "") -> None:
        self.state = state
        self.on_state(state, detail)


class VoiceApprover:
    """Asks for approvals by voice (CONFIRM) or with the on-screen dialog (MANUAL)."""

    def __init__(self, assistant: VoiceAssistant | None = None, gui_timeout: int = 60):
        self.assistant = assistant
        self.gui_timeout = gui_timeout

    async def confirm(self, question: str) -> bool:
        a = self.assistant
        if a is None:
            return False
        async with a.mic_lock:
            try:
                for prompt in (f"{question} Say yes or no.", "Sorry, was that a yes or a no?"):
                    await a.say(prompt, watch=False)
                    heard = await a.listen(6.0)
                    if heard is None:
                        return False
                    answer = yes_or_no(heard.text) if heard.confident else None
                    if answer is not None:
                        return answer
                return False
            finally:
                a._set(State.THINKING, "")

    async def confirm_gui(self, title: str, message: str) -> bool:
        if self.assistant is not None:
            await self.assistant.say("Please confirm that in the window on your screen.", watch=False)
        return await asyncio.to_thread(ask_yes_no, title, message, self.gui_timeout)
