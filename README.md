# JARVIS

A voice assistant for this Windows PC that runs locally: Qwen 2.5 7B through Ollama, with a controlled tool layer. It is being built in phases from `master_prompt.md`. See `docs/phase1-assessment.md` for the architecture and plan.

## Status

| Phase | What | State |
|---|---|---|
| 1 | Inspect the existing project, back it up, plan | Done (2026-12-10) |
| 0 | git, move the old web Jarvis to `legacy_web/`, lock the helper and n8n to this PC | Done |
| 2 | Settings, logging, Ollama client, `main.py check/chat` | Done |
| 3 | Agent, tool registry, security layer, bridge to the PC helper | Next |
| 6 | Voice (moved up, comes after 3) | |
| 4, 5, 7–10 | Desktop, browser, n8n, memory, dashboard, hardening | |

The old Chrome Jarvis (`legacy_web/`, installed in `C:\Users\Lenovo\Jarvis`) keeps working until the new one replaces it.

## Setup

Needs Python 3.11+ and [Ollama](https://ollama.com) with the model pulled:

```powershell
ollama pull qwen2.5:7b
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Use

```powershell
.\.venv\Scripts\python.exe main.py check   # Is Ollama up? Loads the model; shows speed and GPU share
.\.venv\Scripts\python.exe main.py chat    # text chat; Ctrl+C stops a reply, "exit" quits
```

## Settings

Defaults are in `config/settings.toml`. Put personal changes in `config/local_settings.toml`, which has the same layout but only the keys you change. That file is not committed. Ollama must be on this PC unless you set `allow_remote = true`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -m "not live"   # unit tests, no Ollama needed
.\.venv\Scripts\python.exe -m pytest -m live         # against the real Ollama + Qwen
```

## Layout so far

```
main.py                 entry point (check, chat)
config/settings.py      typed settings, localhost-only check
config/settings.toml    defaults
core/ollama_client.py   async Ollama client: health, chat + tool calls, streaming, load/unload
core/logging_setup.py   rotating log in data/logs/
tests/                  unit tests + live tests (-m live)
legacy_web/             the previous Chrome/PowerShell Jarvis (still the installed one)
docs/                   assessment and plan
```

`data/`, `models/`, `.runtime/` and `.venv/` are local only (git-ignored).

## Ports (all on 127.0.0.1 only)

- 11434: Ollama
- 8765: the old Jarvis PC helper, which refuses non-loopback requests
- 5678: n8n in Docker (`-p 127.0.0.1:5678:5678`, volume `n8n_data`, restart unless-stopped)
