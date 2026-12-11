"""The dashboard window and its Activity screen (offscreen Qt)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from datetime import date, datetime, timedelta

import pytest
from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from ui.activity import Action, Entry
from ui.dashboard import Dashboard

D = date(2026, 12, 11)


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


class FakeReader:
    def __init__(self, entries=None):
        self.entries = entries or []
        self.calls = []
        self.is_changed = True

    def day(self, d, problems_only=False):
        self.calls.append((d, problems_only))
        return [e for e in self.entries if e.at.date() == d and (e.problem or not problems_only)]

    def changed(self):
        return self.is_changed


def entry(hm, said, actions=(), answer="OK.", problem=False, d=D, kind="request", channel="typed"):
    h, m = map(int, hm.split(":"))
    return Entry(datetime(d.year, d.month, d.day, h, m), kind, said, channel, answer, list(actions), problem)


def act(outcome="done", chosen="you", summary="Set volume to 40%", detail="Volume is now 40%."):
    return Action(datetime(2026, 12, 11, 10, 0), "set_volume", summary, outcome, chosen, detail)


def text(card):
    return " ".join(l.text() for l in card.findChildren(QLabel) if l.isVisibleTo(card))


def dash(tmp_path, reader, today=lambda: D):
    d = Dashboard(reader, tmp_path / "ui_state.json", today=today)
    d.show_day(today())
    return d


def test_shows_entries_newest_first(app, tmp_path):
    d = dash(tmp_path, FakeReader([entry("10:00", "late"), entry("09:00", "early")]))
    assert ["late" in text(c) for c in d.cards] == [True, False]
    assert "early" in text(d.cards[1])


def test_problems_only_filters(app, tmp_path):
    r = FakeReader([entry("10:00", "fine")])
    d = dash(tmp_path, r)
    d.problems.setChecked(True)
    assert r.calls[-1] == (D, True)
    assert d.cards == [] and d.empty_label.text() == "No problems on this day."


def test_empty_day_text(app, tmp_path):
    d = dash(tmp_path, FakeReader())
    assert d.empty_label.text() == "Nothing on this day." and d.empty_label.isVisibleTo(d)


def test_day_navigation(app, tmp_path):
    d = dash(tmp_path, FakeReader())
    assert not d.next_button.isEnabled()
    QTest.keyClick(d, Qt.Key_Left)
    assert d.day == D - timedelta(days=1) and d.next_button.isEnabled()
    QTest.keyClick(d, Qt.Key_Left)
    QTest.keyClick(d, Qt.Key_Right)
    assert d.day == D - timedelta(days=1)
    QTest.keyClick(d, Qt.Key_Home)
    assert d.day == D
    QTest.keyClick(d, Qt.Key_Right)
    assert d.day == D                                  # never past today


def test_timer_only_while_visible(app, tmp_path):
    d = dash(tmp_path, FakeReader())
    assert not d.timer.isActive()
    d.show()
    assert d.timer.isActive() and d.timer.interval() == 3000
    d.hide()
    assert not d.timer.isActive()


def test_refresh_skips_when_unchanged(app, tmp_path):
    r = FakeReader()
    d = dash(tmp_path, r)
    n = len(r.calls)
    r.is_changed = False
    d.refresh()
    assert len(r.calls) == n
    d.refresh(force=True)
    assert len(r.calls) == n + 1


def test_working_card(app, tmp_path):
    d = dash(tmp_path, FakeReader([entry("10:00", "earlier")]))
    d.show()
    d.set_working("open spotify")
    assert "Working on it…" in text(d.cards[0]) and "open spotify" in text(d.cards[0])
    d.set_working(None)
    assert all("Working on it…" not in text(c) for c in d.cards) and len(d.cards) == 1
    d.hide()


@pytest.mark.parametrize("chosen, shown, hidden", [
    ("the AI", "chosen by the AI", "from your question"),
    ("your question", "from your question", "chosen by the AI"),
    ("you", None, "chosen by the AI"),
])
def test_chosen_labels(app, tmp_path, chosen, shown, hidden):
    d = dash(tmp_path, FakeReader([entry("10:00", "x", [act(chosen=chosen)])]))
    t = text(d.cards[0])
    assert (shown is None or shown in t) and hidden not in t
    if shown is None:
        assert "from your question" not in t


@pytest.mark.parametrize("outcome, words", [
    ("confirmed", "after you said yes"), ("clicked", "after your click"), ("declined", "you said no"),
    ("click-refused", "you refused the click"), ("failed", "failed"), ("blocked", "blocked by the safety rules"),
    ("rejected", "rejected"), ("stopped", "stopped"),
])
def test_outcome_words(app, tmp_path, outcome, words):
    d = dash(tmp_path, FakeReader([entry("10:00", "x", [act(outcome)])]))
    assert words in text(d.cards[0])


def test_card_expands(app, tmp_path):
    d = dash(tmp_path, FakeReader([entry("10:00", "x", [act(detail="Volume is now 40%.")])]))
    c = d.cards[0]
    assert "Volume is now 40%." not in text(c) and not c.expanded
    c.toggle()
    assert c.expanded and "Volume is now 40%." in text(c)
    QTest.mouseClick(c, Qt.LeftButton)
    assert not c.expanded


def test_geometry_saved_and_restored(app, tmp_path):
    d = dash(tmp_path, FakeReader())
    d.show()
    d.resize(QSize(1000, 700))
    d.move(QPoint(40, 50))
    d.close()
    d2 = dash(tmp_path, FakeReader())
    assert d2.size() == QSize(1000, 700) and d2.pos() == QPoint(40, 50)


def test_default_size(app, tmp_path):
    d = dash(tmp_path, FakeReader())
    assert d.size() == QSize(920, 620) and d.minimumSize() == QSize(720, 480)
    assert d.windowTitle() == "JARVIS"


def test_today_rolls_over(app, tmp_path):
    now = {"d": D}
    d = dash(tmp_path, FakeReader(), today=lambda: now["d"])
    now["d"] = D + timedelta(days=1)
    d.refresh(force=True)
    assert d.day == D + timedelta(days=1)
    d.show_day(D)                                     # looking at a past day: it stays
    now["d"] = D + timedelta(days=2)
    d.refresh(force=True)
    assert d.day == D


def test_long_text_stays_compact(app, tmp_path):
    d = dash(tmp_path, FakeReader([entry("10:00", "q", answer="word " * 400)]))
    c = d.cards[0]
    assert c.answer_label.text().endswith("…") and len(c.answer_label.text()) <= 320
    c.toggle()
    assert len(c.answer_label.text()) > 1900


def test_notification_and_orphan_cards(app, tmp_path):
    d = dash(tmp_path, FakeReader([
        entry("11:00", "Heads up: the internet stopped answering.", kind="notification", channel="n8n", answer=""),
        entry("10:00", "(no request recorded)", [act()], kind="orphan", channel="", answer=""),
    ]))
    assert "Heads up" in text(d.cards[0]) and "(no request recorded)" in text(d.cards[1])


def test_header_says_today(app, tmp_path):
    d = dash(tmp_path, FakeReader())
    assert d.date_label.text() == "Today, Friday 11 December"
    d.show_day(D - timedelta(days=1))
    assert d.date_label.text() == "Thursday 10 December"


def test_esc_hides(app, tmp_path):
    d = dash(tmp_path, FakeReader())
    d.show()
    QTest.keyClick(d, Qt.Key_Escape)
    assert not d.isVisible()


# ---------------------------------------------------------------- final review fixes

def test_long_summary_is_trimmed_until_expanded(app, tmp_path):
    long = "Type this into Notepad: " + "x" * 480
    d = dash(tmp_path, FakeReader([entry("10:00", "q", [act(summary=long)])]))
    c = d.cards[0]
    shown = [l.text() for l in c.findChildren(QLabel) if l.text().startswith("Type this")]
    assert len(shown[0]) <= 90 and shown[0].endswith("…")
    c.toggle()
    shown = [l.text() for l in c.findChildren(QLabel) if l.text().startswith("Type this")]
    assert shown[0] == long


def test_no_rebuild_while_hidden(app, tmp_path):
    d = dash(tmp_path, FakeReader([entry("10:00", "x")]))
    d.hide()
    calls = []
    real = d._rebuild
    d._rebuild = lambda: calls.append(1) or real()
    d.set_working("open spotify")
    d.set_working(None)
    d.set_working("again")
    assert calls == []
    d.show()
    assert calls == [1] and d.cards[0].entry is None
    d.hide()


def test_expanded_card_stays_open_when_new_data_arrives(app, tmp_path):
    r = FakeReader([entry("10:00", "x", [act(detail="why it failed")])])
    d = dash(tmp_path, r)
    d.cards[0].toggle()
    r.entries = [entry("11:00", "new one"), entry("10:00", "x", [act(detail="why it failed")])]
    d.refresh(force=True)
    assert not d.cards[0].expanded and d.cards[1].expanded and "why it failed" in text(d.cards[1])


# ---------------------------------------------------------------- sections

def test_sections_switch(app, tmp_path):
    from PySide6.QtWidgets import QWidget
    from ui.dashboard import glyph
    d = dash(tmp_path, FakeReader())
    page = QWidget()
    button = d.add_section("Settings", page, glyph("check"))
    assert d.section == "Activity" and d.stack.currentWidget() is d.activity_page
    button.click()
    assert d.section == "Settings" and d.stack.currentWidget() is page and not d.activity_button.isChecked()
    day = d.day
    QTest.keyClick(d, Qt.Key_Left)
    assert d.day == day                               # arrows change the day only on Activity
    d.show_section("Activity")
    assert d.stack.currentWidget() is d.activity_page and d.activity_button.isChecked()
    QTest.keyClick(d, Qt.Key_Left)
    assert d.day == day - timedelta(days=1)
