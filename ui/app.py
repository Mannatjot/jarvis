"""The floating JARVIS: tray icon, orb, bubble and panel in front of the existing assistant.

`python main.py background` (or pythonw, from the Startup shortcut) runs this. Closing the panel or
the orb fading out never stops JARVIS; only Quit in the tray does.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from config.local_update import set_local
from config.settings import LOCAL_FILE, Settings
from ui import single_instance, startup, theme
from ui.autohide import AutoHide
from ui.avatar import STATES, Orb
from ui.bubble import Bubble
from ui.bridge import Bridge
from ui.hud import status_text
from ui.panel import Panel
from ui.theme import alpha

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
PARK = Path.home() / "Jarvis" / "disabled-startup"          # where the old Chrome Jarvis's startup shortcut goes
ACTIVE = {"listening", "thinking", "speaking", "executing", "error"}


def app_icon(size: int = 64) -> QIcon:
    """JARVIS's mark on a navy disc, for the tray."""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    c, r = QPointF(size / 2, size / 2), size / 2 - 1
    g = QRadialGradient(QPointF(c.x() - r * 0.3, c.y() - r * 0.3), r * 1.4)
    g.setColorAt(0, QColor("#15476b"))
    g.setColorAt(1, theme.NAVY)
    p.setBrush(g)
    p.setPen(theme.ELECTRIC)
    p.drawEllipse(c, r, r)
    import math
    R = r * 0.5
    hexagon = QPolygonF([QPointF(c.x() + R * math.cos(math.radians(60 * i - 90)),
                                 c.y() + R * math.sin(math.radians(60 * i - 90))) for i in range(6)])
    from PySide6.QtGui import QPen
    p.setPen(QPen(theme.ELECTRIC, max(2.0, size / 20)))
    p.setBrush(alpha(theme.ELECTRIC, 0.15))
    p.drawPolygon(hexagon)
    p.setPen(QPen(theme.ICE, max(1.5, size / 26)))
    for i in (0, 2, 4):
        v = hexagon[i]
        p.drawLine(QPointF(c.x() + (v.x() - c.x()) * 0.3, c.y() + (v.y() - c.y()) * 0.3),
                   QPointF(c.x() + (v.x() - c.x()) * 0.75, c.y() + (v.y() - c.y()) * 0.75))
    p.end()
    return QIcon(pix)


def _ask_yes_no(question: str) -> bool:
    box = QMessageBox(QMessageBox.Question, "JARVIS", question, QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.No)
    box.setWindowFlag(Qt.WindowStaysOnTopHint)
    return box.exec() == QMessageBox.Yes


class JarvisApp(QObject):
    summon_requested = Signal()          # from the hotkey thread; delivered on the Qt thread

    def __init__(self, settings: Settings, *, make_backend: Callable | None = None,
                 startup_folder: Path | None = None, local_file: Path = LOCAL_FILE, hotkeys: bool = True,
                 ask: Callable[[str], bool] = _ask_yes_no, on_quit: Callable[[], None] | None = None):
        super().__init__()
        self.settings = settings
        self._make_backend = make_backend
        self._startup_folder = startup_folder
        self.local_file = local_file
        self.hotkeys = hotkeys
        self.ask = ask
        self.on_quit = on_quit or (lambda: QApplication.instance().quit())
        self.state = "idle"
        self._detail = ""
        self.wake_on = settings.voice.wake_enabled
        self._mic = settings.voice.input_device
        self._heard = ""
        self._hovered = False
        self._placed = False
        self._mic_problem = ""
        self._hotkey = None
        self.dashboard = None                # made the first time it is opened
        self.settings_page = None

    # ---------------------------------------------------------------- building

    def setup(self) -> None:
        s = self.settings
        self.bridge = Bridge()
        self.backend = (self._make_backend or self._real_backend)(s, self.bridge)
        self.orb = Orb(s.ui.avatar_size, s.paths.data / "ui_state.json")
        self.bubble = Bubble()
        self.panel = Panel()
        self.autohide = AutoHide(s.ui.hide_after)

        b = self.bridge
        b.state.connect(self._on_state)
        b.heard.connect(self._on_heard)
        b.reply.connect(self._on_reply)
        b.notice.connect(self._on_notice)
        b.level.connect(self.orb.set_level)
        b.ask.connect(self._on_ask)
        b.asked_done.connect(self._on_asked_done)
        b.mic_status.connect(self._on_mic)

        self.orb.clicked.connect(self.toggle_panel)
        self.orb.moved.connect(lambda _: self._place_bubble())
        self.orb.hovered.connect(lambda h: setattr(self, "_hovered", h))
        self.panel.submitted.connect(self.backend.type_text)
        self.panel.stop_clicked.connect(self.backend.stop)
        self.panel.mic_clicked.connect(self.summon)
        self.panel.answered.connect(self.backend.answer)
        self.panel.dashboard_clicked.connect(self.show_dashboard)
        self.bubble.answered.connect(self.backend.answer)
        self.summon_requested.connect(self.summon)

        self._build_tray()
        self._ticker = QTimer(self)
        self._ticker.timeout.connect(self._tick)
        self._ticker.start(1000)
        if self.hotkeys and s.ui.summon_hotkey:
            self._start_summon_hotkey()

    def _real_backend(self, settings, bridge):
        from ui.backend import Backend
        return Backend(settings, bridge)

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray_menu = QMenu()
        m = self.tray_menu
        m.addAction("Show JARVIS", self.show_panel)
        m.addAction("Dashboard", self.show_dashboard)
        m.addAction("Settings", self.show_settings)
        m.addSeparator()
        wake = m.addAction("Wake word")
        wake.setCheckable(True)
        wake.setChecked(self.settings.voice.wake_enabled)
        wake.toggled.connect(self._set_wake)
        mics = m.addMenu("Microphone")
        self._fill_mics(mics)
        mics.aboutToShow.connect(lambda: self._fill_mics(mics))      # plugged in or chosen elsewhere since
        auto = m.addAction("Start with Windows")
        auto.setCheckable(True)
        auto.setChecked(startup.is_enabled(self.startup_folder()))
        auto.toggled.connect(self._set_autostart)
        m.addSeparator()
        m.addAction("Restart", self.restart)
        m.addAction("Quit", self.quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(self._on_tray)
        self._update_tooltip()
        self.tray.show()

    def _fill_mics(self, menu: QMenu) -> None:
        menu.clear()
        group = QActionGroup(menu)
        current = self._mic
        for label, value in [("Windows default", None), *((n, n) for n in self.microphones())]:
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(value == current)
            act.setActionGroup(group)
            act.triggered.connect(lambda _=False, v=value: self._set_mic(v))

    def microphones(self) -> list[str]:
        names: list[str] = []
        try:
            import sounddevice as sd
            for d in sd.query_devices():
                if d.get("max_input_channels", 0) > 0 and d["name"] not in names:
                    names.append(d["name"])
        except Exception as e:                      # no audio system: only the default
            log.warning("couldn't list microphones: %s", e)
        return names[:12]

    def action(self, label: str) -> QAction:
        for a in self.tray_menu.actions():
            if a.text() == label:
                return a
        raise KeyError(label)

    def startup_folder(self) -> Path:
        return self._startup_folder or startup.startup_dir()

    def work_area(self) -> QRect:
        screen = self.orb.screen() or QApplication.primaryScreen()
        return screen.availableGeometry()

    # ---------------------------------------------------------------- showing

    def _show_orb(self) -> None:
        if not self._placed:
            self.orb.place(QApplication.primaryScreen().availableGeometry())
            self._placed = True
        self.orb.appear()
        self.autohide.reset()

    def _place_bubble(self) -> None:
        if self.bubble.isVisible() or self.orb.isVisible():
            self.bubble.place_beside(self.orb.geometry(), self.work_area())

    def _show_bubble(self) -> None:
        if self.panel.isVisible():
            return
        self.bubble.place_beside(self.orb.geometry(), self.work_area())
        self.bubble.show()

    def summon(self) -> None:
        """Wake word without the word: tray click, hotkey, the panel's mic button."""
        self._show_orb()
        self.backend.summon()

    def show_panel(self) -> None:
        self._show_orb()
        self.bubble.hide()
        self.panel.open_near(self.orb.geometry(), self.work_area())

    def show_dashboard(self, section: str = "Activity") -> None:
        if self.dashboard is None:
            from ui.activity import ActivityReader
            from ui.dashboard import Dashboard, glyph
            from ui.settings_page import SettingsPage
            s = self.settings
            memory = s.memory.path(s.paths.root, s.paths.data)
            reader = ActivityReader(memory, s.paths.data / "audit" / "audit.jsonl")
            from config.settings import DEFAULT_FILE, load_settings
            dashboard = Dashboard(reader, s.paths.data / "ui_state.json")
            self.settings_page = SettingsPage(self, self.local_file,
                                              load=lambda: load_settings(DEFAULT_FILE, self.local_file))
            from security.tighter_rules import TighterRules
            from ui.permissions_page import PermissionsPage
            self.permissions_page = PermissionsPage(TighterRules(s.paths.data / "permissions.json"))
            dashboard.add_section("Permissions", self.permissions_page, glyph("shield", 16, theme.ELECTRIC))
            from memory.database import MemoryStore
            from ui.memory_page import MemoryPage
            memory_file = s.memory.path(s.paths.root, s.paths.data)
            self.memory_page = MemoryPage(lambda: MemoryStore(memory_file), s.memory.enabled, self.ask)
            dashboard.add_section("Memory", self.memory_page, glyph("memory", 16, theme.ELECTRIC))
            dashboard.add_section("Settings", self.settings_page, glyph("settings", 16, theme.ELECTRIC))
            self.dashboard = dashboard             # only once complete: a failure here is retried next time
            self._show_working()
        self.dashboard.show_section(section)
        if section == "Activity":
            self.dashboard.show_day(self.dashboard.today())
        self.dashboard.show()
        self.dashboard.raise_()
        self.dashboard.activateWindow()

    def show_settings(self) -> None:
        self.show_dashboard("Settings")

    # what the Settings page changes at once (SettingsActions); the tray's check marks follow

    def set_wake(self, on: bool) -> None:
        self.action("Wake word").setChecked(on)

    def set_mic(self, device: str | None) -> None:
        self._set_mic(device)

    def autostart(self) -> bool:
        return startup.is_enabled(self.startup_folder())

    def set_autostart(self, on: bool) -> None:
        self.action("Start with Windows").setChecked(on)

    def set_hide_after(self, seconds: float) -> None:
        self.autohide.hide_after = seconds

    def running(self) -> Settings:
        return self.settings

    def _show_working(self) -> None:
        if self.dashboard is not None:
            busy = self.state in ("thinking", "executing")
            self.dashboard.set_working((self._heard or self._detail or "…") if busy else None)

    def toggle_panel(self) -> None:
        if self.panel.isVisible():
            self.panel.hide()
        else:
            self.show_panel()

    def _on_tray(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self.summon()

    def _tick(self) -> None:
        state = self.orb.state if self.orb.isVisible() else self.state
        self.autohide.note(state, self.panel.isVisible() or self.bubble.asking, self._hovered)
        if self.orb.isVisible() and self.autohide.should_hide():
            self.orb.disappear()
            self.bubble.hide()
            self.autohide.reset()

    # ---------------------------------------------------------------- from the backend

    def _on_state(self, state: str, detail: str) -> None:
        if state not in STATES:
            return
        self.state, self._detail = state, detail
        self.orb.set_state(state, detail)
        self.bubble.show_status(state, detail)
        self.panel.set_status(state, detail)
        self._show_working()
        if state in ACTIVE:
            self._show_orb()
            self._show_bubble()
        self._place_bubble()
        self._update_tooltip()

    def _on_heard(self, text: str) -> None:
        self._heard = text
        self.bubble.show_text(heard=text)
        self._place_bubble()

    def _on_reply(self, text: str) -> None:
        self.bubble.show_text(heard=self._heard, reply=text)
        self.panel.add_exchange(self._heard, text)
        self._heard = ""
        if self.dashboard is not None and self.dashboard.isVisible():
            self.dashboard.refresh(force=True)
        self._place_bubble()

    def _on_notice(self, text: str) -> None:
        self._show_orb()
        self.bubble.show_text(reply=text)
        self._show_bubble()
        self.panel.add_exchange("", text)

    def _on_ask(self, question: str, qid: int) -> None:
        self._show_orb()
        self.bubble.show_question(question, qid)
        self.panel.show_question(question, qid)
        self._show_bubble()

    def _on_asked_done(self, qid: int) -> None:
        self.bubble.clear_question(qid)
        self.panel.clear_question(qid)
        self._place_bubble()

    def _on_mic(self, ok: bool, message: str) -> None:
        self._mic_problem = "" if ok else message
        self._update_tooltip()

    def _update_tooltip(self) -> None:
        if not hasattr(self, "tray"):
            return
        text = self._mic_problem or status_text(self.state, self._detail)
        self.tray.setToolTip(f"JARVIS: {text}"[:120])

    # ---------------------------------------------------------------- tray choices

    def hello_text(self) -> str:
        if self.wake_on:
            return "Ready. Say \u201cJarvis\u201d."
        key = self.settings.ui.summon_hotkey
        return "Ready. Click the tray icon" + (f" or press {key.title()}" if key else "") + " to talk."

    def _set_wake(self, on: bool) -> None:
        self.wake_on = on
        set_local("voice", "wake_enabled", on, self.local_file)
        self.backend.set_wake(on)

    def _set_mic(self, device: str | None) -> None:
        self._mic = device
        set_local("voice", "input_device", device, self.local_file)
        self.backend.set_mic(device)

    def _set_autostart(self, on: bool) -> None:
        folder = self.startup_folder()
        if not on:
            startup.disable(folder)
            return
        startup.enable(folder, Path(sys.executable), ROOT)
        old = startup.old_link(folder)
        if old is not None and self.ask(
                "Your old Chrome Jarvis also starts with Windows, so two Jarvises would answer.\n\n"
                f"Stop the old one starting with Windows? Its shortcut will be moved to {PARK}, "
                "not deleted, so you can put it back."):
            moved = startup.park_old_link(folder, PARK)
            log.info("old Jarvis startup shortcut moved to %s", moved)

    def restart(self) -> None:
        pythonw = Path(sys.executable)
        if pythonw.name.lower() == "python.exe":
            pythonw = pythonw.with_name("pythonw.exe")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([str(pythonw), str(ROOT / "main.py"), "background", "--after-restart"], cwd=str(ROOT),
                         creationflags=flags, close_fds=True)
        self.quit()

    def quit(self) -> None:
        if self._hotkey is not None:
            self._hotkey.stop()
        self.backend.shutdown()
        self.tray.hide()
        self.on_quit()

    def _start_summon_hotkey(self) -> None:
        from core.emergency_stop import HotkeyListener
        key = self.settings.ui.summon_hotkey
        try:
            listener = HotkeyListener(key, self.summon_requested.emit)
        except ValueError as e:
            log.warning("summon hotkey %r is not valid: %s", key, e)
            return
        if listener.start():
            self._hotkey = listener
        else:
            log.warning("summon hotkey %s is taken by another app", key)

    # ---------------------------------------------------------------- running

    def run(self, after_restart: bool = False, dashboard: bool = False) -> int:
        app = QApplication.instance() or QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        app.setApplicationName("JARVIS")
        deadline = time.monotonic() + (10 if after_restart else 0)
        while not single_instance.acquire():
            if time.monotonic() >= deadline:
                single_instance.notify_running(message="dashboard" if dashboard else "show")   # show that one
                return 0
            time.sleep(0.3)
        try:
            self.setup()
            self._server = single_instance.ShowServer()
            self._server.show_requested.connect(self.show_panel)
            self._server.quit_requested.connect(self.quit)          # main.py background --quit, tests
            self._server.dashboard_requested.connect(self.show_dashboard)   # main.py background --dashboard
            self.backend.start()
            self._show_orb()                               # a short hello, so you know it started
            self.bubble.show_status("idle", self.hello_text())
            self._show_bubble()
            if dashboard:
                self.show_dashboard()
            return app.exec()
        finally:
            single_instance.release()
