"""Set up the local n8n for JARVIS. Safe to run again: it updates, never duplicates.

  1. Makes the shared token (data/secrets/n8n_token) if it doesn't exist.
  2. Saves it in n8n as the "JARVIS token" Header Auth credential (n8n encrypts it).
  3. Imports the workflows from integrations/workflows and switches on the ones JARVIS runs.
     Scheduled ones (Morning Hello) are imported switched off: turn them on in n8n if you want them.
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

    inbox = f"http://host.docker.internal:{s.n8n.inbox_port}"
    tz = local_timezone()
    print(f"Time zone for schedules: {tz or 'n8n default (could not read this PC’s)'}")
    for wf in load_catalog(CATALOG_FILE).values():
        data = json.loads((WORKFLOW_DIR / wf.file).read_text(encoding="utf-8").replace("__JARVIS_INBOX__", inbox))
        wid = data[0]["id"]
        if not wid.startswith("jarvis"):
            raise SystemExit(f"{wf.file}: workflow ids must start with 'jarvis'")
        if tz:
            data[0]["settings"]["timezone"] = tz
        text = json.dumps(data)
        push_and_run(c, text, f"jarvis-{wf.name}.json", "import:workflow")
        if wf.runnable:
            docker("exec", c, "n8n", "publish:workflow", f"--id={wid}")
        print(f"Workflow {wf.title!r}: {'imported and switched on' if wf.runnable else 'imported, switched off'}")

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
