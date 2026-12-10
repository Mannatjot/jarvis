"""SearXNG search with a mock HTTP transport, and the search order: SearXNG -> Bing -> Wikipedia."""

import httpx
import pytest

from config.settings import SearchSettings, Settings
from core.tool_registry import ToolRegistry
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover
from tests.test_browser import FakeBrowser
from tools.browser import build_browser_tools
from tools.web_search import SearchUnavailable, SearxClient

CANBERRA = {"results": [
    {"title": "Canberra - Wikipedia", "url": "https://en.wikipedia.org/wiki/Canberra",
     "content": "Canberra is the capital city of Australia.", "engines": ["google cse"]},
    {"title": "Router page", "url": "http://192.168.1.1/admin", "content": "capital australia"},
    {"title": "Odd", "url": "javascript:alert(1)", "content": "x"},
    {"title": "Britannica", "url": "https://www.britannica.com/place/Canberra", "content": "federal capital of Australia"},
], "answers": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"]]}


def searx(handler) -> SearxClient:
    return SearxClient("http://127.0.0.1:8888", transport=httpx.MockTransport(handler))


@pytest.mark.anyio
async def test_parses_results_and_drops_local_or_odd_links():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json=CANBERRA)
    res = await searx(handler).search("capital of australia")
    assert [r.title for r in res] == ["Canberra - Wikipedia", "Britannica"]
    assert seen[0].url.params["format"] == "json" and seen[0].url.host == "127.0.0.1"


@pytest.mark.anyio
async def test_instant_answers_come_first():
    res = await searx(lambda req: httpx.Response(200, json={"results": CANBERRA["results"][:1],
                                                            "answers": [{"answer": "1 USD = 83.2 INR"}]})).search("usd inr")
    assert res[0].title == "Instant answer" and "83.2" in res[0].snippet


@pytest.mark.anyio
@pytest.mark.parametrize("handler", [
    lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused")),
    lambda req: httpx.Response(403, text="Forbidden"),
    lambda req: httpx.Response(200, text="<html>not json</html>"),
])
async def test_problems_raise_search_unavailable(handler):
    with pytest.raises(SearchUnavailable):
        await searx(handler).search("x")


def tools(tmp_path, client, browser=None):
    b = browser or FakeBrowser()
    b.started = True
    reg = ToolRegistry(PermissionManager(FakeApprover()), AuditLogger(tmp_path))
    reg.register_all(build_browser_tools(b, searx=client))
    return reg, b


@pytest.mark.anyio
async def test_searxng_is_used_first_and_bing_is_not_touched(tmp_path):
    reg, b = tools(tmp_path, searx(lambda req: httpx.Response(200, json=CANBERRA)))
    r = await reg.execute("browser_search", {"query": "capital of australia"}, "llm")
    assert r.ok and "SearXNG" in r.message and "Canberra" in r.message and "information only" in r.message
    assert not any(x[0] == "search" for x in b.log)


@pytest.mark.anyio
async def test_falls_back_to_bing_when_searxng_is_down(tmp_path):
    reg, b = tools(tmp_path, searx(lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused"))))
    r = await reg.execute("browser_search", {"query": "capital of australia"}, "llm")
    assert r.ok and "bing.com" in r.message and ("search", "capital of australia") in b.log


@pytest.mark.anyio
async def test_unrelated_searxng_results_also_fall_back(tmp_path):
    junk = {"results": [{"title": "Capital India", "url": "https://capitalindia.com/", "content": "loans"}]}
    reg, b = tools(tmp_path, searx(lambda req: httpx.Response(200, json=junk)))
    r = await reg.execute("browser_search", {"query": "capital of australia"}, "llm")
    assert r.ok and ("search", "capital of australia") in b.log


def test_search_settings():
    assert Settings().search.engine == "searxng"
    with pytest.raises(ValueError):
        SearchSettings(url="http://10.0.0.9:8888")
