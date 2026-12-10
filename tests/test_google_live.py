"""Gmail and Google Calendar through the real n8n, once the JARVIS Google sign-in is connected.

  pytest -m live tests/test_google_live.py
Writing tests (a Gmail draft, a calendar event, both visible in your account) run only with
JARVIS_GOOGLE_WRITE_TESTS=1.
"""

import asyncio
import os

import httpx
import pytest

from config.settings import load_settings
from integrations.n8n import N8nClient, load_catalog, load_token

pytestmark = [pytest.mark.live]
S = load_settings()
TOKEN = load_token(S.n8n.token_path(S.paths.root))
CAT = load_catalog()


def call(name, **inputs):
    async def go():
        c = N8nClient(S.n8n.url, TOKEN, timeout=60)
        try:
            return await c.run(CAT[name], inputs)
        finally:
            await c.aclose()
    return asyncio.run(go())


@pytest.fixture(autouse=True, scope="module")
def google_connected():
    """Checked when the live tests run, not when the file is loaded (a unit-test run must not call Google)."""
    try:
        httpx.get(f"{S.n8n.url}/healthz", timeout=3, trust_env=False)
        first = call("calendar_next")
    except Exception as e:                               # n8n down or not set up
        pytest.skip(f"n8n is not reachable: {e}")
    say = first.get("say", "")
    if first.get("ok") is False and ("connect" in say.lower() or "couldn't reach" in say):
        pytest.skip("the JARVIS Google sign-in isn't connected yet (see README)")


def test_mail_check():
    r = call("mail_check")
    assert r["ok"] is True and isinstance(r["unread"], int), r
    assert r["say"].startswith(("You have", "No unread"))


def test_mail_read_returns_text_for_the_ai():
    r = call("mail_read")
    if r.get("ok") is False:
        assert "I found no email" in r["say"]
    else:
        assert {"from", "subject", "text"} <= set(r) and "say" not in r      # the AI sums it up


def test_calendar_today_and_next():
    today, nxt = call("calendar", day="today"), call("calendar_next")
    assert today["ok"] is True and (today["say"].startswith("Today you have") or today["say"].startswith("Nothing")), today
    assert nxt["ok"] is True, nxt
    bad = call("calendar", day="blursday")
    assert bad["ok"] is False and "didn't understand" in bad["say"]


@pytest.mark.skipif(os.environ.get("JARVIS_GOOGLE_WRITE_TESTS") != "1", reason="writes to your Google account")
def test_draft_and_event_are_created():
    d = call("mail_draft", subject="JARVIS test draft", body="This draft was made by JARVIS's tests. You can delete it.")
    assert d["ok"] is True and "won't send it" in d["say"], d
    e = call("calendar_add", title="JARVIS test event", date="tomorrow", time="11:11 pm", minutes="5")
    assert e["ok"] is True and "Added JARVIS test event" in e["say"], e
