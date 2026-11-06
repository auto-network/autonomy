"""Every row a member's dashboard writes into the private-group pool carries
the deletion lock of its epoch (auto-2yzly; graph://912cc9da-fb3 §2(h)).

Through the real PrivateView and PrivateWriter: a charter, a group secret and
a removal (which mints a new epoch) are written; every pool row's lock is the
one its epoch's roster key and its row key derive, and a holder of that key
deletes it.
"""

from __future__ import annotations

import json

from tools.graph import settings_ops
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.network.storagekit import private_pool
from tools.vault.tests.org_vault_harness import ORG
from tools.vault.tests.test_private_storage_domain import HLC0, _Org, env  # noqa: F401 - fixture


def _pool_rows():
    db = settings_ops._open(ORG, for_read=True)
    try:
        return [(k, json.loads(p)["del"]) for k, p in db.conn.execute(
            "SELECT key, payload FROM settings WHERE set_id=? ORDER BY rowid", (POOL,))]
    finally:
        db.close()


def _epoch_keys(view):
    keys = {}
    for reader in view.readers.values():
        keys.update(reader.epoch_keys)
    return keys


def test_every_row_a_member_writes_is_locked_from_its_epoch(env):
    org = _Org(env, members=("alice", "bob", "carol"))
    org.seal("alice", "g-1", "token-v1")
    org.change("alice", "remove", "carol", (HLC0[0] + 1, 0))
    org.seal("alice", "g-2", "token-v2")
    alice = org.views["alice"]
    alice.refresh()
    roster_keys = list(_epoch_keys(alice).values())
    assert len(roster_keys) >= 2                 # the removal minted a new epoch

    rows = _pool_rows()
    assert rows
    for key, lock in rows:
        derived = [r for r in roster_keys if private_pool.deletion_lock(r, key) == lock]
        assert len(derived) == 1, key


def test_a_holder_of_the_epoch_key_deletes_a_row(env):
    org = _Org(env)
    org.seal("alice", "g-1", "token-v1")
    alice = org.views["alice"]
    alice.refresh()
    roster_keys = list(_epoch_keys(alice).values())
    key, lock = _pool_rows()[-1]
    [roster] = [r for r in roster_keys if private_pool.deletion_lock(r, key) == lock]

    private_pool.delete_row(ORG, key, roster_key=roster, genesis_id=org.world.gen)

    assert key not in [k for k, _ in _pool_rows()]
