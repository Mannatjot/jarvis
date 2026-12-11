"""Rules the user sets in the dashboard's Permissions: they can only make JARVIS stricter, and apply at once."""

import json
import os

import pytest

from config.permissions import TOOL_POLICY, Policy, Risk
from core.tool_registry import NoArgs, Tool, ToolRegistry, ToolResult
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from security.tighter_rules import TighterRules
from tests.fakes import FakeApprover, FakeHelper
from tools.applications import build_tools

pytestmark = pytest.mark.anyio


def write(path, stricter=None, ai_off=None, raw=None):
    path.write_text(raw if raw is not None else json.dumps(
        {"version": 1, "stricter": stricter or {}, "ai_off": ai_off or []}), encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))   # a new mtime even within one tick


def manager(tmp_path, say_yes=True, click_yes=True):
    rules = TighterRules(tmp_path / "permissions.json")
    approver = FakeApprover(say_yes=say_yes, click_yes=click_yes)
    return PermissionManager(approver, rules), approver, rules


async def test_no_file_no_rules(tmp_path):
    pm, approver, rules = manager(tmp_path)
    d = await pm.authorize("open_app", TOOL_POLICY["open_app"], "user", "Open Spotify")
    assert d.allowed and d.how == "auto" and approver.asked == [] and rules.problem == ""


async def test_tightens(tmp_path):
    pm, approver, rules = manager(tmp_path, say_yes=False)
    write(rules.path, {"open_app": "confirm"})
    d = await pm.authorize("open_app", TOOL_POLICY["open_app"], "user", "Open Spotify")
    assert not d.allowed and d.how == "declined" and approver.asked == ["Open Spotify?"]
    write(rules.path, {"open_app": "manual"})
    d = await pm.authorize("open_app", TOOL_POLICY["open_app"], "user", "Open Spotify")
    assert d.risk is Risk.MANUAL and len(approver.dialogs) == 1


@pytest.mark.parametrize("tool, level", [("power", "safe"), ("save_memory", "safe"), ("browser_download", "confirm"),
                                         ("power", "nonsense")])
async def test_never_loosens(tmp_path, tool, level):
    pm, approver, rules = manager(tmp_path)
    write(rules.path, {tool: level, "made_up_tool": "forbidden"})
    d = await pm.authorize(tool, TOOL_POLICY[tool], "user", "Do it")
    assert d.risk is TOOL_POLICY[tool].risk and d.how != "auto"


async def test_forbidden_message(tmp_path):
    pm, _, rules = manager(tmp_path)
    write(rules.path, {"open_app": "forbidden"})
    d = await pm.authorize("open_app", TOOL_POLICY["open_app"], "user", "Open Spotify")
    assert not d.allowed and d.message == "You turned this off in the dashboard's Permissions."


async def test_live_check_forbidden_keeps_its_own_reason(tmp_path):
    pm, _, rules = manager(tmp_path)
    write(rules.path, {"browser_fill": "confirm"})
    d = await pm.authorize("browser_fill", TOOL_POLICY["browser_fill"], "llm", "Fill", Risk.FORBIDDEN, "a password field")
    assert not d.allowed and "password field" in d.message


async def test_ai_off_denies_llm_but_not_user(tmp_path):
    pm, _, rules = manager(tmp_path)
    write(rules.path, ai_off=["open_app"])
    d = await pm.authorize("open_app", TOOL_POLICY["open_app"], "llm", "Open Spotify")
    assert not d.allowed and d.message == "You set this so only you can start it (dashboard, Permissions)."
    d = await pm.authorize("open_app", TOOL_POLICY["open_app"], "user", "Open Spotify")
    assert d.allowed


async def test_ai_off_hidden_from_model(tmp_path):
    pm, _, rules = manager(tmp_path)
    reg = ToolRegistry(pm, AuditLogger(tmp_path))
    reg.register_all(build_tools(FakeHelper()))

    async def h(_): return ToolResult(True, "ran")
    reg.register(Tool("run_workflow", "Run an n8n workflow", NoArgs, h))
    reg.add_alias("text_stats", "Count words", {"type": "object", "properties": {}}, "run_workflow", lambda a: {})
    names = lambda: {s["function"]["name"] for s in reg.llm_schemas()}
    assert {"open_app", "run_workflow", "text_stats"} <= names()
    write(rules.path, ai_off=["open_app", "run_workflow"])
    assert not names() & {"open_app", "run_workflow", "text_stats"}
    assert "set_volume" in names()


async def test_ai_off_tool_called_anyway_is_denied(tmp_path):
    pm, _, rules = manager(tmp_path)
    reg = ToolRegistry(pm, AuditLogger(tmp_path))
    reg.register_all(build_tools(FakeHelper({"open-app": {"ok": True, "name": "Spotify"}})))
    write(rules.path, ai_off=["open_app"])
    r = await reg.execute("open_app", {"name": "Spotify"}, "llm")
    assert not r.ok and "only you can start it" in r.message


async def test_broken_file_keeps_last_good(tmp_path):
    pm, approver, rules = manager(tmp_path)
    write(rules.path, {"open_app": "confirm"})
    assert rules.level("open_app") is Risk.CONFIRM
    write(rules.path, raw="{not json")
    assert rules.level("open_app") is Risk.CONFIRM and rules.problem
    write(rules.path, {"open_app": "manual"})
    assert rules.level("open_app") is Risk.MANUAL and rules.problem == ""


def test_broken_file_at_start_reports(tmp_path):
    p = tmp_path / "permissions.json"
    write(p, raw="[1, 2")
    rules = TighterRules(p)
    assert rules.level("open_app") is None and rules.problem


def test_deleted_file_clears(tmp_path):
    rules = TighterRules(tmp_path / "permissions.json")
    write(rules.path, {"open_app": "confirm"}, ["mute"])
    assert rules.level("open_app") is Risk.CONFIRM and rules.ai_off("mute")
    rules.path.unlink()
    assert rules.level("open_app") is None and not rules.ai_off("mute")


def test_save_round_trip_and_atomic(tmp_path, monkeypatch):
    rules = TighterRules(tmp_path / "permissions.json")
    replaced = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: replaced.append((a, b)) or real(a, b))
    rules.save({"open_app": Risk.CONFIRM, "mute": Risk.SAFE}, {"open_app"})
    assert replaced and str(replaced[0][1]) == str(rules.path)
    data = json.loads(rules.path.read_text(encoding="utf-8"))
    assert data == {"version": 1, "stricter": {"open_app": "confirm"}, "ai_off": ["open_app"]}
    fresh = TighterRules(rules.path)
    assert fresh.snapshot() == ({"open_app": Risk.CONFIRM}, frozenset({"open_app"}))
    assert list(tmp_path.iterdir()) == [rules.path]


def test_tests_never_touch_real_rules(tmp_path):
    from config.settings import Settings
    from core.orchestrator import Orchestrator
    from tests.fakes import FakeLLM
    real = Settings()
    j = Orchestrator(real, FakeApprover(), helper=FakeHelper(), llm=FakeLLM())
    assert j.registry.permissions.rules is not None
    assert not j.registry.permissions.rules.path.resolve().is_relative_to(real.paths.data.resolve())


# ---------------------------------------------------------------- final review fixes

@pytest.mark.parametrize("raw", ['{"stricter": {"open_app": []}}', '{"stricter": {"open_app": "confirm"}, "ai_off": [[1]]}',
                                 "[" * 5000 + "]" * 5000])
async def test_wrong_types_never_crash_and_are_reported(tmp_path, raw):
    pm, _, rules = manager(tmp_path)
    write(rules.path, {"open_app": "manual"})
    assert rules.level("open_app") is Risk.MANUAL
    write(rules.path, raw=raw)
    d = await pm.authorize("open_app", TOOL_POLICY["open_app"], "user", "Open Spotify")
    assert d.risk is Risk.MANUAL and rules.problem                      # last good kept, and said so
    assert rules.level("open_app") is Risk.MANUAL and rules.problem     # still reported next time
    fresh = TighterRules(rules.path)
    assert fresh.snapshot() == ({}, frozenset()) and fresh.problem and not fresh.loaded_ok


def test_a_failed_read_is_retried(tmp_path, monkeypatch):
    from pathlib import Path
    rules = TighterRules(tmp_path / "permissions.json")
    write(rules.path, {"power": "forbidden"})
    real = Path.read_text
    fail = {"n": 1}

    def flaky(self, *a, **k):
        if fail["n"]:
            fail["n"] -= 1
            raise PermissionError("in use by another process")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert rules.level("power") is None and rules.problem
    assert rules.level("power") is Risk.FORBIDDEN and rules.problem == ""
