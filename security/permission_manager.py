"""Decides whether a validated tool call may run, asking the user when needed.

The rules are code, not prompt text:
  - FORBIDDEN never runs.
  - A tool marked llm=False refuses calls that came from the AI model.
  - CONFIRM asks through the Approver (spoken or typed yes).
  - MANUAL asks only through a visible GUI dialog; a spoken yes is not accepted.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal, Protocol

from config.permissions import Policy, Risk
from security.gui_confirm import ask_yes_no

Source = Literal["user", "llm"]
_ORDER = [Risk.SAFE, Risk.CONFIRM, Risk.MANUAL, Risk.FORBIDDEN]


def stricter(a: Risk, b: Risk | None) -> Risk:
    if b is None:
        return a
    return a if _ORDER.index(a) >= _ORDER.index(b) else b


class Approver(Protocol):
    async def confirm(self, question: str) -> bool:
        """Ask a yes/no question by voice or text."""

    async def confirm_gui(self, title: str, message: str) -> bool:
        """Ask through a visible dialog that needs a click."""


class GuiOnlyApprover:
    """Default approver: every question goes to a dialog."""

    def __init__(self, timeout_s: int = 60):
        self.timeout_s = timeout_s

    async def confirm(self, question: str) -> bool:
        return await self.confirm_gui("JARVIS", question)

    async def confirm_gui(self, title: str, message: str) -> bool:
        return await asyncio.to_thread(ask_yes_no, title, message, self.timeout_s)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    risk: Risk
    how: str          # "auto", "confirmed", "gui-approved", "declined", "gui-declined", "denied"
    message: str = ""  # explanation when not allowed


OFF_BY_USER = "You turned this off in the dashboard's Permissions."
NOT_FOR_AI = "You set this so only you can start it (dashboard, Permissions)."


class PermissionManager:
    def __init__(self, approver: Approver, rules: "TighterRules | None" = None):
        self.approver = approver
        self.rules = rules          # the user's own tighter rules; can only make things stricter

    async def authorize(self, tool: str, policy: Policy, source: Source, summary: str,
                        escalate_to: Risk | None = None, reason: str = "", note: str = "") -> Decision:
        """note: a short reason added to a spoken yes/no question (why it asks at all)."""
        mine = self.rules.level(tool) if self.rules else None
        risk = stricter(stricter(policy.risk, mine), escalate_to)
        if risk is Risk.FORBIDDEN:
            if escalate_to is not Risk.FORBIDDEN and mine is Risk.FORBIDDEN:
                return Decision(False, risk, "denied", OFF_BY_USER)
            return Decision(False, risk, "denied", f"Not allowed: {reason}" if reason else f"{tool} is not allowed.")
        if source == "llm" and not policy.llm:
            return Decision(False, risk, "denied",
                            f"{tool} can only be used when the user asks for it directly, not by the AI.")
        if source == "llm" and self.rules and self.rules.ai_off(tool):
            return Decision(False, risk, "denied", NOT_FOR_AI)
        if risk is Risk.SAFE:
            return Decision(True, risk, "auto")
        if risk is Risk.CONFIRM:
            ok = await self.approver.confirm(f"{summary}?" + (f" ({note})" if note else ""))
            return Decision(ok, risk, "confirmed" if ok else "declined", "" if ok else "You said no, so I didn't do it.")
        # MANUAL: a click on a visible dialog, nothing else
        text = f"JARVIS wants to:\n\n{summary}\n\n{reason}\n\nAllow this?".replace("\n\n\n", "\n\n")
        ok = await self.approver.confirm_gui("JARVIS needs your approval", text)
        return Decision(ok, risk, "gui-approved" if ok else "gui-declined",
                        "" if ok else "Not approved in the confirmation window, so nothing was done.")
