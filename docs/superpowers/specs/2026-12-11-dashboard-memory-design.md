# Phase 9b, part 4: the dashboard's Memory screen

## Why

`dashboard.md` lists memory management. The user said "go ahead" with my picks (2026-12-11). The memory
(`data/memory.db`, `memory/database.py`) can already be listed, changed and removed by voice or
`main.py memory`; this screen does it with the mouse.

## Picks (my calls)

- **Shows** every remembered item, grouped: Preferences, Facts, Current tasks, Places (name → folder or
  site), Your commands ("when you say X" → what it does). Each with who added it (you / noticed by the
  AI, i.e. saved after you said yes) and when it last changed. A search box filters as you type.
- **Correct**: Edit turns the text into a box with Save / Cancel; saved through `MemoryStore.update`, so
  the same checks apply (no secrets, not empty, at most 500 characters); a refusal is shown under it.
- **Forget**: always asks first in a Yes/No dialog ("Forget …? This can't be undone."), default No,
  then `MemoryStore.remove`. Nothing is removed without that click.
- **Add**: a row at the bottom to add a preference, fact or current task in your own words
  (`MemoryStore.add`, same checks). Places and commands are still taught by voice.
- Not here: the conversation history (that is Activity), how often apps are used, clearing everything.
- Memory switched off in Settings: the page says so and opens nothing (no file is created).
- Empty: "JARVIS doesn't remember anything about you yet. Say “Jarvis, remember that I …”, or add
  something below."

## How

- `ui/memory_page.py`: `MemoryPage(store_factory, enabled, ask)` opens its own `MemoryStore` on the same
  file (SQLite WAL; the assistant's prompt note is read fresh each request, so changes apply to the next
  request). Reloaded each time the section is shown.
- `JarvisApp` adds the section between Permissions and Settings; `ask` is the app's Yes/No dialog.
