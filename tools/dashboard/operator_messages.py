"""The operator-message catalog: every sentence the profile surfaces show
about a status or a failure, looked up by a typed code.

A producer never writes prose. It names a code and its parameters with
:func:`message`, which refuses an unknown code or a parameter set that does
not match the entry's placeholders, and the text comes only from
``static/operator-messages.json``. The same file is served to the browser,
so a script renders the same entry from the same ``{code, params}``.

Codes are string literals at every call site (``message("tunnel.up")``),
never assembled: tools/dashboard/tests/test_operator_messages.py reads the
sources to prove every code used has an entry and every entry is used.
"""

from __future__ import annotations

import json
import string
from functools import lru_cache
from pathlib import Path

CATALOG_PATH = Path(__file__).resolve().parent / "static" / "operator-messages.json"


class UnknownMessage(KeyError):
    """A code with no catalog entry, or parameters that do not fit it."""


@lru_cache(maxsize=1)
def catalog() -> dict[str, dict]:
    with CATALOG_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)["messages"]


def placeholders(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def message(code: str, **params: object) -> dict:
    """``{code, params}`` for one catalog entry, checked against it."""
    entry = catalog().get(code)
    if entry is None:
        raise UnknownMessage(code)
    expected = placeholders(entry["text"])
    if set(params) != expected:
        raise UnknownMessage(
            f"{code}: parameters {sorted(params)} do not match {sorted(expected)}")
    return {"code": code, "params": {key: str(value) for key, value in params.items()}}


def render(item: dict) -> str:
    return catalog()[item["code"]]["text"].format(**item["params"])


def render_all(items: list[dict]) -> str:
    return " ".join(render(item) for item in items)
