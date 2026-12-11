"""The background app: auto-hide, one copy at a time, Start with Windows, and the tray."""

import os
import uuid

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from config.settings import Paths, Settings
from ui import single_instance, startup
from ui.autohide import AutoHide


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


class Clock:
    def __init__(self):
        self.t = 50.0

    def __call__(self):
        return self.t


def test_autohide_counts_only_when_idle():
    clock = Clock()
    h = AutoHide(10, clock=clock)
    h.note("speaking", panel_open=False, hovered=False)
    clock.t += 30
    assert not h.should_hide()                       # busy: never hides
    h.note("idle", panel_open=False, hovered=False)
    clock.t += 9
    assert not h.should_hide()
    clock.t += 1.5
    assert h.should_hide()
    h.note("idle", panel_open=True, hovered=False)   # the panel is open: the countdown starts again later
    assert not h.should_hide()
    h.note("idle", panel_open=False, hovered=True)
    clock.t += 60
    assert not h.should_hide()
    h.note("idle", panel_open=False, hovered=False)
    clock.t += 10
    assert h.should_hide()


def test_single_instance(app):
    name = f"Local\\JarvisTest-{uuid.uuid4().hex}"
    assert single_instance.acquire(name) is True
    assert single_instance.acquire(name) is False    # a second copy
    single_instance.release(name)
    assert single_instance.acquire(name) is True
    single_instance.release(name)


def _send_from_another_process(app, server_name, message, got):
    """The second copy is another process, as in real life (a Qt socket on a plain Python thread crashes)."""
    import subprocess
    import sys
    import time
    from pathlib import Path
    sender = subprocess.Popen([sys.executable, "-c", "from ui.single_instance import notify_running; "
                               f"print(notify_running({server_name!r}, message={message!r}))"],
                              cwd=str(Path(__file__).resolve().parents[1]), stdout=subprocess.PIPE, text=True,
                              env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    end = time.monotonic() + 15
    while (sender.poll() is None or not got) and time.monotonic() < end:
        app.processEvents()
    return sender.communicate(timeout=5)[0].strip()


def test_show_request_reaches_the_running_copy(app):
    server_name = f"jarvis-test-{uuid.uuid4().hex}"
    server = single_instance.ShowServer(server_name)
    shown, quits = [], []
    server.show_requested.connect(lambda: shown.append(1))
    server.quit_requested.connect(lambda: quits.append(1))
    assert _send_from_another_process(app, server_name, "show", shown) == "True"
    assert shown == [1] and quits == []
    server.close()
    assert single_instance.notify_running(f"jarvis-none-{uuid.uuid4().hex}") is False


def test_dashboard_request_reaches_the_running_copy(app):
    server_name = f"jarvis-test-{uuid.uuid4().hex}"
    server = single_instance.ShowServer(server_name)
    shown, dash = [], []
    server.show_requested.connect(lambda: shown.append(1))
    server.dashboard_requested.connect(lambda: dash.append(1))
    assert _send_from_another_process(app, server_name, "dashboard", dash) == "True"
    assert dash == [1] and shown == []
    server.close()


def test_quit_request_reaches_the_running_copy(app):
    server_name = f"jarvis-test-{uuid.uuid4().hex}"
    server = single_instance.ShowServer(server_name)
    shown, quits = [], []
    server.show_requested.connect(lambda: shown.append(1))
    server.quit_requested.connect(lambda: quits.append(1))
    assert _send_from_another_process(app, server_name, "quit", quits) == "True"
    assert quits == [1] and shown == []
    server.close()


def test_startup_link_round_trip(tmp_path):
    root = tmp_path / "Jarvis"
    root.mkdir()
    python = tmp_path / "venv" / "python.exe"
    assert not startup.is_enabled(tmp_path)
    link = startup.enable(tmp_path, python, root)
    assert link.name == "JARVIS Assistant.lnk" and startup.is_enabled(tmp_path)
    target, args, cwd = startup.read_link(link)
    assert target.lower().endswith("pythonw.exe") and "main.py" in args and args.endswith("background")
    assert cwd.lower() == str(root).lower()
    startup.disable(tmp_path)
    assert not startup.is_enabled(tmp_path)


def test_old_link_is_moved_not_deleted(tmp_path):
    folder = tmp_path / "Startup"
    folder.mkdir()
    assert startup.old_link(folder) is None
    (folder / "Jarvis.lnk").write_bytes(b"old shortcut")
    assert startup.old_link(folder) == folder / "Jarvis.lnk"
    parked = startup.park_old_link(folder, tmp_path / "disabled-startup")
    assert parked.read_bytes() == b"old shortcut" and not (folder / "Jarvis.lnk").exists()
    (folder / "Jarvis.lnk").write_bytes(b"again")              # parked twice: nothing overwritten
    second = startup.park_old_link(folder, tmp_path / "disabled-startup")
    assert second != parked and parked.read_bytes() == b"old shortcut"


# ---------------------------------------------------------------- the app, with a fake backend

class FakeBackend:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name in ("start", "summon", "type_text", "stop", "answer", "set_wake", "set_mic", "shutdown"):
            return lambda *a, **k: self.calls.append((name, *a))
        raise AttributeError(name)


def make_app(tmp_path, asked=None):
    from ui.app import JarvisApp
    backend = FakeBackend()
    s = Settings(paths=Paths(data=tmp_path, logs=tmp_path))
    j = JarvisApp(s, make_backend=lambda settings, bridge: backend, startup_folder=tmp_path / "Startup",
                  local_file=tmp_path / "local_settings.toml", hotkeys=False,
                  ask=(lambda q: asked.append(q) or False) if asked is not None else (lambda q: False),
                  on_quit=lambda: backend.calls.append(("quit",)))
    j.setup()
    return j, backend


def names(calls):
    return [c[0] for c in calls]


def test_tray_menu_items(app, tmp_path):
    j, _ = make_app(tmp_path)
    labels = [a.text() for a in j.tray_menu.actions() if not a.isSeparator()]
    assert labels == ["Show JARVIS", "Dashboard", "Settings", "Wake word", "Microphone", "Start with Windows",
                      "Restart", "Quit"]


def test_app_closing_orb_keeps_backend(app, tmp_path):
    j, backend = make_app(tmp_path)
    j.summon()
    j.orb.disappear()
    j.panel.open_near(j.orb.geometry(), j.work_area())
    j.panel.hide()
    assert "shutdown" not in names(backend.calls)
    j.action("Quit").trigger()
    assert "shutdown" in names(backend.calls) and "quit" in names(backend.calls)


def test_tray_click_summons(app, tmp_path):
    j, backend = make_app(tmp_path)
    j._on_tray(QSystemTrayIcon.Trigger)
    assert names(backend.calls) == ["summon"] and j.orb.isVisible()
    j.action("Show JARVIS").trigger()
    assert names(backend.calls) == ["summon"] and j.panel.isVisible()


def test_tooltip_shows_problem(app, tmp_path):
    j, _ = make_app(tmp_path)
    j.bridge.mic_status.emit(False, "No microphone")
    app.processEvents()
    assert "No microphone" in j.tray.toolTip()
    j.bridge.mic_status.emit(True, "")
    app.processEvents()
    assert "No microphone" not in j.tray.toolTip()



def test_tooltip_keeps_the_error_detail(app, tmp_path):
    j, _ = make_app(tmp_path)
    j.bridge.state.emit("error", "JARVIS hit a problem. Restart it from the tray.")
    app.processEvents()
    assert "Restart it from the tray" in j.tray.toolTip()
    j.bridge.state.emit("listening", "")
    app.processEvents()
    assert "Restart" not in j.tray.toolTip()


def test_hello_matches_the_wake_word_setting(app, tmp_path):
    j, _ = make_app(tmp_path)
    assert "Jarvis" in j.hello_text()
    j.action("Wake word").trigger()                     # switched off in the tray
    assert "tray" in j.hello_text() and "Say" not in j.hello_text()

def test_wake_word_toggle_is_saved_and_applied(app, tmp_path):
    import tomllib
    j, backend = make_app(tmp_path)
    wake = j.action("Wake word")
    assert wake.isChecked()
    wake.trigger()
    assert ("set_wake", False) in backend.calls
    assert tomllib.loads((tmp_path / "local_settings.toml").read_text(encoding="utf-8"))["voice"]["wake_enabled"] is False


def test_typed_commands_and_answers_go_to_the_backend(app, tmp_path):
    j, backend = make_app(tmp_path)
    j.panel.submitted.emit("open spotify")
    j.bubble.answered.emit(4, True)
    j.panel.stop_clicked.emit()
    assert ("type_text", "open spotify") in backend.calls and ("answer", 4, True) in backend.calls
    assert ("stop",) in backend.calls


def test_reply_shows_in_bubble_and_panel(app, tmp_path):
    j, _ = make_app(tmp_path)
    j.bridge.state.emit("listening", "")
    j.bridge.heard.emit("what's the time")
    j.bridge.reply.emit("It's 5 PM.")
    app.processEvents()
    assert j.orb.isVisible() and j.bubble.reply_label.text() == "It's 5 PM."
    assert j.panel.last_exchange() == ("what's the time", "It's 5 PM.")


def test_start_with_windows_asks_about_the_old_jarvis(app, tmp_path):
    asked = []
    j, _ = make_app(tmp_path, asked)
    (tmp_path / "Startup").mkdir(exist_ok=True)
    (tmp_path / "Startup" / "Jarvis.lnk").write_bytes(b"old")
    j.action("Start with Windows").trigger()
    assert startup.is_enabled(tmp_path / "Startup") and len(asked) == 1
    assert (tmp_path / "Startup" / "Jarvis.lnk").exists()       # the user said no: left alone


# ---------------------------------------------------------------- the dashboard

def test_dashboard_created_lazily(app, tmp_path):
    from ui.dashboard import Dashboard
    j, _ = make_app(tmp_path)
    assert j.dashboard is None
    j.action("Dashboard").trigger()
    assert isinstance(j.dashboard, Dashboard) and j.dashboard.isVisible()
    first = j.dashboard
    j.dashboard.hide()
    j.show_dashboard()
    assert j.dashboard is first and first.isVisible()
    assert first.reader.audit_path == tmp_path / "audit" / "audit.jsonl"
    first.hide()


def test_working_and_reply_reach_dashboard(app, tmp_path):
    j, _ = make_app(tmp_path)
    j.bridge.state.emit("thinking", "open spotify")          # before it exists: nothing to do
    j.show_dashboard()
    j.bridge.state.emit("thinking", "open spotify")
    assert j.dashboard.cards[0].entry is None and "open spotify" in j.dashboard.cards[0].accessibleName()
    j.bridge.state.emit("idle", "")
    assert all(c.entry is not None for c in j.dashboard.cards)
    calls = []
    j.dashboard.refresh = lambda force=False: calls.append(force)
    j.bridge.reply.emit("Opened Spotify.")
    assert calls == [True]
    j.dashboard.hide()
    j.bridge.reply.emit("Again.")
    assert calls == [True]                                      # hidden: no reading
    j.dashboard.hide()


def test_panel_dashboard_button(app, tmp_path):
    j, _ = make_app(tmp_path)
    j.panel.dashboard_button.click()
    assert j.dashboard is not None and j.dashboard.isVisible()
    j.dashboard.hide()


def test_second_copy_asks_the_first_for_the_dashboard(app, tmp_path, monkeypatch):
    from ui.app import JarvisApp
    sent = []
    monkeypatch.setattr(single_instance, "acquire", lambda *a: False)
    monkeypatch.setattr(single_instance, "notify_running", lambda *a, **k: sent.append(k.get("message", "show")) or True)
    s = Settings(paths=Paths(data=tmp_path, logs=tmp_path))
    assert JarvisApp(s, hotkeys=False).run(dashboard=True) == 0
    assert JarvisApp(s, hotkeys=False).run() == 0
    assert sent == ["dashboard", "show"]


# ---------------------------------------------------------------- settings

def test_settings_from_tray(app, tmp_path):
    from ui.settings_page import SettingsPage
    j, _ = make_app(tmp_path)
    j.action("Settings").trigger()
    d = j.dashboard
    assert d.isVisible() and d.section == "Settings" and isinstance(d.stack.currentWidget(), SettingsPage)
    j.action("Dashboard").trigger()
    assert d.section == "Activity"
    d.hide()


def test_settings_wake_follows_tray(app, tmp_path):
    j, backend = make_app(tmp_path)
    j.show_settings()
    page = j.settings_page
    page.controls["voice.wake_enabled"].click()
    assert not j.action("Wake word").isChecked() and ("set_wake", False) in backend.calls
    assert "wake_enabled = false" in (tmp_path / "local_settings.toml").read_text(encoding="utf-8")
    hide = page.controls["ui.hide_after"]
    hide.setValue(25)
    assert j.autohide.hide_after == 25.0
    page.controls["startup.enabled"].click()
    assert j.action("Start with Windows").isChecked()
    j.dashboard.hide()


def test_settings_page_sees_running_settings(app, tmp_path):
    j, _ = make_app(tmp_path)
    assert j.running() is j.settings


def test_mic_menu_refills(app, tmp_path, monkeypatch):
    j, _ = make_app(tmp_path)
    monkeypatch.setattr(j, "microphones", lambda: ["New Mic"])
    menu = next(a.menu() for a in j.tray_menu.actions() if a.text() == "Microphone")
    menu.aboutToShow.emit()
    assert [a.text() for a in menu.actions()] == ["Windows default", "New Mic"]


def test_permissions_section(app, tmp_path):
    from ui.permissions_page import PermissionsPage
    j, _ = make_app(tmp_path)
    j.show_dashboard("Permissions")
    page = j.dashboard.stack.currentWidget()
    assert isinstance(page, PermissionsPage) and j.dashboard.section == "Permissions"
    assert page.rules.path == tmp_path / "permissions.json"
    j.dashboard.hide()


def test_memory_section(app, tmp_path):
    from ui.memory_page import MemoryPage
    j, _ = make_app(tmp_path)
    j.show_dashboard("Memory")
    d = j.dashboard
    assert isinstance(d.stack.currentWidget(), MemoryPage) and d.section == "Memory"
    rail = [b.text() for b in d.findChildren(type(d.activity_button)) if b.objectName() == "section"]
    assert rail == ["Activity", "Permissions", "Memory", "Settings"]
    d.hide()
