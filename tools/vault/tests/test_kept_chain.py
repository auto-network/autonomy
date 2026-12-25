"""One save asks dozens of times for the state of a group's chain. The last one
is kept, for exactly the events it was built of: nothing that was taken away
answers once more, and nobody can change what others are handed."""

from __future__ import annotations

import copy
import json
import threading

import pytest

from tools.graph import settings_ops
from tools.network.ledger.errors import LedgerError
from tools.network.storagekit import private_log
from tools.vault import private_domain
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


@pytest.fixture
def built(monkeypatch):
    """How often a chain was built anew."""
    count = []
    real = private_domain.augmented_ledger
    monkeypatch.setattr(private_domain, "augmented_ledger",
                        lambda public, private: count.append(1) or real(public, private))
    return count


def _pair(org):
    a, b = org.admit(), org.admit()
    org.act_as(a)
    group_id = org.charter_private(a, "quokka-crew", [a, b]).group_id
    org.write_audited("zebra-token", "zebra-value", group=group_id)
    return a, b, group_id


def _fresh(view, scope=None):
    """What building it now would say."""
    return private_log.ledger_seams(view.ledger() if scope is None else view.ledger_for(scope))[0].fingerprint()


def _agrees(view, group_id):
    assert view.seams()[0].fingerprint() == _fresh(view)
    assert view.seams_for(group_id)[0].fingerprint() == _fresh(view, group_id)


def test_the_same_chain_is_built_once_and_a_new_entry_builds_it_anew(org, built):
    _a, _b, group_id = _pair(org)
    view = settings_ops.private_view(ORG)
    first, scoped = view.seams(), view.seams_for(group_id)
    built.clear()
    assert view.seams() is first and view.seams_for(group_id) is scoped and built == []
    at = first[0].heads
    assert first[1](at) is first[1](reversed(at)), "the state at the same heads is kept as well"
    org.write_audited("zebra-token", "a newer value", group=group_id)
    view = settings_ops.private_view(ORG)
    assert view.seams() is not first
    _agrees(view, group_id)


def test_many_saves_build_it_a_few_times_each_not_ever_more(org, built):
    _a, _b, group_id = _pair(org)
    each = []
    for n in range(8):
        built.clear()
        org.write_audited("zebra-token", f"value {n}", group=group_id)
        each.append(len(built))
    assert max(each) <= 6 and each[-1] <= each[0], each


def test_a_change_in_the_public_ledger_builds_it_anew(org):
    _a, _b, group_id = _pair(org)
    view = settings_ops.private_view(ORG)
    before = view.seams()[0]
    late = org.admit()
    assert late.public_hex not in before.members
    assert late.public_hex in view.seams()[0].members
    _agrees(view, group_id)


def test_a_removed_member_is_gone_from_the_next_answer_on(org):
    a, b, group_id = _pair(org)
    view = settings_ops.private_view(ORG)
    assert b.public_hex in view.seams()[0].group_roster(group_id)
    assert b.public_hex in view.seams_for(group_id)[0].group_roster(group_id)
    org.remove(b)
    assert b.public_hex not in view.seams()[0].group_roster(group_id)
    assert b.public_hex not in view.seams_for(group_id)[0].group_roster(group_id)
    _agrees(view, group_id)


def test_a_group_that_is_gone_is_kept_nowhere(org):
    _a, _b, group_id = _pair(org)
    view = settings_ops.private_view(ORG)
    assert group_id in view.seams()[0].groups and view.seams_for(group_id)
    for event_id in [e for e, event in view.events.items() if private_domain.event_group_id(event) == group_id]:
        view.events.pop(event_id)                       # as refresh does once its rows are deleted
    assert group_id not in view.seams()[0].groups
    assert group_id not in view._chains


def test_an_entry_only_being_tried_leaves_no_trace(org, built):
    _a, _b, group_id = _pair(org)
    view = settings_ops.private_view(ORG)
    kept = view.seams()
    tried = next(iter(view.events.values()))
    view.seams([tried]), view.seams_for(group_id, [tried])
    assert view.seams() is kept


def test_what_is_handed_out_cannot_be_changed(org):
    a, _b, group_id = _pair(org)
    state, fold_at, _ancestry = settings_ops.private_view(ORG).seams()
    for one in (state, fold_at(state.heads)):
        for table in ("members", "groups", "invites", "role_defs", "valid", "reasons", "group_contents"):
            with pytest.raises(TypeError):
                getattr(one, table)["x"] = 1
        with pytest.raises(TypeError):
            one.members.pop(a.public_hex)
        credential = one.members[a.public_hex].kem_credential
        assert isinstance(credential, dict) and credential
        for change in (lambda: credential.update(kem_pub="x"), lambda: credential.clear(),
                       lambda: one.members[a.public_hex].profile.setdefault("kind", "host")):
            with pytest.raises(TypeError):
                change()


def test_a_copy_of_it_is_an_ordinary_one_and_it_reads_like_any():
    kept = private_log._all_kept({"a": {"b": [1, {"c": 2}]}})
    assert kept == {"a": {"b": [1, {"c": 2}]}} and json.loads(json.dumps(kept)) == kept
    for change in (lambda: kept["a"]["b"].append(3), lambda: kept["a"]["b"][1].update(c=3),
                   lambda: kept.__ior__({"z": 1})):
        with pytest.raises(TypeError):
            change()
    mine = copy.deepcopy(kept)
    mine["a"]["b"][1]["c"] = 3
    kept.copy()["new"] = 1
    assert mine != kept and kept == {"a": {"b": [1, {"c": 2}]}}


def test_a_state_at_earlier_heads_is_carried_over_and_stays_true(org, monkeypatch):
    """With many live names one save asks for the state at each one's heads."""
    a, b, group_id = _pair(org)
    for n in range(4):
        org.write_audited(f"name-{n}", "value", group=group_id)
    view = settings_ops.private_view(ORG)
    earlier = view.seams()[0].heads
    before = view.seams()[1](earlier)
    folded = []
    real = private_log.fold
    monkeypatch.setattr(private_log, "fold", lambda *a, **k: folded.append(1) or real(*a, **k))
    org.write_audited("name-0", "newer", group=group_id)
    assert len(folded) <= 4, "not once for each name"
    assert view.seams()[1](earlier) is before
    org.remove(b)
    after = view.seams()[1](earlier)
    assert b.public_hex in after.group_roster(group_id), "what was, is what was"
    assert after.fingerprint() == real(view.ledger(), heads=list(earlier)).fingerprint()
    assert b.public_hex not in view.seams()[0].group_roster(group_id)


def test_a_state_whose_heads_are_gone_goes_and_is_refused_again(org):
    _a, _b, group_id = _pair(org)
    view = settings_ops.private_view(ORG)
    heads = view.seams_for(group_id)[0].heads
    fold_at = view.seams()[1]
    assert fold_at(heads)
    for event_id in [e for e, event in view.events.items() if private_domain.event_group_id(event) == group_id]:
        view.events.pop(event_id)
    fold_at = view.seams()[1]
    with pytest.raises(LedgerError):
        fold_at(heads)
    assert not any(set(heads) & set(at) for whose, at in private_log._kept if whose is view._states._whose)


def test_a_kept_state_answers_as_a_fresh_one_and_holds_no_ancestries(org):
    a, b, group_id = _pair(org)
    view = settings_ops.private_view(ORG)
    kept, fresh = view.seams()[0], private_log.ledger_seams(view.ledger())[0]
    assert isinstance(fresh._folder.anc, dict) and not isinstance(kept._folder.anc, dict)
    ids = sorted(view.ledger().all_ids())
    for one in ids:
        assert [kept.precedes(one, other) for other in ids] == [fresh.precedes(one, other) for other in ids]
    for persona in (a.public_hex, b.public_hex, "00" * 32):
        assert kept.claim_revoked(persona) == fresh.claim_revoked(persona)
    claim = kept.members[b.public_hex].claim_id
    for author in (org.founder.public_hex, a.public_hex, b.public_hex):
        assert kept.may_revoke_member(author, claim) == fresh.may_revoke_member(author, claim)
    assert kept.fingerprint() == fresh.fingerprint()


def test_what_is_kept_has_one_measure_for_the_whole_process(org, monkeypatch):
    _pair(org)
    view = settings_ops.private_view(ORG)
    one = private_log._STATE_BYTES + private_log._ENTRY_BYTES * len(view.seams()[0].valid)
    monkeypatch.setattr(private_log, "KEPT_BYTES", 2 * one)
    fold_at = view.seams()[1]
    private_log._forget_all(view._states._whose)
    for event_id in sorted(view.events) + sorted(view.events):
        assert fold_at([event_id]).heads == (event_id,)
        assert private_log._kept_bytes <= 2 * one
    assert private_log._kept_bytes == sum(size for _state, size in private_log._kept.values())


def test_with_its_view_its_states_go(org):
    import gc

    a, _b, _group_id = _pair(org)
    view = org.private_view_of(a)
    view.seams()
    whose = view._states._whose
    assert any(key[0] is whose for key in private_log._kept)
    del view
    gc.collect()
    assert not any(key[0] is whose for key in private_log._kept)
    assert private_log._kept_bytes == sum(size for _state, size in private_log._kept.values())


def test_a_view_that_goes_while_the_lock_is_held_waits_for_nothing(org):
    """As when the collector runs in the middle of keeping one."""
    a, _b, _group_id = _pair(org)
    view = org.private_view_of(a)
    view.seams()
    whose = view._states._whose
    done = threading.Event()

    def ends():
        with private_log._kept_lock:
            private_log._forget_all(whose)
        done.set()
    threading.Thread(target=ends, daemon=True).start()
    assert done.wait(10)
    settings_ops.private_view(ORG).seams()[1]([sorted(view.events)[0]])        # the next one tidies up
    assert not any(key[0] is whose for key in private_log._kept)


def test_many_ask_while_one_writes(org):
    _a, _b, group_id = _pair(org)
    view, stop, wrong = settings_ops.private_view(ORG), threading.Event(), []

    def ask():
        while not stop.is_set():
            try:
                state = view.seams()[0]
                assert group_id in state.groups and view.seams_for(group_id)[0].groups.keys() == {group_id}
            except Exception as exc:  # noqa: BLE001
                wrong.append(repr(exc))
                return

    asking = [threading.Thread(target=ask) for _ in range(4)]
    [t.start() for t in asking]
    for n in range(5):
        org.write_audited("zebra-token", f"value {n}", group=group_id)
    stop.set()
    [t.join(20) for t in asking]
    assert wrong == []
    _agrees(settings_ops.private_view(ORG), group_id)
