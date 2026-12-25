"""auto-9oai6 (Home, 2026-11-21 20:51Z): after ozhzm landed, `graph org remove
boatlore` and the acme-peer one, run without force, were each refused on three
cross-DB references that every installed organization has:
personal/autonomy.beads.tracker-home key=<slug>,
machine/autonomy.machine.org-install-seed key=<slug>:member_profile:<hex>,
machine/autonomy.machine.fleet-sync-best-known key=<slug>. So every Forget was
refused, and force would have orphaned them unreported.

They are the organization's own bookkeeping. The install seed and fleet
sync's best-known cursors (and its per-peer rows for the scope, keyed
<peer>:<slug>, which the scan never names) mean nothing once the org is
forgotten, so they are deleted in the same request. The tracker-home row
records which machine holds the org's bead tracker, a Dolt database Forget
does not delete, so it is kept and named. A genuine reference still refuses.
Real personal and machine stores, under tmp_path.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from tools import data_paths
from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.beads_tracker_home import TRACKER_HOME_SET_ID
from tools.graph.schemas.fleet_sync_best_known import FLEET_SYNC_BEST_KNOWN_SET_ID
from tools.graph.schemas.fleet_sync_peer_scope import FLEET_SYNC_PEER_SCOPE_SET_ID
from tools.graph.schemas.org_install_seed import ORG_INSTALL_SEED_SET_ID
from tools.network import fleet_sync_peer_scope

PEER = "cd" * 32


@pytest.fixture
def stores(tmp_path, monkeypatch):
    root = tmp_path / "data" / "orgs"
    root.mkdir(parents=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    data_paths._LEGACY_STORE_CLASSIFICATION.clear()
    for name in ("personal", "machine"):
        GraphDB.create_org_db(name, type_="personal", path=root.parent / f"{name}.db").close()
    GraphDB.close_all_pooled()
    yield root
    GraphDB.close_all_pooled()


def _raw(store_path, set_id, key, payload):
    conn = sqlite3.connect(str(store_path))
    try:
        conn.execute(
            "INSERT INTO settings(id, set_id, schema_revision, key, payload, publication_state, "
            "created_at, updated_at) VALUES(?, ?, 1, ?, ?, 'raw', 't', 't')",
            (f"{set_id}:{key}", set_id, key, json.dumps(payload)))
        conn.commit()
    finally:
        conn.close()


def _installed(root, slug):
    """An org as Home holds one: its file plus its three bookkeeping rows."""
    GraphDB.create_org_db(slug).close()
    GraphDB.close_all_pooled()
    _raw(root.parent / "personal.db", TRACKER_HOME_SET_ID, slug, {"machine_pub": "ab" * 32})
    _raw(root.parent / "machine.db", ORG_INSTALL_SEED_SET_ID,
         f"{slug}:member_profile:{'ef' * 32}", {"row": {}})
    _raw(root.parent / "machine.db", FLEET_SYNC_BEST_KNOWN_SET_ID, slug, {})
    fleet_sync_peer_scope._write(fleet_sync_peer_scope.peer_scope_key(PEER, slug),
                                 fleet_sync_peer_scope._zero_payload(), org="machine")
    # Fleet sync's per-scope counters (auto-2rqvu): telemetry and traffic.
    import time

    from tools.network import fleet_sync_telemetry, fleet_sync_traffic

    fleet_sync_traffic.record_bytes(transport="direct", direction="sent", scope=slug, amount=10)
    fleet_sync_telemetry.record_iteration(
        PEER, channel="direct", direction="pull", mode="delta", outcome="success",
        started_at_ns=time.time_ns(), duration_ms=1, scope=slug)
    GraphDB.close_all_pooled()


def _keys(store, set_id):
    return sorted(m.key for m in settings_ops.read_set(set_id, org=store)) if set_id != TRACKER_HOME_SET_ID \
        else sorted(r[0] for r in sqlite3.connect(str(store)).execute(
            "SELECT key FROM settings WHERE set_id = ?", (set_id,)))


def test_forget_owns_the_orgs_bookkeeping_and_names_the_tracker_it_keeps(stores):
    root = stores
    for slug in ("boatlore", "ember"):
        _installed(root, slug)

    report = org_ops.remove_org("boatlore")                 # no force

    assert not (root / "boatlore.db").exists()
    by_set = {}
    for row in report.leftovers:
        by_set.setdefault(row.set_id, []).append(row)
    assert [r.removed for r in by_set[ORG_INSTALL_SEED_SET_ID]] == [True]
    assert [r.removed for r in by_set[FLEET_SYNC_BEST_KNOWN_SET_ID]] == [True]
    assert [(r.key, r.removed) for r in by_set[FLEET_SYNC_PEER_SCOPE_SET_ID]] == [(f"{PEER}:boatlore", True)]
    assert [(r.key, r.removed) for r in by_set["autonomy.machine.fleet-sync-traffic"]] == \
        [("direct:sent:boatlore", True)]
    assert [r.removed for r in by_set["autonomy.machine.fleet-sync-telemetry"]] == [True]
    assert by_set["autonomy.machine.fleet-sync-telemetry"][0].key.endswith(":boatlore")
    tracker = by_set[TRACKER_HOME_SET_ID]
    assert [(r.key, r.removed) for r in tracker] == [("boatlore", False)]
    assert "bead tracker" in tracker[0].note and "data/.beads/orgs/boatlore/" in tracker[0].note
    assert report.references == []

    machine = root.parent / "machine.db"
    rows = sqlite3.connect(str(machine)).execute(
        "SELECT set_id, key FROM settings ORDER BY set_id, key").fetchall()
    assert all("boatlore" not in key for _set, key in rows), rows
    assert (ORG_INSTALL_SEED_SET_ID, f"ember:member_profile:{'ef' * 32}") in rows   # another org untouched
    assert (FLEET_SYNC_PEER_SCOPE_SET_ID, f"{PEER}:ember") in rows
    assert ("autonomy.machine.fleet-sync-traffic", "direct:sent:ember") in rows
    assert _keys(root.parent / "personal.db", TRACKER_HOME_SET_ID) == ["boatlore", "ember"]


def test_a_genuine_reference_still_refuses_and_deletes_nothing(stores):
    root = stores
    _installed(root, "boatlore")
    _installed(root, "ember")
    _raw(root / "ember.db", "autonomy.org.peer-subscription", "boatlore", {"name": "B"})
    with pytest.raises(org_ops.OrgReferencedError) as refused:
        org_ops.remove_org("boatlore")
    assert [r.set_id for r in refused.value.references] == ["autonomy.org.peer-subscription"]
    assert (root / "boatlore.db").exists()
    rows = sqlite3.connect(str(root.parent / "machine.db")).execute(
        "SELECT key FROM settings WHERE key LIKE '%boatlore%'").fetchall()
    assert len(rows) == 5          # install seed, best-known, peer scope, traffic, telemetry


def test_forget_removes_the_shell_default_that_names_the_org(stores):
    """First run seeds dashboard.shell.default-org from the installer's first
    org. It carries no authority and its resolver falls back when absent, so
    it is bookkeeping: Leave on the installer's org removes it instead of
    refusing (Grok Bot's install, 2026-11-30: a 409 on exactly this row)."""
    from tools.graph.schemas.dashboard_shell import SHELL_DEFAULT_ORG_SET_ID

    root = stores
    _installed(root, "boatlore")
    _installed(root, "ember")
    _raw(root.parent / "machine.db", SHELL_DEFAULT_ORG_SET_ID, "default", {"org": "boatlore"})

    org_ops.remove_org("ember")                              # names another org: untouched
    assert _keys("machine", SHELL_DEFAULT_ORG_SET_ID) == ["default"]

    report = org_ops.remove_org("boatlore")                 # no force
    assert report.references == []
    assert not (root / "boatlore.db").exists()
    shell = [r for r in report.leftovers if r.set_id == SHELL_DEFAULT_ORG_SET_ID]
    assert [(r.key, r.removed) for r in shell] == [("default", True)]
    assert _keys("machine", SHELL_DEFAULT_ORG_SET_ID) == []


def test_a_same_name_org_created_after_forget_is_read_from_its_new_file(stores):
    """auto-bsc9l: remove_org unlinked the file while the connection pool still
    held handles on it, so a pooled read of the same slug kept answering from
    the deleted inode after the org was created again."""
    root = stores
    _installed(root, "boatlore")
    before = GraphDB.for_org("boatlore", mode="ro")
    old_id = before.conn.execute("SELECT id FROM orgs").fetchone()[0]

    org_ops.remove_org("boatlore")
    assert ("boatlore", "ro") not in GraphDB.pooled_slots()

    GraphDB.create_org_db("boatlore").close()
    after = GraphDB.for_org("boatlore", mode="ro")
    new_id = after.conn.execute("SELECT id FROM orgs").fetchone()[0]
    assert new_id != old_id


#: What somebody has in their own stores once they have used an organization.
USED = [
    ("personal", "autonomy.personal.session-presence", "ab:auto-1", {"org": "boatlore", "label": "x"}),
    ("personal", "autonomy.vault.audited", "boatlore:github.token", {"sealed": "x"}),
    ("personal", "autonomy.commit.identity", "boatlore", {"name": "Ada"}),
    ("personal", "autonomy.use.limit", "boatlore:tasks", {}),
    ("machine", "autonomy.artifact-path", "boatlore:photos", {"path": "/srv"}),
    ("machine", "autonomy.workspace.image-build", "boatlore:desk", {}),
    ("machine", "autonomy.machine.workspace-reach", "boatlore:desk", {}),
]


def _use(root):
    for store, set_id, key, payload in USED:
        _raw(root.parent / f"{store}.db", set_id, key, payload)
    GraphDB.close_all_pooled()


def test_somebody_who_used_an_organization_can_leave_it(stores):
    root = stores
    _installed(root, "boatlore")
    _use(root)
    report = org_ops.remove_org("boatlore", everywhere=True)
    assert report.references == [] and not (root / "boatlore.db").exists()
    gone = {(r.set_id, r.key) for r in report.leftovers if r.removed}
    kept = {(r.set_id, r.key) for r in report.leftovers if not r.removed}
    assert {(s, k) for _, s, k, _ in USED[:5]} <= kept                      # their key, their name, what they did
    assert {(s, k) for _, s, k, _ in USED[5:]} <= gone
    left = {tuple(r) for store in ("personal", "machine") for r in sqlite3.connect(str(root.parent / f"{store}.db")).execute(
        "SELECT set_id, key FROM settings")}
    assert {(s, k) for _, s, k, _ in USED[:5]} <= left and not {(s, k) for _, s, k, _ in USED[5:]} & left


def test_no_other_organization_gets_the_name_of_one_they_left(stores):
    """What they kept for it, a key of its own say, lies under that name."""
    root = stores
    mine, other = "1" * 8 + "-0000-4000-8000-000000000001", "2" * 8 + "-0000-4000-8000-000000000002"
    org_ops.create_org("boatlore", org_id=mine)
    _use(root)
    org_ops.remove_org("boatlore", everywhere=True)
    assert org_ops.local_slug_for_org("Boatlore", other, own="boatlore") == "boatlore-22222222"
    assert org_ops.local_slug_for_org("Renamed since", mine, own="another") == "boatlore"     # the same one gets it back
    assert org_ops.local_slug_for_org("Ember", other) == "ember"


def test_one_they_only_follow_is_not_theirs_to_leave(stores):
    from tools.network import fleet_org_roster

    GraphDB.create_org_db("boatlore", type_="followed").close()
    GraphDB.close_all_pooled()
    for how in ({}, {"force": True}, {"everywhere": True}):
        with pytest.raises(org_ops.OrgError, match="graph follow remove boatlore"):
            org_ops.remove_org("boatlore", **how)
    assert (stores / "boatlore.db").exists() and not fleet_org_roster.kicked_orgs()


#: Every set of the person's own stores: what of an organization's becomes of it
#: when they leave. "goes" and "counters" are removed with the organization,
#: "stays" is theirs and names it by its short name, "elsewhere" doesn't (by
#: another id, or not at all) and is never looked at. None of them refuses.
FATE = {
    "goes": """autonomy.machine.fleet-sync-best-known autonomy.machine.org-install-seed dashboard.shell.default-org
        autonomy.workspace.image-build dashboard.session.missing-keys-put-away autonomy.machine.shared-folder-disabled
        autonomy.machine.shared-folder-suspension autonomy.machine.workspace-reach""",
    "counters": """autonomy.machine.fleet-sync-peer-scope autonomy.machine.fleet-sync-telemetry autonomy.machine.fleet-sync-traffic
        autonomy.machine.fleet-counter-baseline""",
    "stays": """autonomy.artifact-path autonomy.beads.tracker-home autonomy.browser.standing autonomy.commit.identity
        autonomy.commit.signing-key autonomy.landing.home autonomy.machine.primer autonomy.org.follow
        autonomy.personal.session-presence autonomy.network.service-certificate autonomy.sealed-settings.row
        autonomy.use.limit autonomy.use.stop autonomy.vault.audited autonomy.vault.secured""",
    "elsewhere": """autonomy.machine.vault.audited""",
}


def _homes():
    from tools.graph import schemas
    from tools.graph.schemas.registry import SCHEMAS

    # The front page's and other parts' own sets are keyed by none.
    for name in sorted({k.split("#")[0] for k in SCHEMAS}):
        if schemas.declared_home(name) in ("personal", "machine") and name.startswith("autonomy."):
            newest = max((k for k in SCHEMAS if k.split("#")[0] == name), key=lambda k: int(k.split("#")[1]))
            yield name, SCHEMAS[newest]


def test_what_becomes_of_each_personal_set_is_said():
    """A new set that names an organization by its short name belongs into FATE.
    Nothing refuses because one is missing here; it stays, until somebody says
    that it should go."""
    said = {fate: set(names.split()) for fate, names in FATE.items()}
    assert said["goes"] == set(org_ops._bookkeeping_set_ids())
    named = set().union(*said.values())
    by_a_name = {"org_slug", "org_kind_row", "artifact_name", "setting_name", "scope", "peer_scope", "peer_transport_direction",
                 "transport_direction_scope"}
    missing = []
    for name, schema in _homes():
        way = str(getattr(schema, "_key_strategy", ""))
        fields = getattr(schema, "_field_metadata", None) or {}
        if (way in by_a_name or way.startswith(("org:", "org/", "org_slug")) or "org" in fields) and name not in named:
            missing.append(f"{name} ({way})")
    assert missing == []
