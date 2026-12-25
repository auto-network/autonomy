"""A commit line names the organization it belongs to, a mission's entry the
person as that organization knows them, with two organizations founded the real
way; and what was written before is still known."""
import asyncio
import json

import pytest

from tools.dashboard import server
from tools.dashboard.plugins.mission.entrypoints import api as mission
from tools.dashboard.plugins.summary import overview, projects
from tools.graph import org_ops
from tools.graph.tests.test_persona_record_scope import _found, orgs_env  # noqa: F401

BOTH = ("boatlore", "ember")
PERSONAS: dict[str, str] = {}


@pytest.fixture
def two(orgs_env):  # noqa: F811
    founded = {slug: _found(orgs_env, slug) for slug in BOTH}
    PERSONAS.update({slug: f.founder_persona_pub for slug, f in founded.items()})
    return {slug: f.genesis_id for slug, f in founded.items()}


def _line(monkeypatch, org):
    monkeypatch.setattr(server, "authenticate_session_request", lambda request: (("auto-1", org), None))
    monkeypatch.setattr(server.dashboard_db, "get_session", lambda name: None)
    monkeypatch.setattr(server, "_session_current_turn", lambda path: 7)
    answer = asyncio.run(server.api_session_provenance_stamp(type("Request", (), {"query_params": {}})()))
    return json.loads(answer.body)["trailer"]


@pytest.mark.parametrize("org", BOTH)                       # one of them is the second row, whichever comes first
def test_each_names_its_own(two, monkeypatch, org):
    assert _line(monkeypatch, org) == f"Autonomy-Provenance: autonomy://{two[org]}/auto-1/7"
    assert mission._operator_persona(org) == PERSONAS[org]


@pytest.mark.parametrize("profile", [False, True])
@pytest.mark.parametrize("org", BOTH)
def test_a_missions_entries_show_who_wrote_them(two, monkeypatch, org, profile):
    """The operator by their name, also on entries of before; another member by
    theirs, and never by the operator's."""
    from types import SimpleNamespace
    from tools.dashboard import identity_routes
    from tools.dashboard.plugins.mission import compose
    from tools.graph import ops
    hers = "c" * 64
    rows = {hers: "Carol", **({PERSONAS[org]: "Maya at sea"} if profile else {})}
    real = ops.read_set
    monkeypatch.setattr(ops, "read_set", lambda set_id, **k: [SimpleNamespace(key=key, payload={"display_name": name}) for key, name in rows.items()]
                        if set_id == "autonomy.org.member-profile" else real(set_id, **k))
    monkeypatch.setattr(identity_routes, "_personal_member", lambda: SimpleNamespace(payload={"display_name": "Maya"}))
    shown = {key: who["display_name"] for key, who in compose.load_directory(org).items()}
    mine = "Maya at sea" if profile else "Maya"
    before = server._org_operator_persona(org)
    assert shown == {hers: "Carol", PERSONAS[org]: mine, two[org]: mine, before: mine}
    assert PERSONAS[BOTH[1 - BOTH.index(org)]] not in shown


@pytest.mark.parametrize("org", ["shell", None])
def test_without_a_record_of_it_none_is_named_and_never_another(two, orgs_env, monkeypatch, org):  # noqa: F811
    org_ops.create_org_shell("shell", root=orgs_env.root)
    line = _line(monkeypatch, org)
    assert line == "Autonomy-Provenance: autonomy://operator/auto-1/7"
    assert mission._operator_persona(org) is None and server._org_marks(org) == set()


def test_a_record_that_cannot_be_read_stops_no_commit(two, monkeypatch):
    def breaks(org):
        raise OSError("disk")
    monkeypatch.setattr(org_ops, "own_row_in", breaks)
    assert _line(monkeypatch, "ember").endswith("autonomy://operator/auto-1/7") and mission._operator_persona("ember") is None


@pytest.mark.parametrize("org", BOTH)
def test_commits_of_before_and_from_now_on_are_known_and_a_strangers_not(two, monkeypatch, org):
    before = server._org_operator_persona(org)              # what every line had, whichever organization it was
    assert before in two.values()
    log = {"Before": before, "Now": two[org], "A stranger's": "f" * 64}
    monkeypatch.setattr(projects.subprocess, "run", lambda *a, **k: type("Ran", (), {"stdout": "".join(
        f"{n}" * 40 + f"\x1f2026-12-22T21:00:00+00:00\x1f{subject}\x1fautonomy://{who}/s1/1\x1e\n" for n, (subject, who) in enumerate(log.items()))}))
    marks = server._org_marks(org)
    assert [c["subject"] for c in projects.landed_commits(marks, {"s1"})] == ["Before", "Now"]
    monkeypatch.setattr(overview, "provenance", lambda ref: (log[ref], "s1"))
    monkeypatch.setattr(projects, "SHA_RE", type("Any", (), {"match": staticmethod(lambda ref: True)}))
    assert [overview.who_did("commit", ref, {}, marks) for ref in log] == ["s1", "s1", ""]


def test_who_answers_somebody_is_still_found_under_the_former_key(two):
    """That choice is stored under it, so the function stays as it is."""
    from tools.dashboard.plugins.summary import runtime
    assert {runtime.my_persona(org) for org in BOTH} == {server._org_operator_persona("boatlore")}
