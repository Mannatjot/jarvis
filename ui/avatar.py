"""The floating JARVIS orb.

A small frameless, see-through, always-on-top window, drawn with QPainter on the CPU (no OpenGL,
so the GPU stays free for Qwen and the user's own ML work). It repaints 30 times a second while
active, 12 while idle, and not at all while hidden.

Anatomy: a soft halo, a ticked instrument ring with four markers, a segmented ring turning the
other way, and a glass core holding JARVIS's mark (a hexagonal aperture).
States: idle (dim, slow), listening (dashed sonar rings and a mic), thinking (comets on three tilted
orbits), speaking (an equaliser round the orb follows the voice), executing (a gold-to-cyan sweep and
a spinning mark) and error (a broken red ring and a warning sign for 2 s, then back).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QConicalGradient, QPainter, QPen, QPixmap, QPolygonF, QRadialGradient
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
            flash = 0.55 + 0.45 * math.cos((now - self._error_at) * math.tau * 1.5)
        accent = theme.DANGER if state == "error" else theme.ELECTRIC

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        # 1. halo: drawn once per colour and reused with a changing opacity (soft gradients are expensive)
        halo = {"idle": 0.2 + 0.08 * math.sin(now * math.tau / 5), "listening": 0.45, "thinking": 0.34,
                "speaking": 0.3 + 0.45 * level, "executing": 0.32, "error": 0.35 + 0.4 * flash}[state]
        p.setOpacity(min(1.0, halo))
        self._blit(p, self._sprite("glow", accent), c, r * 1.45)
        p.setOpacity(1.0)

        # 2. what happens outside the instrument ring
        if state == "listening":
            self._sonar(p, c, r, now)
        elif state == "speaking":
            self._equaliser(p, c, r, now, level)
        elif state == "thinking":
            self._orbits(p, c, r, now, behind=True)

        # 3. the instrument ring: ticks and four markers, slowly turning
        turn = {"idle": 4, "listening": 10, "thinking": 24, "speaking": 8, "executing": 40, "error": 0}[state]
        ring_a = {"idle": 0.55, "error": 0.5 + 0.4 * flash}.get(state, 0.9)
        p.save()
        p.translate(c)
        p.rotate((now * turn) % 360)
        p.setOpacity(ring_a)
        self._blit(p, self._sprite("ticks", theme.DANGER if state == "error" else theme.CYAN), QPointF(0, 0), r * 1.0)
        p.restore()

        # 4. the segmented ring, turning the other way
        self._segments(p, c, r * 0.86, now, state, level, flash)

        # 5. the glass core
        core = r * 0.68 * (1 + 0.05 * level)
        self._blit(p, self._sprite("core", theme.NAVY), c, core)
        if state == "error":
            p.setPen(Qt.NoPen)
            p.setBrush(alpha(theme.DANGER, 0.25 + 0.2 * flash))
            p.drawEllipse(c, core, core)
        p.setPen(QPen(alpha(accent, 0.55 if state == "idle" else 0.95), 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(c, core, core)
        self._blit(p, self._sprite("shine", theme.ICE), c, core)

        # 6. what's inside
        if state == "listening":
            self._mic(p, c, core, now)
        elif state == "error":
            self._warning(p, c, core, flash)
        else:
            spin = {"executing": now * 90, "thinking": now * 30}.get(state, 0.0)
            bright = {"idle": 0.55 + 0.15 * math.sin(now * math.tau / 5), "speaking": 0.7 + 0.3 * level}.get(state, 0.9)
            self._emblem(p, c, core * (1 + 0.12 * level), spin, bright, gold=state == "executing")
        if state == "thinking":
            self._orbits(p, c, r, now, behind=False)
        p.end()

    # ---------------------------------------------------------------- cached layers

    def _sprite(self, kind: str, color: QColor) -> QPixmap:
        """A layer drawn once (radius = half the widget) at the screen's pixel density, then reused."""
        dpr = self.devicePixelRatioF() or 1.0
        key = (kind, color.name(), dpr)
        cached = self._sprites.get(key)
        if cached is not None:
            return cached
        side = self.width()
        pix = QPixmap(int(side * dpr), int(side * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.transparent)
        q = QPainter(pix)
        q.setRenderHint(QPainter.Antialiasing)
        c, rad = QPointF(side / 2, side / 2), side / 2
        q.setPen(Qt.NoPen)
        if kind == "glow":
            g = QRadialGradient(c, rad)
            g.setColorAt(0.42, color)
            g.setColorAt(0.62, alpha(color, 0.35))
            g.setColorAt(1.0, alpha(color, 0.0))
            q.setBrush(g)
            q.drawEllipse(c, rad, rad)
        elif kind == "core":
            g = QRadialGradient(QPointF(c.x() - rad * 0.25, c.y() - rad * 0.3), rad * 1.35)
            g.setColorAt(0.0, QColor("#15476b"))
            g.setColorAt(0.5, QColor("#0a2238"))
            g.setColorAt(1.0, color)
            q.setBrush(g)
            q.drawEllipse(c, rad, rad)
            rim = QRadialGradient(QPointF(c.x(), c.y() + rad * 0.55), rad * 0.9)   # light coming up from below
            rim.setColorAt(0.0, alpha(theme.ELECTRIC, 0.35))
            rim.setColorAt(1.0, alpha(theme.ELECTRIC, 0.0))
            q.setBrush(rim)
            q.drawEllipse(c, rad, rad)
        elif kind == "shine":                       # a glass highlight, top left
            g = QRadialGradient(QPointF(c.x() - rad * 0.35, c.y() - rad * 0.55), rad * 0.75)
            g.setColorAt(0.0, alpha(color, 0.38))
            g.setColorAt(1.0, alpha(color, 0.0))
            q.setBrush(g)
            q.drawEllipse(QPointF(c.x() - rad * 0.2, c.y() - rad * 0.4), rad * 0.62, rad * 0.4)
        elif kind == "ticks":                       # radius rad: 72 ticks, a long one every 30 degrees, 4 markers
            line = rad / 1.0
            q.setPen(QPen(alpha(color, 0.45), 1.0))
            q.setBrush(Qt.NoBrush)
            q.drawEllipse(c, line * 0.94, line * 0.94)
            for i in range(72):
                a = math.radians(i * 5)
                long = i % 6 == 0
                inner = line * (0.86 if long else 0.9)
                q.setPen(QPen(alpha(color, 0.95 if long else 0.5), 1.3 if long else 1.0))
                q.drawLine(QPointF(c.x() + inner * math.cos(a), c.y() + inner * math.sin(a)),
                           QPointF(c.x() + line * 0.94 * math.cos(a), c.y() + line * 0.94 * math.sin(a)))
            q.setPen(Qt.NoPen)
            for k in range(4):
                a = math.radians(k * 90 - 90)
                m = QPointF(c.x() + line * 0.985 * math.cos(a), c.y() + line * 0.985 * math.sin(a))
                q.setBrush(theme.GOLD if k == 0 and color != theme.DANGER else color)
                s = line * 0.035
                q.drawPolygon(QPolygonF([QPointF(m.x(), m.y() - s), QPointF(m.x() + s, m.y()),
                                         QPointF(m.x(), m.y() + s), QPointF(m.x() - s, m.y())]))
        q.end()
        self._sprites[key] = pix
        return pix

    @staticmethod
    def _blit(p: QPainter, pix: QPixmap, c: QPointF, radius: float) -> None:
        p.drawPixmap(QRectF(c.x() - radius, c.y() - radius, radius * 2, radius * 2), pix,
                     QRectF(0, 0, pix.width(), pix.height()))

    # ---------------------------------------------------------------- moving parts

    def _segments(self, p, c, rad, now, state, level, flash) -> None:
        box = QRectF(c.x() - rad, c.y() - rad, rad * 2, rad * 2)
        p.setBrush(Qt.NoBrush)
        if state == "executing":                     # an open-ended progress sweep, gold into cyan
            p.setPen(QPen(alpha(theme.CYAN, 0.16), 3.2))
            p.drawEllipse(box)
            head = -(now * 280) % 360                # turning clockwise: the tail trails counter-clockwise
            grad = QConicalGradient(c, head)         # positions run counter-clockwise from the head
            grad.setColorAt(0.0, theme.ICE)
            grad.setColorAt(0.04, theme.ELECTRIC)
            grad.setColorAt(0.2, alpha(theme.GOLD, 0.9))
            grad.setColorAt(0.34, alpha(theme.GOLD, 0.0))
            grad.setColorAt(1.0, alpha(theme.GOLD, 0.0))
            p.setPen(QPen(QBrush(grad), 3.4, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(box, int(head * 16), int(120 * 16))
            return
        spin = -(now * {"idle": 7, "listening": 30, "thinking": 45, "speaking": 14, "error": 0}[state]) % 360
        if state == "error":
            jitter = 3 * math.sin(now * 23)
            p.setPen(QPen(alpha(theme.DANGER, 0.6 + 0.4 * flash), 2.6, Qt.SolidLine, Qt.FlatCap))
            for k in range(5):
                p.drawArc(box, int((k * 72 + jitter) * 16), int(54 * 16))
            return
        layout = {"idle": ((0, 52, theme.CYAN), (120, 52, theme.CYAN), (240, 30, theme.GOLD)),
                  "listening": ((0, 70, theme.ELECTRIC), (90, 70, theme.ELECTRIC), (180, 70, theme.ELECTRIC),
                                (270, 40, theme.GOLD)),
                  "thinking": tuple((k * 60, 22, theme.GOLD if k == 3 else theme.ELECTRIC) for k in range(6)),
                  "speaking": ((0, 100, theme.ELECTRIC), (180, 100, theme.ELECTRIC), (110, 20, theme.GOLD))}[state]
        a = {"idle": 0.5, "speaking": 0.5 + 0.5 * level}.get(state, 0.9)
        for start, span, color in layout:
            p.setPen(QPen(alpha(color, a), 2.4 if color != theme.GOLD else 2.0, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(box, int((spin + start) * 16), int(span * 16))

    def _sonar(self, p, c, r, now) -> None:
        for k in range(3):
            ph = (now * 0.75 + k / 3) % 1.0
            rr = r * (0.98 + 0.42 * ph)
            pen = QPen(alpha(theme.ELECTRIC, 0.6 * (1 - ph) ** 1.4), 1.6, Qt.DashLine, Qt.FlatCap)
            pen.setDashPattern([6, 4])
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, rr, rr)

    def _equaliser(self, p, c, r, now, level) -> None:
        n = 48
        base = r * 1.03
        for i in range(n):
            a = i * math.tau / n
            wave = 0.5 + 0.5 * math.sin(i * 0.9 + now * 8.0) * math.cos(i * 0.37 - now * 5.3)
            length = r * (0.03 + 0.3 * max(level, 0.05) * wave)
            p.setPen(QPen(alpha(theme.ELECTRIC if i % 12 else theme.GOLD, 0.35 + 0.6 * wave), 2.0, Qt.SolidLine,
                          Qt.RoundCap))
            p.drawLine(QPointF(c.x() + base * math.cos(a), c.y() + base * math.sin(a)),
                       QPointF(c.x() + (base + length) * math.cos(a), c.y() + (base + length) * math.sin(a)))

    def _orbits(self, p, c, r, now, behind: bool) -> None:
        """Three tilted orbits with a comet each. The far half is drawn before the core, the near half after."""
        for k, tilt in enumerate((-25, 35, 95)):
            p.save()
            p.translate(c)
            p.rotate(tilt)
            rx, ry = r * 1.16, r * 0.36
            if behind:
                p.setPen(QPen(alpha(theme.ELECTRIC, 0.18), 1.0))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(0, 0), rx, ry)
            ang = now * (1.5 + 0.35 * k) + k * 2.1
            for t in range(6):                      # the comet and its tail
                a = ang - t * 0.09
                near = math.sin(a) > 0             # the lower half of the ellipse is in front of the core
                if near == behind:
                    continue
                pt = QPointF(rx * math.cos(a), ry * math.sin(a))
                size = (2.6 - t * 0.35) * (1.0 if near else 0.75)
                p.setPen(Qt.NoPen)
                p.setBrush(alpha(theme.GOLD if k == 1 else theme.ICE, (0.95 - t * 0.15) * (1.0 if near else 0.6)))
                p.drawEllipse(pt, size, size)
            p.restore()

    def _emblem(self, p, c, core, spin, bright, gold) -> None:
        """JARVIS's mark: a hexagonal aperture with three light spokes."""
        p.save()
        p.translate(c)
        p.rotate(spin)
        R = core * 0.42
        hexagon = QPolygonF([QPointF(R * math.cos(math.radians(60 * i - 90)), R * math.sin(math.radians(60 * i - 90)))
                             for i in range(6)])
        p.setPen(QPen(alpha(theme.ELECTRIC, bright), max(1.4, core * 0.05), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(alpha(theme.ELECTRIC, 0.1 * bright))
        p.drawPolygon(hexagon)
        p.setPen(QPen(alpha(theme.GOLD if gold else theme.ICE, bright), max(1.2, core * 0.04), Qt.SolidLine, Qt.RoundCap))
        for i in (0, 2, 4):
            v = hexagon[i]
            p.drawLine(QPointF(v.x() * 0.3, v.y() * 0.3), QPointF(v.x() * 0.72, v.y() * 0.72))
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(theme.ICE, bright))
        p.drawEllipse(QPointF(0, 0), core * 0.075, core * 0.075)
        p.restore()

    def _mic(self, p, c, core, now) -> None:
        pulse = 0.8 + 0.2 * math.sin(now * math.tau * 1.3)
        w, h = core * 0.32, core * 0.56
        pen = QPen(alpha(theme.ICE, pulse), max(1.8, core * 0.07), Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(alpha(theme.ELECTRIC, 0.25 * pulse))
        p.drawRoundedRect(QRectF(c.x() - w / 2, c.y() - h * 0.7, w, h), w / 2, w / 2)
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(c.x() - w * 0.95, c.y() - h * 0.55, w * 1.9, h * 1.05), 200 * 16, 140 * 16)
        p.drawLine(QPointF(c.x(), c.y() + h * 0.5), QPointF(c.x(), c.y() + h * 0.7))

    def _warning(self, p, c, core, flash) -> None:
        R = core * 0.48
        tri = QPolygonF([QPointF(c.x(), c.y() - R), QPointF(c.x() + R * 0.92, c.y() + R * 0.62),
                         QPointF(c.x() - R * 0.92, c.y() + R * 0.62)])
        p.setPen(QPen(alpha(theme.EMBER, 0.75 + 0.25 * flash), max(1.6, core * 0.06), Qt.SolidLine, Qt.RoundCap,
                      Qt.RoundJoin))
        p.setBrush(alpha(theme.DANGER, 0.15))
        p.drawPolygon(tri)
        p.drawLine(QPointF(c.x(), c.y() - R * 0.42), QPointF(c.x(), c.y() + R * 0.12))
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(theme.EMBER, 0.9))
        p.drawEllipse(QPointF(c.x(), c.y() + R * 0.36), core * 0.045, core * 0.045)
