"""What a first session's section is called: "Getting started" until the person has said something there, then by what it is about."""
import re
from pathlib import Path

import pytest

from tools.dashboard.plugins.summary import asks, messages, quiet, runtime
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env

FIRST = {**GOOD, "id": "first", "section": "Getting started", "ask": "What could use a hand first?", "why": "I begin with that."}
FIRST.pop("detail", None), FIRST.pop("peek", None)


@pytest.fixture
def page(monkeypatch):
    e, titles, heads = Env(), {}, {}
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_MESSAGES", messages.MessageService(
        runtime.MemorySetStore("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"), deliver=lambda *x: True, clock=e.svc.clock))
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {"_title": heads[s]} if s in heads else {})
    real = runtime._own_names
    monkeypatch.setattr(runtime, "_own_names", lambda org, topics, rows, _t: real(org, topics, rows, titles))

    def asked(session, **more):
        e.svc.submit("autonomy", session, f"{session}@alpha", session, {**FIRST, **more}, subject=f"{session}@tag")
        e.svc.tick("autonomy")

    def answered(session, text="", ask="first"):
        option = "own-words" if text else GOOD["options"][0]["id"]
        assert e.svc.answer("autonomy", f"{session}@tag:{ask}", option, text or GOOD["options"][0]["label"], by="p")["status"] != "missing"

    def names():
        return [t["label"] for t in sorted(runtime.build_state()["orgs"][0]["topics"], key=lambda t: t["id"])]
    page.asked, page.answered, page.names, page.titles, page.heads = asked, answered, names, titles, heads
    return page


def test_until_they_say_something_it_is_getting_started(page):
    page.titles["auto-0101-000001@alpha"] = "Lending rules"
    page.asked("auto-0101-000001")
    assert page.names() == ["Getting started"]
    page.answered("auto-0101-000001")
    assert page.names() == ["Lending rules"]


def test_what_its_later_questions_name_comes_first_also_unanswered(page):
    page.titles["auto-0101-000001@alpha"] = "A page about lending"
    page.asked("auto-0101-000001")
    page.asked("auto-0101-000001", id="second", section="Late tools", ask="How late may a tool be?")
    assert page.names() == ["Late tools"]


@pytest.mark.parametrize("title, head, says", [
    ("Late fees: first draft", "Your rules are ready", "Late fees"), ("", "Your rules are ready", "Your rules are ready"),
    ("Getting Started", "Ready to help you begin", "A page with our lending"), ("auto-0101-000001", "", "A page with our lending")])
def test_its_own_title_then_its_overviews_then_their_words(page, title, head, says):
    page.titles["auto-0101-000001@alpha"], page.heads["auto-0101-000001"] = title, head
    page.asked("auto-0101-000001")
    page.answered("auto-0101-000001", "A page with our lending\nrules, four weeks at most")
    assert page.names() == [says]


def test_a_tapped_answer_is_no_name(page):
    page.asked("auto-0101-000001")
    page.answered("auto-0101-000001")
    assert page.names() == ["Getting started"]
    page.heads["auto-0101-000001"] = "A page that splits a bill"
    assert page.names() == ["A page that splits a"]


def test_words_written_to_it_count_as_well(page):
    page.asked("auto-0101-000001")
    sent = runtime.message_service().send("autonomy", to="auto-0101-000001@alpha", text="Plan the spring sale", by="p", machine_tag="tag",
                                   place={"kind": "section", "ref": "auto-0101-000001-alpha", "about": ""})
    assert sent["status"] != "rejected" and page.names() == ["Plan the spring sale"]


def test_no_two_stand_under_one_name_and_nothing_moves(page):
    for i in (1, 2, 3):
        page.asked(f"auto-0101-00000{i}")
    ids = {t["id"] for t in runtime.build_state()["orgs"][0]["topics"]}
    assert page.names() == ["Getting started", "Getting started 2", "Getting started 3"]
    for i in (1, 2):
        page.titles[f"auto-0101-00000{i}@alpha"] = "Lending rules for the whole library"
        page.answered(f"auto-0101-00000{i}")
    assert page.names() == ["Lending rules for the", "Lending rules for the 2", "Getting started"]
    assert {t["id"] for t in runtime.build_state()["orgs"][0]["topics"]} == ids


def test_another_sections_name_is_not_taken_and_stays(page):
    page.asked("auto-0101-000009", section="Late tools")
    page.asked("auto-0101-000001")
    page.titles["auto-0101-000001@alpha"] = "Late tools"
    page.answered("auto-0101-000001")
    assert page.names() == ["Late tools 2", "Late tools"]


def test_the_names_are_those_the_first_sessions_text_gives():
    text = (Path(runtime.__file__).parents[1] / "getting_started/settings/primer_getting_started.json").read_text()
    given = re.findall(r"MD'\\n# ([^\\]+)\\n", text) + re.findall(r'--section \\"([^"\\]+)\\"', text)
    example = "Your trip"                    # how a question about their wish is named: by what it is about
    assert example in given
    given.remove(example)
    assert len(given) == 2 and {asks.slug(x, 48) for x in given} == set(quiet.FIRST_NAMES)
