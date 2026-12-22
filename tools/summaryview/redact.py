"""Secret redaction for overview text and generation dataset rows.

The overview is written by an agent that may paste a token into it; the
dataset is kept in the organization's store and becomes a training corpus.
Both pass through :func:`redact` before they are stored. Patterns are
deliberately broad: a false positive costs a word, a false negative leaks a key.
"""
from __future__ import annotations

import re

PLACEHOLDER = "[redacted]"

_P = PLACEHOLDER
_RULES: list[tuple[re.Pattern[str], object]] = [
    (re.compile(r"sk-(?:ant|or|proj|live|test)?-?[A-Za-z0-9_\-]{16,}"), _P),   # Anthropic / OpenRouter / OpenAI / Stripe
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), _P),                       # GitHub tokens
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), _P),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), _P),                    # Slack
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), _P),                                 # AWS access key id
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"), _P),                          # Google API key
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), _P),  # JWT
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"), _P),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{20,}"), lambda m: m.group(1) + " " + _P),
    (re.compile(r"(?i)\b((?:api[_-]?key|secret|token|password|passwd|pwd)\s*[:=]\s*)(['\"]?)[^\s'\"<>]{8,}\2"),
     lambda m: m.group(1) + _P),
]


def redact(text: str) -> str:
    if not text:
        return text
    for pat, repl in _RULES:
        text = pat.sub(repl, text)  # type: ignore[arg-type]
    return text
