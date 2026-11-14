"""The release group's live rebuild, rehearsed end to end on two stores on
the final code (operator rule, 2026-11-07: before anything goes live, the
exact live sequence passes in the harness).

Home holds the old "release" group, recreated before content entries named
their object (auto-owoib): its content entries are {group_id, digest,
signer}, so they no longer count. A machine outside the group holds a
replica of the organization store. The sequence:

1. delete the old group through the ceremony's operator route (auto-2y17c),
   and sync the deletion to the replica through the real fleet ingest;
2. charter a new "release" group (Carol in it too), while the operator is in
   another private group, so a write that cited another group's events
   would show;
3. seal an audited and a secured secret into it, the secured one through the
   live ceremony: the dashboard's secured_layer_state, the generation the
   browser mints from it (the real secured-layer module under node, against
   the real routes), and the deposit;
4. add two definitions and a workspace into it;
5. a session launched from the group workspace resolves the audited secret
   directly, and the secured one through vault_open, its Central approval
   stood in for by the member's own ceremony opening;
6. Carol, who is only in the release group, reads both: nothing the
   operator wrote cites the other group's events;
7. the replica ends with no row of the deleted group, and refuses one that
   arrives again.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
from contextlib import closing

import pytest

from agents import session_launcher, workspace_settings
from tools.dashboard import vault_routes
from tools.graph import settings_ops
from tools.graph.schemas.org_private_deletion import PRIVATE_DELETION_SET_ID
from tools.graph.schemas.org_private_envelope import (
    PRIVATE_ENVELOPE_REVISION,
    PRIVATE_ENVELOPE_SET_ID as POOL,
)
from tools.graph.schemas.vault_credential import ORG_VAULT_SECURED_SET_ID
from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID
from tools.graph.schemas.workspace import WORKSPACE_SET_ID
from tools.network.storagekit import private_pool
from tools.vault.db_content_store import vault_db_path_for
from tools.vault.private_domain import private_groups
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg

SESSION = "auto-release-check"
WORKSPACE = "release-check"


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    workspace_settings.invalidate_caches()
    try:
        yield world
    finally:
        workspace_settings.invalidate_caches()
        world.close()
        GraphDB.close_all_pooled()


def _old_writer(monkeypatch):
    """Content entries as the writer before auto-owoib made them: no object.
    Only the event's construction accepts that payload; every view reading
    it judges it by today's vocabulary, which refuses it."""
    from tools.network.ledger import events as ledger_events
    from tools.vault import private_domain

    monkeypatch.setattr(private_domain, "content_entry_payload",
                        lambda group_id, digest, signer, _object: {
                            "type": "group.content", "group_id": group_id,
                            "digest": digest, "signer": signer})
    strict, make = ledger_events.EVENT_TYPES["group.content"], ledger_events.make_event

    def old_make_event(*args, **kwargs):
        ledger_events.EVENT_TYPES["group.content"] = lambda p: None
        try:
            return make(*args, **kwargs)
        finally:
            ledger_events.EVENT_TYPES["group.content"] = strict

    monkeypatch.setattr(ledger_events, "make_event", old_make_event)


def _group_rows(view, group_id):
    _statements, keys, _opened = view._group_epochs(group_id)
    with closing(sqlite3.connect(vault_db_path_for(ORG))) as conn:
        locks = private_pool.locks(conn)
    roots = [private_pool.deletion_root(k) for k in keys.values()]
    return {k for k, lock in locks.items()
            if any(private_pool.lock_under_root(r, k) == lock for r in roots)}


def _snapshot():
    from tools.network.fleet_sync.codec import decode_stream
    from tools.network.fleet_sync.snapshot import encode_snapshot

    with closing(sqlite3.connect(vault_db_path_for(ORG))) as conn:
        return list(decode_stream(encode_snapshot(conn)))


def _replica_pool(path):
    with closing(sqlite3.connect(path)) as conn:
        return {k for (k,) in conn.execute("SELECT key FROM settings WHERE set_id=?", (POOL,))}


def _deliver(path, mutations):
    from tools.network.fleet_sync.materialize import materialize

    with closing(sqlite3.connect(path)) as conn:
        report = materialize(conn, mutations)
        conn.commit()
    return report


def _deletion_sync(home, replica_path):
    """What fleet sync carries of Home's deletions: each record, with the
    tombstone of the pool row it deletes that the replica holds."""
    from tools.network.fleet_sync.codec import Mutation

    records = [m for m in home if m.table == "settings"
               and dict(m.values).get("set_id") == PRIVATE_DELETION_SET_ID]
    deleted = {json.loads(v)["row"] if isinstance(v := dict(m.values)["payload"], str) else v["row"]
               for m in records}
    tombstones = [Mutation("settings", (POOL, PRIVATE_ENVELOPE_REVISION, key, "raw", "base"),
                           2**62, True) for key in sorted(deleted & _replica_pool(replica_path))]
    return records + tombstones


def test_the_release_group_rebuild(org, monkeypatch, tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    from tools.dashboard import api_auth, vault_open_approvals
    from tools.graph.db import GraphDB

    monkeypatch.setattr(settings_ops, "_vault_key_holder", object(), raising=False)
    # The operator holds a version-1 credential and no ORG persona anchor, as
    # every member of Home's organizations does (auto-biqme): the secured
    # deposit's unlock must publish their recipient before it mints.
    a, c = org.admit(legacy=True), org.admit()
    org.act_as(a)
    assert org.fold().members[a.public_hex].kem_credential["version"] == 1

    # Home's broken release group: five content items whose entries predate the object.
    with monkeypatch.context() as old:
        _old_writer(old)
        broken = org.charter_private(a, "release", [a])
        for n in range(5):
            org.write_audited(f"old-{n}", f"v{n}", group=broken.group_id)
    org.view.refresh()
    doomed = _group_rows(org.view, broken.group_id)
    assert len(doomed) > 5
    assert org.view.judge(org.cache) == {}               # entries without object do not count

    # The replica outside the group holds the organization store, the old rows included.
    replica = tmp_path / "replica.db"
    GraphDB.create_org_db(ORG, path=replica).close()
    before = _snapshot()
    _deliver(replica, before)
    assert doomed <= _replica_pool(replica)

    # 1. Delete the old group (the ceremony's operator route) and sync the deletion.
    frozen = {"op": "delete", "org": ORG, "group_id": broken.group_id, "name": "release",
              "visibility": "private"}
    reply = asyncio.run(vault_routes._group_deposit(frozen, {"confirm": broken.group_id}))
    assert reply.status_code == 201, reply.body
    assert json.loads(reply.body)["deleted"] == len(doomed)
    assert broken.group_id not in private_groups(org.view.seams()[0])
    _deliver(replica, _deletion_sync(_snapshot(), replica))

    # 2-4. The new group, its two secrets, two definitions and a workspace.
    other = org.charter_private(a, "other", [a], hlc=(org.sim.next_ts(), 0))
    org.write_audited("other.token", "o-1", group=other.group_id)
    release = org.charter_private(a, "release", [a, c], hlc=(org.sim.next_ts(), 0))
    assert release.group_id != broken.group_id          # the browser charters at its clock
    gid = release.group_id
    org.ensure_generation(gid)          # secured_layer_state -> the browser's mint -> the store
    assert org.fold().members[a.public_hex].kem_credential["version"] == 2
    assert org.wraps(gid) == {a.public_hex, c.public_hex}
    org.write_audited("release.audited", "audited-value", group=gid)
    org.write_secured("release.secured", "secured-value", group=gid)
    org.provision()
    from tools.network.storagekit.private_log import event_group_id

    other_events = {eid for eid, e in org.view.events.items()
                    if event_group_id(e) == other.group_id}
    for row, _signer, _digest in org.view.class_rows.values():
        if row["class_id"] == gid:
            assert not other_events & set(row["frontier"]), "a generation cites another group"
    for name, tier in (("release.audited", "audited"), ("release.secured", "secured")):
        settings_ops.write_by_key(DEFINITION_SET_ID, 1, name, {
            "title": name, "description": "release check", "kind": "password",
            "scope": "organization", "tier": tier}, org=ORG, vault_group_id=gid)
    settings_ops.write_by_key(WORKSPACE_SET_ID, 2, WORKSPACE, {
        "name": "Release check", "image": "autonomy-session-platform",
        "env": {"AUDITED": f"credential:{ORG}:release.audited"}}, org=ORG, vault_group_id=gid)
    workspace_settings.invalidate_caches()
    assert WORKSPACE in workspace_settings._workspaces_in_org(ORG)

    # 5. A session launched from the group workspace: the audited secret directly...
    assert session_launcher._resolve_credential(
        f"{ORG}:release.audited", group_id=gid) == "audited-value"
    # ...the secured one through vault_open, filed against the group's row.
    monkeypatch.setattr(vault_open_approvals.dashboard_db, "get_session",
                        lambda name: {"project": WORKSPACE, "label": "release check"}
                        if name == SESSION else None)
    monkeypatch.setattr(vault_open_approvals, "_ceremony_bootstrap", lambda *a: {})
    monkeypatch.setattr(api_auth, "launching_group", lambda request: gid, raising=False)
    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION,
                                      subject=SESSION, org=ORG)
    safe, staged = vault_open_approvals.freeze_request(
        principal, {"set_id": ORG_VAULT_SECURED_SET_ID, "key": "release.secured"})
    assert staged["group_id"] == gid
    assert safe["setting"]["set_id"] == ORG_VAULT_SECURED_SET_ID
    # The approval's stand-in: the member's own ceremony opens the frozen row.
    assert org.reads_group(a, "release.secured", secured=True) == "secured-value"
    # 6. Carol, in the release group only, reads both.
    assert org.reads_group(c, "release.audited") == "audited-value"
    assert org.reads_group(c, "release.secured", secured=True) == "secured-value"

    # 7. The replica holds no row of the deleted group, and refuses one again.
    assert not doomed & _replica_pool(replica)
    again = [m for m in before if m.table == "settings"
             and dict(m.values).get("set_id") == POOL and dict(m.values).get("key") in doomed]
    report = _deliver(replica, again)
    assert not doomed & _replica_pool(replica)
    assert {r for _t, _a, r in report.rejected_signatures} == {"settings_row_deleted"}
