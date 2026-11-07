"""A private group's storage domain lives in the envelope pool (L2).

Design of record graph://912cc9da-fb3 §2b/§2d, bead B3 (auto-sngit): each
member's dashboard holds a :class:`~tools.vault.private_domain.PrivateView`
built from the pool with its own organization KEM key. The REAL sealer seals
a private group's secrets into the view's in-memory key control and content
store and puts what it made into the pool; the REAL key holder, sign-in
recovery and provisioning read it back from there. The replicated
``keycontrol_*`` and ``vault_content_*`` tables gain nothing for the group.

Each "dashboard" here is one member's own view and key cache; reading as a
member builds a FRESH view from the pool and that member's KEM key alone,
which is exactly what their sign-in does.
"""

from __future__ import annotations

import sqlite3

import pytest

from tools.network.ledger.events import make_event
from tools.network.ledger.hlc import HLC
from tools.network.storagekit import private_envelope as pe
from tools.network.storagekit import private_pool
from tools.network.storagekit.groups import (
    create_charter,
    ledger_payload,
    make_group_event,
)
from tools.network.storagekit.keycontrol import KeyControlStore
from tools.vault.key_holder import VaultKeyCache, _scoped_db
from tools.vault.key_sealer import PrivateWriter, VaultSealerNotReady, build_vault_sealer
from tools.vault.private_domain import PrivateView, stored_form
from tools.vault.storage_object import parse_locator, revision_id_for
from tools.vault.tests.org_vault_harness import (
    ORG,
    TEST_SET,
    World,
    _admission_dashboard,
    _ledger_provider,
    _publish,
)

HLC0 = (1_800_000_000_000, 0)
_REPLICATED = ("keycontrol_state", "keycontrol_grant", "keycontrol_bridge",
               "vault_content_objects", "vault_content_bodies")


class _Org:
    """Alice, Bob, Carol and Dave in one organization. Alice charters a
    private group of *members*, administered by *admins*; every member's
    dashboard is its own private view and key cache."""

    def __init__(self, monkeypatch, *, admins=("alice",), members=("alice", "bob")):
        self.monkeypatch = monkeypatch
        self.world = World(member_count=4)
        self.p = dict(zip(("alice", "bob", "carol", "dave"),
                          (self.world.member(i) for i in range(4))))
        for persona in self.p.values():
            _publish(self.world, persona)
        self.views = {name: self.fresh_view(name) for name in self.p}
        self.caches = {name: VaultKeyCache() for name in self.p}
        self.replicated_before = self.replicated()
        self.charter = create_charter(
            self.p["alice"], "release", [self.p[n].public_hex for n in admins],
            [self.p[n].public_hex for n in members], HLC0,
        )
        self.group = self.charter.group_id
        self.emit("alice", self.charter)

    def principal(self, name):
        return self.world.principals[self.p[name].public_hex]

    def fresh_view(self, name) -> PrivateView:
        """*name*'s sign-in: a view built from the pool with their KEM key only."""
        principal = self.principal(name)
        view = PrivateView(ORG, {principal["credential"].kem_key_id: principal["kem_private"]},
                           ledger_provider=lambda: self.world.sim.ledger)
        view.refresh()
        return view

    def emit(self, name, record):
        """*name* signs a group record as a private event and seals it into the
        pool: parents are the organization heads and the group's heads."""
        view = self.views[name]
        view.refresh()
        # The dashboard's sign step: the organization's heads, plus the
        # group's own for an add or remove (PrivateView.event_parents).
        group_id = getattr(record, "charter_id", None) if getattr(record, "op", None) else None
        event = make_event(self.p[name], ledger_payload(record),
                           set(view.event_parents(group_id)) | set(self.world.sim.ledger.heads()),
                           HLC(self.world.sim.next_ts()))
        view.emit_event(event, self.p[name])
        return event

    def change(self, name, op, subject, hlc):
        """*name* adds or removes *subject*; a removal is followed by the
        remover's rewrite of the group, as the dashboard runs it."""
        event = self.emit(name, make_group_event(
            self.p[name], self.charter, op, self.p[subject].public_hex, hlc))
        if op == "remove":
            self.views[name].rewrite_group(self.group, self.p[name], self.caches[name])
        return event

    def sealer(self, name):
        return build_vault_sealer(self.caches[name], lambda _org: self.p[name],
                                  _ledger_provider(self.world), lambda _org: self.views[name])

    def writer(self, name) -> PrivateWriter:
        return PrivateWriter(self.caches[name], lambda _org: self.p[name],
                             lambda _org: self.views[name])

    def signer(self, name):
        from tools.graph.settings_ops import SigningContext

        return SigningContext(key=self.p[name], terminal_persona=self.p[name].public_hex,
                              genesis_id=self.world.gen)

    def seal(self, name, setting_id, value, *, group=True, key="ghcr-token"):
        """*name*'s dashboard writes *value*: a row of the private group
        (returns its ``(revision_id, storage_state_id)``), or with *group*
        False an organization secret (returns its locator)."""
        if not group:
            return self.sealer(name)(
                set_id=TEST_SET, schema_revision=1, key=key, setting_id=setting_id,
                payload={"value": value}, tier="audited", org=ORG, group_id=None,
            )
        written = self.writer(name).write(
            ORG, self.group, set_id=TEST_SET, schema_revision=1, key=key,
            payload=stored_form("audited", {"value": value}), state="raw",
            signer=self.signer(name))
        revision = revision_id_for(self.world.gen, written)
        row = next(r for r in self.views[name].rows(self.caches[name])
                   if r.revision_id == revision)
        return revision, row.header.storage_state_id

    def reads(self, written, name):
        """What *name* reads of revision *written* after a fresh sign-in, or None."""
        view, cache = self.fresh_view(name), VaultKeyCache()
        view.recover(cache)
        for row in view.rows(cache):
            if row.revision_id == written[0]:
                return row.value()["value"]
        return None

    def provision(self, name) -> int:
        """The production provisioning call on *name*'s dashboard."""
        run = _admission_dashboard(self.monkeypatch, self.world, self.p[name], self.caches[name])
        from tools.dashboard import unlock_routes

        self.monkeypatch.setitem(unlock_routes._VAULT_CACHE, "private_views",
                                 {ORG: self.views[name]})
        return run()

    def replicated(self) -> dict:
        db = _scoped_db(TEST_SET, ORG)
        with KeyControlStore(db):
            pass  # the tables exist even before the first write
        conn = sqlite3.connect(db)
        try:
            conn.executescript("CREATE TABLE IF NOT EXISTS vault_content_objects (x);"
                               "CREATE TABLE IF NOT EXISTS vault_content_bodies (x);")
            return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    for t in _REPLICATED}
        finally:
            conn.close()

    def pool_size(self) -> int:
        conn = sqlite3.connect(_scoped_db(TEST_SET, ORG))
        try:
            return len(private_pool.rows(conn))
        finally:
            conn.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db(ORG, root=tmp_path / "orgs").close()
    return monkeypatch


def _state(written):
    if isinstance(written, tuple):
        return written[1]
    return parse_locator(written)["storage_state_id"]


def test_a_private_group_writes_nothing_to_the_replicated_tables(env):
    org = _Org(env)
    pool_before = org.pool_size()
    org.seal("alice", "g-1", "token-v1")
    org.change("alice", "add", "carol", (HLC0[0] + 1, 0))
    assert org.provision("alice") >= 1
    org.change("alice", "remove", "bob", (HLC0[0] + 2, 0))
    org.seal("alice", "g-2", "token-v2")          # re-mints

    assert org.replicated() == org.replicated_before
    assert org.pool_size() > pool_before


def test_a_member_rebuilds_the_group_from_the_pool_at_sign_in(env):
    org = _Org(env)
    loc = org.seal("alice", "g-1", "token-v1")
    assert org.reads(loc, "alice") == "token-v1"
    assert org.reads(loc, "bob") == "token-v1"
    assert org.reads(loc, "carol") is None


def test_m14_a_group_removal_remints_the_storage_and_the_roster_key(env):
    org = _Org(env)
    loc1 = org.seal("alice", "g-1", "token-v1")
    org.change("alice", "remove", "bob", (HLC0[0] + 1, 0))
    assert org.p["bob"].public_hex in {m.persona for m in org.world.fold().members.values()}
    # Another secret: a second revision of the first would delete it (Q6).
    loc2 = org.seal("alice", "g-2", "token-v2", key="npm-token")

    assert _state(loc2) != _state(loc1), "the next write mints a new storage generation"
    # The removal's rewrite deleted every row Bob's keys lock: he keeps what
    # he copied before, the pool gives him nothing (graph://cf0d6b23-7ee R9),
    # and Alice reads the value from its copy under the new epoch.
    assert org.reads(loc1, "bob") is None
    assert org.reads(loc1, "alice") == "token-v1"
    assert org.reads(loc2, "bob") is None
    assert org.reads(loc2, "alice") == "token-v2"
    # The roster key the write was sealed under excludes Bob, and Bob never learns it.
    alice = org.fresh_view("alice")
    current, _key = alice.epoch_for_write(org.group, alice.seams(), org.p["alice"])
    assert org.p["bob"].public_hex not in alice.readers[
        next(iter(alice.readers))].statements[current].recipients
    assert current not in next(iter(org.fresh_view("bob").readers.values())).epoch_keys


def test_an_epoch_the_roster_did_not_mint_is_never_written_under(env):
    """Both forgeries name exactly the current roster {Alice} as recipients,
    so only epoch authority keeps them out: Carol is no member, and Bob cites
    heads at which the roster still included himself."""
    org = _Org(env)
    org.seal("alice", "g-1", "token-v1")
    alice = org.views["alice"]
    before_removal = alice.seams()[0].heads
    org.change("alice", "remove", "bob", (HLC0[0] + 1, 0))
    after_removal = alice.seams()[0].heads
    roster = [org.principal("alice")["credential"]]
    forged = pe.mint_epoch(org.p["carol"], group_id=org.group, recipients=roster,
                           cited_heads=after_removal)
    bobs = pe.mint_epoch(org.p["bob"], group_id=org.group, recipients=roster,
                         cited_heads=before_removal)
    for minted in (forged, bobs):
        for row in minted.rows:
            private_pool.append(ORG, row, roster_key=minted.roster_key)
    alice.refresh()
    assert {forged.epoch_id, bobs.epoch_id} <= set(next(iter(alice.readers.values())).statements)

    seams = alice.seams()
    assert not {forged.epoch_id, bobs.epoch_id} & set(alice._authorized_epochs(org.group, seams[1]))
    chosen, _key = alice.epoch_for_write(org.group, seams, org.p["alice"])
    assert chosen not in {forged.epoch_id, bobs.epoch_id}
    statement = next(iter(alice.readers.values())).statements[chosen]
    assert set(statement.recipients) == {org.p["alice"].public_hex}


def test_a_private_group_is_never_sealed_into_the_replicated_store(env):
    """Handed a fold that holds the private group but no private view, the
    sealer refuses rather than writing the group's key control and content
    into the organization's replicated tables."""
    from tools.network.storagekit.private_log import ledger_seams

    org = _Org(env)
    view = org.views["alice"]
    sealer = build_vault_sealer(VaultKeyCache(), lambda _org: org.p["alice"],
                                lambda _s, _o: ledger_seams(view.ledger()))
    with pytest.raises(VaultSealerNotReady):
        sealer(set_id=TEST_SET, schema_revision=1, key="ghcr-token", setting_id="g-x",
               payload={"value": "x"}, tier="audited", org=ORG, group_id=org.group)
    assert org.replicated() == org.replicated_before


def test_a_newcomer_reads_the_whole_history_through_the_pool(env):
    org = _Org(env)
    loc1 = org.seal("alice", "g-1", "token-v1")
    org.change("alice", "remove", "bob", (HLC0[0] + 1, 0))
    loc2 = org.seal("alice", "g-2", "token-v2", key="npm-token")
    assert org.reads(loc1, "carol") is None
    org.change("alice", "add", "carol", (HLC0[0] + 2, 0))
    assert org.provision("alice") >= 1

    assert org.reads(loc1, "carol") == "token-v1"
    assert org.reads(loc2, "carol") == "token-v2"


def test_a_manager_who_is_not_a_member_holds_the_roster_but_no_storage(env):
    org = _Org(env, admins=("alice", "dave"), members=("alice", "bob"))
    loc = org.seal("alice", "g-1", "token-v1")
    dave = org.fresh_view("dave")
    assert org.group in dave.seams()[0].groups
    dave_kem = org.principal("dave")["credential"].kem_key_id
    assert all(g.recipient_kem_key_id != dave_kem for g in dave.key_control.accepted_grants())
    assert org.reads(loc, "dave") is None


def test_a_non_member_sees_no_group_and_cannot_write_to_it(env):
    org = _Org(env)
    org.seal("alice", "g-1", "token-v1")
    carol = org.views["carol"]
    carol.refresh()
    assert org.group not in carol.seams()[0].groups
    assert not carol.events and not carol.class_rows
    assert len(carol.key_control.states) == 0
    with pytest.raises(VaultSealerNotReady):
        org.seal("carol", "g-c", "x", key="carol.key")


def test_an_organization_write_cites_only_public_heads(env):
    org = _Org(env)
    org.seal("alice", "g-1", "token-v1")
    loc = org.seal("alice", "o-1", "org-value", group=False, key="org.key")
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        descriptor = kc.states[_state(loc)]
    assert org.views["alice"].events
    assert set(descriptor.authority_heads) <= set(org.world.sim.ledger.all_ids())


def test_m14_and_s9_for_a_private_group_at_l2(tmp_path, monkeypatch):
    """The shared private-group scenario (org_vault_harness.run_private_group)
    in process: the production sealer, holder, recovery and provisioning, and
    the browser's own secured-layer module through node against the real
    vault routes. L3 runs the same scenario with the registry
    (membership_sim/test_org_vault_private_group.py)."""
    import shutil

    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB
    from tools.vault.tests.org_vault_harness import LifecycleOrg, run_private_group

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    org = LifecycleOrg(tmp_path, monkeypatch)
    try:
        run_private_group(org)
    finally:
        org.close()
        GraphDB.close_all_pooled()


def test_rotation_reprovisions_every_audience_of_the_member(env):
    """Flow 7: a superseding credential is unprovisioned in every audience the
    member belongs to -- the organization and their private group -- and the
    one provisioning call grants it storage in each. (Reading the group with
    the rotated key alone also needs a roster epoch sealed to it: credential
    rotation, auto-biqme.)"""
    from tools.network.storagekit import credentials
    from tools.vault.tests.org_vault_harness import _member_reads

    org = _Org(env)
    bob = org.p["bob"]
    org_loc = org.seal("alice", "o-1", "everyone", group=False, key="org.key")
    org.seal("alice", "g-1", "harness-v1")
    org.provision("alice")

    org.world.sim.emit(bob, {"type": "key.epoch", "persona": bob.public_hex})
    rotated, rotated_kem = credentials.build(
        bob, org.world.gen, bytes(range(200, 232)), sorted(org.world.sim.ledger.heads()), HLC0)
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        kc.accept_credential(rotated)
    org.views["alice"].key_control.accept_credential(rotated)
    assert org.provision("alice") == 2, "one grant per audience Bob belongs to"
    assert _member_reads(org_loc, rotated_kem) == {"value": "everyone"}
