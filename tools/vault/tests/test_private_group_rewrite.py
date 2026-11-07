"""Removing a member from a private group, or from the organization, rewrites
the group (auto-hmlwp; graph://cf0d6b23-7ee §8, §10; graph://912cc9da-fb3
§2(i); registry ``group.rewrite``).

Through the real PrivateView and PrivateWriter, Alice, Bob and Carol in a
group, Carol removed:

- S1: afterwards no pool row is deleted by any epoch key Carol ever held;
- S2/S3: every member's view of the group is unchanged (each slot's live
  value, the class generations, the chain's events and fold);
- S5: a rewrite interrupted after any number of copies is finished by
  another member's refresh, with no item copied twice;
- U4/R5: a row written or re-injected later under an old epoch is moved and
  deleted again;
- U1b: an organization revoke rewrites each group of the revoked member,
  including one the revoker is not in, at that group's member's refresh;
- S6: 1,000 rows are rewritten in at most 2 s.
"""

from __future__ import annotations

import time
import uuid

import pytest

from tools.graph import settings_ops
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_REVISION
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.network.storagekit import private_envelope as pe
from tools.network.storagekit import private_pool
from tools.network.storagekit.groups import make_group_event
from tools.vault.key_holder import VaultKeyCache
from tools.vault.tests.org_vault_harness import ORG, TEST_SET
from tools.vault.tests.test_private_storage_domain import HLC0, _Org, env  # noqa: F401 - fixture


def _pool():
    db = settings_ops._open(ORG, for_read=True)
    try:
        return {k: s for k, s in private_pool.rows(db.conn)}
    finally:
        db.close()


def _keys_of(view):
    return {eid: k for reader in view.readers.values() for eid, k in reader.epoch_keys.items()}


def _member_view(org, name):
    view = org.fresh_view(name)
    cache = VaultKeyCache()
    view.recover(cache)
    return view, cache


def _picture(org, name):
    """What *name*'s fresh dashboard sees of the group: each slot's live
    value, the class generations in order, the events and the group fold."""
    view, cache = _member_view(org, name)
    frontier = view.seams()[0]
    live = {slot: row.value()["value"] for slot, row in view.judge(cache).items()}
    generations = [(row["class_id"], row["gen_id"]) for row, _signer, _digest in
                   view.class_rows.values()]
    return live, generations, set(view.events), frontier.group_members(org.group)


def _removed_deletes_nothing(org, keys):
    before = set(_pool())
    for row_key in sorted(before):
        for roster_key in keys.values():
            with pytest.raises(PermissionError):
                private_pool.delete_row(ORG, row_key, roster_key=roster_key,
                                        genesis_id=org.world.gen)
    assert set(_pool()) == before


@pytest.fixture
def trio(env):
    org = _Org(env, members=("alice", "bob", "carol"))
    org.seal("alice", "g-1", "one", key="one")
    org.seal("alice", "g-2", "two", key="two")
    org.seal("alice", "g-3", "two-b", key="two")        # supersedes: its row is deleted
    carol = org.fresh_view("carol")
    carol_keys = _keys_of(carol)
    assert carol_keys
    return org, carol_keys


def test_after_the_removal_no_row_is_deleted_by_any_key_the_removed_member_held(trio):
    org, carol_keys = trio
    org.change("alice", "remove", "carol", (HLC0[0] + 1, 0))
    _removed_deletes_nothing(org, carol_keys)


def test_every_members_view_is_unchanged_by_the_rewrite(trio):
    org, carol_keys = trio
    before = {name: _picture(org, name) for name in ("alice", "bob")}
    old_rows = set(_pool())
    org.change("alice", "remove", "carol", (HLC0[0] + 1, 0))
    # The rewrite happened: every old row is gone and none Carol could delete remains.
    assert not old_rows & set(_pool())
    _removed_deletes_nothing(org, carol_keys)
    for name in ("alice", "bob"):
        live, generations, events, members = _picture(org, name)
        old_live, old_generations, old_events, _old_members = before[name]
        assert live == old_live
        assert generations == old_generations
        assert events >= old_events
        assert org.p["carol"].public_hex not in members


@pytest.mark.parametrize("k", [0, 1, 2, 3, 5, 8, 100])
def test_an_interrupted_rewrite_is_finished_by_another_members_refresh(trio, monkeypatch, k):
    org, carol_keys = trio
    real = private_pool.append
    calls = {"n": 0}

    def interrupted(org_, sealed, *, roster_key):
        calls["n"] += 1
        if calls["n"] > k:
            raise RuntimeError("the dashboard stopped")
        return real(org_, sealed, roster_key=roster_key)

    org.emit("alice", make_group_event(org.p["alice"], org.charter, "remove",
                                       org.p["carol"].public_hex, (HLC0[0] + 1, 0)))
    monkeypatch.setattr(private_pool, "append", interrupted)
    try:
        org.views["alice"].rewrite_group(org.group, org.p["alice"], org.caches["alice"])
    except RuntimeError:
        pass                                     # stopped after k copies (or ran to the end)
    monkeypatch.setattr(private_pool, "append", real)

    bob, cache = _member_view(org, "bob")
    bob.refresh(cache, org.p["bob"])
    _removed_deletes_nothing(org, carol_keys)
    # No item twice under the current epoch.
    view, _cache = _member_view(org, "alice")
    statements = {eid: st for r in view.readers.values() for eid, st in r.statements.items()}
    current = [eid for eid, st in statements.items() if org.p["carol"].public_hex not in st.recipients]
    bodies = [(o.kind, o.body) for r in view.readers.values() for o in r.opened.values()
              if o.epoch_id in current and o.kind not in (pe.ROSTER_GRANT, pe.EPOCH_BRIDGE)]
    assert len(bodies) == len(set(bodies))
    assert _picture(org, "bob")[0] == {(org.group, TEST_SET, "one"): "one",
                                        (org.group, TEST_SET, "two"): "two-b"}


def _payloads():
    db = settings_ops._open(ORG, for_read=True)
    try:
        return {k: p for k, p in db.conn.execute(
            "SELECT key, payload FROM settings WHERE set_id=?", (POOL,))}
    finally:
        db.close()


def _reinject(row_key, payload):
    """A copy of an old row arriving back in this store, byte for byte."""
    db = settings_ops._open(ORG)
    try:
        db.conn.execute(
            "INSERT INTO settings(id, set_id, schema_revision, key, payload, publication_state) "
            "VALUES(?,?,?,?,?,'raw')",
            (str(uuid.uuid4()), POOL, PRIVATE_ENVELOPE_REVISION, row_key, payload))
        db.conn.commit()
    finally:
        db.close()


def test_a_row_reinjected_under_an_old_epoch_is_deleted_again(trio):
    org, carol_keys = trio
    old = _payloads()
    org.change("alice", "remove", "carol", (HLC0[0] + 1, 0))
    gone = sorted(set(old) - set(_payloads()))
    assert gone
    _reinject(gone[0], old[gone[0]])
    assert gone[0] in _pool()

    bob, cache = _member_view(org, "bob")
    bob.refresh(cache, org.p["bob"])

    assert gone[0] not in _pool()
    _removed_deletes_nothing(org, carol_keys)


def test_a_late_row_under_an_old_epoch_is_moved(trio):
    """Bob's dashboard, offline through the removal, writes under the old
    epoch; Alice's next refresh moves the row and Carol can delete nothing."""
    org, carol_keys = trio
    bob_stale = org.views["bob"]
    bob_stale.refresh()
    org.change("alice", "remove", "carol", (HLC0[0] + 1, 0))
    org.views["bob"] = bob_stale                     # never refreshed past the removal
    org.seal("bob", "g-4", "late", key="late")
    alice, cache = _member_view(org, "alice")
    alice.refresh(cache, org.p["alice"])
    _removed_deletes_nothing(org, carol_keys)
    assert _picture(org, "alice")[0][(org.group, TEST_SET, "late")] == "late"


def test_an_organization_revoke_rewrites_the_group_at_a_members_refresh(trio):
    org, carol_keys = trio
    org.world.remove(org.p["carol"])                 # no group event at all
    bob, cache = _member_view(org, "bob")
    bob.refresh(cache, org.p["bob"])
    _removed_deletes_nothing(org, carol_keys)
    assert _picture(org, "alice")[0][(org.group, TEST_SET, "one")] == "one"


def test_a_thousand_rows_are_rewritten_in_two_seconds(env):
    org = _Org(env, members=("alice", "bob", "carol"))
    view = org.views["alice"]
    view.refresh()
    epoch_id, roster_key = view.epoch_for_write(org.group, view.seams(), org.p["alice"])
    filler = pe.seal_under_epoch(pe.KEY_CONTROL, epoch_id, roster_key, b"x" * 64)
    for _ in range(1000):
        private_pool.append(ORG, filler, roster_key=roster_key)
    org.emit("alice", make_group_event(org.p["alice"], org.charter, "remove",
                                       org.p["carol"].public_hex, (HLC0[0] + 1, 0)))
    started = time.perf_counter()
    deleted = org.views["alice"].rewrite_group(org.group, org.p["alice"], org.caches["alice"])
    elapsed = time.perf_counter() - started
    assert deleted >= 1000                       # every filler row was moved and its old row deleted
    assert elapsed <= 2.0, elapsed
