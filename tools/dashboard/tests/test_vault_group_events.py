"""auto-bwfsh: secret-group events raised as a Central ``vault_seal`` request
and signed in the member's browser (graph://52d41773-fb9 §7.2 flow 9).

The deposit route appends the browser-signed ledger event only when it is
exactly the frozen request; the ledger's fold decides who may make it, and
a group add runs the one provisioning call. ``--to`` / ``group`` resolves a
group id or a unique public name (§12 item 5, decision 8)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import unlock_routes, vault_routes
from tools.dashboard import vault_seal_central as central
from tools.dashboard.approval_service import ApprovalRequestRefused
from tools.dashboard.tests._member_removal_kit import public_charter
from tools.graph import vault_cmd
from tools.network.idkit import KeyPair
from tools.network.idkit.persona import derive_persona
from tools.network.ledger import HLC, Event, LedgerStore, org_ledger_db_path
from tools.network.ledger.events import make_event
from tools.network.ledger.found import found_org_ledger
from tools.network.storagekit import credentials as cm
from tools.network.storagekit import groups
from tools.network.ledger.tests.conftest import NO_RECIPIENT

ORG = "acme"
T0 = 1_700_000_000_000  # in the past: the browser stamps events with the real clock
SEED = bytes(range(32))
REPO_ROOT = Path(__file__).resolve().parents[3]
VECTOR = REPO_ROOT / "tools/dashboard/static/js/ceremony/node/group-event-vector.mjs"


@pytest.fixture
def org(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        res = found_org_ledger(store, org_id=ORG, org_root=KeyPair.generate(),
                               personal_root_seed=SEED, now=T0,
                               org_persona_recipient=NO_RECIPIENT, kem_seed=cm.derive_kem_seed(SEED))
    provisioned: list = []
    monkeypatch.setattr(unlock_routes, "provision_organization_members",
                        lambda slug: provisioned.append(slug) or 0)
    yield SimpleNamespace(genesis_id=res.genesis_id,
                          founder=derive_persona(SEED, res.genesis_id),
                          provisioned=provisioned)
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()


def _heads():
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return list(store.heads())


def _fold():
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return store.fold()


def _charter_frozen(founder, name="Ops", admins=None):
    return {"op": "charter", "org": ORG, "name": name, "description": "the ops keys",
            "admins": admins or [founder.public_hex], "members": []}


def _wire(author, record, tick=1):
    event = make_event(author, groups.ledger_payload(record), _heads(), HLC(T0 + 1000 * tick, 0))
    return event.to_json().decode()


def _charter_wire(author, frozen, tick=1):
    record = public_charter(author, frozen["name"], frozen["admins"], frozen["members"],
                            (T0 + tick, 0), description=frozen["description"])
    return record, _wire(author, record, tick)


def _member_wire(author, charter, op, subject, tick=2):
    record = groups.make_group_event(author, charter, op, subject, (T0 + tick, 0))
    return _wire(author, record, tick)


def _deposit(frozen, body):
    response = asyncio.run(vault_routes._group_deposit(frozen, body))
    return response.status_code, json.loads(response.body)


def _charter(org, name="Ops", tick=1):
    frozen = _charter_frozen(org.founder, name)
    record, wire = _charter_wire(org.founder, frozen, tick)
    status, body = _deposit(frozen, {"event": wire})
    assert status == 201, body
    return record


# ── the deposit route ────────────────────────────────────────────────────


def test_the_sign_step_returns_the_frozen_event_and_the_genesis_id(org):
    frozen = _charter_frozen(org.founder)
    status, body = _deposit(frozen, {})
    assert status == 202
    assert body["sign_group"] == {**frozen, "genesis_id": org.genesis_id}


def test_a_signed_charter_is_appended_and_the_fold_shows_the_group(org):
    record = _charter(org)
    view = _fold().groups[record.group_id]
    assert view.charter.name == "Ops" and view.charter.description == "the ops keys"
    assert org.provisioned == []        # only a group add provisions


def test_an_add_by_an_admin_is_appended_and_provisions(org):
    charter = _charter(org)
    newcomer = KeyPair.generate().public_hex
    frozen = {"op": "add", "org": ORG, "group_id": charter.group_id, "name": "Ops",
              "subject": newcomer}
    status, body = _deposit(frozen, {"event": _member_wire(org.founder, charter, "add", newcomer)})
    assert status == 201, body
    assert org.provisioned == [ORG]
    assert [e.subject for e in _fold().groups[charter.group_id].events] == [newcomer]


def test_an_add_by_a_non_admin_is_refused_with_the_folds_reason(org):
    charter = _charter(org)
    outsider = KeyPair.generate()
    subject = KeyPair.generate().public_hex
    frozen = {"op": "add", "org": ORG, "group_id": charter.group_id, "name": "Ops",
              "subject": subject}
    status, body = _deposit(frozen, {"event": _member_wire(outsider, charter, "add", subject)})
    assert status == 403
    assert body["reason"]
    assert org.provisioned == []


def test_an_event_that_is_not_the_frozen_request_is_refused(org):
    charter = _charter(org)
    asked, signed = KeyPair.generate().public_hex, KeyPair.generate().public_hex
    frozen = {"op": "add", "org": ORG, "group_id": charter.group_id, "name": "Ops",
              "subject": asked}
    status, _body = _deposit(frozen, {"event": _member_wire(org.founder, charter, "add", signed)})
    assert status == 400
    assert org.provisioned == []


# ── the decision ─────────────────────────────────────────────────────────


def test_the_grant_names_the_appended_event_only(org):
    frozen = _charter_frozen(org.founder)
    _record, wire = _charter_wire(org.founder, frozen)
    status, body = _deposit(frozen, {"event": wire})
    assert status == 201
    payload = {"staged": {"v": 1, "group": frozen}}
    assert central._validate_decision(None, payload, {"event_id": body["event_id"]}, True) == {
        "event_id": body["event_id"], "op": "charter"}
    with pytest.raises(ValueError):
        central._validate_decision(None, payload, {"event_id": "0" * 64}, True)


# ── planning: the group a request names ──────────────────────────────────


def _plan(group, monkeypatch):
    monkeypatch.setattr(central, "operator_display_name", lambda: "Dana")
    context = SimpleNamespace(operator_org=ORG, requester_principal_kind="person",
                              requester_org=None, requester_ref={"kind": "person"},
                              approval_id="central-vault-group-0000000001")
    return central.build_request_planner()(context, {"group": group})


def test_an_add_names_its_group_by_a_unique_name_or_by_id(org, monkeypatch):
    charter = _charter(org)
    subject = KeyPair.generate().public_hex
    for to in ("Ops", charter.group_id):
        plan = _plan({"op": "add", "group": to, "subject": subject}, monkeypatch)
        assert plan.staged["group"]["group_id"] == charter.group_id
        assert plan.safe_review["sign_only"] is True


def test_an_ambiguous_name_is_refused_naming_the_groups_ids(org, monkeypatch):
    first, second = _charter(org, tick=1), _charter(org, tick=3)
    with pytest.raises(ApprovalRequestRefused) as info:
        _plan({"op": "add", "group": "Ops", "subject": KeyPair.generate().public_hex},
              monkeypatch)
    assert first.group_id in str(info.value) and second.group_id in str(info.value)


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


# ── the browser module signs what Python verifies ───────────────────────


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_browser_ceremony_signs_a_record_and_event_python_verifies(org):
    frozen = {**_charter_frozen(org.founder), "genesis_id": org.genesis_id}
    env = {**os.environ, "AUTONOMY_PERSONAL_SEED_HEX": SEED.hex(),
           "AUTONOMY_GROUP_FROZEN": json.dumps(frozen),
           "AUTONOMY_LEDGER_HEADS": json.dumps(_heads())}
    proc = subprocess.run(["node", str(VECTOR)], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    wire = json.loads(proc.stdout.strip().splitlines()[-1])["event"]

    event = Event.from_json(wire)
    event.verify_sig()
    assert event.author_key == org.founder.public_hex
    charter = groups.record_from_ledger_payload(event.payload)
    groups.verify_charter(charter)
    assert central.event_matches_group(event, frozen)
    # And the route appends it: the fold accepts the browser's bytes.
    status, body = _deposit({k: v for k, v in frozen.items() if k != "genesis_id"},
                            {"event": wire})
    assert status == 201, body
    assert _fold().groups[charter.group_id].charter.name == "Ops"
