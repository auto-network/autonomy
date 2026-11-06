"""A member's dashboard writes every private-group pool row so that the
epoch's roster key deletes it (auto-2yzly; graph://912cc9da-fb3 §2(h)).

Through the real PrivateView and PrivateWriter: after a charter, a group
secret, a removal (which mints a new epoch) and another secret, a key that is
no epoch's deletes no pool row, and one of the epoch keys the member holds
deletes each.
"""

from __future__ import annotations

import os

from tools.graph import settings_ops
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.network.storagekit import private_pool
from tools.vault.tests.org_vault_harness import ORG
from tools.vault.tests.test_private_storage_domain import HLC0, _Org, env  # noqa: F401 - fixture


def _pool_keys():
    db = settings_ops._open(ORG, for_read=True)
    try:
        return [k for (k,) in db.conn.execute(
            "SELECT key FROM settings WHERE set_id=? ORDER BY rowid", (POOL,))]
    finally:
        db.close()


def _deletes(key, roster_key, genesis) -> bool:
    try:
        private_pool.delete_row(ORG, key, roster_key=roster_key, genesis_id=genesis)
    except PermissionError:
        return False
    return True


def test_every_row_a_member_writes_is_deleted_by_an_epoch_key_and_no_other(env):
    org = _Org(env, members=("alice", "bob", "carol"))
    org.seal("alice", "g-1", "token-v1")
    org.change("alice", "remove", "carol", (HLC0[0] + 1, 0))
    org.seal("alice", "g-2", "token-v2")
    alice = org.views["alice"]
    alice.refresh()
    roster_keys = [k for reader in alice.readers.values() for k in reader.epoch_keys.values()]
    assert len(set(roster_keys)) >= 2            # the removal minted a new epoch

    keys = _pool_keys()
    assert keys
    for key in keys:
        assert not _deletes(key, os.urandom(32), org.world.gen), key
        assert any(_deletes(key, r, org.world.gen) for r in dict.fromkeys(roster_keys)), key
    assert _pool_keys() == []
