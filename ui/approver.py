"""Yes/No questions with the orb on screen.

CONFIRM (spoken or clicked):
  - a typed request: Yes/No buttons only; no click within `timeout` counts as No
  - a spoken request: JARVIS asks aloud and shows the buttons; the first answer wins
MANUAL: the existing system dialog (security/gui_confirm.py), unchanged.
Pending questions answer No when JARVIS stops or quits.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging

from security.gui_confirm import ask_yes_no

log = logging.getLogger(__name__)

_TYPED = contextvars.ContextVar("jarvis_typed_request", default=False)


@contextlib.contextmanager
def typed_request():
    """Marks the request run inside this block (and the tasks it starts) as typed, not spoken."""
    token = _TYPED.set(True)
    try:
        yield
    finally:
        _TYPED.reset(token)


class UiApprover:
    def __init__(self, bridge, timeout: float = 60.0, gui_timeout: int = 60):
        self.bridge = bridge
        self.timeout = timeout
        self.gui_timeout = gui_timeout
        self.voice = None                    # a VoiceApprover once the voice loop is running
        self._pending: dict[int, asyncio.Future] = {}
        self._next = 1

    @property
    def typed(self) -> bool:
        return _TYPED.get()

    async def confirm(self, question: str) -> bool:
        qid, self._next = self._next, self._next + 1
        fut = asyncio.get_running_loop().create_future()
        self._pending[qid] = fut
        self.bridge.ask.emit(question, qid)
        spoken = None
        try:
            if self.typed or self.voice is None or getattr(self.voice, "assistant", None) is None:
                try:
                    return await asyncio.wait_for(asyncio.shield(fut), self.timeout)
                except asyncio.TimeoutError:
                    return False
            spoken = asyncio.ensure_future(self.voice.confirm(question))
            done, _ = await asyncio.wait({fut, spoken}, timeout=self.timeout, return_when=asyncio.FIRST_COMPLETED)
            if fut in done:
                return bool(fut.result())
            if spoken in done:
                return bool(spoken.result())
            return False
        finally:
            if spoken is not None and not spoken.done():
                spoken.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await spoken
            self._pending.pop(qid, None)
            self.bridge.asked_done.emit(qid)

    def answer(self, qid: int, yes: bool) -> None:
        fut = self._pending.get(qid)
        if fut is not None and not fut.done():
            fut.set_result(bool(yes))

    def cancel_all(self) -> None:
        """Every open question answers No (Stop, Quit)."""
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_result(False)

    async def confirm_gui(self, title: str, message: str) -> bool:
        if self.voice is not None:
            return await self.voice.confirm_gui(title, message)
        return await asyncio.to_thread(ask_yes_no, title, message, self.gui_timeout)
