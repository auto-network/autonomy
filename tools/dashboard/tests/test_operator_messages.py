"""The operator-message catalog is closed in both directions.

Every code a source file passes to ``operator_messages.message`` has an
entry in static/operator-messages.json, every entry is used by some source,
and every call names its code as a literal, so the first two facts can be
read from the code at all. A sentence on a profile surface is then always a
reviewed catalog entry, never text a producer composed.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tools.dashboard import operator_messages

DASHBOARD = Path(operator_messages.__file__).resolve().parent


def _producer_files() -> list[Path]:
    return sorted(
        path for path in DASHBOARD.rglob("*.py")
        if "tests" not in path.parts and path.name != "operator_messages.py"
        and "operator_messages" in path.read_text(encoding="utf-8")
    )


def _literal_codes(node: ast.AST) -> list[str] | None:
    """The codes a ``message(...)`` first argument can take, or None when
    it is not built from literals alone (a literal, or a conditional
    choosing between literals)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        body, orelse = _literal_codes(node.body), _literal_codes(node.orelse)
        if body is not None and orelse is not None:
            return body + orelse
    return None


def _calls() -> list[tuple[str, int, list[str] | None]]:
    found = []
    for path in _producer_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            # The catalog's own function, bare or through its module. Another
            # object's ``.message(...)`` (a store of messages) is not it.
            if isinstance(func, ast.Attribute):
                named = func.attr if ast.unparse(func.value).endswith("operator_messages") else None
            else:
                named = func.id if isinstance(func, ast.Name) else None
            if named != "message":
                continue
            found.append((str(path.relative_to(DASHBOARD)), node.lineno,
                          _literal_codes(node.args[0])))
    return found


#: A catalog code written in a script. Scripts name codes as quoted
#: literals in tables (ceremony/step-report.js) and never assemble them.
_SCRIPT_CODE = re.compile(r"""['"]((?:step|consequence|reason|cause)\.[a-z0-9_.-]+)['"]""")


def _script_codes() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in sorted((DASHBOARD / "static" / "js").rglob("*")):
        if path.suffix not in (".js", ".mjs") or "tests" in path.parts or "vendor" in path.parts:
            continue
        for code in _SCRIPT_CODE.findall(path.read_text(encoding="utf-8")):
            found.setdefault(code, []).append(str(path.relative_to(DASHBOARD)))
    return found


def test_the_catalog_finds_its_producers():
    assert len(_calls()) >= 40, "the source scan stopped seeing message() calls"
    assert len(_script_codes()) >= 50, "the script scan stopped seeing catalog codes"


def test_every_code_is_a_literal():
    dynamic = [f"{path}:{line}" for path, line, codes in _calls() if codes is None]
    assert not dynamic, f"message() codes must be literals: {dynamic}"


def test_every_code_used_has_an_entry():
    entries = operator_messages.catalog()
    missing = sorted({f"{code} ({path}:{line})"
                      for path, line, codes in _calls() if codes
                      for code in codes if code not in entries})
    missing += sorted(f"{code} ({paths[0]})" for code, paths in _script_codes().items()
                      if code not in entries)
    assert not missing, f"codes with no catalog entry: {missing}"


def test_every_entry_is_used():
    used = {code for _, _, codes in _calls() if codes for code in codes}
    used |= set(_script_codes())
    unused = sorted(set(operator_messages.catalog()) - used)
    assert not unused, f"catalog entries no source produces: {unused}"


def test_every_entry_is_well_formed():
    for code, entry in operator_messages.catalog().items():
        assert set(entry) == {"text"}, code
        assert entry["text"].strip() == entry["text"] and entry["text"], code
        operator_messages.placeholders(entry["text"])  # raises on a bad template


def test_message_refuses_an_unknown_code_or_a_wrong_parameter_set():
    with pytest.raises(operator_messages.UnknownMessage):
        operator_messages.message("no.such.code")
    with pytest.raises(operator_messages.UnknownMessage):
        operator_messages.message("ttl.remaining")
    with pytest.raises(operator_messages.UnknownMessage):
        operator_messages.message("ttl.low", hours=3)
    item = operator_messages.message("ttl.remaining", hours=3)
    assert operator_messages.render(item) == (
        "About 3 hour(s) left; it renews while you are signed in.")

