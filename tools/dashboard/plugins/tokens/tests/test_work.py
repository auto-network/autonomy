"""What a kind of background work was busy with: from the starts, across machines."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agents import dispatch_db, use_gate
from tools.dashboard import api_auth
from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.tokens import work
from tools.dashboard.plugins.tokens.entrypoints import api
from tools.dashboard.plugins.tokens.tests.test_api import _request
from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.tests.test_ops_writes import orgs_root  # noqa: F401 -- the fixture

T0, DAY, USE, PUB = 1_800_000_000.0, 86400, "document.review", "aa11" * 16


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    dispatch_db.init_db()
    monkeypatch.setattr(use_gate, "_setting", lambda *a: None)
    rows = {"seedlings": {}}
    monkeypatch.setattr(runtime, "document_reviews", lambda: SimpleNamespace(store=SimpleNamespace(rows=lambda org: list(rows[org].items()))))
    monkeypatch.setattr(ops, "get_source", lambda ref, *, org=None: {"title": {"n1": "Lending rules", "n2": "Seed list"}.get(ref, "")})
    return SimpleNamespace(rows=rows, start=lambda at, trigger="", use=USE, org="seedlings": use_gate.admit(
        use, org=org, kind="call", trigger=trigger, now=at))


def test_starts_are_counted_for_each_document_and_day(world):
    for at, trigger in ((T0 - 1, "note:n1"), (T0, "note:n1"), (T0 + 60, "note:n1"), (T0 + 90, "note:n2"), (T0 + 95, ""), (T0 + DAY, "note:n2")):
        assert world.start(at, trigger).allowed
    here = work.local(USE, since=T0, until=T0 + DAY)
    assert here == {"things": [{"org": "seedlings", "kind": "note", "id": "n1", "n": 2, "last": T0 + 60},
                               {"org": "seedlings", "kind": "note", "id": "n2", "n": 1, "last": T0 + 90}], "unsaid": 1}


def test_machines_are_added_up_and_named_with_what_was_found(world):
    world.rows["seedlings"] = {"n1": {"state": "read", "at": T0 + 9 * DAY, "lists": [], "findings": [{}, {}]}}
    one = {"things": [{"org": "seedlings", "kind": "note", "id": "n1", "n": 2, "last": T0 + 60}], "unsaid": 0}
    two = {"things": [{"org": "seedlings", "kind": "note", "id": "n1", "n": 1, "last": T0 + 70}], "unsaid": 3}
    got = work.build(USE, [one, two], orgs=["seedlings"], since=T0, until=T0 + DAY)
    assert got == {"things": [{"org": "seedlings", "kind": "note", "id": "n1", "n": 3, "last": T0 + 70, "label": "Lending rules", "found": 2}],
                   "more": 0, "unsaid": 3}


def test_documents_read_before_starts_said_so_are_known_by_their_own_rows(world):
    world.rows["seedlings"] = {"n1": {"state": "read", "at": T0 + 9 * DAY, "lists": [T0 + 5, T0 + 9], "findings": [{}]},
                               "n2": {"state": "read", "at": T0 - 5, "lists": [], "findings": []},
                               "n3": {"state": "failed", "at": T0 + 5, "findings": []}}
    got = work.build(USE, [{"things": [], "unsaid": 4}], orgs=["seedlings"], since=T0, until=T0 + DAY)
    assert [(t["id"], t["n"], t["last"], t["found"]) for t in got["things"]] == [("n1", None, T0 + 9, 1)] and got["unsaid"] == 4


def test_a_session_is_named_with_its_machine(world):
    world.start(T0, "session:auto-1", use="summary.page")
    thing, = work.local("summary.page", since=T0, until=T0 + 1, machine_pub=PUB)["things"]
    assert thing["kind"] == "session" and thing["id"] == f"auto-1@{PUB}"


def test_a_long_list_is_cut_and_says_so(world, monkeypatch):
    monkeypatch.setattr(work, "MOST", 1)
    things = [{"org": "seedlings", "kind": "note", "id": n, "n": 1, "last": T0 + i} for i, n in enumerate(("n1", "n2"))]
    got = work.build(USE, [{"things": things, "unsaid": 0}], orgs=[], since=T0, until=T0 + DAY)
    assert [t["id"] for t in got["things"]] == ["n2"] and got["more"] == 1


@pytest.mark.parametrize("route", [api.get_work, api.get_work_local])
def test_only_the_operator_reads_it_and_only_a_real_window(world, monkeypatch, route):
    session = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="seedlings")
    operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
    monkeypatch.setattr(api, "principal_from_request", lambda request: session)
    assert asyncio.run(route(_request(b"use=document.review&since=0&until=9"))).status_code == 403
    monkeypatch.setattr(api, "principal_from_request", lambda request: operator)
    for query in (b"", b"use=document.review&since=9&until=1", b"use=document.review&since=nan&until=1", b"use=a%20b&since=0&until=9", b"use=x&since=0&until=99999999"):
        assert asyncio.run(route(_request(query))).status_code == 400, query


def test_a_machine_that_does_not_answer_is_named(world, monkeypatch):
    monkeypatch.setattr(api, "_refuse_unless_operator", lambda request: None)
    monkeypatch.setattr(api, "_uses", lambda: ([{"org": "seedlings", "use": USE}], {}))

    async def machines():
        return [{"machine_pub": PUB, "local": True, "label": "Desk"}, {"machine_pub": "bb", "local": False, "label": "Home"}]

    async def peer(machine, path, params):
        assert path == "/api/tokens/work/local" and params["use"] == USE
        return {**machine, "data": None, "error": "timed out"}
    monkeypatch.setattr(api, "_machines", machines)
    monkeypatch.setattr(api, "_ask_peer", peer)
    world.start(T0 + 1, "note:n1")
    got = json.loads(asyncio.run(api.get_work(_request(f"use={USE}&since={T0}&until={T0 + DAY}".encode()))).body)
    assert got["missing"] == ["Home"] and [t["label"] for t in got["things"]] == ["Lending rules"]


def test_a_review_written_by_the_dashboard_is_found_with_its_documents_title(orgs_root, monkeypatch):  # noqa: F811
    """The real store of the reviews and the real graph."""
    GraphDB.create_org_db("personal", type_="personal").close()
    monkeypatch.setattr(runtime, "_DOCUMENT_REVIEWS", None)
    note = ops.create_note("# Lending rules\n\nOverdue tools come back first.")["id"]
    runtime.document_reviews().store.write("personal", note, {
        "text": "x", "state": "read", "at": T0 + 3, "failures": 0, "lists": [], "on_card": [],
        "findings": [{"n": 1, "quote": "Overdue tools come back first.", "rule": 3, "instead": ""}]})
    thing, = work.build(USE, [{"things": [], "unsaid": 1}], orgs=["personal"], since=T0, until=T0 + DAY)["things"]
    assert thing["id"] == note and "Lending rules" in thing["label"] and (thing["n"], thing["found"]) == (None, 1)
