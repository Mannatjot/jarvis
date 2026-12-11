# Phase 9b, part 2: the dashboard's Settings screen

## Why

Changing JARVIS today means editing `config/local_settings.toml`. The user asked for a Settings screen
and left the choice of what goes on it to me ("You pick", 2026-12-11).

## Picks (my calls)

The everyday settings, in plain words, grouped; everything else stays file-only.

| Group | Setting (file key) | Applies |
|---|---|---|
| Voice | Wake word (`voice.wake_enabled`) | now |
| | Microphone (`voice.input_device`) | now |
| | Speech recognition: More accurate / Faster (`voice.whisper_model` small / base) | restart |
| | Speaking speed 0.7 to 1.5 (`voice.tts_speed`) | restart |
| | Keep listening after an answer, 0 to 10 s (`voice.follow_up`) | restart |
| | Beeps when listening starts and stops (`voice.earcons`) | restart |
| The orb | Hide the orb after, 3 to 120 s (`ui.hide_after`) | now |
| | Orb size: Small 72 / Normal 96 / Large 128 (`ui.avatar_size`) | restart |
| | Speak answers to typed commands (`ui.speak_typed_replies`) | restart |
| | Start with Windows (the Startup shortcut, not a file key) | now |
| Your place and alerts | Home city (`n8n.home_place`) | n8n |
| | Daily spoken briefing at HH:MM, empty = off (`n8n.briefing_time`) | n8n |
| | Tell me about important new mail (`n8n.mail_alerts`) | n8n |
| | Remind me before calendar events, 0 to 60 min, 0 = off (`n8n.event_reminder_minutes`) | n8n |
| | Also send alerts to my phone (`n8n.phone`) | n8n |
| History | Keep a history of conversations (`memory.log_conversations`) | restart |
| JARVIS's browser | Browser: Brave / Chrome / Edge (`browser.browser`) | restart |
| | Show the browser while JARVIS uses it (`browser.show_window`) | restart |

Never on the screen: safety switches (`allow_remote`, `allow_local_pages`), service URLs and ports, the AI
model and its tuning, wake thresholds, timeouts, file paths, hotkeys. A click must not be able to weaken
a protection or break the setup.

## Behaviour

- Values are read from the files each time the screen is shown, so it matches hand edits.
- Each change is checked against the settings model (ranges, the HH:MM pattern) before it is written;
  an invalid value shows a red line under the control and nothing is saved.
- Saved with `config.local_update.set_local` (keeps the file's comments), one key at a time.
- "now": applied at once through the same code as the tray (wake word, microphone, Start with Windows),
  and the tray's check marks follow; hide-after updates the running auto-hide.
- "restart": a bar at the top lists what waits for a restart, with a **Restart JARVIS** button (the
  tray's Restart). The bar disappears if the values are set back to what JARVIS runs with.
- "n8n": a bar says the workflows need updating, with an **Update n8n** button that runs
  `scripts/setup_n8n.py` hidden (no console window), shows "Updating n8n…", then "n8n updated." or the
  script's own last message (e.g. that Docker isn't running). Nothing runs without that click.
- The phone setting's help text says it needs the free ntfy app, and that setup prints the topic.

## Structure

- `ui/settings_page.py`: `FIELDS` (the table above as data) and `SettingsPage(QWidget)`; no knowledge of
  JarvisApp beyond a small actions object.
- `Dashboard` gets sections: `add_section(name, page, icon)` and `show_section(name)`; Activity becomes
  one section, Settings another. Arrow keys change the day only on Activity.
- `JarvisApp`: creates the Settings page with the dashboard; tray item "Settings" opens the dashboard on
  it; the microphone menu is rebuilt each time the tray menu opens.

## Approaches considered

- A Settings page in the existing dashboard window (picked): same look, rail already built for it.
- A separate settings dialog: one more window to manage, breaks the "one dashboard" plan.
- A generated form over every setting in the model: shows dangerous and confusing keys; rejected.
