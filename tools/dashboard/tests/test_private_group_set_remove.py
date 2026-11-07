"""`graph set remove <set_id> <key> --to <group>`: one Settings row inside a
private group is removed by its tombstone revision, written by the member's
dashboard through POST /api/graph/setting with a null payload and ``to``
(graph://bcb3e06d-a57 Q6: the tombstone supersedes the row, whose content
row is deleted and whose entry stays as its marker). Through the real route,
write path and private view, as the operator's dashboard.
"""

from __future__ import annotations

import asyncio
import json

from tools.dashboard import server
from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
from tools.dashboard.tests.test_private_group_ceremonies import ORG, _as, _charter, org  # noqa: F401
from tools.dashboard.tests.test_private_group_delete import _group_rows
from tools.dashboard.tests.test_vault_seal_org_scope import _setting_request
from tools.graph import settings_ops
from tools.graph.schemas.workspace import WORKSPACE_SET_ID
from tools.vault.key_holder import VaultKeyCache

OPERATOR = ApiPrincipal(ApiPrincipalKind.OPERATOR_COOKIE, subject="operator")


def _post(body):
    response = asyncio.run(server.api_graph_setting_create(
        _setting_request(body, principal=OPERATOR, organization=ORG)))
    return response.status_code, json.loads(response.body)


def _live_workspaces(org, group_id):
    view = org.private_view_of(org.actor)
    cache = VaultKeyCache()
    view.recover(cache)
    return {k for (gid, sid, k), row in view.judge(cache).items()
            if gid == group_id and sid == WORKSPACE_SET_ID and row.payload is not None}


def test_a_workspace_inside_a_group_is_removed_by_its_tombstone(org):
    a = org.admit()
    _as(org, a)
    _f, charter, _ = _charter(org, a, [a], name="release")
    for key in ("release-check", "keeper"):
        settings_ops.write_by_key(WORKSPACE_SET_ID, 2, key, {
            "name": key, "image": "autonomy-session-platform"}, org=ORG,
            vault_group_id=charter.group_id)
    assert _live_workspaces(org, charter.group_id) == {"release-check", "keeper"}
    rows_before = _group_rows(org.view, charter.group_id)

    status, body = _post({"set_id": WORKSPACE_SET_ID, "schema_revision": 2,
                          "key": "release-check", "payload": None, "to": charter.group_id})

    assert status == 201, body
    assert _live_workspaces(org, charter.group_id) == {"keeper"}
    # The workspace's row is gone from the pool, not only hidden.
    org.view.refresh()
    gone = rows_before - _group_rows(org.view, charter.group_id)
    assert gone, "the superseded row was deleted"


def test_a_null_payload_without_a_group_is_refused(org):
    a = org.admit()
    _as(org, a)
    status, body = _post({"set_id": WORKSPACE_SET_ID, "schema_revision": 2,
                          "key": "release-check", "payload": None})
    assert status == 400, body


def test_the_cli_posts_the_tombstone_inside_the_group(monkeypatch, capsys):
    import argparse

    from tools.graph import set_cmd

    sent = []

    class Client:
        def add_setting(self, set_id, schema_revision, key, payload, *, to, org, **_kw):
            sent.append((set_id, schema_revision, key, payload, to))
            return "tombstone-id-0001"

    monkeypatch.setattr(set_cmd, "get_client", lambda: Client())
    set_cmd.cmd_set_remove(argparse.Namespace(
        id_parts=[f"{WORKSPACE_SET_ID}#2", "release-check"], to="release", org="autonomy"))
    assert sent == [(WORKSPACE_SET_ID, 2, "release-check", None, "release")]
    assert "release-check" in capsys.readouterr().out
