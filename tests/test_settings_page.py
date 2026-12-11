"""The dashboard's Settings page: the everyday settings, checked, saved to local_settings.toml."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import subprocess
import threading
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config.settings import DEFAULT_FILE, Settings, load_settings
from ui.settings_page import FIELDS, SettingsPage, run_n8n_setup


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


class Actions:
    def __init__(self, running=None, mics=("Headset Mic", "Laptop Mic")):
        self.calls = []
        self._running = running or Settings()
        self._mics = list(mics)
        self.auto = False

    def set_wake(self, on): self.calls.append(("wake", on))
    def set_mic(self, device): self.calls.append(("mic", device))
    def microphones(self): return self._mics
    def autostart(self): return self.auto
    def set_autostart(self, on): self.calls.append(("startup", on))
    def set_hide_after(self, s): self.calls.append(("hide", s))
    def restart(self): self.calls.append(("restart",))
    def running(self): return self._running


def page(tmp_path, text="", actions=None, setup=None):
    local = tmp_path / "local_settings.toml"
    if text:
        local.write_text(text, encoding="utf-8")
    a = actions or Actions()
    p = SettingsPage(a, local, load=lambda: load_settings(DEFAULT_FILE, local),
                     n8n_setup=setup or (lambda: (True, "n8n updated.")))
    return p, a, local


def wait(app, cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return cond()


def test_only_picked_settings_are_shown(app, tmp_path):
    p, _, _ = page(tmp_path)
    keys = set(p.controls)
    assert keys == {f"{f.section}.{f.key}" for f in FIELDS}
    assert len(keys) == 18
    for k in keys - {"voice.whisper_model"}:
        assert not any(bad in k for bad in ("allow_", "url", "port", "model", "threshold", "timeout", "hotkey"))


def test_values_come_from_the_file(app, tmp_path):
    p, _, local = page(tmp_path, '[n8n]\nhome_place = "Springfield"   # my city\n')
    assert p.controls["n8n.home_place"].text() == "Springfield"
    local.write_text('[n8n]\nhome_place = "Delhi"\n', encoding="utf-8")
    p.reload()
    assert p.controls["n8n.home_place"].text() == "Delhi"


def test_restart_setting_saved_and_bar_shown(app, tmp_path):
    p, _, local = page(tmp_path, "# mine\n[voice]\nwake_enabled = true\n")
    box = p.controls["voice.earcons"]
    assert box.isChecked() and not p.restart_bar.isVisibleTo(p)
    box.click()
    text = local.read_text(encoding="utf-8")
    assert "earcons = false" in text and text.startswith("# mine")
    assert p.restart_bar.isVisibleTo(p) and "Beeps" in p.restart_label.text()
    p.restart_button.click()
    box.click()
    assert "earcons = true" in local.read_text(encoding="utf-8") and not p.restart_bar.isVisibleTo(p)


def test_restart_button_restarts(app, tmp_path):
    p, a, _ = page(tmp_path)
    p.controls["voice.earcons"].click()
    p.restart_button.click()
    assert ("restart",) in a.calls


def test_now_settings_apply_at_once(app, tmp_path):
    p, a, local = page(tmp_path)
    p.controls["voice.wake_enabled"].click()
    hide = p.controls["ui.hide_after"]
    hide.setValue(30)
    hide.editingFinished.emit()
    p.controls["startup.enabled"].click()
    assert ("wake", False) in a.calls and ("hide", 30.0) in a.calls and ("startup", True) in a.calls
    assert "hide_after = 30" in local.read_text(encoding="utf-8")
    assert not p.restart_bar.isVisibleTo(p)


def test_invalid_value_not_saved(app, tmp_path):
    p, _, local = page(tmp_path)
    box = p.controls["n8n.briefing_time"]
    box.setText("25:00")
    box.editingFinished.emit()
    assert p.errors["n8n.briefing_time"].isVisibleTo(p) and not local.exists()
    box.setText("07:30")
    box.editingFinished.emit()
    assert 'briefing_time = "07:30"' in local.read_text(encoding="utf-8")
    assert not p.errors["n8n.briefing_time"].isVisibleTo(p)


def test_city_saved_once_when_editing_finishes(app, tmp_path, monkeypatch):
    import ui.settings_page as sp
    writes = []
    real = sp.set_local
    monkeypatch.setattr(sp, "set_local", lambda *a, **k: writes.append(a[:3]) or real(*a, **k))
    p, _, local = page(tmp_path)
    box = p.controls["n8n.home_place"]
    box.setFocus()
    QTest.keyClicks(box, "Delhi")
    assert writes == []
    box.editingFinished.emit()
    assert writes == [("n8n", "home_place", "Delhi")]
    assert p.n8n_bar.isVisibleTo(p) and not p.restart_bar.isVisibleTo(p)


def test_update_n8n_runs_once_and_reports(app, tmp_path):
    go = threading.Event()
    runs = []

    def setup():
        runs.append(1)
        go.wait(5)
        return (False, "The n8n container 'n8n' isn't running.") if len(runs) > 1 else (True, "n8n updated.")

    p, _, _ = page(tmp_path, setup=setup)
    p.controls["n8n.mail_alerts"].click()
    p.n8n_button.click()
    p.n8n_button.click()
    assert p.n8n_label.text() == "Updating n8n…" and not p.n8n_button.isEnabled()
    go.set()
    assert wait(app, lambda: p.n8n_label.text() == "n8n updated.")
    assert runs == [1] and p.n8n_button.isEnabled()
    p.n8n_button.click()
    assert wait(app, lambda: "isn't running" in p.n8n_label.text())


def test_microphone_choices(app, tmp_path):
    p, a, _ = page(tmp_path, '[voice]\ninput_device = "Old USB Mic"\n')
    box = p.controls["voice.input_device"]
    items = [box.itemText(i) for i in range(box.count())]
    assert items[0] == "Windows default" and "Headset Mic" in items and "Old USB Mic" in items[-1]
    assert "Old USB Mic" in box.currentText()
    box.setCurrentIndex(items.index("Headset Mic"))
    assert ("mic", "Headset Mic") in a.calls
    box.setCurrentIndex(0)
    assert ("mic", None) in a.calls


def test_missing_local_file(app, tmp_path):
    p, _, local = page(tmp_path)
    assert not local.exists()
    p.controls["browser.show_window"].click()
    assert local.read_text(encoding="utf-8").strip() == "[browser]\nshow_window = false"


def test_broken_local_file_still_opens(app, tmp_path):
    p, _, local = page(tmp_path, "[voice\nearcons = maybe\n")
    assert p.problem_label.isVisibleTo(p) and "not valid TOML" in p.problem_label.text()


def test_choice_settings(app, tmp_path):
    p, _, local = page(tmp_path)
    box = p.controls["voice.whisper_model"]
    box.setCurrentIndex([box.itemData(i) for i in range(box.count())].index("base"))
    size = p.controls["ui.avatar_size"]
    size.setCurrentIndex([size.itemData(i) for i in range(size.count())].index(128))
    text = local.read_text(encoding="utf-8")
    assert 'whisper_model = "base"' in text and "avatar_size = 128" in text


def test_run_n8n_setup_hidden(monkeypatch):
    seen = {}

    def fake_run(args, **kw):
        seen["args"], seen["kw"] = args, kw
        return subprocess.CompletedProcess(args, 1, stdout="a\nThe n8n container isn't running.\n\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert run_n8n_setup() == (False, "The n8n container isn't running.")
    assert str(seen["args"][-1]).endswith("setup_n8n.py")
    assert seen["kw"]["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert not str(seen["args"][0]).lower().endswith("pythonw.exe")
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout="Ping: ok\n"))
    assert run_n8n_setup() == (True, "n8n updated.")


# ---------------------------------------------------------------- final review fixes

def test_scrolling_over_a_control_changes_nothing(app, tmp_path):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent
    p, a, local = page(tmp_path)
    for key in ("voice.input_device", "browser.browser", "ui.hide_after"):
        w = p.controls[key]
        before = w.currentIndex() if hasattr(w, "currentIndex") else w.value()
        ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120), Qt.NoButton, Qt.NoModifier,
                         Qt.NoScrollPhase, False)
        QApplication.sendEvent(w, ev)
        after = w.currentIndex() if hasattr(w, "currentIndex") else w.value()
        assert after == before, key
    assert a.calls == [] and not local.exists()


def test_broken_file_offers_no_restart_and_no_saving(app, tmp_path):
    p, a, local = page(tmp_path, "[voice\nearcons = maybe\n", actions=Actions(running=Settings(
        voice=Settings().voice.model_copy(update={"whisper_model": "base"}))))
    assert "fix" in p.problem_label.text().lower()
    assert not p.restart_bar.isVisibleTo(p) and not p.controls["voice.earcons"].isEnabled()


def test_saving_never_leaves_a_file_that_cannot_load(app, tmp_path):
    text = "voice.earcons = true\n"
    p, _, local = page(tmp_path, text)
    p.controls["voice.earcons"].click()
    assert local.read_text(encoding="utf-8") == text and p.errors["voice.earcons"].isVisibleTo(p)


def test_file_not_in_utf8_is_reported(app, tmp_path):
    local = tmp_path / "local_settings.toml"
    local.write_bytes('[n8n]\nhome_place = "S\xe3o Paulo"\n'.encode("cp1252"))
    p, _, _ = page(tmp_path)
    assert p.problem_label.isVisibleTo(p)


def test_change_during_n8n_update_asks_for_another(app, tmp_path):
    go = threading.Event()
    p, _, _ = page(tmp_path, setup=lambda: go.wait(5) and (True, "n8n updated."))
    p.controls["n8n.mail_alerts"].click()
    p.n8n_button.click()
    p.controls["n8n.phone"].click()
    go.set()
    assert wait(app, lambda: p.n8n_button.isEnabled())
    assert "needs updating" in p.n8n_label.text()


def test_phone_topic_is_shown(monkeypatch):
    out = "Home: Springfield\nPhone: install the free ntfy app and subscribe to the topic jarvis-abc (it is also in x).\nPing: ok\n"
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout=out))
    ok, message = run_n8n_setup()
    assert ok and message.startswith("n8n updated.") and "jarvis-abc" in message
