"""The bubble above the orb: a status line with its icon, what you said, JARVIS's answer, and Yes/No
buttons when JARVIS asks something. It never takes the keyboard focus."""

from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, Qt, Signal
from PySide6.QtGui import QFont, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ui import theme
from ui.hud import BODY, DISPLAY, font, paint_card, state_icon, status_text, trim

GAP = 6
WIDTH = 300

_STYLE = f"""
QLabel#status {{ color: {theme.ELECTRIC.name()}; }}
QLabel#heard {{ color: {theme.DIM.name()}; }}
QLabel#reply, QLabel#question {{ color: {theme.TEXT.name()}; }}
QPushButton {{ border-radius: 6px; padding: 4px 16px; font-family: "{BODY}"; font-size: 9.5pt; font-weight: 600; }}
QPushButton#yes {{ background: rgba(46,197,255,0.18); border: 1px solid {theme.ELECTRIC.name()}; color: {theme.ICE.name()}; }}
QPushButton#yes:hover {{ background: rgba(46,197,255,0.32); }}
QPushButton#no {{ background: rgba(255,255,255,0.04); border: 1px solid {theme.LINE.name()}; color: {theme.TEXT.name()}; }}
QPushButton#no:hover {{ border-color: {theme.DIM.name()}; }}
QPushButton:focus {{ border-color: {theme.ICE.name()}; }}
"""


class Bubble(QWidget):
    answered = Signal(int, bool)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet(_STYLE)
        self.setFixedWidth(WIDTH)
        self._state = "idle"
        self._qid: int | None = None

        self.icon = QLabel()
        self.icon.setFixedSize(16, 16)
        self.status_label = QLabel(objectName="status")
        self.status_label.setFont(font(DISPLAY, 10, spacing=0.4))
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.icon)
        top.addWidget(self.status_label, 1)

        self.heard_label = QLabel(objectName="heard", wordWrap=True)
        self.heard_label.setFont(font(BODY, 9.5))
        self.reply_label = QLabel(objectName="reply", wordWrap=True)
        self.reply_label.setFont(font(BODY, 10.5))
        self.question_label = QLabel(objectName="question", wordWrap=True)
        self.question_label.setFont(font(BODY, 10, QFont.DemiBold))
        self.yes_button = QPushButton("Yes", objectName="yes")
        self.no_button = QPushButton("No", objectName="no")
        for b in (self.yes_button, self.no_button):
            b.setCursor(Qt.PointingHandCursor)
        self.yes_button.clicked.connect(lambda: self._answer(True))
        self.no_button.clicked.connect(lambda: self._answer(False))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.no_button)
        buttons.addWidget(self.yes_button)
        self._buttons = QWidget()
        self._buttons.setLayout(buttons)
        buttons.setContentsMargins(0, 2, 0, 0)

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 10, 14, 12)
        box.setSpacing(5)
        box.addLayout(top)
        for w in (self.heard_label, self.reply_label, self.question_label, self._buttons):
            box.addWidget(w)
        self.show_status("idle")
        self.show_text()
        self._hide_question()

    # ---------------------------------------------------------------- content

    def show_status(self, state: str, detail: str = "") -> None:
        self._state = state
        self.icon.setPixmap(state_icon(state, 16))
        self.status_label.setText(status_text(state, detail))
        self.update()
        self.adjustSize()

    def show_task(self, label: str) -> None:
        self.show_status("executing", label)

    def show_text(self, heard: str = "", reply: str = "") -> None:
        for label, text in ((self.heard_label, heard), (self.reply_label, reply)):
            label.setText(trim(text))
            label.setHidden(not text)
        self.adjustSize()

    def show_question(self, question: str, qid: int) -> None:
        self._qid = qid
        self.question_label.setText(trim(question, 200))
        self.question_label.show()
        self._buttons.show()
        self.adjustSize()

    def clear_question(self, qid: int) -> None:
        if self._qid == qid:
            self._hide_question()

    def _hide_question(self) -> None:
        self._qid = None
        self.question_label.hide()
        self._buttons.hide()
        self.adjustSize()

    def _answer(self, yes: bool) -> None:
        if self._qid is not None:
            qid = self._qid
            self._hide_question()
            self.answered.emit(qid, yes)

    @property
    def asking(self) -> bool:
        return self._qid is not None

    # ---------------------------------------------------------------- placing and drawing

    def place_beside(self, orb_rect: QRect, screen_rect: QRect) -> None:
        """Centred above the orb, or below it when the orb is near the top of the screen; always on screen."""
        self.adjustSize()
        w, h = self.width(), self.height()
        x = orb_rect.center().x() - w // 2
        y = orb_rect.top() - h - GAP
        if y < screen_rect.top():
            y = orb_rect.bottom() + 1 + GAP
        x = max(screen_rect.left(), min(x, screen_rect.right() + 1 - w))
        y = max(screen_rect.top(), min(y, screen_rect.bottom() + 1 - h))
        self.move(x, y)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        paint_card(p, QRectF(self.rect()), theme.DANGER if self._state == "error" else theme.ELECTRIC, cut=10)
        p.end()
