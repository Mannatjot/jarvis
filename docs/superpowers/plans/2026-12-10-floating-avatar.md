# Floating JARVIS Avatar Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** JARVIS runs in the background with a tray icon. Saying "Jarvis" brings up an animated orb in the
bottom-right corner that fronts the existing voice assistant.

**Architecture:** There is one process. Qt (PySide6 widgets, QPainter on the CPU) runs on the main thread. The
existing asyncio backend (`Orchestrator` and `VoiceAssistant`) runs on a second thread, and the two talk through a
Qt-signal `Bridge`. Existing code only gets small optional hooks.

**Tech Stack:** Python 3.13, PySide6-Essentials, the existing openWakeWord, Silero VAD, faster-whisper, Piper and
Ollama, pywin32, and pytest (with Qt's `offscreen` platform for the UI tests).

**Spec:** `docs/superpowers/specs/2026-12-10-floating-avatar-design.md`

## Global Constraints

- **Dependencies:** the only new one is `PySide6-Essentials`. No OpenGL, QML or 3D, and no GPU use by the UI.
- **Palette:** navy `#071423`, panel `#0c1f33`, cyan `#7fe3ff`, gold `#f2b84b`, danger `#ff7a6b`, text `#d8e6f2`,
  dim `#7d93a8`, line `#1e3a55`.
- **Frame rate:** 30 fps while showing and active, 12 fps while showing and idle, and the timer is stopped while
  hidden.
- **Defaults:**
  - `[ui] hide_after = 10`, `summon_hotkey = "ctrl+alt+j"`, `speak_typed_replies = false`, `avatar_size = 96`
  - `[voice] wake_enabled = true`
- **Window position:** `data/ui_state.json`. The default is the bottom-right of the primary screen's work area with a
  24 px margin.
- **Names:** mutex `Local\JarvisAssistant`, local server `jarvis-assistant`, startup link `Startup\JARVIS.lnk`. The
  old link `Startup\Jarvis.lnk` is moved (never deleted), and only after a Yes, to
  `C:\Users\Lenovo\Jarvis\disabled-startup\`.
- **Safety is unchanged:** approvals, MANUAL dialogs (`security/gui_confirm.ask_yes_no`), the emergency stop and
  the audit log. A typed CONFIRM question with no answer after 60 s counts as No.
- **Shell gotcha:** `\b` and `\n` inside Bash heredocs become control characters. Use the Edit/Write tools for code.
  `tests/test_source_hygiene.py` must stay green.
- **Test commands:** unit tests `.venv\Scripts\python.exe -m pytest -q -m "not live"`; everything
  `.venv\Scripts\python.exe -m pytest -q`.

## Review Focus

1. **No microphone at start, or the mic is unplugged mid-session:** the error state, a bubble message, a retry every
   10 s, and no crash or tight loop. (Task 4 test `test_mic_failure_retries`.)
2. **Ollama not running at logon** (JARVIS may start before it): no warm-up crash, router commands still work, and a
   notice is shown. (Task 4 test `test_warm_up_failure_is_quiet`.)
3. **A saved orb position that's now off screen** (monitor unplugged, DPI change): reset to the bottom-right.
   (Task 2 test `test_offscreen_position_resets`.)
4. **Typing while a voice conversation is running:** the request waits for the orchestrator's lock, and nothing
   deadlocks. (Task 4 test `test_typed_while_voice_busy`.)
5. **Quit with a question pending:** the question answers No, and the process ends within 5 s. (Task 4 test
   `test_shutdown_answers_pending_no`.)

---

### Task 1: Dependency, settings and the local-settings updater

**Files:**
- Modify: `requirements.txt` (add `PySide6-Essentials>=6.8`), `config/settings.py` (new `UiSettings`, `VoiceSettings.wake_enabled`), `config/settings.toml` (`[ui]` block, `wake_enabled`)
- Create: `config/local_update.py`
- Test: `tests/test_ui_settings.py`

**Interfaces:**
- Produces: `Settings.ui: UiSettings` (`hide_after: float = Field(10, ge=2)`, `summon_hotkey: str = "ctrl+alt+j"`,
  `speak_typed_replies: bool = False`, `avatar_size: int = Field(96, ge=48, le=240)`), and
  `VoiceSettings.wake_enabled: bool = True`.
- Produces: `set_local(section: str, key: str, value: str | int | float | bool | None, path: Path = LOCAL_FILE) -> None`.
  It replaces or adds one `key = value` line in `[section]`, adds the section if it's missing, and keeps every other
  line and comment. `None` removes the key.

- [ ] **Step 1: Install.** Run `.venv\Scripts\python.exe -m pip install "PySide6-Essentials>=6.8"`. Expected: it
  installs, and `python -c "import PySide6.QtWidgets"` works.
- [ ] **Step 2: Write the failing tests.**
  - `test_defaults`: `Settings().ui.hide_after == 10`, `.summon_hotkey == "ctrl+alt+j"`, and
    `Settings().voice.wake_enabled is True`.
  - `test_set_local_keeps_comments(tmp_path)`: the file `"# mine\n[n8n]\nhome_place = \"Springfield\"  # city\n"`.
    After `set_local("voice","wake_enabled",False,p)` and `set_local("n8n","home_place","Pune",p)` the text contains
    `# mine`, `home_place = "Pune"`, and `[voice]\nwake_enabled = false`, and `tomllib.loads` parses it.
  - `test_set_local_removes(tmp_path)`: `None` deletes the line.
  - `test_set_local_quotes_paths`: the value `"Mic (Realtek)"` round-trips through `tomllib`.
- [ ] **Step 3: Run them and confirm they fail.** Run `pytest tests/test_ui_settings.py -q`.
- [ ] **Step 4: Implement** the settings fields and `set_local`, writing values with `json.dumps` for strings.
- [ ] **Step 5: Run them and confirm they pass,** together with the whole unit suite.
- [ ] **Step 6: Commit:** `feat(ui): settings for the floating avatar`

### Task 2: The orb widget and the `avatar-demo` command

**Files:**
- Create: `ui/__init__.py`, `ui/theme.py` (palette constants), `ui/ui_state.py`, `ui/avatar.py`
- Modify: `main.py` (the `avatar-demo` command)
- Test: `tests/test_avatar.py` (every test sets `QT_QPA_PLATFORM=offscreen` via an autouse fixture, with one
  session `QApplication`)

**Interfaces:**
- Produces: `class Orb(QWidget)`.
  - Constructor: `Orb(size: int = 96, state_file: Path | None = None)`.
  - Methods: `set_state(name: str, detail: str = "") -> None`, where the name is one of `idle`, `listening`,
    `thinking`, `speaking`, `executing` or `error`; `set_level(x: float) -> None` (0 to 1, smoothed); `appear()`;
    `disappear()`; `fps() -> int` (0 while hidden).
  - Signals: `clicked()`, `moved(QPoint)`, `hovered(bool)`.
  - Window flags: `FramelessWindowHint | WindowStaysOnTopHint | Tool`, with `WA_TranslucentBackground` and
    `WA_ShowWithoutActivating`.
  - It renders by state; error falls back to the previous state after 2 s.
- Produces: `load_position(path) -> QPoint | None`, `save_position(path, QPoint)`, and
  `default_position(screen_rect: QRect, widget_size: QSize, margin=24) -> QPoint`.

- [ ] **Step 1: Write the failing tests.**
  - `test_each_state_draws(state)`: parametrised over the six states. `orb.grab().toImage()` has more than 200
    non-transparent pixels, and the colour at the centre differs between `idle` and `error`.
  - `test_frame_rate`: shown and listening gives 30, shown and idle gives 12, and hidden gives 0.
  - `test_click_vs_drag`: press and release within 3 px emits `clicked`; a 20 px move emits `moved` and not
    `clicked`.
  - `test_position_saved(tmp_path)`.
  - `test_offscreen_position_resets`: a saved `QPoint(9000, 9000)` loads to `default_position(...)`.
  - `test_error_reverts`: after `set_state("error")`, advancing time by 2.1 s returns it to the previous state. Use
    an injectable `clock` callable.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement `Orb`.** Draw with QPainter, a `QTimer` and an injected `clock=time.monotonic`. The
  visuals follow the spec's state list.
- [ ] **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Add `main.py avatar-demo`.** It shows the orb at its default position and cycles through the states
  every 2.5 s (speaking gets a fake sine level), and it quits after one cycle or with `--seconds N`.
- [ ] **Step 6: Measure.** A scratch script runs the demo for 20 s while sampling `psutil.Process().cpu_percent`.
  Expected: about 2% or less of one core while showing, and 0 while hidden. Grab one PNG per state into the
  scratchpad and send it to the user so they can approve the look.
- [ ] **Step 7: Commit:** `feat(ui): animated orb with six states`

### Task 3: Hooks in the voice loop and speaker, and the shared voice builder

**Files:**
- Modify: `voice/voice_loop.py`, `voice/audio_manager.py`, `main.py` (`cmd_voice` uses the builder)
- Create: `voice/stack.py`
- Test: `tests/test_voice_hooks.py` (fakes only)

**Interfaces:**
- Produces:
  - `VoiceAssistant.summon() -> None`: thread-unsafe, so call it on the loop. It starts a conversation as if the wake
    word was heard.
  - `VoiceAssistant.wake_enabled: bool`: while it's False, no wake scoring happens, and `run()` waits on the summon
    event instead of the mic.
  - `VoiceAssistant(..., mic_factory: Callable[[], AsyncContextManager] | None = None)`: when given, the mic is opened
    per conversation while the wake word is off.
- Produces: `Speaker.play(audio, rate, on_level: Callable[[float], None] | None = None) -> bool`, which reports the
  RMS of each block divided by 8000, capped at 1.
- Produces: `@dataclass VoiceStack(wake, vad, stt, tts)` and `load_voice(settings) -> VoiceStack`. It raises
  `FileNotFoundError` like `cmd_voice` does today, and `cmd_voice` calls it.

- [ ] **Step 1: Write the failing tests.**
  - `test_summon_starts_a_conversation`: with a fake mic of silence and a wake score of 0, calling
    `asyncio.get_running_loop().call_later(0.05, a.summon)` and then `run(max_conversations=1)` finishes, and the
    states seen include `listening`.
  - `test_wake_disabled_skips_scoring`: the fake wake counts calls. With `wake_enabled=False`, summon, then run one
    conversation: the count is 0.
  - `test_speaker_levels`: call the speaker's callback logic directly. Factor the block function out as
    `_level(block) -> float`; a sine at amplitude 8000 gives about 0.7, and silence gives 0.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement** the hooks. `run()` waits on
  `asyncio.wait({mic.read(), summon_event.wait()}, FIRST_COMPLETED)` only while the wake word is off; while it's on,
  `run()` checks the event per chunk.
- [ ] **Step 4: Run them and confirm they pass.** Run `pytest -q -m live tests/test_voice_live.py`. Expected:
  6 passed, because the existing voice still works.
- [ ] **Step 5: Commit:** `feat(voice): summon, wake on/off and speech levels`

### Task 4: The backend thread, the bridge and `UiApprover`

**Files:**
- Create: `ui/bridge.py`, `ui/backend.py`, `ui/approver.py`
- Test: `tests/test_ui_backend.py` (a fake orchestrator and fake voice, plus `FakeLLM` where needed)

**Interfaces:**
- Produces: `class Bridge(QObject)` with the signals `state(str, str)`, `heard(str)`, `reply(str)`, `notice(str)`,
  `level(float)`, `ask(str, int)`, `asked_done(int)` and `mic_status(bool, str)`.
- Produces: `map_event(kind: str, data: dict) -> tuple[str, str] | None`.
  - `tool_start` gives `("executing", label)`, for example `open_app {"name":"spotify"}` gives "Opening spotify".
    Other tools get "Working: {tool}".
  - `tool_done` with `ok=False` gives `("error", message[:80])`.
  - Everything else gives `None`.
- Produces: `class Backend` with:
  - `__init__(settings, bridge, *, make_jarvis=None, make_voice=None)` (factories so tests can inject fakes)
  - `start() -> None`, which starts the thread
  - `summon()`, `type_text(text: str)`, `stop()`, `answer(qid: int, yes: bool)`, `set_wake(enabled: bool)` and
    `set_mic(device: str | int | None)`
  - `shutdown(timeout: float = 5) -> None`
- Produces: `class UiApprover` (an Approver), with:
  - `confirm(question) -> bool`: when `typed` is True, it shows only the buttons, with a 60 s timeout that counts as
    No. Otherwise voice and the buttons race, and the first answer wins.
  - `confirm_gui(title, message)`: the existing dialog.
  - the attributes `typed: bool` and `voice: VoiceApprover`.

- [ ] **Step 1: Write the failing tests.**
  - `test_map_event`.
  - `test_typed_command_round_trip`: `type_text("volume 30")` makes the bridge emit `reply` with the orchestrator's
    answer, and the state passes through `thinking` then `idle`.
  - `test_button_answers_typed_question`: the question goes out on `ask`, and `answer(qid, True)` makes `confirm`
    return True.
  - `test_voice_or_button_first_wins`.
  - `test_typed_question_times_out_no`: inject `timeout=0.1`.
  - `test_shutdown_answers_pending_no`.
  - `test_typed_while_voice_busy`: a slow fake request holds the lock, and a typed one completes after it.
  - `test_mic_failure_retries`: the mic factory raises twice and then works. `mic_status(False, …)` is emitted, it
    recovers, and the retry interval can be injected (0.05).
  - `test_warm_up_failure_is_quiet`: the `llm.load` raising `OllamaUnavailable` is logged, and a notice is emitted
    once.
  - `test_stop_calls_emergency_stop`.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement.**
  - The thread runs `asyncio.run(self._main())`.
  - `_main` builds the orchestrator with `notify=self._notify`, which emits `notice` and calls
    `assistant.announce`, and with `on_event` passed to `map_event`.
  - It builds the voice from `load_voice` and `VoiceAssistant`, with
    `on_state=lambda s, d: bridge.state.emit(s.value, d)`.
  - `speaker.play` is wrapped so it passes `on_level=bridge.level.emit`.
  - When the state becomes listening, Qwen is warmed: `GET /api/ps` and then `llm.load()` in a background task.
  - The emergency hotkey works the same way as `start_emergency_stop`.
  - The UI calls in through `loop.call_soon_threadsafe`.
- [ ] **Step 4: Run them and confirm they pass,** together with the whole unit suite.
- [ ] **Step 5: Commit:** `feat(ui): backend thread, bridge and on-screen approvals`

### Task 5: The bubble and the compact panel

**Files:**
- Create: `ui/bubble.py`, `ui/panel.py`
- Test: `tests/test_bubble_panel.py`

**Interfaces:**
- Produces: `class Bubble(QWidget)` with:
  - `show_text(heard: str = "", reply: str = "")`, trimming each to 160 characters with "…"
  - `show_task(label)` and `show_question(question, qid)` (Yes/No buttons, emitting `answered(int, bool)`)
  - `clear_question(qid)`
  - `place_beside(orb_rect: QRect, screen_rect: QRect)`: left of the orb, or right if there's under 300 px of room
- Produces: `class Panel(QWidget)` with:
  - `add_exchange(heard, reply)`, keeping the last 30
  - signals `submitted(str)`, emitted on Enter (and the box is cleared), `stop_clicked()` and
    `answered(int, bool)`
  - `show_question` and `clear_question`, as on the bubble
  - `open_near(orb_rect, screen_rect)`, keeping it on screen; Esc closes it

- [ ] **Step 1: Write the failing tests.**
  - `test_bubble_trims`.
  - `test_bubble_flips_side`: an orb at the left edge gets the bubble on its right.
  - `test_question_buttons_emit`.
  - `test_panel_enter_submits_and_clears`.
  - `test_panel_keeps_30`.
  - `test_panel_stays_on_screen`.
  - `test_stop_button`.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement** with the theme palette: rounded 14 px cards on `#0c1f33` with a 1 px `#1e3a55` border
  and Segoe UI text.
- [ ] **Step 4: Run them and confirm they pass.**
- [ ] **Step 5: Commit:** `feat(ui): reply bubble and compact panel`

### Task 6: The app (tray, single instance, auto-hide, summon hotkey, Start with Windows) and `main.py background`

**Files:**
- Create: `ui/app.py`, `ui/single_instance.py`, `ui/startup.py`, `ui/autohide.py`
- Modify: `main.py` (`background [--after-restart]`, which sets up logging with `console=False`)
- Test: `tests/test_ui_app.py`

**Interfaces:**
- Produces: `class AutoHide`.
  - Constructor: `AutoHide(hide_after: float, clock=time.monotonic)`.
  - `note(state: str, panel_open: bool, hovered: bool) -> None` and `should_hide() -> bool`.
  - It counts down only while the state is idle, the panel is closed and the mouse isn't over the orb.
- Produces: `acquire(name="Local\\JarvisAssistant") -> bool`, `release()`,
  `notify_running(server="jarvis-assistant") -> bool` (it sends `"show"`), and `class ShowServer(QObject)`, which
  listens and emits `show_requested()`.
- Produces: `startup_dir() -> Path` (shell:startup), `is_enabled(dir) -> bool`,
  `enable(dir, python: Path, root: Path) -> Path`, `disable(dir)`, `old_link(dir) -> Path | None` and
  `park_old_link(dir, park_dir) -> Path`. Every function takes `dir`, so tests use `tmp_path`.
- Produces: `class JarvisApp` with `__init__(settings)` and `run() -> int`. It wires everything up:
  - bridge signals go to the orb, bubble and panel
  - `AutoHide` is polled once a second
  - the tray menu is built
  - the summon `HotkeyListener` calls `backend.summon` through the Qt thread

- [ ] **Step 1: Write the failing tests.**
  - `test_autohide_counts_only_when_idle`.
  - `test_single_instance(tmp_path)`: a second `acquire` returns False, and `notify_running` reaches a
    `ShowServer`.
  - `test_startup_link_round_trip(tmp_path)`: the `.lnk` exists and points at pythonw with `main.py background`.
  - `test_old_link_is_moved_not_deleted(tmp_path)`: the parked file exists and the original is gone.
  - `test_app_closing_orb_keeps_backend` (with a fake backend): hiding the orb and closing the panel never call
    `shutdown`, and only the Quit action does.
  - `test_tray_menu_items`: the menu has, in order, "Show JARVIS", "Wake word", "Microphone",
    "Start with Windows", "Restart" and "Quit".
  - `test_tray_click_summons`: an activation with the reason `Trigger` calls `backend.summon`, and
    "Show JARVIS" opens the panel without summoning.
  - `test_tooltip_shows_problem`: `mic_status(False, "No microphone")` puts that text in the tray tooltip.
- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement.** Use `win32event.CreateMutex` and the `QLocalServer`/`QLocalSocket` from QtNetwork.
  Links go through `win32com.client.Dispatch("WScript.Shell").CreateShortcut`. The Microphone submenu comes from
  `sounddevice.query_devices()` inputs (unique names) and calls `set_local("voice","input_device",name)` and then
  `backend.set_mic`. Toggling the wake word calls `set_local` plus `backend.set_wake`. Restart is a detached
  `pythonw main.py background --after-restart` followed by quit.
- [ ] **Step 4: Run them and confirm they pass,** together with the whole unit suite and `test_source_hygiene`.
- [ ] **Step 5: Commit:** `feat(ui): background app with tray, single instance and auto-hide`

### Task 7: Wake calibration, real-world checks and docs

**Files:**
- Create: `scripts/wake_calibrate.py` (prints the live peak score for each phrase you say, for 60 s)
- Modify: `README.md` (a "Floating JARVIS" section covering launch, the tray, settings, Start with Windows and the
  old-Jarvis note, plus the status table and layout), `config/settings.toml` (any tuned thresholds)
- Test: `tests/test_ui_live.py` (marked `live`): `main.py background` starts, `notify_running` shows it, and Quit
  ends the process within 5 s

- [ ] **Step 1:** The user runs `scripts/wake_calibrate.py` and says "Jarvis.", "Jarvis, open notepad", "Hey Jarvis"
  and some normal sentences. Set `wake_threshold` and `wake_confirm` from the numbers, and record them in the
  memory notes.
- [ ] **Step 2:** The user starts JARVIS by double-clicking (not from this shell) and checks:
  - waking with a browser or game in front
  - closing the orb and the panel keeps it running
  - the tray Quit
  - Start with Windows through a real logon
- [ ] **Step 3:** Measure RAM and CPU over 10 minutes while idle and hidden: under 2% CPU on average. Record the
  result.
- [ ] **Step 4:** Run everything: `pytest -q`. Expected: everything passes.
- [ ] **Step 5:** Update the README and memory notes, then commit: `Floating JARVIS: background service and avatar`.
