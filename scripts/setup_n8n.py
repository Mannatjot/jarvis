"""Set up the local n8n for JARVIS. Safe to run again: it updates, never duplicates.

  1. Makes the shared token (data/secrets/n8n_token) if it doesn't exist.
  2. Saves it in n8n as the "JARVIS token" Header Auth credential (n8n encrypts it).
  3. Imports the workflows from integrations/workflows (made by build.py) with your settings filled in
     (home_place, country, currency, phone), and switches on the ones JARVIS runs. Lists kept inside
     n8n (routines, watched pages, price alerts) are carried over. The Morning Briefing is switched on
     only when briefing_time is set.
  4. Checks the Ping workflow answers.

Only JARVIS's own workflows (fixed ids starting "jarvis") are touched.

  .venv\\Scripts\\python.exe scripts\\setup_n8n.py [--restart]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import load_settings                         # noqa: E402
from integrations.n8n import (CATALOG_FILE, TOKEN_HEADER, WORKFLOW_DIR, N8nClient, N8nError,  # noqa: E402
                              create_token, load_catalog)

CRED_ID, CRED_NAME = "jarvisToken00001", "JARVIS token"
GOOGLE_ID, GOOGLE_NAME = "jarvisGoogleAuth", "JARVIS Google"
# The least Google access the workflows need: read mail, create drafts, read and add calendar events.
GOOGLE_SCOPES = " ".join("https://www.googleapis.com/auth/" + s for s in
                         ("gmail.readonly", "gmail.compose", "calendar.events"))
OAUTH_CALLBACK = "http://localhost:5678/rest/oauth2-credential/callback"

# country -> currency, for the common cases; anything else falls back to USD
CURRENCY_OF = {"IN": "INR", "US": "USD", "GB": "GBP", "CA": "CAD", "AU": "AUD", "NZ": "NZD", "JP": "JPY",
               "CN": "CNY", "SG": "SGD", "AE": "AED", "SA": "SAR", "CH": "CHF", "SE": "SEK", "NO": "NOK",
               "DK": "DKK", "PL": "PLN", "BR": "BRL", "MX": "MXN", "ZA": "ZAR", "KR": "KRW", "HK": "HKD",
               "MY": "MYR", "TH": "THB", "ID": "IDR", "PH": "PHP", "TR": "TRY", "IL": "ILS", "CZ": "CZK",
               "HU": "HUF", "RO": "RON", "NP": "NPR", "PK": "PKR", "BD": "BDT", "LK": "LKR",
               **{c: "EUR" for c in "AT BE CY DE EE ES FI FR GR HR IE IT LT LU LV MT NL PT SI SK".split()}}


def docker(*args: str, check: bool = True, user: str | None = None) -> str:
    cmd = ["docker", *args] if user is None else ["docker", args[0], "-u", user, *args[1:]]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise SystemExit(f"docker {' '.join(args[:3])} failed:\n{(r.stderr or r.stdout).strip()[-800:]}")
    return r.stdout


def local_timezone() -> str | None:
    """This PC's time zone as an IANA name ("Asia/Kolkata"), via the ICU library in Windows 10/11."""
    if sys.platform != "win32":
        return None
    import ctypes
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation") as k:
            win_id = winreg.QueryValueEx(k, "TimeZoneKeyName")[0]
        icu = ctypes.WinDLL("icu.dll")
        f = icu.ucal_getTimeZoneIDForWindowsID
        f.restype = ctypes.c_int32
        f.argtypes = [ctypes.c_wchar_p, ctypes.c_int32, ctypes.c_char_p, ctypes.c_wchar_p, ctypes.c_int32,
                      ctypes.POINTER(ctypes.c_int)]
        buf, status = ctypes.create_unicode_buffer(64), ctypes.c_int(0)
        n = f(win_id, -1, None, buf, 64, ctypes.byref(status))
        return buf.value[:n] if status.value <= 0 and n > 0 else None
    except (OSError, AttributeError):
        return None


def windows_country() -> str:
    """Two-letter region from Windows' Region setting ("IN"), or ""."""
    if sys.platform != "win32":
        return ""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International\Geo") as k:
            name = str(winreg.QueryValueEx(k, "Name")[0]).upper()
        return name if len(name) == 2 and name.isalpha() else ""
    except OSError:
        return ""


def phone_topic(path: Path) -> str:
    """A long random ntfy.sh topic name, kept in data/secrets (anyone who knows it can read the messages)."""
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    import secrets
    topic = "jarvis-" + secrets.token_urlsafe(18).replace("_", "x").replace("-", "y")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(topic, encoding="utf-8")
    return topic


def fill(text: str, values: dict[str, str]) -> str:
    """Put each setting into the workflow JSON. The value lands inside a JS '...' string, which is
    itself inside a JSON string: escape for JS first, then for JSON."""
    for k, v in values.items():
        js = str(v).replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ")
        text = text.replace(k, json.dumps(js)[1:-1])
    return text


def saved_static_data(container: str, wid: str):
    """The workflow's stored lists (routines, watches ...) in n8n now, so a reimport keeps them."""
    out = docker("exec", container, "n8n", "export:workflow", f"--id={wid}", check=False)
    start = out.find("[{")
    if start < 0:
        return None
    try:
        return json.loads(out[start:])[0].get("staticData")
    except (ValueError, IndexError, AttributeError):
        return None


def google_credential(container: str) -> str:
    """Creates the empty "JARVIS Google" sign-in once. You add your own client ID and secret and
    click Connect in n8n; a later run never touches it (that would throw your sign-in away)."""
    out = docker("exec", container, "n8n", "export:credentials", f"--id={GOOGLE_ID}", check=False)
    if GOOGLE_ID in out:
        return "kept"
    cred = [{"id": GOOGLE_ID, "name": GOOGLE_NAME, "type": "oAuth2Api", "data": {
        "grantType": "authorizationCode", "authUrl": "https://accounts.google.com/o/oauth2/v2/auth",
        "accessTokenUrl": "https://oauth2.googleapis.com/token", "clientId": "", "clientSecret": "",
        "scope": GOOGLE_SCOPES, "authQueryParameters": "access_type=offline&prompt=consent",
        "authentication": "body"}}]
    push_and_run(container, json.dumps(cred), "jarvis-google-cred.json", "import:credentials")
    return "created"


def push_and_run(container: str, data: str, name: str, *command: str) -> str:
    """Copy a file into the container, run an n8n command on it, then delete it (it may hold the token)."""
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        local.write_text(data, encoding="utf-8")
        docker("cp", str(local), f"{container}:/tmp/{name}")
    try:
        return docker("exec", container, "n8n", *command, f"--input=/tmp/{name}")
    finally:
        docker("exec", container, "rm", "-f", f"/tmp/{name}", check=False, user="root")


async def ping(url: str, token: str) -> str:
    client = N8nClient(url, token)
    try:
        wf = load_catalog()["ping"]
        return (await client.run(wf, {})).get("say", "")
    finally:
        await client.aclose()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--restart", action="store_true", help="restart the n8n container afterwards")
    args = ap.parse_args()
    s = load_settings()
    c = s.n8n.container

    if docker("inspect", "-f", "{{.State.Running}}", c, check=False).strip() != "true":
        print(f"The n8n container {c!r} isn't running. Start Docker Desktop, then: docker start {c}")
        return 1

    token_path = s.n8n.token_path(s.paths.root)
    existed = token_path.exists()
    token = create_token(token_path)
    print(f"Token: {'kept' if existed else 'created'} in {token_path}")

    cred = [{"id": CRED_ID, "name": CRED_NAME, "type": "httpHeaderAuth",
             "data": {"name": TOKEN_HEADER, "value": token}}]
    push_and_run(c, json.dumps(cred), "jarvis-cred.json", "import:credentials")
    print(f"Credential {CRED_NAME!r} saved in n8n.")
    print(f"Credential {GOOGLE_NAME!r}: {google_credential(c)} (connect it in n8n to use Gmail and Calendar; "
          f"redirect URL {OAUTH_CALLBACK})")

    inbox = f"http://host.docker.internal:{s.n8n.inbox_port}"
    tz = local_timezone()
    print(f"Time zone for schedules: {tz or 'n8n default (could not read this PC’s)'}")
    country = (s.n8n.country or windows_country() or "US").upper()
    currency = (s.n8n.currency or CURRENCY_OF.get(country, "USD")).upper()
    topic = phone_topic(s.paths.root / "data" / "secrets" / "ntfy_topic") if s.n8n.phone else ""
    print(f"Home: {s.n8n.home_place or '(not set: weather needs a place each time)'}; news region {country}; "
          f"currency {currency}; phone notifications {'on' if topic else 'off'}")
    values = {"__JARVIS_INBOX__": inbox, "__HOME__": s.n8n.home_place, "__COUNTRY__": country,
              "__CURRENCY__": currency, "__PHONE_TOPIC__": topic,
              "__MAIL_ALERTS__": "true" if s.n8n.mail_alerts else "false",
              "__EVENT_MINUTES__": str(s.n8n.event_reminder_minutes)}

    files: dict[str, list] = {}
    for wf in load_catalog(CATALOG_FILE).values():
        files.setdefault(wf.file, []).append(wf)
    for file, entries in files.items():
        data = json.loads(fill((WORKFLOW_DIR / file).read_text(encoding="utf-8"), values))
        flow = data[0]
        wid = flow["id"]
        if not wid.startswith("jarvis"):
            raise SystemExit(f"{file}: workflow ids must start with 'jarvis'")
        if tz:
            flow["settings"]["timezone"] = tz
        on = any(w.runnable for w in entries)
        switch = next((w.enabled_by for w in entries if w.enabled_by), "")
        if switch == "briefing_time":
            on = bool(s.n8n.briefing_time)
            if on:
                h, m = (int(x) for x in s.n8n.briefing_time.split(":"))
                for n in flow["nodes"]:
                    if n["type"].endswith("scheduleTrigger"):
                        n["parameters"]["rule"]["interval"][0].update(triggerAtHour=h, triggerAtMinute=m)
        kept = saved_static_data(c, wid)
        if kept:
            flow["staticData"] = kept
        push_and_run(c, json.dumps(data), f"{wid}.json", "import:workflow")
        if on:
            docker("exec", c, "n8n", "publish:workflow", f"--id={wid}")
        else:
            docker("exec", c, "n8n", "unpublish:workflow", f"--id={wid}", check=False)
        state = "switched on" if on else "switched off"
        print(f"Workflow {flow['name']!r}: imported, {state}" + (", lists kept" if kept else ""))
    if topic:
        print(f"Phone: install the free ntfy app and subscribe to the topic {topic} "
              f"(it is also in data/secrets/ntfy_topic). Keep it private.")

    if args.restart:
        print("Restarting n8n...")
        docker("restart", c)

    for attempt in range(20):
        try:
            print("Ping:", asyncio.run(ping(s.n8n.url, token)))
            return 0
        except N8nError as e:
            last = str(e)
            import time
            time.sleep(2)
    print("Ping failed:", last, "\nTry again with --restart.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
