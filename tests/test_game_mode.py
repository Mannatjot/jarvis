"""Game mode: while a full-screen app (a game, a full-screen video) is in front, Qwen stays off the GPU.

From the user's GTA session: Qwen held 4.1 of the 6 GB of VRAM (loaded on every "Jarvis" and kept for
10 minutes), GTA stuttered, and Qwen took 47 s. The user chose: quick commands stay instant; anything
needing Qwen asks first ("A, ask first"); JARVIS runs at below-normal CPU priority.
"""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from core.game_mode import GameWatch, is_fullscreen
from tests.fakes import FakeApprover, FakeLLM, text_reply
from tests.test_memory import jarvis

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).resolve().parents[1]

MONITOR = (0, 0, 1920, 1080)
CAPTION = 0x00C00000          # WS_CAPTION


class UnloadingLLM(FakeLLM):
    def __init__(self, *script):
        super().__init__(*script)
        self.unloads = 0

    async def unload(self):
        self.unloads += 1


# ---------------------------------------------------------------- detecting a game

@pytest.mark.parametrize("rect,style,expected", [
    ((0, 0, 1920, 1080), 0, True),                     # exclusive or borderless full screen
    ((-8, -8, 1928, 1040), CAPTION, False),             # an ordinary maximised window (title bar, taskbar visible)
    ((0, 0, 1920, 1080), CAPTION, False),               # maximised with an auto-hidden taskbar: still has a title bar
    ((100, 100, 900, 700), 0, False),                   # a small borderless window (the orb, a tooltip)
    ((1920, 0, 3840, 1080), 0, False),                  # full screen, but on another monitor than this one
])
def test_is_fullscreen(rect, style, expected):
    assert is_fullscreen(rect, MONITOR, style) is expected


async def test_game_watch_reports_changes_only():
    seen = []
    answers = iter([None, None, "GTA5.exe", "GTA5.exe", None])
    watch = GameWatch(lambda: next(answers, None), on_change=lambda name: seen.append(name), every=0.01)
    task = asyncio.ensure_future(watch.run())
    await asyncio.sleep(0.15)
    task.cancel()
    assert seen == ["GTA5.exe", None]


# ---------------------------------------------------------------- what JARVIS does in game mode

async def test_entering_game_mode_frees_the_gpu(tmp_path):
    llm = UnloadingLLM()
    j, _ = jarvis(tmp_path, llm)
    try:
        await j.set_game_mode("GTA5.exe")
        assert j.game_mode == "GTA5.exe" and llm.unloads == 1
        await j.set_game_mode(None)
        assert j.game_mode is None and llm.unloads == 1
    finally:
        await j.aclose()


async def test_quick_commands_stay_instant_and_never_ask(tmp_path):
    approver, llm = FakeApprover(), UnloadingLLM()
    j, helper = jarvis(tmp_path, llm, approver)
    try:
        await j.set_game_mode("GTA5.exe")
        r = await j.handle("set the volume to 40")
        assert r.via == "router" and approver.asked == [] and llm.requests == []
    finally:
        await j.aclose()


async def test_a_question_for_the_ai_asks_first_and_no_means_nothing_runs(tmp_path):
    approver, llm = FakeApprover(say_yes=False), UnloadingLLM()
    j, _ = jarvis(tmp_path, llm, approver)
    try:
        await j.set_game_mode("GTA5.exe")
        r = await j.handle("what's a good name for a cat")
        assert len(approver.asked) == 1 and "slow your game" in approver.asked[0]
        assert llm.requests == [] and "after your game" in r.text
    finally:
        await j.aclose()


async def test_yes_runs_the_ai_then_frees_the_gpu_again(tmp_path):
    approver, llm = FakeApprover(say_yes=True), UnloadingLLM(text_reply("How about Biscuit?"))
    j, _ = jarvis(tmp_path, llm, approver)
    try:
        await j.set_game_mode("GTA5.exe")
        unloads = llm.unloads
        r = await j.handle("what's a good name for a cat")
        assert r.text == "How about Biscuit?" and len(llm.requests) == 1 and llm.unloads == unloads + 1
    finally:
        await j.aclose()


async def test_outside_game_mode_nothing_changes(tmp_path):
    approver, llm = FakeApprover(), UnloadingLLM(text_reply("How about Biscuit?"))
    j, _ = jarvis(tmp_path, llm, approver)
    try:
        r = await j.handle("what's a good name for a cat")
        assert r.text == "How about Biscuit?" and approver.asked == [] and llm.unloads == 0
    finally:
        await j.aclose()


async def test_start_services_watches_for_games(tmp_path):
    llm = UnloadingLLM()
    j, _ = jarvis(tmp_path, llm)
    j.game_detector = lambda: "GTA5.exe"
    j.game_check_every = 0.01
    try:
        await j.start_services()
        for _ in range(100):
            if j.game_mode:
                break
            await asyncio.sleep(0.01)
        assert j.game_mode == "GTA5.exe" and llm.unloads == 1
    finally:
        await j.aclose()


def test_lower_priority_sets_below_normal():
    code = ("import win32api, win32process; from core.game_mode import lower_priority; lower_priority(); "
            "print(win32process.GetPriorityClass(win32api.GetCurrentProcess()))")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == str(0x00004000), out.stderr       # BELOW_NORMAL_PRIORITY_CLASS
