"""A commit line names the organization it belongs to, with two organizations
founded the real way; and the commits of before are still known on the front
page."""
import asyncio
import json

import pytest

from tools.dashboard import server
from tools.dashboard.plugins.summary import overview, projects
from tools.graph import org_ops
from tools.graph.tests.test_persona_record_scope import _found, orgs_env  # noqa: F401

BOTH = ("boatlore", "ember")


@pytest.fixture
def two(orgs_env):  # noqa: F811
    return {slug: _found(orgs_env, slug).genesis_id for slug in BOTH}


def _line(monkeypatch, org):
    monkeypatch.setattr(server, "authenticate_session_request", lambda request: (("auto-1", org), None))
    monkeypatch.setattr(server.dashboard_db, "get_session", lambda name: None)
    monkeypatch.setattr(server, "_session_current_turn", lambda path: 7)
    answer = asyncio.run(server.api_session_provenance_stamp(type("Request", (), {"query_params": {}})()))
    return json.loads(answer.body)["trailer"]


@pytest.mark.parametrize("org", BOTH)                       # one of them is the second row, whichever comes first
def test_each_names_its_own(two, monkeypatch, org):
    assert _line(monkeypatch, org) == f"Autonomy-Provenance: autonomy://{two[org]}/auto-1/7"


@pytest.mark.parametrize("org", ["shell", None])
def test_without_a_record_of_it_none_is_named_and_never_another(two, orgs_env, monkeypatch, org):  # noqa: F811
    org_ops.create_org_shell("shell", root=orgs_env.root)
    line = _line(monkeypatch, org)
    assert line == "Autonomy-Provenance: autonomy://operator/auto-1/7"
    assert server._org_marks(org) == set()


def test_a_record_that_cannot_be_read_stops_no_commit(two, monkeypatch):
    def breaks(org):
        raise OSError("disk")
    monkeypatch.setattr(org_ops, "own_row_in", breaks)
    assert _line(monkeypatch, "ember").endswith("autonomy://operator/auto-1/7")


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
