"""Scrub obvious secrets / personal data from tool output before a model sees it.

This matters most for the large external model: anything in a log line is
otherwise shipped to a third party. Patterns are conservative on purpose.
"""
import re

_PATTERNS = [
    (re.compile(r"(?i)\b(authorization|bearer)\s*[:=]?\s*[A-Za-z0-9\-_\.=]{12,}"), r"\1 <redacted>"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\b(\s*[:=]\s*)(\"?)[^\s\",}]+"), r"\1\2\3<redacted>"),
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}\b"), "<redacted-key>"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "<redacted-jwt>"),
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "<email>"),
    (re.compile(r"\b(?:\d[ -]?){13,16}\b"), "<card?>"),
]


def redact(text: str) -> str:
    for pat, repl in _PATTERNS:
        text = pat.sub(repl, text)
    return text
