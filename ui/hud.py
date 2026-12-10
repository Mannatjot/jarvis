"""Shared look for the bubble and the panel: a chamfered dark card with a thin electric edge and a gold
corner bracket, small state icons, and the status wording."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from ui import theme
from ui.theme import alpha

DISPLAY = "Bahnschrift"          # built into Windows: the wordmark and status lines
BODY = theme.FONT                # Segoe UI: everything you read
CARD = QColor(10, 22, 38)


def font(family: str, points: float, weight: QFont.Weight = QFont.Normal, spacing: float = 0.0) -> QFont:
    f = QFont(family)
    f.setPointSizeF(points)
    f.setWeight(weight)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return f


def status_text(state: str, detail: str = "") -> str:
    if state == "executing":
        return f"{detail}…" if detail else "Working…"
    if state == "error":
        return detail or "Something went wrong."
    return {"listening": "I'm listening…", "thinking": "Thinking…", "speaking": "Here you go",
            "idle": detail or "Ready"}.get(state, detail)


def chamfer_path(r: QRectF, cut: float) -> QPainterPath:
    """A rectangle with its top-left and bottom-right corners cut off."""
    path = QPainterPath()
    path.addPolygon(QPolygonF([QPointF(r.left() + cut, r.top()), QPointF(r.right(), r.top()),
                               QPointF(r.right(), r.bottom() - cut), QPointF(r.right() - cut, r.bottom()),
                               QPointF(r.left(), r.bottom()), QPointF(r.left(), r.top() + cut)]))
    path.closeSubpath()
    return path


def paint_card(p: QPainter, rect: QRectF, accent: QColor = theme.ELECTRIC, cut: float = 12.0,
               opacity: float = 0.94) -> None:
    p.setRenderHint(QPainter.Antialiasing)
    r = rect.adjusted(0.5, 0.5, -0.5, -0.5)
    path = chamfer_path(r, cut)
    p.setPen(Qt.NoPen)
    p.setBrush(alpha(CARD, opacity))
    p.drawPath(path)
    p.setPen(QPen(alpha(accent, 0.45), 1.0))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    # the gold bracket at the bottom left, and a bright tick where the top edge starts
    p.setPen(QPen(alpha(theme.GOLD, 0.85), 2.0, Qt.SolidLine, Qt.FlatCap))
    p.drawLine(QPointF(r.left() + 1, r.bottom() - 18), QPointF(r.left() + 1, r.bottom() - 1))
    p.drawLine(QPointF(r.left() + 1, r.bottom() - 1), QPointF(r.left() + 18, r.bottom() - 1))
    p.setPen(QPen(alpha(accent, 0.95), 2.0, Qt.SolidLine, Qt.FlatCap))
    p.drawLine(QPointF(r.left() + cut, r.top() + 1), QPointF(r.left() + cut + 22, r.top() + 1))


def state_icon(state: str, size: int = 16, color: QColor | None = None) -> QPixmap:
    """A small glyph for each state, drawn in code (no image files)."""
    dpr = 2.0
    pix = QPixmap(int(size * dpr), int(size * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    c = color or (theme.DANGER if state == "error" else theme.GOLD if state == "executing" else theme.ELECTRIC)
    s = float(size)
    pen = QPen(c, max(1.4, s * 0.1), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    if state == "listening":                       # sound bars
        for i, h in enumerate((0.35, 0.7, 1.0, 0.7, 0.35)):
            x = s * (0.18 + i * 0.16)
            p.drawLine(QPointF(x, s * (0.5 - h * 0.36)), QPointF(x, s * (0.5 + h * 0.36)))
    elif state == "thinking":                      # a ring of dots
        p.setPen(Qt.NoPen)
        for i in range(8):
            a = i * math.tau / 8
            p.setBrush(alpha(c, 0.3 + 0.7 * i / 7))
            p.drawEllipse(QPointF(s / 2 + s * 0.34 * math.cos(a), s / 2 + s * 0.34 * math.sin(a)), s * 0.07, s * 0.07)
    elif state == "speaking":                      # a speaker with waves
        p.setBrush(c)
        p.drawPolygon(QPolygonF([QPointF(s * 0.12, s * 0.38), QPointF(s * 0.3, s * 0.38), QPointF(s * 0.5, s * 0.2),
                                 QPointF(s * 0.5, s * 0.8), QPointF(s * 0.3, s * 0.62), QPointF(s * 0.12, s * 0.62)]))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(s * 0.38, s * 0.3, s * 0.3, s * 0.4), -60 * 16, 120 * 16)
        p.drawArc(QRectF(s * 0.38, s * 0.15, s * 0.5, s * 0.7), -60 * 16, 120 * 16)
    elif state == "executing":                     # a progress arc
        p.drawArc(QRectF(s * 0.15, s * 0.15, s * 0.7, s * 0.7), 90 * 16, -270 * 16)
    elif state == "error":                         # a warning triangle
        p.drawPolygon(QPolygonF([QPointF(s / 2, s * 0.12), QPointF(s * 0.9, s * 0.85), QPointF(s * 0.1, s * 0.85)]))
        p.drawLine(QPointF(s / 2, s * 0.4), QPointF(s / 2, s * 0.6))
        p.drawPoint(QPointF(s / 2, s * 0.73))
    elif state == "mic":
        p.drawRoundedRect(QRectF(s * 0.36, s * 0.1, s * 0.28, s * 0.5), s * 0.14, s * 0.14)
        p.drawArc(QRectF(s * 0.22, s * 0.25, s * 0.56, s * 0.5), 200 * 16, 140 * 16)
        p.drawLine(QPointF(s / 2, s * 0.75), QPointF(s / 2, s * 0.9))
    elif state == "stop":
        p.setBrush(c)
        p.drawRoundedRect(QRectF(s * 0.28, s * 0.28, s * 0.44, s * 0.44), s * 0.06, s * 0.06)
    else:                                          # idle: a dot
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawEllipse(QPointF(s / 2, s / 2), s * 0.18, s * 0.18)
    p.end()
    return pix


def trim(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
