"""JARVIS entry point.

    python main.py check   check Ollama + the model, load it, show speed and GPU use
    python main.py chat    type commands and questions; JARVIS acts on the PC (Ctrl+C stops a request)
    python main.py audit   show the last actions from the audit log

Voice and the dashboard arrive in later phases.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from config.settings import Settings, SettingsError, load_settings
from core.conversation import SYSTEM_RULES
from core.logging_setup import setup_logging
from core.ollama_client import OllamaClient, OllamaError
from core.orchestrator import Orchestrator
from security.audit_logger import AuditLogger
from security.gui_confirm import ask_yes_no

log = logging.getLogger("jarvis")


class TerminalApprover:
    """Typed yes/no for CONFIRM; a visible Windows dialog for MANUAL (never typed)."""

    async def confirm(self, question: str) -> bool:
        answer = await asyncio.to_thread(input, f"  {question} (yes/no) ")
        return answer.strip().lower() in {"y", "yes", "yeah", "yep", "sure", "ok", "okay", "do it"}

    async def confirm_gui(self, title: str, message: str) -> bool:
        print("  Waiting for your answer in the confirmation window...")
        return await asyncio.to_thread(ask_yes_no, title, message, 60)


def show_event(kind: str, data: dict) -> None:
    if kind == "tool_start":
        args = ", ".join(f"{k}={v!r}" for k, v in (data.get("args") or {}).items())
        print(f"  -> {data['tool']}({args})", flush=True)
    elif kind == "tool_done" and not data.get("ok"):
        print(f"     failed: {data['message']}", flush=True)


async def cmd_check(settings: Settings) -> int:
    async with OllamaClient(settings.ollama) as c:
        health = await c.health()
        print(health.message)
        if not health.ok:
            return 1
        print("Loading the model...", flush=True)
        print(f"Model ready in {await c.load():.1f}s")
        r = await c.chat([{"role": "system", "content": SYSTEM_RULES.format(now="now")},
                          {"role": "user", "content": "Say that you are online, in one short sentence."}])
        speed = f", {r.tokens_per_second:.0f} tokens/s" if r.tokens_per_second else ""
        print(f"Test reply in {r.seconds:.1f}s{speed}: {r.content}")
        for m in await c.loaded_models():
            size, vram = m.get("size") or 0, m.get("size_vram") or 0
            if size:
                print(f"{m.get('name')}: {size / 2**30:.1f} GB in memory, {100 * vram / size:.0f}% on the GPU")
    return 0


async def cmd_chat(settings: Settings) -> int:
    name = settings.assistant.name
    health_client = OllamaClient(settings.ollama)
    health = await health_client.health()
    await health_client.aclose()
    if not health.ok:
        print(health.message)
        print("(Simple commands like 'open spotify' or 'volume 30' still work without it.)")

    jarvis = Orchestrator(settings, TerminalApprover(), notify=lambda msg: print(f"\n[{name}] {msg}"),
                          on_event=show_event)
    print(f"{name} (local, {settings.ollama.model}). Type a command or question; 'exit' quits, "
          "Ctrl+C stops the current request.\n")
    try:
        while True:
            try:
                text = (await asyncio.to_thread(input, "You: ")).strip()
            except EOFError:
                break
            if not text:
                continue
            if text.lower() in {"exit", "quit", "bye"}:
                break
            try:
                reply = await jarvis.handle(text)
            except asyncio.CancelledError:        # Ctrl+C: stop this request, keep chatting
                asyncio.current_task().uncancel()
                print("  [stopped]")
                continue
            print(f"{name}: {reply.text}  ({reply.via}, {reply.seconds:.1f}s)")
    finally:
        await jarvis.aclose()
    return 0


def cmd_audit(settings: Settings) -> int:
    entries = AuditLogger(settings.paths.data / "audit").tail(25)
    if not entries:
        print("The audit log is empty.")
    for e in entries:
        extra = e.get("result") or e.get("why") or ""
        print(f"{e['ts']}  {e['event']:<9} {e.get('source', ''):<4} {e.get('tool', '')}"
              f" {e.get('args', '')}  {e.get('how', '')}  {extra}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis", description="JARVIS local assistant")
    parser.add_argument("command", choices=["check", "chat", "audit"], nargs="?", default="check")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except SettingsError as e:
        print(f"Your settings have a problem: {e}")
        return 2
    log_file = setup_logging(settings.paths.logs, console=True)
    log.info("starting: %s", args.command)

    if args.command == "audit":
        return cmd_audit(settings)
    run = {"check": cmd_check, "chat": cmd_chat}[args.command]
    try:
        return asyncio.run(run(settings))
    except KeyboardInterrupt:
        return 130
    except OllamaError as e:
        log.error("%s", e)
        print(e.user_message)
        return 1
    except Exception:
        log.exception("unexpected error")
        print(f"Unexpected error. Details are in {log_file}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
