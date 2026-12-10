"""The floating JARVIS orb.

A small frameless, see-through, always-on-top window, drawn with QPainter on the CPU (no OpenGL,
so the GPU stays free for Qwen and the user's own ML work). It repaints 30 times a second while
active, 12 while idle, and not at all while hidden.

States: idle (slow breathing glow), listening (cyan rings and a mic), thinking (orbiting particles),
speaking (bars and glow following the voice level), executing (a gold arc sweeping round) and
error (an orange-red flash for 2 seconds, then back to what it was doing).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QWidget

from ui import theme
from ui.theme import alpha
from ui.ui_state import default_position, load_position, save_position

STATES = ("idle", "listening", "thinking", "speaking", "executing", "error")
ERROR_SECONDS = 2.0
APPEAR_SECONDS = 0.2
DRAG_PIXELS = 5
ACTIVE_FPS = 30           # 24 measured no cheaper: most of the cost is the window update itself


class Orb(QWidget):
    clicked = Signal()
    moved = Signal(QPoint)
    hovered = Signal(bool)

    def __init__(self, size: int = 96, state_file: Path | None = None,
                 clock: Callable[[], float] = time.monotonic):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setWindowTitle("JARVIS")
        self.orb_size = size
        side = int(size * 1.5)                      # room for the glow and the rings
        self.setFixedSize(side, side)
        self.state_file = state_file
        self._clock = clock
        self._state = "idle"
        self._before_error = "idle"
        self._error_at = -1e9
        self._appear_at = -1e9
        self.detail = ""
        self._level_target = 0.0
        self._level = 0.0
        self._press: QPoint | None = None           # global position where the button went down
        self._press_pos = QPoint()
        self._dragging = False
        self._fade: QPropertyAnimation | None = None
        self._sprites: dict[tuple[str, str], QPixmap] = {}
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    # ---------------------------------------------------------------- state

    @property
    def state(self) -> str:
        if self._state == "error" and self._clock() - self._error_at >= ERROR_SECONDS:
            self._state = self._before_error
            self._retime()
        return self._state

    def set_state(self, name: str, detail: str = "") -> None:
        if name not in STATES:
            raise ValueError(f"unknown orb state {name!r}")
        current = self.state
        if name == "error":
            if current != "error":
                self._before_error = current
            self._error_at = self._clock()
        self._state = name
        self.detail = detail
        self._retime()
        self.update()

    def set_level(self, x: float) -> None:
        """The speech level, 0..1, while speaking. Smoothed when drawn."""
        self._level_target = max(0.0, min(1.0, float(x)))

    def fps(self) -> int:
        if not self.isVisible():
            return 0
        return 12 if self.state == "idle" else ACTIVE_FPS

    def _retime(self) -> None:
        fps = self.fps()
        if fps == 0:
            self._timer.stop()
        else:
            self._timer.setInterval(int(1000 / fps))
            if not self._timer.isActive():
                self._timer.start()

    def _tick(self) -> None:
        self._level += (self._level_target - self._level) * 0.35
        _ = self.state                              # lets an error flash end on time
        self.update()

    # ---------------------------------------------------------------- showing and hiding

    def place(self, work_area: QRect) -> None:
        """Where it was left, or the bottom-right corner if that is now off screen (or never saved)."""
        saved = load_position(self.state_file) if self.state_file else None
        if saved is None or not work_area.contains(QRect(saved, self.size()).center()):
            saved = default_position(work_area, self.size())
        self.move(saved)

    def appear(self) -> None:
        if self.isVisible() and (self._fade is None or self._fade.endValue() == 1.0):
            return
        self._appear_at = self._clock()
        self._animate_opacity(1.0)
        self.show()

    def disappear(self) -> None:
        if self.isVisible():
            self._animate_opacity(0.0, then=self.hide)

    def _animate_opacity(self, to: float, then: Callable[[], None] | None = None) -> None:
        if self._fade is not None:
            self._fade.stop()
        fade = QPropertyAnimation(self, b"windowOpacity", self)
        fade.setDuration(int(APPEAR_SECONDS * 1000))
        fade.setStartValue(self.windowOpacity() if self.isVisible() else 0.0)
        fade.setEndValue(to)
        fade.setEasingCurve(QEasingCurve.OutCubic)
        if then is not None:
            fade.finished.connect(then)
        self._fade = fade
        fade.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._retime()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._timer.stop()

    # ---------------------------------------------------------------- mouse: click opens the panel, drag moves it

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._press_pos = self.pos()
            self._dragging = False

    def mouseMoveEvent(self, event) -> None:
        if self._press is None:
            return
        delta = event.globalPosition().toPoint() - self._press
        if self._dragging or delta.manhattanLength() > DRAG_PIXELS:
            self._dragging = True
            self.move(self._press_pos + delta)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.LeftButton or self._press is None:
            return
        delta = event.globalPosition().toPoint() - self._press
        if not self._dragging and delta.manhattanLength() > DRAG_PIXELS:
            self._dragging = True                   # moved without move events (fast flick)
            self.move(self._press_pos + delta)
        self._press = None
        if self._dragging:
            self._dragging = False
            if self.state_file:
                save_position(self.state_file, self.pos())
            self.moved.emit(self.pos())
        else:
            self.clicked.emit()

    def enterEvent(self, event) -> None:
        self.hovered.emit(True)

    def leaveEvent(self, event) -> None:
        self.hovered.emit(False)

    # ---------------------------------------------------------------- drawing

    def paintEvent(self, event) -> None:
        now = self._clock()
        state = self.state
        grow = min(1.0, (now - self._appear_at) / APPEAR_SECONDS) if now - self._appear_at < APPEAR_SECONDS else 1.0
        scale = 0.8 + 0.2 * (1 - (1 - grow) ** 3)
        level = self._level if state == "speaking" else 0.0
        c = QPointF(self.width() / 2, self.height() / 2)
        r = self.orb_size / 2 * scale
        flash = 0.0
        if state == "error":
            e = now - self._error_at
            flash = 0.55 + 0.45 * math.cos(e * math.tau * 1.5)
        accent = theme.DANGER if state == "error" else theme.CYAN

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        # outer glow: drawn once per colour, then reused with a changing opacity (the soft gradient is
        # the most expensive thing to draw)
        glow = {"idle": 0.16 + 0.08 * math.sin(now * math.tau / 4), "listening": 0.36, "thinking": 0.28,
                "speaking": 0.22 + 0.4 * level, "executing": 0.26, "error": 0.3 + 0.35 * flash}[state]
        p.setOpacity(min(1.0, glow))
        self._blit(p, self._sprite("glow", accent), c, r * 1.45)
        p.setOpacity(1.0)
        p.setPen(Qt.NoPen)

        if state == "listening":
            for k in range(3):
                ph = (now * 0.8 + k / 3) % 1.0
                p.setPen(QPen(alpha(theme.CYAN, 0.55 * (1 - ph)), 2))
                p.setBrush(Qt.NoBrush)
                rr = r * (0.9 + 0.5 * ph)
                p.drawEllipse(c, rr, rr)

        # core
        core = r * 0.82 * (1 + 0.07 * level)
        self._blit(p, self._sprite("core", theme.CYAN), c, core)
        p.setPen(Qt.NoPen)
        if state == "error":
            p.setBrush(alpha(theme.DANGER, 0.22 + 0.2 * flash))
            p.drawEllipse(c, core, core)

        # rim
        rim = {"idle": 0.45 + 0.15 * math.sin(now * math.tau / 4), "error": 0.6 + 0.4 * flash}.get(state, 0.85)
        p.setPen(QPen(alpha(accent, rim), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c, core, core)

        getattr(self, f"_draw_{state}")(p, c, r, core, now, level, flash)
        p.end()

    def _sprite(self, kind: str, color: QColor) -> QPixmap:
        """The glow or the core, drawn once at full size (radius = half the widget) and cached."""
        key = (kind, color.name())
        cached = self._sprites.get(key)
        if cached is not None:
            return cached
        side = self.width()
        pix = QPixmap(side, side)
        pix.fill(Qt.transparent)
        q = QPainter(pix)
        q.setRenderHint(QPainter.Antialiasing)
        q.setPen(Qt.NoPen)
        c, rad = QPointF(side / 2, side / 2), side / 2
        if kind == "glow":
            g = QRadialGradient(c, rad)
            g.setColorAt(0.45, color)
            g.setColorAt(1.0, alpha(color, 0.0))
        else:
            g = QRadialGradient(QPointF(c.x() - rad * 0.3, c.y() - rad * 0.35), rad * 1.4)
            g.setColorAt(0.0, QColor("#16405f"))
            g.setColorAt(0.55, theme.PANEL)
            g.setColorAt(1.0, theme.NAVY)
        q.setBrush(g)
        q.drawEllipse(c, rad, rad)
        q.end()
        self._sprites[key] = pix
        return pix

    @staticmethod
    def _blit(p: QPainter, pix: QPixmap, c: QPointF, radius: float) -> None:
        p.drawPixmap(QRectF(c.x() - radius, c.y() - radius, radius * 2, radius * 2), pix, QRectF(pix.rect()))

    def _draw_idle(self, p, c, r, core, now, level, flash) -> None:
        a = 0.3 + 0.12 * math.sin(now * math.tau / 4)
        p.setPen(QPen(alpha(theme.CYAN, a), 1.5))
        start = int((now * 20) % 360 * 16)
        p.drawArc(QRectF(c.x() - core * 0.45, c.y() - core * 0.45, core * 0.9, core * 0.9), start, 120 * 16)
        p.drawArc(QRectF(c.x() - core * 0.45, c.y() - core * 0.45, core * 0.9, core * 0.9), start + 180 * 16, 120 * 16)
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(theme.CYAN, a + 0.25))
        p.drawEllipse(c, core * 0.09, core * 0.09)

    def _draw_listening(self, p, c, r, core, now, level, flash) -> None:
        pulse = 0.75 + 0.25 * math.sin(now * math.tau * 1.2)
        pen = QPen(alpha(theme.CYAN, pulse), max(2.0, core * 0.07), Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        w, h = core * 0.3, core * 0.52
        p.setBrush(alpha(theme.CYAN, 0.18 * pulse))
        p.drawRoundedRect(QRectF(c.x() - w / 2, c.y() - h * 0.72, w, h), w / 2, w / 2)
        p.setBrush(Qt.NoBrush)
        arc = QRectF(c.x() - w * 0.95, c.y() - h * 0.55, w * 1.9, h * 1.05)
        p.drawArc(arc, 200 * 16, 140 * 16)
        p.drawLine(QPointF(c.x(), c.y() + h * 0.5), QPointF(c.x(), c.y() + h * 0.72))

    def _draw_thinking(self, p, c, r, core, now, level, flash) -> None:
        p.setPen(Qt.NoPen)
        for i in range(24):
            inner = i % 2 == 0
            orbit = core * (0.5 if inner else 0.72)
            speed = 1.7 if inner else -1.05
            ang = i * math.tau / 12 + speed * now
            size = 1.6 + (i % 4) * 0.55
            a = 0.45 + 0.45 * (0.5 + 0.5 * math.sin(now * 3 + i))
            p.setBrush(alpha(theme.GOLD if i % 6 == 0 else theme.CYAN, a))
            p.drawEllipse(QPointF(c.x() + orbit * math.cos(ang), c.y() + orbit * math.sin(ang)), size, size)
        p.setBrush(alpha(theme.CYAN, 0.5 + 0.3 * math.sin(now * math.tau)))
        p.drawEllipse(c, core * 0.12, core * 0.12)

    def _draw_speaking(self, p, c, r, core, now, level, flash) -> None:
        weights = (0.55, 0.8, 1.0, 0.8, 0.55)
        bw = core * 0.11
        gap = core * 0.07
        x0 = c.x() - (len(weights) * bw + (len(weights) - 1) * gap) / 2
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(theme.CYAN, 0.9))
        for i, wgt in enumerate(weights):
            h = core * (0.14 + 0.62 * wgt * max(level, 0.08) * (0.6 + 0.4 * math.sin(now * 9 + i * 1.3)))
            p.drawRoundedRect(QRectF(x0 + i * (bw + gap), c.y() - h / 2, bw, h), bw / 2, bw / 2)
        p.setPen(QPen(alpha(theme.CYAN, 0.25 + 0.5 * level), 1.5))
        p.setBrush(Qt.NoBrush)
        rr = r * (0.92 + 0.12 * level)
        p.drawEllipse(c, rr, rr)

    def _draw_executing(self, p, c, r, core, now, level, flash) -> None:
        box = QRectF(c.x() - r * 0.95, c.y() - r * 0.95, r * 1.9, r * 1.9)
        p.setPen(QPen(alpha(theme.GOLD, 0.18), 3))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(box)
        p.setPen(QPen(alpha(theme.GOLD, 0.95), 3, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(box, int(-(now * 300) % 360 * 16), 100 * 16)
        p.setPen(Qt.NoPen)
        for k in range(3):
            ang = now * 2.4 + k * math.tau / 3
            p.setBrush(alpha(theme.GOLD, 0.85))
            p.drawEllipse(QPointF(c.x() + core * 0.32 * math.cos(ang), c.y() + core * 0.32 * math.sin(ang)),
                          core * 0.06, core * 0.06)
        p.setBrush(alpha(theme.CYAN, 0.8))
        p.drawEllipse(c, core * 0.1, core * 0.1)

    def _draw_error(self, p, c, r, core, now, level, flash) -> None:
        pen = QPen(alpha(theme.DANGER, 0.7 + 0.3 * flash), max(2.5, core * 0.09), Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(c.x(), c.y() - core * 0.36), QPointF(c.x(), c.y() + core * 0.1))
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(theme.DANGER, 0.7 + 0.3 * flash))
        p.drawEllipse(QPointF(c.x(), c.y() + core * 0.3), core * 0.06, core * 0.06)
