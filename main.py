"""JARVIS entry point.

    python main.py check   check Ollama + the model, load it, show speed and GPU use
    python main.py chat    type commands and questions; JARVIS acts on the PC (Ctrl+C stops a request)
    python main.py voice   talk to it: "Hey Jarvis, ..." (Ctrl+C quits)
    python main.py mic     10-second microphone and wake word check
    python main.py audit   show the last actions from the audit log

The dashboard arrives in a later phase.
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
    if settings.search.engine == "searxng":
        await check_search(settings)
    if settings.n8n.enabled:
        await check_n8n(settings)
    return 0


async def check_search(settings: Settings) -> None:
    from tools.web_search import SearchUnavailable, SearxClient
    client = SearxClient(settings.search.url)
    try:
        results = await client.search("capital of australia")
        print(f"Search (SearXNG): {len(results)} results, first: {results[0].title if results else 'none'}")
    except SearchUnavailable as e:
        print(f"Search: {e}. Web search falls back to Bing; set up SearXNG with scripts/setup_searxng.py.")
    finally:
        await client.aclose()


async def check_n8n(settings: Settings) -> None:
    from integrations.n8n import N8nClient, N8nError, load_catalog, load_token
    token = load_token(settings.n8n.token_path(settings.paths.root))
    client = N8nClient(settings.n8n.url, token)
    try:
        if not await client.healthy():
            print(f"n8n: not reachable at {settings.n8n.url} (start Docker Desktop and the n8n container).")
        elif not token:
            print("n8n: running, but not set up for JARVIS. Run scripts/setup_n8n.py once.")
        else:
            try:
                print("n8n:", (await client.run(load_catalog()["ping"], {})).get("say", "answered."))
            except N8nError as e:
                print("n8n:", e)
    finally:
        await client.aclose()


def start_emergency_stop(settings: Settings, jarvis: Orchestrator):
    """Global hotkey that stops whatever JARVIS is doing, from any app."""
    from core.emergency_stop import HotkeyListener
    loop = asyncio.get_running_loop()
    key = settings.desktop.emergency_hotkey
    try:
        listener = HotkeyListener(key, lambda: loop.call_soon_threadsafe(jarvis.emergency_stop))
    except ValueError as e:
        print(f"  (The emergency stop hotkey '{key}' is not valid: {e})")
        return None
    if listener.start():
        print(f"Emergency stop: press {key.upper()} in any app, or slam the mouse into a screen corner.")
        return listener
    print(f"  (Couldn't register the emergency stop hotkey {key.upper()}: another app uses it. "
          "Pick another in config/local_settings.toml, [desktop] emergency_hotkey.)")
    return None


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
          "Ctrl+C stops the current request.")
    stopper = start_emergency_stop(settings, jarvis)
    await jarvis.start_services()
    print()
    try:
        while True:
            try:
                text = (await asyncio.to_thread(input, "You: ")).strip().lstrip("﻿")
            except EOFError:
                break
            if not text:
                continue
            if text.lower() in {"exit", "quit", "bye"}:
                break
            try:
                reply = await jarvis.handle(text, channel="typed")
            except asyncio.CancelledError:        # Ctrl+C: stop this request, keep chatting
                asyncio.current_task().uncancel()
                print("  [stopped]")
                continue
            print(f"{name}: {reply.text}  ({reply.via}, {reply.seconds:.1f}s)")
    finally:
        if stopper:
            stopper.stop()
        await jarvis.aclose()
    return 0


_STATE_TEXT = {"idle": "Waiting for \"Hey Jarvis\"", "listening": "Listening...", "thinking": "Thinking",
               "speaking": "Speaking"}


async def cmd_voice(settings: Settings) -> int:
    from voice.audio_manager import Microphone, Speaker
    from voice.stack import load_voice
    from voice.voice_loop import VoiceApprover, VoiceAssistant

    vs = settings.voice
    print("Loading voice models...", flush=True)
    try:
        voice = await load_voice(settings)
    except FileNotFoundError as e:
        print(f"A voice model is missing: {e}")
        return 1
    wake, vad, stt, tts = voice.wake, voice.vad, voice.stt, voice.tts

    holder: dict = {}

    def notify(msg: str) -> None:
        print(f"  [{msg}]")
        if "assistant" in holder:
            holder["assistant"].announce(msg)

    approver = VoiceApprover()
    jarvis = Orchestrator(settings, approver, notify=notify, on_event=show_event)

    async def handle(text: str) -> str:
        print(f"You: {text}")
        reply = await jarvis.handle(text, channel="voice")
        print(f"JARVIS: {reply.text}  ({reply.via}, {reply.seconds:.1f}s)")
        return reply.text

    last = {"state": None}

    def on_state(state, detail: str) -> None:
        if state.value != last["state"]:
            last["state"] = state.value
            print(f"[{_STATE_TEXT[state.value]}]", flush=True)

    # Load Qwen in the background so the first question isn't slow; simple commands work meanwhile.
    async def warm_llm() -> None:
        try:
            await jarvis.llm.load()
        except OllamaError as e:
            print(f"  ({e.user_message} Simple commands still work.)")
    warm = asyncio.create_task(warm_llm())
    stopper = None

    try:
        async with Microphone(vs.input_device) as mic:
            assistant = VoiceAssistant(vs, mic, Speaker(vs.output_device), Speaker(vs.output_device),
                                       wake, vad, stt, tts, handle, on_state=on_state,
                                       wake_only=lambda: jarvis.game_mode is not None)
            approver.assistant = holder["assistant"] = assistant
            jarvis.stop_hooks.append(assistant.speaker.stop)
            stopper = start_emergency_stop(settings, jarvis)
            await jarvis.start_services()
            print("Ready. Say \"Hey Jarvis\", then your command. Press Ctrl+C to quit.\n")
            await assistant.run()
    except Exception as e:
        if type(e).__name__ == "PortAudioError":
            print(f"I can't use the microphone ({e}). Check Settings > Privacy & security > Microphone, "
                  "and that 'Let desktop apps access your microphone' is on.")
            return 1
        raise
    finally:
        warm.cancel()
        if stopper:
            stopper.stop()
        await jarvis.aclose()
    return 0


async def cmd_mic(settings: Settings, seconds: int = 10) -> int:
    """Microphone check: a live level bar plus the wake word score."""
    import numpy as np
    from voice.audio_manager import Microphone
    from voice.wake_word import WakeWord

    wake = WakeWord(settings.paths.models / "openwakeword", settings.voice.wake_model)
    print(f"Talk normally for {seconds} seconds, and say \"Hey Jarvis\" a couple of times.\n")
    peak_level, best, loop = 0.0, 0.0, asyncio.get_running_loop()
    async with Microphone(settings.voice.input_device) as mic:
        end = loop.time() + seconds
        while loop.time() < end:
            chunk = await mic.read()
            rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            level = min(1.0, np.log10(1 + rms) / 4)            # rough loudness, 0..1
            score = wake.score(chunk)
            peak_level, best = max(peak_level, level), max(best, score)
            bar = "#" * int(level * 40)
            mark = ("  <- Hey Jarvis!" if score >= settings.voice.wake_threshold
                    else "  <- maybe: Whisper checks" if settings.voice.wake_confirm and score >= settings.voice.wake_confirm
                    else "")
            print(f"\r{bar:<40} {score:.2f}{mark:<28}", end="", flush=True)
    print("\n")
    if peak_level < 0.3:
        print("I heard almost nothing. Check that the right microphone is the default in Windows Sound settings, "
              "that it isn't muted (some laptops have a mic-mute key), and raise its input volume.")
    elif best < (settings.voice.wake_confirm or settings.voice.wake_threshold):
        print(f"The microphone works, but \"Hey Jarvis\" only scored {best:.2f} (needs "
              f"{settings.voice.wake_confirm or settings.voice.wake_threshold}). Try a little louder or closer.")
    elif best < settings.voice.wake_threshold:
        print(f"Good: \"Hey Jarvis\" scored {best:.2f}. That is below the instant trigger "
              f"({settings.voice.wake_threshold}), so Whisper double-checks it heard \"Jarvis\" first.")
    else:
        print(f"All good: the microphone works and \"Hey Jarvis\" scored {best:.2f}.")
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


def cmd_avatar_demo(settings: Settings, seconds: float | None) -> int:
    """Shows the orb in the bottom-right corner and goes through its states, 2.5 s each."""
    import math
    import time

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from ui.avatar import STATES, Orb
    app = QApplication.instance() or QApplication([])
    orb = Orb(settings.ui.avatar_size, settings.paths.data / "ui_state.json")
    orb.place(app.primaryScreen().availableGeometry())
    orb.appear()
    t0 = time.monotonic()
    order = [*STATES, "idle"]

    def step() -> None:
        i = int((time.monotonic() - t0) / 2.5)
        if i < len(order) and orb.state != order[i] and not (order[i] == "idle" and orb.state == "error"):
            orb.set_state(order[i])
            print(f"  {order[i]}", flush=True)
        orb.set_level(0.5 + 0.45 * math.sin((time.monotonic() - t0) * 7) * math.sin((time.monotonic() - t0) * 2.3))

    ticker = QTimer()
    ticker.timeout.connect(step)
    ticker.start(40)
    QTimer.singleShot(int((seconds or len(order) * 2.5) * 1000), app.quit)
    print("The orb is in the bottom-right corner. Drag it anywhere; it remembers where you leave it.")
    return app.exec()


def cmd_memory(settings: Settings, words: list[str]) -> int:
    """See and change what JARVIS remembers:
      memory                     list everything
      memory forget N            forget item N (asks first)
      memory change N new text   change item N
      memory history [day]       what was said that day (default today)"""
    from memory.database import MemoryRefused, MemoryStore, day_range
    store = MemoryStore(settings.memory.path(settings.paths.root, settings.paths.data))
    try:
        if not words or words[0] == "list":
            items = store.items()
            print(f"Memory file: {store.path}")
            if not items:
                print("Nothing remembered yet.")
            for it in items:
                print(f"{it.id:>4}  {it.describe()}   ({it.source}, {it.updated[:10]})")
            apps = ", ".join(f"{t} ({n})" for t, n in store.frequent("app", 8))
            if apps:
                print(f"\nApps opened most: {apps}")
            return 0
        if words[0] == "forget" and len(words) == 2 and words[1].isdigit():
            it = store.get(int(words[1]))
            if it is None:
                print(f"There's no item {words[1]}.")
                return 1
            if input(f"Forget {it.describe()}? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Kept.")
                return 0
            store.remove(it.id)
            print("Forgotten.")
            return 0
        if words[0] == "change" and len(words) >= 3 and words[1].isdigit():
            try:
                print("Now:", store.update(int(words[1]), " ".join(words[2:])).describe())
            except MemoryRefused as e:
                print(e)
                return 1
            return 0
        if words[0] == "history":
            rng = day_range(" ".join(words[1:]) or "today")
            if rng is None:
                print("I didn't understand that day.")
                return 1
            turns = store.turns(rng[0], rng[1])
            print(f"{len(turns)} exchanges {rng[2]}:")
            for t in turns:
                print(f"{t.at[11:16]}  you: {t.user_text}\n       JARVIS ({t.via}): {t.reply}")
            return 0
        print(cmd_memory.__doc__)
        return 2
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis", description="JARVIS local assistant")
    parser.add_argument("command", choices=["check", "chat", "voice", "background", "mic", "audit", "memory", "avatar-demo"], nargs="?", default="check")
    parser.add_argument("words", nargs="*", help="for memory: list | forget N | change N text | history [day]")
    parser.add_argument("--after-restart", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--quit", action="store_true", help="with background: stop the running JARVIS")
    parser.add_argument("--dashboard", action="store_true", help="with background: open the dashboard")
    parser.add_argument("--seconds", type=float, default=None, help="how long the mic check (10) or avatar demo runs")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except SettingsError as e:
        print(f"Your settings have a problem: {e}")
        return 2
    # pythonw (the Startup shortcut) has no console to write to
    log_file = setup_logging(settings.paths.logs, console=args.command != "background" and sys.stderr is not None)
    log.info("starting: %s", args.command)

    if args.command == "audit":
        return cmd_audit(settings)
    if args.command == "memory":
        return cmd_memory(settings, args.words)
    if args.command == "avatar-demo":
        return cmd_avatar_demo(settings, args.seconds)
    if args.command in ("background", "voice"):
        from core.game_mode import lower_priority
        lower_priority()                                  # a game always wins over JARVIS for the CPU
    if args.command == "background" and args.quit:
        from ui.single_instance import notify_running
        if notify_running(message="quit"):
            print("Asked JARVIS to quit.")
            return 0
        print("JARVIS isn't running.")
        return 1
    if args.command == "background":
        from ui.app import JarvisApp
        try:
            return JarvisApp(settings).run(after_restart=args.after_restart, dashboard=args.dashboard)
        except Exception:
            log.exception("the floating JARVIS stopped")
            return 1
    if args.command == "mic":
        return asyncio.run(cmd_mic(settings, int(args.seconds or 10)))
    run = {"check": cmd_check, "chat": cmd_chat, "voice": cmd_voice}[args.command]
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
