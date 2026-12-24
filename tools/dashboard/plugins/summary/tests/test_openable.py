"""A link on a card is looked at before the card takes it (openable.py)."""
import asyncio
from types import SimpleNamespace

import pytest

from tools.dashboard import remote_api, server, session_address
from tools.dashboard.plugins.summary import openable, runtime
from tools.dashboard.plugins.summary.tests.test_several_orgs import ORG, org, page, question  # noqa: F401 — the signed page and its sessions

THERE = {"file": lambda o, s, p: p == "plan.png", "attachment": lambda o, a: a.startswith("aaaa"), "page": lambda o, p: not p.startswith("/nowhere"),
         "note": lambda o, n: n == "n1", "task": lambda o, t: t == "t-1", "session": lambda o, s: s == "s1@alpha", "design": lambda o, d, q: d.startswith("dddd") and q == "machine=alpha"}


@pytest.mark.parametrize("href", ["/api/session/s1@alpha/output/plan.png", "/api/attachment/aaaa1111", "/graph/n1", "/graph/n1@2", "/bead/t-1", "/session/s1@alpha",
                                  "/design/dddd1111?machine=alpha", "/present/dddd1111/3?machine=alpha", "/sessions", "/mission/x#view=ops", "/", "https://example.org/a.png"])
def test_what_opens_is_taken(href):
    assert openable.trouble("o", href, THERE) == ""


@pytest.mark.parametrize("href, why", [
    ("/api/session/s1/output/gone.png", "no such file"), ("/api/attachment/bbbb1111", "no such attachment"), ("/api/summary/state", "leads to data"), ("/static/app.js", "leads to data"),
    ("/pages/beads", "leads to data"), ("/nowhere", "no such page"), ("/graph/n2", "no such note"), ("/bead/t-2", "no such task"), ("/session/s9", "no such session"),
    ("/design/eeee1111", "no such design"), ("https://localhost:8080/x", "only this machine"), ("https://dashboard:8080/x", "only this machine"), ("https://127.0.0.1/x", "only this machine")])
def test_what_does_not_open_is_refused_with_what_to_do(href, why):
    said = openable.trouble("o", href, THERE)
    assert why in said and "--design" in said and "\n" not in said


@pytest.mark.parametrize("how", ["away", "unknown"])
def test_a_machine_that_is_away_refuses_nothing(how):
    def look(*_a):
        if how == "away":
            raise TimeoutError
        return None
    for href in ("/api/session/s1@beta/output/plan.png", "/api/attachment/aaaa1111", "/graph/n9", "/bead/t-9", "/session/s9", "/design/eeee1111"):
        assert openable.trouble("o", href, {**{k: look for k in THERE}, "page": lambda o, p: True}) == "", href


def test_the_pages_are_the_dashboards_own_routes():
    for path in ("/", "/summary", "/sessions", "/graph/abc", "/session/s1", "/bead/x", "/design/x", "/present/x", "/tokens"):
        assert runtime._page_there("o", path), path
    assert not runtime._page_there("o", "/nowhere") and not runtime._page_there("o", "/graphs/abc")


@pytest.fixture
def files(monkeypatch):
    """This machine is alpha; beta has s2's file and answers as *beta* says."""
    e = SimpleNamespace(beta={"status": 200}, asked=[], silent=[])
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(runtime, "session_is_of", lambda o, name: name == "auto-1201-000001")
    monkeypatch.setattr(runtime, "_run", lambda coro, timeout=0: asyncio.run(coro))
    monkeypatch.setattr(server, "_resolve_session_output", lambda name, path: "x" if path == "here.png" else None)

    async def locate(ref, **_kw):
        there = [SimpleNamespace(here=False, machine_pub="pub-beta")] if ref.startswith("auto-1201-000002") else []
        return SimpleNamespace(places=there, unanswered=e.silent)

    async def call(target, method, path, **kw):
        e.asked.append((target, method, path, kw["acting_org"]))
        if e.beta is None:
            return {"ok": False, "refusal": "unreachable"}, None

        async def cancel():
            e.asked.append("cancelled")
        return {"ok": True, "result": dict(e.beta)}, SimpleNamespace(cancel=cancel)
    monkeypatch.setattr(session_address, "locate", locate)
    monkeypatch.setattr(remote_api, "call", call)
    return e


def test_a_file_is_looked_for_where_its_session_ran(files):
    assert runtime._file_there("o", "auto-1201-000001@alpha", "here.png") is True and not files.asked
    assert runtime._file_there("o", "auto-1201-000003", "here.png") is False                       # another organization's session on this machine
    assert runtime._file_there("o", "auto-1201-000002@beta", "a b/plan.png") is True
    assert files.asked == [((remote_api.FLEET, "pub-beta"), "GET", "/api/session/auto-1201-000002/output/a%20b/plan.png", "o"), "cancelled"]
    files.beta = {"status": 404}
    assert runtime._file_there("o", "auto-1201-000002", "plan.png") is False
    files.beta = None
    assert runtime._file_there("o", "auto-1201-000002", "plan.png") is None                        # beta is away
    assert runtime._file_there("o", "auto-1201-000009", "plan.png") is False
    files.silent = ["beta"]
    assert runtime._file_there("o", "auto-1201-000009", "plan.png") is None                        # nobody has it, but one didn't answer
    assert runtime._file_there("o", "auto-1201-000001", "../secret") is False and runtime._file_there("o", "a*", "x") is False


def test_a_question_and_a_report_with_such_a_link_are_refused_and_nothing_is_written(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "_file_there", lambda o, s, p: p == "plan.png")
    ask = {**question("s1", "plan"), "link": {"label": "See the plan", "href": "/api/session/s1/output/gone.png"}}
    status, said = page("s1", "POST", "ask", ask)
    assert status == 400 and "no such file" in said["error"] and "s1@tag:plan" not in [k for k, _r in runtime.ask_service().view(ORG)]
    assert page("s1", "POST", "ask", {**ask, "link": {"label": "See the plan", "href": "/api/session/s1/output/plan.png"}})[0] == 200
    assert page("operator", "POST", "answer", {"ask": "s1@tag:q1", "option": "yes", "org": ORG})[0] == 200
    before = dict(runtime.ask_service().view(ORG))["s1@tag:q1"]
    words = {"headline": "The first half stands", "detail": "The left half of the desk is built and holds. The right half follows on Monday."}
    status, said = page("s1", "POST", "ask/q1/progress", {**words, "step": 1, "link": {"label": "See it", "href": "/api/summary/state"}})
    assert status == 400 and "leads to data" in said["error"] and dict(runtime.ask_service().view(ORG))["s1@tag:q1"] == before
    assert page("s1", "POST", "ask/q1/progress", {**words, "step": 1, "link": {"label": "See it", "href": "https://example.org/desk"}})[0] == 200
