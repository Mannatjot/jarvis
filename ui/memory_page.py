"""The dashboard's Memory page: what JARVIS remembers about you, to look through, correct, forget and add.

Its own connection to the same memory file (data/memory.db); the assistant reads the memory fresh for
every request, so a change here applies to the next one. Forgetting always asks first. Edits and
additions go through MemoryStore, so its checks apply (no passwords or codes, not empty, not too long).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from memory.database import Item, MemoryRefused, MemoryStore
from ui import theme
from ui.hud import BODY, DISPLAY, font
from ui.settings_page import _STYLE, _Combo

log = logging.getLogger(__name__)

GROUPS = [("preference", "Preferences"), ("fact", "Facts"), ("task", "Current tasks"), ("place", "Places"),
          ("command", "Your commands")]
EMPTY = "JARVIS doesn't remember anything about you yet. Say “Jarvis, remember that I …”, or add something below."

_EXTRA = f"""
QFrame#row {{ background: rgba(12,31,51,0.65); border: 1px solid {theme.LINE.name()}; border-radius: 8px; }}
QPushButton#small, QPushButton#forget {{ background: transparent; border: 1px solid {theme.LINE.name()}; border-radius: 6px;
                     padding: 3px 10px; color: {theme.TEXT.name()}; }}
QPushButton#small:hover {{ border-color: {theme.ELECTRIC.name()}; }}
QPushButton#forget:hover {{ border-color: {theme.DANGER.name()}; color: {theme.DANGER.name()}; }}
QLabel#ai {{ color: {theme.GOLD.name()}; }}
"""


def _shown(it: Item) -> str:
    if it.kind == "place":
        return f"{it.name}  →  {it.target}"
    if it.kind == "command":
        return f"When you say “{it.name}”  →  {it.text}"
    return it.text


def _editable(it: Item) -> str:
    return it.target if it.kind == "place" else it.text


class MemoryRow(QFrame):
    def __init__(self, page: "MemoryPage", it: Item):
        super().__init__(objectName="row")
        self.page = page
        self.item = it
        self.item_id = it.id
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 8, 10, 8)
        box.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.text_label = QLabel(_shown(it))
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setWordWrap(True)
        self.text_label.setFont(font(BODY, 10))
        by_ai = it.source in ("ai", "llm")        # tools/memory_tools.py saves the AI's as "ai"
        who = QLabel("noticed by the AI" if by_ai else "from you", objectName="ai" if by_ai else "help")
        who.setFont(font(BODY, 9))
        who.setToolTip("Saved after you said yes" if by_ai else "You told JARVIS")
        when = QLabel((it.updated or it.created)[:10], objectName="help")
        when.setFont(font(BODY, 9))
        self.edit_button = QPushButton("Edit", objectName="small")
        self.forget_button = QPushButton("Forget", objectName="forget")
        self.edit_button.setAccessibleName(f"Edit: {_shown(it)}")
        self.forget_button.setAccessibleName(f"Forget: {_shown(it)}")
        top.addWidget(self.text_label, 1)
        top.addWidget(who)
        top.addWidget(when)
        top.addWidget(self.edit_button)
        top.addWidget(self.forget_button)
        box.addLayout(top)

        edit = QHBoxLayout()
        edit.setSpacing(8)
        self.editor = QLineEdit()
        self.save_button = QPushButton("Save", objectName="small")
        self.cancel_button = QPushButton("Cancel", objectName="small")
        edit.addWidget(self.editor, 1)
        edit.addWidget(self.save_button)
        edit.addWidget(self.cancel_button)
        self._edit_row = QWidget()
        self._edit_row.setLayout(edit)
        self._edit_row.hide()
        box.addWidget(self._edit_row)
        self.error = QLabel(objectName="error")
        self.error.setWordWrap(True)
        self.error.setFont(font(BODY, 9))
        self.error.hide()
        box.addWidget(self.error)

        self.edit_button.clicked.connect(self.start_edit)
        self.cancel_button.clicked.connect(self._stop_edit)
        self.save_button.clicked.connect(lambda: page._save(self))
        self.editor.returnPressed.connect(lambda: page._save(self))
        self.forget_button.clicked.connect(lambda: page._forget(self))

    def matches(self, query: str) -> bool:
        q = query.strip().lower()
        it = self.item
        return not q or q in f"{it.name} {it.text} {it.target}".lower()

    def start_edit(self) -> None:
        self.editor.setText(_editable(self.item))
        self._edit_row.show()
        self.error.hide()
        self.editor.setFocus()
        self.editor.selectAll()

    def _stop_edit(self) -> None:
        self._edit_row.hide()
        self.error.hide()


class MemoryPage(QWidget):
    def __init__(self, open_store: Callable[[], MemoryStore], enabled: bool, ask: Callable[[str], bool]):
        super().__init__()
        self._open_store = open_store
        self.enabled = enabled
        self.ask = ask
        self.store: MemoryStore | None = None
        self.rows: dict[int, MemoryRow] = {}
        self._heads: dict[str, QLabel] = {}
        self.setStyleSheet(_STYLE + _EXTRA)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        title = QLabel("Memory", objectName="heading")
        title.setFont(font(DISPLAY, 16, QFont.DemiBold, spacing=0.5))
        outer.addWidget(title)
        intro = QLabel("What JARVIS remembers about you. It is kept only on this PC, and the AI sees it with every "
                       "request. Passwords and codes are never kept.", objectName="help")
        intro.setWordWrap(True)
        intro.setFont(font(BODY, 9.5))
        outer.addWidget(intro)
        self.off_label = QLabel("Memory is switched off: enabled = false under [memory] in "
                                "config/local_settings.toml.", objectName="problem")
        self.off_label.hide()
        outer.addWidget(self.off_label)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search what JARVIS remembers")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _: self._filter())
        outer.addWidget(self.search)
        self.notice_label = QLabel(objectName="help")
        self.notice_label.setFont(font(BODY, 9.5))
        self.notice_label.hide()
        outer.addWidget(self.notice_label)
        self.empty_label = QLabel(objectName="help")
        self.empty_label.setWordWrap(True)
        self.empty_label.setFont(font(BODY, 10))
        outer.addWidget(self.empty_label)

        self._body = QWidget()
        self._box = QVBoxLayout(self._body)
        self._box.setContentsMargins(0, 0, 12, 12)
        self._box.setSpacing(6)
        for kind, label in GROUPS:
            head = QLabel(label, objectName="heading")
            head.setFont(font(DISPLAY, 11.5, QFont.DemiBold, spacing=0.4))
            head.setContentsMargins(0, 8, 0, 0)
            self._heads[kind] = head
            self._box.addWidget(head)
        self._box.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self._body)
        outer.addWidget(scroll, 1)

        add = QHBoxLayout()
        add.setSpacing(8)
        self.add_kind = _Combo()
        for kind, label in (("preference", "Preference"), ("fact", "Fact"), ("task", "Current task")):
            self.add_kind.addItem(label, kind)
        self.add_text = QLineEdit()
        self.add_text.setPlaceholderText("Something JARVIS should remember, in your own words")
        self.add_button = QPushButton("Add")
        self.add_button.clicked.connect(self._add)
        self.add_text.returnPressed.connect(self._add)
        add.addWidget(self.add_kind)
        add.addWidget(self.add_text, 1)
        add.addWidget(self.add_button)
        outer.addLayout(add)
        self.add_error = QLabel(objectName="error")
        self.add_error.setWordWrap(True)
        self.add_error.setFont(font(BODY, 9))
        self.add_error.hide()
        outer.addWidget(self.add_error)
        self.reload()

    # ---------------------------------------------------------------- showing

    def reload(self) -> None:
        for row in self.rows.values():
            self._box.removeWidget(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()
        self.rows = {}
        on = self.enabled
        self.off_label.setVisible(not on)
        for w in (self.search, self.add_kind, self.add_text, self.add_button):
            w.setEnabled(on)
        if not on:
            for head in self._heads.values():
                head.hide()
            self.empty_label.hide()
            return
        try:
            if self.store is None:
                self.store = self._open_store()
            items = self.store.items()
        except Exception as e:
            log.exception("memory not read")
            self._note(f"The memory couldn't be read: {e}")
            items = []
        for kind, _ in GROUPS:
            at = self._box.indexOf(self._heads[kind]) + 1
            for it in [i for i in items if i.kind == kind]:
                row = MemoryRow(self, it)
                self._box.insertWidget(at, row)
                at += 1
                self.rows[it.id] = row
        self._filter()

    def _filter(self) -> None:
        q = self.search.text()
        shown = 0
        for kind, _ in GROUPS:
            n = 0
            for row in self.rows.values():
                if row.item.kind == kind:
                    visible = row.matches(q)
                    row.setVisible(visible)
                    n += visible
            self._heads[kind].setVisible(n > 0)
            shown += n
        if shown:
            self.empty_label.hide()
        else:
            self.empty_label.setText(f"Nothing matches “{q.strip()}”." if q.strip() else EMPTY)
            self.empty_label.show()

    # ---------------------------------------------------------------- changing

    def _note(self, text: str) -> None:
        self.notice_label.setText(text)
        self.notice_label.setVisible(bool(text))

    def _save(self, row: MemoryRow) -> None:
        text = row.editor.text()
        try:
            self.store.update(row.item_id, text)
        except sqlite3.Error as e:                 # locked for too long, read-only, damaged: say so
            self._note(f"Couldn't save the change: {e}")
            return
        except MemoryRefused as e:
            if self.store.get(row.item_id) is None:            # forgotten meanwhile (by voice)
                self._note("That was already forgotten, so there was nothing to change.")
                self.reload()
                return
            row.error.setText(str(e))
            row.error.show()
            return
        self._note("Saved. JARVIS uses it from the next request.")
        self.reload()

    def _forget(self, row: MemoryRow) -> None:
        shown = _shown(row.item)
        if not self.ask(f"Forget “{shown}”?\n\nThis can't be undone."):
            return
        try:
            gone = self.store.remove(row.item_id)
        except sqlite3.Error as e:
            self._note(f"Couldn't forget it: {e}")
            return
        if gone is None:
            self._note("That was already forgotten.")
        else:
            self._note(f"Forgotten: {shown}")
        self.reload()

    def _add(self) -> None:
        text = self.add_text.text()
        if not text.strip() or self.store is None:
            return
        try:
            it = self.store.add(text, self.add_kind.currentData(), source="user")
        except sqlite3.Error as e:
            self._note(f"Couldn't remember it: {e}")
            return
        except MemoryRefused as e:
            self.add_error.setText(str(e))
            self.add_error.show()
            return
        self.add_error.hide()
        self.add_text.clear()
        self._note(f"Remembered: {it.text}")
        self.reload()
