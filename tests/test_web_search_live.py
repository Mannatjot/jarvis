"""Web search against the real SearXNG container (scripts/setup_searxng.py).

Run with:  pytest -m live tests/test_web_search_live.py
"""

import httpx
import pytest

from config.settings import load_settings
from tests.fakes import FakeApprover, FakeHelper
from tools.web_search import SearxClient

pytestmark = [pytest.mark.live]
S = load_settings()

try:
    httpx.get(f"{S.search.url}/healthz", timeout=3, trust_env=False)
except httpx.HTTPError:
    pytest.skip("SearXNG is not running", allow_module_level=True)


@pytest.mark.anyio
@pytest.mark.parametrize("query, expect", [
    ("capital of australia", "canberra"),
    ("who wrote the novel Dune", "herbert"),
    ("bitcoin price", "$"),
])
async def test_real_searches(query, expect):
    client = SearxClient(S.search.url)
    try:
        results = await client.search(query)
    finally:
        await client.aclose()
    assert results, "no results"
    assert any(expect in f"{r.title} {r.snippet}".lower() for r in results), [r.title for r in results]


@pytest.mark.anyio
async def test_same_search_twice_stays_good():
    """Bing in the browser degraded on repeats; SearXNG must not."""
    client = SearxClient(S.search.url)
    try:
        for _ in range(3):
            results = await client.search("capital of australia")
            assert any("canberra" in r.title.lower() for r in results[:3]), [r.title for r in results]
    finally:
        await client.aclose()


@pytest.mark.anyio
async def test_qwen_answers_a_fresh_question_from_searxng(tmp_path):
    try:
        httpx.get(f"{S.ollama.url}/api/version", timeout=2, trust_env=False)
    except httpx.HTTPError:
        pytest.skip("Ollama is not running")
    from core.orchestrator import Orchestrator
    settings = S.model_copy(update={
        "paths": S.paths.model_copy(update={"data": tmp_path}),
        "browser": S.browser.model_copy(update={"show_window": False, "profile_dir": str(tmp_path / "profile")})})
    jarvis = Orchestrator(settings, FakeApprover(say_yes=False, click_yes=False), helper=FakeHelper())
    results = []
    jarvis.agent.on_event = lambda k, d: results.append(d.get("message", "")) if k == "tool_done" else None
    try:
        r = await jarvis.handle("Who won the last FIFA World Cup?")
    finally:
        await jarvis.aclose()
    assert results and "SearXNG" in results[0], results[:1]
    assert r.via == "agent" and r.text
