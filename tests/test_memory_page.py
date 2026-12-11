"""The dashboard's Memory page: see, search, correct, forget (after a Yes) and add what JARVIS remembers."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from memory.database import MemoryStore
from ui.memory_page import MemoryPage


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def make(tmp_path, answer=True, enabled=True, fill=True):
    db = tmp_path / "memory.db"
    store = MemoryStore(db)
    if fill:
        store.add("I like jazz", "preference")
        store.add("My sister is called Asha", "fact", source="ai")
        store.add("Finishing the thesis this month", "task")
        store.save_place("projects", r"E:\Projects")
        store.add_command("good night", "turn the volume to 10 and lock the PC")
    asked = []
    page = MemoryPage(lambda: MemoryStore(db), enabled, lambda q: asked.append(q) or answer)
    return page, store, asked


def texts(w):
    return " ".join(l.text() for l in w.findChildren(QLabel) if l.isVisibleTo(w))


def test_groups_and_sources(app, tmp_path):
    p, store, _ = make(tmp_path)
    t = texts(p)
    for words in ("Preferences", "Facts", "Current tasks", "Places", "Your commands", "I like jazz",
                  "My sister is called Asha", r"E:\Projects", "good night", "lock the PC"):
        assert words in t, words
    asha = next(r for r in p.rows.values() if "Asha" in r.text_label.text())
    assert "noticed by the AI" in texts(asha)
    jazz = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    assert "you" in texts(jazz) and "noticed by the AI" not in texts(jazz)


def test_empty_text(app, tmp_path):
    p, _, _ = make(tmp_path, fill=False)
    assert p.empty_label.isVisibleTo(p) and "doesn't remember anything" in p.empty_label.text()


def test_search_filters(app, tmp_path):
    p, _, _ = make(tmp_path)
    p.search.setText("jazz")
    visible = [r for r in p.rows.values() if r.isVisibleTo(p)]
    assert len(visible) == 1 and "jazz" in visible[0].text_label.text()
    p.search.setText("zebra")
    assert not any(r.isVisibleTo(p) for r in p.rows.values())
    assert p.empty_label.text() == "Nothing matches “zebra”."
    p.search.setText("")
    assert all(r.isVisibleTo(p) for r in p.rows.values())


def test_edit_saves(app, tmp_path):
    p, store, _ = make(tmp_path)
    row = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    row.start_edit()
    assert row.editor.isVisibleTo(p) and row.editor.text() == "I like jazz"
    row.editor.setText("I like jazz and blues")
    row.save_button.click()
    assert store.get(row.item_id).text == "I like jazz and blues"
    row = p.rows[row.item_id]
    assert "blues" in row.text_label.text() and not row.editor.isVisibleTo(p)


def test_edit_place_changes_its_target(app, tmp_path):
    p, store, _ = make(tmp_path)
    row = next(r for r in p.rows.values() if "Projects" in r.text_label.text())
    row.start_edit()
    assert row.editor.text() == r"E:\Projects"
    row.editor.setText(r"D:\Work")
    row.save_button.click()
    assert store.place("projects").target == r"D:\Work"


def test_edit_refuses_secret(app, tmp_path):
    p, store, _ = make(tmp_path)
    row = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    row.start_edit()
    row.editor.setText("my PIN is 4821")
    row.save_button.click()
    assert store.get(row.item_id).text == "I like jazz"
    assert row.error.isVisibleTo(p) and row.error.text()


def test_cancel_edit(app, tmp_path):
    p, store, _ = make(tmp_path)
    row = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    row.start_edit()
    row.editor.setText("something else")
    row.cancel_button.click()
    assert store.get(row.item_id).text == "I like jazz" and not row.editor.isVisibleTo(p)


def test_edit_of_removed_item(app, tmp_path):
    p, store, _ = make(tmp_path)
    row = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    store.remove(row.item_id)                       # JARVIS forgot it meanwhile (voice)
    row.start_edit()
    row.editor.setText("I like rock")
    row.save_button.click()
    assert row.item_id not in p.rows and "already" in p.notice_label.text()


def test_forget_asks_first(app, tmp_path):
    p, store, asked = make(tmp_path, answer=False)
    row = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    row.forget_button.click()
    assert asked and "I like jazz" in asked[0] and "can't be undone" in asked[0]
    assert store.get(row.item_id) is not None
    p.ask = lambda q: True
    p.rows[row.item_id].forget_button.click()
    assert store.get(row.item_id) is None and row.item_id not in p.rows


def test_add(app, tmp_path):
    p, store, _ = make(tmp_path, fill=False)
    p.add_kind.setCurrentIndex(p.add_kind.findData("preference"))
    p.add_text.setText("I prefer short answers")
    p.add_button.click()
    assert [i.text for i in store.items("preference")] == ["I prefer short answers"]
    assert store.items("preference")[0].source == "user" and p.add_text.text() == ""
    assert "short answers" in texts(p)
    p.add_text.setText("my password is hunter2")
    p.add_button.click()
    assert len(store.items()) == 1 and p.add_error.isVisibleTo(p)
    p.add_text.setText("   ")
    p.add_button.click()
    assert len(store.items()) == 1


def test_memory_off(app, tmp_path):
    opened = []
    p = MemoryPage(lambda: opened.append(1), False, lambda q: True)
    p.reload()
    assert opened == [] and p.off_label.isVisibleTo(p) and not p.add_button.isEnabled()


def test_many_long_items(app, tmp_path):
    db = tmp_path / "memory.db"
    store = MemoryStore(db)
    for i in range(200):
        store.add(f"fact {i} " + "word " * 90, "fact")
    p = MemoryPage(lambda: MemoryStore(db), True, lambda q: True)
    assert len(p.rows) == 200 and all(r.text_label.wordWrap() for r in p.rows.values())


def test_reload_shows_new_items(app, tmp_path):
    p, store, _ = make(tmp_path)
    store.add("I drink tea", "preference")
    p.reload()
    assert "I drink tea" in texts(p)


# ---------------------------------------------------------------- final review fixes

def test_items_the_ai_saved_say_so(app, tmp_path):
    db = tmp_path / "memory.db"
    store = MemoryStore(db)
    store.add("I like tea", "preference", source="ai")            # what tools/memory_tools.py stores
    store.save_place("music", r"D:\Music", source="ai")
    p = MemoryPage(lambda: MemoryStore(db), True, lambda q: True)
    assert all("noticed by the AI" in texts(r) for r in p.rows.values())


def test_too_long_is_refused_not_cut(app, tmp_path):
    p, store, _ = make(tmp_path)
    row = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    row.start_edit()
    row.editor.setText("a" * 600)
    row.save_button.click()
    assert store.get(row.item_id).text == "I like jazz" and "too long" in row.error.text()
    p.add_text.setText("b" * 600)
    p.add_button.click()
    assert "too long" in p.add_error.text() and not any("bbb" in i.text for i in store.items())


@pytest.mark.parametrize("action", ["edit", "forget", "add"])
def test_database_errors_are_shown(app, tmp_path, monkeypatch, action):
    import sqlite3
    p, store, _ = make(tmp_path)

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    for name in ("update", "remove", "add"):
        monkeypatch.setattr(p.store, name, locked)
    row = next(r for r in p.rows.values() if "jazz" in r.text_label.text())
    if action == "edit":
        row.start_edit()
        row.editor.setText("I like rock")
        row.save_button.click()
    elif action == "forget":
        row.forget_button.click()
    else:
        p.add_text.setText("I like tea")
        p.add_button.click()
    assert "couldn't" in p.notice_label.text().lower() and "locked" in p.notice_label.text()


def test_memory_off_message_points_to_the_file(app, tmp_path):
    p = MemoryPage(lambda: None, False, lambda q: True)
    assert "local_settings.toml" in p.off_label.text() and "Settings," not in p.off_label.text()
