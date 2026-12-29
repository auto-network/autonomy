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


def test_after_a_kick_this_dashboard_signs_with_the_new_delegate_at_once(handoff):
    """The signer is kept in memory for the delegate's lifetime: a replaced
    delegate is forgotten there with the rotation, not at the next restart."""
    osd.forget_signing_context()
    first = handoff.mint()
    osd.accept(first)
    old = osd.signing_context("org").key.public_hex
    revoke = _revoke(handoff, old)
    second = handoff.mint(parents=[revoke.event_id])
    osd.rotate_all([{"organization": "org", "revoke": revoke.to_json().decode(), "delegate": second}])
    assert osd.signing_context("org").key.public_hex == _key(second).public_hex != old


@pytest.fixture
def rotated_elsewhere(handoff):
    """This process signed with the old delegate until now; another computer has
    replaced it. (old key, new key, the rows that arrived)"""
    osd.forget_signing_context()
    osd.accept(handoff.mint())
    old = osd.signing_context("org").key
    held = dict(osd._SIGNING_CONTEXTS)
    revoke = _revoke(handoff, old.public_hex)
    second = handoff.mint(parents=[revoke.event_id])
    osd.rotate_all([{"organization": "org", "revoke": revoke.to_json().decode(), "delegate": second}])
    osd._SIGNING_CONTEXTS.clear()
    osd._SIGNING_CONTEXTS.update(held)
    yield old, _key(second)
    osd.forget_signing_context()


def test_a_rotation_made_on_another_computer_counts_here_as_soon_as_it_arrives(rotated_elsewhere):
    _old, new = rotated_elsewhere
    assert osd.signing_context("org").key.public_hex == new.public_hex


def test_until_the_new_key_is_here_the_old_one_is_offered_and_refused_aloud(handoff, rotated_elsewhere, monkeypatch):
    """Never no signer: the row would be stored unsigned."""
    old, new = rotated_elsewhere
    arrived = osd.signing_key
    monkeypatch.setattr(osd, "signing_key", lambda org: None)       # the index is here, the key isn't
    assert osd.signing_context("org").key.public_hex == old.public_hex
    assert _signs(handoff, old) == (False, False)
    monkeypatch.setattr(osd, "signing_key", arrived)
    resolves = osd._resolve_signer_persona
    monkeypatch.setattr(osd, "_resolve_signer_persona",             # key here, its grant isn't
                        lambda org, pub, now: (resolves(org, pub, now)[0], None))
    assert osd.signing_context("org").key.public_hex == old.public_hex
    monkeypatch.setattr(osd, "_resolve_signer_persona", resolves)
    assert osd.signing_context("org").key.public_hex == new.public_hex


def test_a_signer_past_its_end_is_never_offered(rotated_elsewhere, monkeypatch):
    context, _expires = osd._SIGNING_CONTEXTS["org"]
    osd._SIGNING_CONTEXTS["org"] = (context, int(time.time() * 1000) - 1)
    monkeypatch.setattr(osd, "signing_key", lambda org: None)
    assert osd.signing_context("org") is None


def test_an_index_that_cannot_be_read_changes_no_signer(handoff, monkeypatch):
    osd.forget_signing_context()
    osd.accept(handoff.mint())
    held = osd.signing_context("org")
    monkeypatch.setattr(osd, "_indexed", lambda genesis: 1 / 0)
    assert osd.signing_context("org") is held
    osd.forget_signing_context()
