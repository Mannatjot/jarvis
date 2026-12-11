"""The JARVIS dashboard: a window to check what JARVIS did.

Activity, its first screen, shows one card per request for one day: what you said, the answer, and
every action with its outcome and who chose it. It only shows things: nothing here can run, undo or
delete anything. It reads only while it is on screen.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from ui import theme
from ui.activity import Action, Entry
from ui.hud import BODY, DISPLAY, font, paint_card, state_icon, trim
from ui.theme import alpha
from ui.ui_state import load_rect, save_rect

DEFAULT_SIZE = QSize(920, 620)
MIN_SIZE = QSize(720, 480)
REFRESH_MS = 3000
ANSWER_CHARS = 300           # about three lines of a card; the rest on click
SUMMARY_CHARS = 90           # one action's line (typed text can be 500 characters); the rest on click

# outcome -> (mark, colour, words after the summary)
OUTCOMES: dict[str, tuple[str, QColor, str]] = {
    "done": ("check", theme.ELECTRIC, ""),
    "confirmed": ("check", theme.GOLD, "after you said yes"),
    "clicked": ("check", theme.GOLD, "after your click"),
    "declined": ("cross", theme.GOLD, "you said no"),
    "click-refused": ("cross", theme.GOLD, "you refused the click"),
    "failed": ("cross", theme.EMBER, "failed"),
    "stopped": ("cross", theme.EMBER, "stopped"),
    "blocked": ("cross", theme.DANGER, "blocked by the safety rules"),
    "rejected": ("cross", theme.DANGER, "rejected"),
}

_STYLE = f"""
Dashboard {{ background: {theme.NAVY.name()}; }}
QLabel {{ color: {theme.TEXT.name()}; font-family: "{BODY}"; }}
QLabel#wordmark {{ color: {theme.ICE.name()}; }}
QLabel#date {{ color: {theme.ICE.name()}; }}
QLabel#dim, QLabel#empty, QLabel#time {{ color: {theme.DIM.name()}; }}
QLabel#answer {{ color: {theme.DIM.name()}; }}
QLabel#ai {{ color: {theme.GOLD.name()}; }}
QLabel#detail {{ color: {theme.DIM.name()}; padding-left: 26px; }}
QWidget#rail {{ background: {theme.PANEL.name()}; border-right: 1px solid {theme.LINE.name()}; }}
QPushButton {{ font-family: "{BODY}"; color: {theme.TEXT.name()}; background: rgba(46,197,255,0.06);
              border: 1px solid {theme.LINE.name()}; border-radius: 6px; padding: 5px 12px; }}
QPushButton:hover {{ background: rgba(46,197,255,0.18); }}
QPushButton:disabled {{ color: {theme.LINE.name()}; background: transparent; }}
QPushButton:focus, QCheckBox:focus {{ border-color: {theme.ICE.name()}; }}
QPushButton#section {{ text-align: left; padding: 8px 14px; border: none; border-left: 2px solid transparent;
                       border-radius: 0; background: transparent; color: {theme.DIM.name()}; }}
QPushButton#section:checked {{ color: {theme.ICE.name()}; border-left-color: {theme.GOLD.name()};
                               background: rgba(46,197,255,0.08); }}
QCheckBox {{ color: {theme.TEXT.name()}; font-family: "{BODY}"; spacing: 8px; border: 1px solid transparent;
             border-radius: 6px; padding: 4px 6px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {theme.ELECTRIC.name()}; border-radius: 3px; }}
QCheckBox::indicator:checked {{ background: {theme.ELECTRIC.name()}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: rgba(46,197,255,0.35); border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}
"""


def glyph(kind: str, size: int = 16, color: QColor = theme.ELECTRIC) -> QPixmap:
    """Marks drawn in code: check, cross, keyboard, bell, settings; anything else comes from hud.state_icon."""
    if kind not in ("check", "cross", "keyboard", "bell", "settings", "shield", "memory"):
        return state_icon(kind, size, color)
    dpr = 2.0
    pix = QPixmap(int(size * dpr), int(size * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    s = float(size)
    p.setPen(QPen(color, max(1.5, s * 0.12), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if kind == "check":
        path = QPainterPath(QPointF(s * 0.2, s * 0.52))
        path.lineTo(s * 0.42, s * 0.74)
        path.lineTo(s * 0.82, s * 0.28)
        p.drawPath(path)
    elif kind == "cross":
        p.drawLine(QPointF(s * 0.26, s * 0.26), QPointF(s * 0.74, s * 0.74))
        p.drawLine(QPointF(s * 0.74, s * 0.26), QPointF(s * 0.26, s * 0.74))
    elif kind == "keyboard":
        p.setPen(QPen(color, max(1.2, s * 0.08)))
        p.drawRoundedRect(QRectF(s * 0.1, s * 0.28, s * 0.8, s * 0.48), s * 0.08, s * 0.08)
        for row, y in enumerate((0.42, 0.56)):
            for i in range(4 - row):
                p.drawPoint(QPointF(s * (0.26 + i * 0.16 + row * 0.08), s * y))
        p.drawLine(QPointF(s * 0.32, s * 0.67), QPointF(s * 0.68, s * 0.67))
    elif kind == "memory":                                    # a small stack of cards
        p.setPen(QPen(color, max(1.2, s * 0.08), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawRoundedRect(QRectF(s * 0.18, s * 0.3, s * 0.64, s * 0.5), s * 0.06, s * 0.06)
        p.drawLine(QPointF(s * 0.26, s * 0.2), QPointF(s * 0.74, s * 0.2))
        p.drawLine(QPointF(s * 0.32, s * 0.48), QPointF(s * 0.68, s * 0.48))
        p.drawLine(QPointF(s * 0.32, s * 0.62), QPointF(s * 0.58, s * 0.62))
    elif kind == "shield":
        p.setPen(QPen(color, max(1.3, s * 0.09), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(s * 0.5, s * 0.1))
        path.lineTo(s * 0.84, s * 0.24)
        path.cubicTo(s * 0.84, s * 0.58, s * 0.7, s * 0.78, s * 0.5, s * 0.9)
        path.cubicTo(s * 0.3, s * 0.78, s * 0.16, s * 0.58, s * 0.16, s * 0.24)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "settings":                                  # a gear
        import math
        p.setPen(QPen(color, max(1.4, s * 0.1), Qt.SolidLine, Qt.RoundCap))
        c = QPointF(s / 2, s / 2)
        p.drawEllipse(c, s * 0.2, s * 0.2)
        for i in range(8):
            a = i * math.tau / 8
            p.drawLine(QPointF(c.x() + s * 0.3 * math.cos(a), c.y() + s * 0.3 * math.sin(a)),
                       QPointF(c.x() + s * 0.42 * math.cos(a), c.y() + s * 0.42 * math.sin(a)))
    else:                                                     # bell
        p.setPen(QPen(color, max(1.2, s * 0.09), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(s * 0.22, s * 0.72))
        path.lineTo(s * 0.3, s * 0.6)
        path.lineTo(s * 0.3, s * 0.42)
        path.cubicTo(s * 0.3, s * 0.15, s * 0.7, s * 0.15, s * 0.7, s * 0.42)
        path.lineTo(s * 0.7, s * 0.6)
        path.lineTo(s * 0.78, s * 0.72)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.44, s * 0.84), QPointF(s * 0.56, s * 0.84))
    p.end()
    return pix


def _label(text: str = "", name: str = "", size: float = 10.0, wrap: bool = False,
           weight: QFont.Weight = QFont.Normal) -> QLabel:
    l = QLabel(text, objectName=name)
    l.setFont(font(BODY, size, weight))
    l.setTextFormat(Qt.PlainText)
    if wrap:
        l.setWordWrap(True)
    return l


def _icon(pix: QPixmap, size: int = 16) -> QLabel:
    l = QLabel()
    l.setPixmap(pix)
    l.setFixedSize(size, size)
    return l


class EntryCard(QFrame):
    """One request (or notification) and the actions it caused. Click, Enter or Space shows details."""

    def __init__(self, entry: Entry | None, working: str | None = None):
        super().__init__()
        self.entry = entry
        self.expanded = False
        self._details: list[QLabel] = []
        self._summaries: list[tuple[QLabel, str]] = []
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 14, 18, 14)
        box.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(10)
        if entry is None:                                          # the request running now
            self._accent = theme.GOLD
            top.addWidget(_icon(state_icon("executing", 16, theme.GOLD)))
            title = _label("Working on it…", "ai", 10.5, weight=QFont.DemiBold)
            top.addWidget(title)
            said = _label(working or "", "", 10.5, wrap=True)
            top.addWidget(said, 1)
            box.addLayout(top)
            self.answer_label = _label("", "answer")
            self.answer_label.hide()
            self.setAccessibleName(f"Working on it: {working or ''}")
            return

        self._accent = {"notification": theme.GOLD, "orphan": theme.DIM}.get(entry.kind, theme.ELECTRIC)
        top.addWidget(_label(entry.at.strftime("%H:%M"), "time", 10))
        mark = {"voice": "mic", "typed": "keyboard", "n8n": "bell"}.get(entry.channel)
        if mark:
            ic = _icon(glyph(mark, 16, theme.GOLD if mark == "bell" else theme.ELECTRIC))
            ic.setToolTip({"mic": "You said it", "keyboard": "You typed it", "bell": "An alert from n8n"}[mark])
            top.addWidget(ic)
        said = _label(entry.said, "dim" if entry.kind == "orphan" else "", 10.5, wrap=True,
                      weight=QFont.Normal if entry.kind == "orphan" else QFont.DemiBold)
        top.addWidget(said, 1)
        box.addLayout(top)

        self.answer_label = _label("", "answer", 10, wrap=True)
        box.addWidget(self.answer_label)
        self.answer_label.setVisible(bool(entry.answer.strip()))

        for a in entry.actions:
            box.addLayout(self._row(a))
            if a.detail.strip():
                d = _label(a.detail.strip(), "detail", 9.5, wrap=True)
                d.hide()
                self._details.append(d)
                box.addWidget(d)
        self._show_answer()
        self.setAccessibleName(f"{entry.at:%H:%M} {entry.said}")
        if self._details or len(entry.answer) > ANSWER_CHARS or any(len(s) > SUMMARY_CHARS for _, s in self._summaries):
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Click for details")

    def _row(self, a: Action) -> QHBoxLayout:
        mark, colour, words = OUTCOMES.get(a.outcome, OUTCOMES["done"])
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addSpacing(4)
        row.addWidget(_icon(glyph(mark, 16, colour)))
        summary = _label(trim(a.summary, SUMMARY_CHARS), "", 10)
        self._summaries.append((summary, a.summary))
        row.addWidget(summary, 0)
        if words:
            w = _label(words, "", 9.5)
            w.setStyleSheet(f"color: {colour.name()};")
            row.addWidget(w)
        row.addStretch(1)
        if a.chosen_by == "the AI":
            row.addWidget(_label("chosen by the AI", "ai", 9.5))
        elif a.chosen_by == "your question":
            row.addWidget(_label("from your question", "dim", 9.5))
        elif a.chosen_by not in ("you", ""):
            row.addWidget(_label(f"from {a.chosen_by}", "dim", 9.5))
        return row

    def _show_answer(self) -> None:
        if self.entry is None:
            return
        text = self.entry.answer.strip()
        self.answer_label.setText(text if self.expanded else trim(text, ANSWER_CHARS))

    def toggle(self) -> None:
        self.expanded = not self.expanded
        for d in self._details:
            d.setVisible(self.expanded)
        for label, full in self._summaries:
            label.setWordWrap(self.expanded)
            label.setText(full if self.expanded else trim(full, SUMMARY_CHARS))
        self._show_answer()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.toggle()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.toggle()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        paint_card(p, QRectF(self.rect()), self._accent, cut=10.0)
        if self.hasFocus():
            p.setPen(QPen(theme.ICE, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(self.rect()).adjusted(2, 2, -2, -2))
        p.end()


class Dashboard(QWidget):
    def __init__(self, reader, state_file: Path, today: Callable[[], date] = date.today):
        super().__init__()
        self.reader = reader
        self.state_file = Path(state_file)
        self.today = today
        self.day = today()
        self._follow_today = True
        self._working: str | None = None
        self._stale = False                  # something changed while hidden: rebuild when shown
        self._entries: list[Entry] = []
        self.cards: list[EntryCard] = []
        self.setObjectName("Dashboard")
        self.setWindowTitle("JARVIS")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(_STYLE)
        self.setMinimumSize(MIN_SIZE)
        self.resize(DEFAULT_SIZE)
        from ui.app import app_icon               # the tray's hexagon
        self.setWindowIcon(app_icon())

        # the rail: wordmark and sections (more sections join Activity later)
        rail = QWidget(objectName="rail")
        rail.setAttribute(Qt.WA_StyledBackground)
        rail.setFixedWidth(180)
        rbox = QVBoxLayout(rail)
        rbox.setContentsMargins(0, 22, 0, 16)
        rbox.setSpacing(4)
        wordmark = QLabel("JARVIS", objectName="wordmark")
        wordmark.setFont(font(DISPLAY, 15, QFont.DemiBold, spacing=7))
        wordmark.setContentsMargins(18, 0, 0, 18)
        rbox.addWidget(wordmark)
        self._rail = rbox
        self._sections: dict[str, tuple[QPushButton, QWidget]] = {}
        self._section_group = QButtonGroup(self)
        self._section_group.setExclusive(True)
        self.section = "Activity"
        rbox.addStretch(1)

        # the header: which day, ‹ › Today, Problems only
        self.date_label = QLabel(objectName="date")
        self.date_label.setFont(font(DISPLAY, 16, QFont.DemiBold, spacing=0.5))
        self.prev_button = QPushButton("‹")
        self.prev_button.setToolTip("The day before (←)")
        self.prev_button.setAccessibleName("Previous day")
        self.next_button = QPushButton("›")
        self.next_button.setToolTip("The day after (→)")
        self.next_button.setAccessibleName("Next day")
        self.today_button = QPushButton("Today")
        self.today_button.setToolTip("Back to today (Home)")
        for b in (self.prev_button, self.next_button):
            b.setFont(font(BODY, 13))
            b.setFixedWidth(40)
        self.problems = QCheckBox("Problems only")
        self.problems.setToolTip("Only what failed, was blocked, was rejected or was stopped")
        self.prev_button.clicked.connect(lambda: self.show_day(self.day - timedelta(days=1)))
        self.next_button.clicked.connect(lambda: self.show_day(self.day + timedelta(days=1)))
        self.today_button.clicked.connect(lambda: self.show_day(self.today()))
        self.problems.toggled.connect(lambda _: self.refresh(force=True))
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.date_label, 1)
        head.addWidget(self.prev_button)
        head.addWidget(self.next_button)
        head.addWidget(self.today_button)
        head.addSpacing(12)
        head.addWidget(self.problems)

        # the list
        self.empty_label = _label("", "empty", 11)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self._list = QWidget()
        self._list_box = QVBoxLayout(self._list)
        self._list_box.setContentsMargins(0, 4, 10, 12)
        self._list_box.setSpacing(10)
        self._list_box.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self._list)
        scroll.setFocusPolicy(Qt.NoFocus)

        self.activity_page = QWidget()
        main = QVBoxLayout(self.activity_page)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(14)
        main.addLayout(head)
        main.addWidget(self.empty_label)
        main.addWidget(scroll, 1)
        self.stack = QStackedWidget()
        holder = QVBoxLayout()
        holder.setContentsMargins(28, 22, 18, 8)
        holder.addWidget(self.stack)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(rail)
        outer.addLayout(holder, 1)
        self.activity_button = self.add_section("Activity", self.activity_page, glyph("check", 16, theme.ELECTRIC))

        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.refresh)
        rect = load_rect(self.state_file, "dashboard")
        if rect is not None:
            self.resize(rect.size().expandedTo(MIN_SIZE))
            self.move(rect.topLeft())

    # ---------------------------------------------------------------- sections

    def add_section(self, name: str, page: QWidget, icon: QPixmap) -> QPushButton:
        """A section in the rail (Activity, Settings, ...) and its page."""
        b = QPushButton(name, objectName="section", checkable=True)
        b.setFont(font(DISPLAY, 11))
        b.setIcon(QIcon(icon))
        b.clicked.connect(lambda: self.show_section(name))
        self._section_group.addButton(b)
        self._rail.insertWidget(self._rail.count() - 1, b)        # above the stretch
        self.stack.addWidget(page)
        self._sections[name] = (b, page)
        if len(self._sections) == 1:
            b.setChecked(True)
        return b

    def show_section(self, name: str) -> None:
        button, page = self._sections[name]
        button.setChecked(True)
        self.stack.setCurrentWidget(page)
        self.section = name
        reload = getattr(page, "reload", None)
        if callable(reload) and page is not self.activity_page:
            reload()                                   # show what the files say now

    # ---------------------------------------------------------------- what is shown

    def show_day(self, d: date) -> None:
        self.day = min(d, self.today())
        self._follow_today = self.day == self.today()
        self.refresh(force=True)

    def refresh(self, force: bool = False) -> None:
        if self._follow_today and self.day != self.today():          # midnight passed while open
            self.day, force = self.today(), True
        changed = self.reader.changed()
        if not (force or changed):
            return
        self._entries = self.reader.day(self.day, problems_only=self.problems.isChecked())
        self._rebuild()

    def set_working(self, text: str | None) -> None:
        if text == self._working:
            return
        self._working = text
        if self.isVisible():
            self._rebuild()
        else:
            self._stale = True

    def _rebuild(self) -> None:
        today = self.today()
        name = f"{self.day:%A} {self.day.day} {self.day:%B}"
        self.date_label.setText(f"Today, {name}" if self.day == today else name)
        self.next_button.setEnabled(self.day < today)
        self.today_button.setEnabled(self.day != today)
        self._stale = False
        key = lambda e: (e.at, e.kind, e.said)              # the reader makes new objects on every read
        expanded = {key(c.entry) for c in self.cards if c.expanded and c.entry is not None}
        for c in self.cards:
            self._list_box.removeWidget(c)
            c.hide()                     # at once: deleteLater only runs on the next pass of the event loop
            c.setParent(None)
            c.deleteLater()
        self.cards = []
        if self._working is not None and self.day == today:
            self.cards.append(EntryCard(None, self._working))
        for e in self._entries:
            card = EntryCard(e)
            if key(e) in expanded:
                card.toggle()
            self.cards.append(card)
        for i, c in enumerate(self.cards):
            self._list_box.insertWidget(i, c)
        self.empty_label.setText("No problems on this day." if self.problems.isChecked() else "Nothing on this day.")
        self.empty_label.setVisible(not self.cards)

    # ---------------------------------------------------------------- window

    def keyPressEvent(self, event) -> None:
        k = event.key()
        if k == Qt.Key_Escape:
            self.hide()
        elif self.section != "Activity":
            super().keyPressEvent(event)
        elif k == Qt.Key_Left:
            self.show_day(self.day - timedelta(days=1))
        elif k == Qt.Key_Right:
            self.show_day(self.day + timedelta(days=1))
        elif k == Qt.Key_Home:
            self.show_day(self.today())
        else:
            super().keyPressEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.timer.start()
        if self._stale:
            self._rebuild()

    def hideEvent(self, event) -> None:
        self.timer.stop()
        save_rect(self.state_file, "dashboard", QRect(self.pos(), self.size()))
        super().hideEvent(event)
