"""The bubble above the orb (status, what was heard, the reply, Yes/No) and the compact panel."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.bubble import Bubble
from ui.panel import Panel

SCREEN = QRect(0, 0, 1920, 1040)


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def test_bubble_trims(app):
    b = Bubble()
    b.show_text(heard="h" * 300, reply="r" * 300)
    assert len(b.heard_label.text()) <= 161 and b.heard_label.text().endswith("…")
    assert len(b.reply_label.text()) <= 161 and b.reply_label.text().endswith("…")
    b.show_text(heard="Open Spotify", reply="")
    assert b.heard_label.text() == "Open Spotify" and b.reply_label.isHidden()


@pytest.mark.parametrize("state, detail, expected", [
    ("listening", "", "I'm listening…"), ("thinking", "", "Thinking…"), ("speaking", "", "Here you go"),
    ("executing", "Opening Spotify", "Opening Spotify…"), ("error", "Ollama isn't running.", "Ollama isn't running."),
])
def test_bubble_status(app, state, detail, expected):
    b = Bubble()
    b.show_status(state, detail)
    assert b.status_label.text() == expected


def test_bubble_sits_above_the_orb_or_below_near_the_top(app):
    b = Bubble()
    b.show_text(heard="Open Spotify and play some music", reply="Opened Spotify.")
    low = QRect(1752, 848, 168, 168)                # bottom-right corner
    b.place_beside(low, SCREEN)
    assert b.geometry().bottom() <= low.top() and SCREEN.contains(b.geometry())
    high = QRect(1752, 0, 168, 168)                 # dragged to the top
    b.place_beside(high, SCREEN)
    assert b.geometry().top() >= high.bottom() and SCREEN.contains(b.geometry())
    left = QRect(0, 500, 168, 168)                  # at the left edge: still on screen
    b.place_beside(left, SCREEN)
    assert SCREEN.contains(b.geometry())


def test_question_buttons_emit(app):
    b = Bubble()
    answers = []
    b.answered.connect(lambda q, y: answers.append((q, y)))
    b.show_question("Add Event (Gym, tomorrow 7 am)?", 7)
    assert b.yes_button.isVisibleTo(b) and "Gym" in b.question_label.text()
    QTest.mouseClick(b.yes_button, Qt.LeftButton)
    assert answers == [(7, True)]
    b.clear_question(7)
    assert not b.yes_button.isVisibleTo(b)


def test_panel_enter_submits_and_clears(app):
    p = Panel()
    sent = []
    p.submitted.connect(sent.append)
    QTest.keyClicks(p.input, "open spotify")
    QTest.keyClick(p.input, Qt.Key_Return)
    assert sent == ["open spotify"] and p.input.text() == ""
    QTest.keyClicks(p.input, "   ")
    QTest.keyClick(p.input, Qt.Key_Return)
    assert sent == ["open spotify"]


def test_panel_keeps_30(app):
    p = Panel()
    for i in range(35):
        p.add_exchange(f"question {i}", f"answer {i}")
    assert p.exchange_count() == 30 and p.last_exchange() == ("question 34", "answer 34")


def test_panel_stays_on_screen(app):
    p = Panel()
    orb = QRect(1752, 848, 168, 168)
    p.open_near(orb, SCREEN)
    assert SCREEN.contains(p.geometry()) and p.geometry().right() <= orb.left()
    p.open_near(QRect(0, 0, 168, 168), SCREEN)
    assert SCREEN.contains(p.geometry()) and p.geometry().left() >= 168


def test_stop_and_mic_buttons(app):
    p = Panel()
    hits = []
    p.stop_clicked.connect(lambda: hits.append("stop"))
    p.mic_clicked.connect(lambda: hits.append("mic"))
    QTest.mouseClick(p.stop_button, Qt.LeftButton)
    QTest.mouseClick(p.mic_button, Qt.LeftButton)
    assert hits == ["stop", "mic"]


def test_panel_question_and_status(app):
    p = Panel()
    answers = []
    p.answered.connect(lambda q, y: answers.append((q, y)))
    p.show_question("Save a Gmail draft to Rahul?", 3)
    QTest.mouseClick(p.no_button, Qt.LeftButton)
    assert answers == [(3, False)]
    p.set_status("executing", "Opening Spotify")
    assert p.status_label.text() == "Opening Spotify…" and p.progress.isVisibleTo(p)
    p.set_status("idle", "")
    assert not p.progress.isVisibleTo(p)


def test_escape_hides_the_panel(app):
    p = Panel()
    p.open_near(QRect(1752, 848, 168, 168), SCREEN)
    assert p.isVisible()
    QTest.keyClick(p, Qt.Key_Escape)
    assert not p.isVisible()
