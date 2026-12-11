# Dashboard Memory screen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** A Memory section in the dashboard to see, search, correct, forget (after a Yes) and add what JARVIS remembers.

**Architecture:** `ui/memory_page.py` with its own `MemoryStore` on the same SQLite file; `JarvisApp` adds the section.

**Tech Stack:** PySide6-Essentials, sqlite3 via `memory/database.py`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-dashboard-memory-design.md`

## Global Constraints

- Nothing is removed without a Yes in a dialog (default No). Edits and adds go through `MemoryStore` (its secret/length checks).
- Memory disabled: no store is opened, no file created.
- Tests never touch the real `data/memory.db` (conftest already redirects `MemorySettings.path`).
- Same look as the other pages (`ui/settings_page._STYLE`, `_Combo`). No new dependencies.

## Review Focus

1. A secret typed into Edit or Add ("my PIN is 4821"): refused with the store's message, nothing saved.
2. The assistant changes memory while the page is open (voice "remember…"): showing the section again shows it; an Edit of an item the assistant already removed says so instead of crashing.
3. Forget answered No, or the dialog closed: nothing removed.
4. Very long text (500 chars) and many items (200): rows wrap, the page stays usable.
5. Search with no matches: "Nothing matches “…”."

---

### Task 1: MemoryPage and the dashboard section

**Files:** Create `ui/memory_page.py`; Modify `ui/app.py`, `README.md`; Test `tests/test_memory_page.py`, `tests/test_ui_app.py`.

**Interfaces:**
- `MemoryPage(open_store: Callable[[], MemoryStore], enabled: bool, ask: Callable[[str], bool])`: `reload()`, `search: QLineEdit`, `rows: dict[int, MemoryRow]`, `empty_label`, `add_kind: QComboBox` (Preference/Fact/Current task), `add_text: QLineEdit`, `add_button`, `add_error: QLabel`, `off_label`.
- `MemoryRow(QFrame)`: `item_id`, `text_label`, `edit_button`, `forget_button`, `editor: QLineEdit`, `save_button`, `cancel_button`, `error: QLabel`, `start_edit()`.
- `JarvisApp`: section "Memory" (glyph "memory"), store opened with `MemoryStore(settings.memory.path(root, data))`.

- [ ] **Step 1: failing tests:** `test_groups_and_sources`; `test_empty_text`; `test_search_filters` (+ no matches text); `test_edit_saves` / `test_edit_refuses_secret`; `test_edit_of_removed_item`; `test_forget_asks_first` (No → kept; Yes → gone; question contains the text); `test_add` (+ secret refused, + empty does nothing); `test_memory_off` (no file created); `test_many_long_items`; app: `test_memory_section`.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS + unit suite. **Step 5:** README; preview PNG. **Step 6:** full suite incl. live; commit `feat: Memory in the dashboard`.
