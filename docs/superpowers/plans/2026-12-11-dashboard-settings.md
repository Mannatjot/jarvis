# Dashboard Settings screen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** A Settings section in the dashboard for the everyday settings, saved to `config/local_settings.toml`.

**Architecture:** `ui/settings_page.py` holds the field catalogue and the page; it validates with the pydantic settings models, saves with `set_local`, applies "now" settings through an actions object, and shows restart / n8n bars. `Dashboard` gains sections; `JarvisApp` supplies the actions.

**Tech Stack:** PySide6-Essentials, pydantic, pytest (offscreen Qt).

**Spec:** `docs/superpowers/specs/2026-12-11-dashboard-settings-design.md`

## Global Constraints

- Only the spec's table of settings appears; never `allow_remote`, `allow_local_pages`, URLs, ports, model, thresholds, timeouts, paths, hotkeys.
- Invalid values are never written. Writes go through `config.local_update.set_local` only.
- `scripts/setup_n8n.py` runs only on the Update n8n click, with `CREATE_NO_WINDOW`, never on the UI thread.
- No new dependencies; colours/fonts from `ui/theme.py`, `ui/hud.py`, same style as `ui/dashboard.py`.
- Copy verbatim: "Restart JARVIS", "Update n8n", "Updating n8n…", "n8n updated.", tray item "Settings".

## Review Focus

1. `local_settings.toml` missing, or containing a hand-made mistake: the page still opens (shows defaults / what loads), and saving one key doesn't destroy the rest.
2. Typing in the city box: one save when editing finishes, not one per keystroke.
3. Update n8n clicked twice, or the window closed while it runs: one run at a time, no crash when the result arrives.
4. A microphone saved earlier that is no longer plugged in: shown as an extra choice, not silently replaced.
5. The page opened again after a hand edit: shows the file's current values.

---

### Task 1: SettingsPage

**Files:** Create `ui/settings_page.py`; Test `tests/test_settings_page.py`.

**Interfaces:**
- `@dataclass(frozen=True) Field: section: str; key: str; label: str; help: str; kind: str ("bool"|"choice"|"number"|"text"|"time"); applies: str ("now"|"restart"|"n8n"); group: str; choices: tuple[tuple[str, object], ...] = (); low: float = 0; high: float = 0; step: float = 1; unit: str = ""`
- `FIELDS: list[Field]` — the spec's table; Start with Windows is `Field("startup", "enabled", ...)` (not a file key).
- `class SettingsActions(Protocol)`: `set_wake(on: bool)`, `set_mic(device: str | None)`, `microphones() -> list[str]`, `autostart() -> bool`, `set_autostart(on: bool)`, `set_hide_after(seconds: float)`, `restart()`, `running() -> Settings`.
- `class SettingsPage(QWidget)`: `__init__(actions, local_file: Path, load: Callable[[], Settings] = load_settings, n8n_setup: Callable[[], tuple[bool, str]] = run_n8n_setup)`; `reload()`; `controls: dict[str, QWidget]` keyed `"section.key"`; `errors: dict[str, QLabel]`; `restart_bar`, `restart_label`, `restart_button`; `n8n_bar`, `n8n_label`, `n8n_button`; signal `n8n_done(bool, str)`.
- `run_n8n_setup() -> tuple[bool, str]`: runs `[sys.executable or python.exe, ROOT/"scripts/setup_n8n.py"]` with `CREATE_NO_WINDOW`, timeout 180 s; `(True, "n8n updated.")` on exit 0, else `(False, last non-empty output line or "n8n could not be updated.")`. If `sys.executable` is pythonw.exe use python.exe beside it.

- [ ] **Step 1: failing tests** (fake actions recording calls; `load` = `lambda: load_settings(DEFAULT_FILE, tmp_local)`):
  - `test_only_picked_settings_are_shown` (set of control keys == FIELDS keys; none contains "allow_", "url", "port", "model" except `voice.whisper_model`)
  - `test_values_come_from_the_file` (tmp local with `home_place = "Springfield"` → city box text "Springfield"; after a hand edit + `reload()` → new value)
  - `test_restart_setting_saved_and_bar_shown` (untick earcons → file has `earcons = false` under `[voice]`; restart bar visible, label mentions "Beeps"; tick again → bar hidden)
  - `test_now_settings_apply_at_once` (wake → `set_wake(False)`; hide after 30 → `set_hide_after(30.0)` and file; startup → `set_autostart(True)`; no restart bar)
  - `test_invalid_value_not_saved` (briefing "25:00" → error label visible, file unchanged; "07:30" → saved, error hidden)
  - `test_city_saved_once_when_editing_finishes` (type "Delhi" key by key → file unchanged; editingFinished → saved once; n8n bar visible)
  - `test_update_n8n_runs_once_and_reports` (fake setup blocking on an Event; two clicks → one call, button disabled, label "Updating n8n…"; release → label "n8n updated."; failure → the message)
  - `test_microphone_choices` (default + `microphones()`; a saved device not in the list is an extra choice and selected; choosing one → `set_mic(name)`)
  - `test_missing_local_file` (page opens; saving creates the file with that one key)
  - `test_run_n8n_setup_hidden` (monkeypatch `subprocess.run`: called with `creationflags & CREATE_NO_WINDOW`, args end in `setup_n8n.py`; exit 1 output "a\nThe n8n container isn't running.\n" → `(False, "The n8n container isn't running.")`)
- [ ] **Step 2:** run `pytest tests/test_settings_page.py -q` → FAIL (import).
- [ ] **Step 3:** implement. Validation: `type(getattr(current, section)).model_validate({**getattr(current, section).model_dump(), key: value})`; on `ValidationError` show the first error's message in plain words. Restart bar: compare file values of "restart" fields with `actions.running()`; list their labels. Signal from the worker thread to the page for the n8n result.
- [ ] **Step 4:** run → PASS. **Step 5:** commit `feat: settings page for the dashboard`.

### Task 2: Sections in the dashboard, and the app wiring

**Files:** Modify `ui/dashboard.py`, `ui/app.py`, `README.md`; Test `tests/test_dashboard.py`, `tests/test_ui_app.py`.

**Interfaces:**
- `Dashboard.add_section(name: str, page: QWidget, icon: QPixmap) -> QPushButton`; `Dashboard.show_section(name: str)`; `Dashboard.section: str` ("Activity" by default). Left/Right/Home change the day only when the section is Activity.
- `JarvisApp` implements SettingsActions (`set_wake` ticks the tray action, `set_mic`, `microphones`, `autostart`, `set_autostart` ticks the tray action, `set_hide_after`, `restart`, `running` → `self.settings`); `show_settings()` opens the dashboard on Settings; tray "Settings" after "Dashboard"; the Microphone menu refills on `aboutToShow`.

- [ ] **Step 1: failing tests:** `test_sections_switch` (rail buttons Activity, Settings; clicking shows the page; Left on Settings leaves the day alone); `test_tray_has_settings` (menu order); `test_settings_from_tray` (opens dashboard, section Settings); `test_settings_wake_follows_tray` (page wake off → tray "Wake word" unchecked and backend `set_wake`); `test_mic_menu_refills`.
- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run → PASS, then unit suite.
- [ ] **Step 5:** README: a "Settings" paragraph in the Dashboard section. Preview PNG of the page; fix anything cramped.
- [ ] **Step 6:** full suite incl. live; commit `feat: Settings in the dashboard`.
