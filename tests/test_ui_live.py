"""The real floating JARVIS, as a separate process: it starts, a second launch reaches it, and Quit
ends it within 5 seconds. Needs the voice models; uses the real microphone if there is one."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from ui.single_instance import notify_running

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[1]


def _wait(cond, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def test_background_starts_shows_and_quits():
    if notify_running(timeout_ms=300, message="ping"):
        pytest.skip("a JARVIS is already running: quit it from the tray first")
    proc = subprocess.Popen([sys.executable, str(ROOT / "main.py"), "background"], cwd=str(ROOT))
    try:
        # up once it answers on its pipe (the backend has loaded by then: it starts before the event loop)
        assert _wait(lambda: proc.poll() is None and notify_running(timeout_ms=300, message="ping"), 90), \
            "JARVIS didn't come up"
        second = subprocess.run([sys.executable, str(ROOT / "main.py"), "background"], cwd=str(ROOT), timeout=30)
        assert second.returncode == 0 and proc.poll() is None       # the second copy handed over and left
        t = time.monotonic()
        assert notify_running(message="quit")
        assert _wait(lambda: proc.poll() is not None, 5), "Quit took longer than 5 s"
        print(f"quit in {time.monotonic() - t:.1f} s, exit code {proc.returncode}")
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
