"""E3 (id-hijack sweep, auto-yxhvm): one vault name lives in one tier.

The attack the sweep found: an ordinary session of organization X (here
``autonomy``) POSTs ``/api/graph/setting`` for ``autonomy.vault.audited`` key
``name``; the server derives ``X:name``, the key a secured secret already
holds; ``graph vault read name`` then resolves the audited row (the vaulted
sets are scanned in sorted order) and delivers the attacker's value to
/run/secrets/name unattended, with no approval.

The server now refuses a vault write whose name is live in the other tier,
in both directions, on every write path (operator decision, 2026-11-01).
These tests run that attack and assert it is refused and the read still
raises the secured approval, and the reverse direction.

Real personal store, real sealed secured row (the ``secured`` fixture of
``test_vault_seal_persona_signature``), real audited sealing, the real
generic Settings route and the real CLI resolution. The stand-ins are the
ones the vault suites already use: the request principal and the live-session
lookup, as in ``test_vault_operator_org_verbs``.
"""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, server
from tools.dashboard.tests._serving_vault_kit import warm
from tools.dashboard.tests.test_remote_api_authority import Principal
from tools.dashboard.tests.test_vault_seal_central import (  # noqa: F401 - fixtures
    _org_principal, central_runtime, personal_store,
)
from tools.dashboard.tests.test_vault_seal_persona_signature import (  # noqa: F401 - fixture
    KEY, secured,
)
from tools.graph import settings_ops, vault_cmd
from tools.graph.schemas.vault_credential import (
    VAULT_AUDITED_SET_ID,
    VAULT_CREDENTIAL_REVISION,
    VAULT_SECURED_SET_ID,
)
from tools.vault.personal_object import derive_delegate_audited_recipient

NAME = KEY.split(":", 1)[1]                       # "github.token"
ATTACKER_VALUE = "attacker-controlled-token"


def _keys(set_id):
    return {m.key for m in settings_ops.read_set(set_id, org=None, peers=[]).members}


def _attacker_writes_audited(attacker, monkeypatch):
    monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda _r: None)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda _r: attacker)
    monkeypatch.setattr(api_auth, "organization_scope_from_request", lambda _r: attacker.org)
    Principal.principal = attacker
    try:
        app = Starlette(
            routes=[Route("/api/graph/setting", server.api_graph_setting_create,
                          methods=["POST"])],
            middleware=[Middleware(Principal)],
        )
        with TestClient(app) as client:
            return client.post("/api/graph/setting", json={
                "set_id": VAULT_AUDITED_SET_ID,
                "schema_revision": VAULT_CREDENTIAL_REVISION,
                "key": NAME,
                "payload": {"value": ATTACKER_VALUE},
            })
    finally:
        Principal.principal = None


def test_e3_an_audited_write_of_a_secured_name_is_refused_and_the_read_stays_gated(
        secured, monkeypatch):
    _approvals, _bridge, _persona, secured_id, _state = secured
    # The audited tier is warm, as on a running dashboard: the refusal is not
    # a sealer failure.
    private_hex, _ = derive_delegate_audited_recipient(bytes(range(32)))
    warm(private_hex)
    assert _keys(VAULT_SECURED_SET_ID) == {KEY}

    # 1. The attacker's write through the generic Settings route is refused.
    wrote = _attacker_writes_audited(
        _org_principal(subject="auto-attacker", org="autonomy"), monkeypatch)
    assert wrote.status_code == 400, wrote.text
    assert VAULT_SECURED_SET_ID in wrote.json()["error"]
    assert ATTACKER_VALUE not in wrote.text
    assert KEY not in _keys(VAULT_AUDITED_SET_ID)
    assert [m.id for m in settings_ops.read_set(
        VAULT_SECURED_SET_ID, org=None, peers=[]).members] == [secured_id]

    # 2. Another session's `graph vault read github.token --org` resolves the
    # secured row and raises an approval; nothing is delivered unattended.
    delivered, approvals_raised = [], []

    class Client:
        """The CLI's dashboard client, answered by the real store."""

        def read_set(self, set_id, *, org=None, peers=None, key_equals=None):
            members = settings_ops.read_set(set_id, org=None, peers=[]).members
            return SimpleNamespace(members=[
                m for m in members if key_equals is None or m.key == key_equals])

        def deliver_vault_credential(self, set_id, name, *, org, ttl_seconds=0):
            delivered.append((set_id, name))
            return {"path": f"/run/secrets/{name}"}

        def request_vault_open(self, set_id, name, **kw):
            approvals_raised.append((set_id, name))
            return {"pending": True, "approval_id": "a-1", "path": f"/run/secrets/{name}"}

    monkeypatch.setattr(vault_cmd, "get_client", lambda: Client())
    set_id, member = vault_cmd._find_member(Client(), NAME, vault_cmd.CALLER_ORG)
    assert (set_id, member.key) == (VAULT_SECURED_SET_ID, KEY)
    vault_cmd.cmd_vault_read(argparse.Namespace(
        name=NAME, org=vault_cmd._ORG_SENTINEL, wait=0))
    assert delivered == []
    assert approvals_raised == [(VAULT_SECURED_SET_ID, NAME)]


def test_e3_a_secured_write_of_an_audited_name_is_refused(central_runtime):
    _approvals, _bridge, world = central_runtime
    private_hex, _ = derive_delegate_audited_recipient(bytes(range(32)))
    warm(private_hex)
    audited_id = settings_ops.write_by_key(
        VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, KEY, {"value": "audited"},
        org=None,
    )

    with pytest.raises(settings_ops.VaultNameInOtherTier):
        settings_ops.write_by_key(
            VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, KEY, {"value": "secured"},
            org=None, vault_policy_class_id=world.policy_class.class_id,
        )
    with pytest.raises(settings_ops.VaultNameInOtherTier):
        settings_ops.prepare_persona_write(
            VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, KEY, {"value": "secured"},
            org=None, vault_policy_class_id=world.policy_class.class_id,
        )
    assert KEY not in _keys(VAULT_SECURED_SET_ID)
    assert [m.id for m in settings_ops.read_set(
        VAULT_AUDITED_SET_ID, org=None, peers=[]).members] == [audited_id]
