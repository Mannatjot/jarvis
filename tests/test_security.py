import json

import pytest

from config.permissions import TOOL_POLICY, Policy, Risk
from core.tool_registry import Args
from security.action_validator import looks_destructive, validate
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager, stricter
from tests.fakes import FakeApprover
from tools.applications import KeysArgs, TypeArgs, UrlArgs

pytestmark = pytest.mark.anyio


class Name(Args):
    name: str


# ---------------------------------------------------------------- validator

def test_valid_args_pass():
    v = validate("open_app", Name, {"name": "Spotify"})
    assert v.ok and v.args.name == "Spotify" and v.escalate_to is None


@pytest.mark.parametrize("args", [{}, {"name": 5}, {"name": "x", "extra": 1}, None])
def test_bad_args_rejected(args):
    v = validate("open_app", Name, args)
    assert not v.ok and "open_app" in v.error


def test_unparseable_args_rejected():
    v = validate("open_app", Name, {}, parse_error="Expecting value")
    assert not v.ok and "not valid JSON" in v.error


@pytest.mark.parametrize("text", [
    "del /s /q C:\\Users", "rd /s /q folder", "rmdir old", "Remove-Item -Recurse *", "rm -rf ~",
    "format d:", "cipher /w:c", "erase *.txt", "Clear-RecycleBin -Force", "x; del file.txt",
    "reg delete HKCU\\Software", "diskpart",
])
def test_destructive_text_detected(text):
    assert looks_destructive(text)


@pytest.mark.parametrize("text", [
    "hello world", "Dear Sam, please find the report attached", "the model is ready",
    "format the document nicely", "delivered", "add milk to the list", "random words",
])
def test_ordinary_text_not_flagged(text):
    assert not looks_destructive(text)


def test_typing_delete_command_escalates_to_manual():
    v = validate("type_text", TypeArgs, {"text": "del *.* /q"})
    assert v.ok and v.escalate_to is Risk.MANUAL and "deletes" in v.reason


@pytest.mark.parametrize("keys", ["delete", "shift delete", "ctrl+shift+del", "del"])
def test_delete_keys_escalate(keys):
    v = validate("press_keys", KeysArgs, {"keys": keys})
    assert v.escalate_to is Risk.MANUAL


def test_normal_keys_dont_escalate():
    assert validate("press_keys", KeysArgs, {"keys": "control c"}).escalate_to is None


@pytest.mark.parametrize("url", ["file:///C:/Windows", "javascript:alert(1)", "spotify:track:1",
                                 "C:\\Windows\\system32\\cmd.exe", "https://exa mple.com", "ms-settings:"])
def test_only_web_urls(url):
    assert not validate("open_website", UrlArgs, {"url": url}).ok


# ---------------------------------------------------------------- permissions

def test_stricter():
    assert stricter(Risk.SAFE, Risk.MANUAL) is Risk.MANUAL
    assert stricter(Risk.CONFIRM, Risk.SAFE) is Risk.CONFIRM
    assert stricter(Risk.CONFIRM, None) is Risk.CONFIRM


async def test_safe_runs_without_asking():
    ap = FakeApprover()
    d = await PermissionManager(ap).authorize("open_app", Policy(Risk.SAFE, True), "llm", "Open X")
    assert d.allowed and d.how == "auto" and ap.asked == [] and ap.dialogs == []


async def test_llm_cannot_use_user_only_tools():
    ap = FakeApprover()
    d = await PermissionManager(ap).authorize("power", Policy(Risk.CONFIRM, False), "llm", "Shut down")
    assert not d.allowed and d.how == "denied" and ap.asked == []


async def test_confirm_asks_and_respects_no():
    ap = FakeApprover(say_yes=False)
    d = await PermissionManager(ap).authorize("power", Policy(Risk.CONFIRM, False), "user", "Shut down the PC")
    assert not d.allowed and ap.asked == ["Shut down the PC?"]


async def test_manual_uses_gui_never_voice():
    ap = FakeApprover(say_yes=True, click_yes=False)   # a spoken yes must not count
    d = await PermissionManager(ap).authorize("type_text", Policy(Risk.SAFE, False), "user", "Type 'del x'",
                                              escalate_to=Risk.MANUAL, reason="looks destructive")
    assert not d.allowed and ap.asked == [] and len(ap.dialogs) == 1 and "Type 'del x'" in ap.dialogs[0]


async def test_forbidden_never_runs():
    ap = FakeApprover()
    d = await PermissionManager(ap).authorize("x", Policy(Risk.FORBIDDEN, True), "user", "x")
    assert not d.allowed and ap.asked == [] and ap.dialogs == []


def test_policy_has_no_delete_or_file_tools_yet():
    assert not any(word in name for name in TOOL_POLICY for word in ("delete", "remove", "move", "rename", "write"))


def test_power_and_keyboard_are_user_only():
    for name in ("power", "type_text", "press_keys", "close_app", "close_window"):
        assert TOOL_POLICY[name].llm is False


# ---------------------------------------------------------------- audit

def test_audit_appends_json_lines_and_clips(tmp_path):
    a = AuditLogger(tmp_path)
    a.record("executed", tool="type_text", args={"text": "x" * 2000})
    a.record("denied", tool="power")
    lines = a.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["event"] == "executed" and len(first["args"]["text"]) < 600 and "ts" in first
    assert a.tail(1)[0]["tool"] == "power"
