"""A page on a card, whose words change while they talk about it: words by their places, and nothing else (page_words.py)."""
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import feature_flags
from tools.dashboard.plugins.summary import page_words as pw
from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints import api, cli
from tools.dashboard.plugins.summary.entrypoints.schemas import PAGE_BACK_SET_ID, PAGE_SET_ID
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, OPEN
from tools.dashboard.plugins.summary.tests.test_say import A, p  # noqa: F401  (the page over in-memory stores)
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (the signed-organization fixture)

KEY, DESIGN = "s1@tag:q1", "11111111-2222-3333-4444-555555555555"
STATES = {"states": {"Today": {"title": "Borrow a drill", "line": "Free for members.", "needs": [], "quiet": ["Opening hours"]},
                     "Draft": {"title": "A drill for the weekend", "line": "Bring it back on Monday.", "needs": ["A member card"], "quiet": ["Hours", "Rules"]}}}


@pytest.fixture
def card(p, monkeypatch):  # noqa: F811
    p.submit({**OPEN, "id": "q1"})
    p.svc.tick(A)
    p.fixture, p.revision = STATES, "rev-1"

    def find(org_, named, state):
        if named != DESIGN:
            raise pw.Refused("There is no such design in this organization.")
        name, words = pw.state_of(json.dumps(p.fixture), state)
        return {"design": DESIGN, "machine": "alpha", "revision": p.revision, "title": "Last screen", "state": name, "places": pw.places(words)}
    p.pages = pw.PageWords(runtime.MemorySetStore("AskPageV1"), runtime.MemorySetStore("AskPageBackV1"), card=lambda o, k: p.svc.card(o, k), find=find)
    monkeypatch.setattr(runtime, "_PAGES", p.pages)
    monkeypatch.setattr(feature_flags, "is_enabled", lambda name, **kw: name == "front_page.page_on_card")
    p.hand = lambda **kw: p.post("ask/q1/page", {"design": DESIGN, **kw})
    p.words = lambda **kw: p.post("ask/q1/page", {"words": {k.replace("_", "."): v for k, v in kw.items()}})
    p.now_words = lambda: pw.words(p.pages.store.get(A, KEY), p.pages.backs.get(A, KEY))
    return p


def test_handed_over_changed_and_put_back(card):
    r = card.hand(state="Draft")
    assert r.status_code == 200 and r.json()["words"]["needs.0"] == "A member card" and r.json()["state"] == "Draft"
    assert card.words(title="A drill until Monday").json() == {"status": "changed", "n": 1, "words": {**r.json()["words"], "title": "A drill until Monday"}}
    assert card.words(title="Until Monday", line="Then it goes on.").json()["n"] == 2
    row = card.pages.store.get(A, KEY)
    assert row["begin"]["title"] == "A drill for the weekend"                                            # Before is how it began
    assert row["changes"][1]["words"] == {"title": ["A drill until Monday", "Until Monday"], "line": ["Bring it back on Monday.", "Then it goes on."]}
    assert card.pages.undo(A, KEY, 2)["page"]["words"]["title"] == "A drill until Monday"                        # one change, with all its places
    assert card.pages.undo(A, KEY, 2)["status"] == "put back"                                            # twice is once
    assert card.now_words()["line"] == "Bring it back on Monday."
    assert card.get("ask/q1/page").json()["put_back"] == [2]
    assert card.words(title="Out until Monday").json()["n"] == 3
    assert card.pages.store.get(A, KEY)["changes"][-1]["words"]["title"][0] == "A drill until Monday"    # from what stood there
    assert card.pages.undo(A, KEY, 3)["page"]["words"]["title"] == "A drill until Monday"
    assert card.pages.undo(A, KEY, 1)["page"]["words"] == row["begin"]


def test_only_the_last_change_that_counts_can_be_put_back(card):
    card.hand(), card.words(title="One"), card.words(title="Two")
    with pytest.raises(pw.Refused, match="changed again"):
        card.pages.undo(A, KEY, 1)
    with pytest.raises(pw.Refused):
        card.pages.undo(A, KEY, 9)


def test_two_rows_and_neither_writer_touches_the_other_s(card):
    """The operator puts back on another computer while the session goes on."""
    card.hand(), card.words(title="One")
    session, theirs = [], []
    monkey = card.pages.store.write, card.pages.backs.write
    card.pages.store.write = lambda *a: (session.append(a[1]), monkey[0](*a))
    card.pages.backs.write = lambda *a: (theirs.append(a[1]), monkey[1](*a))
    card.pages.undo(A, KEY, 1)
    assert (session, theirs) == ([], [KEY])
    card.words(line="Another")
    assert (session, theirs) == ([KEY], [KEY]) and card.now_words()["title"] == "Borrow a drill"


@pytest.mark.parametrize("new, says", [
    ({"headline": "x"}, "no place 'headline'. Its places: title, line, quiet.0"),
    ({"title": "  "}, "would be empty"), ({"title": 3}, "would be empty"), ({"title": ["x"]}, "would be empty"),
    ({"title": "x" * 601}, "have 601 characters; at most 600"), ({}, "Say which place"), ("title", "Say which place"),
    ({"title": "Fine", "nope": "x"}, "no place 'nope'"),
])
def test_what_is_refused_says_what_to_do_and_changes_nothing(card, new, says):
    card.hand()
    r = card.post("ask/q1/page", {"words": new})
    assert r.status_code == 400 and says in r.json()["error"] and card.pages.store.get(A, KEY)["n"] == 0


def test_a_word_is_text_whatever_stands_in_it(card):
    """Markup goes through as the characters it is; the page's code never comes from here."""
    card.hand()
    said = '<img src=x onerror="parent.postMessage(1)"> <script>alert(1)</script>'
    assert card.words(title=said).json()["words"]["title"] == said
    row = card.pages.store.get(A, KEY)
    assert "html" not in json.dumps({k: v for k, v in row.items() if k not in ("changes", "begin")}) and row["revision"] == "rev-1"
    assert card.words(title="Two\n  lines").json()["words"]["title"] == "Two lines"


def test_the_version_stays_the_one_they_were_shown(card):
    card.hand(), card.words(title="One")
    card.revision, card.fixture = "rev-2", {"title": "New", "extra": "More"}
    assert card.words(title="Two").json()["n"] == 2 and card.pages.store.get(A, KEY)["revision"] == "rev-1"
    assert card.words(extra="x").status_code == 400
    r = card.hand().json()                                      # handed over anew it begins anew
    assert (r["revision"], r["words"]) == ("rev-2", {"title": "New", "extra": "More"})
    assert card.words(title="Three").json()["n"] == 3 and card.get("ask/q1/page").json()["put_back"] == []


def test_the_same_page_again_loses_nothing(card):
    card.hand(), card.words(title="One"), card.pages.undo(A, KEY, 1), card.words(line="Another")
    assert card.hand().json()["status"] == "there already" and card.now_words()["line"] == "Another"


def test_a_question_with_choices_takes_no_page(card):
    card.submit({**GOOD, "id": "q5"})
    card.svc.tick(A)
    r = card.post("ask/q5/page", {"design": DESIGN})
    assert r.status_code == 400 and "--open" in r.json()["error"] and card.pages.store.get(A, "s1@tag:q5") is None


def test_the_same_words_are_no_change(card):
    card.hand()
    assert card.words(title="Borrow a drill").json()["status"] == "as it was" and card.pages.store.get(A, KEY)["changes"] == []


def test_many_changes_keep_the_words_and_the_beginning(card):
    card.hand()
    for n in range(70):
        card.words(title=f"Title {n}", **({"line": "Early"} if n == 3 else {}))
        if n == 5:
            card.pages.undo(A, KEY, 6)
    row = card.pages.store.get(A, KEY)
    assert len(row["changes"]) == pw.KEPT and row["changes"][0]["n"] == 11 and row["begin"]["line"] == "Free for members."
    assert card.now_words()["line"] == "Early" and card.now_words()["title"] == "Title 69" and row["settled"]["title"] == "Title 9"


def test_what_was_put_back_stays_so_after_very_many(card):
    card.hand()
    for i in range(pw.KEPT):
        card.words(title=f"First {i}")
    for n in range(pw.KEPT, 0, -1):
        card.pages.undo(A, KEY, n)
    for i in range(3):
        n = card.words(title=f"Then {i}").json()["n"]
        assert card.pages.undo(A, KEY, n)["page"]["words"]["title"] == "Borrow a drill", i
    assert len(card.pages.backs.get(A, KEY)["put_back"]) == pw.KEPT


def test_a_computer_that_is_behind_brings_nothing_back(card):
    """The operator's row has arrived there and the session's newest change hasn't."""
    card.hand(), card.words(title="One")
    behind = card.pages.store.get(A, KEY)
    card.words(title="Two")
    now = card.pages.store.get(A, KEY)
    card.pages.undo(A, KEY, 2)
    card.pages.store.write(A, KEY, behind)
    card.pages.undo(A, KEY, 1)
    card.pages.store.write(A, KEY, now)
    assert card.now_words()["title"] == "Borrow a drill"


def test_only_a_card_of_its_own_and_only_while_it_is_open(card):
    card.hand()
    card.who = "s2"
    assert card.words(title="x").status_code == 404 and card.get("ask/q1/page").status_code == 404
    card.who = "s1"
    card.svc.answer(A, KEY, "own-words", "Fine", "op")
    r = card.words(title="x")
    assert r.status_code == 400 and "is over" in r.json()["error"]
    with pytest.raises(pw.Refused, match="is over"):
        card.pages.undo(A, KEY, 1)


def test_without_its_switch_nothing_is_taken(card, monkeypatch):
    monkeypatch.setattr(feature_flags, "is_enabled", lambda name, **kw: False)
    for r in (card.hand(), card.words(title="One"), card.get("ask/q1/page")):
        assert r.status_code == 409 and "--design" in r.json()["error"]
    assert card.pages.store.get(A, KEY) is None


def test_no_page_yet_says_how(card):
    assert "graph ask page" in card.words(title="x").json()["error"]


@pytest.mark.parametrize("fixture, says", [
    ("nonsense", "isn't JSON"), ("{}", "no fixture"), ("[1]", "no fixture"), ('{"a": {}}', "no words"), ('{"a b": "x"}', "rename it"),
    (json.dumps({f"p{i}": "x" for i in range(41)}), "41 places with words; at most 40"), (json.dumps({"a": "x" * 601}), "Divide it"),
])
def test_a_page_that_can_t_be_talked_about(fixture, says):
    with pytest.raises(pw.Refused, match=says):
        pw.places(pw.state_of(fixture)[1])


def test_the_states_of_a_fixture():
    assert pw.state_of(json.dumps(STATES))[0] == "Today" and pw.places(pw.state_of(json.dumps(STATES), "Draft")[1])["quiet.1"] == "Rules"
    with pytest.raises(pw.Refused, match="'Today', 'Draft'"):
        pw.state_of(json.dumps(STATES), "Tomorrow")
    with pytest.raises(pw.Refused, match="leave --state out"):
        pw.state_of('{"title": "x"}', "Today")


def test_the_command(card, monkeypatch, capsys):
    calls = []

    def call(method, path, body=None):
        calls.append((method, path, body))
        r = card.get(path.removeprefix("/api/summary/")) if method == "GET" else card.post(path.removeprefix("/api/summary/"), body)
        return r.json()

    def run(*words, state=None):
        cli.cmd_page(call, SimpleNamespace(words=list(words), state=state))
        return capsys.readouterr().out
    assert "title: A drill for the weekend" in run("page", "q1", DESIGN, state="Draft")
    assert run("words", "q1", "title", "Until Monday", "line", "Then it goes on.") == "change 1 is on the page\n"
    assert calls[-1][2] == {"words": {"title": "Until Monday", "line": "Then it goes on."}}
    assert "title: Until Monday" in run("words", "q1")
    for wrong in (("words", "q1", "title"), ("page", "q1"), ("words",)):
        with pytest.raises(SystemExit):
            run(*wrong)


def test_both_rows_stay_on_the_operator_s_own_computers():
    from tools.graph.schemas import registry
    from tools.network.fleet_sync.projection import member_set_ids
    assert {PAGE_SET_ID, PAGE_BACK_SET_ID} <= registry.own_computers_only_set_ids() and not {PAGE_SET_ID, PAGE_BACK_SET_ID} & set(member_set_ids())
    assert api.ask_page


def test_on_the_signed_store_and_with_a_real_design(org, monkeypatch, tmp_path):  # noqa: F811
    """Rows are written signed and read back; the version is the newest one's own, and stays."""
    from agents import design_db
    from tools.dashboard import design_thumbnails
    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "designs.db")
    monkeypatch.setattr(design_thumbnails, "thumbnail_path", lambda rev: None)
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(runtime, "_PAGES", None)
    monkeypatch.setattr(runtime, "ask_service", lambda: SimpleNamespace(card=lambda o, k: {"state": "shown", "session_ref": "s1@alpha"}))
    design_db.init_db()
    made = design_db.create_design(title="Last screen", description="", variants=[{"id": "main", "html": "<p>"}], fixture=json.dumps(STATES), org=ORG)
    made = made if isinstance(made, str) else made["id"]
    pages = runtime.page_words()
    assert pages.hand_over(ORG, KEY, made, "Draft")["words"]["title"] == "A drill for the weekend"
    pages.change(ORG, KEY, {"title": "Until Monday"}), pages.undo(ORG, KEY, 1), pages.change(ORG, KEY, {"line": "Another"})
    assert pages.stands(ORG, KEY) == {"n": 2, "design": made, "revision": made, "state": "Draft", "put_back": [1], "words": {
        "title": "A drill for the weekend", "line": "Another", "needs.0": "A member card", "quiet.0": "Hours", "quiet.1": "Rules"}}
    for other in ("not a design", "99999999-2222-3333-4444-555555555555"):
        with pytest.raises(pw.Refused):
            pages.hand_over(ORG, KEY, other)


# ---- what the front page gets, and what they do there ----
def _card():
    return next(a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"] if a["id"] == KEY)


def _yes(card, n, revision="rev-1", **kw):
    return card.post("answer", {"ask": KEY, "option": "own-words", "text": "Yes, like this", "page": {"n": n, "revision": revision}, **kw})


def test_the_front_page_gets_the_page_with_its_words(card, monkeypatch):
    assert "page" not in _card()
    card.hand(state="Draft")
    assert _card()["page"] == {"design": DESIGN, "machine": "alpha", "revision": "rev-1", "title": "Last screen", "state": "Draft", "n": 0,
                               "begin": pw.places(STATES["states"]["Draft"]), "words": pw.places(STATES["states"]["Draft"])}
    card.words(title="Until Monday")
    page = _card()["page"]
    assert (page["n"], page["words"]["title"], page["begin"]["title"], page["last"]["places"]) == (1, "Until Monday", "A drill for the weekend", ["title"])
    monkeypatch.setattr(feature_flags, "is_enabled", lambda name, **kw: False)
    assert "page" not in _card()


def test_put_back_from_the_front_page_and_the_session_hears_of_it_once(card):
    card.hand(), card.words(title="One"), card.words(title="Two")
    card.out.clear()
    changed = _card()["page"]["heard"]
    r = card.post("page/back", {"ask": KEY, "page": {"n": 2}})
    assert r.json()["page"]["heard"] == changed                                     # what they wrote between the two is still to be answered
    assert r.status_code == 200 and r.json()["page"]["words"]["title"] == "One" and _card()["page"]["n"] == 1
    assert card.post("page/back", {"ask": KEY, "page": {"n": 2}}).status_code == 200
    assert len(card.out) == 1 and card.out[0][0] == "s1@alpha" and "title says again \u201cOne\u201d" in card.out[0][1] and "graph ask words q1" in card.out[0][1]
    assert runtime.build_state()["orgs"][0]["messages"] == []                      # no line of the conversation
    assert card.post("page/back", {"ask": KEY, "page": {"n": 7}}).status_code == 409 and len(card.out) == 1
    for body in ({"ask": KEY}, {"ask": KEY, "page": {"n": "2"}}, {"page": {"n": 2}}):
        assert card.post("page/back", body).status_code == 400


def test_yes_is_to_the_words_they_saw(card):
    card.hand(), card.words(title="One"), card.words(title="Two")
    card.out.clear()
    assert _yes(card, 1).status_code == 200                                         # the second came in that moment
    said = card.sent[-1]
    assert "Yes, like this" in said and "- title: One\n" in said and "Two" not in said and "- line: Free for members." in said
    assert "page" not in _card() and (_card()["answer"]["label"], _card()["answer"]["page"]) == ("Yes, like this", True)
    assert card.words(title="Three").status_code == 400                             # and from then on nothing changes


@pytest.mark.parametrize("n, revision", [(9, "rev-1"), (2, "rev-1"), (1, "rev-0")])
def test_yes_to_words_that_nobody_knows_is_no_answer(card, n, revision):
    card.hand(), card.words(title="One"), card.words(title="Two"), card.pages.undo(A, KEY, 2)
    r = _yes(card, n, revision)
    assert r.json()["status"] == "changed" and _card()["state"] == "ask"


def test_yes_to_the_page_as_it_was_handed_over(card):
    card.hand()
    assert _yes(card, 0).status_code == 200 and "- title: Borrow a drill\n" in card.sent[-1]


def test_what_they_say_names_the_line_they_mean_and_what_it_said(card):
    card.hand(), card.words(title="One")
    def say(**page):
        r = card.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "about": "q", "text": "Shorter", "page": {"n": 1, "revision": "rev-1", **page}})
        assert r.status_code == 200
        return card.out[-1][1]
    assert "They mean the line \u201ctitle\u201d on its page, which said: One\n" in say(place="title") and "graph ask words q1 PLACE" in say(place="title")
    assert "They were looking at its page." in say() and "They mean" not in say(place="nowhere")
    assert "page" not in say(revision="rev-0").partition("front page")[2]                     # another page by now: only their words


def test_an_answer_without_a_page_is_as_it_was(card):
    card.hand()
    assert card.post("answer", {"ask": KEY, "option": "own-words", "text": "Leave it"}).status_code == 200
    assert "The page as they saw it" not in card.sent[-1] and "page" not in _card()["answer"]
