"""Signals from JARVIS's backend thread to the orb, bubble, panel and tray (Qt queues them to the UI thread)."""

from PySide6.QtCore import QObject, Signal


class Bridge(QObject):
    state = Signal(str, str)        # idle / listening / thinking / speaking / executing / error, and a detail
    heard = Signal(str)             # what the user said or typed
    reply = Signal(str)             # JARVIS's answer
    notice = Signal(str)            # a timer, an n8n notification, a problem worth saying
    level = Signal(float)           # how loud JARVIS is speaking, 0..1
    ask = Signal(str, int)          # a yes/no question and its id
    asked_done = Signal(int)        # that question is answered (or gone)
    mic_status = Signal(bool, str)  # the microphone works, or what's wrong with it
