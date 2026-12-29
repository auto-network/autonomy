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
    words = [shlex.split(b.replace("\\\n", " ")) for b in blocks if b.startswith("graph ask \"")]
    return SimpleNamespace(overview=next(m[1] for b in blocks if (m := re.search(r"<<'MD'\n(.*?)\nMD\n", b, re.S))), asks=words, ask=words[-1])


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
    assert a["ask"] == "Where would you like to go, and when?" and a["open"] and not a["options"] and not a["default"] and a["state"] == "ask"


def test_the_overview_of_the_primer_is_a_headline_and_three_plain_sentences():
    head, _, body = commands().overview.partition("\n\n")
    assert head.startswith("# ") and len(re.findall(r"[.!?](?:\s|$)", body)) == 3
    assert not re.search(r"\b(node|graph|org|session|dashboard|bead|commit|repository|terminal)\b", commands().overview, re.I)


def test_it_says_hello_waits_for_the_wish_and_asks_for_none():
    text = json.loads(PRIMER.read_text())["markdown"]
    assert "You are Auto" in text and "don't ask what you shall do first" in text and "import" not in text.lower()
    assert text.index("graph say \"I look") < text.index("their first wish") < text.index("graph ask \"Where") < text.index("graph overview set") < text.index("graph read fedda572") < text.index("Start no work they didn't ask for.")


def test_its_hello_is_taken_as_it_is():
    from tools.dashboard.plugins.summary import say
    text = json.loads(PRIMER.read_text())["markdown"]
    [words] = re.findall(r'^graph say "([^"]+)"$', text, re.M)
    assert say.problems(words, "") == []


def test_every_kind_a_card_asks_for_is_explained():
    text = json.loads(PRIMER.read_text())["markdown"]
    page = (PRIMER.parents[2] / "summary" / "page" / "first-cards.js").read_text()
    kinds = re.findall(r"id: '\w+', kind: '(\w+)'", page)
    assert len(kinds) == 8 and all(f'"Your first {k}: ' in text for k in kinds)
