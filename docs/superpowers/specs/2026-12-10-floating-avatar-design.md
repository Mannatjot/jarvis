# Floating JARVIS avatar and background service: design

Approved 2026-12-10 (from the user's `dashboard.md`, "Phase 1: Floating Avatar + Background Architecture").
The full dashboard comes later and is out of scope here.

## Intent

JARVIS should feel like a companion living on the PC. It runs quietly in the background all day. When you say "Jarvis",
an animated orb appears in the bottom-right corner and listens straight away, then thinks, acts and answers. When you
stop talking to it, it fades away again. The window is only a frontend for the existing assistant: voice, tools,
memory, permissions and n8n stay as they are.

## Goals

- A background process that starts with Windows (if switched on), with a tray icon (Show, Wake word on/off,
  Microphone, Start with Windows, Restart, Quit), a single instance, and low CPU and RAM use.
- Summoning: the wake word, a click on the tray icon, or an optional hotkey (default `ctrl+alt+j`).
- A floating orb with six states: idle, listening, thinking, speaking (pulses follow the voice), executing (shows the
  task) and error. It is draggable, always on top while showing, has a transparent background, and fades out after a
  configurable idle time.
- A small bubble next to the orb with what was heard and the reply.
- Clicking the orb opens a compact panel: the recent conversation, a text box, Stop, and Yes/No buttons for approvals.
- `main.py voice`, `main.py chat` and every existing test keep working.

## Non-goals and anti-goals

- **Not the dashboard.** No memory, permission or settings screens yet.
- **No cloud audio.** Audio never leaves the PC. The wake word stays offline openWakeWord (option A).
- **Never takes the GPU.** No OpenGL, QML or 3D. Qwen is not loaded at login.
- **Can't be closed by accident.** Closing or hiding the orb never stops JARVIS; only Quit does.
- **No loosening of safety.** Approvals, the deletion rules, the emergency stop and the audit log stay exactly as they
  are. The panel's Yes/No buttons are one more way to answer a CONFIRM question; MANUAL approvals keep their own
  system dialog.
- **No rewrite.** The existing voice loop and orchestrator get small additive hooks, nothing more.

## Constraints

- **Hardware:** RTX 4050 with 6 GB (Qwen uses about 5.4 GB while loaded) and 24 GB RAM. The user also runs ML jobs.
- **Startup has to be set by JARVIS itself.** In this development shell, AppData (including the Startup folder) is
  private to the Claude app, and processes started from it die with the app. So the Startup shortcut is made by
  JARVIS from its tray menu, and real background tests are launched by the user (double-click) or through Explorer.
- **The old Chrome Jarvis** (`C:\Users\Lenovo\Jarvis`) starts with Windows through `Startup\Jarvis.lnk`, with its own
  tray and an optional Chrome wake word. Two Jarvises would both answer.
- **No unnecessary dependencies:** only `PySide6-Essentials` is new.

## Approaches considered

1. **One process: Qt on the main thread, the existing asyncio backend on a second thread, with a Qt-signal bridge
   between them.** Chosen. It's the simplest and lightest, and hiding the window can't stop the backend.
2. A separate backend service and UI process, talking over a local socket. More robust if the UI crashes, but it
   needs an IPC protocol, two lifecycles and twice the memory for little gain.
3. QtAsyncio (one thread). Still a technology preview in PySide6, and it would make every blocking UI call stall
   the voice loop.

Wake word: openWakeWord's `hey_jarvis` model (option A, chosen), tuned to the user's voice. Measured with synthetic
speech: "Jarvis." scores 0.99 at normal speed and 0.39 said slowly (the Whisper double-check covers that); "Jarvis,
what's the time?" in one breath scores 0.15, so it doesn't wake. The rejected alternatives were Picovoice Porcupine
(needs an account and an online key check) and training a custom model.

## Design

### Process and threads

`main.py background` runs under `pythonw` with no console and logs to `data/logs`.

- **Main thread:** `QApplication`, the tray icon, the orb, the bubble and the panel.
- **Backend thread:** its own asyncio loop. It builds the `Orchestrator` and the `VoiceAssistant` the same way
  `cmd_voice` does (shared code, not a copy), and runs `assistant.run()`.
- **`ui/bridge.py`:** a `QObject` with signals. The backend emits them from its thread, and Qt queues them to the UI:
  - `state(name, detail)`, where the name is one of idle, listening, thinking, speaking, executing or error
  - `heard(text)`, `reply(text)` and `notice(text)`
  - `level(float 0..1)`, the speech level
  - `ask(question, id)` and `asked_done(id)`
  - `mic_status(ok, message)`
- **Calls from the UI to the backend** go through `loop.call_soon_threadsafe` or `run_coroutine_threadsafe`:
  `summon()`, `type(text)`, `stop()`, `answer(id, yes)`, `set_wake(enabled)`, `set_mic(device)` and `shutdown()`.

### Hooks added to existing code (additive, all optional)

- **`VoiceAssistant.summon()`:** sets an event that `run()` checks for each mic chunk. When set, it starts a
  conversation as if the wake word was heard.
- **`VoiceAssistant` wake word off:** `run()` skips scoring, and the mic stream is closed while idle. `summon()`
  reopens it, and it closes again after the conversation.
- **`Speaker.play(..., on_level=None)`:** the PortAudio callback works out the RMS of each block it plays and passes
  it on.
- **The orchestrator's `on_event`:** this already gives `tool_start` and `tool_done`. The bridge maps them to executing
  (with a short label, e.g. "Opening Spotify") and, when a tool fails, to a short error flash.
- **Warming Qwen:** it's no longer done at startup. On LISTENING, if Ollama's `/api/ps` says the model isn't loaded,
  `llm.load()` starts in the background so it's ready by the time the speech has been transcribed.
- **`UiApprover`** (an Approver):
  - **CONFIRM from a voice request:** asks by voice and shows Yes/No in the bubble or panel. Whichever answer comes
    first wins.
  - **CONFIRM from a typed request:** buttons only, with a 60-second timeout that counts as No.
  - **MANUAL:** the existing `ask_yes_no` system dialog, unchanged.

### The orb (`ui/avatar.py`)

- **Window:** a frameless, translucent, always-on-top tool window (`Qt.Tool`, so it has no taskbar button), about
  140 px with the orb about 96 px. It's drawn with QPainter (radial gradients, rings and about 24 particles), all on
  the CPU.
- **Colours:** navy `#071423`, panel `#0c1f33`, cyan glow `#7fe3ff`, gold `#f2b84b` and danger `#ff7a6b` (from the
  old Jarvis).
- **Frame rate:** 30 fps while it's showing and active, 12 fps while it's showing and idle, and the timer stops
  completely while hidden.
- **States:**
  - **Idle:** a faint, slow breathing glow.
  - **Listening:** expanding cyan rings and a mic glyph.
  - **Thinking:** particles orbiting at two speeds.
  - **Speaking:** the core and an outer ring pulse with `level`, smoothed.
  - **Executing:** a gold progress arc sweeping round the edge, with the task label in the bubble.
  - **Error:** an orange-red edge flash for about 2 s, then back.
- **Entrance and exit:** it fades and scales in over about 200 ms. It fades out after `hide_after` seconds of
  idle, unless the panel is open or the mouse is over it.
- **Drag and click:** it can be dragged anywhere, and a move of more than 5 px counts as a drag, not a click. Its
  position is saved to `data/ui_state.json`. The default is the bottom-right of the primary screen's work area
  (above the taskbar) with a 24 px margin, and a saved position that's now off screen is reset.
- **Bubble (`ui/bubble.py`):** a small translucent card to the left of the orb (or the right, if there's no room). It
  shows the latest heard text and the reply (trimmed to about 160 characters), task labels, notices and the Yes/No
  buttons.

### The compact panel (`ui/panel.py`)

Clicking the orb opens a frameless rounded card (about 360×440) anchored to it, in the same palette. It holds:

- the last 30 exchanges (from this session, kept in memory)
- a text box: Enter sends the text through the bridge's `type()`. The reply is shown and not spoken (the
  `speak_typed_replies` setting changes that).
- a Stop button: `jarvis.emergency_stop()` plus stopping speech
- Yes/No buttons when a question is pending

Esc or a click outside closes the panel. JARVIS keeps running.

### Tray and lifecycle (`ui/app.py`)

- **Tray menu:**
  - Show JARVIS
  - Wake word ✓
  - Microphone ▸ (the system input devices, with the current one ticked)
  - Start with Windows ✓
  - Restart
  - Quit
- **Tray tooltip:** shows the state, or the problem (mic missing, Ollama down).
- **Tray clicks (builder's call):** a left-click on the tray icon summons JARVIS (shows the orb and listens).
  "Show JARVIS" in the menu shows the orb and opens the panel, without listening. Spoken announcements (timers,
  n8n) also show the orb, with the text in the bubble.
- **Single instance:** a named mutex `Local\JarvisAssistant` (pywin32). A second launch connects to a `QLocalServer`
  named `jarvis-assistant`, asks the running JARVIS to show itself, and exits.
- **Restart:** starts a new detached process with `--after-restart` (it waits up to 10 s for the mutex), then quits.
- **Start with Windows:** creates or removes `Startup\JARVIS.lnk`, which runs `pythonw.exe main.py background` in the
  project folder. Turning it on while the old `Startup\Jarvis.lnk` exists asks, in a dialog, whether to stop the old
  Chrome Jarvis starting with Windows. On yes, that shortcut is moved, not deleted, to
  `C:\Users\Lenovo\Jarvis\disabled-startup\` so it can be put back.
- **Quit:** stops the voice loop and the orchestrator (`aclose`), then exits.
- **Errors:**
  - Mic failure: the error state, a bubble message, and a retry every 10 s.
  - Backend crash: logged, the error state, and the tray offers Restart.
  - Ollama down: simple commands still work, and a notice is shown.

### Settings

New and changed:

```
[ui]
hide_after = 10            # seconds idle before the orb fades out
summon_hotkey = "ctrl+alt+j"   # "" = none
speak_typed_replies = false
avatar_size = 96

[voice]
wake_enabled = true
```

Choices made from the tray (wake word, microphone) are written into `config/local_settings.toml` by a small updater
that only replaces that one key in its section, keeping everything else and the comments. The window position goes to
`data/ui_state.json`, which isn't a setting.

### Testing

- **Unit tests (Qt offscreen platform):**
  - each orb state renders non-empty pixels without errors
  - the bridge maps events to states
  - auto-hide timing
  - click-versus-drag
  - the local-settings updater keeps comments
  - single-instance handover
  - `UiApprover` (voice or button first, timeout = No, typed = buttons only)
  - `summon()` starts a conversation, and wake word off skips scoring
- **Live and manual:**
  - the demo (`main.py avatar-demo`), for the look
  - CPU: 0 while hidden, and the target is 2% or less of one core while showing
  - RAM of the whole process
  - waking with other apps in front
  - closing the orb or panel keeps it running
  - Start with Windows through a real logon
  - `main.py voice` and `chat` still pass
  - the full test suite

### Left to the builder

The exact animation curves and particle maths, the bubble and panel layout details within the palette, the label
wording for tasks, and the module boundaries inside `ui/`.
