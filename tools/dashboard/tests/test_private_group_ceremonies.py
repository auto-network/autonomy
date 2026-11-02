"""Private group ceremonies through Central (L2).

Bead B6 (auto-99oc2), design of record graph://912cc9da-fb3 §2a, §2c, §2d
item 4. A charter, add or remove of a PRIVATE group is planned on the
member's augmented fold, signed in the member's browser with the parents
the sign step hands out (the organization's heads and the group's), sealed
into the envelope pool by the deposit route and validated against the
member's view; the organization ledger never carries it. A removal adopts
the departed signer's rows: audited ones by the dashboard, secured ones in
the remover's browser through the private-adopt route.

Each member acts through their own dashboard (``LifecycleOrg``): the real
deposit route, planner, decision validator, revoke route and the browser's
own modules under node.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import urllib.request
from contextlib import closing
from types import SimpleNamespace

import pytest

from tools.dashboard.approval_service import ApprovalRequestRefused
from tools.dashboard import member_directory, network_routes, org_identity, unlock_routes
from tools.dashboard import vault_routes
from tools.dashboard import vault_seal_central as central
from tools.graph import org_ops, settings_ops, vault_cmd
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID, ORG_VAULT_SECURED_SET_ID
from tools.network.ledger import HLC, Event, LedgerStore, org_ledger_db_path
from tools.network.ledger.events import make_event
from tools.network.storagekit import groups, private_pool
from tools.vault.db_content_store import vault_db_path_for
from tools.vault.tests.org_vault_harness import _REPO, ORG, LifecycleOrg

VECTOR = _REPO / "tools/dashboard/static/js/ceremony/node/group-event-vector.mjs"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    # Every dashboard provisions through the real call, over its own cache.
    monkeypatch.setattr(unlock_routes, "_fold_for", lambda slug: _seams(world))
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


def _seams(world):
    from tools.vault.tests.org_vault_harness import _ledger_provider

    return _ledger_provider(world)(ORG_VAULT_AUDITED_SET_ID, ORG)


def _as(org, persona):
    """*persona*'s dashboard, its key cache the one the routes read."""
    org.act_as(persona)
    org._monkeypatch.setitem(unlock_routes._VAULT_CACHE, "cache", org.cache)


# ── the ceremony, as the browser and the deposit route run it ───────────


def _deposit(frozen, body):
    response = asyncio.run(vault_routes._group_deposit(frozen, body))
    return response.status_code, json.loads(response.body)


def _sign_step(frozen):
    status, body = _deposit(frozen, {})
    assert status == 202, body
    return body["sign_group"]


def _event(author, record, parents, org):
    return make_event(author, groups.ledger_payload(record), parents, HLC(org.sim.next_ts(), 0))


def _charter_frozen(admin, members, name="quokka-crew", description="the crew's keys"):
    return {"op": "charter", "org": ORG, "name": name, "description": description,
            "admins": [admin.public_hex], "members": [m.public_hex for m in members],
            "visibility": "private"}


def _charter(org, admin, members, **named):
    """*admin* (acting) charters a private group through the ceremony."""
    frozen = _charter_frozen(admin, members, **named)
    signing = _sign_step(frozen)
    record = groups.create_charter(admin, frozen["name"], frozen["admins"], frozen["members"],
                                   (org.sim.next_ts(), 0), description=frozen["description"])
    event = _event(admin, record, signing["parents"], org)
    status, body = _deposit(frozen, {"event": event.to_json().decode()})
    assert status == 201, body
    return frozen, record, body["event_id"]


def _change_frozen(charter, op, subject):
    return {"op": op, "org": ORG, "group_id": charter.group_id, "name": charter.name,
            "subject": subject.public_hex, "visibility": "private"}


def _change(org, author, charter, op, subject, *, parents=None):
    frozen = _change_frozen(charter, op, subject)
    parents = _sign_step(frozen)["parents"] if parents is None else parents
    record = groups.make_group_event(author, charter, op, subject.public_hex,
                                     (org.sim.next_ts(), 0))
    event = _event(author, record, parents, org)
    status, body = _deposit(frozen, {"event": event.to_json().decode()})
    return frozen, status, body


def _ledger_ids():
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return set(store.ledger.all_ids())


def _org_db_bytes():
    with open(org_ledger_db_path(ORG), "rb") as handle:
        return handle.read()


def _pool_count():
    with closing(sqlite3.connect(vault_db_path_for(ORG))) as conn:
        return len(private_pool.rows(conn))


def _grant(frozen, event_id):
    return central._validate_decision(None, {"staged": {"v": 1, "group": frozen}},
                                      {"event_id": event_id}, True)


def test_a_private_charter_is_sealed_into_the_pool_never_the_ledger(org):
    """T1: the signed charter becomes pool rows; the ledger gains no event and
    the organization's store holds neither the group's name nor its event
    id; the member's augmented fold carries the group, and the grant
    validates against the view."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    ledger, pool = _ledger_ids(), _pool_count()

    frozen, charter, event_id = _charter(org, a, [a, b])

    assert _ledger_ids() == ledger
    assert _pool_count() > pool
    raw = _org_db_bytes()
    for text in ("quokka-crew", "the crew's keys", event_id, charter.group_id):
        assert text.encode() not in raw, text
    assert org.view.seams()[0].groups[charter.group_id].charter.visibility == "private"
    assert org.private_view_of(b).seams()[0].groups[charter.group_id].charter.name == \
        "quokka-crew"
    assert _grant(frozen, event_id) == {"event_id": event_id, "op": "charter"}


def test_the_sign_step_hands_out_the_org_and_group_heads(org):
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, charter_event = _charter(org, a, [a])
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        org_heads = set(store.heads())
    signing = _sign_step(_change_frozen(charter, "add", b))
    assert set(signing["parents"]) == org_heads | {charter_event}
    assert signing["genesis_id"] == org.gen and signing["visibility"] == "private"
    # A charter cites the organization's heads only.
    assert set(_sign_step(_charter_frozen(a, [a], name="other"))["parents"]) == org_heads


def test_an_add_then_a_remove_of_a_private_group(org):
    """T2: an add is sealed into the pool and provisions the newcomer (they
    open the group's rows); a remove adopts the audited rows its subject
    signed that this dashboard accepted before. The ledger never changes."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a])
    ledger = _ledger_ids()
    org.write_audited("before-b", "v0", group=charter.group_id)

    frozen, status, body = _change(org, a, charter, "add", b)
    assert status == 201, body
    assert _grant(frozen, body["event_id"])["op"] == "add"
    assert b.public_hex in org.view.seams()[0].group_members(charter.group_id)
    assert org.reads_group(b, "before-b") == "v0", "the add provisioned the newcomer"

    _as(org, b)
    org.write_audited("by-b", "b-1", group=charter.group_id)
    _as(org, a)
    assert org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID, "by-b") is not None  # accepted

    frozen, status, body = _change(org, a, charter, "remove", b)
    assert status == 201, body
    assert _grant(frozen, body["event_id"])["op"] == "remove"
    live = org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID, "by-b")
    assert live is not None and live.value()["value"] == "b-1"
    assert live.signing_key == org.principals[a.public_hex]["delegate"].public_hex
    assert org.reads_group(a, "by-b") == "b-1"
    assert org.reads_group(b, "by-b") is None
    assert _ledger_ids() == ledger


def test_stale_parents_are_refused_and_nothing_is_written(org):
    """T5: an event citing parents other than the sign step's (here, the
    organization's heads without the group's) is a 409 the browser retries."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a])
    pool = _pool_count()
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        org_heads = list(store.heads())
    _frozen, status, body = _change(org, a, charter, "add", b, parents=org_heads)
    assert status == 409, body
    assert _pool_count() == pool


def test_an_unauthorized_change_is_refused_with_the_folds_reason(org):
    """T5: a member who is not the group's admin cannot add; the fold's
    reason comes back and the pool gains no row."""
    a, b, c = org.admit(), org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a, b])
    _as(org, b)
    pool = _pool_count()
    _frozen, status, body = _change(org, b, charter, "add", c)
    assert status == 403, body
    assert body["reason"]
    assert _pool_count() == pool


def test_an_event_that_is_not_the_frozen_request_is_refused(org):
    """The deposit keeps only exactly the frozen request: an add of another
    subject, signed at the handed-out parents, is a 400 and the pool gains
    no row."""
    a, b, c = org.admit(), org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a])
    frozen = _change_frozen(charter, "add", b)
    signing = _sign_step(frozen)
    record = groups.make_group_event(a, charter, "add", c.public_hex, (org.sim.next_ts(), 0))
    pool = _pool_count()
    status, _body = _deposit(frozen, {"event": _event(a, record, signing["parents"], org)
                                      .to_json().decode()})
    assert status == 400
    assert _pool_count() == pool
    assert c.public_hex not in org.view.seams()[0].group_members(charter.group_id)


def test_the_grant_is_refused_for_an_event_outside_the_view(org):
    """T4: a private request validates only against the member's view: not a
    different event of the group, not an unknown id, not a ledger event."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    frozen, _charter_record, charter_event = _charter(org, a, [a])
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        ledger_event = sorted(store.heads())[0]
    for event_id in (ledger_event, "0" * 64):
        with pytest.raises(ValueError):
            _grant(frozen, event_id)
    other, _, _ = _charter(org, a, [a, b], name="other-crew")
    with pytest.raises(ValueError):
        _grant(other, charter_event)
    # A dashboard with no view validates nothing private.
    org._monkeypatch.setattr(settings_ops, "_private_writer", None)
    with pytest.raises(ValueError):
        _grant(frozen, charter_event)


def test_the_ledger_route_refuses_a_private_groups_event(org):
    """T6: an add of a private group handed to the ledger's append is refused
    by name before the ledger is touched."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a])
    record = groups.make_group_event(a, charter, "add", b.public_hex, (org.sim.next_ts(), 0))
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        event = _event(a, record, list(store.heads()), org)
    ledger = _ledger_ids()
    refused = network_routes.append_client_signed_event(ORG, event, label="group add")
    assert refused.status_code == 400
    assert "private group" in json.loads(refused.body)["error"]
    assert _ledger_ids() == ledger


# ── planning ─────────────────────────────────────────────────────────────


def _plan(group, monkeypatch):
    monkeypatch.setattr(central, "operator_display_name", lambda: "Dana")
    context = SimpleNamespace(operator_org=ORG, requester_principal_kind="person",
                              requester_org=None, requester_ref={"kind": "person"},
                              approval_id="central-vault-group-0000000001")
    return central.build_request_planner()(context, {"group": group})


def _named(monkeypatch, names):
    monkeypatch.setattr(member_directory, "rows", lambda slug: [
        {"persona_pub": p.public_hex, "display_name": n} for p, n in names.items()])
    monkeypatch.setattr(org_identity, "resolve_org_identity",
                        lambda slug: {"name": "Acme Corp", "slug": slug})


def test_an_add_resolves_a_private_group_by_name_and_names_its_people(org, monkeypatch):
    """T3: the planner resolves the group in the member's view (the public
    fold has no such group); the review carries what the dialog shows: the
    organization by name, the roster before the change, the directory's
    names for the people in it (a person it lacks is absent: shown short),
    and the approving member."""
    a, b, c = org.admit(), org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a, b])
    _named(monkeypatch, {a: "Ada", b: "Bo"})
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: a.public_hex)

    plan = _plan({"op": "add", "group": "quokka-crew", "subject": c.public_hex}, monkeypatch)
    assert plan.staged["group"] == {**_change_frozen(charter, "add", c)}
    review = plan.safe_review
    assert review["organization"] == {"name": "Acme Corp", "image": ""}
    assert review["viewer_persona"] == a.public_hex
    assert review["group"] == {**plan.staged["group"], "admins": [a.public_hex],
                               "members": sorted([a.public_hex, b.public_hex])}
    assert review["directory"] == {a.public_hex: {"display_name": "Ada"},
                                   b.public_hex: {"display_name": "Bo"}}

    removal = _plan({"op": "remove", "group": charter.group_id, "subject": b.public_hex},
                    monkeypatch).safe_review
    assert removal["group"]["members"] == sorted([a.public_hex, b.public_hex])
    assert removal["group"]["subject"] == b.public_hex


def test_an_ambiguous_name_is_refused_naming_the_groups_ids(org, monkeypatch):
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, first, _ = _charter(org, a, [a])
    _frozen, second, _ = _charter(org, a, [a, b])
    with pytest.raises(ApprovalRequestRefused) as info:
        _plan({"op": "add", "group": "quokka-crew", "subject": b.public_hex}, monkeypatch)
    assert first.group_id in str(info.value) and second.group_id in str(info.value)
    plan = _plan({"op": "add", "group": second.group_id, "subject": b.public_hex}, monkeypatch)
    assert plan.staged["group"]["group_id"] == second.group_id


def test_every_new_charter_is_frozen_private(org, monkeypatch):
    a = org.admit()
    _as(org, a)
    _named(monkeypatch, {a: "Ada"})
    plan = _plan({"op": "charter", "name": "n", "description": "d", "admins": [a.public_hex],
                  "members": []}, monkeypatch)
    assert plan.staged["group"]["visibility"] == "private"
    assert plan.safe_review["group"] == plan.staged["group"]
    assert plan.safe_review["directory"] == {a.public_hex: {"display_name": "Ada"}}


# ── the browser signs what Python verifies ───────────────────────────────


@needs_node
def test_the_browser_signs_a_private_event_at_the_handed_out_parents(org):
    """T7: group-event.js signs ``visibility: 'private'`` with exactly the
    parents the sign step handed out; the route seals it."""
    a = org.admit()
    _as(org, a)
    frozen = _charter_frozen(a, [a])
    signing = _sign_step(frozen)

    def browser(answer):
        proc = subprocess.run(
            ["node", str(VECTOR)], cwd=_REPO, capture_output=True, text=True, timeout=60,
            env={**os.environ, "AUTONOMY_PERSONAL_SEED_HEX": org.principals[a.public_hex]
                 ["seed"].hex(), "AUTONOMY_GROUP_FROZEN": json.dumps(answer)})
        assert proc.returncode == 0, proc.stderr
        return Event.from_json(json.loads(proc.stdout.strip().splitlines()[-1])["event"])

    event = browser(signing)
    event.verify_sig()
    assert sorted(event.parents) == sorted(signing["parents"])
    assert groups.record_from_ledger_payload(event.payload).visibility == "private"
    status, body = _deposit(frozen, {"event": event.to_json().decode()})
    assert status == 201, body
    assert body["event_id"] in org.view.events


# ── removal adopts ───────────────────────────────────────────────────────


def _revoke(org, persona):
    """The organization removes *persona* through the real revoke route."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import membership_checkpoint

    mp = org._monkeypatch
    mp.setattr(network_routes, "_mock_mode", lambda: False)
    mp.setattr(network_routes, "resolve_scoped_org", lambda o, request=None: (o, None))
    mp.setattr(membership_checkpoint, "publish_after_membership_change", lambda slug: None)
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        event = make_event(org.sim.root, {"type": "revoke",
                                          "target_event": org.claims[persona.public_hex]},
                           list(store.heads()), HLC(org.sim.next_ts(), 0))
    # The harness's views fold the simulated ledger: it holds the revoke as
    # the store will, so the route's adoption sees the removal.
    org.sim.ledger.add(event)
    response = TestClient(Starlette(routes=network_routes.ROUTES)).post(
        "/api/network/ledger/revoke", json={"org": ORG, "event": event.to_json().decode()})
    assert response.status_code == 200, response.text


def test_an_organization_removal_adopts_what_the_remover_accepted_before(org):
    """T8: after the revoke route, the removed member's audited row this
    dashboard had accepted is resealed by its delegate; one it first sees
    together with the removal is not."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a, b])
    _as(org, b)
    org.write_audited("seen", "s-1", group=charter.group_id)
    _as(org, a)
    assert org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID, "seen") is not None
    _as(org, b)
    org.write_audited("unseen", "u-1", group=charter.group_id)
    _as(org, a)

    _revoke(org, b)

    adopted = org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID, "seen")
    assert adopted is not None and adopted.value()["value"] == "s-1"
    assert adopted.signing_key == org.principals[a.public_hex]["delegate"].public_hex
    assert org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID, "unseen") is None


def _adopt_route(org, body):
    request = urllib.request.Request(
        f"{org.base}/api/vault/private-adopt/{ORG}", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


@needs_node
def test_a_departed_members_secured_row_is_adopted_in_the_browser(org):
    """T9: after a private group remove, the remover's browser cycles the
    group's secured layer and reseals the departed member's secured row it
    accepted before: live again, signed by the adopter's persona, under the
    new generation. A row never accepted here is not offered and is refused
    by key; a wrong content key writes nothing."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a, b])
    group = charter.group_id
    org.ensure_generation(group)
    _as(org, b)
    org.write_secured("okapi-key", "okapi-value", group=group)
    _as(org, a)
    assert org.view.get(org.cache, ORG_VAULT_SECURED_SET_ID, "okapi-key") is not None
    _as(org, b)
    org.write_secured("never-seen", "n-1", group=group)
    _as(org, a)
    unseen_key = next(r.row_key for r in org.view.rows(org.cache)
                      if r.key == "never-seen")

    _frozen, status, body = _change(org, a, charter, "remove", b)
    assert status == 201, body
    assert org._browser("cycle", audienceId=group) is not None
    newest = org.newest_generation(group)
    assert b.public_hex not in org.wraps(group)

    status, listed = _adopt_route(org, {})
    assert status == 200, listed
    [row] = listed["rows"]
    assert row["group_id"] == group and row["row_key"] != unseen_key
    pool = _pool_count()
    status, body = _adopt_route(org, {"row_key": row["row_key"], "content_key": "00" * 32})
    assert status == 400, body
    status, body = _adopt_route(org, {"row_key": unseen_key, "content_key": "00" * 32})
    assert status == 404, body
    assert _pool_count() == pool

    assert org._browser("adopt") == 1
    live = org.view.get(org.cache, ORG_VAULT_SECURED_SET_ID, "okapi-key")
    assert live.signing_key == a.public_hex
    sealed, _body = live.value()
    assert sealed.sealed_cek["gen_id"] == newest
    assert org.reads_group(a, "okapi-key", secured=True) == "okapi-value"
    assert org.view.get(org.cache, ORG_VAULT_SECURED_SET_ID, "never-seen") is None
    assert _adopt_route(org, {})[1]["rows"] == []
    assert org.custody_violations() == []


# ── the manager's roster ─────────────────────────────────────────────────


def test_the_roster_lists_the_viewers_private_groups_by_name(org, monkeypatch, capsys):
    """T10: a member sees their private groups with names; a member of the
    organization outside the group, and a dashboard with no view, see none;
    the CLI prints the table."""
    a, b, c = org.admit(), org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a, b])
    _named(monkeypatch, {a: "Ada", b: "Bo"})

    [listed] = vault_routes.group_roster(ORG)
    assert listed["group_id"] == charter.group_id and listed["name"] == "quokka-crew"
    assert [p["display_name"] for p in listed["admins"]] == ["Ada"]
    assert sorted(p["display_name"] for p in listed["members"]) == ["Ada", "Bo"]
    assert listed["viewer_is_admin"] is True
    _as(org, b)
    assert vault_routes.group_roster(ORG)[0]["viewer_is_admin"] is False
    _as(org, c)
    assert vault_routes.group_roster(ORG) == []
    monkeypatch.setattr(settings_ops, "_private_writer", None)
    assert vault_routes.group_roster(ORG) == []

    class _Client:
        def list_vault_groups(self, *, org):
            assert org == ORG
            return [listed]

    monkeypatch.setattr(vault_cmd, "get_client", lambda: _Client())
    parser = argparse.ArgumentParser()
    vault_cmd.attach_vault_subparser(parser.add_subparsers(dest="cmd"))
    args = parser.parse_args(["vault", "group", "list", "--org", ORG])
    args.func(args)
    out = capsys.readouterr().out
    assert "quokka-crew" in out and "(you are an admin)" in out
    assert "Admins:  Ada" in out
    assert sorted(out.split("Members: ")[1].strip().split(", ")) == ["Ada", "Bo"]


# ── failures surface (the B6 review: no replay shortcut, no swallowing) ──


def test_a_repeated_deposit_is_checked_again_not_taken_as_success(org):
    """The same signed add deposited twice: the second is checked like any
    other and refused, because the group moved on from the parents it cites
    (the first add is now its tip). Nothing more is written."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a])
    frozen = _change_frozen(charter, "add", b)
    signing = _sign_step(frozen)
    record = groups.make_group_event(a, charter, "add", b.public_hex, (org.sim.next_ts(), 0))
    sealed = _event(a, record, signing["parents"], org).to_json().decode()
    status, body = _deposit(frozen, {"event": sealed})
    assert status == 201, body
    pool = _pool_count()

    status, body = _deposit(frozen, {"event": sealed})
    assert status == 409, body
    assert _pool_count() == pool


class _AdoptionFailed(Exception):
    pass


def _failing_adoption(monkeypatch):
    def adopt(slug):
        raise _AdoptionFailed(f"adopting {slug} failed")
    monkeypatch.setattr(unlock_routes, "adopt_private_rows", adopt)


def test_a_failed_adoption_after_a_private_group_remove_is_an_error(org, monkeypatch):
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a, b])
    _failing_adoption(monkeypatch)
    with pytest.raises(_AdoptionFailed):
        _change(org, a, charter, "remove", b)


def test_a_failed_adoption_after_an_organization_revoke_is_an_error(org, monkeypatch):
    a, b = org.admit(), org.admit()
    _as(org, a)
    _failing_adoption(monkeypatch)
    with pytest.raises(_AdoptionFailed):
        _revoke(org, b)


def test_an_adoptable_row_whose_bundle_cannot_be_built_fails_the_listing(org, monkeypatch):
    """A row the dashboard must offer for adoption is never silently left
    out: the listing fails with the bundle's error."""
    from tools.vault.errors import VaultError

    row = SimpleNamespace(row_key="r1", group_id="9" * 64)
    monkeypatch.setattr(vault_routes, "_adoptable_secured", lambda slug: [row])

    def bundle(slug, adoptable):
        raise VaultError("its generation is gone")
    monkeypatch.setattr(vault_routes, "_adopt_bundle", bundle)
    with pytest.raises(VaultError, match="generation is gone"):
        vault_routes._list_adoptable(ORG)


def test_a_failed_approver_lookup_fails_the_group_review(org, monkeypatch):
    """"(you)" is required: a failure to resolve the approving member is the
    planner's error, never a review that silently drops it."""
    a, b = org.admit(), org.admit()
    _as(org, a)
    _frozen, charter, _ = _charter(org, a, [a])
    _named(monkeypatch, {a: "Ada"})

    def lookup(genesis):
        raise RuntimeError("no persona for this organization")
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lookup)
    with pytest.raises(RuntimeError, match="no persona"):
        _plan({"op": "add", "group": charter.group_id, "subject": b.public_hex}, monkeypatch)


# ── the member-removal preview reads the member's private view (auto-6kgih) ──


def _removal_preview(org, persona, *, member=True):
    """GET the removal preview as the member (who sees private groups) or as
    a caller who does not (an organization session, B7)."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, org_membership_routes

    mp = org._monkeypatch
    mp.setattr(api_auth, "require_global_api_authority", lambda request: None)
    mp.setattr(api_auth, "sees_private_groups", lambda request: member)
    response = TestClient(Starlette(routes=org_membership_routes.ROUTES)).get(
        f"/api/orgs/{ORG}/membership/members/{persona.public_hex}/removal")
    assert response.status_code == 200, response.text
    return response.json()["view"]


def test_the_removal_preview_names_each_private_group_the_removal_would_leave_empty(org):
    a, b, c = org.admit(), org.admit(), org.admit()
    _as(org, c)
    # A group only c's view opens: b is its one member, but a never sees it.
    _charter(org, c, [b], name="c-only")
    _as(org, a)
    _f, emptied, _ = _charter(org, a, [b], name="release")
    _f, kept, _ = _charter(org, a, [a, b], name="ops")

    view = _removal_preview(org, b)
    assert view["orphans_if_removed"] is True
    assert view["orphaned_groups"] == [{"group_id": emptied.group_id, "name": "release"}]
    # Removing a member who is not any group's only member empties nothing.
    assert _removal_preview(org, a) == {"orphans_if_removed": False, "orphaned_groups": []}


def test_a_caller_who_does_not_see_private_groups_learns_nothing_of_them(org):
    a, b = org.admit(), org.admit()
    _as(org, a)
    _f, emptied, _ = _charter(org, a, [b], name="release")
    view = _removal_preview(org, b, member=False)
    assert view == {"orphans_if_removed": False}
    assert emptied.group_id not in json.dumps(view) and "release" not in json.dumps(view)
