"""Every switch the code asks for, with what holds where nobody has set it.

A switch that stands on our own computers only is invisible to us: what a
running session said was found by no search on any new computer, because
``ingest.tail_appender`` had been switched on here by hand and the code took
no row for "off" (2026-12-24). Whoever adds a switch, or changes what it is
without a row, says here what a new person gets."""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

#: name -> (without a row, why)
FLAGS = {
    "ingest.eager_sources": (True, "a session is found from its start"),
    "ingest.tail_appender": (True, "what a running session says is found at once"),
    "voice.client_enabled": (False, "voice needs programs of its own that a new computer doesn't have"),
    "voice.pipe_enabled": (False, "as voice.client_enabled"),
    "voice.voiceover_enabled": (False, "as voice.client_enabled"),
    "voice.reset_suppression": (False, "as voice.client_enabled"),
    "voice.responsive_collapse_enabled": (False, "as voice.client_enabled"),
    "voice.audio_capture": (False, "keeps recordings of a person's voice: only when they switch it on"),
    "layout.css_app_height": (False, "a trial for the installed iPhone app"),
    "layout.follow_keyboard": (False, "a trial for the installed iPhone app"),
    "layout.recorder_enabled": (False, "records how a page was laid out, for us, when we look for a fault"),
    "front_page.words_above": (False, "a trial of where the front page's words stand"),
    "front_page.own_microphone": (False, "a trial: the front page has its own microphone, and never shows the capsule"),
    "front_page.words_wide": (False, "a trial of a wider text box"),
    "front_page.page_on_card": (False, "a trial: a page stands on its card and changes while they talk about it"),
    "disclosure.publish_gate": (False, "asks the operator of this project before a push"),
    "onboarding.new_order": (True, "the set-up asks for the password at the address where it will be used"),
    "onboarding.auto": (False, "Auto speaks on the set-up's name page and its look and voice are chosen there"),
}


def _asked_in_python() -> dict[str, set[bool]]:
    """name -> its defaults, over every call of ``feature_flags.is_enabled``."""
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for base in ("tools", "agents")
             for path in (REPO / base).rglob("*.py")
             if not {"tests", "static", "node_modules"} & set(path.parts) and path.name != "feature_flags.py"}
    out: dict[str, set[bool]] = {}

    def add(path, call, value):
        name = value.value if isinstance(value, ast.Constant) else None
        if isinstance(value, ast.Name):
            name = next((node.value.value for node in trees[path].body if isinstance(node, ast.Assign)
                         and isinstance(node.value, ast.Constant)
                         and any(isinstance(t, ast.Name) and t.id == value.id for t in node.targets)), None)
        given = next((k.value for k in call.keywords if k.arg == "default"), ast.Constant(False))
        where = f"{path.relative_to(REPO)}:{call.lineno}"
        assert isinstance(name, str) and isinstance(given, ast.Constant), f"{where}: which switch, and what without a row?"
        out.setdefault(name, set()).add(given.value)
    for path, tree in trees.items():
        called = {name.asname or name.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                  for name in node.names if name.name == "feature_flags"}
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(function):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "is_enabled" and isinstance(call.func.value, ast.Name)
                        and call.func.value.id in called):
                    continue
                first = call.args[0]
                if isinstance(first, ast.Name) and first.id in {a.arg for a in function.args.args}:
                    # It passes a name on: whoever calls it says which.
                    for other in ast.walk(tree):
                        if isinstance(other, ast.Call) and isinstance(other.func, ast.Name) and other.func.id == function.name:
                            add(path, other, other.args[0])
                else:
                    add(path, call, first)
    return out


def _asked_in_the_page() -> set[str]:
    """Every name asked for in a script or a page, the plugins' too."""
    out = set()
    for path in (REPO / "tools").rglob("*"):
        if path.suffix not in (".js", ".mjs", ".html") or {"tests", "vendor", "node_modules"} & set(path.parts) \
                or path.name.endswith((".test.js", ".min.js")):
            continue
        text = re.sub(r"(?m)^\s*(//|\*).*$", "", path.read_text(encoding="utf-8", errors="replace"))
        # Whoever takes hold of the switches names at least one, whatever it
        # calls the thing it asks.
        if not re.search(r"store\(\s*['\"]flags['\"]\s*\)|\bAutonomy\.flags\b", text) \
                or path.name == "feature-flags.js":
            continue
        kept = dict(re.findall(r"\b([A-Z][A-Z_]*)\s*=\s*['\"]([a-z_]+\.[a-z_]+)['\"]", text))
        asked = {name[1:-1] if name[0] in "'\"" else kept.get(name)
                 for name in re.findall(r"\.get\(\s*(['\"][a-z_]+\.[a-z_]+['\"]|[A-Z][A-Z_]*)\s*\)", text)}
        assert asked and None not in asked, f"{path.relative_to(REPO)}: which switches does it ask for?"
        out |= asked
    return out


def test_every_switch_says_what_a_new_computer_gets():
    asked = _asked_in_python()
    assert {name: {default} for name, (default, _) in FLAGS.items() if name in asked} == asked
    # The page takes no row for "off" everywhere (feature-flags.js).
    page = _asked_in_the_page()
    assert {name for name in page if FLAGS.get(name, (None,))[0] is not False} == set()
    assert set(FLAGS) == set(asked) | page
