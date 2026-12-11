# Dashboard Permissions screen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** A Permissions section in the dashboard that shows every action and lets the user tighten it, enforced live.

**Architecture:** `security/tighter_rules.TighterRules` reads `data/permissions.json` (re-read on change). `PermissionManager` combines it with the code's policy through `stricter()`; `ToolRegistry.llm_schemas` hides AI-blocked tools. `ui/permissions_page.py` shows and edits the rules.

**Tech Stack:** Python, PySide6-Essentials, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-dashboard-permissions-design.md`

## Global Constraints

- A rule can never loosen: every combination goes through `stricter()`; "safe", unknown levels and unknown tools are ignored.
- A broken rules file never loosens: last good rules stay; first load of a broken file = no rules + a problem message (the code's levels, which are the baseline).
- No change to `config/permissions.py` or the live checks. No new dependencies.
- Tests never read or write the user's real `data/permissions.json` (conftest).
- Copy: "As built", "Asks you first", "Needs a click", "Never", "Runs straight away", "The AI may choose it", the two denial messages in the spec.

## Review Focus

1. The file edited by hand to `"open_app": "safe"` for a CONFIRM tool, or `"power": "safe"`: nothing loosens.
2. File deleted while JARVIS runs: rules go back to none (the user removed them), no crash.
3. The screen and the running assistant are on different threads: a save while a request is being authorized gives either the old or the new rules, never a half-written file.
4. An AI-blocked tool asked for by the model anyway (it remembered it from earlier in the conversation): denied with the message.
5. Aliases of run_workflow (n8n workflows offered to the model by name) disappear when run_workflow is AI-blocked.

---

### Task 1: Rules enforced by the security layer

**Files:** Create `security/tighter_rules.py`; Modify `security/permission_manager.py`, `core/tool_registry.py:llm_schemas`, `core/orchestrator.py` (construct with rules), `tests/conftest.py`; Test `tests/test_tighter_rules.py`.

**Interfaces:**
- `TighterRules(path: Path)`: `level(tool: str) -> Risk | None`, `ai_off(tool: str) -> bool`, `snapshot() -> tuple[dict[str, Risk], frozenset[str]]`, `save(levels: dict[str, Risk], ai_off: set[str]) -> None` (atomic: temp file + `os.replace`), `problem: str` ("" when fine). Re-reads when the file's `(mtime_ns, size)` changes; thread-safe (a lock).
- `PermissionManager(approver, rules: TighterRules | None = None)`; `authorize` unchanged signature.
- `ToolRegistry.llm_schemas` skips tools (and aliases whose target is) AI-blocked by `self.permissions.rules`.

- [ ] **Step 1: failing tests:** `test_no_file_no_rules`; `test_tightens` (open_app confirm → approver asked; declined → denied); `test_never_loosens` (power "safe" → still asks; save_memory "safe" → still asks; unknown tool/level ignored); `test_forbidden_message`; `test_ai_off_denies_llm_but_not_user` (message); `test_ai_off_hidden_from_model` (incl. aliases of run_workflow); `test_live_reload` (save → next authorize uses it, no restart); `test_broken_file_keeps_last_good` (problem set); `test_deleted_file_clears`; `test_save_is_atomic` (os.replace used, no partial file); `test_tests_never_touch_real_rules`.
- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run → PASS + unit suite. **Step 5:** commit `feat: tighter permission rules, enforced live`.

### Task 2: The Permissions page

**Files:** Create `ui/permissions_page.py`; Modify `ui/app.py` (section + tray item "Permissions"? no: rail only), `README.md`; Test `tests/test_permissions_page.py`, `tests/test_ui_app.py`.

**Interfaces:**
- `LABELS: dict[str, tuple[str, str]]` tool → (group, plain words); a test asserts every `TOOL_POLICY` key has one.
- `PermissionsPage(rules: TighterRules, policy: dict[str, Policy] = TOOL_POLICY, workflows: dict[str, Workflow] | None = None)`: `rows: dict[str, tuple[QComboBox, QCheckBox]]`, `problem_label`, `reload()`.
- Combo items: "As built (<code level words>)" then only stricter levels. Checkbox "The AI may choose it": disabled and unticked when the code keeps it from the AI.
- Every change: `rules.save(...)` with all rows' state; a saved-confirmation line "Saved. It applies to the next request."

- [ ] **Step 1: failing tests:** `test_every_action_has_words`; `test_only_stricter_levels_offered` (power: As built, Needs a click, Never — no "Runs straight away"); `test_change_saves_rules`; `test_ai_box`; `test_shows_existing_rules`; `test_workflows_listed`; `test_problem_shown`; app: `test_permissions_section`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS + unit suite. **Step 5:** README paragraph; preview PNG. **Step 6:** full suite incl. live; commit `feat: Permissions in the dashboard`.
