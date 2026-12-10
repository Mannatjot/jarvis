"""Unit tests for core.ollama_client against a fake Ollama (no real server needed)."""

import asyncio
import json
import time

import httpx
import pytest

from config.settings import OllamaSettings
from core.ollama_client import (ModelMissing, OllamaClient, OllamaResponseError, OllamaTimeout,
                                OllamaUnavailable)

pytestmark = pytest.mark.anyio
SETTINGS = OllamaSettings()


def client_with(handler) -> OllamaClient:
    return OllamaClient(SETTINGS, transport=httpx.MockTransport(handler))


def reply(message: dict, **extra) -> httpx.Response:
    return httpx.Response(200, json={"model": "qwen2.5:7b", "message": message, "done": True,
                                     "done_reason": "stop", **extra})


# ---------------------------------------------------------------- health

async def test_health_ok():
    def h(req):
        if req.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.21"})
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}, {"name": "llama3:latest"}]})
    async with client_with(h) as c:
        health = await c.health()
    assert health.ok and health.model_installed and health.version == "0.40.21"


async def test_health_model_missing():
    def h(req):
        if req.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.21"})
        return httpx.Response(200, json={"models": [{"name": "llama3:latest"}]})
    async with client_with(h) as c:
        health = await c.health()
    assert not health.ok and "ollama pull qwen2.5:7b" in health.message


async def test_health_server_down_does_not_raise():
    def h(req):
        raise httpx.ConnectError("refused", request=req)
    async with client_with(h) as c:
        health = await c.health()
    assert not health.ok and "Ollama" in health.message


# ---------------------------------------------------------------- chat

async def test_chat_sends_settings_and_returns_text():
    seen = {}
    def h(req):
        seen.update(json.loads(req.content))
        return reply({"role": "assistant", "content": " Hello. "}, eval_count=10, eval_duration=500_000_000)
    async with client_with(h) as c:
        r = await c.chat([{"role": "user", "content": "hi"}])
    assert r.content == "Hello." and r.tool_calls == []
    assert r.tokens_per_second == pytest.approx(20.0)
    assert seen["stream"] is False and seen["model"] == "qwen2.5:7b"
    assert seen["options"]["num_ctx"] == 8192 and seen["keep_alive"] == "10m"
    assert "tools" not in seen


async def test_chat_parses_tool_calls_dict_and_string_args():
    def h(req):
        return reply({"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "open_app", "arguments": {"name": "Spotify"}}},
            {"function": {"name": "set_volume", "arguments": '{"level": 30}'}},
        ]})
    async with client_with(h) as c:
        r = await c.chat([{"role": "user", "content": "x"}], tools=[{"type": "function"}])
    assert [(t.name, t.arguments) for t in r.tool_calls] == [("open_app", {"name": "Spotify"}),
                                                             ("set_volume", {"level": 30})]
    assert all(t.parse_error is None for t in r.tool_calls)


async def test_chat_bad_tool_arguments_are_flagged_not_dropped():
    def h(req):
        return reply({"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "open_app", "arguments": "{name: Spotify"}}]})
    async with client_with(h) as c:
        r = await c.chat([], tools=[{"type": "function"}])
    (call,) = r.tool_calls
    assert call.arguments == {} and call.parse_error and call.raw_arguments == "{name: Spotify"


async def test_chat_recovers_tool_call_written_as_text():
    text = 'Sure.\n<tool_call>\n{"name": "open_app", "arguments": {"name": "Steam"}}\n</tool_call>'
    def h(req):
        return reply({"role": "assistant", "content": text})
    async with client_with(h) as c:
        r = await c.chat([], tools=[{"type": "function"}])
    assert [(t.name, t.arguments) for t in r.tool_calls] == [("open_app", {"name": "Steam"})]
    assert r.content == "Sure."


async def test_text_tool_call_ignored_when_no_tools_offered():
    text = '<tool_call>{"name": "open_app", "arguments": {}}</tool_call>'
    def h(req):
        return reply({"role": "assistant", "content": text})
    async with client_with(h) as c:
        r = await c.chat([])
    assert r.tool_calls == []


async def test_model_missing_error():
    def h(req):
        return httpx.Response(404, json={"error": "model 'qwen2.5:7b' not found"})
    async with client_with(h) as c:
        with pytest.raises(ModelMissing) as e:
            await c.chat([])
    assert "ollama pull" in e.value.user_message


async def test_server_error():
    def h(req):
        return httpx.Response(500, json={"error": "out of memory"})
    async with client_with(h) as c:
        with pytest.raises(OllamaResponseError) as e:
            await c.chat([])
    assert "out of memory" in e.value.detail


async def test_connection_refused():
    def h(req):
        raise httpx.ConnectError("refused", request=req)
    async with client_with(h) as c:
        with pytest.raises(OllamaUnavailable):
            await c.chat([])


async def test_read_timeout():
    def h(req):
        raise httpx.ReadTimeout("slow", request=req)
    async with client_with(h) as c:
        with pytest.raises(OllamaTimeout):
            await c.chat([])


async def test_unreadable_reply():
    def h(req):
        return httpx.Response(200, json={"done": True})
    async with client_with(h) as c:
        with pytest.raises(OllamaResponseError):
            await c.chat([])


# ---------------------------------------------------------------- streaming

def lines(*objs) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objs)


async def test_stream_yields_pieces_until_done():
    body = lines({"message": {"content": "Hel"}, "done": False},
                 {"message": {"content": "lo."}, "done": False},
                 {"message": {"content": ""}, "done": True})
    async with client_with(lambda req: httpx.Response(200, content=body)) as c:
        out = [p async for p in c.chat_stream([])]
    assert out == ["Hel", "lo."]


async def test_stream_error_midway():
    body = lines({"message": {"content": "Hel"}, "done": False}, {"error": "model crashed"})
    async with client_with(lambda req: httpx.Response(200, content=body)) as c:
        with pytest.raises(OllamaResponseError):
            [p async for p in c.chat_stream([])]


async def test_stream_model_missing():
    async with client_with(lambda req: httpx.Response(404, json={"error": "model 'x' not found"})) as c:
        with pytest.raises(ModelMissing):
            [p async for p in c.chat_stream([])]


async def test_stream_can_be_cancelled_quickly():
    """Interrupting a reply ("Jarvis, stop") must not wait for the model to finish."""
    async def slow_body():
        yield json.dumps({"message": {"content": "first"}, "done": False}).encode() + b"\n"
        await asyncio.sleep(30)
        yield b""

    got = []
    async def consume(c):
        async for piece in c.chat_stream([]):
            got.append(piece)

    async with client_with(lambda req: httpx.Response(200, content=slow_body())) as c:
        task = asyncio.create_task(consume(c))
        while not got:
            await asyncio.sleep(0.01)
        t0 = time.perf_counter()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert time.perf_counter() - t0 < 1.0
    assert got == ["first"]


# ---------------------------------------------------------------- load / unload

async def test_unload_sends_keep_alive_zero():
    seen = {}
    def h(req):
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"done": True})
    async with client_with(h) as c:
        await c.unload()
    assert seen == {"model": "qwen2.5:7b", "keep_alive": 0}



async def test_chat_retries_once_when_the_model_crashes_while_loading():
    calls = []
    def h(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(500, json={"error": "llama-server process has terminated: exit status 0xc0000409: CUDA error"})
        return reply({"role": "assistant", "content": "Hi."})
    async with client_with(h) as c:
        r = await c.chat([{"role": "user", "content": "hi"}])
    assert r.content == "Hi." and len(calls) == 2


async def test_other_server_errors_are_not_retried():
    calls = []
    def h(req):
        calls.append(1)
        return httpx.Response(500, json={"error": "something else"})
    async with client_with(h) as c:
        with pytest.raises(OllamaResponseError):
            await c.chat([{"role": "user", "content": "hi"}])
    assert len(calls) == 1
