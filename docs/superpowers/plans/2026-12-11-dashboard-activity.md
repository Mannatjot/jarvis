# Dashboard + Activity screen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A JARVIS dashboard window whose Activity screen shows, day by day, what the user asked, what JARVIS answered and every action it took, with its outcome and who chose it.

**Architecture:** Requests get an id (`rid`) that the audit logger stamps on every entry recorded during them (a context variable), with `chosen` (you / your question / the AI / n8n) and the tool's readable `summary`. A Qt-free `ActivityReader` joins the conversation log (read-only SQLite) with the audit log (incremental JSONL reads) into `Entry`/`Action` objects; `ui/dashboard.py` draws them in the orb's style. `JarvisApp` opens it from the tray, the panel and the control pipe.

**Tech Stack:** Python 3, PySide6-Essentials (already installed), sqlite3, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-dashboard-activity-design.md`

## Global Constraints

- No new dependencies. CPU drawing only; nothing runs while the window is hidden (no timers, no file reads).
- The dashboard never writes `memory.db` or `audit.jsonl`: SQLite opened with `file:...?mode=ro` URI.
- `audit.jsonl` stays append-only JSONL, same fields plus new ones (`rid`, `chosen`, `summary`).
- Old `memory.db` files must open: missing columns are added.
- Tests never write the user's real `data/audit/` (fix in `tests/conftest.py`, Task 1).
- Colours/fonts only from `ui/theme.py` and `ui/hud.py` (navy/cyan/gold, Bahnschrift display, Segoe UI body, `hud.paint_card`).
- It only shows: no re-run, undo, delete or permission change anywhere in the window.
- Copy, verbatim: "Nothing on this day.", "No problems on this day.", "Working on it…", "(no request recorded)", "chosen by the AI", "from your question", "Problems only", "Today", tray item "Dashboard".
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A line being appended while the reader reads (no trailing newline yet) must not be parsed or skipped for good: it is read on the next refresh once complete.
2. `audit.jsonl` missing (it was just renamed away) or replaced by a smaller file: no crash, empty day, index rebuilt.
3. Viewing "Today" across midnight: the next refresh shows the new today, not the old date.
4. `log_conversations = false` or memory off: actions still show, as "(no request recorded)" entries.
5. Very long text (2000-char reply, 500-char args): cards stay compact (answer trimmed to 3 lines, full text on expand).

---

### Task 1: Record request ids, channel, who chose, and summaries

**Files:**
- Modify: `security/audit_logger.py`, `core/tool_registry.py:137-176`, `core/orchestrator.py:156-180`, `core/agent.py:50-57`, `memory/database.py` (schema, `Turn`, `log_turn`, `__init__`), `ui/backend.py:171-187`, `main.py` (chat and voice `jarvis.handle` calls), `tests/conftest.py`
- Test: `tests/test_activity_recording.py`

**Interfaces:**
- Produces (in `security/audit_logger.py`):
  - `new_rid() -> str` — unique per call (hex of epoch ms plus a counter suffix).
  - `request_scope(rid: str)` — context manager setting the current request.
  - `prefetch_scope()` — context manager marking "tools run now were picked from the user's question".
  - `AuditLogger.record` adds `rid` when a request is current, and when `source` is given and `chosen` isn't: `chosen` = `"you"` for user, `"your question"` for llm inside `prefetch_scope`, `"the AI"` for llm otherwise, the source itself otherwise (e.g. `"n8n"`).
- Produces: audit entries `escalated`/`denied`/`executed`/`cancelled` carry `summary=tool.describe(args)`.
- Produces: `Orchestrator.handle(text: str, channel: str = "") -> Reply`; channel `"voice"` or `"typed"`.
- Produces: `MemoryStore.log_turn(user_text, reply, via="", tools=None, rid="", channel="")`; `Turn` gains `rid: str = ""`, `channel: str = ""` (last, defaulted); conversations table gains `rid TEXT NOT NULL DEFAULT ''`, `channel TEXT NOT NULL DEFAULT ''`, added by `ALTER TABLE` if missing.

- [ ] **Step 1: conftest redirect.** Add an autouse fixture that monkeypatches `AuditLogger.__init__` (or the orchestrator's audit directory) so any `AuditLogger` built from `settings.paths.data / "audit"` writes under `tmp_path` instead. Test `test_tests_never_write_real_audit`: build `Orchestrator(load_settings())`-style object the way `tests/test_game_mode.py` does and assert `str(obj.audit.path)` starts with the tmp dir.
- [ ] **Step 2: Write failing tests** in `tests/test_activity_recording.py`:
  - `test_record_stamps_rid_and_chosen`: inside `request_scope("r1")`, `record("executed", source="user", tool="x")` → entry has `rid == "r1"`, `chosen == "you"`; outside any scope no `rid` key.
  - `test_prefetch_is_your_question`: `source="llm"` inside `prefetch_scope()` → `"your question"`; outside → `"the AI"`; `source="n8n"` → `"n8n"`.
  - `test_registry_records_summary`: a registry with a fake tool whose `describe` returns `"Set volume to 40%"` → executed entry `summary == "Set volume to 40%"`.
  - `test_handle_links_turn_and_actions`: orchestrator with a fake router path running one tool; `await handle("volume 40", channel="typed")` → the logged turn's `rid` equals the audit entry's `rid`, turn `channel == "typed"`.
  - `test_agent_prefetch_marked`: agent `handle(text, first_call=("web_search", {...}))` with a fake LLM → that entry's `chosen == "your question"`, a later model-chosen call's `chosen == "the AI"`.
  - `test_old_db_gets_columns`: create a db with the old conversations schema (no rid/channel), open `MemoryStore` → `log_turn(..., rid="a", channel="voice")` works and `turns()` returns them.
- [ ] **Step 3: Run** `.venv/Scripts/python.exe -m pytest tests/test_activity_recording.py -q` → FAIL (missing names).
- [ ] **Step 4: Implement.** Context vars via `contextvars.ContextVar`. In `Orchestrator.handle` create the rid and enter `request_scope` **before** `asyncio.ensure_future(self._route(text))` (the task copies the context at creation) and pass `rid`/`channel` to `log_turn`. Wrap only the `first_call` execute in `core/agent.py` with `prefetch_scope()`. Callers: `ui/backend._typed` → `"typed"`, `ui/backend._handle_voice` → `"voice"`, `main.py` chat → `"typed"`, voice → `"voice"`.
- [ ] **Step 5: Run** the new tests, then the unit suite `.venv/Scripts/python.exe -m pytest -q -m "not live"` → all pass.
- [ ] **Step 6: Commit** `feat: link each action to its request, and record who chose it`.

### Task 2: ActivityReader (no Qt)

**Files:**
- Create: `ui/activity.py`
- Test: `tests/test_activity_reader.py`

**Interfaces:**
- Consumes: audit fields from Task 1 (`rid`, `chosen`, `summary`; old entries may lack all three); conversations columns `at, user_text, reply, via, tools, rid, channel` (old rows: rid/channel `''`; very old dbs may lack the columns — select with `PRAGMA table_info` check).
- Produces:
  - `@dataclass Action: at: datetime; tool: str; summary: str; outcome: str; chosen_by: str; detail: str; risk: str`
    - `outcome` ∈ `"done" | "confirmed" | "clicked" | "failed" | "declined" | "click-refused" | "blocked" | "rejected" | "stopped"`.
  - `@dataclass Entry: at: datetime; kind: str; said: str; channel: str; answer: str; actions: list[Action]; problem: bool`
    - `kind` ∈ `"request" | "notification" | "orphan"`.
  - `PROBLEM_OUTCOMES = {"failed", "blocked", "rejected", "stopped"}`
  - `class ActivityReader(memory_path: Path, audit_path: Path)` with `day(d: date, problems_only: bool = False) -> list[Entry]` (newest first) and `changed() -> bool` (True on first call and whenever the audit size or the conversations `MAX(id)` differ from the last call).

Mapping (audit event → outcome): executed ok & how auto → done; ok & how confirmed → confirmed; ok & how gui-approved → clicked; not ok → failed; denied how declined → declined; gui-declined → click-refused; how denied → blocked; rejected → rejected; cancelled → stopped; `emergency_stop` → an Action tool `"emergency_stop"`, summary "Emergency stop", outcome stopped, chosen_by "you". An `escalated` entry is not its own action: its `why` is prepended to the `detail` of the next denied/executed/cancelled entry with the same tool (and same `rid`, or within 10 s when there is none). `notification` → its own Entry kind notification, `said` = text, `channel` = "n8n". Summary fallback for old entries: tool name with `_` → space, capitalised, plus the first argument value (clipped to 60 chars). `chosen_by` fallback for old entries: `source` user → "you"; llm → "your question" if it is the first llm action of its turn and the tool is one of `web_search`, `browser_search`, `recall`, or `run_workflow` with `args.name == "mail_summary"`, else "the AI". `detail` = result message (executed) or `why` (others).

Joining: actions with a `rid` go to the turn with that `rid`. Actions without a `rid` go to the earliest turn with `at >= action.at` and `at - action.at <= 300 s`. Unmatched actions: consecutive ones (gap < 60 s) group into one Entry kind orphan, `said = "(no request recorded)"`. An Entry's `problem` = any action outcome in PROBLEM_OUTCOMES, or a request turn with `via == "stop"`.

- [ ] **Step 1: Write failing tests** (tmp db made with `MemoryStore`, tmp JSONL written by hand):
  - `test_joins_by_rid`, `test_joins_old_entries_by_time` (action at 10:00:05, turn at 10:00:09 → joined; action 6 min before → orphan),
  - `test_escalated_merges_into_decision` (escalated + denied declined → one Action, outcome declined, detail contains the escalation why),
  - `test_outcomes_mapping` (one entry per row of the mapping above),
  - `test_notification_entry`, `test_orphans_grouped`,
  - `test_problems_only` (declined not a problem; failed is; `via == "stop"` turn is),
  - `test_old_chosen_by_guess` (first llm `web_search` → "your question"; a later llm `open_app` → "the AI"),
  - `test_newest_first_and_day_filter` (entries of other days excluded),
  - Review Focus 1 `test_partial_last_line_waits`: write a line without `\n`, `day()` ignores it; append the rest + `\n`, `day()` includes it.
  - Review Focus 2 `test_missing_or_replaced_audit`: missing file → `[]` for actions, no exception; after reading a big file, replace with a smaller one → index rebuilt, new content shown.
  - Review Focus 4 `test_no_conversation_log`: missing db → actions shown as orphans.
  - `test_corrupt_line_skipped`, `test_db_opened_read_only` (after `day()`, the db file's mtime and size are unchanged and a write through the reader's connection is impossible — assert the URI contains `mode=ro`), `test_changed`.
- [ ] **Step 2: Run** `pytest tests/test_activity_reader.py -q` → FAIL.
- [ ] **Step 3: Implement `ui/activity.py`.** Incremental index: keep `_offset` and `_days: dict[str, list[int]]` (line start offsets per `YYYY-MM-DD`, read from the line's `"ts"` value); each refresh reads from `_offset`, indexes only complete lines (ending in `\n`), and resets everything if the file is smaller than `_offset` or missing. `day()` parses only that day's lines (plus the following 5 minutes' worth is not needed: joining is by the turn's day). SQLite: open per call with `sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=1)`, close after; `sqlite3.Error` → treat as no turns and log a warning.
- [ ] **Step 4: Run** the tests → PASS.
- [ ] **Step 5: Commit** `feat: activity reader joins requests with the actions they caused`.

### Task 3: The dashboard window

**Files:**
- Create: `ui/dashboard.py`
- Modify: `ui/ui_state.py` (add `load_rect(path: Path, key: str) -> QRect | None`, `save_rect(path: Path, key: str, rect: QRect) -> None`, same JSON file as the orb, key `"dashboard"`)
- Test: `tests/test_dashboard.py` (offscreen, like `tests/test_bubble_panel.py`)

**Interfaces:**
- Consumes: `ActivityReader`, `Entry`, `Action`, `PROBLEM_OUTCOMES` from Task 2.
- Produces: `class Dashboard(QWidget)`:
  - `__init__(self, reader: ActivityReader, state_file: Path, today: Callable[[], date] = date.today)`
  - `day: date`, `problems: QCheckBox` ("Problems only"), `cards: list[EntryCard]`, `timer: QTimer` (3000 ms; running only while visible)
  - `show_day(d: date) -> None`, `refresh(force: bool = False) -> None` (reloads when `reader.changed()` or force), `set_working(text: str | None) -> None`
  - `EntryCard(QFrame)` with `expanded: bool`, `toggle()`, `answer_label`, and one row per action.

Layout and look (spec "The window"): normal framed window titled "JARVIS", app icon, default 920×620, min 720×480, size/position saved on close/move via `save_rect` and restored with `load_rect` (ignored if off every screen). Left rail 180 px: "JARVIS" wordmark (`hud.font(DISPLAY, 15, QFont.DemiBold, spacing=7)`), one checked "Activity" button. Header: date text (e.g. "Thursday 11 December"; "Today" prefix when it is today), ‹ and › buttons (› disabled on today), "Today" button, "Problems only" checkbox. Body: QScrollArea of EntryCards on NAVY, cards painted with `hud.paint_card`. Card: time `HH:MM`, channel glyph (`hud.state_icon` "mic" for voice, a keyboard glyph for typed, a bell for n8n; none for orphans), said text, answer in DIM trimmed to 3 lines (full when expanded), then action rows: ✓ ELECTRIC for done; ✓ GOLD with "after you said yes"/"after your click" for confirmed/clicked; ✕ GOLD "you said no"/"you refused the click" for declined/click-refused; ✕ EMBER failed and stopped; ✕ DANGER blocked and rejected; the summary; right-aligned "chosen by the AI" in GOLD or "from your question" in DIM (nothing for "you"). Clicking a card toggles detail lines (each action's `detail`) and the full answer. Empty: "Nothing on this day." / "No problems on this day." Working card at the top: "Working on it…" plus the text, shown by `set_working(text)`, removed by `set_working(None)`. Keys: Esc hides, Left/Right change day, Home = today. Visible focus outlines.

- [ ] **Step 1: Write failing tests:**
  - `test_shows_entries_newest_first` (fake reader returning two entries → two cards in that order),
  - `test_problems_only_filters` (checkbox → `reader.day(..., problems_only=True)` called; empty → label "No problems on this day."),
  - `test_empty_day_text`, `test_day_navigation` (Left → previous day; Right disabled on today; Home → today),
  - `test_timer_only_while_visible` (hidden → `timer.isActive()` False; `show()` → True; `hide()` → False),
  - `test_refresh_skips_when_unchanged` (reader.changed False → `day` not called again unless force),
  - `test_working_card` (`set_working("open spotify")` → first card text contains "Working on it…"; `None` → gone),
  - `test_chosen_labels` ("the AI" → row contains "chosen by the AI"; "your question" → "from your question"; "you" → neither),
  - `test_card_expands` (detail hidden; `toggle()` → visible),
  - `test_geometry_saved_and_restored` (tmp state file; move/resize, close; new Dashboard → same geometry),
  - Review Focus 3 `test_today_rolls_over`: `today` returns D, `show_day(D)`; `today` now returns D+1; `refresh(force=True)` → `dashboard.day == D+1` (only when the shown day was "today"; a past day stays),
  - Review Focus 5 `test_long_text_stays_compact`: a 2000-char answer → `answer_label` text is at most 3 lines' worth (ends with "…") until `toggle()`.
- [ ] **Step 2: Run** `pytest tests/test_dashboard.py -q` → FAIL.
- [ ] **Step 3: Implement** `ui/dashboard.py` and the two `ui_state` helpers.
- [ ] **Step 4: Run** → PASS. Then render a preview PNG with fake entries (all outcomes, one long text, working card) to `data/dashboard-preview.png` and look at it; fix anything cramped, clipped or off-palette.
- [ ] **Step 5: Commit** `feat: dashboard window with the Activity screen`.

### Task 4: Open it from the tray, the panel and the command line

**Files:**
- Modify: `ui/app.py` (tray item, `show_dashboard`, bridge wiring), `ui/panel.py` (header button + `dashboard_clicked = Signal()`), `ui/single_instance.py` (`dashboard_requested` signal on message `"dashboard"`, checked before `"show"`), `main.py` (`background --dashboard`), `README.md`
- Test: `tests/test_ui_app.py`, `tests/test_bubble_panel.py`

**Interfaces:**
- Consumes: `Dashboard`, `ActivityReader`.
- Produces: `JarvisApp.show_dashboard() -> None` (creates the Dashboard on first call with `ActivityReader(settings.memory.path(root, data), data / "audit" / "audit.jsonl")`, then shows, raises, activates it and calls `refresh(force=True)`); `JarvisApp.dashboard: Dashboard | None` (None until first opened).

- [ ] **Step 1: Write failing tests:**
  - `test_tray_has_dashboard`: tray menu order starts "Show JARVIS", "Dashboard".
  - `test_dashboard_created_lazily`: after `setup()`, `app.dashboard is None`; `show_dashboard()` → visible Dashboard; second call reuses it.
  - `test_working_and_reply_reach_dashboard`: bridge `state.emit("thinking", "open spotify")` → dashboard working card; `state.emit("idle", "")` → gone; `reply.emit(...)` → `refresh` called while visible.
  - `test_panel_dashboard_button`: clicking it emits `dashboard_clicked`; JarvisApp connects it to `show_dashboard`.
  - `test_pipe_dashboard_message`: subprocess sender (pattern of the existing pipe tests) sends `"dashboard"` → `dashboard_requested` fires, `show_requested` doesn't.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** `main.py`: `--dashboard` with `background`: if `notify_running(message="dashboard")` succeeds exit 0; otherwise start normally and call `show_dashboard()` after `setup()`.
- [ ] **Step 4: Run** the UI tests, then the full unit suite → PASS.
- [ ] **Step 5: README**: a "Dashboard" subsection under Floating JARVIS (how to open it, what each mark and label means, that it only shows, that history before 2026-12-11 is in `audit-before-dashboard.jsonl`), and `ui/activity.py` / `ui/dashboard.py` in the file list.
- [ ] **Step 6: Live check**: run the full suite including live tests; start a JARVIS of my own only if the user's isn't running (otherwise ask the user to restart theirs from the tray), type a command, open the dashboard and screenshot it with real data; stop only the process I started.
- [ ] **Step 7: Commit** `feat: open the dashboard from the tray, the panel or main.py background --dashboard`.
