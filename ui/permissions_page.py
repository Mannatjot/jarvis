"""The dashboard's Permissions page: what JARVIS may do on your PC, and making it stricter.

Every action in config/permissions.py, in plain words, with how it runs as built. Each can be made
stricter (ask first, need a click, never) or kept from the AI; never looser. The rules are saved to
data/permissions.json and apply to the next request (security/tighter_rules.py).
"""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QCheckBox, QFrame, QGridLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from config.permissions import TOOL_POLICY, Policy, Risk
from security.tighter_rules import TighterRules
from ui import theme
from ui.hud import BODY, DISPLAY, font
from ui.settings_page import _STYLE, _Combo

log = logging.getLogger(__name__)

WORDS = {Risk.SAFE: "Runs straight away", Risk.CONFIRM: "Asks you first", Risk.MANUAL: "Needs a click",
         Risk.FORBIDDEN: "Never"}
_ORDER = [Risk.SAFE, Risk.CONFIRM, Risk.MANUAL, Risk.FORBIDDEN]

APPS, DESK, BROWSER, MEMORY, N8N, OWN = ("Apps, music and sound", "Windows, files and the web", "JARVIS's browser",
                                         "Memory", "n8n", "Keys, windows and power")
LABELS: dict[str, tuple[str, str]] = {
    "open_app": (APPS, "Open an app or game"),
    "play": (APPS, "Play music or a video"),
    "media_control": (APPS, "Pause, resume or skip music"),
    "now_playing": (APPS, "Say what's playing"),
    "get_volume": (APPS, "Tell you the volume"),
    "set_volume": (APPS, "Set the volume"),
    "change_volume": (APPS, "Turn the volume up or down"),
    "mute": (APPS, "Mute or unmute"),
    "set_timer": (APPS, "Set a timer"),
    "list_timers": (APPS, "List timers"),
    "cancel_timers": (APPS, "Cancel timers"),
    "screenshot": (APPS, "Take a screenshot"),
    "system_status": (DESK, "Check RAM, CPU, GPU, battery, disks and running apps"),
    "open_folder": (DESK, "Open a folder"),
    "open_path": (DESK, "Open a file or program"),
    "open_website": (DESK, "Open a website in your browser"),
    "web_search": (DESK, "Search the web"),
    "switch_to": (DESK, "Switch to a window"),
    "list_windows": (DESK, "List open windows"),
    "read_screen": (DESK, "Read what's in a window"),
    "click_control": (DESK, "Click a button in a window"),
    "scroll": (DESK, "Scroll a window"),
    "browser_search": (BROWSER, "Search in JARVIS's browser"),
    "browser_open": (BROWSER, "Open a page"),
    "browser_read": (BROWSER, "Read a page"),
    "browser_elements": (BROWSER, "List a page's buttons and fields"),
    "browser_click": (BROWSER, "Click on a page"),
    "browser_fill": (BROWSER, "Type into a field on a page"),
    "browser_back": (BROWSER, "Go back a page"),
    "browser_tabs": (BROWSER, "Switch or close tabs"),
    "browser_download": (BROWSER, "Download a file"),
    "remember": (MEMORY, "Remember what you tell it"),
    "remember_place": (MEMORY, "Remember a place you name"),
    "save_memory": (MEMORY, "Save something it noticed about you"),
    "save_place": (MEMORY, "Save a place it noticed"),
    "add_command": (MEMORY, "Add a standing rule"),
    "list_memories": (MEMORY, "List what it remembers"),
    "recall": (MEMORY, "Look up past conversations"),
    "open_place": (MEMORY, "Open a saved place"),
    "forget_memory": (MEMORY, "Forget something"),
    "update_memory": (MEMORY, "Correct a memory"),
    "list_workflows": (N8N, "List the n8n workflows"),
    "run_workflow": (N8N, "Run an n8n workflow (each one's own level is below)"),
    "window_control": (OWN, "Minimise, maximise or restore a window"),
    "close_window": (OWN, "Close a window"),
    "close_app": (OWN, "Close an app"),
    "show_desktop": (OWN, "Show the desktop"),
    "type_text": (OWN, "Type text for you"),
    "press_keys": (OWN, "Press keys for you"),
    "mouse": (OWN, "Move or click the mouse"),
    "lock_pc": (OWN, "Lock the PC"),
    "power": (OWN, "Shut down, restart, sleep or sign out"),
    "cancel_shutdown": (OWN, "Cancel a shutdown"),
}
_GROUPS = [APPS, DESK, BROWSER, MEMORY, N8N, OWN]
_WORKFLOW_RISK = {"safe": Risk.SAFE, "confirm": Risk.CONFIRM, "manual": Risk.MANUAL}


class PermissionsPage(QWidget):
    def __init__(self, rules: TighterRules, policy: dict[str, Policy] = TOOL_POLICY, workflows: dict | None = None):
        super().__init__()
        self.rules = rules
        self.policy = policy
        self._loading = False
        self.rows: dict[str, tuple[_Combo, QCheckBox]] = {}
        self.setStyleSheet(_STYLE + f"""
QCheckBox:disabled {{ color: {theme.DIM.name()}; }}
QCheckBox::indicator:disabled {{ border-color: {theme.LINE.name()}; background: transparent; }}
QComboBox[tightened="true"] {{ color: {theme.GOLD.name()}; border-color: rgba(242,184,75,0.6); }}
""")
        if workflows is None:
            try:
                from integrations.n8n import load_catalog
                workflows = load_catalog()
            except Exception as e:                  # the list is information only
                log.warning("couldn't read the n8n workflow list: %s", e)
                workflows = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        title = QLabel("Permissions", objectName="heading")
        title.setFont(font(DISPLAY, 16, QFont.DemiBold, spacing=0.5))
        outer.addWidget(title)
        intro = QLabel("What JARVIS may do on your PC. You can make any action stricter, never looser. Checks made "
                       "at the moment still come on top: a Delete, Send or Buy button, opening a program, or a "
                       "password field always needs your click or is blocked.", objectName="help")
        intro.setWordWrap(True)
        intro.setFont(font(BODY, 9.5))
        outer.addWidget(intro)
        self.problem_label = QLabel(objectName="problem")
        self.problem_label.setWordWrap(True)
        self.problem_label.hide()
        outer.addWidget(self.problem_label)
        self.saved_label = QLabel(objectName="help")
        self.saved_label.setFont(font(BODY, 9.5))
        outer.addWidget(self.saved_label)

        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(0, 0, 12, 12)
        box.setSpacing(14)
        for group in _GROUPS:
            grid = self._group(box, group)
            for tool, (g, words) in LABELS.items():
                if g == group and tool in policy:
                    self._row(grid, tool, words)
            if group == N8N and workflows:
                r = grid.rowCount()
                head = QLabel("Each workflow", objectName="help")
                head.setFont(font(BODY, 9))
                grid.addWidget(head, r, 0, 1, 3)
                for wf in workflows.values():
                    r = grid.rowCount()
                    name = QLabel(wf.title.removeprefix("JARVIS ").strip())
                    name.setFont(font(BODY, 9.5))
                    level = QLabel(WORDS[_WORKFLOW_RISK.get(wf.risk, Risk.CONFIRM)], objectName="help")
                    level.setFont(font(BODY, 9.5))
                    grid.addWidget(name, r, 0)
                    grid.addWidget(level, r, 1)
        box.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self.reload()

    def _group(self, box: QVBoxLayout, name: str) -> QGridLayout:
        head = QLabel(name, objectName="heading")
        head.setFont(font(DISPLAY, 11.5, QFont.DemiBold, spacing=0.4))
        frame = QFrame(objectName="group")
        grid = QGridLayout(frame)
        grid.setContentsMargins(16, 10, 16, 10)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        grid.setColumnMinimumWidth(0, 300)
        grid.setColumnStretch(2, 1)
        box.addWidget(head)
        box.addWidget(frame)
        return grid

    def _row(self, grid: QGridLayout, tool: str, words: str) -> None:
        p = self.policy[tool]
        r = grid.rowCount()
        name = QLabel(words)
        name.setFont(font(BODY, 10))
        combo = _Combo()
        combo.setFocusPolicy(Qt.StrongFocus)
        combo.addItem(f"As built: {WORDS[p.risk]}", None)
        for level in _ORDER[_ORDER.index(p.risk) + 1:]:
            combo.addItem(WORDS[level], level.value)
        combo.setAccessibleName(f"How JARVIS may: {words}")
        ai = QCheckBox("The AI may choose it" if p.llm else "Only you can start it")
        if not p.llm:
            ai.setEnabled(False)
            ai.setToolTip("As built, only your own direct commands can do this.")
        combo.currentIndexChanged.connect(lambda _=0, c=combo: (self._mark(c), self._save()))
        ai.toggled.connect(lambda _=False: self._save())
        name.setBuddy(combo)
        grid.addWidget(name, r, 0)
        grid.addWidget(combo, r, 1)
        grid.addWidget(ai, r, 2)
        self.rows[tool] = (combo, ai)

    @staticmethod
    def _mark(combo: _Combo) -> None:
        """Rows you made stricter stand out (gold)."""
        combo.setProperty("tightened", bool(combo.currentData()))
        combo.style().unpolish(combo)
        combo.style().polish(combo)

    def reload(self) -> None:
        """Show the rules as the file has them now."""
        levels, ai_off = self.rules.snapshot()
        self._loading = True
        try:
            for tool, (combo, ai) in self.rows.items():
                level = levels.get(tool)
                i = combo.findData(level.value) if level is not None else 0
                combo.setCurrentIndex(max(0, i))
                self._mark(combo)
                ai.setChecked(self.policy[tool].llm and tool not in ai_off)
        finally:
            self._loading = False
        self._show_problem()

    def _show_problem(self) -> None:
        text = self.rules.problem
        if text and not self.rules.loaded_ok:     # this screen never saw your rules: say what a change does
            text += " The screen can't show your earlier rules; any change here replaces them all."
        self.problem_label.setText(text)
        self.problem_label.setVisible(bool(text))

    def _save(self) -> None:
        if self._loading:
            return
        levels: dict[str, Risk] = {}
        ai_off: set[str] = set()
        for tool, (combo, ai) in self.rows.items():
            if combo.currentData():
                levels[tool] = Risk(combo.currentData())
            if self.policy[tool].llm and not ai.isChecked():
                ai_off.add(tool)
        for attempt in range(5):                  # JARVIS may be reading it at this very moment
            try:
                self.rules.save(levels, ai_off)
                break
            except PermissionError:
                if attempt < 4:
                    time.sleep(0.05)
                    continue
                self.saved_label.setText("Couldn't save: the rules file is in use. Nothing changed; try again.")
                self.reload()                     # show what is really in force
                return
            except OSError as e:
                self.saved_label.setText(f"Couldn't save: {e}. Nothing changed.")
                self.reload()
                return
        self.saved_label.setText("Saved. It applies to the next request.")
        self._show_problem()
