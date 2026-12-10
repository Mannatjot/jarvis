"""Async client for the local Ollama server.

Everything the rest of JARVIS needs from the LLM goes through here:
health checks, one-shot chat with tool calls, streamed chat for speaking
sentence by sentence, and loading/unloading the model (to free VRAM for games).

Failures become OllamaError subclasses carrying a short, speakable
`user_message`, so the voice layer never has to read a stack trace aloud.
Cancelling the awaiting task (asyncio) aborts the HTTP request, which is how
"Jarvis, stop" will interrupt a long reply.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from config.settings import OllamaSettings

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- errors

_LOAD_CRASH = re.compile(r"llama-server|process has terminated|CUDA error|load failed|model runner has unexpectedly stopped",
                         re.I)


class OllamaError(Exception):
    """Base class. `user_message` is safe to show or speak to the user."""

    def __init__(self, user_message: str, detail: str = ""):
        super().__init__(f"{user_message} {detail}".strip())
        self.user_message = user_message
        self.detail = detail


class OllamaUnavailable(OllamaError):
    """The server can't be reached (not running, wrong port)."""


class ModelMissing(OllamaError):
    """The configured model isn't pulled."""


class OllamaTimeout(OllamaError):
    """The server took too long."""


class OllamaResponseError(OllamaError):
    """The server answered with an error or something unreadable."""


# ---------------------------------------------------------------- results

@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]
    raw_arguments: str | None = None   # set when arguments came as text
    parse_error: str | None = None     # set when that text wasn't valid JSON


@dataclass(frozen=True)
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    done_reason: str = ""
    seconds: float = 0.0
    eval_tokens: int = 0
    tokens_per_second: float | None = None


@dataclass(frozen=True)
class Health:
    ok: bool
    message: str
    version: str = ""
    models: tuple[str, ...] = ()
    model_installed: bool = False


# ---------------------------------------------------------------- helpers

def _norm(name: str) -> str:
    """'qwen2.5' and 'qwen2.5:latest' are the same model to Ollama."""
    return name if ":" in name else f"{name}:latest"


_TOOL_CALL_TAG = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)


def _parse_tool_call(name: str, args: Any) -> ToolCall:
    if isinstance(args, dict):
        return ToolCall(name=name, arguments=args)
    if args is None or args == "":
        return ToolCall(name=name, arguments={})
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
        except json.JSONDecodeError as e:
            return ToolCall(name=name, arguments={}, raw_arguments=args, parse_error=str(e))
        if isinstance(parsed, dict):
            return ToolCall(name=name, arguments=parsed, raw_arguments=args)
        return ToolCall(name=name, arguments={}, raw_arguments=args, parse_error="arguments are not a JSON object")
    return ToolCall(name=name, arguments={}, raw_arguments=repr(args), parse_error="unsupported argument type")


def _tool_calls_from_message(msg: dict) -> list[ToolCall]:
    calls = []
    for c in msg.get("tool_calls") or []:
        fn = c.get("function") or {}
        if fn.get("name"):
            calls.append(_parse_tool_call(str(fn["name"]), fn.get("arguments")))
    return calls


def _tool_calls_from_text(content: str) -> tuple[list[ToolCall], str]:
    """Qwen sometimes writes <tool_call>{...}</tool_call> as plain text when
    Ollama's parser misses it. Recover those calls and strip them from the text."""
    calls = []
    for m in _TOOL_CALL_TAG.finditer(content):
        try:
            obj = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("name"):
            calls.append(_parse_tool_call(str(obj["name"]), obj.get("arguments")))
    if calls:
        content = _TOOL_CALL_TAG.sub("", content).strip()
    return calls, content


# ---------------------------------------------------------------- client

class OllamaClient:
    def __init__(self, settings: OllamaSettings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.model = settings.model
        self._http = httpx.AsyncClient(
            base_url=settings.url,
            timeout=httpx.Timeout(connect=settings.connect_timeout, read=settings.read_timeout,
                                  write=10.0, pool=5.0),
            transport=transport,
            trust_env=False,   # never route local traffic through a system proxy
        )

    async def __aenter__(self) -> "OllamaClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # -- low level ------------------------------------------------------

    def _translate(self, e: Exception) -> OllamaError:
        if isinstance(e, httpx.TimeoutException):
            if isinstance(e, httpx.ConnectTimeout):
                return OllamaUnavailable("I can't reach Ollama. Is the Ollama app running?", str(e))
            return OllamaTimeout("The local AI model took too long to answer.", str(e))
        if isinstance(e, (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError)):
            return OllamaUnavailable("I can't reach Ollama. Is the Ollama app running?", str(e))
        return OllamaResponseError("Something went wrong talking to the local AI model.", repr(e))

    def _check(self, r: httpx.Response) -> dict:
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 200:
            return data
        err = str(data.get("error") or r.text[:200])
        if r.status_code == 404 and "not found" in err.lower():
            raise ModelMissing(
                f"The model {self.model} isn't installed. Run: ollama pull {self.model}", err)
        raise OllamaResponseError(f"Ollama returned an error ({r.status_code}).", err)

    async def _get(self, path: str) -> dict:
        try:
            r = await self._http.get(path)
        except httpx.HTTPError as e:
            raise self._translate(e) from e
        return self._check(r)

    async def _post(self, path: str, payload: dict) -> dict:
        try:
            r = await self._http.post(path, json=payload)
        except httpx.HTTPError as e:
            raise self._translate(e) from e
        return self._check(r)

    def _options(self, options: dict | None) -> dict:
        base = {"num_ctx": self.settings.num_ctx, "temperature": self.settings.temperature}
        return {**base, **(options or {})}

    # -- public API -------------------------------------------------------

    async def version(self) -> str:
        return str((await self._get("/api/version")).get("version", ""))

    async def list_models(self) -> list[str]:
        data = await self._get("/api/tags")
        return [m.get("name", "") for m in data.get("models") or [] if m.get("name")]

    async def health(self) -> Health:
        """Never raises: returns a Health describing what's wrong."""
        try:
            version = await self.version()
            models = await self.list_models()
        except OllamaError as e:
            return Health(ok=False, message=e.user_message)
        installed = _norm(self.model) in {_norm(m) for m in models}
        if not installed:
            return Health(ok=False, version=version, models=tuple(models),
                          message=f"Ollama is running, but {self.model} isn't installed. Run: ollama pull {self.model}")
        return Health(ok=True, version=version, models=tuple(models), model_installed=True,
                      message=f"Ollama {version} is running with {self.model}.")

    async def chat(self, messages: Sequence[dict], tools: Sequence[dict] | None = None, *,
                   options: dict | None = None, keep_alive: str | None = None) -> ChatResult:
        """One complete reply. Tool calls are parsed but never executed here."""
        payload: dict[str, Any] = {
            "model": self.model, "messages": list(messages), "stream": False,
            "options": self._options(options),
            "keep_alive": keep_alive or self.settings.keep_alive,
        }
        if tools:
            payload["tools"] = list(tools)
        t0 = time.perf_counter()
        try:
            data = await self._post("/api/chat", payload)
        except OllamaResponseError as e:
            # The model's server process can die while loading (seen once: a CUDA error on this GPU);
            # Ollama starts a fresh one on the next request, which then works. One retry.
            if not _LOAD_CRASH.search(e.detail):
                raise
            log.warning("chat: the model's server crashed while loading, trying once more: %s", e.detail[:160])
            await asyncio.sleep(1.5)
            data = await self._post("/api/chat", payload)
        seconds = time.perf_counter() - t0

        msg = data.get("message")
        if not isinstance(msg, dict):
            raise OllamaResponseError("The local AI model sent back an unreadable answer.", json.dumps(data)[:200])
        content = str(msg.get("content") or "")
        calls = _tool_calls_from_message(msg)
        if not calls and tools:
            calls, content = _tool_calls_from_text(content)

        eval_count = int(data.get("eval_count") or 0)
        eval_ns = int(data.get("eval_duration") or 0)
        result = ChatResult(
            content=content.strip(), tool_calls=calls, model=str(data.get("model", self.model)),
            done_reason=str(data.get("done_reason", "")), seconds=seconds, eval_tokens=eval_count,
            tokens_per_second=(eval_count / (eval_ns / 1e9)) if eval_ns else None,
        )
        log.info("chat: %.1fs, %d tokens, %d tool call(s)", seconds, eval_count, len(calls))
        return result

    async def chat_stream(self, messages: Sequence[dict], *, options: dict | None = None,
                          keep_alive: str | None = None) -> AsyncIterator[str]:
        """Yield the reply text piece by piece (no tools)."""
        payload = {
            "model": self.model, "messages": list(messages), "stream": True,
            "options": self._options(options),
            "keep_alive": keep_alive or self.settings.keep_alive,
        }
        try:
            async with self._http.stream("POST", "/api/chat", json=payload) as r:
                if r.status_code != 200:
                    await r.aread()
                    self._check(r)
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        raise OllamaResponseError("The local AI model sent back an unreadable answer.", line[:200])
                    if chunk.get("error"):
                        raise OllamaResponseError("The local AI model stopped with an error.", str(chunk["error"]))
                    piece = (chunk.get("message") or {}).get("content") or ""
                    if piece:
                        yield piece
                    if chunk.get("done"):
                        return
        except httpx.HTTPError as e:
            raise self._translate(e) from e

    async def load(self) -> float:
        """Load the model into memory now (avoids a slow first answer). Returns seconds taken."""
        t0 = time.perf_counter()
        await self._post("/api/generate", {"model": self.model, "keep_alive": self.settings.keep_alive})
        return time.perf_counter() - t0

    async def unload(self) -> None:
        """Free the model's VRAM right away, e.g. before a game starts."""
        await self._post("/api/generate", {"model": self.model, "keep_alive": 0})

    async def loaded_models(self) -> list[dict]:
        """What's in memory now, with how much is on the GPU."""
        return list((await self._get("/api/ps")).get("models") or [])
