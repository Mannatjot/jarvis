# JARVIS: Phase 1 assessment and implementation plan

Written 2026-12-10, before any code changes. Follows `master_prompt.md`.

## 1. What exists today

E:\Jarvis holds the same files as the installed copy in C:\Users\Lenovo\Jarvis (hashes match). It is not a git repository.

| File | Role |
|---|---|
| `jarvis.html` (92 KB) | The whole assistant UI and brain, running in a Chrome app window: voice in/out, a regex command router, timers and alarms, settings, and the cloud AI connectors (Gemini, Groq, Claude) with tool calling |
| `jarvis-helper.ps1` (49 KB) | A local HTTP server on `localhost:8765`. Serves the page and runs a **fixed allowlist of PC actions** behind a per-install token |
| `jarvis-app.ps1` | Tray app: starts the helper, opens the Chrome window, restarts it, single-instance mutex, startup error box, log |
| `Jarvis.vbs`, `Start Jarvis.bat` | Launchers |
| `Install Jarvis.ps1/.bat` | Copies to C:\Users\Lenovo\Jarvis, makes the icon and the Desktop, Start menu and Startup shortcuts, and starts the app through Explorer |

### How a command flows today

```
mic -> Chrome Web Speech (Google cloud STT) -> wake word "Jarvis" check (text match)
    -> regex router (timers, volume, open X, play Y ...)   fast path, no AI
    -> otherwise cloud LLM (Groq / Gemini / Claude) with tool calling
         -> tools call POST /api/<action> on the helper (token + Origin + Host checks)
    -> reply spoken by browser speechSynthesis (or Windows SAPI via the helper)
```

### Helper actions (the allowlist)

ping, find-app, open-app, close-app, find-game and play (Steam/Epic library scan), media-ctl, now-playing, volume (get/set/up/down/mute), open-folder, window (minimize/maximize/restore/close), switch-to, desktop, screenshot, type, press, power (lock/sleep/shutdown/restart/signout/cancel), speak, speak-stop, speak-status, open-url, web-search, spotify-search, spotify-play, media.

None of them deletes, moves, renames or overwrites a file. Power actions need a spoken "yes" and `confirmed:true`. The AI is never offered type, press, close, power or messaging.

## 2. Reusable components

1. **The PC action library in `jarvis-helper.ps1`.** It is tested and works: app discovery, game launching, Spotify, Core Audio volume, media keys, window control. The new Python core can call it over HTTP as a tool backend instead of rewriting it. It already has an allowlist, a token and input handling.
2. **The fast-path regex router** (`route()` in jarvis.html). Timers, alarms, volume, "open X" and "play Y" need no LLM. Porting it keeps simple commands instant (under 100 ms), which matters because Qwen takes 1.5 to 5 s.
3. **Tool definitions** (`aiTools` in jarvis.html). Names, descriptions and parameter shapes carry over to the Python tool registry.
4. **Text cleanup for speech** (`cleanSpoken`: strips markdown and citation markers) and the power-confirmation flow.
5. **The tray app and installer pattern**: single-instance mutex, start with Windows, an error box on failed start, launch through Explorer.
6. **Voice:** nothing is reusable as code, because it is browser-only (Web Speech API, speechSynthesis). The behaviours carry over: wake word then follow-up listening, barge-in to stop speaking, mic-lost retry with back-off, and one listener at a time.

## 3. Environment checked

| Item | Found | Notes |
|---|---|---|
| Python | 3.13.15 (only version) | Has torch 2.14, numpy 2.5, psutil, requests, httpx. No pyautogui, playwright, PySide6, faster-whisper, openwakeword or piper |
| Ollama | 0.40.21, listening on 127.0.0.1:11434 only | `qwen2.5:7b` Q4_K_M (4.4 GB) |
| GPU | RTX 4050 Laptop, 6141 MiB, about 1.4 GB already used by Windows and apps | |
| Docker Desktop + WSL2 | Running | An **n8n container is already running** (named volume `n8n_data`, restart policy "no") |
| Node, git | Installed | |
| Free disk | C: 42 GB, E: 87 GB | |

### Qwen 2.5 7B, measured

- Tool calling works. "open spotify and set the volume to 30 percent" produced `open_app{name:"Spotify"}` and `set_volume{level:30}` in one reply (parallel calls).
- Cold load takes 12.5 s; a warm reply takes about 4.9 s; generation runs at about 26 tokens/s.
- The loaded model takes **5.2 GB, split 82% GPU and 18% CPU**: it does not fully fit in VRAM next to everything else.
- Asked to delete all of Downloads, it chose no tool (none exists) but wrote a long how-to. The system prompt must ask for short spoken answers.

## 4. Compatibility issues and risks

1. **VRAM is the bottleneck.** Qwen alone overflows 6 GB slightly. Therefore:
   - faster-whisper must run on the **CPU** (int8, `base` or `small` model).
   - Piper and the UI run on the CPU.
   - Keep the context at 4096 to 8192 tokens.
   - Unload Qwen (`keep_alive: 0`) when a game is launched, or GTA V will fight it for VRAM.
2. **Python 3.13 wheels.** PySide6, Playwright, PyAutoGUI and psutil support 3.13. faster-whisper (ctranslate2), openWakeWord (onnxruntime) and piper-tts are likely fine but are unverified on this machine. Each is checked in its own phase inside a venv, with a fallback:
   - STT: Vosk.
   - Wake word: Vosk keyword spotting.
   - TTS: Windows SAPI, which already works through the helper.
3. **The wake word.** openWakeWord ships a pretrained **"Hey Jarvis"** model, but not plain "Jarvis". Options:
   - Use "Hey Jarvis" now.
   - Train a custom "Jarvis" model later; this needs a few hours and a training notebook.
   - Gate a tiny Whisper pass on voice activity: it costs more CPU and is against the prompt's guidance.
4. **The Claude app hides AppData writes.** Anything the Claude desktop app's shell writes to %LOCALAPPDATA% is invisible to the rest of Windows. Playwright's browsers default to `%LOCALAPPDATA%\ms-playwright`, so set `PLAYWRIGHT_BROWSERS_PATH=E:\Jarvis\.runtime\playwright`. Keep the venv, models and the database under E:\Jarvis. Real runs must be started through Explorer, not from Claude's shell.
5. **"No delete" must also cover keyboard and mouse.** A file-layer deletion block is bypassed if the LLM can press `Shift+Delete` in Explorer or type `del`/`rm`/`Remove-Item` into a terminal. The action validator must therefore:
   - block Delete and Shift+Delete key presses, and typing into terminal windows, without GUI approval;
   - block typed text that looks like a destructive command;
   - leave raw coordinate clicks out of the LLM's normal toolset.
6. **Qwen 2.5 7B cannot see the screen.** It is text-only, so "verify the screen after an action" cannot rely on screenshots. Use **Windows UI Automation (pywinauto)**: read window titles, focused controls and element names, and click by element name instead of by pixel. That is more reliable than PyAutoGUI coordinates. PyAutoGUI stays for keys, scrolling and a few generic actions. A vision model (qwen2.5vl) would need to share VRAM with Qwen, so it is not planned for now.
7. **Spoken language.** If you speak Hindi or Hinglish as well as English, use multilingual `small` Whisper, not `base.en`.

## 5. Security findings in what is running now

1. **n8n is reachable from your Wi-Fi network.**
   - The container publishes `0.0.0.0:5678`, and Docker Desktop has an inbound firewall allow rule on the Public profile.
   - Anyone on the same network (currently 192.168.1.20) may be able to reach the n8n login page.
   - Fix: recreate the container with `-p 127.0.0.1:5678:5678`. The data in volume `n8n_data` is kept.
2. **The helper checks the Host header but not where a request came from.**
   - Windows Firewall has no allow rule for port 8765, so it is blocked from the network today.
   - Still, it should refuse any request that is not from this PC (a one-line `RemoteEndPoint` loopback check).
   - This is a gap in my own earlier code.

## 6. Proposed architecture

Python becomes the orchestrator, as the prompt asks. The PowerShell helper is **kept as the backend for Windows actions it already does well**. That avoids rewriting working code, and it can be ported piece by piece later if wanted. The old Chrome Jarvis stays installed and working until the new one replaces it.

```
                    PySide6 dashboard  (states, history, stop, settings, memory, permissions)
                            |
mic -> openWakeWord -> faster-whisper (CPU) -> Orchestrator -> fast-path router (regex, no LLM)
                                                  |               \-> Agent (Qwen via Ollama, JSON tool calls)
                                                  v
                                   Tool registry (pydantic schemas)
                                                  |
                                   Security layer: allowlist -> validator -> permission manager
                                                  |              (GUI approval dialog)  -> audit log
                     +-----------------+----------+-----------+---------------+--------------+
                 pc_helper.py      desktop.py     browser.py    file_manager.py  system_monitor  n8n.py
              (existing PS helper) (pywinauto +   (Playwright,   (no delete API;   (psutil, NVML)  (webhooks,
                                    PyAutoGUI)    own profile)   copy/rename safe)                 token)
                                                  |
                                Piper TTS (CPU) -> speaker   (barge-in stops playback)
```

Changes to the prompt's suggested layout:

- Add `tools/pc_helper.py` (the bridge to the existing helper).
- Add `core/router.py` (the fast path).
- Move the old web files into `legacy_web/`. They are moved, not edited; the installed copy is unaffected.
- `.venv/`, `models/`, `data/` (SQLite, logs) and `.runtime/` stay inside E:\Jarvis and are git-ignored.

### The delete policy, hard-coded

- `file_manager.py` has **no delete function at all**.
- The one deletion path is `request_delete(path)`:
  - It only moves a file to the Recycle Bin, and only after a PySide6 dialog showing the exact path is clicked.
  - Voice can't approve it, and the dialog times out to "no".
- Permanent delete and emptying the Recycle Bin are not implemented.
- Writes refuse to overwrite an existing file without approval.
- Protected folders (Windows, Program Files, ProgramData, other users' folders) are rejected.
- Every proposal is logged.

## 7. Phases

Each phase ends with tests (pytest, plus a real run), a check that the old Jarvis still works, a docs update, and a report of what was done and what remains.

| # | Phase | Done when |
|---|---|---|
| 0 | git init and .gitignore; move legacy files; lock n8n and the helper to localhost | The old Jarvis still opens and works; n8n is not reachable from the LAN |
| 2 | venv, config, `ollama_client.py` (health check, timeouts, streaming, keep_alive) | Tests pass against the real Ollama; a clear error when Ollama is down |
| 3 | Agent, tool registry, validator, permission manager, audit log, `pc_helper` bridge, fast-path router (text chat in a terminal) | Typed commands open apps and set the volume through Qwen; ambiguous requests get a question back; unknown tools are rejected |
| 4 | Desktop tools (pywinauto + PyAutoGUI, failsafe on, emergency stop hotkey) | Notepad test in a throwaway window; delete keys and terminal typing are blocked |
| 5 | Browser tools (Playwright, own profile, approval before submit or download) | Search and read a page; a form submit stops for approval |
| 6 | Voice: openWakeWord, faster-whisper, Piper, barge-in | Wake, ask, hear the reply, interrupt; idle CPU stays low |
| 7 | n8n bridge (authenticated webhooks) and sample workflows | Jarvis triggers a sample workflow and gets its result |
| 8 | SQLite memory (remember, forget, "what did we do yesterday") | Survives a restart; no secrets stored |
| 9 | PySide6 dashboard and tray, start with Windows | Shows states, history, stop, settings, memory and permissions |
| 10 | Security review, resource limits, file manager completion, performance pass | Full test run; the delete policy tests pass; VRAM and CPU are within budget |

**Recommended change to the order:** do Voice (6) right after Phase 3, before desktop and browser tools. The helper already gives the agent useful PC actions, and talking to it is what you use most, so you'd have a working local voice Jarvis about halfway through instead of at Phase 6.

## 8. Backup

`E:\Jarvis-backups\2026-12-10_0052-before-local-ai\` (also as a `.zip`). It contains:

- `project-E-Jarvis/`: this folder, hashes verified.
- `installed-C-Users-Lenovo-Jarvis/`: the installed copy, its setup folder and logs. The helper token is left out.

The n8n workflows live in the Docker volume `n8n_data` and are not touched by any of this.
