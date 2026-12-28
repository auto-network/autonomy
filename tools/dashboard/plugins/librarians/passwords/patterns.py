"""What a secret looks like, as far as it has a form."""
from __future__ import annotations

import collections
import math
import re
from typing import Iterator, NamedTuple


class Hit(NamedTuple):
    kind: str
    value: str
    start: int


FORMS = [(kind, re.compile(p)) for kind, p in (
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[A-Za-z0-9+/=\s\\]{40,}(?:-----END [A-Z ]*PRIVATE KEY-----)?"),
    ("provider key", r"\b(?:sk-(?:ant|or|proj|live|test)-?[\w-]{16,}|sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}"
                     r"|AIza[\w-]{30,}|[srp]k_(?:live|test)_\w{16,}|glpat-[\w-]{20}|npm_\w{30,}|hf_\w{30,}|xai-\w{20,})"),
    ("signed token", r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"),
    ("login in an address", r"\b[a-z][a-z0-9+]{2,20}://[^\s/:@'\"<>]{1,60}:([^\s/@'\"<>$]{4,})@"),
    ("login in a command", r"\bcurl\b[^\n]{0,200}?\s(?:-u|--user)[ =]['\"]?[^\s:'\"$]+:([^\s'\"$]{4,})"),
    ("login in a command", r"\b(?:sshpass|docker login|podman login)\b[^\n]{0,120}?\s(?:-p|--password)[ =]?['\"]?([^\s'\"$]{4,})"),
    ("login in a command", r"\bmysql\w*\b[^\n]{0,120}?\s-p([^\s'\"$]{4,})"),
    ("login in a command", r"\bhtpasswd\s+-\w*b\w*\s+\S+\s+\S+\s+['\"]?([^\s'\"$]{4,})"),
    ("login in a command", r"\.login\(\s*['\"][^'\"\n]{1,80}['\"]\s*,\s*['\"]([^'\"\n]{4,})['\"]"),
    ("bearer token", r"(?i)\bbearer\s+([\w.~+/-]{20,}=*)"),
    ("named value", r"(?i)(?:api[_-]?key|secret|(?<!max_)token(?!i[sz])|passw(?:or)?d|passwd|pwd|psk|passphrase|passcode)"
                    r"(?![\w-]{0,30}(?:name|_id|_ids|url|path|file|factor)\b)[\w-]{0,30}['\"\\]{0,3}[ \t]{0,3}[:=][ \t]{0,3}['\"\\]{0,3}"
                    r"([^\s'\"\\<>,;(){}\[\]$`|&]{8,})"),
    ("said in words", r"(?i)\b(?:password|passphrase|passcode|pin|login code|recovery (?:phrase|code)|secret|api key|token)\b"
                      r"(?: for [\w .-]{1,30}| to [\w .-]{1,30})?(?: is| was|:| =)[ \t]+[`'\"\u201c]?([^\s`'\"\u201d]{4,})"),
)]
FIRM = frozenset({"private key", "provider key", "signed token", "login in an address"})
#: Never a secret, whatever stands beside it.
PLAIN = re.compile(r"(?i)^[\W_]*$|example|placeholder|redacted|your[_-]|xxx|\*\*\*|\.\.\.|changeme|dummy|fake|invented|not-?a-|test-?(?:token|key)|[${]|^%|%[sd(]"
                   r"|^(?:none|null|true|false|undefined|str|string)\b|\b(?:self|os|this|secrets)\.|credential:|^/|/run/|https?:|graph://|^[\w.]+\($")
#: A single word: a name in code, but in a sentence it can be a password.
WORD_ALONE = re.compile(r"^(?:[a-z_]+|[A-Z_]+)$")
#: Names that only look like one: commits, uuids, sessions.
NAMES = re.compile(r"^(?:[0-9a-f]{7,12}|[0-9a-f]{40}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){0,3}[0-9a-f]{3,12}|(?:auto|host)-\d{4}-\d{6}[\w@-]*|sha256:\w+)$")
CODE = re.compile(r"^!?[A-Za-z_][\w]*(?:\??\.[A-Za-z_]\w*)+[?;,:(\[]*$|\w\[[^\]]*\]|=>|&&|\|\||::")


def find(text: str) -> Iterator[Hit]:
    for kind, form in FORMS:
        for m in form.finditer(text):
            group = m.lastindex or 0
            yield Hit(kind, m.group(group), m.start(group))


def mixed(text: str) -> float:
    counts = collections.Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def usable(value: str, *, spoken: bool = False) -> bool:
    """Whether it can be a secret at all; *spoken*: it stands in what somebody said."""
    return len(value) >= 4 and (spoken or not WORD_ALONE.match(value)) and not PLAIN.search(value) and not NAMES.match(value) and not CODE.search(value)


def unmistakable(value: str) -> bool:
    """Whether it can't be ordinary text by chance: at least 12 characters with
    letters and digits, well mixed, or 40 of any kind. Only such a value is
    looked for beyond the places where it was found."""
    return len(value) >= 40 or len(value) >= 12 and mixed(value) >= 3.0 and bool(re.search(r"\d", value)) and bool(re.search(r"[^\W\d_]", value))


def plausible(hit: Hit) -> bool:
    if hit.kind == "private key":
        return mixed(hit.value) > 4.0                   # not a row of the same letters
    if hit.kind == "signed token":                      # its dots look like code
        return not PLAIN.search(hit.value)
    if not usable(hit.value) or hit.kind == "named value" and re.fullmatch(r"[a-z_.-]+/[\w./+-]+", hit.value):
        return False
    if hit.kind in FIRM or hit.kind.startswith("login"):
        return True
    if hit.kind == "said in words":
        return bool(re.search(r"\d", hit.value)) and mixed(hit.value) > 2.2
    return mixed(hit.value) >= 2.8 and bool(re.search(r"\d", hit.value))


def masked(text: str) -> str:
    """The text with stars for whatever has the form of a secret."""
    out, at = [], 0
    for start, end in sorted((h.start, h.start + len(h.value)) for h in find(text) if usable(h.value) or h.kind in FIRM):
        if end > at:                                    # two forms can lie in one another
            out += [text[at:start], "****"] if start >= at else []
            at = end
    return "".join(out) + text[at:]
