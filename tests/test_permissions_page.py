"""The dashboard's Permissions page: every action, how it runs, and tightening (never loosening)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from config.permissions import TOOL_POLICY, Risk
from integrations.n8n import load_catalog
from security.tighter_rules import TighterRules
from ui.permissions_page import LABELS, PermissionsPage


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def page(tmp_path, data=None):
    path = tmp_path / "permissions.json"
    if data is not None:
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    rules = TighterRules(path)
    return PermissionsPage(rules, workflows=load_catalog()), rules


def items(combo):
    return [combo.itemText(i) for i in range(combo.count())]


def test_every_action_has_words():
    assert set(LABELS) == set(TOOL_POLICY)
    assert all(group and words for group, words in LABELS.values())


def test_only_stricter_levels_offered(app, tmp_path):
    p, _ = page(tmp_path)
    assert items(p.rows["power"][0]) == ["As built: Asks you first", "Needs a click", "Never"]
    assert items(p.rows["open_app"][0]) == ["As built: Runs straight away", "Asks you first", "Needs a click", "Never"]
    assert items(p.rows["browser_download"][0]) == ["As built: Needs a click", "Never"]


def test_change_saves_rules(app, tmp_path):
    p, rules = page(tmp_path)
    combo = p.rows["open_app"][0]
    combo.setCurrentIndex(items(combo).index("Asks you first"))
    assert rules.level("open_app") is Risk.CONFIRM
    assert "Saved" in p.saved_label.text()
    combo.setCurrentIndex(0)
    assert rules.level("open_app") is None
    assert json.loads(rules.path.read_text(encoding="utf-8"))["stricter"] == {}


def test_ai_box(app, tmp_path):
    p, rules = page(tmp_path)
    box = p.rows["open_app"][1]
    assert box.isChecked() and box.isEnabled()
    box.click()
    assert rules.ai_off("open_app")
    power = p.rows["power"][1]
    assert not power.isChecked() and not power.isEnabled()        # kept from the AI by the code


def test_shows_existing_rules(app, tmp_path):
    p, _ = page(tmp_path, {"version": 1, "stricter": {"mute": "forbidden"}, "ai_off": ["play"]})
    assert p.rows["mute"][0].currentText() == "Never"
    assert not p.rows["play"][1].isChecked()


def test_workflows_listed(app, tmp_path):
    p, _ = page(tmp_path)
    text = " ".join(l.text() for l in p.findChildren(QLabel))
    assert "Mail Draft" in text and "Weather" in text and "Asks you first" in text


def test_problem_shown(app, tmp_path):
    p, _ = page(tmp_path, "{oops")
    assert p.problem_label.isVisibleTo(p) and "mistake" in p.problem_label.text()


def test_reload_follows_the_file(app, tmp_path):
    p, rules = page(tmp_path)
    rules.save({"lock_pc": Risk.MANUAL}, set())
    p.reload()
    assert p.rows["lock_pc"][0].currentText() == "Needs a click"


# ---------------------------------------------------------------- final review fixes

def test_page_opened_on_a_broken_file_warns_a_change_replaces_all(app, tmp_path):
    p, _ = page(tmp_path, "{oops")
    assert "replaces them all" in p.problem_label.text()


def test_failed_save_shows_the_real_state(app, tmp_path, monkeypatch):
    import os as _os
    p, rules = page(tmp_path)
    monkeypatch.setattr(_os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("in use")))
    import ui.permissions_page as pp
    monkeypatch.setattr(pp.time, "sleep", lambda s: None)
    combo = p.rows["open_app"][0]
    combo.setCurrentIndex(items(combo).index("Never"))
    assert "Couldn't save" in p.saved_label.text()
    assert combo.currentIndex() == 0 and rules.level("open_app") is None


def test_save_retries_a_busy_file(app, tmp_path, monkeypatch):
    import os as _os
    import ui.permissions_page as pp
    p, rules = page(tmp_path)
    real = _os.replace
    busy = {"n": 2}

    def flaky(a, b):
        if busy["n"]:
            busy["n"] -= 1
            raise PermissionError("in use")
        return real(a, b)

    monkeypatch.setattr(_os, "replace", flaky)
    monkeypatch.setattr(pp.time, "sleep", lambda s: None)
    combo = p.rows["mute"][0]
    combo.setCurrentIndex(items(combo).index("Never"))
    assert rules.level("mute") is Risk.FORBIDDEN and "Saved" in p.saved_label.text()
