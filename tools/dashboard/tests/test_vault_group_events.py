"""auto-bwfsh: secret-group events raised as a Central ``vault_seal`` request
(graph://52d41773-fb9 §7.2 flow 9): the CLI files the request and the
planner refuses a group that does not exist. Every group is private
(graph://912cc9da-fb3 D1); the deposit route, the browser signing and
the planner over a member's private view are test_private_group_ceremonies.py."""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from tools.dashboard import vault_seal_central as central
from tools.dashboard.approval_service import ApprovalRequestRefused
from tools.graph import vault_cmd
from tools.network.idkit import KeyPair
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger
from tools.network.storagekit import credentials as cm
from tools.network.ledger.tests.conftest import NO_RECIPIENT

ORG = "acme"
T0 = 1_700_000_000_000  # in the past: the browser stamps events with the real clock
SEED = bytes(range(32))


@pytest.fixture
def org(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        found_org_ledger(store, org_id=ORG, org_root=KeyPair.generate(),
                         personal_root_seed=SEED, now=T0,
                         org_persona_recipient=NO_RECIPIENT, kem_seed=cm.derive_kem_seed(SEED))
    yield
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()


# ── planning: the group a request names ──────────────────────────────────


def _plan(group, monkeypatch):
    monkeypatch.setattr(central, "operator_display_name", lambda: "Dana")
    context = SimpleNamespace(operator_org=ORG, requester_principal_kind="person",
                              requester_org=None, requester_ref={"kind": "person"},
                              approval_id="central-vault-group-0000000001")
    return central.build_request_planner()(context, {"group": group})


def test_an_unknown_group_is_refused(org, monkeypatch):
    with pytest.raises(ApprovalRequestRefused, match="no secret group"):
        _plan({"op": "remove", "group": "Nope", "subject": KeyPair.generate().public_hex},
              monkeypatch)


# ── the CLI ──────────────────────────────────────────────────────────────


class _Client:
    def __init__(self):
        self.groups = []

    def request_vault_group(self, group, *, org):
        self.groups.append((group, org))
        return {"pending": True, "approval_id": "central-x"}


def _cli(argv, monkeypatch):
    client = _Client()
    monkeypatch.setattr(vault_cmd, "get_client", lambda: client)
    parser = argparse.ArgumentParser()
    vault_cmd.attach_vault_subparser(parser.add_subparsers(dest="cmd"))
    args = parser.parse_args(["vault", "group", *argv])
    args.func(args)
    return client.groups


def test_group_create_add_and_remove_file_their_requests(monkeypatch, capsys):
    a, m = "a" * 64, "b" * 64
    assert _cli(["create", "Ops", "--org", ORG, "--admin", a, "--member", m,
                 "--description", "keys"], monkeypatch) == [
        ({"op": "charter", "name": "Ops", "description": "keys", "admins": [a],
          "members": [m]}, ORG)]
    assert _cli(["add", "Ops", m, "--org", ORG], monkeypatch) == [
        ({"op": "add", "group": "Ops", "subject": m}, ORG)]
    assert _cli(["remove", "Ops", m, "--org", ORG], monkeypatch) == [
        ({"op": "remove", "group": "Ops", "subject": m}, ORG)]
    assert "central-x" in capsys.readouterr().out
