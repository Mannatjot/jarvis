import asyncio
import json

import httpx
import pytest

from core.timers import TimerService, parse_duration, say_duration
from tools.pc_helper import HelperUnavailable, PcHelper

pytestmark = pytest.mark.anyio


# ---------------------------------------------------------------- helper bridge

async def test_sends_token_and_localhost_host(tmp_path):
    (tmp_path / "token-8765.txt").write_text("abc123\n", encoding="utf-8")
    seen = {}
    def h(req):
        seen.update(host=req.headers["host"], token=req.headers["x-jarvis-token"], path=req.url.path,
                    body=json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "level": 40})
    helper = PcHelper(tmp_path, transport=httpx.MockTransport(h))
    assert (await helper.call("volume", {"cmd": "get"}))["level"] == 40
    assert seen == {"host": "localhost:8765", "token": "abc123", "path": "/api/volume", "body": {"cmd": "get"}}
    await helper.aclose()


async def test_rereads_token_after_403(tmp_path):
    tok = tmp_path / "token-8765.txt"
    tok.write_text("old", encoding="utf-8")
    def h(req):
        if req.headers["x-jarvis-token"] == "new":
            return httpx.Response(200, json={"ok": True})
        tok.write_text("new", encoding="utf-8")          # helper restarted with a new token
        return httpx.Response(403, json={"ok": False})
    helper = PcHelper(tmp_path, transport=httpx.MockTransport(h))
    assert (await helper.call("ping"))["ok"]
    await helper.aclose()


async def test_starts_helper_when_not_running(tmp_path):
    (tmp_path / "token-8765.txt").write_text("t", encoding="utf-8")
    state = {"up": False, "starts": 0}
    def h(req):
        if not state["up"]:
            raise httpx.ConnectError("refused", request=req)
        return httpx.Response(200, json={"ok": True})
    def starter():
        state["starts"] += 1
        state["up"] = True
    helper = PcHelper(tmp_path, transport=httpx.MockTransport(h), starter=starter)
    assert (await helper.call("ping"))["ok"] and state["starts"] == 1
    await helper.aclose()


async def test_not_running_and_not_allowed_to_start(tmp_path):
    def h(req):
        raise httpx.ConnectError("refused", request=req)
    helper = PcHelper(tmp_path, transport=httpx.MockTransport(h), start_if_missing=False)
    with pytest.raises(HelperUnavailable):
        await helper.call("ping")
    await helper.aclose()


# ---------------------------------------------------------------- timers

@pytest.mark.parametrize("text,seconds", [
    ("5 minutes", 300), ("an hour and 30 minutes", 5400), ("90 seconds", 90), ("half an hour", 1800),
    ("2 hrs", 7200), ("ten minutes", 600), ("1.5 hours", 5400), ("for 45 secs", 45), ("nothing here", None),
    ("extra seconds", None),
])
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


def test_say_duration():
    assert say_duration(5400) == "1 hour and 30 minutes"
    assert say_duration(61) == "1 minute and 1 second"
    assert say_duration(3661) == "1 hour, 1 minute and 1 second"


async def test_timer_fires_and_cancels():
    fired = []
    t = TimerService(fired.append)
    t.add(0, "stretch")
    t.add(60, "")
    await asyncio.sleep(0.05)
    assert fired == ["Reminder: stretch."] and len(t.pending()) == 1
    assert t.cancel_all() == 1 and t.pending() == []
