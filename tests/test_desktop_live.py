"""Desktop tools on the real screen, but only on JARVIS's own throwaway test window
(tests/desktop_test_window.cs), which is started here and killed afterwards.

Run with:  pytest -m live tests/test_desktop_live.py
"""

import asyncio
import ctypes
import subprocess
import sys
import time

import httpx
import pytest

from config.settings import load_settings
from core.tool_registry import ToolRegistry
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover
from tools.desktop import build_desktop_tools
from tools.desktop_backend import DesktopBackend

pytestmark = [pytest.mark.live]
if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

S = load_settings()
SRC = S.paths.root / "tests" / "desktop_test_window.cs"
EXE = S.paths.root / ".runtime" / "JarvisTestWindow.exe"
TITLE = "JARVIS Test Window"


def build_exe() -> None:
    if EXE.exists() and EXE.stat().st_mtime > SRC.stat().st_mtime:
        return
    EXE.parent.mkdir(parents=True, exist_ok=True)
    EXE.unlink(missing_ok=True)
    cmd = (f"Add-Type -TypeDefinition (Get-Content -Raw '{SRC}') -ReferencedAssemblies "
           f"System.Windows.Forms,System.Drawing -OutputAssembly '{EXE}' -OutputType WindowsApplication")
    subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=True, capture_output=True, timeout=120)


@pytest.fixture(scope="module")
def window():
    build_exe()
    proc = subprocess.Popen([str(EXE)])
    desk = DesktopBackend()
    try:
        for _ in range(50):
            w = asyncio.run(desk.find_window(TITLE))
            if w and w.pid == proc.pid:
                break
            time.sleep(0.2)
        else:
            pytest.fail("the test window did not appear")
        yield proc, desk
    finally:
        proc.kill()                     # only ever our own test process
        proc.wait(5)
        desk.close()


def registry(desk, tmp_path, approver=None):
    approver = approver or FakeApprover(say_yes=False, click_yes=False)
    reg = ToolRegistry(PermissionManager(approver), AuditLogger(tmp_path))
    reg.register_all(build_desktop_tools(desk))
    return reg, approver


async def labels(desk) -> list[str]:
    w = await desk.find_window(TITLE)

    def read():
        return [e.element_info.name for e in desk._wrapper(w).descendants(control_type="Text")]
    return await desk._run(read)


async def status(desk) -> str:
    return next(n for n in await labels(desk) if n.startswith("Status:"))


@pytest.mark.anyio
async def test_read_screen_sees_the_controls(window, tmp_path):
    _, desk = window
    reg, _ = registry(desk, tmp_path)
    r = await reg.execute("read_screen", {"window": TITLE}, "llm")
    assert r.ok, r.message
    for name in ("Say Hello", "Delete Everything", "Dark mode"):
        assert name in r.message, r.message


@pytest.mark.anyio
async def test_click_by_name_and_verify(window, tmp_path):
    _, desk = window
    reg, approver = registry(desk, tmp_path)
    r = await reg.execute("click_control", {"name": "say hello", "window": TITLE}, "llm")
    assert r.ok, r.message
    await asyncio.sleep(0.3)
    assert await status(desk) == "Status: hello clicked"
    assert approver.asked == approver.dialogs == []


@pytest.mark.anyio
async def test_delete_button_is_not_clicked_without_approval(window, tmp_path):
    _, desk = window
    reg, approver = registry(desk, tmp_path)
    r = await reg.execute("click_control", {"name": "delete everything", "window": TITLE}, "llm")
    assert not r.ok
    await asyncio.sleep(0.3)
    assert "DELETE" not in await status(desk)
    assert len(approver.dialogs) == 1 and "Delete Everything" in approver.dialogs[0]


@pytest.mark.anyio
async def test_checkbox(window, tmp_path):
    _, desk = window
    reg, _ = registry(desk, tmp_path)
    assert (await reg.execute("click_control", {"name": "dark mode", "window": TITLE}, "llm")).ok
    await asyncio.sleep(0.3)
    assert await status(desk) == "Status: dark on"


@pytest.mark.anyio
async def test_scroll_moves_the_list(window, tmp_path):
    _, desk = window
    reg, _ = registry(desk, tmp_path)
    r = await reg.execute("scroll", {"direction": "down", "amount": 4, "window": TITLE}, "llm")
    assert r.ok, r.message
    await asyncio.sleep(0.5)
    top = next(n for n in await labels(desk) if n.startswith("Top item:"))
    assert int(top.split(":")[1]) > 1, top


def _helper_up() -> bool:
    try:
        httpx.get(f"http://localhost:{S.pc_helper.port}/", timeout=2, trust_env=False)
        return True
    except httpx.HTTPError:
        return False


@pytest.mark.anyio
async def test_type_into_the_test_window_and_read_it_back(window, tmp_path):
    """The full path: helper brings the window up, the front-check passes, it types, and
    UI Automation reads the text back. Nothing is typed unless our window is in front."""
    proc, desk = window
    w = await desk.find_window(TITLE)

    def focus_notes():                 # earlier tests left keyboard focus on a button
        desk._wrapper(w).descendants(control_type="Edit")[0].set_focus()
    await desk._run(focus_notes)
    from core.orchestrator import Orchestrator
    jarvis = Orchestrator(S.model_copy(update={"paths": S.paths.model_copy(update={"data": tmp_path})}),
                          FakeApprover(say_yes=False, click_yes=False), desktop=desk)
    try:
        r = await jarvis.handle(f"type hello from jarvis into {TITLE}")
    finally:
        jarvis.desktop = DesktopBackend()          # don't let aclose() shut the shared backend
        await jarvis.aclose()
    assert "I can see it there" in r.text, r.text
    w = await desk.find_window(TITLE)
    assert "hello from jarvis" in (await desk.document_text(w) or "")


@pytest.mark.anyio
async def test_qwen_reads_the_window_and_clicks(window, tmp_path):
    """Qwen gets a goal, reads the window, then clicks the named button itself."""
    try:
        httpx.get(f"{S.ollama.url}/api/version", timeout=2, trust_env=False)
    except httpx.HTTPError:
        pytest.skip("Ollama is not running")
    _, desk = window
    reg, _ = registry(desk, tmp_path)
    await reg.execute("click_control", {"name": "dark mode", "window": TITLE}, "llm")   # reset label
    from core.orchestrator import Orchestrator
    jarvis = Orchestrator(S.model_copy(update={"paths": S.paths.model_copy(update={"data": tmp_path})}),
                          FakeApprover(say_yes=False, click_yes=False), desktop=desk)
    try:
        r = await jarvis.handle(f"In the window called {TITLE}, press the hello button.")
    finally:
        jarvis.desktop = DesktopBackend()
        await jarvis.aclose()
    await asyncio.sleep(0.3)
    assert await status(desk) == "Status: hello clicked", r.text


def test_emergency_stop_hotkey_fires():
    """Registers the real global hotkey and presses it with synthetic key events.
    While registered, Windows delivers the combination only to us, not to the app in front."""
    from core.emergency_stop import HotkeyListener
    hits = []
    listener = HotkeyListener(S.desktop.emergency_hotkey, lambda: hits.append(1))
    if not listener.start():
        pytest.skip("hotkey is taken by another app")
    try:
        mods, vk = listener.mods, listener.vk
        keys = [k for bit, k in ((0x2, 0x11), (0x1, 0x12), (0x4, 0x10), (0x8, 0x5B)) if mods & bit] + [vk]
        user32 = ctypes.windll.user32
        for k in keys:
            user32.keybd_event(k, 0, 0, 0)
        for k in reversed(keys):
            user32.keybd_event(k, 0, 2, 0)
        for _ in range(30):
            if hits:
                break
            time.sleep(0.05)
    finally:
        listener.stop()
    assert hits == [1]
