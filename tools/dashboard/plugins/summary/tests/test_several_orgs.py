"""The front page of somebody with more than one organization, over signed
Settings: ORG, and the operator's own space, which holds real rows too."""
from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, feature_flags, server  # noqa: F401 — loading it installs the real signer, so before the fixture
from tools.dashboard.plugins.summary import asks, librarian, page_orgs, runtime, seen
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 — the signed-organization fixture
from tools.graph import settings_ops

KIND = api_auth.ApiPrincipalKind
REAL_CALLER = api._caller_session
SESSIONS = {"s1": ORG, "p1": "personal"}
WORDS = {"s1": "Should overdue tools block new checkouts?", "p1": "Should the attic be cleared this weekend?"}


def question(session, ask_id="q1"):
    return {"id": ask_id, "section": "Lending rules", "ask": WORDS[session], "why": "Four things are overdue.", "default": "yes",
            "options": [{"id": "yes", "label": "Yes", "then": {"title": "Doing it", "steps": ["First"]}},
                        {"id": "no", "label": "No", "then": {"title": "Leaving it", "quiet": True}}]}


class Page:
    def __init__(self, monkeypatch, orgs):
        self.heard, self.orgs = [], orgs
        runtime_stores = ("_ASKS", "_SUCCESSION", "_MESSAGES", "_SAY", "_ANSWERING", "_ANSWERS", "_ASKED", "_STATUS", "_OVERVIEW", "_SEEN", "_DOCUMENTS")
        for name in runtime_stores:
            if hasattr(runtime, name):
                monkeypatch.setattr(runtime, name, None)
        monkeypatch.setattr(runtime, "MOCK", False)
        monkeypatch.setattr(api, "MOCK", False)
        monkeypatch.setattr(runtime, "orgs_now", lambda: self.orgs)
        monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: self.heard.append((ref, text)) or True)
        monkeypatch.setattr(runtime, "_ASKS", asks.AskService(
            runtime.SettingsAskStore(), notify=lambda ref, t: self.heard.append((ref, t)) or True,
            deliver=lambda ref, text, cid: self.heard.append((ref, text)) or True, reviewer=None, answers=runtime.SettingsAnswers(), tag=lambda: "tag"))
        monkeypatch.setattr(runtime, "_SEEN", seen.SeenBook(seen.MemorySeenStore()))
        monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
        monkeypatch.setattr(runtime, "summaries_need", lambda: "")
        monkeypatch.setattr(runtime, "_overview_topic", lambda o, s: {})
        monkeypatch.setattr(runtime, "session_ended", lambda name: False)
        monkeypatch.setattr(runtime, "session_state", lambda ref: "idle")
        monkeypatch.setattr(runtime, "session_is_of", lambda o, name: SESSIONS.get(name) == o)
        monkeypatch.setattr(runtime, "page_look", lambda: {})
        monkeypatch.setattr(runtime, "_org_face", lambda o: {"name": o})
        monkeypatch.setattr(runtime, "_LIVE_CARDS", (float("-inf"), []))
        monkeypatch.setattr(librarian, "_SERVICE", librarian.SummaryService(librarian.MemoryStore({"enabled": False})))
        monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
        monkeypatch.setattr(api, "_session_label", lambda session: "Builder")
        # As the server says it: whose a session is comes from its token.
        monkeypatch.setattr(api, "_caller_session", lambda request: (request.headers["x-who"], SESSIONS[request.headers["x-who"]])
                            if request.headers.get("x-who") in SESSIONS else api._err("no session", 401))
        monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(
            {"machine": KIND.REMOTE_MACHINE, "operator": KIND.OPERATOR_COOKIE}.get(request.headers.get("x-who"), KIND.ORG_SESSION), subject="x"))
        self.http = TestClient(Starlette(routes=api.routes))

    def __call__(self, who, method, path, body=None):
        r = self.http.request(method, "/api/summary/" + path, headers={"x-who": who}, json=body)
        return r.status_code, r.json()

    def tick(self):
        for o in SESSIONS.values():
            runtime.ask_service().tick(o, owner="@tag:")

    def state(self):
        status, page = self("operator", "GET", "state")
        assert status == 200
        return page

    def cards(self):
        return {o["id"]: [a["id"] for t in o["topics"] for a in t["asks"]] for o in self.state()["orgs"]}


@pytest.fixture
def page(org, monkeypatch):  # noqa: F811
    both = (ORG, "personal")
    p = Page(monkeypatch, page_orgs.Orgs(shown=both, members=both, unattended=()))
    for who in SESSIONS:
        assert p(who, "POST", "ask", question(who))[0] == 200
    p.tick()
    p.heard.clear()
    return p


def _rows(org_name):
    conn = sqlite3.connect(settings_ops._db_path(org_name))
    try:
        return conn.execute("SELECT set_id, key, payload FROM settings WHERE set_id LIKE 'session.%' OR set_id LIKE 'summary.%' ORDER BY rowid").fetchall()
    finally:
        conn.close()


def test_each_question_is_on_the_page_and_each_answer_reaches_who_asked(page):
    assert page.cards() == {ORG: ["s1@tag:q1"], "personal": ["p1@tag:q1"]}
    assert page("operator", "POST", "answer", {"ask": "s1@tag:q1", "option": "yes", "org": ORG})[0] == 200
    assert page("operator", "POST", "answer", {"ask": "p1@tag:q1", "option": "no"})[0] == 200       # a page of the older version names none
    page.tick()
    assert {(ref, WORDS[ref.partition("@")[0]] in text) for ref, text in page.heard if text.startswith("Answer from")} == {("s1@alpha", True), ("p1@alpha", True)}, page.heard
    assert page("operator", "POST", "revert", {"ask": "s1@tag:q1", "org": "personal"})[0] == 404         # named, and not there
    assert page("operator", "POST", "revert", {"ask": "s1@tag:q1", "org": ORG})[0] == 200


def test_the_same_key_in_two_is_refused_until_the_page_says_which(page):
    for of in SESSIONS.values():
        runtime.ask_service().store.write(of, "twin@tag:q9", {**runtime.ask_service().store.get(ORG, "s1@tag:q1"), "ask_id": "q9", "session": "twin"})
    before = _rows(ORG), _rows("personal")
    for path, body in (("answer", {"option": "yes"}), ("revert", {}), ("dismiss", {}), ("seen", {"at": asks.now_iso()})):
        status, said = page("operator", "POST", path, {"ask": "twin@tag:q9", **body})
        assert (status, said["status"]) == (409, "unclear"), path
    assert (_rows(ORG), _rows("personal")) == before
    assert page("operator", "POST", "answer", {"ask": "twin@tag:q9", "option": "yes", "org": "personal"})[0] == 200
    assert _rows(ORG) == before[0] and runtime.ask_service().card("personal", "twin@tag:q9")["state"] == "answered"
    assert runtime.ask_service().card(ORG, "twin@tag:q9")["state"] == "shown"


OPERATORS = {"begin", "line", "stopped/away", "shots", "shots/{id}", "state", "answer", "message", "message/dismiss", "message/putback", "page/back", "putback", "good", "message/cancel", "revert", "dismiss", "better", "seen", "look", "live", "reviews", "waiting/reset", "attention/reset",
             "project/run", "project/reset", "document/{note}", "document/speech", "document/{note}/attend", "document/{note}/say", "document/{note}/decide", "document/{note}/undo", "unattended", "start"}
MACHINES = {"succeed", "answer/arrived", "message/arrived", "comment/decide", "tasks/local", "live/local", "signins/local", "reviews/local", "documents/local", "project/run/local"}


@pytest.mark.parametrize("who, other", [("s1", "p1"), ("p1", "s1")])
def test_no_route_gives_a_session_anothers_or_lets_it_write_there(page, monkeypatch, who, other):
    """Every route of the plugin, from its own list, asked with the other's
    ids and with the other's organization named in the request."""
    theirs, tried = SESSIONS[other], 0
    monkeypatch.setattr(feature_flags, "is_enabled", lambda name, **kw: name == "front_page.page_on_card")
    before = _rows(theirs)
    body = {**question(who, "mine"), "org": theirs, "ask": f"{other}@tag:q1", "on": f"{other}@tag:q1", "from": other, "session": f"{other}@alpha", "text": "x",
            "to": other, "reason": "still needed", "step": 1, "headline": "h", "detail": "d", "line": "l", "words": "w", "markdown": "# x", "option": "yes",
            "at": asks.now_iso(), "project": "@overview", "message": "m", "keep": True, "key": f"{other}@tag:q1", "row": {}, "op": {}, "tag": "tag",
            "design": "d1", "state": "Draft"}
    for r in api.routes:
        path = r.path.removeprefix("/api/summary/")
        if not r.path.startswith("/api/summary/") or path.startswith("session/"):
            continue                                        # those name a session: test_authz.py, test_session_files_org_scope.py
        for method in set(r.methods) - {"HEAD"}:
            at = path.replace("{number:int}", "0")
            for name in ("ask_id", "message_id", "request_id", "note"):
                at = at.replace("{%s}" % name, f"{other}:q1" if name == "ask_id" else "q1")
            status, said = page(who, method, at + f"?org={theirs}", None if method == "GET" else body)
            tried += 1
            assert WORDS[other] not in json.dumps(said), (method, path)
            if path in OPERATORS | MACHINES:
                assert status in (401, 403), (method, path, status)
    assert tried >= 45 and _rows(theirs) == before


def test_every_route_is_a_sessions_the_operators_or_a_machines():
    """A new one has to be put into its place above."""
    known = {"overview", "ask", "ask/check", "asks", "ask/{ask_id}/withdraw", "ask/{ask_id}/keep", "ask/{ask_id}/progress", "ask/{ask_id}/page", "adopt", "handover", "say", "say/seen", "answers",
             "took", "took/{request_id}", "took/{request_id}/checked", "message/{message_id}/reply", "message/{message_id}/file/{number:int}", "document/{note}/take", "document/{note}/propose", "document/{note}/review", "document/{note}/stays", "document/answer/{message_id}", "project/status",
             "overview/status", "waiting", "waiting/verdicts", "attention", "attention/result", "look/session", "areas", "section"}
    paths = {r.path.removeprefix("/api/summary/") for r in api.routes if r.path.startswith("/api/summary/")}
    assert {p for p in paths if not p.startswith("session/")} == known | OPERATORS | MACHINES


AREAS = {"title": "Ready for the fair.", "areas": [{"name": "Desk", "stands": "A second table is missing", "state": "threat"}]}


def test_areas_and_sections_are_a_sessions_and_only_in_its_own_organization(page, monkeypatch):
    member = {"session": "s1", "first_seen": 1.0, "last_seen": 1.0}
    for of in SESSIONS.values():
        runtime._projects_save(of, "desk", {"name": "Desk of " + of, "members": [member], "created_at": 1.0})
        runtime._projects_save(of, "phone", {"name": "Phone", "members": [], "created_at": 1.0})
    before = _rows(ORG), _rows("personal")
    monkeypatch.setattr(api, "_caller_session", REAL_CALLER)                # nobody's token, as the server itself judges it
    for method, path, body in (("PUT", "areas", AREAS), ("GET", "areas", None), ("POST", "section", {"key": "desk", "name": "Counter"})):
        assert page("s1", method, path, body)[0] in (401, 403), path
    assert (_rows(ORG), _rows("personal")) == before


def test_a_session_keeps_areas_and_sections_of_its_own_organization_only(page):
    for of in SESSIONS.values():
        runtime._projects_save(of, "desk", {"name": "Desk of " + of, "members": [], "created_at": 1.0})
        runtime._projects_save(of, "phone", {"name": "Phone", "members": [], "created_at": 1.0})
    before = _rows(ORG), _rows("personal")
    for who in ("operator", "machine"):
        for method, path, body in (("PUT", "areas", AREAS), ("GET", "areas", None), ("POST", "section", {"key": "desk", "name": "Counter"})):
            assert page(who, method, path, body)[0] in (401, 403), (who, path)
    assert (_rows(ORG), _rows("personal")) == before
    assert page("s1", "PUT", "areas?org=personal", {**AREAS, "org": "personal"})[0] == 200          # what the request names changes nothing
    assert page("s1", "POST", "section?org=personal", {"key": "phone", "into": "desk", "org": "personal"})[0] == 200
    assert page("s1", "POST", "section", {"key": "desk", "name": "Counter"})[0] == 200
    assert _rows("personal") == before[1]
    assert page("p1", "GET", "areas")[1]["areas"] is None and page("s1", "GET", "areas")[1]["areas"]["by"] == "s1@alpha"
    here = {k: (r["name"], r.get("into", "")) for k, r in runtime._projects_load(ORG).items()}
    assert here == {"desk": ("Counter", ""), "phone": ("Phone", "desk")}
    shown = {o["id"]: (o.get("areas") or {}).get("title") for o in page.state()["orgs"]}
    assert shown == {ORG: "Ready for the fair.", "personal": None}
    assert page("s1", "PUT", "areas", {"areas": [{"name": "Desk"}]})[0] == 400 and page.state()["orgs"][0]["areas"]["title"] == "Ready for the fair."
    page.orgs = page_orgs.Orgs(shown=("personal",), members=("personal",), unattended=())
    assert page("s1", "PUT", "areas", AREAS)[0] == 403 and page("s1", "POST", "section", {"key": "desk", "name": "Bar"})[0] == 403


def test_other_work_is_put_away_in_one_and_stays_in_the_other(page, monkeypatch):
    monkeypatch.setattr(runtime, "decided_by_section", lambda rows, projs, now: {runtime.OTHER_ID: [
        {"at": "2026-03-01T10:00:00Z", "text": "Decided", "ask": "x", "to": "y"}]})
    monkeypatch.setattr(runtime, "RECEIPT_DAYS", 100000)
    key = "status:" + runtime.OTHER_ID
    assert page("operator", "POST", "dismiss", {"ask": key, "at": ""})[0] == 409
    assert page("operator", "POST", "dismiss", {"ask": key, "at": "", "org": "personal"})[0] == 200
    marks = runtime.seen_book().all()
    away = "away:" + key
    assert runtime.section_seen(marks, away, "personal") and not runtime.section_seen(marks, away, ORG)
    runtime.seen_book().mark(away, "2026-02-01T00:00:00Z")              # as it was written before it named one
    assert runtime.section_seen(runtime.seen_book().all(), away, ORG) == "2026-02-01T00:00:00Z"


def test_marks_outlive_an_organization_that_is_hidden_or_cant_be_read(page):
    old = "2026-01-01T00:00:00Z"
    book = runtime.seen_book()
    page("operator", "POST", "seen", {"ask": "p1@tag:q1", "at": old, "org": "personal"})
    runtime.flush_seen()
    both = page.orgs
    for hidden in (page_orgs.Orgs(shown=(ORG,), members=both.members),                      # narrowed by the setting
                   page_orgs.Orgs(shown=(ORG,), members=(ORG,), unreadable=("personal",), complete=False),
                   page_orgs.Orgs(known=False, complete=False)):
        page.orgs = hidden
        book.mark("s1@tag:q1", asks.now_iso())
        runtime.flush_seen()
        assert "p1@tag:q1" in book.all(), hidden
        page.orgs = both


def test_the_page_says_why_one_isnt_there(page):
    page.orgs = page_orgs.Orgs(shown=(ORG,), members=(ORG,), not_set_up=("shell",), unreadable=("busy",), not_known_here=("new",), complete=False)
    said = {o["id"]: (o.get("trouble"), o["topics"][0]["now"]) for o in page.state()["orgs"]}
    assert said["shell"] == ("not set up", page_orgs.NOT_SET_UP) and said["busy"] == ("unreadable", page_orgs.UNREADABLE)
    assert said["new"] == ("not known here", page_orgs.NOT_KNOWN_HERE) and said[ORG][0] is None
    page.orgs = page_orgs.Orgs(known=False, complete=False)
    one, = page.state()["orgs"]
    assert one["trouble"] == "unreadable" and one["topics"][0]["now"] == page_orgs.NO_LIST


@pytest.mark.parametrize("orgs, status, words", [
    (page_orgs.Orgs(known=False, complete=False), 503, "Try again"), (page_orgs.Orgs(unreadable=(ORG,), complete=False), 503, "can't be read right now"),
    (page_orgs.Orgs(not_set_up=(ORG,)), 403, "isn't set up yet"), (page_orgs.Orgs(not_known_here=(ORG,), complete=False), 403, "doesn't know yet who the operator is"),
    (page_orgs.Orgs(shown=("personal",)), 403, f"does not show the {ORG} organization")])
def test_a_session_hears_why_it_cant_ask_and_nothing_is_stored(page, orgs, status, words):
    before, page.orgs = _rows(ORG), orgs
    got, said = page("s1", "POST", "ask", question("s1", "q2"))
    assert got == status and words in said["error"] and _rows(ORG) == before
    assert page("operator", "POST", "answer", {"ask": "s1@tag:q1", "option": "yes", "org": ORG})[0] in (404, 409, 503) and _rows(ORG) == before


def test_ones_trouble_isnt_the_others(page, monkeypatch):
    real = runtime._org_state
    monkeypatch.setattr(runtime, "_org_state", lambda o, *a: 1 / 0 if o == "personal" else real(o, *a))
    got = {o["id"]: o.get("trouble") for o in page.state()["orgs"]}
    assert got == {ORG: None, "personal": "unreadable"}


def test_a_page_reads_each_set_once_while_it_is_built(page, monkeypatch):
    real, loads = runtime._org_state, []
    monkeypatch.setattr(runtime, "_org_state", lambda *a: loads.append(runtime._LOAD.get()) or real(*a))
    page.state()
    assert len(loads) == 2 and loads[0] is not None and loads[0] is loads[1] and runtime._LOAD.get() is None      # one memory for the whole page


def test_an_empty_own_space_shows_no_tab_beside_an_organization(page):
    page("p1", "POST", "ask/q1/withdraw")
    assert list(page.cards()) == [ORG]
    page.orgs = page_orgs.Orgs(shown=("personal",), members=("personal",))
    assert list(page.cards()) == ["personal"]               # alone it is the page


def test_a_card_about_the_operators_own_account_is_in_their_own_space(page):
    from tools.dashboard import openrouter_usage as oru
    oru.tell_operator({"limit": 10.0, "limit_remaining": 1.0, "limit_reset": None, "resets_at": None, "limit_by": "workspace", "balance": 9.0})
    of = {o: [k for k in ids if "openrouter" in k] for o, ids in page.cards().items()}
    assert len(of["personal"]) == 1 and of[ORG] == []


def test_nothing_starts_by_itself_where_it_wasnt_switched_on(page):
    status, said = page("operator", "POST", "project/run", {"project": "@overview", "org": ORG})
    assert (said.get("started"), said.get("reason")) == (False, "statuses are off for this organization") or status == 409
    assert runtime.page_projects(ORG) == {} and runtime.page_overview(ORG) is None


def test_no_organization_is_written_into_the_code():
    """It would work on one machine in the world. Whose the mock's data is, and
    the name of the default key, which librarian.key_of replaces, are not that."""
    here = Path(runtime.__file__).parent
    found = []
    for p in [*here.glob("*.py"), *(here / "entrypoints").glob("*.py")]:
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.lower() == "autonomy":
                found.append((p.name, node.lineno))
    line = next(i for i, x in enumerate(Path(runtime.__file__).read_text().splitlines(), 1) if x.startswith("MOCK_ORGS"))
    assert found == [("runtime.py", line)]


# ---- the same thing sent again (answers.number), and a store that is busy for a moment

N = "1766500000000.1.a7c3e1"


@pytest.fixture
def busy(monkeypatch):
    """``busy(n, after)``: of the readings of an organization's rows *after* go well, then *n* fail."""
    from tools.dashboard import jobs
    left, real = [0, 0], jobs._read_rows

    def read(*a, **k):
        if left[1]:
            left[1] -= 1
        elif left[0]:
            left[0] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)
    monkeypatch.setattr(jobs, "_read_rows", read)

    def fail(n, after=0):
        left[:] = [n, after]
    fail.left = left
    return fail


@pytest.mark.parametrize("named", [ORG, ""])
def test_a_store_that_is_locked_for_a_moment_is_away_and_never_a_refusal(page, busy, named):
    ask = {"ask": "s1@tag:q1", "option": "yes", "n": N, **({"org": named} if named else {})}
    before = _rows(ORG)
    busy(1)
    status, said = page("operator", "POST", "answer", ask)
    assert (status, said["status"]) == (503, "unreadable") and _rows(ORG) == before        # the page keeps it and sends it again by itself
    for path, body, fails in (("dismiss", {"ask": "s1@tag:q1"}, 1), ("seen", {"ask": "s1@tag:q1", "at": asks.now_iso()}, 1),
                              ("message", {"to": {"ref": "s1@alpha"}, "text": "Hello", "n": N}, 200)):      # it looks a second time
        busy(fails)
        assert page("operator", "POST", path, {**body, **({"org": named} if named else {})})[0] == 503, path
    busy(0)
    assert page("operator", "POST", "answer", ask)[0] == 200
    page.tick()
    assert len([t for ref, t in page.heard if ref == "s1@alpha"]) == 1


def test_a_repeat_gets_its_first_result_also_when_the_organization_has_left_the_page(page):
    ask = {"ask": "s1@tag:q1", "option": "yes", "n": N}
    assert page("operator", "POST", "answer", {**ask, "org": ORG})[1]["status"] == "answered"
    both, page.orgs = page.orgs, page_orgs.Orgs(shown=("personal",), members=(ORG, "personal"))
    for named in ({"org": ORG}, {}):
        status, said = page("operator", "POST", "answer", {**ask, **named})
        assert (status, said["status"], said.get("repeat")) == (200, "answered", True)
    assert page("operator", "POST", "answer", {**ask, "n": N[:-1] + "2", "org": ORG})[0] == 404         # a new one, for one that isn't shown
    page.orgs = page_orgs.Orgs(shown=("personal",), members=("personal",), unreadable=(ORG,), complete=False)
    for named in ({"org": ORG}, {}):
        assert page("operator", "POST", "answer", {**ask, **named})[0] == 503           # not "new", not "missing"
    page.orgs = both
    page.tick()
    assert len([t for ref, t in page.heard if ref == "s1@alpha"]) == 1


def test_a_message_sent_again_goes_out_once_whatever_is_shown(page):
    send = {"to": {"ref": "s1@alpha"}, "text": "Where are we?", "n": N}
    first = page("operator", "POST", "message", {**send, "org": ORG})
    assert first[0] == 200, first
    page.orgs = page_orgs.Orgs(shown=("personal",), members=(ORG, "personal"))
    again = page("operator", "POST", "message", send)
    assert again[0] == 200 and again[1]["id"] == first[1]["id"] and again[1]["repeat"] is True
    page.orgs = page_orgs.Orgs(shown=("personal",), members=("personal",), complete=False)
    assert page("operator", "POST", "message", send)[0] == 503
    assert sum("Where are we?" in t for _r, t in page.heard) == 1


def test_a_document_in_two_is_unclear_and_not_missing(page, monkeypatch):
    from tools.graph import ops as graph_ops
    monkeypatch.setattr(graph_ops, "get_source", lambda note, org=None, peers=None: {"id": note})
    assert page("operator", "GET", "document/abcdef12-345")[0] == 409
    say = {"start": 0, "end": 1, "version": 1, "text": "x"}
    assert page("operator", "POST", "document/abcdef12-345/say", say)[1]["status"] == "unclear"
    monkeypatch.setattr(graph_ops, "get_source", lambda note, org=None, peers=None: 1 / 0)
    assert page("operator", "GET", "document/abcdef12-345")[1]["status"] == "unreadable"


def test_only_the_operator_switches_statuses_and_only_where_the_page_is(page, monkeypatch):
    done = []
    monkeypatch.setattr(page_orgs, "set_unattended", lambda o, on: done.append((o, on)))
    for body, status in (({"org": ORG, "on": True}, 200), ({"org": ORG, "on": False}, 200), ({"org": "elsewhere", "on": True}, 404),
                         ({"on": True}, 400), ({"org": ORG, "on": "yes"}, 400)):
        assert page("operator", "POST", "unattended", body)[0] == status, body
    assert page("s1", "POST", "unattended", {"org": ORG, "on": True})[0] == 403
    assert done == [(ORG, True), (ORG, False)]
    monkeypatch.setattr(page_orgs, "set_unattended", lambda o, on: 1 / 0)
    assert page("operator", "POST", "unattended", {"org": ORG, "on": True})[1]["status"] == "unreadable"


@pytest.mark.parametrize("path, body", [("answer", {"option": "no", "n": N[:-1] + "9"}), ("revert", {"n": N[:-1] + "8", "only": N}), ("dismiss", {"n": N[:-1] + "7"})])
def test_a_reading_that_fails_on_the_way_changes_nothing_that_stands(page, busy, path, body):
    """The card is found, and one of the readings after that fails, whichever."""
    assert page("operator", "POST", "answer", {"ask": "s1@tag:q1", "option": "yes", "n": N, "org": ORG})[0] == 200
    page.tick()
    before, refused = _rows(ORG), 0
    for after in range(40):
        busy(1, after)
        status, said = page("operator", "POST", path, {"ask": "s1@tag:q1", "org": ORG, **body})
        if busy.left[0]:                                    # it needed fewer readings than that: it went through
            assert status == 200, said
            break
        assert (status, said["status"]) == (503, "unreadable"), (after, said)
        if _rows(ORG) != before:                            # failed after it was written: the same number again gets that result
            busy(0)
            assert page("operator", "POST", path, {"ask": "s1@tag:q1", "org": ORG, **body})[0] == 200
            break
        refused += 1
    busy(0)
    assert refused >= 2
    op = runtime.ask_service().answers.get(ORG, "s1@tag:q1")
    assert N in [d["n"] for d in op["did"]]                 # what they did before is still known


def test_a_row_that_cant_be_made_out_isnt_missing():
    with pytest.raises(page_orgs.Unreadable):
        page_orgs.holding(page_orgs.Orgs(shown=("a",)), lambda o: {}["state"])


@pytest.mark.parametrize("hidden", ["not known here", "unreadable", "busy"])
def test_trouble_in_a_hidden_organization_stops_nothing_on_the_page(page, monkeypatch, hidden):
    """Today's page names no organization. (ORG is the hidden one here.)"""
    page.orgs = {"not known here": page_orgs.Orgs(shown=("personal",), members=("personal",)),
                 "unreadable": page_orgs.Orgs(shown=("personal",), members=("personal",), complete=False),
                 "busy": page_orgs.Orgs(shown=("personal",), members=(ORG, "personal"))}[hidden]
    from tools.dashboard import jobs
    if hidden == "busy":
        monkeypatch.setattr(jobs, "_read_rows", lambda *a, **k: 1 / 0)
    from tools.graph import ops as graph_ops
    monkeypatch.setattr(graph_ops, "get_source", lambda note, org=None, peers=None: {"id": note} if org == "personal" else 1 / 0)
    monkeypatch.setattr(runtime, "document_service", lambda: SimpleNamespace(messages=runtime.message_service(),
                                                                             say=lambda org, note, **k: {"status": "said", "org": org}))
    card = {"ask": "p1@tag:q1"}
    for i, (path, body) in enumerate((("seen", {**card, "at": asks.now_iso()}), ("message", {"to": {"ref": "p1@alpha"}, "text": "Hello"}),
                                      ("document/abcdef12-345/say", {"start": 0, "end": 1, "version": 1, "text": "x"}),
                                      ("better", card), ("answer", {**card, "option": "yes"}), ("dismiss", card))):
        status, said = page("operator", "POST", path, {**body, "n": f"1766500000000.{i}.a7c3e1"})
        assert status == 200, (path, said)


def test_what_is_nowhere_on_the_page_is_away_while_a_member_cant_be_read(page):
    page.orgs = page_orgs.Orgs(shown=("personal",), members=("personal",), complete=False)
    ask = {"ask": "s1@tag:q1", "option": "yes"}
    assert page("operator", "POST", "answer", {**ask, "n": N})[0] == 503
    assert page("operator", "POST", "answer", ask)[0] == 404                # without a number it is no second try
    page.orgs = page_orgs.Orgs(shown=("personal",), members=("personal",))
    assert page("operator", "POST", "answer", {**ask, "n": N})[0] == 404


def test_a_part_of_the_page_that_stays_broken_holds_up_no_message(page, monkeypatch):
    """One status, one overview: nothing to do with a session on a card."""
    def broken(*a, **k):
        if runtime._STRICT.get():
            raise sqlite3.OperationalError("disk I/O error")
        return None                                         # as page_overview does when it can't read it
    monkeypatch.setattr(runtime, "page_overview", broken)
    for named in ({"org": ORG}, {}):
        status, said = page("operator", "POST", "message", {"to": {"ref": "s1@alpha"}, "text": "Hello", **named})
        assert status == 200, said
    status, said = page("operator", "POST", "message", {"to": {"ref": "s9@alpha"}, "text": "Hello"})
    assert (status, said["status"]) == (503, "unreadable")  # nobody there, and it can't be told whether that is so
    monkeypatch.setattr(runtime, "page_overview", lambda org: None)
    assert page("operator", "POST", "message", {"to": {"ref": "s9@alpha"}, "text": "Hello"})[0] == 404


@pytest.mark.parametrize("fails, status", [(1, 200), (2, 503)])
def test_the_only_organization_in_trouble_for_a_moment_is_never_a_server_error(page, monkeypatch, fails, status):
    page.orgs = page_orgs.Orgs(shown=(ORG,), members=(ORG,))
    left, real = [fails], runtime._org_state

    def state(*a):
        if left[0]:
            left[0] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(*a)
    monkeypatch.setattr(runtime, "_org_state", state)
    assert page("operator", "POST", "message", {"to": {"ref": "s1@alpha"}, "text": "Hello", "n": N})[0] == status


# ---- an organization whose rows can't be signed now (auto-y5vsm), beside one where all is well

@pytest.fixture
def unsigned(page, monkeypatch):
    """``unsigned(True)``: this dashboard can sign nothing for ORG; ``False``: it can again."""
    signer = settings_ops._SIGNER_PROVIDER
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: False)
    return lambda on: monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", (lambda o: None) if on else signer)


def test_what_cant_be_signed_says_so_in_its_own_word(page, unsigned):
    """And not "can't be read", which _act says of everything else."""
    assert page("operator", "POST", "answer", {"ask": "s1@tag:q1", "option": "yes", "n": N, "org": ORG})[0] == 200
    unsigned(True)
    before = _rows(ORG)
    for path, body in (("revert", {"ask": "s1@tag:q1", "n": N[:-1] + "2", "only": N}), ("dismiss", {"ask": "s1@tag:q1", "n": N[:-1] + "3"}),
                       ("message", {"to": {"ref": "s1@alpha"}, "text": "Hello", "n": N[:-1] + "4"})):
        status, said = page("operator", "POST", path, {**body, "org": ORG})
        assert (status, said["status"], said["error"]) == (503, "locked", api.NOT_SAVED["locked"]), path
    assert _rows(ORG) == before
    # The other one, and what is the operator's own, go on.
    assert page("operator", "POST", "answer", {"ask": "p1@tag:q1", "option": "yes", "org": "personal"})[0] == 200
    assert page("operator", "POST", "seen", {"ask": "s1@tag:q1", "at": asks.now_iso(), "org": ORG})[0] == 200
    unsigned(False)
    assert page("operator", "POST", "revert", {"ask": "s1@tag:q1", "n": N[:-1] + "2", "only": N, "org": ORG})[1]["status"] == "reverted"


def test_the_first_answer_and_a_document_too(page, unsigned, monkeypatch):
    unsigned(True)
    assert page("operator", "POST", "answer", {"ask": "s1@tag:q1", "option": "yes", "n": N, "org": ORG})[1]["status"] == "locked"
    from tools.graph import ops as graph_ops
    monkeypatch.setattr(graph_ops, "get_source", lambda note, org=None, peers=None: {"id": note} if org == ORG else None)
    monkeypatch.setattr(runtime, "document_service", lambda: SimpleNamespace(
        messages=runtime.message_service(), say=lambda org, note, **k: runtime.ready(org)))
    assert page("operator", "POST", "document/abcdef12-345/say", {"start": 0, "end": 1, "version": 1, "text": "x", "n": N})[1]["status"] == "locked"


def test_statuses_are_switched_while_an_organization_cant_be_signed(page, unsigned):
    """The setting is the operator's own."""
    unsigned(True)
    monkey = page_orgs.LIST
    librarian._SERVICE.store = librarian.SettingsStore()
    page_orgs.LIST = page_orgs.PageOrgs()
    try:
        assert page("operator", "POST", "unattended", {"org": ORG, "on": True}) == (200, {"ok": True, "org": ORG, "unattended": True})
        assert page_orgs.settings()["unattended_orgs"] == (ORG,)
    finally:
        page_orgs.LIST = monkey


@pytest.fixture
def loop(page, monkeypatch):
    """The asks loop with every service written down: ``loop(passes...)`` runs
    it and gives, after each of the steps, ``{(what, organization)}`` so far."""
    import asyncio
    from tools.dashboard.plugins.summary.entrypoints.api import asked
    calls = []
    names = {"ask_service": "questions", "message_service": "messages", "succession": "handovers", "rechecks": "reminders", "status_service": "summaries",
             "overview_service": "overview", "waiting_service": "waiting", "attention_service": "attention", "asked_service": "tasks"}
    for name, what in names.items():
        monkeypatch.setattr(runtime, name, lambda what=what: SimpleNamespace(tick=lambda o, *a, **k: calls.append((what, o)),
                                                                             refresh_tasks=lambda o: calls.append((what, o))))
    monkeypatch.setattr(runtime, "refresh_previews", lambda o: calls.append(("designs", o)))
    monkeypatch.setattr(runtime, "status_mode", lambda: "on")
    monkeypatch.setattr(runtime, "flush_seen", lambda: None)
    monkeypatch.setattr(runtime, "bind_loop", lambda loop: None)
    monkeypatch.setattr(asked, "RUNNING", SimpleNamespace(read=lambda: None))
    monkeypatch.setattr(api, "STATUS_TICK_S", 0)

    def run(*steps):
        async def go():
            out, task = [], asyncio.create_task(api.ask_librarian_loop())
            await asyncio.sleep(0.15)
            for step in steps:
                step()
                calls.clear()
                for _ in range(3):
                    api._kick()
                    await asyncio.sleep(0.15)
                out.append(set(calls))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return out
        return asyncio.run(go())
    return run


ALWAYS = {"questions", "handovers", "messages", "designs", "tasks", "reminders"}
SWITCHED = {"summaries", "overview", "waiting", "attention"}


def test_one_that_rests_holds_up_no_other(page, loop, unsigned, caplog):
    resting, again = loop(lambda: unsigned(True), lambda: unsigned(False))
    assert resting == {(what, "personal") for what in ALWAYS}
    assert again == {(what, o) for what in ALWAYS for o in (ORG, "personal")}
    said = [r.getMessage() for r in caplog.records if "rests" in r.getMessage() or "goes on" in r.getMessage()]
    assert len(said) == 2 and all(ORG in x for x in said)


def test_the_switch_ends_what_uses_the_plan_and_reminders_go_on(page, loop):
    both = (ORG, "personal")

    def orgs(**kw):
        return lambda: setattr(page, "orgs", page_orgs.Orgs(**{"shown": both, "members": both, **kw}))
    on, off, hidden, none = loop(orgs(unattended=(ORG,)), orgs(), orgs(shown=("personal",)), orgs(shown=(), known=False, complete=False))
    assert on == {(what, o) for what in ALWAYS for o in both} | {(what, ORG) for what in SWITCHED}
    assert off == {(what, o) for what in ALWAYS for o in both}
    assert hidden == {(what, "personal") for what in ALWAYS}        # nobody is reminded of a question the page doesn't show
    assert none == set()


def test_a_page_of_one_with_both_settings_does_all_it_did_before(page, loop):
    """The operator's own, with page_orgs and unattended_orgs naming that one."""
    one = page_orgs.Orgs(shown=(ORG,), members=(ORG, "personal"), unattended=(ORG,))
    did, = loop(lambda: setattr(page, "orgs", one))
    assert did == {(what, ORG) for what in ALWAYS | SWITCHED}


def test_a_machine_that_runs_out_of_disk_is_said_and_never_costs_the_page(page, monkeypatch):
    from tools.dashboard import machine_disk
    monkeypatch.setattr(runtime, "MOCK", False)
    low = {"text": "Attic has 60 GB left on its disk", "tight": False}
    monkeypatch.setattr(machine_disk, "warning", lambda: low)
    assert page.state()["disk"] == low
    monkeypatch.setattr(machine_disk, "warning", lambda: None)
    assert "disk" not in page.state()

    def broken():
        raise OSError("disk full")
    monkeypatch.setattr(machine_disk, "warning", broken)
    assert "disk" not in page.state()


def test_summaries_are_not_offered_without_the_sign_in_they_use(page, monkeypatch):
    monkeypatch.setattr(page_orgs, "set_unattended", lambda o, on: None)
    monkeypatch.setattr(runtime, "summaries_need", lambda: "claude")
    assert page.state()["writer_needs"] == "claude"
    status, said = page("operator", "POST", "unattended", {"org": ORG, "on": True})
    assert (status, said["status"], said["error"]) == (409, "needs_claude", "This needs a Claude sign-in.")
    assert page("operator", "POST", "unattended", {"org": ORG, "on": False})[0] == 200         # off always goes
    monkeypatch.setattr(runtime, "summaries_need", lambda: "")
    assert page.state()["writer_needs"] == ""
    assert page("operator", "POST", "unattended", {"org": ORG, "on": True})[0] == 200


def test_their_own_space_has_nothing_to_switch_on(page):
    assert {o["id"]: o.get("unattended", "left out") for o in page.state()["orgs"]} == {ORG: False, "personal": "left out"}
    status, said = page("operator", "POST", "unattended", {"org": "personal", "on": True})
    assert (status, said["status"]) == (409, "no_projects")


def test_the_need_is_what_the_accounts_say_and_a_failed_look_says_nothing(org, monkeypatch):  # noqa: F811
    """The settings store itself fails, not the function that lists accounts:
    that one can answer "none" to an error."""
    from tools.graph import harness_credentials as hc, ops as graph_ops
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(hc, "_in_container", lambda: False)             # as in the dashboard
    monkeypatch.setattr(runtime, "_NEEDS", [(float("-inf"), "")])
    real, fails, rows, asked = graph_ops.read_set, [True], [], set()

    def read_set(set_id, *a, **k):
        asked.add(set_id)
        if fails[0]:
            raise sqlite3.OperationalError("database is locked")
        return SimpleNamespace(members=rows) if rows and set_id == hc._sets_for(None)[0] else real(set_id, *a, **k)
    monkeypatch.setattr(graph_ops, "read_set", read_set)

    def look():                                         # a minute later
        runtime._NEEDS[0] = (float("-inf"), runtime._NEEDS[0][1])
        return runtime.summaries_need()
    assert look() == "" and runtime._NEEDS[0][0] == float("-inf")       # never read yet: it counts as there, and is looked for again at once
    fails[0] = False
    assert look() == "claude"                                           # read, and there is none
    fails[0] = True
    assert look() == "claude"                                           # as last read
    fails[0] = False
    rows.append(SimpleNamespace(key=hc._prefix("claude") + "acct-1", payload={"label": "Mine"}, id="x"))
    assert look() == ""
    fails[0] = True
    assert look() == ""
    assert asked == {hc._sets_for(None)[0]}                             # whether there is one never opens a secret


def test_one_that_cant_be_read_keeps_its_name(monkeypatch):
    from tools.dashboard import org_identity
    monkeypatch.setattr(runtime, "_FACES", {})
    monkeypatch.setattr(org_identity, "resolve_org_identity", lambda o: {"name": "Garden Club", "color": "#123456"})
    assert runtime._org_face("garden")["name"] == "Garden Club"
    for broken in (lambda o: {"name": o, "color": "#000000"}, lambda o: 1 / 0):
        monkeypatch.setattr(org_identity, "resolve_org_identity", broken)
        assert runtime._org_face("garden") == {"name": "Garden Club", "color": "#123456"}
        assert runtime._org_face("tools")["name"] == "Tools"


# ---- a new person: no session has ever run (state.orgs[].sessions)

@pytest.fixture
def machine(org, tmp_path, monkeypatch):  # noqa: F811
    """A machine with an empty record of sessions, alone in its fleet."""
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_HAD_ONE", set())
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE tmux_sessions (tmux_name TEXT, type TEXT, project TEXT, state TEXT, session_uuid TEXT, jsonl_path TEXT)")
    monkeypatch.setattr(dashboard_db, "get_conn", lambda: conn)
    roster = {"a1": "one"}
    from tools.network import fleet_roster
    monkeypatch.setattr(session_presence, "_active_roster", lambda: roster)
    monkeypatch.setattr(fleet_roster, "load_entries", lambda org=None: list(roster))
    monkeypatch.setattr(session_presence, "session_org", lambda row: row["project"] or None)
    return SimpleNamespace(conn=conn, roster=roster)


def test_never_is_said_only_when_there_was_none(machine):
    never = runtime.never_a_session
    assert never(ORG) and never("personal")
    machine.conn.execute("INSERT INTO tmux_sessions VALUES ('auto-1', 'container', ?, 'ENDED', 'u', NULL)", (ORG,))
    assert not never(ORG) and never("personal")
    machine.conn.execute("INSERT INTO tmux_sessions VALUES ('host-1', 'host', '', 'ACTIVE', NULL, NULL)")          # no organization is their own space
    assert not never("personal")
    machine.conn.execute("DELETE FROM tmux_sessions")
    assert not never(ORG) and not never("personal")                                         # one is enough for good


def test_a_start_that_failed_was_no_session(machine):
    """Who comes to the page without one has often just seen it fail."""
    def row(name, state, uuid=None):
        machine.conn.execute("INSERT INTO tmux_sessions VALUES (?, 'container', '', ?, ?, NULL)", (name, state, uuid))
    never = lambda: runtime.never_a_session("personal")
    row("auto-1", "FAILED")
    row("auto-2", "FAILED")
    assert never() and runtime._HAD_ONE == set()
    row("auto-3", "LAUNCHING")
    assert not never() and runtime._HAD_ONE == set()        # for now: it may fail as well
    for state, none in (("FAILED", True), ("STOPPING", False), ("FAILED", True)):       # the way a failed start goes
        machine.conn.execute("UPDATE tmux_sessions SET state=? WHERE tmux_name='auto-3'", (state,))
        assert never() is none and runtime._HAD_ONE == set(), state
    machine.conn.execute("UPDATE tmux_sessions SET session_uuid='u' WHERE tmux_name='auto-3'")
    assert not never() and runtime._HAD_ONE == {"personal"}  # it ran, and failed later


def test_a_session_of_long_ago_is_found_in_the_store(machine):
    from tools.graph.db import GraphDB
    db = GraphDB(settings_ops._db_path("personal"))
    db.conn.execute("INSERT INTO sources (id, type, platform, title, created_at) VALUES ('s-1', 'session', 'claude', 'x', '2026-03-01T00:00:00Z')")
    db.conn.commit()
    db.close()
    assert not runtime.never_a_session("personal") and runtime.never_a_session(ORG)


def test_what_isnt_known_is_not_never(machine, monkeypatch):
    machine.roster["b2"] = "two"                            # it may have had one there
    assert not runtime.never_a_session("personal")
    del machine.roster["b2"]
    assert runtime.never_a_session("personal")
    from tools.dashboard import session_presence
    from tools.network import fleet_roster
    with monkeypatch.context() as m:
        m.setattr(session_presence, "_active_roster", lambda: None)         # what it says to an error, too
        assert not runtime.never_a_session("personal")
        m.setattr(fleet_roster, "load_entries", lambda org=None: [])        # never joined any other
        assert runtime.never_a_session("personal")
        m.setattr(fleet_roster, "load_entries", lambda org=None: 1 / 0)
        assert not runtime.never_a_session("personal")
    with monkeypatch.context() as m:
        m.setattr(settings_ops, "_open_read", lambda *a: 1 / 0)
        assert not runtime.never_a_session("personal")
    machine.conn.execute("DROP TABLE tmux_sessions")
    assert not runtime.never_a_session("personal")
    assert runtime._HAD_ONE == set()                        # and that is no answer to keep


def test_the_page_says_it_for_each_and_nothing_where_one_has_run(page, monkeypatch):
    monkeypatch.setattr(runtime, "never_a_session", lambda o: o == "personal")
    assert {o["id"]: o.get("sessions", "left out") for o in page.state()["orgs"]} == {ORG: "left out", "personal": "none"}
    page.orgs = page_orgs.Orgs(shown=(ORG,), members=(ORG, "personal"), unattended=(ORG,), unreadable=("busy",))
    monkeypatch.setattr(runtime, "never_a_session", lambda o: False)            # the operator's page, as it was
    monkeypatch.setattr(runtime, "no_project_yet", lambda o: 1 / 0)             # not even asked where summaries are on
    assert all("sessions" not in o and "projects" not in o for o in page.state()["orgs"])


def test_no_project_is_said_only_when_the_board_was_read_and_has_none(machine, page, monkeypatch):
    from tools.dashboard import session_board_settings as board
    from tools.dashboard.dao import dashboard_db
    known = {"auto-1": {"project": ORG}, "host-1": {"project": ""}}
    monkeypatch.setattr(dashboard_db, "get_session", known.get)
    monkeypatch.setattr(board, "local_name", lambda ref: ref.partition("@")[0] if ref.endswith("@here") else None)
    monkeypatch.setattr(runtime, "status_service", lambda: SimpleNamespace(load=lambda o: records.get(o) or {}, mode=lambda: "off"))
    groups, records = [], {}
    monkeypatch.setattr(board, "list_groups", lambda: groups)
    assert runtime.no_project_yet(ORG) and {o["id"]: o.get("projects") for o in page.state()["orgs"]} == {ORG: "none", "personal": None}
    groups.append({"slug": "g", "members": [{"session": "host-1@here"}]})
    assert runtime.no_project_yet(ORG)                      # somebody else's group
    groups.append({"slug": "h", "members": [{"session": "auto-1@here"}]})
    assert not runtime.no_project_yet(ORG)
    groups[:] = [{"slug": "i", "members": [{"session": "auto-9@here"}]}]
    assert not runtime.no_project_yet(ORG)                  # nobody here knows that one
    groups[:] = []
    records[ORG] = {"desk": {"name": "Desk"}}
    assert not runtime.no_project_yet(ORG)                  # on record, though its group has gone
    records.clear()
    monkeypatch.setattr(board, "list_groups", lambda: 1 / 0)
    assert not runtime.no_project_yet(ORG) and "projects" not in page.state()["orgs"][0]


def test_a_page_on_a_card_leaves_the_front_page_as_it_is(page, monkeypatch):
    """Its rows are there before anything shows them, and on a computer whose
    version doesn't know them: the card stands there as the question it is."""
    monkeypatch.setattr(runtime, "page_design", lambda org_name, named, state: {
        "design": "d1", "machine": "alpha", "revision": "r1", "title": "Last screen", "state": "", "places": {"title": "A drill"}})
    monkeypatch.setattr(runtime, "_PAGES", None)
    monkeypatch.setattr(feature_flags, "is_enabled", lambda name, **kw: name == "front_page.page_on_card")
    assert page("s1", "POST", "ask", {**{k: v for k, v in question("s1", "q2").items() if k not in ("options", "default")}, "open": True, "if_nothing": "It stays as it is"})[0] == 200
    page.tick()
    before = page.state()
    assert page("s1", "POST", "ask/q2/page", {"design": "d1"})[0] == 200
    status, said = page("s1", "POST", "ask/q2/page", {"words": {"title": "Until Monday"}})
    assert (status, said["words"]) == (200, {"title": "Until Monday"})
    assert [a["id"] for a in page.state()["orgs"][0]["topics"][0]["asks"] if "page" in a] == ["s1@tag:q2"]
    monkeypatch.setattr(feature_flags, "is_enabled", lambda name, **kw: False)
    after = page.state()
    assert {k: v for k, v in after.items() if k != "generated_at"} == {k: v for k, v in before.items() if k != "generated_at"}
