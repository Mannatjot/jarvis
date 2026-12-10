"""Bridge to the existing PowerShell PC helper (legacy_web/jarvis-helper.ps1).

The helper already does the Windows-specific work well (Start menu app search,
Steam/Epic games, Spotify, Core Audio volume, window control) behind a fixed list
of actions, a per-install token and a loopback-only check. Python calls it over
HTTP instead of rewriting it.

If the helper isn't running (the old Jarvis app isn't open), it is started hidden.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)


class HelperUnavailable(Exception):
    user_message = "The PC helper isn't running and couldn't be started."


class PcHelper:
    def __init__(self, install_dir: Path, port: int = 8765, *, timeout: float = 20.0,
                 start_if_missing: bool = True, transport: httpx.AsyncBaseTransport | None = None,
                 starter=None, start_wait: float = 12.0):
        self.install_dir = install_dir
        self.port = port
        self.token_file = install_dir / f"token-{port}.txt"
        self.script = install_dir / "jarvis-helper.ps1"
        self.start_if_missing = start_if_missing
        self._starter = starter or self._start_process
        self._token: str | None = None
        self._start_lock = asyncio.Lock()
        self.start_wait = start_wait
        # The helper only answers requests addressed to "localhost:<port>", so that is the Host header.
        # The connection goes to 127.0.0.1 itself: "localhost" tries IPv6 first, and on Windows each
        # refused address costs ~2 s.
        self._http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=timeout,
                                       headers={"Host": f"localhost:{port}"}, transport=transport, trust_env=False)

    async def aclose(self) -> None:
        await self._http.aclose()

    def _read_token(self) -> str:
        try:
            return self.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _start_process(self) -> None:
        if not self.script.exists():
            raise HelperUnavailable(f"{self.script} not found")
        # A hidden console, not DETACHED_PROCESS: PowerShell with no console at all exits at once, silently.
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
             "-File", str(self.script), "-Port", str(self.port), "-Background", "-NoBrowser"],
            cwd=str(self.install_dir), creationflags=flags, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def _post(self, action: str, body: dict) -> httpx.Response:
        if self._token is None:
            self._token = self._read_token()
        return await self._http.post(f"/api/{action}", json=body, headers={"X-Jarvis-Token": self._token})

    async def _ensure_started(self) -> None:
        async with self._start_lock:
            try:
                if (await self._post("ping", {})).status_code in (200, 403):
                    return
            except httpx.TransportError:
                pass
            log.info("PC helper not running; starting it")
            self._starter()
            # By the clock, not by tries: on Windows a refused connection itself takes ~2 s.
            deadline = asyncio.get_running_loop().time() + self.start_wait
            while asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.25)
                try:
                    self._token = self._read_token()
                    if (await self._post("ping", {})).status_code == 200:
                        return
                except httpx.TransportError:
                    continue
            raise HelperUnavailable("timed out waiting for the helper")

    async def ensure_running(self) -> bool:
        """Start the helper ahead of the first command (at JARVIS's start). Never raises."""
        try:
            await self._ensure_started()
            return True
        except (HelperUnavailable, httpx.HTTPError, OSError) as e:
            log.warning("PC helper couldn't be started: %s", e)
            return False

    async def call(self, action: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        try:
            r = await self._post(action, body)
        except httpx.TransportError:
            if not self.start_if_missing:
                raise HelperUnavailable("not running")
            await self._ensure_started()
            r = await self._post(action, body)
        if r.status_code == 403:                     # token changed (helper restarted): read it again
            self._token = self._read_token()
            r = await self._post(action, body)
        if r.status_code != 200:
            raise HelperUnavailable(f"helper answered {r.status_code}")
        data = r.json()
        log.debug("helper %s %s -> %s", action, body, data)
        return data if isinstance(data, dict) else {"ok": False, "error": "bad reply"}
