"""E1 (id-hijack sweep, auto-q9f2v): a key-bound member.claim must be signed
by the persona it names.

The attack this refuses, exactly as the sweep entry describes it:
  1. Member A, who holds invite:member, invites a key K2 that A controls.
  2. Signing with K2, A claims with persona_pub = X, a REMOVED member, and
     enrols recovery_pub = K3, which A also controls. The role's policy is
     "self", so no other approver is needed.
  3. A appends member.rekey X -> K4 through the recovery door, signed with K3.
  4. A would then operate as persona X, holding the role still granted to X.

The demonstration (e034de125) passed on master; the claim is now refused
with R_CLAIM_NOT_PERSONA, so the recovery rekey has no member to move.
"""

from __future__ import annotations

from tools.network.idkit import KeyPair
from tools.network.ledger.events import sign_rekey_recovery
from tools.network.ledger.fold import R_CLAIM_NOT_PERSONA, fold
from .conftest import Sim, key


def _org_with_removed_member():
    sim = Sim()
    sim.role_define(sim.root, "member", ["link:publish"])           # claim_requires="self"
    sim.role_define(sim.root, "inviter", ["invite:member"])
    sim.role_define(sim.root, "ops", ["tunnel:serve"])

    # Victim X: an ordinary member who is also given the ops role, then removed.
    x = KeyPair.generate()
    x_claim = sim.claim(sim.invite(sim.root, "member", invite_key=x), x, x)
    sim.role_grant(sim.root, x, "ops")
    sim.revoke_event(sim.root, x_claim)                              # X removed

    # Attacker A: a member whose role carries invite:member.
    a = KeyPair.generate()
    sim.claim(sim.invite(sim.root, "inviter", invite_key=a), a, a)

    before = fold(sim.ledger)
    assert key(x) not in before.members
    assert before.holds(key(a), "invite:member")
    assert not before.holds(key(a), "tunnel:serve")
    return sim, x, a


def test_e1_inviter_cannot_take_over_a_removed_persona():
    sim, x, a = _org_with_removed_member()

    # 1. A invites K2, a key A controls.
    k2, k3, k4 = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    invite = sim.invite(a, "member", invite_key=k2)

    # 2. K2 claims persona_pub = X, which K2 never proves it holds, enrolling K3.
    hijack = sim.claim(invite, k2, x,
                       recovery={"policy": "recovery-key", "recovery_pub": key(k3)})

    # 3. Recovery rekey X -> K4, authorised by K3, signed by K4.
    sig = sign_rekey_recovery(k3, sim.genesis_id, key(x), key(x), key(k4))
    rekey = sim.rekey(k4, x, x, k4, recovery_sig=sig)

    state = fold(sim.ledger)

    # The claim is refused: its signer is not the persona it names.
    assert state.valid[hijack] is False
    assert state.reasons[hijack] == R_CLAIM_NOT_PERSONA
    # So the recovery rekey has no enrolled member to move.
    assert state.valid[rekey] is False

    # 4. A, holding K4, is not persona X and holds nothing granted to X.
    assert key(x) not in state.members
    assert state.persona_for_key(key(k4)) != key(x)
    assert not state.holds(key(k4), "tunnel:serve")
    assert not state.holds(key(k4), "link:publish")
    assert not state.key_revoked(key(x))


def test_a_removed_persona_may_reclaim_itself():
    """The positive control: X, signing with its own key, re-claims X through
    a fresh invite that saw the removal, and is admitted."""
    sim, x, a = _org_with_removed_member()

    invite = sim.invite(a, "member", invite_key=x)
    reclaim = sim.claim(invite, x, x)

    state = fold(sim.ledger)
    assert state.valid[reclaim] is True, state.reasons.get(reclaim)
    assert key(x) in state.members
    assert state.members[key(x)].current_key == key(x)
    assert state.holds(key(x), "link:publish")
