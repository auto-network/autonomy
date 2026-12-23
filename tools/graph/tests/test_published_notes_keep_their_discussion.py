"""Publishing a note publishes its text, not the discussion about it.

A peer organization reads the note and how many comments are open. Comments are
never promoted (graph://8cf067e3-ca3). The note's organization, the operator
and host terminals read everything.
"""
from __future__ import annotations

import json

import pytest

from tools.graph import ops
from tools.graph.db import GraphDB


@pytest.fixture
def note(tmp_path, monkeypatch):
    """A published note of beta with an open and an integrated comment, and one
    that alpha wrote about it into its own store."""
    orgs = tmp_path / "data" / "orgs"
    orgs.mkdir(parents=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    for slug, kind in (("alpha", "shared"), ("beta", "shared"), ("gamma", "shared"), ("personal", "personal")):
        GraphDB.create_org_db(slug, type_=kind, path=orgs / f"{slug}.db").close()
    made = ops.create_note("# Plan\n\nThe text.", org="beta", title="Plan")
    note_id = made["source_id"] if "source_id" in made else made["id"]
    ops.add_comment(note_id, "OPEN secret worry", actor="terminal:auto-b", org="beta")
    done = ops.add_comment(note_id, "DONE old worry", actor="terminal:auto-b", org="beta")
    ops.integrate_comment(done["id"], org="beta")
    db = GraphDB(str(orgs / "beta.db"))
    db.conn.execute("UPDATE sources SET publication_state = 'published' WHERE id = ?", (note_id,))
    db.conn.commit()
    db.close()
    for slug in ("alpha", "gamma"):
        db = GraphDB(str(orgs / f"{slug}.db"))
        db.conn.execute("PRAGMA foreign_keys = OFF")
        db.insert_comment(note_id, f"written by {slug}", actor=slug)
        db.conn.commit()
        db.close()
    yield note_id
    GraphDB.close_all_pooled()


def test_a_peer_reads_the_text_and_how_many_are_open(note):
    got = ops.read_source_full(note, org="alpha", max_chars=0)
    assert "The text." in got["entries"][0]["content"]
    assert [c["content"] for c in got["comments"]] == ["written by alpha"]      # its own organization's
    assert got["comments_withheld"] == 2                                        # beta's open one and gamma's
    said = json.dumps(got, default=str)
    assert not any(word in said for word in ("OPEN", "DONE", "auto-b", "written by gamma"))


@pytest.mark.parametrize("org", ["beta", "personal", None])
def test_its_organization_and_the_operator_read_everything(note, org):
    got = ops.read_source_full(note, org=org, max_chars=0)
    assert {"OPEN secret worry", "DONE old worry", "written by alpha"} <= {c["content"] for c in got["comments"]}
    assert "comments_withheld" not in got


@pytest.mark.parametrize("kind, everything", [
    ("OPERATOR_COOKIE", True), ("LOCAL_SESSION", True), ("REMOTE_MACHINE", True),
    ("ORG_SESSION", False), ("REMOTE_MEMBER", False), ("COMPATIBILITY", False)])
@pytest.mark.parametrize("handler", ["api_graph_resolve", "api_source_read"])
def test_who_asks_decides_not_the_selected_organization(note, kind, everything, handler, monkeypatch):
    """The operator's note page sends the organization it has selected; that
    makes the operator no peer."""
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from tools.dashboard import api_auth, server

    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    who = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind[kind], subject="x", org="alpha")

    async def read(request):
        request.state.api_principal, request.state.api_organization = who, "alpha"
        return await getattr(server, handler)(request)
    page = TestClient(Starlette(routes=[Route("/{id}", read)]))
    got = page.get(f"/{note}").json()
    assert "The text." in json.dumps(got)
    assert ("OPEN secret worry" in json.dumps(got)) is everything
    assert got.get("comments_withheld") == (None if everything else 2)
    comment = next(c for c in ops.read_source_full(note, org="beta", max_chars=0)["comments"] if c["content"].startswith("OPEN"))
    if not everything and handler == "api_graph_resolve":
        assert "OPEN" not in page.get(f"/{comment['id']}").text


def test_a_window_of_the_note_keeps_it_too(note):
    got = ops.read_source_full(note, org="alpha", around_turn=1)
    assert "OPEN" not in json.dumps(got, default=str) and got["comments_withheld"] == 2


def test_a_comment_is_not_found_by_its_id_from_outside(note):
    comment = next(c for c in ops.read_source_full(note, org="beta", max_chars=0)["comments"] if c["content"].startswith("OPEN"))
    assert ops.get_comment(comment["id"], org="alpha") is None and ops.get_comment(comment["id"][:4], org="alpha") is None
    assert ops.get_comment(comment["id"], org="beta")["content"] == "OPEN secret worry"


@pytest.mark.parametrize("withheld, own, shown", [
    (2, [], "2 open comments only its organization reads"), (1, [], "1 open comment only its organization reads"),
    (0, [], "10 chars"), (None, [{"integrated": 0}], "1 comments (1 open, 0 integrated)")])
def test_graph_read_says_how_many_are_open(capsys, withheld, own, shown):
    from tools.graph import cli
    cli._print_read_trailer({"type": "note"}, source_chars=10, source_lines=1, turn_count=1, all_comments=own, withheld=withheld)
    out = capsys.readouterr().out
    assert shown in out and (withheld is None or "0 integrated" not in out)
