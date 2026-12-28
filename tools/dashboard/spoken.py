"""What is read aloud to the person holds no web address, path, session name or id: a voice spells them out.

``graph ask reply`` and ``graph document say`` refuse such a text (:func:`refusal`); what is stored already, or arrives some
other way, is read without those parts (:func:`speakable`)."""
from __future__ import annotations

import re

#: Product names that look like an address and are said as words.
NAMES = {"auto.network", "claude.ai", "node.js"}

_KINDS = (
    ("a web address", re.compile(
        r"\b(?:https?|graph|file|wss?|ssh)://\S+|\bwww\.\S+|\blocalhost\b(?::\d+)?(?:/\S*)?|\b(?:\d{1,3}\.){3}\d{1,3}:\d+(?:/\S*)?"
        r"|(?<![\w.-])(?:[\w.+-]+@)?(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|app|ai|network|edu|gov)\b(?![\w-])(?:[/:?#]\S*)?", re.I)),
    ("a session name", re.compile(r"\b(?:auto|host)-\d{4}-\d{6}(?:-\d+)?(?:@[\w-]+)?")),
    ("an id", re.compile(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
        r"|\bauto-(?=[a-z]*\d)[a-z0-9]{4,6}\b(?:\.\d+)?"
        r"|\b(?=[a-f]*\d)(?=\d*[a-f])[0-9a-f]{7,40}\b")),
    ("a path", re.compile(
        r"(?<![\w.~/-])(?:~|\.{1,2})?/(?=[\w.])[\w.@:%?=&#/-]*"
        r"|\b(?:tools|data|agents|static|workspace|opt|home|api)/[\w./-]+"
        r"|(?<![\w.-])(?:[\w.-]+/)*[\w-]+\.(?:py|js|cjs|md|json|html|css|sh|ya?ml|toml|txt|png|jpg|svg|db|log)\b")),
)
_END = ".,;:!?)]\u201d\"'"


def _found(match: re.Match) -> str:
    """The match without the punctuation that ends the sentence around it; '' for a product name."""
    hit = match.group(0).rstrip(_END)
    return "" if hit.lower() in NAMES else hit


def unsayable(text: str) -> str:
    """What in *text* a voice can't say, such as ``a web address``; '' when nothing."""
    return next((what for what, pattern in _KINDS if any(_found(m) for m in pattern.finditer(text or ""))), "")


def refusal(text: str) -> str:
    """The one sentence a command says instead of taking *text*; '' when it may be taken."""
    what = unsayable(text)
    return (f"Not sent: it contains {what}, which the voice would read aloud, so say it in words; "
            "a design goes with --design ID, anything else behind --link on a graph ask card or on their page.") if what else ""


def speakable(text: str) -> str:
    """*text* without what a voice can't say."""
    out = text or ""
    for _what, pattern in _KINDS:
        out = pattern.sub(lambda m: m.group(0)[len(_found(m)):] if _found(m) else m.group(0), out)
    if out == (text or ""):
        return out
    out = re.sub(r"\(\s*\)|\[\s*\]|\u201c\s*\u201d|\"\s*\"", "", out)
    return re.sub(r"\s+([.,;:!?])", r"\1", " ".join(out.split())).strip(" :,;")
