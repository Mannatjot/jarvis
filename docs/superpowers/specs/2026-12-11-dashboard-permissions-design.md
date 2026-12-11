# Phase 9b, part 3: the dashboard's Permissions screen

## Why

The user wants to see what JARVIS may do on the PC, and left the rest to me ("just pick", 2026-12-11).
My pick: show every action with how it runs, and let the user **tighten** any of them, never loosen.

## What it shows

- All 52 actions of `config/permissions.py`, grouped (Apps, music and sound; Windows and the desktop;
  JARVIS's browser; Memory; n8n; Your own commands only), each in plain words with how it runs in the
  code: Runs straight away / Asks you first / Needs a click / Never, and whether the AI may choose it.
- A note that live checks still apply on top (e.g. clicking a Delete button, opening a program, a
  password field) and can only make things stricter.
- The 26 n8n workflows with their own level (read-only list).

## Tightening

Per action:
- **How it runs**: "As built" (the code's level) or any stricter level: Asks you first, Needs a click,
  Never. Levels looser than the code's are not offered.
- **The AI may choose it**: can be unticked (only your direct commands then). Can't be ticked for an
  action the code keeps from the AI.

Stored in `data/permissions.json` (`{"version": 1, "stricter": {"open_app": "confirm"}, "ai_off": ["open_app"]}`),
written atomically. Applied at once, no restart: `security/tighter_rules.TighterRules` re-reads the file
when it changes, and `PermissionManager.authorize` combines it with the code's level using `stricter()`,
so a rule can never loosen anything (a "safe" entry, an unknown level or an unknown tool is ignored).
Tools the AI may no longer choose are also left out of the tool list the model is offered.

Messages: a tool set to Never: "You turned this off in the dashboard's Permissions." A tool kept from the
AI: "You set this so only you can start it (dashboard, Permissions)."

A corrupt file: the last good rules stay in force (never silently loosened), the screen shows the problem,
and saving from the screen writes a fresh valid file.

## Non-goals

- Loosening anything. Per-workflow tightening (run_workflow can be tightened as a whole). Changing the
  live checks.

## Approaches considered

- Rules in `data/permissions.json`, read live by the permission manager (picked): applies at once, can't
  loosen by construction, kept apart from the settings file.
- In `local_settings.toml`: needs a restart and lists, which the line-based writer doesn't do.
- Read-only list: simpler, but the user asked for "permissions management" in dashboard.md.
