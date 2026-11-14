"""``member.credential``: an existing member publishes their ORG persona class
recipient (auto-biqme, graph://52d41773-fb9 §5.4).

A member whose claim carried a version-1 PersonaKemCredential (every member
of an organization founded before version 2) has no recipient, so no secured
generation can be wrapped to them. This event is exactly the one-way upgrade:
a version-2 credential that keeps the member's KEM key, adds the recipient
and cites the event's own parents. Whoever holds the persona key cannot use
it to install another KEM key, publish a second recipient, or re-embed an
older credential to roll the member back.
"""

from __future__ import annotations

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import SchemaError
from tools.network.ledger.fold import (
    R_CREDENTIAL_BAD,
    R_CREDENTIAL_NOT_UPGRADE,
    R_CREDENTIAL_PUBLISHED,
    R_CREDENTIAL_UNAUTHORIZED,
    R_UNKNOWN_PERSONA,
)
from tools.network.storagekit import credentials

from .conftest import Sim

KEM_SEED = b"\x11" * 32


def _v1_member():
    """An organization whose member claimed with a version-1 credential."""
    sim = Sim()
    sim.role_define(sim.root, "member", ["link:publish"])
    persona = KeyPair.generate()
    invite = sim.invite(sim.root, "member", invite_key=persona)
    v1, _ = credentials.build(persona, sim.genesis_id, KEM_SEED, [sim.genesis_id], (1, 0))
    claim = sim.emit(persona, {
        "type": "member.claim", "invite_ref": invite, "persona_pub": persona.public_hex,
        "profile": {}, "approvals": [], "kem_credential": v1.to_dict(),
    })
    assert sim.fold().valid[claim]
    return sim, persona, v1


def _v2(sim, persona, *, recipient=None, seed=KEM_SEED, at=None, hlc=(2, 0)):
    recipient = recipient or KeyPair.generate().public_hex
    built, _ = credentials.build(persona, sim.genesis_id, seed, at or sim.ledger.heads(), hlc,
                                 org_persona_class_recipient=recipient)
    return built


def _publish(sim, author, persona, credential, parents=None):
    return sim.emit(author, {"type": "member.credential", "persona": persona.public_hex,
                             "kem_credential": credential.to_dict()}, parents=parents)


def test_the_version_2_credential_becomes_current_and_keeps_the_kem_key():
    sim, persona, v1 = _v1_member()
    assert sim.fold().members[persona.public_hex].kem_credential["version"] == 1
    v2 = _v2(sim, persona)
    event = _publish(sim, persona, persona, v2)
    state = sim.fold()
    assert state.valid[event], state.reasons.get(event)
    current = state.members[persona.public_hex].kem_credential
    assert current == v2.to_dict()
    assert current["org_persona_class_recipient"] == v2.org_persona_class_recipient
    assert current["kem_public_key"] == v1.kem_public_key
    assert current["kem_key_id"] != v1.kem_key_id
    # The fold at the claim's frontier still names the old credential: a grant
    # made there is judged against what was current then.
    assert sim.fold(heads=[event]).members[persona.public_hex].kem_credential == v2.to_dict()
    [parent] = sim.ledger.get(event).parents
    assert sim.fold(heads=[parent]).members[persona.public_hex].kem_credential == v1.to_dict()


def test_a_second_publication_is_refused_once_a_recipient_exists():
    sim, persona, _v1 = _v1_member()
    first = _v2(sim, persona)
    _publish(sim, persona, persona, first)
    second = _publish(sim, persona, persona, _v2(sim, persona, hlc=(3, 0)))
    state = sim.fold()
    assert state.reasons[second] == R_CREDENTIAL_PUBLISHED
    assert state.members[persona.public_hex].kem_credential == first.to_dict()


def test_an_older_version_2_credential_cannot_be_re_embedded_to_roll_back():
    """The holder of the persona key keeps the first published credential;
    after a second (concurrent, deterministically losing) one, replaying the
    loser in a new event changes nothing."""
    sim, persona, _v1 = _v1_member()
    at = sim.ledger.heads()
    a = _v2(sim, persona, at=at)
    b = _v2(sim, persona, at=at, hlc=(3, 0))
    ea = _publish(sim, persona, persona, a, parents=at)
    eb = _publish(sim, persona, persona, b, parents=at)
    current = sim.fold().members[persona.public_hex].kem_credential
    loser = b if current == a.to_dict() else a
    replay = sim.emit(persona, {"type": "member.credential", "persona": persona.public_hex,
                                "kem_credential": loser.to_dict()})
    state = sim.fold()
    assert state.reasons[replay] == R_CREDENTIAL_PUBLISHED
    assert state.members[persona.public_hex].kem_credential == current
    assert state.valid[ea] and state.valid[eb]


def test_a_different_kem_key_is_refused():
    sim, persona, v1 = _v1_member()
    attacker = _v2(sim, persona, seed=b"\x22" * 32)
    assert attacker.kem_public_key != v1.kem_public_key
    event = _publish(sim, persona, persona, attacker)
    state = sim.fold()
    assert state.reasons[event] == R_CREDENTIAL_NOT_UPGRADE
    assert state.members[persona.public_hex].kem_credential == v1.to_dict()


def test_a_credential_citing_other_heads_than_the_event_is_refused():
    """A credential built at another frontier (here: the genesis) is not
    bound to this event, so a stored one cannot be replayed later."""
    sim, persona, _v1 = _v1_member()
    stale = _v2(sim, persona, at=[sim.genesis_id])
    event = _publish(sim, persona, persona, stale)
    assert sim.fold().reasons[event] == R_CREDENTIAL_NOT_UPGRADE


def test_a_member_whose_claim_carried_no_credential_publishes_once():
    """Founded or joined before claims carried a credential (three orgs on one
    node): the fold holds no KEM key to keep, so the
    first publication is valid (the recipient route holds its KEM key to the
    member's key-control credential); a second is refused like any other."""
    sim = Sim()
    sim.role_define(sim.root, "member", ["link:publish"])
    persona = KeyPair.generate()
    sim.claim(sim.invite(sim.root, "member", invite_key=persona), persona, persona)
    first = _v2(sim, persona)
    event = _publish(sim, persona, persona, first)
    again = _publish(sim, persona, persona, _v2(sim, persona, hlc=(3, 0)))
    state = sim.fold()
    assert state.valid[event], state.reasons.get(event)
    assert state.members[persona.public_hex].kem_credential == first.to_dict()
    assert state.reasons[again] == R_CREDENTIAL_PUBLISHED


def test_a_first_publication_citing_other_heads_is_refused():
    sim = Sim()
    sim.role_define(sim.root, "member", ["link:publish"])
    persona = KeyPair.generate()
    sim.claim(sim.invite(sim.root, "member", invite_key=persona), persona, persona)
    event = _publish(sim, persona, persona, _v2(sim, persona, at=[sim.genesis_id]))
    assert sim.fold().reasons[event] == R_CREDENTIAL_NOT_UPGRADE

def test_concurrent_publications_resolve_identically_by_lowest_event_id():
    sim, persona, _v1 = _v1_member()
    at = sim.ledger.heads()
    a = _publish(sim, persona, persona, _v2(sim, persona, at=at), parents=at)
    b = _publish(sim, persona, persona, _v2(sim, persona, at=at, hlc=(3, 0)), parents=at)
    state = sim.fold()
    winner = min(a, b)
    expected = sim.ledger.get(winner).payload["kem_credential"]
    assert state.members[persona.public_hex].kem_credential == expected


def test_only_the_persona_itself_may_publish():
    sim, persona, _v1 = _v1_member()
    by_root = _publish(sim, sim.root, persona, _v2(sim, persona))
    state = sim.fold()
    assert not state.valid[by_root]
    assert state.reasons[by_root] == R_CREDENTIAL_UNAUTHORIZED
    assert state.members[persona.public_hex].kem_credential["version"] == 1


def test_a_stranger_cannot_publish():
    sim, _persona, _v1 = _v1_member()
    stranger = KeyPair.generate()
    event = _publish(sim, stranger, stranger, _v2(sim, stranger))
    assert sim.fold().reasons[event] == R_UNKNOWN_PERSONA


def test_a_credential_another_key_signed_is_refused():
    sim, persona, _v1 = _v1_member()
    forged = _v2(sim, persona).to_dict()
    other = credentials.build(KeyPair.generate(), sim.genesis_id, KEM_SEED, sim.ledger.heads(),
                              (2, 0), org_persona_class_recipient=KeyPair.generate().public_hex)[0]
    forged["signature"] = other.signature
    event = sim.emit(persona, {"type": "member.credential", "persona": persona.public_hex,
                               "kem_credential": forged})
    assert sim.fold().reasons[event] == R_CREDENTIAL_BAD


def test_a_version_1_credential_is_not_a_publication():
    sim, persona, _v1 = _v1_member()
    v1_again, _ = credentials.build(persona, sim.genesis_id, KEM_SEED, sim.ledger.heads(), (2, 0))
    with pytest.raises(SchemaError, match="version 2"):
        _publish(sim, persona, persona, v1_again)


def test_a_rekeyed_persona_cannot_publish_under_its_old_key():
    sim, persona, _v1 = _v1_member()
    new = KeyPair.generate()
    sim.rekey(persona, persona, persona, new)
    event = _publish(sim, persona, persona, _v2(sim, persona))
    state = sim.fold()
    assert state.reasons[event] == R_CREDENTIAL_UNAUTHORIZED
    assert state.members[persona.public_hex].kem_credential is None
