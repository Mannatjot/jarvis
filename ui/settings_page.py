"""The dashboard's Settings page: the everyday settings, in plain words.

Each change is checked against the settings model, then saved to config/local_settings.toml (comments
kept). Some apply at once (wake word, microphone, hide-after, Start with Windows); the rest after a
restart, or, for the n8n ones, after "Update n8n". Safety switches, addresses, ports, the AI model and
its tuning are deliberately not here: they stay in the file.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from config.local_update import set_local
from config.settings import DEFAULT_FILE, ROOT, Settings, SettingsError, load_settings
from ui import theme
from ui.hud import BODY, DISPLAY, font

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Field:
    group: str
    section: str
    key: str
    label: str
    help: str
    kind: str                       # bool, choice, number, text, time
    applies: str                    # now, restart, n8n
    choices: tuple[tuple[str, object], ...] = ()
    low: float = 0
    high: float = 0
    step: float = 1
    unit: str = ""

    @property
    def id(self) -> str:
        return f"{self.section}.{self.key}"


FIELDS: list[Field] = [
    Field("Voice", "voice", "wake_enabled", "Wake word",
          "Say “Jarvis, …” to start. Off: use the tray icon or Ctrl+Alt+J.", "bool", "now"),
    Field("Voice", "voice", "input_device", "Microphone", "", "choice", "now"),
    Field("Voice", "voice", "whisper_model", "Speech recognition",
          "Faster understands you sooner, and makes a few more mistakes.", "choice", "restart",
          (("More accurate", "small"), ("Faster", "base"))),
    Field("Voice", "voice", "tts_speed", "Speaking speed", "1.0 is normal; higher is faster.", "number", "restart",
          low=0.7, high=1.5, step=0.1),
    Field("Voice", "voice", "follow_up", "Keep listening after an answer",
          "For a follow-up without saying “Jarvis” again. 0 = off.", "number", "restart", low=0, high=10, unit=" s"),
    Field("Voice", "voice", "earcons", "Beeps when listening starts and stops", "", "bool", "restart"),
    Field("The orb", "ui", "hide_after", "Hide the orb after", "Seconds of nothing happening.", "number", "now",
          low=3, high=120, unit=" s"),
    Field("The orb", "ui", "avatar_size", "Orb size", "", "choice", "restart",
          (("Small", 72), ("Normal", 96), ("Large", 128))),
    Field("The orb", "ui", "speak_typed_replies", "Speak answers to typed commands",
          "Off: typed commands get a written answer only.", "bool", "restart"),
    Field("The orb", "startup", "enabled", "Start with Windows", "JARVIS starts in the tray when you sign in.",
          "bool", "now"),
    Field("Your place and alerts", "n8n", "home_place", "Home city", "For the weather and the briefing.",
          "text", "n8n"),
    Field("Your place and alerts", "n8n", "briefing_time", "Daily spoken briefing at",
          "A time like 07:30. Empty = off (you can still say “brief me”).", "time", "n8n"),
    Field("Your place and alerts", "n8n", "mail_alerts", "Tell me about important new mail",
          "Once Google is connected.", "bool", "n8n"),
    Field("Your place and alerts", "n8n", "event_reminder_minutes", "Remind me before calendar events",
          "Minutes before. 0 = off.", "number", "n8n", low=0, high=60, unit=" min"),
    Field("Your place and alerts", "n8n", "phone", "Also send alerts to my phone",
          "Needs the free ntfy app; Update n8n prints the topic to subscribe to.", "bool", "n8n"),
    Field("History", "memory", "log_conversations", "Keep a history of conversations",
          "For the dashboard and “what did we do yesterday”. Passwords and codes are hidden.", "bool", "restart"),
    Field("JARVIS's browser", "browser", "browser", "Browser",
          "JARVIS uses its own separate profile, never yours.", "choice", "restart",
          (("Brave", "brave"), ("Chrome", "chrome"), ("Edge", "edge"))),
    Field("JARVIS's browser", "browser", "show_window", "Show the browser while JARVIS uses it", "", "bool", "restart"),
]

DEFAULT_MIC = "Windows default"


class SettingsActions(Protocol):
    def set_wake(self, on: bool) -> None: ...
    def set_mic(self, device: str | None) -> None: ...
    def microphones(self) -> list[str]: ...
    def autostart(self) -> bool: ...
    def set_autostart(self, on: bool) -> None: ...
    def set_hide_after(self, seconds: float) -> None: ...
    def restart(self) -> None: ...
    def running(self) -> Settings: ...


def run_n8n_setup() -> tuple[bool, str]:
    """Run scripts/setup_n8n.py without a console window. (ok, what to show)."""
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    try:
        done = subprocess.run([str(python), str(ROOT / "scripts" / "setup_n8n.py")], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=180,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("n8n setup failed: %s", e)
        return False, "n8n could not be updated."
    if done.returncode == 0:
        phone = next((x.strip() for x in (done.stdout or "").splitlines() if x.strip().startswith("Phone:")), "")
        return True, f"n8n updated. {phone}".strip()
    lines = [x.strip() for x in ((done.stdout or "") + "\n" + (done.stderr or "")).splitlines() if x.strip()]
    log.warning("n8n setup exited %s: %s", done.returncode, lines[-3:])
    return False, lines[-1] if lines else "n8n could not be updated."


class _Combo(QComboBox):
    """Scrolling the page over it scrolls the page; it never changes (and saves) a setting by accident."""

    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class _Spin(QSpinBox):
    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class _DSpin(QDoubleSpinBox):
    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


_STYLE = f"""
QLabel {{ color: {theme.TEXT.name()}; font-family: "{BODY}"; }}
QLabel#heading {{ color: {theme.ICE.name()}; }}
QLabel#help {{ color: {theme.DIM.name()}; }}
QLabel#error {{ color: {theme.DANGER.name()}; }}
QLabel#problem {{ color: {theme.DANGER.name()}; }}
QFrame#group {{ background: rgba(12,31,51,0.65); border: 1px solid {theme.LINE.name()}; border-radius: 8px; }}
QFrame#bar {{ background: rgba(242,184,75,0.08); border: 1px solid rgba(242,184,75,0.55); border-radius: 8px; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: rgba(7,20,35,0.92); border: 1px solid {theme.LINE.name()};
    border-radius: 6px; padding: 5px 8px; color: {theme.TEXT.name()}; font-family: "{BODY}";
    selection-background-color: {theme.ELECTRIC.name()}; min-width: 170px; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {theme.ELECTRIC.name()}; }}
QComboBox QAbstractItemView {{ background: {theme.PANEL.name()}; color: {theme.TEXT.name()};
    selection-background-color: rgba(46,197,255,0.3); }}
"""


class SettingsPage(QWidget):
    n8n_done = Signal(bool, str)

    def __init__(self, actions: SettingsActions, local_file: Path,
                 load: Callable[[], Settings] = load_settings,
                 n8n_setup: Callable[[], tuple[bool, str]] = run_n8n_setup):
        super().__init__()
        self.actions = actions
        self.local_file = Path(local_file)
        self._load = load
        self._n8n_setup = n8n_setup
        self._busy = False
        self._changed_while_busy = False       # an n8n setting saved while the update ran: it needs another
        self._loading = False
        self._broken = False                   # the settings file doesn't load: nothing is saved
        self.current: Settings = Settings()
        self.controls: dict[str, QWidget] = {}
        self.errors: dict[str, QLabel] = {}
        self.setStyleSheet(_STYLE)
        self.n8n_done.connect(self._n8n_finished)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        title = QLabel("Settings", objectName="heading")
        title.setFont(font(DISPLAY, 16, QFont.DemiBold, spacing=0.5))
        outer.addWidget(title)

        self.problem_label = QLabel(objectName="problem")
        self.problem_label.setWordWrap(True)
        self.problem_label.hide()
        outer.addWidget(self.problem_label)

        self.restart_bar, self.restart_label, self.restart_button = self._bar("Restart JARVIS")
        self.restart_button.clicked.connect(self.actions.restart)
        outer.addWidget(self.restart_bar)
        self.n8n_bar, self.n8n_label, self.n8n_button = self._bar("Update n8n")
        self.n8n_button.clicked.connect(self.update_n8n)
        outer.addWidget(self.n8n_bar)

        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(0, 0, 12, 12)
        box.setSpacing(14)
        groups: dict[str, QGridLayout] = {}
        for f in FIELDS:
            if f.group not in groups:
                head = QLabel(f.group, objectName="heading")
                head.setFont(font(DISPLAY, 11.5, QFont.DemiBold, spacing=0.4))
                frame = QFrame(objectName="group")
                grid = QGridLayout(frame)
                grid.setContentsMargins(16, 12, 16, 12)
                grid.setHorizontalSpacing(18)
                grid.setVerticalSpacing(4)
                grid.setColumnStretch(1, 1)
                grid.setColumnMinimumWidth(0, 260)          # controls line up across the groups
                box.addWidget(head)
                box.addWidget(frame)
                groups[f.group] = grid
            self._add(groups[f.group], f)
        box.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self._body = body
        self.reload()

    # ---------------------------------------------------------------- building

    def _bar(self, button: str) -> tuple[QFrame, QLabel, QPushButton]:
        bar = QFrame(objectName="bar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 8, 10, 8)
        label = QLabel()
        label.setWordWrap(True)
        b = QPushButton(button)
        row.addWidget(label, 1)
        row.addWidget(b)
        bar.hide()
        return bar, label, b

    def _add(self, grid: QGridLayout, f: Field) -> None:
        r = grid.rowCount()
        if f.kind == "bool":
            w = QCheckBox(f.label)
            w.toggled.connect(lambda _=False, f=f: self._changed(f))
            grid.addWidget(w, r, 0, 1, 2)
        else:
            name = QLabel(f.label)
            name.setFont(font(BODY, 10))
            if f.kind == "choice":
                w = _Combo()
                w.setFocusPolicy(Qt.StrongFocus)
                for label, value in f.choices:
                    w.addItem(label, value)
                w.currentIndexChanged.connect(lambda _=0, f=f: self._changed(f))
            elif f.kind == "number":
                w = _Spin() if f.step >= 1 and float(f.low).is_integer() and f.key != "tts_speed" else _DSpin()
                w.setFocusPolicy(Qt.StrongFocus)
                if isinstance(w, QDoubleSpinBox):
                    w.setDecimals(1)
                w.setRange(f.low, f.high)
                w.setSingleStep(f.step)
                w.setSuffix(f.unit)
                w.setKeyboardTracking(False)          # typing is saved when it is finished, not per key
                w.setButtonSymbols(QAbstractSpinBox.NoButtons)     # type, or the arrow keys / mouse wheel
                w.valueChanged.connect(lambda _=0, f=f: self._changed(f))
            else:
                w = QLineEdit()
                w.setPlaceholderText("Off" if f.kind == "time" else "")
                w.editingFinished.connect(lambda f=f: self._changed(f))
            name.setBuddy(w)
            grid.addWidget(name, r, 0)
            grid.addWidget(w, r, 1, Qt.AlignLeft)
        w.setAccessibleName(f.label)
        self.controls[f.id] = w
        r += 1
        if f.help:
            h = QLabel(f.help, objectName="help")
            h.setFont(font(BODY, 9))
            h.setWordWrap(True)
            grid.addWidget(h, r, 0, 1, 2)
            r += 1
        err = QLabel(objectName="error")
        err.setFont(font(BODY, 9))
        err.hide()
        grid.addWidget(err, r, 0, 1, 2)
        self.errors[f.id] = err
        grid.setRowMinimumHeight(r + 1, 6)

    # ---------------------------------------------------------------- values

    def _read(self) -> Settings:
        try:
            s = self._load()
            self._broken = False
            self.problem_label.hide()
        except SettingsError as e:
            # JARVIS couldn't start with this file either: no saving and no Restart until it is fixed
            self._broken = True
            self.problem_label.setText(f"Your settings file has a mistake. Fix it first in {self.local_file.name} "
                                       f"(then come back here); JARVIS can't restart with it. {e}")
            self.problem_label.show()
            s = load_settings(DEFAULT_FILE, self.local_file.with_name("__none__.toml"))
        self._body.setEnabled(not self._broken)
        return s

    def _value_in(self, s: Settings, f: Field):
        if f.section == "startup":
            return self.actions.autostart()
        return getattr(getattr(s, f.section), f.key)

    def reload(self) -> None:
        """Show what the files say now (and Start with Windows as it is)."""
        self.current = self._read()
        self._loading = True
        try:
            for f in FIELDS:
                self._show(f, self._value_in(self.current, f))
                self.errors[f.id].hide()
        finally:
            self._loading = False
        self._update_restart_bar()

    def _show(self, f: Field, value) -> None:
        w = self.controls[f.id]
        if f.id == "voice.input_device":
            w.clear()
            w.addItem(DEFAULT_MIC, None)
            names = list(self.actions.microphones())
            for n in names:
                w.addItem(n, n)
            if value is not None and value not in names:
                w.addItem(f"{value} (not connected)", value)
            w.setCurrentIndex(max(0, w.findData(value)) if value is not None else 0)
        elif f.kind == "bool":
            w.setChecked(bool(value))
        elif f.kind == "choice":
            i = w.findData(value)
            if i < 0:
                w.addItem(str(value), value)
                i = w.count() - 1
            w.setCurrentIndex(i)
        elif f.kind == "number":
            w.setValue(value)
        else:
            w.setText(str(value or ""))

    def _value_of(self, f: Field):
        w = self.controls[f.id]
        if f.kind == "bool":
            return w.isChecked()
        if f.kind == "choice":
            return w.currentData()
        if f.kind == "number":
            v = w.value()
            return round(v, 1) if isinstance(w, QDoubleSpinBox) else int(v)
        return w.text().strip()

    def _changed(self, f: Field) -> None:
        if self._loading:
            return
        value = self._value_of(f)
        if f.section == "startup":
            self.actions.set_autostart(bool(value))
            return
        if value == self._value_in(self.current, f):
            return                                   # nothing new (e.g. focus left the box)
        err = self.errors[f.id]
        section = getattr(self.current, f.section)
        try:
            checked = type(section).model_validate({**section.model_dump(), f.key: value})
        except ValidationError:
            if f.kind == "time":
                err.setText("Use a time like 07:30, or leave it empty for off.")
            elif f.kind == "number":
                err.setText(f"Choose between {f.low:g} and {f.high:g}.")
            else:
                err.setText("That value can't be used.")
            err.show()
            return
        err.hide()
        value = getattr(checked, f.key)
        old = self.local_file.read_bytes() if self.local_file.exists() else None
        try:
            set_local(f.section, f.key, value, self.local_file)
            self._load()                       # the whole file must still load, or JARVIS won't start
        except (OSError, SettingsError) as e:
            if old is not None:
                self.local_file.write_bytes(old)
            elif self.local_file.exists():
                self.local_file.unlink()           # it didn't exist before this save
            log.warning("setting %s not saved: %s", f.id, e)
            err.setText("Not saved: the settings file has a line this change can't be combined with. "
                        f"Nothing was changed. ({e})")
            err.show()
            self._loading = True
            try:
                self._show(f, self._value_in(self.current, f))
            finally:
                self._loading = False
            return
        self.current = self.current.model_copy(update={f.section: checked})
        if f.applies == "now":
            if f.key == "wake_enabled":
                self.actions.set_wake(bool(value))
            elif f.key == "input_device":
                self.actions.set_mic(value)
            elif f.key == "hide_after":
                self.actions.set_hide_after(float(value))
        elif f.applies == "n8n":
            if self._busy:
                self._changed_while_busy = True
            else:
                self.n8n_label.setText("Saved. n8n needs updating to use it.")
                self.n8n_bar.show()
        self._update_restart_bar()

    def _update_restart_bar(self) -> None:
        if self._broken:
            self.restart_bar.hide()
            return
        running = self.actions.running()
        waiting = [f.label for f in FIELDS if f.applies == "restart"
                   and self._value_in(self.current, f) != self._value_in(running, f)]
        self.restart_label.setText("Restart JARVIS to use: " + ", ".join(waiting) + "." if waiting else "")
        self.restart_bar.setVisible(bool(waiting))

    # ---------------------------------------------------------------- n8n

    def update_n8n(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._changed_while_busy = False
        self.n8n_button.setEnabled(False)
        self.n8n_label.setText("Updating n8n…")
        self.n8n_bar.show()

        def work() -> None:
            try:
                ok, message = self._n8n_setup()
            except Exception as e:                    # never leave the button disabled
                log.exception("n8n setup crashed")
                ok, message = False, f"n8n could not be updated: {e}"
            self.n8n_done.emit(ok, message)

        threading.Thread(target=work, name="n8n-setup", daemon=True).start()

    def _n8n_finished(self, ok: bool, message: str) -> None:
        self._busy = False
        self.n8n_button.setEnabled(True)
        if self._changed_while_busy:            # the script had already read the settings
            message = f"{message} Saved since: n8n needs updating again to use your newest changes."
        self.n8n_label.setText(message)
