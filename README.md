# JARVIS

A voice assistant for this Windows PC that runs locally: Qwen 2.5 7B through Ollama, with a controlled tool layer. It is being built in phases from `master_prompt.md`. See `docs/phase1-assessment.md` for the architecture and plan.

## Status

| Phase | What | State |
|---|---|---|
| 1 | Inspect the existing project, back it up, plan | Done (2026-12-10) |
| 0 | git, move the old web Jarvis to `legacy_web/`, lock the helper and n8n to this PC | Done |
| 2 | Settings, logging, Ollama client, `main.py check/chat` | Done |
| 3 | Agent, tool registry, security layer, bridge to the PC helper, fast-path router | Done (2026-12-10) |
| 6 | Voice (moved up, comes after 3) | Next |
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
.\.venv\Scripts\python.exe main.py chat    # type commands/questions; JARVIS acts on the PC. Ctrl+C stops a request
.\.venv\Scripts\python.exe main.py audit   # the last 25 actions from the audit log
```

## How a request is handled

```
text -> router (core/router.py)         instant: "open spotify", "volume 30", "pause", timers, "type X into notepad"
     -> otherwise agent (core/agent.py)  Qwen picks tools; tool results go back to it

every action, from either path:
  ToolRegistry.execute (core/tool_registry.py)
    1 allowlist      config/permissions.py: tools not listed can't even be registered
    2 validation     security/action_validator.py: exact schema, no extra fields; delete commands or Delete keys -> MANUAL
    3 live precheck  keystrokes aimed at a terminal -> MANUAL
    4 permission     security/permission_manager.py: SAFE runs; CONFIRM asks yes/no;
                     MANUAL needs a click on a Windows dialog (voice can't approve; no answer in 60 s = No)
    5 run            with a timeout; errors become short messages
    6 audit          data/audit/audit.jsonl: every request, decision and result
```

The AI model only sees tools marked `llm=True`. Typing, key presses, closing windows and apps, locking the PC and power are your own direct commands only. There is no tool that deletes, moves, renames or writes files.

Windows actions go through the existing PowerShell helper (`tools/pc_helper.py`). If the old Jarvis isn't running, the helper is started hidden.

## Settings

Defaults are in `config/settings.toml`. Put personal changes in `config/local_settings.toml`, which has the same layout but only the keys you change. That file is not committed. Ollama must be on this PC unless you set `allow_remote = true`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -m "not live"   # unit tests, no Ollama needed
.\.venv\Scripts\python.exe -m pytest -m live         # against the real Ollama + Qwen
```

## Layout so far

```
main.py                       entry point (check, chat, audit)
config/settings.py            typed settings, localhost-only check
config/settings.toml          defaults
config/permissions.py         the tool allowlist and risk levels
core/ollama_client.py         async Ollama client: health, chat + tool calls, streaming, load/unload
core/orchestrator.py          router first, then agent; one request at a time
core/router.py                fast path for common commands (no AI)
core/agent.py                 Qwen tool-calling loop
core/tool_registry.py         the only way any action runs
core/conversation.py          history and system prompt
core/timers.py                timers, reminders, duration parsing
core/logging_setup.py         rotating log in data/logs/
security/                     validator, permission manager, GUI confirm dialog, audit log
tools/pc_helper.py            bridge to the PowerShell helper
tools/applications.py         apps, music, volume, folders, websites, windows, keyboard, power
tools/foreground.py           which window is in front (keystroke safety)
tests/                        unit tests + live tests (-m live)
legacy_web/             the previous Chrome/PowerShell Jarvis (still the installed one)
docs/                   assessment and plan
```

`data/`, `models/`, `.runtime/` and `.venv/` are local only (git-ignored).

## Ports (all on 127.0.0.1 only)

- 11434: Ollama
- 8765: the old Jarvis PC helper, which refuses non-loopback requests
- 5678: n8n in Docker (`-p 127.0.0.1:5678:5678`, volume `n8n_data`, restart unless-stopped)
