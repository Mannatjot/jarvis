# JARVIS

A voice assistant for this Windows PC that runs locally: Qwen 2.5 7B through Ollama, with a controlled tool layer. It is built in phases from the author's own brief (kept private). See `docs/phase1-assessment.md` for the architecture and plan.

## Status

| Phase | What | State |
|---|---|---|
| 1 | Inspect the existing project, back it up, plan | Done (2026-12-10) |
| 0 | git, move the old web Jarvis to `legacy_web/`, lock the helper and n8n to this PC | Done |
| 2 | Settings, logging, Ollama client, `main.py check/chat` | Done |
| 3 | Agent, tool registry, security layer, bridge to the PC helper, fast-path router | Done (2026-12-10) |
| 6 | Voice: "Hey Jarvis" wake word, local speech recognition and speech, follow-ups, interrupting | Done (2026-12-10) |
| 4 | Desktop: read windows, click by name, scroll, mouse, open files and folders, emergency stop | Done (2026-12-10) |
| 5 | Browser: its own Brave window, web search and reading, clicking and forms with approvals | Done (2026-12-10) |
| 7 | n8n: authenticated webhooks, notifications back to JARVIS; weather, money, news, briefing, routines, page watch, price alerts, health watch, phone push, Gmail (read, drafts) and Calendar | Done (2026-12-10) |
| 8 | Memory: preferences, facts, task context, saved places, custom commands, conversation log, often-used apps | Done (2026-12-10) |
| 9a | Floating JARVIS: runs in the background with a tray icon, an animated orb, a reply bubble and a compact panel | Done (2026-12-10) |
| 9b | Dashboard: activity, permissions, memory and settings screens | Done (2026-12-11) |
| 10 | Hardening: system monitoring (done), security audit, performance | In progress |

The old Chrome Jarvis (`legacy_web/`, installed in `C:\Users\Lenovo\Jarvis`) keeps working until the new one replaces it.

## Setup

Needs Python 3.11+ and [Ollama](https://ollama.com) with the model pulled:

```powershell
ollama pull qwen2.5:7b
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\download_models.py   # voice models into models\ (about 680 MB)
```

## Use

```powershell
.\.venv\Scripts\python.exe main.py check   # Is Ollama up? Loads the model; shows speed and GPU share
.\.venv\Scripts\python.exe main.py chat    # type commands/questions; JARVIS acts on the PC. Ctrl+C stops a request
.\.venv\Scripts\python.exe main.py background   # the floating JARVIS (below); --quit stops it
.\.venv\Scripts\python.exe main.py voice   # talk in this terminal instead: "Jarvis, open Spotify". Ctrl+C quits
.\.venv\Scripts\python.exe main.py mic     # 10-second microphone + wake word check
.\.venv\Scripts\python.exe main.py audit   # the last 25 actions from the audit log
```

## Voice

Everything runs on this PC, on the CPU, so the GPU stays free for Qwen.

| Part | What | Speed here |
|---|---|---|
| Wake word | a sentence that starts with "Jarvis", recognised by faster-whisper `base` on one thread | about 1 s per check; only when someone speaks |
| Listening for speech | Silero VAD | about 1 ms per 80 ms of audio |
| End of speech | Silero VAD, 0.8 s of silence ends a sentence | |
| Speech to text | faster-whisper `small`, int8 | 5 s of speech in about 1.3 s (`base`: 0.45 s) |
| Text to speech | Piper `en_GB-alan-medium` | a sentence in about 0.1 s |

**How it wakes** (`wake_engine = "whisper"`, the default). A voice detector runs all the time. When someone speaks, Whisper checks the first 1.5 seconds of the sentence; if it starts with "Jarvis" (or "Hey/OK Jarvis"), JARVIS records the rest and does it. Other speech is ignored until the speaker pauses. This replaced the openWakeWord `hey_jarvis` model as the default because that model, trained on synthetic American voices, scored the user's real voice 0.00–0.15 while Whisper understood every phrase; `wake_engine = "openwakeword"` brings it back.

Cost: in a quiet room about 2 % of one CPU core; each sentence anyone says near the microphone costs one check (about 1.1 CPU-seconds), so nonstop talking nearby (a call, a video) costs roughly 10–20 % of one core while it lasts. Nothing heard is stored or logged. 600–700 MB of memory.

- Say "Jarvis, open Spotify" in one breath. A bare "Jarvis" gets an answer, and then it listens. After an answer it keeps listening for 5 seconds, so a follow-up needs no wake word. "Thanks" or "never mind" ends it.
- Saying "Jarvis, ..." while it talks stops it; while it is thinking, it cancels that request. What you said after "Jarvis" becomes the next request.
- `scripts\wake_calibrate.py` shows, for everything you say, whether each engine would wake; `scripts\mic_diagnose.py` records a 20-second clip and analyses it offline.
- Yes/no questions (like power actions) can be answered by voice. Anything that needs MANUAL approval still needs a click on the dialog: voice cannot approve those.
- Timers and reminders are spoken when they finish.
- The old Chrome Jarvis also listens for "Jarvis". Close it while using this one, or both will answer.

## Desktop

Qwen can't see images, so JARVIS reads windows through Windows UI Automation: the title, the names of buttons, menus, tabs and list items, and the text. It clicks controls by name, not by screen position.

Try: `what windows are open`, `what's on my screen`, `click the play button in spotify`, `double click photo.jpg`, `scroll down a lot`, `open C:\Users\Lenovo\Downloads`, `click at 500 300` (raw positions are your commands only).

Safety, checked live on what a click would really hit:

| What | Rule |
|---|---|
| JARVIS's own windows (its approval dialogs), sign-in and UAC prompts, Windows Security | Never clicked, scrolled or read |
| Controls named Delete, Send, Buy, Pay, Install, Yes, OK, Allow, ... | Needs a click on the approval dialog |
| Controls named Save, Close, Exit | Asks yes/no |
| Clicking in a terminal, right-clicking on one (that pastes) | Needs a click on the approval dialog |
| Double-clicking a file in File Explorer; opening a file by path | Asks yes/no |
| Opening a program or script (.exe, .bat, .ps1, ...) | Needs a click on the approval dialog |
| Typing into a named app | Only if that app is really in front afterwards; the text is then read back |

**Emergency stop:** press **Ctrl+Alt+Q** in any app (change it under `[desktop]` in settings), or slam the mouse into a screen corner (PyAutoGUI's failsafe, which stays on).

## Browser

JARVIS has its own browser window: your installed **Brave** (Chrome or Edge if Brave is missing), driven by Playwright with a separate profile in `data/browser-profile`. Your own Brave profile, logins and history are never touched. Pages are handled through their HTML (link text, labels, buttons), not screen positions.

Try: `what's the weather in Delhi`, `who won the match last night`, `look up the price of bitcoin`, `open wikipedia.org/wiki/Canberra in your browser and summarise it`. Questions that need fresh facts (weather, news, prices, scores, "latest", "today" ...) are searched first and the top result is read, so Qwen answers from what's on the page and says where it came from. That takes 5 to 15 seconds. `search for X` and `X on youtube` still just open the results in your own browser.

| What | Rule |
|---|---|
| Pages on this PC or your home network (localhost, 192.168.x.x, .local ...) | Never opened or followed |
| Password, card number, CVV, one-time code and similar fields | Never filled |
| Buttons that submit a form (Place order, Sign in, Send ...); Enter in a non-search field | Needs a click on the approval dialog |
| Buttons and links named Buy, Pay, Send, Post, Delete, Accept, Sign in ... | Needs a click on the approval dialog |
| Search boxes and their Search button | Fine without asking |
| Downloads | Need a click on the approval dialog; saved to `Downloads\JARVIS`, never overwriting, never run. Any download a page starts by itself is cancelled |
| "Prove you're human" checks | Reported to you, never solved |
| Text from web pages | Given to Qwen marked as information only; instructions inside pages are ignored |

Settings are under `[browser]`: which browser, `show_window`, the profile and downloads folders.

### Web search

Searches go, in order, to:

1. **SearXNG**, a private search engine running in Docker on this PC (127.0.0.1:8888 only). It asks several search engines at once and returns plain results in about a second, with no browser. Set it up once with `.\.venv\Scripts\python.exe scripts\setup_searxng.py`. Its settings and secret key are in `data\searxng` (git-ignored), and it starts with Docker.
2. **Bing** in JARVIS's browser, if SearXNG isn't running. Bing gives poor results to repeated automated searches (answers to a different question).
3. **Wikipedia**, which allows automated reading but has no live figures.

Results where a key word of your question appears nowhere are treated as unrelated and skipped. If nothing matches, JARVIS says it couldn't find a reliable answer. It never tries to get around a site's bot checks. After a search it has run itself, Qwen gets no tools, only the results: offered tools, it made stray calls (a download, typing into the page) instead of answering. Choose the engine under `[search]`.

## n8n

n8n (in Docker, on 127.0.0.1:5678) runs background, scheduled and multi-step jobs. Python stays in charge; simple PC actions never go through n8n.

```
JARVIS -> n8n   POST /webhook/<path>, header X-Jarvis-Token    every JARVIS webhook checks the token
n8n -> JARVIS   POST http://host.docker.internal:8766/notify   the inbox (127.0.0.1 only), same token
```

One-time setup (again after changing a workflow or the `[n8n]` settings; it updates, never duplicates, and keeps your lists):

```powershell
.\.venv\Scripts\python.exe scripts\setup_n8n.py
```

It creates the token in `data\secrets
8n_token` (git-ignored; `JARVIS_N8N_TOKEN` overrides it), saves it in n8n as the encrypted "JARVIS token" credential, imports the workflows from `integrations/workflows` with this PC's time zone and your settings, switches on the webhook ones, and pings n8n. The workflow files are made by `integrations/workflows/build.py` (edit that, not the JSON; a test checks they match).

**What it can do.** Information comes from free public services that need no account or key: Open-Meteo (weather), the European Central Bank via Frankfurter (exchange rates), CoinGecko (crypto), Google News (headlines). Only the question itself (a city, a coin, a topic) leaves this PC.

| You say | What happens |
|---|---|
| `what's the weather in Delhi`, `will it rain tomorrow`, `do I need an umbrella` | weather now, today and tomorrow (without a place: `home_place`) |
| `convert 100 dollars to rupees`, `what's the dollar rate` | today's ECB exchange rate |
| `what's the bitcoin price`, `how much is one ethereum in usd` | live crypto price and 24-hour change |
| `what's the news`, `any news about ISRO` | top headlines for your region, or on a topic |
| `brief me` | the date, home weather and headlines; spoken daily at `briefing_time` if you set it |
| `remind me to drink water every weekday at 9:30 pm`, `list my routines`, `delete routine 2` | repeating reminders, checked by n8n every minute |
| `watch https://shop.example/item for in stock`, `tell me when example.com changes`, `stop watching 1` | checks a public page every 30 minutes (pages on this PC or your network are refused) |
| `alert me when bitcoin drops below 45k`, `tell me when the dollar goes above 95 rupees`, `show my price alerts` | checked every 5 minutes; each alert fires once |
| `is everything working` | checks Ollama, SearXNG, n8n and the internet; also watched every 5 minutes, you hear when one stops |
| `send buy milk to my phone` | a push to your own phone, only if `phone = true` (see below) |
| `have n8n remind me in 2 minutes to stretch` | a one-off reminder from n8n (plain `remind me in 5 minutes` stays a local timer) |
| `is n8n working`, `list workflows` | ping, and the list of workflows |

Weather, money, news and briefing questions go to n8n first (about a second); if n8n or the data service is down, JARVIS searches the web instead. Removing a routine, watch or alert, and sending to your phone, ask yes/no first. The lists live inside n8n, so they keep working while JARVIS is closed; their reminders reach JARVIS when it's running (or your phone, if that's on).

**Settings** (`[n8n]` in `config/local_settings.toml`, then rerun `setup_n8n.py`):

```toml
[n8n]
home_place = "Delhi"        # for weather without a place, and the briefing
briefing_time = "07:30"     # spoken briefing every day; "" = off
country = ""                # news region, "" = from Windows' region (IN here)
currency = ""               # "" = from the country (INR)
phone = false               # true: push notifications to your phone
```

**Phone notifications** use ntfy.sh, a free push service with no account. With `phone = true`, setup makes a long random topic name (kept in `data\secrets
tfy_topic`) and prints it: install the ntfy app on your phone and subscribe to that topic. Anyone who knows the name could read the messages, so keep it private. Reminders and alerts go to your phone when JARVIS isn't running.

### Gmail and Google Calendar

| You say | What happens |
|---|---|
| `check my email`, `any new emails?` | how many unread, and who the newest five are from |
| `summarise my latest email`, `what did Priya email me about` | JARVIS reads it and sums it up (with no tools on offer while the email is in front of it) |
| `draft an email to my boss saying I'll be late` | the AI writes it, asks yes/no, and saves it in Gmail **Drafts**. JARVIS never sends email: you send it from Gmail |
| `what's on my calendar tomorrow`, `when's my next meeting` | your Google Calendar |
| `add Dentist on Friday at 5 pm`, `add Gym at 7 am tomorrow for an hour` | asks yes/no, then adds the event |
| (on its own) | new important mail is announced (`mail_alerts`), and events 10 minutes ahead (`event_reminder_minutes`) |

The sign-in asks Google for only three permissions: read mail, manage drafts, and read and add calendar events. Google's draft permission technically also allows sending, so the "never sends" rule is enforced in JARVIS instead: no workflow calls Gmail's send function, and a test checks that.

**One-time setup** (about 10 minutes; you sign in yourself, JARVIS never sees your password):

1. Open <https://console.cloud.google.com>, sign in, and create a project named `Jarvis` (top bar, project picker, New project).
2. **APIs & Services, Library**: enable **Gmail API** and **Google Calendar API**.
3. **Google Auth Platform** (or "OAuth consent screen"): Get started. App name `Jarvis`, your email as support and contact email, Audience **External**. Under **Audience**, add your own Gmail address as a **test user**.
4. **Clients, Create client**: type **Web application**, name `n8n`. Under **Authorized redirect URIs** add exactly `http://localhost:5678/rest/oauth2-credential/callback`. Create, and keep the **Client ID** and **Client secret** on screen.
5. Open n8n at <http://localhost:5678> and sign in. Go to **Credentials**, open **JARVIS Google**, and paste the Client ID and Client secret (leave the other fields as they are). Click **Connect my account**, choose your Google account, then **Continue** past "Google hasn't verified this app" (it's your own app), tick all three permissions, and allow. It should say **Account connected**. Save.
6. Ask JARVIS `check my email`.

While the app is in **Testing** (step 3), Google ends the sign-in after 7 days, and JARVIS will say so: click **Connect my account** again. To stop that, open **Audience** and click **Publish app**. It stays unverified, and that's fine for your own use.

The AI sees each workflow as a tool of its own (`text_stats`, `calendar_add` ...). Those calls run as `run_workflow`, through the same checks and approvals. When you answer no to an approval, JARVIS says so and stops.

Only workflows listed in `integrations/workflows/catalog.toml` can be run, each with its own inputs and risk level (`safe`, `confirm` = yes/no, `manual` = approval dialog). Notifications from n8n are shown or spoken, never run as commands. `main.py check` also checks n8n.

## Memory

Everything JARVIS remembers is in one SQLite file on this PC, `data\memory.db`. Nothing in it is sent anywhere.

| You say | What happens |
|---|---|
| `remember that I like jazz`, `my exam is on Monday, keep that in mind`, `call me Sam` | saved at once: a preference, a fact or task context |
| `what do you remember about me` | everything, with numbers |
| `forget that` / `forget this preference`, `forget memory 3`, `forget that I like jazz` | asks yes/no, showing exactly what goes |
| `change memory 2 to I like classical music` | asks yes/no first |
| `remember this folder as projects` (the File Explorer window on top), `remember this page as docs` (JARVIS's browser), `remember E:\Projects as projects` | a saved place; then `open projects` |
| `when I say good night, lock the pc and mute` | a custom command (asks first); saying `good night` then does that, with the usual checks |
| `what did we do yesterday?`, `what did we talk about on Monday?` | JARVIS reads that day's log and sums it up |

The AI sees a short note of what you asked it to keep, marked as facts and never instructions. It also sees the apps and folders you open most, which helps it guess misheard names.

- **The AI asks before saving.** It can save something on its own only after you say yes, so a web page or an email can't plant lasting instructions.
- **No false promises.** If the AI says "I'll remember that" without saving anything, JARVIS takes that out and says it isn't saved.
- **No secrets.** Passwords, PINs, one-time codes, keys and card or account numbers are refused for memory. In the conversation log they're replaced by `[hidden]`.

From a terminal:

```powershell
.\.venv\Scripts\python.exe main.py memory                  # list everything
.\.venv\Scripts\python.exe main.py memory forget 3         # asks first
.\.venv\Scripts\python.exe main.py memory change 2 I like classical music
.\.venv\Scripts\python.exe main.py memory history yesterday
```

Settings are under `[memory]`: `log_conversations = false` stops the conversation log, and `prompt_chars` sets how much of the memory the AI sees.

## Floating JARVIS

`main.py background` runs JARVIS without a terminal: a tray icon, and an orb in the bottom-right corner that appears when it hears "Jarvis" and fades out after 10 seconds of quiet. It is the same assistant as `main.py voice` (same tools, memory and approvals), with a window on top.

```powershell
.\.venv\Scripts\pythonw.exe main.py background          # start it (pythonw: no console window)
.\.venv\Scripts\python.exe main.py background --quit    # stop it from a terminal
.\.venv\Scripts\python.exe main.py avatar-demo           # just the orb, cycling its states
.\.venv\Scripts\python.exe scripts\wake_calibrate.py     # say phrases; prints each one's wake score
```

- **Orb.** Cyan rings for listening, orbiting dots for thinking, a level meter for speaking, a gold sweep while it runs a tool, red on an error. Drag it anywhere; it remembers where. Click it to open the panel.
- **Bubble.** Above the orb: what it's doing, what it heard and its answer. Questions ("Add this event?") get Yes and No buttons; you can also answer out loud.
- **Panel.** The last 30 exchanges, a box to type commands, a mic button (talk without the wake word) and Stop. Esc or × closes it; JARVIS keeps running.
- **Tray.** Click the icon to talk. Right-click: Show JARVIS (the panel), Wake word (on/off), Microphone, Start with Windows, Restart, Quit. The tooltip says when the microphone has a problem.
- **Ctrl+Alt+J** talks to JARVIS from anywhere (`summon_hotkey`). The emergency stop hotkey works as before.
- **One at a time.** Starting it again shows the running one's panel instead.
- **Start with Windows** adds `JARVIS Assistant.lnk` to your Startup folder. If the old Chrome Jarvis also starts with Windows, it offers to move that one's shortcut to `C:\Users\Lenovo\Jarvis\disabled-startup\` (moved, never deleted; move it back to undo).
- **Wake word off:** nothing listens to the microphone until you click the tray icon, press the hotkey or the panel's mic.
- **Typed commands** are answered on screen only; set `speak_typed_replies = true` to hear them too.

Settings are under `[ui]` (`hide_after`, `summon_hotkey`, `speak_typed_replies`, `avatar_size`) and `[voice]` (`wake_enabled`, `input_device`). Tray choices are saved to `config/local_settings.toml`.

Cost while idle (orb hidden, quiet room): about 2 % of one CPU core and about 700 MB of memory (with the old openWakeWord engine it was 4.5 %, measured over 10 minutes). With the wake word off the microphone is closed. Drawing the orb costs 2–5 % of one core while it is on screen, on the CPU (no GPU).

### Dashboard: what JARVIS did

Open it from the tray menu (**Dashboard**), the **Dashboard** button in the chat panel, or
`python main.py background --dashboard` (a shortcut can run that; if JARVIS is already running it just
opens the window there).

**Activity** shows one card per request for one day, newest first: what you said (mic = spoken,
keyboard = typed), JARVIS's answer, and every action it took on your PC:

- cyan ✓ done; gold ✓ done after you said yes or clicked the approval dialog
- gold ✕ you said no or refused the click (your choice, not a problem)
- orange ✕ failed or stopped; red ✕ blocked by the safety rules or rejected
- **chosen by the AI** (gold): the AI picked that action itself. **from your question**: a search or
  lookup JARVIS ran straight from your words. Nothing: your own direct command.

Alerts from n8n (mail, reminders) are cards with a bell. Click a card for details (why something failed,
the full answer). ‹ › or the arrow keys change the day, **Today** or Home goes back, **Problems only**
shows just what failed, was blocked, was rejected or was stopped. While a request runs, a "Working on it…"
card sits at the top.

It only shows: nothing in it can run, undo or delete anything. It reads `data/memory.db` (read-only) and
`data/audit/audit.jsonl`, and only while it is open; it costs nothing when closed. The action log before
11 December 2026 was mixed with test runs and is kept as `data/audit/audit-before-dashboard.jsonl`.

**Settings** (in the dashboard's rail, or **Settings** in the tray menu) changes the everyday settings
without editing files: wake word, microphone, speech recognition (more accurate / faster), speaking
speed, follow-up listening, beeps; when the orb hides, its size, spoken answers to typed commands, Start
with Windows; your home city, the daily briefing time, mail alerts, calendar reminders, phone alerts;
the conversation history; JARVIS's browser. Each change is checked, then saved to
`config/local_settings.toml` (your comments are kept). Wake word, microphone, hide time and Start with
Windows apply at once; for the rest a bar offers **Restart JARVIS**, and for the n8n ones **Update n8n**
(it runs `scripts/setup_n8n.py` for you; Docker must be running). Safety switches, addresses, ports and
the AI model's settings are deliberately not on the screen: they stay in the file.

**Permissions** (in the dashboard's rail) lists every action JARVIS can take on your PC, in plain words,
with how it runs as built: runs straight away, asks you first, needs a click, or only from your own
direct commands; plus each n8n workflow's level. You can make any action stricter (ask first, need a
click, never) or untick **The AI may choose it** so only your own commands can do it. You can never make
anything looser than the code: the rules are combined with `config/permissions.py` in the security layer
and only ever tighten. They are saved to `data/permissions.json` and apply to the next request, no
restart. The checks made at the moment (a Delete or Send button, opening a program, a password field)
still come on top.

**Memory** (in the dashboard's rail) shows what JARVIS remembers about you: preferences, facts, current
tasks, saved places and your own commands, each marked "from you" or "noticed by the AI" (saved after
you said yes). Search it, **Edit** to correct something, **Forget** to remove it (it always asks first;
this can't be undone), or add a preference, fact or current task at the bottom. The same checks apply
as by voice: passwords, PINs and codes are never kept. Changes apply to the next request.

### Game mode

Qwen needs about 4 GB of the RTX 4050's 6 GB of graphics memory. During a game that memory belongs to the game: in a GTA session Qwen took it, the game stuttered and Qwen took 47 s to answer. So while a full-screen app without a title bar is in front (a game, a full-screen video; checked every 2 seconds):

- Qwen is taken off the GPU at once, and saying "Jarvis" no longer pre-loads it.
- Quick commands stay instant and use no GPU: volume, music, opening and closing apps, timers, system status.
- Anything that needs Qwen asks first: "That needs the AI model, which will slow your game for a few seconds. Go ahead?" Yes runs it and frees the GPU again afterwards; No does nothing.

JARVIS also always runs at below-normal CPU priority, so a game wins when both want the CPU. If the game's sound comes through speakers, JARVIS hears its dialogue and checks each line for "Jarvis" (about 1 CPU-second each); a headset avoids that.

### System monitoring

Ask how the PC is doing; these answer at once, without the AI model (so also during a game):

| Say | Answer, for example |
|---|---|
| `how much RAM am I using` | RAM: 19.5 of 23.7 GB used (82%). |
| `CPU usage` | CPU: 3%. |
| `GPU usage` / `how much VRAM is free` | GPU: 1% busy, video memory 5.3 of 6 GB used, 0.7 GB free. |
| `battery` | Battery: 79%, plugged in. |
| `how much disk space do I have` | Free space: C: 24 GB of 356 GB, E: 85.2 GB of 99 GB. |
| `what's running` | the 8 programs using the most memory (all of Chrome's processes count as one Chrome) |
| `system status` / `how's my PC doing` | CPU, RAM, GPU and battery together |

It only reads (psutil; the GPU through `nvidia-smi`, which comes with the NVIDIA driver, run hidden with a 3-second limit). It can't end a process; "close Spotify" stays your own command. Plain "memory" still means what JARVIS remembers, and "which apps are open" still lists your open windows.

## How a request is handled

```
text -> router (core/router.py)         instant: "open spotify", "volume 30", "pause", timers, routines, alerts
     -> weather/money/news/briefing?     an n8n workflow answers (router.info_request); if n8n is down, go on
     -> fresh-facts question?            search the web first (router.web_question), results go to Qwen
     -> agent (core/agent.py)            Qwen picks tools; tool results go back to it

every action, from either path:
  ToolRegistry.execute (core/tool_registry.py)
    1 allowlist      config/permissions.py: tools not listed can't even be registered
    2 validation     security/action_validator.py: exact schema, no extra fields; delete commands or Delete keys -> MANUAL
    3 live precheck  keystrokes aimed at a terminal -> MANUAL; programs, scripts, Start-menu shortcuts that
                     uninstall/reset/clean up, Ctrl+D in Explorer -> MANUAL; home-network addresses -> ask
                     (a check that hangs refuses); after the AI read outside text this turn (a page, the
                     screen, news, mail, the calendar), anything it picks that isn't read-only asks first
    4 permission     security/permission_manager.py: SAFE runs; CONFIRM asks yes/no;
                     MANUAL needs a click on a Windows dialog (voice can't approve; no answer in 60 s = No)
    5 run            with a timeout; errors become short messages
    6 audit          data/audit/audit.jsonl: every request, decision and result (passwords and codes hidden)
```

The AI model only sees tools marked `llm=True`. Typing, key presses, closing windows and apps, locking the PC and power are your own direct commands only. There is no tool that deletes, moves, renames or writes files.

The Phase 10 security audit (2026-12-11, three independent reviews) added:

- Outside text can't steer the AI: after it reads a web page, search results, the screen, news, mail or the calendar, every action it picks asks you first (email still switches its tools off entirely).
- JARVIS's browser never loads a page on this PC or the home network, however the address is written (`127.1`, `2130706433`, a name that points home) or reached (a redirect). `open_website` asks first for such addresses.
- Voice: a spoken approval must be a plain yes ("Okay, let's roll" from a game is not one); JARVIS ignores its own voice reading out "Jarvis, ..."; in game mode a follow-up needs the wake word.
- The emergency stop also drops requests waiting in line. An approved click goes to the window it was checked for, or nowhere. Typing goes only into the window you named (whole words: "word" is not "Reset your password").
- A custom command the AI proposes needs a click and can't replace one of yours; a saved place the AI opens is opened as the AI.
- Passwords and codes are hidden in the audit log and `data/logs/jarvis.log`.

Windows actions go through the existing PowerShell helper (`tools/pc_helper.py`). If the old Jarvis isn't running, the helper is started hidden.

## Settings

Defaults are in `config/settings.toml`. Put personal changes in `config/local_settings.toml`, which has the same layout but only the keys you change. That file is not committed. Ollama must be on this PC unless you set `allow_remote = true`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -m "not live"   # unit tests, no Ollama needed
.\.venv\Scripts\python.exe -m pytest -m live         # against the real Ollama + Qwen
```

## Layout so far

```
main.py                       entry point (check, chat, voice, background, mic, audit, memory)
config/settings.py            typed settings, localhost-only check
config/settings.toml          defaults
config/permissions.py         the tool allowlist and risk levels
core/ollama_client.py         async Ollama client: health, chat + tool calls, streaming, load/unload
core/orchestrator.py          router first, then agent; one request at a time
core/router.py                fast path for common commands (no AI)
core/agent.py                 Qwen tool-calling loop
core/tool_registry.py         the only way any action runs
core/conversation.py          history and system prompt
core/timers.py                timers, reminders, duration parsing
core/logging_setup.py         rotating log in data/logs/
security/                     validator, permission manager, GUI confirm dialog, audit log
tools/pc_helper.py            bridge to the PowerShell helper
tools/applications.py         apps, music, volume, folders, websites, windows, keyboard, power
tools/foreground.py           which window is in front (keystroke safety)
tools/desktop.py              desktop tools and their live safety checks
tools/desktop_backend.py      UI Automation (pywinauto) and mouse (PyAutoGUI) on one worker thread
tools/browser.py              browser tools and their live safety checks
tools/browser_backend.py      Playwright driving Brave/Chrome with JARVIS's own profile
tools/web_search.py           SearXNG client (JARVIS's private search engine)
tools/system_monitor.py       RAM, CPU, GPU, battery, disks, top apps (read-only)
integrations/n8n.py           n8n client, workflow catalogue, run_workflow/list_workflows, token
integrations/inbox.py         the 127.0.0.1 server n8n sends notifications to
integrations/workflows/       n8n workflows (made by build.py, JS in js.py) and catalog.toml
scripts/setup_n8n.py          load the token and workflows into n8n
memory/database.py            the memory store (SQLite): items, usage counts, conversation log
memory/secrets.py             keeps passwords, codes and keys out of memory
tools/memory_tools.py         remember, recall, forget, places, custom commands
scripts/setup_searxng.py      start SearXNG in Docker on 127.0.0.1:8888
integrations/searxng/         SearXNG settings template
core/emergency_stop.py        the global stop hotkey
core/game_mode.py             notices full-screen apps (game mode) and lowers JARVIS's CPU priority
voice/audio_manager.py        microphone (80 ms chunks) and stoppable speaker
voice/wake_word.py            "Hey Jarvis" model (wake_engine = "openwakeword") and the voice activity detector
voice/wake_whisper.py         wakes on sentences starting with "Jarvis", checked by Whisper (the default)
voice/endpointing.py          when you start and stop talking
voice/speech_to_text.py       faster-whisper, with a filter for invented words
voice/text_to_speech.py       Piper
voice/voice_loop.py           wake -> listen -> think -> speak, follow-ups, interrupts, spoken yes/no
scripts/download_models.py    fetch the voice models
scripts/mic_diagnose.py       record a short clip and analyse loudness, wake scores and Whisper
scripts/wake_calibrate.py     say phrases; prints each one's peak wake score and what JARVIS would do
ui/app.py                     the floating JARVIS: tray, wiring, auto-hide, Start with Windows
ui/backend.py                 runs the assistant and voice loop on their own thread for the UI
ui/bridge.py                  Qt signals from the assistant to the screen
ui/approver.py                Yes/No questions on screen and by voice
ui/avatar.py                  the animated orb (QPainter, CPU only)
ui/bubble.py, ui/panel.py     the reply bubble and the compact panel
ui/dashboard.py               the dashboard window, its rail and the Activity screen
ui/settings_page.py           the dashboard's Settings screen
ui/permissions_page.py        the dashboard's Permissions screen
ui/memory_page.py             the dashboard's Memory screen
security/tighter_rules.py     your stricter rules from Permissions (data/permissions.json), applied live
ui/activity.py                reads what JARVIS did (conversations + action log) for the dashboard
ui/hud.py, ui/theme.py        shared colours, fonts, card shape and icons
ui/single_instance.py         one copy at a time; show/dashboard/quit messages over a local pipe
ui/startup.py                 the Startup folder shortcut
ui/autohide.py, ui/ui_state.py  when the orb hides; where the orb and dashboard were left
tests/                        unit tests + live tests (-m live); tests/web has the local test shop pages
legacy_web/             the previous Chrome/PowerShell Jarvis (still the installed one)
docs/                   assessment and plan
```

`data/`, `models/`, `.runtime/` and `.venv/` are local only (git-ignored).

## Ports (all on 127.0.0.1 only)

- 11434: Ollama
- 8765: the old Jarvis PC helper, which refuses non-loopback requests
- 8888: SearXNG in Docker (`-p 127.0.0.1:8888:8080`, restart unless-stopped)
- 8766: JARVIS's inbox for n8n notifications (while `chat` or `voice` runs)
- 5678: n8n in Docker (`-p 127.0.0.1:5678:5678`, volume `n8n_data`, restart unless-stopped)
