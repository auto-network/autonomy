"""A session starts without a key its workspace names, and says so (seen
2026-12-24, two people on two computers: it said nothing)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from agents import session_launcher, workspace_manager
from tools.dashboard import missing_keys, server
from tools.dashboard.dao import dashboard_db
from tools.graph import ops, schemas
from tools.graph.schemas import missing_keys_put_away, vault_definition
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID, VAULT_AUDITED_SET_ID

DOOR, TILL, DESK, SAFE = "library:door.code", "library:till.code", "library:desk.key", "library:safe.key"
#: Who adds it: each member, the organization for all, or nobody has said.
DEFINED = {"door.code": ("Door code", "member"), "till.code": ("Till code", "member"),
           "desk.key": ("Desk key", "organization")}


@pytest.fixture
def world(tmp_path, monkeypatch):
    dashboard_db.init_db(tmp_path / "dashboard.db")
    w = SimpleNamespace(vault=set(), away={})
    monkeypatch.setattr(workspace_manager, "_secret_names", lambda org, entry: (
        {"org": "Tool Library", "secret": DEFINED.get(entry.split(":")[-1], (entry.split(":")[-1],))[0], "entry": entry},
        DEFINED.get(entry.split(":")[-1], ("", ""))[1] == "member"))
    monkeypatch.setattr(vault_definition, "read_definition", lambda org, name: DEFINED.get(name) and {"title": "x"})
    monkeypatch.setattr(session_launcher, "_sealed_to_organization", lambda *a: True)

    real_set, real_key = ops.read_set, ops.read_set_key

    def read_set(set_id, **how):
        if set_id not in (VAULT_AUDITED_SET_ID, ORG_VAULT_AUDITED_SET_ID):
            return real_set(set_id, **how)
        org, more = how.pop("org"), {k: v for k, v in how.items() if k != "peers"}
        assert not more, "naming a key would open it"
        assert org == (None if set_id == VAULT_AUDITED_SET_ID else "library")
        return SimpleNamespace(members=[SimpleNamespace(key=key) for place, key in w.vault if place == org])

    def read_set_key(set_id, key, **how):
        if set_id != missing_keys_put_away.SET_ID:
            return real_key(set_id, key, **how)
        assert how == {"org": "machine", "peers": []}
        return {"payload": w.away[key]} if key in w.away else None

    def upsert(set_id, revision, key, payload, *, org):
        assert org == "machine"
        schemas.validate_payload(set_id, revision, payload)
        w.away[key] = payload
    monkeypatch.setattr(ops, "read_set", read_set)
    monkeypatch.setattr(ops, "read_set_key", read_set_key)
    monkeypatch.setattr(ops, "upsert_by_key", upsert)

    def session(name, *entries, workspace="books", state="ACTIVE"):
        conn = dashboard_db.get_conn()
        conn.execute("INSERT INTO tmux_sessions (tmux_name, type, project, created_at, state) VALUES (?, 'container', ?, 1, ?)",
                     (name, workspace, state))
        conn.commit()
        server._keep_missing_keys(name, SimpleNamespace(graph_project="library", id=workspace),
                                  [{"name": "X", "entry": entry} for entry in entries])
        return dashboard_db.get_session(name)
    w.session = session
    return w


@pytest.mark.parametrize("entries, vault, text, add, again", [
    ([DOOR], (), "Door code is missing here.", ["Add it now"], False),
    ([DOOR, TILL, DOOR], (), "Door code and Till code are missing here.", ["Add Door code", "Add Till code"], False),
    ([DESK], (), "Desk key hasn’t arrived on this computer yet.", [], False),
    ([DOOR, DESK], (), "Door code is missing here. Desk key hasn’t arrived on this computer yet.", ["Add Door code"], False),
    ([SAFE], (), "safe.key is missing here. Somebody who manages Tool Library can add it.", [], False),
    ([DOOR], [(None, DOOR)], "Door code is here now.", [], True),
    ([DESK, TILL], [("library", "desk.key")], "Till code is missing here. Desk key is here now.", ["Add Till code"], True),
])
def test_one_line_says_all_and_offers_only_what_this_person_can_do(world, entries, vault, text, add, again):
    world.vault = set(vault)
    said = missing_keys.told(world.session("auto-1", *entries))
    assert (said["text"], [a["label"] for a in said["add"]], said["again"]) == (text, add, again)


def test_put_away_it_stays_away_for_these_keys_in_this_workspace(world):
    world.session("auto-1", DOOR)
    client = TestClient(server.app)
    assert client.get("/api/session/auto-1").json()["missing_keys"]["add"] == [{"entry": DOOR, "secret": "Door code", "label": "Add it now"}]
    assert client.post("/api/session/auto-1/missing-keys/put-away").status_code == 200
    assert client.get("/api/session/auto-1").json()["missing_keys"] is None
    assert missing_keys.told(world.session("auto-2", DOOR)) is None
    assert missing_keys.told(world.session("auto-3", DOOR, TILL))["text"] == "Till code is missing here."
    assert missing_keys.told(world.session("auto-4", DOOR, workspace="till"))
    missing_keys.put_away(dashboard_db.get_session("auto-3"))
    assert world.away["library:books"] == {"entries": [DOOR, TILL]}
    assert client.post("/api/session/auto-9/missing-keys/put-away").status_code == 404


def test_no_session_puts_it_away_for_the_person(world, monkeypatch):
    world.session("auto-1", DOOR)
    refusal = server.JSONResponse({"error": "no"}, status_code=403)
    monkeypatch.setattr(server.api_auth, "require_global_api_authority", lambda request: refusal)
    assert TestClient(server.app).post("/api/session/auto-1/missing-keys/put-away").status_code == 403
    assert world.away == {}


def test_the_names_are_for_the_person_alone(world, monkeypatch):
    """A private group's keys are named in there: a session of the same
    organization outside the group must not learn that they exist."""
    kinds, auth = server.api_auth.ApiPrincipalKind, server.api_auth
    world.session("auto-1", DOOR)
    client, now = TestClient(server.app), {}
    monkeypatch.setattr(auth, "principal_from_request", lambda request: now["principal"])
    monkeypatch.setattr(server, "_session_hidden_cross_org", lambda *a, **k: False)

    def said(principal):
        now["principal"] = principal
        answer = client.get("/api/session/auto-1")
        assert answer.status_code == 200
        return answer.json()["missing_keys"]
    assert said(auth.ApiPrincipal(kinds.OPERATOR_COOKIE, subject="me"))
    assert said(auth.ApiPrincipal(kinds.REMOTE_MACHINE, subject="my other computer"))
    for principal in (auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-2", org="library"),
                      auth.ApiPrincipal(kinds.ORG_SESSION, subject="auto-1", org="library"),
                      auth.ApiPrincipal(kinds.REMOTE_MEMBER, subject="Bob's computer", org="library")):
        assert said(principal) is None


def test_nothing_is_said_of_a_session_that_is_over_or_lacks_nothing(world):
    world.session("auto-1", DOOR, state="ENDED")
    world.session("auto-2")
    client = TestClient(server.app)
    assert [client.get(f"/api/session/auto-{n}").json()["missing_keys"] for n in (1, 2)] == [None, None]
    # every session may ask for these rows; a private group's names stay out
    assert "door.code" not in str(dashboard_db.get_session_status_rows(live_only=False))
    # started again with the key there, nothing is left of it
    server._keep_missing_keys("auto-1", SimpleNamespace(graph_project="library", id="books"), [])
    assert dashboard_db.missing_keys(dashboard_db.get_session("auto-1")) is None


def test_a_page_never_fails_for_it(world, monkeypatch):
    monkeypatch.setattr(missing_keys, "_told", lambda kept: 1 / 0)
    assert missing_keys.told(world.session("auto-1", DOOR)) is None


def test_a_file_from_the_vault_it_started_without_is_said_like_a_key(world):
    """A file its workspace names and this computer couldn't open is kept the
    same way, and the page says the same sentence with the same button."""
    conn = dashboard_db.get_conn()
    conn.execute("INSERT INTO tmux_sessions (tmux_name, type, project, created_at, state) "
                 "VALUES ('auto-f', 'container', 'books', 1, 'ACTIVE')")
    conn.commit()
    server._keep_missing_keys("auto-f", SimpleNamespace(graph_project="library", id="books"),
                              [{"name": "/etc/door.json", "entry": DOOR, "file": True}])
    said = missing_keys.told(dashboard_db.get_session("auto-f"))
    assert (said["text"], [a["label"] for a in said["add"]]) == ("Door code is missing here.", ["Add it now"])
