"""JARVIS entry point.

    python main.py check   check Ollama + the model, load it, show speed and GPU use
    python main.py chat    text chat with the local model (Ctrl+C stops a reply)

Voice, tools and the dashboard arrive in later phases.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from config.settings import Settings, SettingsError, load_settings
from core.logging_setup import setup_logging
from core.ollama_client import OllamaClient, OllamaError

log = logging.getLogger("jarvis")

SYSTEM_PROMPT = (
    "You are JARVIS, a helpful assistant running locally on the user's Windows PC. "
    "Reply in one to three short sentences that sound natural when read aloud. "
    "No markdown, no bullet points, no emoji. If you are unsure what the user means, ask."
)
MAX_HISTORY = 20   # messages kept besides the system prompt (Phase 3 replaces this with real memory)


async def cmd_check(settings: Settings) -> int:
    async with OllamaClient(settings.ollama) as c:
        health = await c.health()
        print(health.message)
        if not health.ok:
            return 1
        print("Loading the model...", flush=True)
        print(f"Model ready in {await c.load():.1f}s")
        r = await c.chat([{"role": "system", "content": SYSTEM_PROMPT},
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
    async with OllamaClient(settings.ollama) as c:
        health = await c.health()
        if not health.ok:
            print(health.message)
            return 1
        print(f"{name} (local, {settings.ollama.model}). Type 'exit' to quit, Ctrl+C stops a reply.\n")
        history: list[dict] = []
        while True:
            try:
                text = (await asyncio.to_thread(input, "You: ")).strip()
            except EOFError:
                break
            if not text:
                continue
            if text.lower() in {"exit", "quit", "bye"}:
                break
            history.append({"role": "user", "content": text})
            messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history[-MAX_HISTORY:]]
            print(f"{name}: ", end="", flush=True)
            reply = []
            try:
                async for piece in c.chat_stream(messages):
                    reply.append(piece)
                    print(piece, end="", flush=True)
            except asyncio.CancelledError:          # Ctrl+C while answering: stop the reply, keep chatting
                asyncio.current_task().uncancel()
                print(" [stopped]")
            except OllamaError as e:
                log.warning("chat failed: %s", e)
                print(f"\n({e.user_message})")
                history.pop()
                continue
            print()
            if reply:
                history.append({"role": "assistant", "content": "".join(reply)})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis", description="JARVIS local assistant")
    parser.add_argument("command", choices=["check", "chat"], nargs="?", default="check")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except SettingsError as e:
        print(f"Your settings have a problem: {e}")
        return 2
    log_file = setup_logging(settings.paths.logs, console=True)
    log.info("starting: %s", args.command)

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
