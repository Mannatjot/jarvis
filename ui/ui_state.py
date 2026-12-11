"""Where the orb and the dashboard were left on screen (data/ui_state.json). Not settings: they change
when you move them."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtGui import QGuiApplication

log = logging.getLogger(__name__)


def _read(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_position(path: Path) -> QPoint | None:
    xy = _read(path).get("orb")
    if isinstance(xy, list) and len(xy) == 2 and all(isinstance(v, int) for v in xy):
        return QPoint(xy[0], xy[1])
    return None


def save_position(path: Path, point: QPoint) -> None:
    path = Path(path)
    data = _read(path)
    data["orb"] = [point.x(), point.y()]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:
        log.warning("could not save the orb position: %s", e)


def default_position(screen_rect: QRect, widget_size: QSize, margin: int = 24) -> QPoint:
    """Bottom-right of the work area (above the taskbar)."""
    return QPoint(screen_rect.right() + 1 - widget_size.width() - margin,
                  screen_rect.bottom() + 1 - widget_size.height() - margin)


def load_rect(path: Path, key: str) -> QRect | None:
    """A window's saved position and size, or None if there is none or it is off every screen."""
    v = _read(path).get(key)
    if not (isinstance(v, list) and len(v) == 4 and all(isinstance(x, int) for x in v)) or v[2] <= 0 or v[3] <= 0:
        return None
    r = QRect(*v)
    if not any(s.availableGeometry().intersects(r) for s in QGuiApplication.screens()):
        return None
    return r


def save_rect(path: Path, key: str, rect: QRect) -> None:
    path = Path(path)
    data = _read(path)
    data[key] = [rect.x(), rect.y(), rect.width(), rect.height()]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:
        log.warning("could not save where the %s was: %s", key, e)
