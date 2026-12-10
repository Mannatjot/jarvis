"""JARVIS's inbox: a tiny HTTP server on 127.0.0.1 where n8n sends notifications.

  POST /notify   header X-Jarvis-Token: <token>   body {"text": "...", "source": "..."}
  GET  /health   -> {"ok": true}

n8n in Docker reaches it as http://host.docker.internal:<port>/notify (Docker Desktop forwards
that to this PC's loopback). The text is only shown or spoken, never run as a command: a
notification can't make JARVIS do anything.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
from collections.abc import Callable

log = logging.getLogger(__name__)

MAX_BODY = 16 * 1024
MAX_TEXT = 400
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", text)).strip()[:MAX_TEXT]


class InboxServer:
    def __init__(self, port: int, token: str, on_message: Callable[[str, str], None], host: str = "127.0.0.1"):
        self.host, self.port, self.token, self.on_message = host, port, token, on_message
        self._server: asyncio.base_events.Server | None = None
        self.received: list[tuple[str, str]] = []

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        log.info("inbox listening on %s:%s", self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def bound_port(self) -> int:
        return self._server.sockets[0].getsockname()[1] if self._server else self.port

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, body = await asyncio.wait_for(self._respond(reader), timeout=10)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, ValueError):
            status, body = 400, {"ok": False, "error": "bad request"}
        data = json.dumps(body).encode()
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 413: "Too Large"}[status]
        try:
            writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    async def _respond(self, reader: asyncio.StreamReader) -> tuple[int, dict]:
        head = await reader.readuntil(b"\r\n\r\n")
        if len(head) > 8192:
            return 400, {"ok": False, "error": "headers too big"}
        lines = head.decode("latin-1").split("\r\n")
        method, path, _ = (lines[0].split(" ", 2) + ["", ""])[:3]
        headers = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:] if ":" in l)}
        if method == "GET" and path == "/health":
            return 200, {"ok": True}
        if path != "/notify":
            return 404, {"ok": False, "error": "not found"}
        if method != "POST":
            return 400, {"ok": False, "error": "use POST"}
        if not hmac.compare_digest(headers.get("x-jarvis-token", "").encode(), self.token.encode()):
            log.warning("inbox: request with a wrong or missing token")
            return 401, {"ok": False, "error": "wrong token"}
        length = int(headers.get("content-length", "0") or 0)
        if length > MAX_BODY:
            return 413, {"ok": False, "error": "too large"}
        raw = await reader.readexactly(length) if length else b""
        try:
            msg = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return 400, {"ok": False, "error": "body must be JSON"}
        text = clean_text(str(msg.get("text", ""))) if isinstance(msg, dict) else ""
        if not text:
            return 400, {"ok": False, "error": "no text"}
        source = clean_text(str(msg.get("source", "n8n")))[:60] or "n8n"
        self.received.append((text, source))
        try:
            self.on_message(text, source)
        except Exception:
            log.exception("inbox: showing a notification failed")
        return 200, {"ok": True}
