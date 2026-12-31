"""What a message from outside seems to be about, by words alone.

No model reads it, and nothing it says is followed. The words are not here:
they stand in the setting ``dashboard.mail-watch.words`` in the person's own
store, because whoever reads them can write around them. Without them nothing
can be told apart, so a check without a list is a failed check and never one
that calls everything "unsorted".
"""
from __future__ import annotations

import functools
import html
import re
import time
import unicodedata

from tools.graph.schemas.mail_watch import WORDS_KEY, WORDS_SET_ID, MailWatchWordsV1, bounded

MOST = 20_000
_TAGS = re.compile(r"<(?:style|script)\b[^<>]*>[^<]*|<[^<>]{0,2000}>", re.I)
#: An address says nothing about the message.
_ADDRESSES = re.compile(r"[^\s@<>]{1,64}@[^\s@<>]+")

Rules = tuple[tuple[str, re.Pattern], ...]


class NoWords(Exception):
    """The list is missing, empty or refused."""


#: A pattern is tried on texts of these lengths before it is used, the short ones
#: first, so that a bad one shows while it still costs little. It may take so
#: long for each character; a message has ten times as many as the longest.
TRIED_ON, TRIED_S = (60, 120, 240, 480, 960, 2000), 0.00001


def _slow(rule: re.Pattern) -> bool:
    """Whether a text made of the pattern's own words, one repeated with or
    without a space, holds it up: what a hostile sender would send."""
    def took(text: str) -> float:
        began = time.perf_counter()
        rule.search(text)
        return time.perf_counter() - began
    texts = [(word + end) * (TRIED_ON[-1] // len(word + end) + 1) for word in bounded(rule.pattern) for end in ("", " ")]
    return any(all(took(text[:n]) > max(n * TRIED_S, 0.002) for _again in range(3))       # three times: the computer may be busy
               for n in TRIED_ON for text in texts)


@functools.lru_cache(maxsize=4)
def _compiled(rules: tuple[tuple[str, str], ...]) -> Rules:
    out = tuple((kind, re.compile(pattern, re.S)) for kind, pattern in rules)
    if any(_slow(rule) for _kind, rule in out):
        raise NoWords("a pattern is too slow")
    return out


def rules_of(payload: dict | None) -> Rules:
    """The rules of a stored row. It is checked here again: a row can come from
    another computer, whose program is older or changed."""
    try:
        MailWatchWordsV1.validate(payload or {})
        return _compiled(tuple((r["kind"], r["pattern"]) for r in payload["rules"]))
    except NoWords:
        raise
    except Exception as exc:  # noqa: BLE001 -- whatever is wrong with it, it is no list
        raise NoWords(type(exc).__name__) from None


def rules() -> Rules:
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(WORDS_SET_ID, WORDS_KEY, org="personal", peers=[])
    return rules_of((row or {}).get("payload"))


def plain(text: str) -> str:
    """Lower case, without markup, addresses and characters nobody sees."""
    text = _ADDRESSES.sub(" ", html.unescape(_TAGS.sub(" ", text)))
    text = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    return " ".join(text.lower().split())[:MOST]    # one character can become eighteen


def kind_of(subject: str, text: str | None, rules: Rules) -> str:
    """The first rule that matches. *text* None: the message has no part that is text."""
    words = plain(f"{subject[:1000]}\n{text or ''}")
    for kind, rule in rules:
        if rule.search(words):
            return kind
    return "unsorted" if (text or "").strip() else "no-text"
