"""An invite's ``invite_pub`` must not confer revocation authority over a
key its author never proved it holds (sweep finding N1).

Every test runs on a real founded org ledger (``found_org_ledger``: genesis,
owner role, founding invite, founder claim), extended with real signed
events and judged by the real fold.
"""

from __future__ import annotations

import os

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import HLC, fold, make_event
from tools.network.ledger.found import found_org_ledger
from tools.network.ledger.fold import R_REVOKE_UNAUTHORIZED
from tools.network.ledger.store import LedgerStore

ORG_ID = "018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b"
T0 = 1_800_000_000_000
FAR = T0 + 10**9


class Org:
    """A founded org with a steward member C (holds invite:member) and an
    ordinary member D, both sponsored by the org root."""

    def __init__(self):
        self.store = LedgerStore()
        self.root = KeyPair.generate()
        self.founded = found_org_ledger(
            self.store, org_id=ORG_ID, org_root=self.root,
            personal_root_seed=os.urandom(32), now=T0,
        )
        self._ts = T0
        self.emit(self.root, {"type": "role.define", "name": "member",
                              "scope_set": ["link:publish"],
                              "claim_requires": "self", "version": 1})
        self.emit(self.root, {"type": "role.define", "name": "steward",
                              "scope_set": ["invite:member"],
                              "claim_requires": "self", "version": 1})
        self.c = KeyPair.generate()
        self.c_claim = self.join(self.root, "steward", self.c)
        self.d = KeyPair.generate()
        self.d_claim = self.join(self.root, "member", self.d)

    def emit(self, author, payload):
        self._ts += 1_000
        return self.store.append(
            make_event(author, payload, list(self.store.ledger.heads()), HLC(self._ts, 0))
        )

    def invite(self, author, role, invite_pub):
        return self.emit(author, {"type": "invite", "granted_role": role,
                                  "expiry": FAR, "sponsor": author.public_hex,
                                  "invite_pub": invite_pub})

    def join(self, sponsor, role, persona):
        inv = self.invite(sponsor, role, persona.public_hex)
        return self.emit(persona, {"type": "member.claim", "invite_ref": inv,
                                   "persona_pub": persona.public_hex,
                                   "profile": {}, "approvals": []})

    def revoke_event(self, author, target_id):
        return self.emit(author, {"type": "revoke", "target_event": target_id})

    def revoke_key(self, author, target_pub):
        return self.emit(author, {"type": "revoke", "target_key": target_pub})

    def fold(self):
        return fold(self.store.ledger)


@pytest.fixture
def org():
    o = Org()
    state = o.fold()
    assert o.founded.founder_persona_pub in state.members
    assert o.c.public_hex in state.members
    assert state.holds(o.c.public_hex, "invite:member")
    assert o.d.public_hex in state.members
    return o


# -- controls -----------------------------------------------------------------


def test_control_steward_cannot_revoke_founder_without_naming_root(org):
    """Without any invite naming the root key, C's revoke of the founding
    owner's claim is rejected — the gate exists and C is not root/sponsor."""
    rv = org.revoke_event(org.c, org.founded.founder_claim_id)
    state = org.fold()
    assert state.valid[rv] is False
    assert state.reasons[rv] == R_REVOKE_UNAUTHORIZED
    assert org.founded.founder_persona_pub in state.members


def test_control_steward_cannot_revoke_member_key_without_naming_it(org):
    """Without an invite naming D's key, C's target_key revoke of D fails."""
    rv = org.revoke_key(org.c, org.d.public_hex)
    state = org.fold()
    assert state.valid[rv] is False
    assert state.reasons[rv] == R_REVOKE_UNAUTHORIZED
    assert not state.key_revoked(org.d.public_hex)


def test_control_sponsor_revokes_its_own_invitee(org):
    """A legitimate revoke by the actual sponsor works: C invites E, E
    claims, C revokes E's claim and E leaves the membership."""
    e = KeyPair.generate()
    e_claim = org.join(org.c, "member", e)
    assert e.public_hex in org.fold().members
    rv = org.revoke_event(org.c, e_claim)
    state = org.fold()
    assert state.valid[rv] is True
    assert e.public_hex not in state.members


# -- N1 -----------------------------------------------------------------------


def test_invite_naming_unheld_key_gives_no_authority_over_it(org):
    """An invite that names a public key its author has not shown it holds
    does not give the author authority over that key: after C invites the
    org root's (public) key, C's revoke of the founding owner's claim is
    rejected and the founding owner remains a member."""
    hijack = org.invite(org.c, "member", org.root.public_hex)
    assert org.fold().valid[hijack] is True  # the invite itself is in-scope
    rv = org.revoke_event(org.c, org.founded.founder_claim_id)
    state = org.fold()
    assert state.valid[rv] is False, (
        "C's revoke of the founder's claim was accepted after C merely "
        "named the root key in an invite"
    )
    assert org.founded.founder_persona_pub in state.members


def test_member_cannot_revoke_another_members_key_by_naming_it(org):
    """A member cannot revoke another member's key by first naming it in an
    invite: after C invites D's current key, C's target_key revoke of D is
    rejected and D's key stays unrevoked and usable."""
    org.invite(org.c, "member", org.d.public_hex)
    rv = org.revoke_key(org.c, org.d.public_hex)
    state = org.fold()
    assert state.valid[rv] is False, (
        "C's target_key revoke of D was accepted after C merely named D's "
        "key in an invite"
    )
    assert not state.key_revoked(org.d.public_hex)
    assert state.holds(org.d.public_hex, "link:publish")


def test_removed_member_keeps_no_authority_gained_from_unheld_key(org):
    """Removing C does not leave behind authority C gained: after C names
    the root key in an invite and is then removed by the root, a revoke C
    signs against the founding owner's claim is still rejected."""
    org.invite(org.c, "member", org.root.public_hex)
    removal = org.revoke_event(org.root, org.c_claim)
    assert org.fold().valid[removal] is True
    assert org.c.public_hex not in org.fold().members
    rv = org.revoke_event(org.c, org.founded.founder_claim_id)
    state = org.fold()
    assert state.valid[rv] is False, (
        "an already-removed C still revoked the founder's claim"
    )
    assert org.founded.founder_persona_pub in state.members
