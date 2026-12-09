"""Checks a requested tool call before anything runs.

1. The arguments must parse and match the tool's schema exactly (no extra fields).
2. Content rules: anything that could delete files through the keyboard (typing a
   delete command, pressing Delete / Shift+Delete) is escalated to MANUAL, which
   needs a click on a visible dialog. This closes the gap where a file-level
   "no delete" rule is bypassed by keystrokes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from config.permissions import Risk

# Shell / Explorer commands that delete, wipe or format. Matched as whole words.
_DESTRUCTIVE_TEXT = re.compile(
    r"(?:^|[\s;&|(`])(?:del|erase|rd|rmdir|rm|ri|unlink|shred|diskpart|mkfs)(?=$|[\s/\\.*\"'-])"
    r"|\bformat(?:\.com)?\s+[a-z]:"
    r"|remove-item|clear-recyclebin|clear-content|cipher\s+/w|sdelete|shutil\.rmtree|os\.remove"
    r"|vssadmin\s+delete|wmic\b.*\bdelete\b|reg\s+delete|bcdedit",
    re.IGNORECASE,
)
# Delete key on its own or with modifiers ("delete", "shift delete", "ctrl+shift+del").
_DELETE_KEYS = re.compile(r"(?i)\b(del|delete)\b")


@dataclass(frozen=True)
class Verdict:
    ok: bool
    args: BaseModel | None = None
    error: str = ""                 # why it was rejected (sent back to the model)
    escalate_to: Risk | None = None  # stricter approval needed
    reason: str = ""                 # why it was escalated (shown to the user)


def looks_destructive(text: str) -> bool:
    return bool(_DESTRUCTIVE_TEXT.search(text))


def _summarise(e: ValidationError) -> str:
    parts = []
    for err in e.errors():
        where = ".".join(str(p) for p in err["loc"]) or "arguments"
        parts.append(f"{where}: {err['msg']}")
    return "; ".join(parts)


def validate(tool_name: str, params: type[BaseModel], raw_args: dict[str, Any] | None,
             parse_error: str | None = None) -> Verdict:
    if parse_error:
        return Verdict(False, error=f"The arguments for {tool_name} were not valid JSON ({parse_error}).")
    if raw_args is None:
        raw_args = {}
    if not isinstance(raw_args, dict):
        return Verdict(False, error=f"The arguments for {tool_name} must be an object.")
    try:
        args = params.model_validate(raw_args)
    except ValidationError as e:
        return Verdict(False, error=f"Invalid arguments for {tool_name}: {_summarise(e)}")

    if tool_name == "type_text" and looks_destructive(getattr(args, "text", "")):
        return Verdict(True, args, escalate_to=Risk.MANUAL,
                       reason="This text looks like a command that deletes files.")
    if tool_name == "press_keys" and _DELETE_KEYS.search(getattr(args, "keys", "")):
        return Verdict(True, args, escalate_to=Risk.MANUAL,
                       reason=f"Pressing “{args.keys}” can delete the selected files.")
    return Verdict(True, args)
