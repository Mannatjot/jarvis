"""Change one setting in config/local_settings.toml, keeping everything else (and the comments) as it is.

Used for choices made from the tray menu (wake word on/off, microphone). Only simple values:
strings, numbers, true/false. None removes the key.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from config.settings import LOCAL_FILE

_SECTION = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")


def _value(v: str | int | float | bool) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return json.dumps(str(v), ensure_ascii=False)        # a valid TOML basic string


def set_local(section: str, key: str, value: str | int | float | bool | None, path: Path = LOCAL_FILE) -> None:
    path = Path(path)
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    key_line = re.compile(rf"^\s*{re.escape(key)}\s*=")
    start = end = None
    for i, line in enumerate(lines):
        m = _SECTION.match(line)
        if m:
            if start is not None:
                end = i
                break
            if m[1].strip() == section:
                start = i
    if start is not None and end is None:
        end = len(lines)

    new = None if value is None else f"{key} = {_value(value)}"
    if start is None:
        if new is None:
            return
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ([""] if lines else []) + [f"[{section}]", new]
    else:
        hit = next((i for i in range(start + 1, end) if key_line.match(lines[i])), None)
        if hit is not None:
            if new is None:
                del lines[hit]
            else:
                lines[hit] = new
        elif new is not None:
            last = end
            while last - 1 > start and not lines[last - 1].strip():
                last -= 1
            lines.insert(last, new)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
