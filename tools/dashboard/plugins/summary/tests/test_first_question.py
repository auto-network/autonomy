"""What the first session on a new computer is told to put on the front page works as it stands there: nobody corrects it (getting_started)."""
import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import argparse

from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints import cli
from tools.dashboard.plugins.summary.tests.test_say import A, p  # noqa: F401  (the page over in-memory stores)

PRIMER = Path(__file__).parents[2] / "getting_started" / "settings" / "primer_getting_started.json"


def commands():
    blocks = re.findall(r"```bash\n(.*?)```", json.loads(PRIMER.read_text())["markdown"], re.S)
    return SimpleNamespace(overview=re.search(r"<<'MD'\n(.*?)\nMD\n", blocks[0], re.S)[1], ask=shlex.split(blocks[1].replace("\\\n", " ")))


def test_the_question_of_the_primer_passes_and_stands_there_at_once(p, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "_api", lambda: lambda how, path, body=None: p.post(path.partition("/api/summary/")[2], body).json())
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers())
    words = commands().ask
    assert words[0] == "graph"
    args = parser.parse_args(words[1:])
    args.func(args)
    p.svc.reviewer = None                       # a new computer has no key for one: the fixed checks alone decide
    p.svc.tick(A)
    [a] = [a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"]]
    assert a["ask"] == "What could use a hand first?" and [o["id"] for o in a["options"]] == ["work", "home", "show"] and a["default"] == "show" and a["state"] == "ask"


def test_the_overview_of_the_primer_is_a_headline_and_three_plain_sentences():
    head, _, body = commands().overview.partition("\n\n")
    assert head.startswith("# ") and len(re.findall(r"[.!?](?:\s|$)", body)) == 3
    assert not re.search(r"\b(node|graph|org|session|dashboard|bead|commit|repository|terminal)\b", commands().overview, re.I)


def test_both_come_before_everything_else():
    text = json.loads(PRIMER.read_text())["markdown"]
    assert "Without an answer nothing happens: you wait." in text
    assert text.index("graph overview set") < text.index("graph ask \"What") < text.index("graph read fedda572") < text.index("Do not start work on your own")
