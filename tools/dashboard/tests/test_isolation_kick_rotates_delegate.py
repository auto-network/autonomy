"""A fleet kick retires the organization storage delegate the kicked machine
holds (finding N4, auto-q54q5).

The delegate's private key sits in the personal audited vault, which every
fleet machine holds, and a kick writes nothing to the organization ledger.
The kick ceremony therefore hands the dashboard, per organization, the
persona's revoke of the current delegate and a re-minted delegate whose grant
cites it; ``org_storage_delegate.rotate_all`` applies them before the kick is
stored. The property: after rotation the old delegate signs no organization
Setting, at the write boundary or at sync ingest, and the new one does; a
kick that leaves a held delegate unrotated, or whose rotation fails, fails.
"""
import time

import pytest

from tools.dashboard import org_storage_delegate as osd
from tools.dashboard.tests.org_storage_delegate_harness import handoff  # noqa: F401 - fixture
from tools.network.idkit import KeyPair
from tools.network.ledger import HLC, LedgerStore, make_event
from tools.network.settingskit import authority
from tools.network.settingskit.boundary import check_signer

SET_ID = "autonomy.dashboard.agent-actions"


def _key(item):
    return KeyPair.from_private_hex(item["private_key"])


def _revoke(handoff, target_key):
    with LedgerStore(handoff.path) as store:
        ts = max(int(time.time() * 1000), max(e.hlc.ts for e in store.events()) + 1)
    return make_event(handoff.persona, {"type": "revoke", "target_key": target_key},
                      osd.prepare("org")["parents"], HLC(ts, 0))


def _signs(handoff, key):
    with LedgerStore(handoff.path) as store:
        fold = store.fold(now=int(time.time() * 1000))
    boundary = check_signer(fold, signing_key=key.public_hex, set_id=SET_ID,
                            key_strategy="delegate", row_key="x")
    ingest = authority.judge_row(fold, {"signing_key": key.public_hex, "set_id": SET_ID,
                                        "schema_revision": 1, "key": "x"})
    return boundary.ok, ingest.ok


def test_a_kick_rotation_retires_the_old_delegate_and_the_new_one_signs(handoff):
    first = handoff.mint()
    osd.accept(first)
    old = _key(first)
    assert _signs(handoff, old) == (True, True)   # the delegate the kicked machine holds
    revoke = _revoke(handoff, old.public_hex)
    second = handoff.mint(parents=[revoke.event_id])
    osd.rotate_all([{"organization": "org", "revoke": revoke.to_json().decode(), "delegate": second}])
    assert _signs(handoff, old) == (False, False), "the kicked machine's delegate still signs"
    assert _signs(handoff, _key(second)) == (True, True)


def test_a_kick_that_leaves_a_held_delegate_unrotated_is_refused(handoff):
    """The persona holds this organization's delegate, so a kick carrying no
    rotation for it is refused before anything is stored."""
    first = handoff.mint()
    osd.accept(first)
    with pytest.raises(ValueError, match="org"):
        osd.rotate_all([])
    assert _signs(handoff, _key(first)) == (True, True)   # nothing was half-applied


def test_a_failing_rotation_fails_the_kick(handoff):
    """A revoke that does not retire the current delegate fails the whole
    rotation with the error, rather than being reported and skipped."""
    osd.accept(handoff.mint())
    wrong = _revoke(handoff, KeyPair.generate().public_hex)
    second = handoff.mint(parents=[wrong.event_id])
    with pytest.raises(ValueError, match="rotation failed"):
        osd.rotate_all([{"organization": "org", "revoke": wrong.to_json().decode(), "delegate": second}])
