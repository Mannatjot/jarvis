"""The compact panel that opens when you click the orb: the recent conversation, the live status,
Yes/No when JARVIS asks something, a box to type in, and round Mic and Stop buttons.
Esc or × closes it; JARVIS keeps running."""

from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QIcon, QPainter
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from ui import theme
from ui.hud import BODY, DISPLAY, font, paint_card, state_icon, status_text, trim

KEEP = 30
SIZE = QSize(380, 470)
GAP = 8

_STYLE = f"""
QLabel {{ color: {theme.TEXT.name()}; }}
QLabel#wordmark {{ color: {theme.ICE.name()}; }}
QLabel#status {{ color: {theme.ELECTRIC.name()}; }}
QLabel#you {{ color: {theme.DIM.name()}; background: rgba(30,58,85,0.35); border-radius: 8px; padding: 6px 10px; }}
QLabel#jarvis {{ color: {theme.TEXT.name()}; background: rgba(46,197,255,0.08); border: 1px solid rgba(46,197,255,0.18);
                 border-radius: 8px; padding: 6px 10px; }}
QLabel#empty {{ color: {theme.DIM.name()}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 6px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: rgba(46,197,255,0.35); border-radius: 3px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}
QLineEdit {{ background: rgba(7,20,35,0.92); border: 1px solid {theme.LINE.name()}; border-radius: 8px;
             padding: 8px 10px; color: {theme.TEXT.name()}; selection-background-color: {theme.ELECTRIC.name()}; }}
QLineEdit:focus {{ border-color: {theme.ELECTRIC.name()}; }}
QPushButton {{ font-family: "{BODY}"; }}
QPushButton#round {{ background: rgba(46,197,255,0.08); border: 1px solid rgba(46,197,255,0.6); border-radius: 18px; }}
QPushButton#round:hover {{ background: rgba(46,197,255,0.22); }}
QPushButton#stop {{ background: rgba(255,90,74,0.1); border: 1px solid rgba(255,90,74,0.75); border-radius: 18px; }}
QPushButton#stop:hover {{ background: rgba(255,90,74,0.28); }}
QPushButton#close {{ background: transparent; border: none; color: {theme.DIM.name()}; font-size: 15pt; }}
QPushButton#close:hover {{ color: {theme.TEXT.name()}; }}
QPushButton#link {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 3px 8px;
                    color: {theme.DIM.name()}; }}
QPushButton#link:hover {{ color: {theme.ICE.name()}; border-color: {theme.LINE.name()}; }}
QPushButton#yes {{ background: rgba(46,197,255,0.18); border: 1px solid {theme.ELECTRIC.name()}; color: {theme.ICE.name()};
                   border-radius: 6px; padding: 5px 18px; font-weight: 600; }}
QPushButton#no {{ background: rgba(255,255,255,0.04); border: 1px solid {theme.LINE.name()}; color: {theme.TEXT.name()};
                  border-radius: 6px; padding: 5px 18px; font-weight: 600; }}
QPushButton:focus {{ border-color: {theme.ICE.name()}; }}
QProgressBar {{ background: rgba(30,58,85,0.6); border: none; border-radius: 1px; max-height: 3px; }}
QProgressBar::chunk {{ background: {theme.ELECTRIC.name()}; border-radius: 1px; }}
"""


def _round_button(kind: str, tip: str, name: str) -> QPushButton:
    b = QPushButton(objectName=name)
    b.setFixedSize(36, 36)
    b.setIcon(QIcon(state_icon(kind, 18, theme.DANGER if kind == "stop" else theme.ICE)))
    b.setIconSize(QSize(18, 18))
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    b.setCursor(Qt.PointingHandCursor)
    return b


class Panel(QWidget):
    submitted = Signal(str)
    stop_clicked = Signal()
    mic_clicked = Signal()
    dashboard_clicked = Signal()
    answered = Signal(int, bool)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("JARVIS")
        self.setStyleSheet(_STYLE)
        self.setFixedSize(SIZE)
        self._state = "idle"
        self._qid: int | None = None
        self._exchanges: list[tuple[str, str, QWidget]] = []

        # header: the wordmark and ×
        wordmark = QLabel("JARVIS", objectName="wordmark")
        wordmark.setFont(font(DISPLAY, 15, QFont.DemiBold, spacing=7))
        close = QPushButton("×", objectName="close")
        close.setFixedSize(28, 28)
        close.setToolTip("Close (Esc). JARVIS keeps running.")
        close.setAccessibleName("Close the panel")
        close.clicked.connect(self.hide)
        self.dashboard_button = QPushButton("Dashboard", objectName="link")
        self.dashboard_button.setToolTip("See everything JARVIS did")
        self.dashboard_button.clicked.connect(self.dashboard_clicked)
        header = QHBoxLayout()
        header.addWidget(wordmark)
        header.addStretch(1)
        header.addWidget(self.dashboard_button)
        header.addWidget(close)

        # live status
        self.icon = QLabel()
        self.icon.setFixedSize(16, 16)
        self.status_label = QLabel(objectName="status")
        self.status_label.setFont(font(DISPLAY, 10, spacing=0.4))
        status = QHBoxLayout()
        status.setSpacing(8)
        status.addWidget(self.icon)
        status.addWidget(self.status_label, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)                     # it can't know how far along a task is: it just moves
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)

        # the conversation
        self._list = QVBoxLayout()
        self._list.setSpacing(6)
        self._list.addStretch(1)
        self._empty = QLabel("Say “Jarvis”, or type a command below.", objectName="empty", wordWrap=True)
        self._empty.setFont(font(BODY, 9.5))
        self._list.addWidget(self._empty)
        holder = QWidget()
        holder.setLayout(self._list)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(holder)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.verticalScrollBar().rangeChanged.connect(
            lambda lo, hi: self._scroll.verticalScrollBar().setValue(hi))

        # a question
        self.question_label = QLabel(wordWrap=True)
        self.question_label.setFont(font(BODY, 10, QFont.DemiBold))
        self.yes_button = QPushButton("Yes", objectName="yes")
        self.no_button = QPushButton("No", objectName="no")
        self.yes_button.clicked.connect(lambda: self._answer(True))
        self.no_button.clicked.connect(lambda: self._answer(False))
        qrow = QHBoxLayout()
        qrow.addWidget(self.question_label, 1)
        qrow.addWidget(self.no_button)
        qrow.addWidget(self.yes_button)
        self._question = QFrame()
        self._question.setLayout(qrow)
        qrow.setContentsMargins(0, 0, 0, 0)

        # typing, the mic and Stop
        self.input = QLineEdit()
        self.input.setPlaceholderText("Type a command…")
        self.input.setFont(font(BODY, 10))
        self.input.setAccessibleName("Command")
        self.input.returnPressed.connect(self._submit)
        self.mic_button = _round_button("mic", "Talk to JARVIS", "round")
        self.stop_button = _round_button("stop", "Stop what JARVIS is doing", "stop")
        self.mic_button.clicked.connect(self.mic_clicked)
        self.stop_button.clicked.connect(self.stop_clicked)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.input, 1)
        bottom.addWidget(self.mic_button)
        bottom.addWidget(self.stop_button)

        box = QVBoxLayout(self)
        box.setContentsMargins(20, 12, 16, 18)
        box.setSpacing(8)
        box.addLayout(header)
        box.addLayout(status)
        box.addWidget(self.progress)
        box.addWidget(self._scroll, 1)
        box.addWidget(self._question)
        box.addLayout(bottom)
        self.set_status("idle", "")
        self._question.hide()

    # ---------------------------------------------------------------- content

    def set_status(self, state: str, detail: str) -> None:
        self._state = state
        self.icon.setPixmap(state_icon(state, 16))
        self.status_label.setText(status_text(state, detail))
        self.progress.setVisible(state in ("thinking", "executing"))
        self.update()

    def add_exchange(self, heard: str, reply: str) -> None:
        self._empty.hide()
        card = QWidget()
        col = QVBoxLayout(card)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        if heard:
            you = QLabel(trim(heard, 400), objectName="you", wordWrap=True)
            you.setFont(font(BODY, 9.5))
            # right-aligned but able to wrap: a stretch on the left and a width limit, so the label gets
            # a real width (a wrapping label aligned with Qt.AlignRight gets none and is clipped)
            limit = int(SIZE.width() * 0.72)
            you.setMaximumWidth(limit)
            you.setMinimumWidth(min(limit, you.fontMetrics().horizontalAdvance(you.text()) + 26))   # 26: padding
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch(1)
            row.addWidget(you)
            col.addLayout(row)
        if reply:
            jarvis = QLabel(trim(reply, 1200), objectName="jarvis", wordWrap=True)
            jarvis.setFont(font(BODY, 10))
            jarvis.setTextInteractionFlags(Qt.TextSelectableByMouse)
            col.addWidget(jarvis)
        self._list.addWidget(card)
        self._exchanges.append((heard, reply, card))
        while len(self._exchanges) > KEEP:
            _, _, old = self._exchanges.pop(0)
            self._list.removeWidget(old)
            old.deleteLater()

    def exchange_count(self) -> int:
        return len(self._exchanges)

    def last_exchange(self) -> tuple[str, str] | None:
        return self._exchanges[-1][:2] if self._exchanges else None

    def show_question(self, question: str, qid: int) -> None:
        self._qid = qid
        self.question_label.setText(trim(question, 200))
        self._question.show()

    def clear_question(self, qid: int) -> None:
        if self._qid == qid:
            self._qid = None
            self._question.hide()

    def _answer(self, yes: bool) -> None:
        if self._qid is not None:
            qid, self._qid = self._qid, None
            self._question.hide()
            self.answered.emit(qid, yes)

    def _submit(self) -> None:
        text = self.input.text().strip()
        if text:
            self.input.clear()
            self.submitted.emit(text)

    # ---------------------------------------------------------------- placing, closing, drawing

    def open_near(self, orb_rect: QRect, screen_rect: QRect) -> None:
        """Beside the orb (left of it if there's room, else right), bottoms aligned, always on screen."""
        w, h = self.width(), self.height()
        x = orb_rect.left() - w - GAP
        if x < screen_rect.left():
            x = orb_rect.right() + 1 + GAP
        y = orb_rect.bottom() + 1 - h
        x = max(screen_rect.left(), min(x, screen_rect.right() + 1 - w))
        y = max(screen_rect.top(), min(y, screen_rect.bottom() + 1 - h))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        paint_card(p, QRectF(self.rect()), theme.DANGER if self._state == "error" else theme.ELECTRIC, cut=16, opacity=0.96)
        p.end()
