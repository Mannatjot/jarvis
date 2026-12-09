"""Tests against the real local Ollama + qwen2.5:7b. Skipped if Ollama isn't running.
Run only these with:  pytest -m live"""

import httpx
import pytest

from config.settings import load_settings
from core.ollama_client import OllamaClient

pytestmark = [pytest.mark.anyio, pytest.mark.live]

SETTINGS = load_settings().ollama


def _ollama_up() -> bool:
    try:
        return httpx.get(f"{SETTINGS.url}/api/version", timeout=2, trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


if not _ollama_up():
    pytest.skip("Ollama is not running", allow_module_level=True)

TOOLS = [
    {"type": "function", "function": {
        "name": "open_app", "description": "Open an installed application by name",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "set_volume", "description": "Set the system volume from 0 to 100",
        "parameters": {"type": "object", "properties": {"level": {"type": "integer"}}, "required": ["level"]}}},
]


async def test_health_reports_model():
    async with OllamaClient(SETTINGS) as c:
        h = await c.health()
    assert h.ok, h.message


async def test_simple_answer():
    async with OllamaClient(SETTINGS) as c:
        r = await c.chat([{"role": "system", "content": "Answer with just the number."},
                          {"role": "user", "content": "What is 2 + 2?"}], options={"temperature": 0})
    assert "4" in r.content


async def test_tool_calls_for_pc_command():
    async with OllamaClient(SETTINGS) as c:
        r = await c.chat([{"role": "system", "content": "You are a Windows assistant. Use tools for PC actions."},
                          {"role": "user", "content": "open spotify and set the volume to 30 percent"}],
                         tools=TOOLS, options={"temperature": 0})
    calls = {t.name: t.arguments for t in r.tool_calls}
    assert calls.get("open_app", {}).get("name", "").lower() == "spotify"
    assert int(calls.get("set_volume", {}).get("level", -1)) == 30


async def test_stream_produces_text():
    async with OllamaClient(SETTINGS) as c:
        pieces = [p async for p in c.chat_stream([{"role": "user", "content": "Say hello in three words."}])]
    assert len(pieces) > 1 and "".join(pieces).strip()


async def test_missing_model_is_reported_cleanly():
    from core.ollama_client import ModelMissing
    s = SETTINGS.model_copy(update={"model": "no-such-model-jarvis-test:1b"})
    async with OllamaClient(s) as c:
        assert not (await c.health()).ok
        with pytest.raises(ModelMissing):
            await c.chat([{"role": "user", "content": "hi"}])
