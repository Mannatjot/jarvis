"""JARVIS's colours (from the old web Jarvis) and font, shared by the orb, bubble and panel."""

from PySide6.QtGui import QColor

NAVY = QColor("#071423")
PANEL = QColor("#0c1f33")
CYAN = QColor("#7fe3ff")
ELECTRIC = QColor("#2ec5ff")       # the orb's glow and active parts
ICE = QColor("#bff4ff")            # highlights
GOLD = QColor("#f2b84b")
DANGER = QColor("#ff5a4a")
EMBER = QColor("#ff8a3d")
TEXT = QColor("#d8e6f2")
DIM = QColor("#7d93a8")
LINE = QColor("#1e3a55")
FONT = "Segoe UI"


def alpha(color: QColor, a: float) -> QColor:
    """The colour with opacity a (0..1)."""
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c
