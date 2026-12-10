"""Keeps passwords, codes, keys and card numbers out of JARVIS's memory.

- secret_reason(text): why a memory must not be kept, or "" if it's fine. Used before saving.
- redact(text): the same text with such values replaced by [hidden]. Used for the conversation log.

It errs on the safe side: "remember my wifi password is in the drawer" is refused too.
"""

from __future__ import annotations

import re

_WORDS = (r"pass(?:word|code|phrase|wd)?|pwd|pin(?: code| number)?|otp|one[- ]time (?:code|password)|"
          r"verification code|security code|2fa code|auth(?:entication)? code|cvv|cvc|api[ _-]?key|"
          r"secret(?: key)?|access token|auth token|bearer token|token|private key|recovery (?:code|phrase|key)|"
          r"seed phrase|mnemonic|login details|credentials?|upi pin|atm pin|card number|account number|"
          r"routing number|ifsc|aadhaar|aadhar|pan number|ssn|social security")
_SECRET_WORD = re.compile(rf"\b(?:{_WORDS})\b", re.I)

# values that look like secrets even without a keyword
_VALUE_PATTERNS = [
    re.compile(r"\b(?:\d[ -]?){12,19}\b"),                                  # card, account or Aadhaar numbers
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|xox[abp]|AKIA|AIza|ya29)[-_.A-Za-z0-9]{12,}\b"),   # API key prefixes
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"),          # JWTs
    re.compile(r"\b(?=[A-Za-z0-9+/_-]*\d)(?=[A-Za-z0-9+/_-]*[A-Za-z])[A-Za-z0-9+/_-]{32,}\b"), # long random strings
]
# "password is hunter2", "PIN: 4821", "otp 123456": the value after the keyword. Only when it's given as a
# value (is / : / =) or looks like one (has a digit), so "nothing secret here" stays as it is.
_KEYWORD_VALUE = re.compile(rf"(\b(?:{_WORDS})\b\s*(?:(?:is|was|=|:|-)\s*(?=\S)|(?=\S*\d)))(\S+)", re.I)


def secret_reason(text: str) -> str:
    if _SECRET_WORD.search(text):
        return "I don't keep passwords, PINs, codes, keys or account numbers in memory, even what they relate to."
    if any(p.search(text) for p in _VALUE_PATTERNS):
        return "That looks like a number or key that should stay private, so I won't keep it in memory."
    return ""


def redact(text: str) -> str:
    out = _KEYWORD_VALUE.sub(lambda m: m[1] + "[hidden]", text)
    for p in _VALUE_PATTERNS:
        out = p.sub("[hidden]", out)
    return out
