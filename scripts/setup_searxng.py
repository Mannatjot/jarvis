"""Set up SearXNG, JARVIS's private search engine, in Docker on 127.0.0.1 only. Safe to run again.

  1. Writes data/searxng/settings.yml from integrations/searxng/settings.yml with a random secret
     key (kept on later runs; the file is git-ignored).
  2. Creates the container (or recreates it with --recreate), published on 127.0.0.1 only:
       docker run -d --name searxng -p 127.0.0.1:8888:8080 -v <data/searxng>:/etc/searxng
                  --restart unless-stopped searxng/searxng
  3. Checks a test search answers.

  .venv\\Scripts\\python.exe scripts\\setup_searxng.py [--recreate]
"""

from __future__ import annotations

import argparse
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import load_settings          # noqa: E402

IMAGE = "searxng/searxng:latest"
TEMPLATE = Path(__file__).resolve().parents[1] / "integrations" / "searxng" / "settings.yml"


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise SystemExit(f"docker {' '.join(args[:2])} failed:\n{(r.stderr or r.stdout).strip()[-800:]}")
    return r


def write_settings(target: Path) -> str:
    """Keep an existing secret key; take everything else from the template."""
    key = None
    if target.exists():
        m = re.search(r'secret_key:\s*"([^"]+)"', target.read_text(encoding="utf-8"))
        key = m[1] if m and m[1] != "__SECRET_KEY__" else None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(TEMPLATE.read_text(encoding="utf-8").replace("__SECRET_KEY__", key or secrets.token_hex(32)),
                      encoding="utf-8")
    return "kept" if key else "new"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--recreate", action="store_true", help="remove and recreate the container")
    args = ap.parse_args()
    s = load_settings().search
    name, port = s.container, urlparse(s.url).port or 80
    conf_dir = s.config_path(load_settings().paths.root)

    if docker("info", check=False).returncode != 0:
        print("Docker isn't running. Start Docker Desktop and try again.")
        return 1
    print(f"Settings: {conf_dir / 'settings.yml'} (secret key {write_settings(conf_dir / 'settings.yml')})")

    state = docker("inspect", "-f", "{{.State.Running}}", name, check=False)
    if state.returncode == 0 and args.recreate:
        docker("rm", "-f", name)
        state = docker("inspect", name, check=False)
    if state.returncode != 0:
        docker("run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:8080",
               "-v", f"{conf_dir}:/etc/searxng", "--restart", "unless-stopped", IMAGE)
        print(f"Container {name!r} created, on 127.0.0.1:{port} only.")
    else:
        docker("restart", name)                      # pick up the settings file
        print(f"Container {name!r} restarted.")

    url = s.url.rstrip("/") + "/search"
    for _ in range(30):
        try:
            r = httpx.get(url, params={"q": "capital of australia", "format": "json"}, timeout=10, trust_env=False)
            if r.status_code == 200:
                results = r.json().get("results", [])
                print(f"Test search: {len(results)} results" + (f", first: {results[0]['title']}" if results else ""))
                return 0 if results else 1
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(2)
    print("SearXNG didn't answer. Look at: docker logs " + name)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
