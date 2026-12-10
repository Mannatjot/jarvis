"""The floating orb: drawing each state, frame rate, click versus drag, position, error flash."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.avatar import STATES, Orb
from ui.ui_state import default_position, load_position, save_position


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def visible_pixels(orb) -> int:
    img = orb.grab().toImage()
    return sum(1 for y in range(0, img.height(), 2) for x in range(0, img.width(), 2) if img.pixelColor(x, y).alpha() > 0)


@pytest.mark.parametrize("state", STATES)
def test_each_state_draws(app, state):
    orb = Orb(96)
    orb.set_state(state)
    orb.set_level(0.8)
    assert visible_pixels(orb) > 200 // 4          # sampled every 2nd pixel each way


def test_idle_and_error_look_different(app):
    orb = Orb(96)
    c = orb.rect().center()
    orb.set_state("idle")
    idle = orb.grab().toImage().pixelColor(c.x(), c.y() - 30)
    orb.set_state("error")
    error = orb.grab().toImage().pixelColor(c.x(), c.y() - 30)
    assert idle != error and error.red() > idle.red()


def test_frame_rate(app):
    orb = Orb(96)
    assert orb.fps() == 0                            # not shown yet
    orb.show()
    orb.set_state("listening")
    assert orb.fps() == 30
    orb.set_state("idle")
    assert orb.fps() == 12
    orb.hide()
    assert orb.fps() == 0
    assert not orb._timer.isActive()


def test_click_vs_drag(app, tmp_path):
    orb = Orb(96, state_file=tmp_path / "ui_state.json")
    orb.show()
    clicks, moves = [], []
    orb.clicked.connect(lambda: clicks.append(1))
    orb.moved.connect(moves.append)
    centre = orb.rect().center()
    QTest.mousePress(orb, Qt.LeftButton, Qt.NoModifier, centre)
    QTest.mouseRelease(orb, Qt.LeftButton, Qt.NoModifier, centre + QPoint(2, 1))
    assert clicks == [1] and moves == []
    start = orb.pos()
    QTest.mousePress(orb, Qt.LeftButton, Qt.NoModifier, centre)
    QTest.mouseMove(orb, centre + QPoint(20, 0))
    QTest.mouseRelease(orb, Qt.LeftButton, Qt.NoModifier, centre + QPoint(20, 0))
    assert clicks == [1] and len(moves) == 1 and orb.pos() == start + QPoint(20, 0)
    assert load_position(tmp_path / "ui_state.json") == orb.pos()


def test_position_saved(tmp_path):
    f = tmp_path / "ui_state.json"
    assert load_position(f) is None
    save_position(f, QPoint(120, 340))
    assert load_position(f) == QPoint(120, 340)
    f.write_text("not json", encoding="utf-8")
    assert load_position(f) is None


def test_default_position_is_bottom_right():
    from PySide6.QtCore import QSize
    assert default_position(QRect(0, 0, 1920, 1040), QSize(144, 144)) == QPoint(1920 - 144 - 24, 1040 - 144 - 24)


def test_offscreen_position_resets(app, tmp_path):
    f = tmp_path / "ui_state.json"
    save_position(f, QPoint(9000, 9000))
    orb = Orb(96, state_file=f)
    work = QRect(0, 0, 1920, 1040)
    orb.place(work)
    assert orb.pos() == default_position(work, orb.size())
    save_position(f, QPoint(300, 200))
    orb.place(work)
    assert orb.pos() == QPoint(300, 200)


def test_error_reverts(app):
    clock = Clock()
    orb = Orb(96, clock=clock)
    orb.set_state("thinking")
    orb.set_state("error", "Ollama is down")
    assert orb.state == "error"
    clock.t += 2.1
    assert orb.state == "thinking"


def test_unknown_state_is_refused(app):
    with pytest.raises(ValueError):
        Orb(96).set_state("dancing")
