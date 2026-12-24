"""What the Sessions page is told of other members' sessions: whose, title,
assistant, whether it runs, and nothing that opens one."""

from types import SimpleNamespace

import pytest

from tools.dashboard import fleet_machines, member_message_client, session_presence, session_visibility

ME, CAROL, STRANGER = "a" * 64, "c" * 64, "d" * 64


def _row(name, persona, **more):
    return {"tmux_name": name, "machine_pub": "9" * 64, "machine": "9" * 12, "persona_pub": persona, "local": False,
            "reachable": True, "state": "ACTIVE", "since": 100, "label": name, "harness": "claude", **more}


@pytest.fixture
def lists(monkeypatch):
    found = {}

    def read(org):
        if isinstance(found[org], Exception):
            raise found[org]
        return found[org]
    monkeypatch.setattr(session_presence, "org_sinks", lambda: [SimpleNamespace(org=o) for o in found])
    monkeypatch.setattr(session_presence, "read_org_presence", read)
    monkeypatch.setattr(session_visibility, "own_personas", lambda org: frozenset({ME}))
    monkeypatch.setattr(member_message_client, "member_label",
                        lambda org, persona: "Carol" if persona == CAROL else persona[:12])
    return found


def test_only_other_members_sessions_on_their_computers_are_listed(lists):
    lists["harbour"] = [_row("mine-elsewhere", ME), _row("carols-here", CAROL, local=True), _row("pelican", CAROL)]
    [row] = fleet_machines.member_rows()
    assert (row["label"], row["member"], row["org"], row["harness"], row["state"], row["reachable"]) == (
        "pelican", "Carol", "harbour", "claude", "ACTIVE", True)


def test_a_row_carries_no_address_and_no_key(lists):
    lists["harbour"] = [_row("auto-0101-101010", CAROL, label="Pelican")]
    [row] = fleet_machines.member_rows()
    assert set(row) == {"id", "org", "member", "label", "harness", "state", "started_at", "reachable"}
    said = repr(row)
    assert "auto-0101-101010" not in said and "9" * 12 not in said and CAROL[:12] not in said


def test_a_member_without_a_known_name_comes_last_and_unnamed(lists):
    lists["harbour"] = [_row("x", STRANGER, since=900), _row("old", CAROL, since=1), _row("new", CAROL, since=2)]
    assert [(r["member"], r["label"]) for r in fleet_machines.member_rows()] == [("Carol", "new"), ("Carol", "old"), ("", "x")]


def test_one_organization_that_cannot_be_read_hides_no_other(lists):
    lists["broken"], lists["harbour"] = RuntimeError("busy"), [_row("pelican", CAROL, reachable=False)]
    assert [(r["label"], r["reachable"]) for r in fleet_machines.member_rows()] == [("pelican", False)]


def test_the_route_is_the_operators_alone(test_app, monkeypatch):
    from starlette.responses import JSONResponse
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth
    monkeypatch.setattr(fleet_machines, "member_rows", lambda: [{"id": "1"}])
    with TestClient(test_app) as client:
        assert client.get("/api/sessions/members").json() == {"sessions": [{"id": "1"}]}
        monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: JSONResponse({}, status_code=403))
        assert client.get("/api/sessions/members").status_code == 403
