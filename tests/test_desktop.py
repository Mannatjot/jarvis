"""Desktop tools with a fake UI Automation backend: nothing touches the real screen."""

import asyncio

import pytest

from config.permissions import Risk
from core.emergency_stop import parse_hotkey
from core.router import plan
from core.tool_registry import ToolRegistry
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover, FakeHelper, FakeLLM
from tools import desktop as desktop_mod
from tools.applications import build_tools
from tools.desktop import build_desktop_tools, control_risk
from tools.desktop_backend import Control, Resolved, ScreenState, StopRequested, WinInfo

OWN_PID = 999
NOTEPAD = WinInfo(1, "notes.txt - Notepad", "notepad", 10)
TERMINAL = WinInfo(2, "Windows PowerShell", "powershell", 11)
EXPLORER = WinInfo(3, "Downloads - File Explorer", "explorer", 12)
JARVIS_DIALOG = WinInfo(4, "JARVIS needs your approval", "python", OWN_PID)
UAC = WinInfo(5, "User Account Control", "consent", 13)

CONTROLS = {
    1: [Control("File", "MenuItem"), Control("Bold (Ctrl+B)", "Button"), Control("Save", "Button"),
        Control("Delete line", "Button"), Control("Settings", "Button")],
    2: [Control("New tab", "Button")],
    3: [Control("setup.exe", "ListItem"), Control("photo.jpg", "ListItem")],
    4: [Control("Yes", "Button"), Control("No", "Button")],
    5: [Control("Yes", "Button")],
}


class FakeDesk:
    def __init__(self, wins=(NOTEPAD, TERMINAL, EXPLORER, JARVIS_DIALOG, UAC), at=None, fail=None):
        self.wins = list(wins)
        self.own_pid = OWN_PID
        self.clicks: list[tuple[str, str, str]] = []
        self.scrolls: list[tuple[str, str, int]] = []
        self.mice: list[tuple] = []
        self.at = at or NOTEPAD
        self.fail = fail
        self.doc = "hello world"
        import threading
        self.stop_event = threading.Event()

    async def windows(self):
        return self.wins

    async def find_window(self, name):
        if not name:
            return next(w for w in self.wins if w.process not in ("powershell",) and w.pid != OWN_PID)
        n = name.lower()
        return next((w for w in self.wins if n in w.title.lower() or n == w.process), None)

    def _find(self, win, name):
        n = name.lower()
        for c in CONTROLS.get(win.handle, []):
            low = c.name.lower()
            if low == n or low.startswith(n):
                return c
        return None

    async def describe(self, win, max_controls=40, max_text=1500):
        return ScreenState(win, "Text editor", CONTROLS.get(win.handle, []), self.doc)

    async def resolve(self, win, name):
        c = self._find(win, name)
        return Resolved(win, c, () if c else tuple(x.name for x in CONTROLS.get(win.handle, [])))

    async def click(self, win, name, mode):
        if self.fail:
            raise self.fail
        r = await self.resolve(win, name)
        if r.control:
            self.clicks.append((win.title, r.control.name, mode))
        return r

    async def scroll(self, win, direction, amount):
        self.scrolls.append((win.title, direction, amount))

    async def mouse(self, action, x, y):
        self.mice.append((action, x, y))

    async def window_at(self, x, y):
        return self.at

    async def screen_size(self):
        return 1920, 1080

    async def document_text(self, win):
        return self.doc


def make(desk=None, approver=None, tmp_path=None):
    desk = desk or FakeDesk()
    approver = approver or FakeApprover()
    reg = ToolRegistry(PermissionManager(approver), AuditLogger(tmp_path))
    reg.register_all(build_desktop_tools(desk))
    return reg, desk, approver


# ---------------------------------------------------------------- seeing

@pytest.mark.anyio
async def test_read_screen_reports_title_controls_and_text(tmp_path):
    reg, _, _ = make(tmp_path=tmp_path)
    r = await reg.execute("read_screen", {}, "llm")
    assert r.ok and "notes.txt - Notepad" in r.message and "Bold (Ctrl+B)" in r.message and "hello world" in r.message


@pytest.mark.anyio
async def test_list_windows_hides_jarvis_itself(tmp_path):
    reg, _, _ = make(tmp_path=tmp_path)
    r = await reg.execute("list_windows", {}, "llm")
    assert r.ok and "Notepad" in r.message and "approval" not in r.message


@pytest.mark.anyio
async def test_cannot_read_a_protected_window(tmp_path):
    reg, _, _ = make(tmp_path=tmp_path)
    r = await reg.execute("read_screen", {"window": "user account control"}, "llm")
    assert not r.ok


# ---------------------------------------------------------------- clicking

@pytest.mark.anyio
async def test_click_harmless_control_runs_straight_away(tmp_path):
    reg, desk, approver = make(tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "bold", "window": "notepad"}, "llm")
    assert r.ok and desk.clicks == [("notes.txt - Notepad", "Bold (Ctrl+B)", "click")]
    assert approver.asked == [] and approver.dialogs == []


@pytest.mark.anyio
async def test_click_delete_needs_a_gui_click_and_no_means_nothing_happens(tmp_path):
    reg, desk, approver = make(approver=FakeApprover(click_yes=False), tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "delete", "window": "notepad"}, "llm")
    assert not r.ok and desk.clicks == []
    assert len(approver.dialogs) == 1 and "Delete line" in approver.dialogs[0]


@pytest.mark.anyio
async def test_risk_is_judged_on_the_real_control_name_not_the_request(tmp_path):
    # asking for "del" still resolves to "Delete line"
    reg, desk, approver = make(approver=FakeApprover(click_yes=False), tmp_path=tmp_path)
    await reg.execute("click_control", {"name": "del", "window": "notepad"}, "llm")
    assert desk.clicks == [] and approver.dialogs


@pytest.mark.anyio
async def test_click_save_asks_yes_no(tmp_path):
    reg, desk, approver = make(approver=FakeApprover(say_yes=True), tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "save", "window": "notepad"}, "llm")
    assert r.ok and approver.asked and desk.clicks[0][1] == "Save"


@pytest.mark.anyio
@pytest.mark.parametrize("window", ["needs your approval", "user account control"])
async def test_protected_windows_can_never_be_clicked(tmp_path, window):
    reg, desk, approver = make(approver=FakeApprover(say_yes=True, click_yes=True), tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "yes", "window": window}, "user")
    assert not r.ok and desk.clicks == [] and approver.dialogs == []


@pytest.mark.anyio
async def test_clicking_in_a_terminal_needs_a_gui_click(tmp_path):
    reg, desk, approver = make(approver=FakeApprover(click_yes=False), tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "new tab", "window": "powershell"}, "llm")
    assert not r.ok and desk.clicks == [] and "terminal" in approver.dialogs[0]


@pytest.mark.anyio
async def test_double_clicking_a_file_in_explorer_asks_first(tmp_path):
    reg, desk, approver = make(approver=FakeApprover(say_yes=False), tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "photo.jpg", "window": "file explorer", "button": "double"},
                          "llm")
    assert not r.ok and desk.clicks == [] and approver.asked
    r = await reg.execute("click_control", {"name": "photo.jpg", "window": "file explorer"}, "llm")
    assert r.ok                                    # a single click only selects it


@pytest.mark.anyio
async def test_click_unknown_name_lists_what_is_there(tmp_path):
    reg, _, _ = make(tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "print", "window": "notepad"}, "llm")
    assert not r.ok and "File" in r.message


@pytest.mark.anyio
async def test_failsafe_and_emergency_stop_become_short_messages(tmp_path):
    class FailSafeException(Exception):
        pass
    reg, _, _ = make(desk=FakeDesk(fail=FailSafeException()), tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "bold"}, "llm")
    assert not r.ok and "corner" in r.message
    reg, _, _ = make(desk=FakeDesk(fail=StopRequested()), tmp_path=tmp_path)
    r = await reg.execute("click_control", {"name": "bold"}, "llm")
    assert not r.ok and r.message == "Stopped."


@pytest.mark.parametrize("name,risk", [
    ("Delete", Risk.MANUAL), ("Send", Risk.MANUAL), ("Buy now", Risk.MANUAL), ("Place order", Risk.MANUAL),
    ("Yes", Risk.MANUAL), ("OK", Risk.MANUAL), ("Allow", Risk.MANUAL), ("Empty Recycle Bin", Risk.MANUAL),
    ("Install", Risk.MANUAL), ("Don't save", Risk.MANUAL), ("Save", Risk.CONFIRM), ("Close", Risk.CONFIRM),
    ("Play", None), ("Bold (Ctrl+B)", None), ("Settings", None), ("Next", None),
])
def test_control_risk(name, risk):
    got = control_risk(name)
    assert (got[0] if got else None) is risk


# ---------------------------------------------------------------- scroll, mouse

@pytest.mark.anyio
async def test_scroll(tmp_path):
    reg, desk, _ = make(tmp_path=tmp_path)
    r = await reg.execute("scroll", {"direction": "down", "amount": 5}, "llm")
    assert r.ok and desk.scrolls == [("notes.txt - Notepad", "down", 5)]


@pytest.mark.anyio
async def test_mouse_is_never_offered_to_the_ai(tmp_path):
    reg, desk, _ = make(tmp_path=tmp_path)
    assert "mouse" not in {s["function"]["name"] for s in reg.llm_schemas()}
    r = await reg.execute("mouse", {"action": "click", "x": 10, "y": 10}, "llm")
    assert not r.ok and desk.mice == []


@pytest.mark.anyio
async def test_mouse_for_the_user(tmp_path):
    reg, desk, _ = make(tmp_path=tmp_path)
    assert (await reg.execute("mouse", {"action": "click", "x": 100, "y": 200}, "user")).ok
    assert not (await reg.execute("mouse", {"action": "click", "x": 5000, "y": 200}, "user")).ok
    assert not (await reg.execute("mouse", {"action": "click", "x": 100}, "user")).ok
    assert desk.mice == [("click", 100, 200)]


@pytest.mark.anyio
async def test_right_click_on_a_terminal_needs_a_gui_click(tmp_path):
    reg, desk, approver = make(desk=FakeDesk(at=TERMINAL), approver=FakeApprover(click_yes=False),
                               tmp_path=tmp_path)
    r = await reg.execute("mouse", {"action": "right"}, "user")
    assert not r.ok and desk.mice == [] and approver.dialogs


@pytest.mark.anyio
async def test_mouse_on_jarvis_dialog_is_forbidden(tmp_path):
    reg, desk, _ = make(desk=FakeDesk(at=JARVIS_DIALOG), tmp_path=tmp_path)
    r = await reg.execute("mouse", {"action": "click", "x": 50, "y": 50}, "user")
    assert not r.ok and desk.mice == []


# ---------------------------------------------------------------- open_path

@pytest.fixture
def opened(monkeypatch):
    log = []
    monkeypatch.setattr(desktop_mod.subprocess, "Popen", lambda args: log.append(("folder", args[1])))
    monkeypatch.setattr(desktop_mod.os, "startfile", lambda p: log.append(("file", p)), raising=False)
    return log


@pytest.mark.anyio
async def test_open_folder_by_path(tmp_path, opened):
    reg, _, approver = make(tmp_path=tmp_path)
    r = await reg.execute("open_path", {"path": str(tmp_path)}, "llm")
    assert r.ok and opened == [("folder", str(tmp_path))] and not approver.asked


@pytest.mark.anyio
async def test_open_document_asks_and_program_needs_gui(tmp_path, opened):
    doc, exe = tmp_path / "notes.txt", tmp_path / "setup.exe"
    doc.write_text("x")
    exe.write_bytes(b"MZ")
    reg, _, approver = make(approver=FakeApprover(say_yes=True, click_yes=False), tmp_path=tmp_path)
    assert (await reg.execute("open_path", {"path": str(doc)}, "llm")).ok and approver.asked
    r = await reg.execute("open_path", {"path": str(exe)}, "llm")
    assert not r.ok and approver.dialogs and ("file", str(exe)) not in opened


@pytest.mark.anyio
@pytest.mark.parametrize("path", [r"\\server\share\x.exe", "notes.txt", "https://example.com", "file://c:/x"])
async def test_open_path_rejects_network_relative_and_web(tmp_path, opened, path):
    reg, _, _ = make(tmp_path=tmp_path)
    r = await reg.execute("open_path", {"path": path}, "llm")
    assert not r.ok and opened == []


# ---------------------------------------------------------------- typing check

@pytest.mark.anyio
async def test_type_text_reports_whether_the_text_is_visible(tmp_path, monkeypatch):
    from tools import applications as apps
    from tools.foreground import Window
    monkeypatch.setattr(apps, "foreground", lambda: Window("notes.txt - Notepad", "notepad"))

    async def no_wait(_):
        pass
    monkeypatch.setattr(apps.asyncio, "sleep", no_wait)
    for seen, words in ((True, "I can see it"), (False, "please check"), (None, "")):
        async def verify(window, text, seen=seen):
            return seen
        reg = ToolRegistry(PermissionManager(FakeApprover()), AuditLogger(tmp_path))
        reg.register_all(build_tools(FakeHelper({"switch-to": {"ok": True, "name": "Notepad"}}), verify_typed=verify))
        r = await reg.execute("type_text", {"text": "hi", "window": "notepad"}, "user")
        assert r.ok and words in r.message


# ---------------------------------------------------------------- router

@pytest.mark.parametrize("text,tool,args", [
    ("what windows are open", "list_windows", {}),
    ("what's on my screen", "read_screen", {}),
    ("read the spotify window", "read_screen", {"window": "spotify"}),
    ("scroll down", "scroll", {"direction": "down", "amount": 3}),
    ("scroll up a lot in chrome", "scroll", {"direction": "up", "amount": 8, "window": "chrome"}),
    ("click the play button in spotify", "click_control", {"name": "play", "window": "spotify", "button": "left"}),
    ("double click photo.jpg", "click_control", {"name": "photo.jpg", "button": "double"}),
    ("right-click the file menu", "click_control", {"name": "file", "button": "right"}),
    ("click at 500, 300", "mouse", {"action": "click", "x": 500, "y": 300}),
    ("click sign in", "click_control", {"name": "sign in", "button": "left"}),
    ("click at 500 300", "mouse", {"action": "click", "x": 500, "y": 300}),
    ("right click", "mouse", {"action": "right"}),
    ("move the mouse to 100, 200", "mouse", {"action": "move", "x": 100, "y": 200}),
    (r"open C:\Users\Lenovo\Downloads", "open_path", {"path": r"C:\Users\Lenovo\Downloads"}),
])
def test_router_desktop_commands(text, tool, args):
    p = plan(text)
    assert p and p.actions[0].tool == tool and p.actions[0].args == args, p


def test_click_in_window_falls_back_to_the_whole_name():
    p = plan("click turn on dark mode")
    a = p.actions[0]
    assert a.args == {"name": "turn", "window": "dark mode", "button": "left"}
    assert a.fallback.args == {"name": "turn on dark mode", "button": "left"}


# ---------------------------------------------------------------- emergency stop

@pytest.mark.parametrize("text,expected", [("ctrl+alt+q", (0x3, 0x51)), ("Ctrl+Shift+F12", (0x6, 0x7B)),
                                           ("win+escape", (0x8, 0x1B))])
def test_parse_hotkey(text, expected):
    assert parse_hotkey(text) == expected


@pytest.mark.parametrize("bad", ["q", "ctrl+", "hyper+q", "ctrl+wat"])
def test_parse_hotkey_rejects(bad):
    with pytest.raises(ValueError):
        parse_hotkey(bad)


class SlowLLM(FakeLLM):
    async def chat(self, messages, tools=None, **kw):
        await asyncio.sleep(30)


@pytest.mark.anyio
async def test_emergency_stop_cancels_the_request_and_answers_stopped(tmp_path):
    from config.settings import Settings, Paths
    from core.orchestrator import Orchestrator
    s = Settings(paths=Paths(data=tmp_path, logs=tmp_path))
    jarvis = Orchestrator(s, FakeApprover(), helper=FakeHelper(), llm=SlowLLM(), desktop=FakeDesk())
    spoke = []
    jarvis.stop_hooks.append(lambda: spoke.append("stopped speaking"))
    task = asyncio.create_task(jarvis.handle("tell me a long story"))
    await asyncio.sleep(0.05)
    jarvis.emergency_stop()
    reply = await asyncio.wait_for(task, 2)
    assert reply.text == "Stopped." and reply.via == "stop" and spoke
    assert jarvis.desktop.stop_event.is_set()
    # the next request runs normally
    r2 = await jarvis.handle("volume 30")
    assert r2.via == "router" and not jarvis.desktop.stop_event.is_set()


@pytest.mark.anyio
async def test_outside_cancel_still_cancels(tmp_path):
    from config.settings import Settings, Paths
    from core.orchestrator import Orchestrator
    s = Settings(paths=Paths(data=tmp_path, logs=tmp_path))
    jarvis = Orchestrator(s, FakeApprover(), helper=FakeHelper(), llm=SlowLLM(), desktop=FakeDesk())
    task = asyncio.create_task(jarvis.handle("tell me a long story"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.anyio
async def test_type_text_refuses_when_another_window_is_in_front(tmp_path, monkeypatch):
    from tools import applications as apps
    from tools.foreground import Window
    monkeypatch.setattr(apps, "foreground", lambda: Window("Claude", "claude"))
    helper = FakeHelper({"switch-to": {"ok": True, "name": "notepad"}})
    reg = ToolRegistry(PermissionManager(FakeApprover()), AuditLogger(tmp_path))
    reg.register_all(build_tools(helper))
    r = await reg.execute("type_text", {"text": "secret plans", "window": "notepad"}, "user")
    assert not r.ok and "didn't type" in r.message
    assert not any(action == "type" for action, _ in helper.calls)