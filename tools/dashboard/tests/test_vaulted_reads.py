"""auto-u0q28 rule 1: no settings read route returns a vaulted payload
inline, to any caller -- the operator included. Rows of an ``@vaulted`` set
come back with their metadata and ``payload: null``; a vaulted value leaves
only as a delivery into the caller's ramfs. Writes stay open to agents
(operator ruling 2026-10-02). The launcher opens rows in-process, which is
not a route (tests: agents/tests/test_org_shared_account_launch.py)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from tools.dashboard import restricted_sets, unlock_routes, vaulted_reads
from tools.dashboard.tests.test_remote_api_authority import OPERATOR, Principal, _org
from tools.graph.schemas.harness_account import (
    ORG_HARNESS_ACCOUNT_SET_ID as PUBLIC,
    ORG_HARNESS_CREDENTIAL_SET_ID as SET,
)

ROWS = [{"id": "r1", "set_id": SET, "key": "claude:O1",
         "payload": {"harness": "claude", "access": "at-SECRET"}},
        {"id": "r2", "set_id": PUBLIC, "key": "claude:O1",
         "payload": {"harness": "claude", "account_id": "O1", "alias": "team",
                     "credential_state": "ok"}}]
OTHER = {"id": "r3", "set_id": "autonomy.workspace", "key": "dev", "payload": {"value": "x"}}


def _settings_routes():
    from tools.dashboard import server

    wanted = ("/api/graph/settings/{set_id}", "/api/graph/settings/{set_id}/{key}",
              "/api/graph/settings/{set_id}/{key}/chain", "/api/graph/setting",
              "/api/graph/setting/{id}", "/api/graph/setting/{id}/override")
    return [r for r in server.routes if getattr(r, "path", None) in wanted]


@pytest.fixture
def client(monkeypatch):
    from tools.graph import ops as graph_ops

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    def read_set(set_id, **_k):
        rows = [r for r in ROWS + [OTHER] if r["set_id"] == set_id]
        return SimpleNamespace(
            as_payload=lambda: {"members": rows},
            members=[SimpleNamespace(key=r["key"], to_dict=lambda r=r: r) for r in rows])

    monkeypatch.setattr(graph_ops, "read_set", read_set)
    monkeypatch.setattr(graph_ops, "chain_setting", lambda set_id, key, **_k: {
        "layers": [{"kind": "base", "payload": r["payload"]}
                   for r in ROWS + [OTHER] if r["set_id"] == set_id]})
    writes = []
    monkeypatch.setattr(graph_ops, "add_setting",
                        lambda *a, **k: writes.append(("add", a[0])) or "new-id")
    monkeypatch.setattr(graph_ops, "override_setting",
                        lambda target, *a, **k: writes.append(("override", target)) or "o-id")
    monkeypatch.setattr(graph_ops, "remove_setting",
                        lambda target, **k: writes.append(("remove", target)))
    monkeypatch.setattr(graph_ops, "get_setting", lambda sid, **_k: SimpleNamespace(
        set_id={"r1": SET, "r2": PUBLIC}.get(sid, "autonomy.workspace"),
        to_dict=lambda: next(r for r in ROWS + [OTHER] if r["id"] == sid)))
    app = Starlette(routes=_settings_routes(), middleware=[Middleware(Principal)])
    with TestClient(app) as c:
        c.writes = writes
        yield c
    Principal.principal = None


def _as(principal):
    Principal.principal = principal


@pytest.mark.parametrize("principal", [_org("acme"), OPERATOR],
                         ids=["org session", "operator"])
def test_no_caller_reads_a_vaulted_payload_on_any_settings_route(client, principal):
    _as(principal)
    replies = [
        client.get(f"/api/graph/settings/{SET}"),
        client.get(f"/api/graph/settings/{SET}/claude:O1"),
        client.get(f"/api/graph/settings/{SET}/claude:O1/chain"),
        client.get("/api/graph/setting/r1"),
    ]
    for reply in replies:
        assert reply.status_code == 200, reply.text
        assert "at-SECRET" not in reply.text
    [row] = replies[0].json()["members"]
    assert row["payload"] is None and row["key"] == "claude:O1"     # metadata stays
    assert replies[1].json()["payload"] is None
    [public] = client.get(f"/api/graph/settings/{PUBLIC}").json()["members"]
    assert public["payload"]["alias"] == "team"     # naming parts are public
    # Other sets are untouched.
    assert client.get("/api/graph/settings/autonomy.workspace").json()["members"][0][
        "payload"] == {"value": "x"}


def test_every_vaulted_set_is_withheld_and_no_other():
    from tools.graph import schemas

    for set_id in schemas.list_registered_set_ids():
        row = {"set_id": set_id, "key": "k", "payload": {"value": "P"}}
        out = vaulted_reads.withhold({"members": [row]})["members"][0]
        vaulted = schemas.declared_vault_tier(set_id) is not None
        assert (out["payload"] is None) == vaulted, set_id


@pytest.mark.parametrize("method, path, body, expected", [
    ("POST", "/api/graph/setting", {"set_id": SET, "schema_revision": 1, "key": "claude:O1",
                                    "payload": {"harness": "claude", "access": "x"}},
     None),
    ("DELETE", "/api/graph/setting/r1", None, ("remove", "r1")),
])
def test_a_session_may_add_replace_or_remove_a_shared_account(client, method, path, body,
                                                                expected):
    """Operator ruling 2026-10-02: agents may write the set."""
    _as(_org("acme"))
    response = client.request(method, path, json=body)
    assert response.status_code != 403 and "operator-only-set" not in response.text
    if expected is not None:     # creating a vaulted row needs a warm vault here
        assert client.writes == [expected]


def test_redaction_hides_the_credential_and_leaves_the_public_row():
    out = restricted_sets.redact({"members": ROWS})
    assert out["members"][0]["payload"] == {"value": "[redacted]"}
    assert out["members"][1]["payload"]["alias"] == "team"


def test_a_field_merely_named_set_id_does_not_break_withholding():
    schema_row = {"id": "s1", "set_id": "autonomy.schema", "key": "dashboard.plugin-owned-setting#1",
                  "payload": {"type": "object", "properties": {
                      "set_id": {"description": "set_id of the owned Setting", "type": "string"}}}}
    out = vaulted_reads.withhold({"members": [schema_row, ROWS[0]]})
    assert out["members"][0] == schema_row
    assert out["members"][1]["payload"] is None


def test_a_field_merely_named_set_id_does_not_break_the_read():
    """A JSON schema's properties include a field called set_id whose value is
    a dict (the stored autonomy.schema row dashboard.plugin-owned-setting#1).
    Looking that dict up raised TypeError and turned every agent's read of the
    schema set into a 500 (16 times on SJC-2, 2026-10-03/04). It must pass
    through untouched, and restricted rows beside it must still be redacted."""
    schema_row = {"id": "s1", "set_id": "autonomy.schema", "key": "dashboard.plugin-owned-setting#1",
                  "payload": {"type": "object", "properties": {
                      "set_id": {"description": "set_id of the owned Setting", "type": "string"}}}}
    out = restricted_sets.redact({"members": [schema_row, ROWS[0]]})
    assert out["members"][0] == schema_row
    assert out["members"][1]["payload"] == {"value": "[redacted]"}
