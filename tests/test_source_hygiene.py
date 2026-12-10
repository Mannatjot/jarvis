"""No invisible control characters in the source (an escaped \b once became a real backspace in a regex,
which silently changed what it matched)."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_control_characters_in_source():
    files = subprocess.run(["git", "ls-files", "*.py", "*.toml", "*.md", "*.json"], cwd=ROOT,
                           capture_output=True, text=True).stdout.split()
    files += [str(p.relative_to(ROOT)) for p in ROOT.glob("**/*.py")
              if ".venv" not in p.parts and "legacy_web" not in p.parts and ".runtime" not in p.parts]
    bad = []
    for f in sorted(set(files)):
        p = ROOT / f
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", line):
                bad.append(f"{f}:{i}")
    assert not bad, bad
