# Phase 9b, part 1: the JARVIS dashboard and its Activity screen

## Why

The user opens the dashboard to **check what JARVIS did**: what they asked, what it answered, and every
action it took on the PC, with whether it ran, failed, asked first, needed a click or was blocked. The
one question it must answer at a glance: did JARVIS do anything on its own (the AI choosing a tool)
rather than because of the user's direct command?

The dashboard is a later phase of `dashboard.md` ("Full Dashboard"): conversation history, memory,
permissions, settings, current task, tool history, mic/voice settings, stop controls, in the orb's visual
identity. This part builds the window and its first and most important screen, Activity (conversation
history + tool history + current task). Memory, Permissions and Settings come after it, as their own
designs, in the same window.

## Goals

- A dashboard window opened from the tray ("Dashboard") and from a button in the chat panel.
- Activity screen: one entry per request, newest first, for one day at a time.
  - when; what the user said; spoken or typed; JARVIS's answer;
  - each action under it: a readable summary, and its outcome: done / failed (with why) /
    asked first and you said yes or no / needed a click (approved or refused) / blocked by the safety
    rules / stopped;
  - who chose the action: the user's direct command, or the AI;
  - n8n notifications (mail alerts, reminders, "internet stopped answering") as their own entries.
- Pick a day (previous / next / today); "Problems only" shows only entries with something that went
  wrong: an action that failed, was blocked by the safety rules, was rejected (bad arguments, unknown
  tool) or was stopped, and turns answered "Stopped.". Saying no, or refusing a click, is the user's own
  choice, not a problem: it shows in gold, not red, and is not in "Problems only". (Builder's call.)
- While open it picks up new requests by itself (within a few seconds).
- A request that is still running shows at the top as "Working on it…" (current task).

## Non-goals

- No re-running, undoing or editing anything from the dashboard. It only shows. (User agreed.)
- No changing permissions. Permissions are code on purpose (`config/permissions.py`); a later screen may
  show them and may only ever make things stricter.
- No Memory/Settings screens in this part.
- No search box across all days (a day picker is enough for "what did it do").
- No deleting history.

## Anti-goals (a failure even if it works)

- Showing secrets: it shows only what is already recorded, which is already redacted (passwords, codes,
  long numbers hidden in conversations; audit args clipped). It must not read anything else.
- Costing anything while closed, or touching the GPU. No polling or file reads while the window is hidden.
- Writing to `memory.db` or `audit.jsonl` from the dashboard. The reader opens SQLite read-only.
- Looking like a different app. Same navy/cyan/gold, Bahnschrift/Segoe UI, chamfered cards as the panel.

## Constraints

- PySide6-Essentials only (already installed). No new dependencies. CPU drawing.
- The audit log stays append-only JSONL in the same format (other code and `main.py audit` read it).
  New fields may be added to entries.
- The conversation log may get new columns; old databases must still open (add columns if missing).
- Old history has no request number; it must still be shown, grouped by time.
- Tests must never write to the user's real `data/audit/audit.jsonl` (today orchestrator-based tests do:
  the log contains test entries such as a mail draft to priya@example.com). Fix in `tests/conftest.py`.
- The old log, mixed with test runs, was set aside with the user's OK (2026-12-11) as
  `data/audit/audit-before-dashboard.jsonl`, kept in full. The dashboard reads only `audit.jsonl`, so
  history starts on 2026-12-11. Yesterday's conversations (in `memory.db`) still show, with their
  actions not linked.

## Approaches considered

- **A. Dashboard window inside the JARVIS Qt app (picked by the user).** Same process and look, reads the
  existing records, nothing new to guard, nothing runs while closed. Cost: rich layout in Qt widgets.
- B. A local web page served by JARVIS. Easier layout, but a web server any local program could query for
  the user's full history, and it would look like a website, not JARVIS.
- C. Grow the 380×470 chat panel. Too small for a timeline, crowds the quick chat.

## Design

### Linking actions to requests

- `Orchestrator.handle(text, channel="")` gets a channel: `"voice"` from the voice loop, `"typed"` from the
  panel/CLI. Each call gets a request id `rid` (a short unique string, e.g. `f"{epoch_ms:x}"`), set for the
  duration of the turn.
- The audit logger stamps `rid` onto every entry recorded while that request runs (a context variable,
  so tool code doesn't change). Entries outside a request (n8n notifications, timers firing) have none.
- Who chose an action (builder's call): the audit `source` alone is wrong for the agent's prefetch
  (`core/agent.py` runs the web search / `recall` / mail summary that code picked from the user's words
  with source "llm", which must stay so for the permission check). New entries get `chosen`: "you"
  (router), "your question" (prefetch), "the AI" (a tool the model asked for), "n8n". Only "the AI" is
  gold-labelled. Old entries without `chosen`: the first "llm" action of a turn whose tool is a prefetch
  tool (web/browser search, recall, the mail-summary workflow) counts as "your question".
- Emergency-stop entries carry no `rid` (recorded outside the request); they are joined by time.
- The conversations table gets two columns, added if missing: `rid TEXT DEFAULT ''`, `channel TEXT DEFAULT ''`.
  `log_turn` stores them. Turns are logged as now (only when `log_conversations` is on).
- Old entries (no `rid`): an action belongs to the first conversation turn whose time is at or after the
  action's time and within 5 minutes of it (turns are logged when they finish, so a turn's actions come
  before its `at`). Actions with no turn found show as their own entry "(no request recorded)".

### Reading (`ui/activity.py`, no Qt)

- `ActivityReader(memory_path, audit_path)`:
  - `day(date) -> list[Entry]`: conversation turns of that day (read-only SQLite, `?mode=ro` URI) and the
    audit entries of that day, joined as above, newest first.
  - The audit file is read incrementally: remember the byte offset reached and, per day, the offsets of its
    lines. A refresh reads only what was appended. Only the requested day's lines are parsed into memory.
- `Entry`: `at`, `said`, `channel`, `answer`, `actions: list[Action]`, `kind` ("request" / "notification" /
  "orphan"), `problem: bool`.
- `Action`: `tool`, `summary` (readable: built from tool + args, e.g. "Set volume to 40%", falling back to
  the tool name and its main argument), `outcome` (done / failed / confirmed / declined / clicked /
  click-refused / blocked / rejected / stopped), `chosen_by` ("you" / "the AI" / "n8n"), `detail`
  (result message or why), `risk`.
- One request with an `escalated` entry followed by the `denied`/`executed` entry for the same tool shows
  as one action (the escalation reason goes in `detail`).

### The window (`ui/dashboard.py`)

- `Dashboard(QWidget)`: a normal framed window (title "JARVIS", app icon), about 920×620, resizable,
  remembers its size/position in `ui_state.json` like the orb does.
- Left rail: the JARVIS wordmark and section buttons. Only "Activity" now; the rail is built so later
  sections are one line each.
- Activity: a header row (the day, ‹ › buttons, "Today", "Problems only" toggle), then a scroll list of
  entry cards in the panel's style (`hud.paint_card`).
  - Card: time · channel glyph (mic / keyboard / bell) · what was said, the answer under it (dim), then
    one row per action: outcome glyph (✓ done, ✕ failed/refused/blocked, ? asked) coloured
    (cyan done, gold asked/clicked, ember failed, red blocked), the summary, and "chosen by the AI"
    in gold when the AI chose it. The detail opens on click (expand in place).
  - Empty day: "Nothing on this day." Problems-only with none: "No problems on this day."
  - Running request: a "Working on it…" card at the top, from the bridge's state signal.
- Refresh: while visible, a 3 s timer checks the audit file size and the db's `MAX(id)`; reloads the day
  if either changed. Stopped when hidden. A reply signal from the bridge triggers a refresh at once.
- Keyboard: Esc closes, ←/→ change day, Home = today. Visible focus.

### Hooking it up

- `JarvisApp`: tray menu "Dashboard" (after "Show JARVIS"); the panel gets a small "Dashboard" button
  in its header. The window is created on first open (no cost before).
- The single-instance message "dashboard" opens it, and `main.py background --dashboard` sends it
  (a shortcut can open it).

### Testing

- `ActivityReader` with tmp files: joining by `rid`, joining old entries by time, escalated+denied merging,
  notifications, orphans, problems-only, incremental reads, a missing db/file, a corrupt JSONL line skipped.
- Orchestrator: `rid` and channel recorded for typed and voice turns; audit entries carry `rid`.
- Dashboard widget (offscreen Qt): renders a day, problems-only filter, day navigation, refresh only while
  visible, the running card.
- conftest: the audit directory is redirected to tmp for every test.
- A screenshot of the real window with the user's data for review.

## Left to the builder

- Exact summaries per tool, glyph drawing, spacing, the colour for each outcome within the theme.
- Whether the day index is a dict of lists or built lazily.
