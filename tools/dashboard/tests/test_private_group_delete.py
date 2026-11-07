"""Deleting a whole private group (auto-2y17c; graph://912cc9da-fb3 §2(h)
step 5; graph://bcb3e06d-a57 Q6; registry ``group.delete``).

Through the real ceremony (the vault_seal planner, the operator's deposit
route, the decision validator) on LifecycleOrg's dashboards:

- a current member deletes a group: none of its pool rows remains, it folds
  in no view (running or fresh), and another group is untouched; the Grant
  reports what was deleted;
- a non-member replica that holds the deletion records refuses every row of
  the group arriving later;
- a member removed before the delete cannot delete it, and its running
  dashboard's attempt deletes nothing of the current epoch;
- an organization member outside the group is refused, and the planner
  refuses an unknown group.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from tools.dashboard import vault_seal_central as central
from tools.dashboard.tests.test_private_group_ceremonies import (  # noqa: F401 - fixture
    ORG,
    _as,
    _change,
    _charter,
    _deposit,
    _join_rewrites,
    _plan,
    org,
)
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.network.storagekit import private_pool
from tools.vault.db_content_store import vault_db_path_for
from tools.vault.private_domain import private_groups


def _pool():
    with closing(sqlite3.connect(vault_db_path_for(ORG))) as conn:
        return {k: s for k, s in private_pool.rows(conn)}


def _delete_frozen(charter):
    return {"op": "delete", "org": ORG, "group_id": charter.group_id, "name": charter.name,
            "visibility": "private"}


def _delete(frozen):
    status, body = _deposit(frozen, {})
    assert status == 202, body
    return _deposit(frozen, {"confirm": frozen["group_id"]})


def _groups_of(org):
    return set(private_groups(org.view.seams()[0]))


def test_a_member_deletes_a_whole_group_and_nothing_of_it_remains(org):
    a, b = org.admit(), org.admit()
    _as(org, a)
    _f, doomed, _ = _charter(org, a, [a, b], name="doomed")
    _f, kept, _ = _charter(org, a, [a], name="kept")
    org.write_audited("doomed.token", "d-1", group=doomed.group_id)
    org.write_audited("kept.token", "k-1", group=kept.group_id)
    before = set(_pool())

    frozen = _delete_frozen(doomed)
    status, body = _delete(frozen)

    assert status == 201, body
    assert body["deleted"] > 0
    after = set(_pool())
    assert len(before - after) == body["deleted"] and not after - before
    assert _groups_of(org) == {kept.group_id}                    # the running view
    assert org.reads_group(a, "kept.token") == "k-1"
    _as(org, b)                                                  # a fresh sign-in
    assert doomed.group_id not in _groups_of(org)
    _as(org, a)
    decision = central._validate_decision(None, {"staged": {"v": 1, "group": frozen}},
                                          {"deleted": body["deleted"]}, True)
    assert decision == {"op": "delete", "deleted": body["deleted"]}


def test_a_grant_is_refused_while_the_group_still_folds(org):
    a = org.admit()
    _as(org, a)
    _f, charter, _ = _charter(org, a, [a])
    with pytest.raises(ValueError):
        central._validate_decision(None, {"staged": {"v": 1, "group": _delete_frozen(charter)}},
                                   {"deleted": 0}, True)


def test_a_replica_holding_the_records_refuses_every_row_of_the_group_later(org):
    from tools.network.fleet_sync.codec import decode_stream
    from tools.network.fleet_sync.materialize import materialize
    from tools.network.fleet_sync.snapshot import encode_snapshot

    a = org.admit()
    _as(org, a)
    _f, charter, _ = _charter(org, a, [a])
    org.write_audited("t", "v", group=charter.group_id)
    path = vault_db_path_for(ORG)
    with closing(sqlite3.connect(path)) as conn:
        old = [m for m in decode_stream(encode_snapshot(conn))
               if m.table == "settings" and dict(m.values).get("set_id") == POOL]
    status, body = _delete(_delete_frozen(charter))
    assert status == 201, body
    with closing(sqlite3.connect(path)) as conn:
        now = list(decode_stream(encode_snapshot(conn)))

    replica = path.parent / "replica.db"
    from tools.graph.db import GraphDB
    GraphDB.create_org_db(ORG, path=replica).close()
    with closing(sqlite3.connect(replica)) as conn:
        materialize(conn, now)
        conn.commit()
        report = materialize(conn, old)                          # the old rows, late
        conn.commit()
        held = {k for (k,) in conn.execute("SELECT key FROM settings WHERE set_id=?", (POOL,))}
    assert held == set()
    assert {reason for _t, _a, reason in report.rejected_signatures} == {"settings_row_deleted"}


def test_a_member_removed_before_the_delete_deletes_nothing_of_the_group(org):
    a, b = org.admit(), org.admit()
    _as(org, a)
    _f, charter, _ = _charter(org, a, [a, b])
    org.write_audited("t", "v", group=charter.group_id)
    _as(org, b)                                                  # B's dashboard, running from here on
    _as(org, a)
    _f, status, body = _change(org, a, charter, "remove", b)
    assert status == 201, body
    pool = set(_pool())

    org.act_as(b, unlock=False)                                  # its view never opens the removal
    status, body = _delete(_delete_frozen(charter))
    assert set(_pool()) == pool                                  # B's keys lock no stored row
    _as(org, b)                                                  # B signed in afresh
    status, body = _delete(_delete_frozen(charter))
    assert status == 403, body
    assert set(_pool()) == pool
    _as(org, a)
    assert org.reads_group(a, "t") == "v"


def test_an_organization_member_outside_the_group_is_refused(org):
    a, c = org.admit(), org.admit()
    _as(org, a)
    _f, charter, _ = _charter(org, a, [a])
    pool = set(_pool())
    _as(org, c)
    status, body = _delete(_delete_frozen(charter))
    assert status == 403, body
    assert set(_pool()) == pool


def test_the_planner_refuses_an_unknown_group(org, monkeypatch):
    a = org.admit()
    _as(org, a)
    with pytest.raises(Exception):
        _plan({"op": "delete", "group": "no-such-group"}, monkeypatch)


def test_the_planner_freezes_a_delete_for_a_click(org, monkeypatch):
    a = org.admit()
    _as(org, a)
    _f, charter, _ = _charter(org, a, [a], name="frozen-one")
    plan = _plan({"op": "delete", "group": charter.group_id}, monkeypatch)
    assert plan.staged["group"] == _delete_frozen(charter)
    assert "sign_only" not in plan.safe_review               # a click, nothing signed


# ── a write cites its own group's frontier only ────────────────────────────


def test_a_member_of_one_group_reads_what_a_member_of_two_wrote(org):
    """Alice is in both groups; Carol only in "shared". What Alice writes into
    "shared" cites no event of "other", so Carol admits it and reads it."""
    a, c = org.admit(), org.admit()
    _as(org, a)
    _f, shared, _ = _charter(org, a, [a, c], name="shared")
    _f, other, _ = _charter(org, a, [a], name="other")
    org.write_audited("other.token", "o-1", group=other.group_id)
    org.write_audited("shared.token", "s-1", group=shared.group_id)
    org.provision()
    assert org.reads_group(c, "shared.token") == "s-1"


def test_deleting_one_group_leaves_another_readable_by_all_its_members(org):
    a, c = org.admit(), org.admit()
    _as(org, a)
    _f, doomed, _ = _charter(org, a, [a], name="doomed")
    _f, kept, _ = _charter(org, a, [a, c], name="kept")
    org.write_audited("doomed.token", "d-1", group=doomed.group_id)
    org.write_audited("kept.token", "k-1", group=kept.group_id)
    org.provision()

    status, body = _delete(_delete_frozen(doomed))

    assert status == 201, body
    assert org.reads_group(a, "kept.token") == "k-1"
    assert org.reads_group(c, "kept.token") == "k-1"


# ── a group whose content entries predate the slot object ─────────────────


def _legacy_entry(org, group_id, author):
    """A group.content entry as the writer before auto-owoib made it:
    {group_id, digest, signer} with no object, sealed into the pool under the
    group's epoch."""
    from tools.network.clock import now_ms
    from tools.network.ledger import events as ledger_events
    from tools.network.ledger.events import make_event
    from tools.network.storagekit import private_envelope as pe

    view = org.view
    parents = view.event_parents(group_id)
    payload = {"type": "group.content", "group_id": group_id, "digest": "ab" * 32,
               "signer": author.public_hex}
    strict = ledger_events.EVENT_TYPES["group.content"]
    ledger_events.EVENT_TYPES["group.content"] = lambda p: None   # the old vocabulary
    try:
        event = make_event(author, payload, parents, view.newest_hlc(parents).tick(int(now_ms())))
    finally:
        ledger_events.EVENT_TYPES["group.content"] = strict
    view.emit(group_id, [(pe.LOG_EVENT, event.to_json())], author, view.seams_for(group_id))
    view.refresh()


def _group_rows(view, group_id):
    _statements, keys, _opened = view._group_epochs(group_id)
    with closing(sqlite3.connect(vault_db_path_for(ORG))) as conn:
        locks = private_pool.locks(conn)
    roots = [private_pool.deletion_root(k) for k in keys.values()]
    return {k for k, lock in locks.items()
            if any(private_pool.lock_under_root(r, k) == lock for r in roots)}


def test_a_group_whose_entries_predate_the_object_is_deleted_whole(org, monkeypatch):
    """Every row written for the group, recorded as it is written, is gone,
    and the pool is again exactly what it was before the group existed."""
    a = org.admit()
    _as(org, a)
    before = set(_pool())
    written = []
    append = private_pool.append

    def recording(org_, sealed, *, roster_key):
        key = append(org_, sealed, roster_key=roster_key)
        written.append(key)
        return key

    monkeypatch.setattr(private_pool, "append", recording)
    _f, charter, _ = _charter(org, a, [a], name="release")
    org.write_audited("t", "v", group=charter.group_id)
    for _ in range(5):
        _legacy_entry(org, charter.group_id, org._author)
    monkeypatch.setattr(private_pool, "append", append)
    assert len(written) > 5 and set(written) <= set(_pool())

    status, body = _delete(_delete_frozen(charter))

    assert status == 201, body
    assert set(_pool()) == before
    assert not set(written) & set(_pool())
    assert charter.group_id not in _groups_of(org)
    _as(org, a)                                                  # a fresh sign-in
    assert charter.group_id not in _groups_of(org)

def test_the_secured_layer_state_cites_only_the_audiences_own_group(org):
    """What the browser mints a group's generation at: the organization's
    heads and that group's own events, never another group's."""
    from tools.vault.org_secured_layer import audience_state

    a = org.admit()
    _as(org, a)
    _f, shared, _ = _charter(org, a, [a], name="shared")
    _f, other, _ = _charter(org, a, [a], name="other")
    org.write_audited("other.token", "o-1", group=other.group_id)
    view = org.view
    view.refresh()
    from tools.network.storagekit.private_log import event_group_id

    other_events = {eid for eid, e in view.events.items() if event_group_id(e) == other.group_id}
    assert other_events
    state = audience_state(ORG, view, viewer=org._author.public_hex)
    [audience] = [x for x in state["audiences"] if x["audience_id"] == shared.group_id]
    assert audience["heads"]
    assert not other_events & set(audience["heads"])
