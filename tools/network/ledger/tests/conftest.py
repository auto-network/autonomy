"""Shared harness: a Sim builder over a live ledger, plus a seeded random
DAG generator for the L1 determinism property tests.

All timestamps are fixed integers derived from a monotone per-Sim counter,
so every test is deterministic. Concurrency is constructed by passing
explicit ``parents`` instead of the current heads.
"""

from __future__ import annotations

import hashlib
import itertools
import random

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import (
    HLC,
    Event,
    Ledger,
    fold,
    make_event,
    mint_grant_nonce,
    sign_approval,
    sign_rotate_continuity,
    sign_delegate_proof,
    sign_rekey_continuity,
    sign_rotate_recovery,
)

ORG = "33333333-3333-4333-8333-333333333333"
T0 = 1_800_000_000_000  # unix ms
FAR = T0 + 10**9


def key(k) -> str:
    return k.public_hex if isinstance(k, KeyPair) else k


class Sim:
    """A ledger under construction, with an org root and event helpers.

    Every helper returns the new event id. ``parents=None`` means "the
    current heads"; pass explicit parents to build concurrent branches.
    """

    def __init__(self, org: str = ORG, recovery_key=None):
        self.root = KeyPair.generate()
        self.ledger = Ledger()
        self._ts = T0
        self.recovery_key = recovery_key
        payload = {"type": "genesis", "org": org, "root_pub": self.root.public_hex}
        if recovery_key is not None:
            payload["recovery"] = {
                "policy": "recovery-key",
                "recovery_pub": recovery_key.public_hex,
            }
        self.genesis_id = self.emit(self.root, payload, parents=[])

    def next_ts(self) -> int:
        self._ts += 1_000
        return self._ts

    def emit(self, author: KeyPair, payload: dict, parents=None, ts=None) -> str:
        if parents is None:
            parents = self.ledger.heads()
        hlc = HLC(ts if ts is not None else self.next_ts())
        return self.ledger.add(make_event(author, payload, parents, hlc))

    def fold(self, heads=None, now=None):
        return fold(self.ledger, heads=heads, now=now)

    # -- event helpers -----------------------------------------------------------

    def delegate(self, author, child, scope, redelegate=False, parents=None,
                 ttl=None, ts=None, proof=None, nonce=None):
        # The named child signs the grant's full terms + nonce (auto-le0kg
        # v2): pass a KeyPair, or supply an explicit (possibly bogus) proof
        # for refusal tests. Pass ``nonce`` to replay one deliberately.
        if nonce is None:
            nonce = mint_grant_nonce()
        if proof is None:
            proof = sign_delegate_proof(
                child, self.genesis_id, key(author), scope,
                can_redelegate=redelegate, ttl=ttl, grant_nonce=nonce,
            )
        payload = {
            "type": "delegate",
            "child_pub": key(child),
            "scope": sorted(set(scope)),
            "can_redelegate": redelegate,
            "grant_nonce": nonce,
            "proof": proof,
        }
        if ttl is not None:
            payload["ttl"] = ttl
        return self.emit(author, payload, parents=parents, ts=ts)

    def revoke_event(self, author, target_id, parents=None, reason=None):
        payload = {"type": "revoke", "target_event": target_id}
        if reason is not None:
            payload["reason"] = reason
        return self.emit(author, payload, parents=parents)

    def revoke_key(self, author, target, parents=None):
        return self.emit(
            author, {"type": "revoke", "target_key": key(target)}, parents=parents
        )

    def role_define(
        self, author, name, scope_set=(), requires="self", version=1, parents=None,
        approver_threshold=None, content_granting=True,
    ):
        payload = {
            "type": "role.define",
            "name": name,
            "scope_set": sorted(set(scope_set)),
            "claim_requires": requires,
            "version": version,
        }
        if approver_threshold is not None:
            payload["approver_threshold"] = {
                "kind": "static", "count": approver_threshold,
            }
        if not content_granting:
            payload["content_granting"] = False
        return self.emit(author, payload, parents=parents)

    def role_grant(self, author, persona, role, parents=None):
        return self.emit(
            author,
            {"type": "role.grant", "persona": key(persona), "role": role},
            parents=parents,
        )

    def role_revoke(self, author, persona, role, parents=None):
        return self.emit(
            author,
            {"type": "role.revoke", "persona": key(persona), "role": role},
            parents=parents,
        )

    def invite(self, author, role, invite_key=None, token_hash=None, expiry=FAR,
               parents=None, max_uses=None):
        payload = {
            "type": "invite",
            "granted_role": role,
            "expiry": expiry,
            "sponsor": author.public_hex,
        }
        if token_hash is not None:
            payload["token_hash"] = token_hash
        else:
            payload["invite_pub"] = key(invite_key)
        if max_uses is not None:
            payload["max_uses"] = max_uses
        return self.emit(author, payload, parents=parents)

    def claim(
        self,
        invite_id,
        signer,
        persona,
        approvers=(),
        token=None,
        profile=None,
        parents=None,
        ts=None,
        recovery=None,
    ):
        payload = {
            "type": "member.claim",
            "invite_ref": invite_id,
            "persona_pub": key(persona),
            "profile": profile if profile is not None else {},
            "approvals": [],
        }
        if token is not None:
            payload["token"] = token
        if recovery is not None:
            payload["recovery"] = recovery
        approvals = [sign_approval(a, "member.claim", payload) for a in approvers]
        payload["approvals"] = sorted(approvals, key=lambda e: e["key"])
        return self.emit(signer, payload, parents=parents, ts=ts)

    def rekey(self, signer, persona, old, new, approvers=(),
              continuity=None, parents=None, recovery_sig=None):
        payload = {
            "type": "member.rekey",
            "persona": key(persona),
            "old_pub": key(old),
            "new_pub": key(new),
            "continuity": continuity
            if continuity is not None
            else sign_rekey_continuity(new, key(persona), key(old)),
            "approvals": [],
        }
        if recovery_sig is not None:
            payload["recovery_sig"] = recovery_sig
        approvals = [sign_approval(a, "member.rekey", payload) for a in approvers]
        payload["approvals"] = sorted(approvals, key=lambda e: e["key"])
        return self.emit(signer, payload, parents=parents)

    def rotate(self, signer, new_key, continuity=None, parents=None,
               recovery_key=None, recovery_continuity=None):
        payload = {
            "type": "key.rotate",
            "old_pub": signer.public_hex,
            "new_pub": new_key.public_hex,
            "continuity": continuity
            if continuity is not None
            else sign_rotate_continuity(new_key, signer.public_hex),
        }
        if recovery_continuity is not None:
            payload["recovery_continuity"] = recovery_continuity
        elif recovery_key is not None:
            payload["recovery_continuity"] = sign_rotate_recovery(
                recovery_key, self.genesis_id, signer.public_hex, new_key.public_hex
            )
        return self.emit(signer, payload, parents=parents)

    def checkpoint(self, author, state_hash=None, parents=None):
        return self.emit(
            author,
            {
                "type": "checkpoint",
                "state_hash": state_hash or "ab" * 32,
                "signers": [author.public_hex],
            },
            parents=parents,
        )


@pytest.fixture
def sim() -> Sim:
    return Sim()


# -- random DAG generation (L1 property tests) -------------------------------------

SCOPE_POOL = [
    "link:publish",
    "link:revoke",
    "invite:member",
    "invite:guest",
    "role:define",
    "role:grant:member",
    "role:grant:guest",
    "checkpoint",
    "tunnel:serve",
    "role:grant:*",
]
ROLE_POOL = ["member", "guest"]


def random_events(seed: int, n: int = 40) -> list:
    """A structurally valid random DAG of *n* events (plus genesis and two
    role definitions), authored by a small key pool with random parent
    choices — plenty of concurrency, plenty of semantically invalid events.
    The fold's judgement over the whole mess is what L1 pins down.
    """
    rng = random.Random(seed)
    root = KeyPair.generate()
    ledger = Ledger()
    events = []
    ts_of = {}

    def emit(author, payload, parents, ts):
        ev = make_event(author, payload, sorted(set(parents)), HLC(ts))
        ledger.add(ev)
        events.append(ev)
        ts_of[ev.event_id] = ts
        return ev.event_id

    gid = emit(root, {"type": "genesis", "org": ORG, "root_pub": root.public_hex}, [], T0)

    keys = [root] + [KeyPair.generate() for _ in range(6)]
    pending_invites = []  # (invite_id, invite_key, role)

    def pick_parents():
        ids = list(ts_of)
        count = min(len(ids), rng.choice([1, 1, 1, 2, 2, 3]))
        return rng.sample(ids, count)

    def next_ts(parents):
        return max(ts_of[p] for p in parents) + rng.randint(1, 5)

    for name in ROLE_POOL:
        emit(
            root,
            {
                "type": "role.define",
                "name": name,
                "scope_set": sorted(rng.sample(SCOPE_POOL[:4], 2)),
                "claim_requires": rng.choice(["self", "sponsor"]),
                "version": 1,
            },
            [gid],
            T0 + rng.randint(1, 5),
        )

    for _ in range(n):
        parents = pick_parents()
        ts = next_ts(parents)
        author = rng.choice(keys)
        op = rng.choices(
            ["delegate", "revoke_event", "revoke_key", "role.define", "role.grant",
             "role.revoke", "invite", "claim", "checkpoint"],
            weights=[30, 12, 8, 6, 10, 6, 12, 10, 6],
        )[0]

        if op == "delegate":
            if rng.random() < 0.3:
                keys.append(KeyPair.generate())
            child = rng.choice(keys)
            _scope = sorted(set(rng.sample(SCOPE_POOL, rng.randint(1, 4))))
            _redeleg = rng.random() < 0.5
            # rng-derived so the fuzz stays reproducible under its seed.
            _nonce = "%064x" % rng.getrandbits(256)
            emit(
                author,
                {
                    "type": "delegate",
                    "child_pub": child.public_hex,
                    "scope": _scope,
                    "can_redelegate": _redeleg,
                    "grant_nonce": _nonce,
                    "proof": sign_delegate_proof(
                        child, gid, author.public_hex, _scope,
                        can_redelegate=_redeleg, grant_nonce=_nonce,
                    ),
                },
                parents,
                ts,
            )
        elif op == "revoke_event":
            emit(
                author,
                {"type": "revoke", "target_event": rng.choice(list(ts_of))},
                parents,
                ts,
            )
        elif op == "revoke_key":
            emit(
                author,
                {"type": "revoke", "target_key": rng.choice(keys).public_hex},
                parents,
                ts,
            )
        elif op == "role.define":
            emit(
                author,
                {
                    "type": "role.define",
                    "name": rng.choice(ROLE_POOL),
                    "scope_set": sorted(set(rng.sample(SCOPE_POOL, rng.randint(0, 3)))),
                    "claim_requires": rng.choice(["self", "sponsor", "admin-ack"]),
                    "version": rng.randint(1, 3),
                },
                parents,
                ts,
            )
        elif op == "role.grant":
            emit(
                author,
                {
                    "type": "role.grant",
                    "persona": rng.choice(keys).public_hex,
                    "role": rng.choice(ROLE_POOL),
                },
                parents,
                ts,
            )
        elif op == "role.revoke":
            emit(
                author,
                {
                    "type": "role.revoke",
                    "persona": rng.choice(keys).public_hex,
                    "role": rng.choice(ROLE_POOL),
                },
                parents,
                ts,
            )
        elif op == "invite":
            persona = KeyPair.generate()  # the invite binds the persona's key
            role = rng.choice(ROLE_POOL)
            iid = emit(
                author,
                {
                    "type": "invite",
                    "invite_pub": persona.public_hex,
                    "granted_role": role,
                    "expiry": FAR,
                    "sponsor": author.public_hex,
                },
                parents,
                ts,
            )
            pending_invites.append((iid, persona, role))
        elif op == "claim":
            if not pending_invites:
                continue
            iid, persona, _role = rng.choice(pending_invites)
            if rng.random() < 0.7 and iid in ts_of:
                parents = sorted(set(parents) | {iid})
                ts = next_ts(parents)
            emit(
                persona,
                {
                    "type": "member.claim",
                    "invite_ref": iid,
                    "persona_pub": persona.public_hex,
                    "profile": {},
                    "approvals": [],
                },
                parents,
                ts,
            )
        elif op == "checkpoint":
            emit(
                author,
                {
                    "type": "checkpoint",
                    "state_hash": hashlib.sha256(str(rng.random()).encode()).hexdigest(),
                    "signers": [author.public_hex],
                },
                parents,
                ts,
            )

    return events


def shuffled_ledger(events, rng) -> Ledger:
    batch = list(events)
    rng.shuffle(batch)
    ledger = Ledger()
    ledger.ingest(batch)
    return ledger


def NO_RECIPIENT(genesis_id):
    """Test-only seam for found_org_ledger / resume_org_founding: build the
    founder a version-1 credential ON PURPOSE (no ORG persona class
    recipient). Production foundings pass the personal-store anchor's
    recipient (auto-j7zm6)."""
    return None


# -- a state depends on nothing but its heads' ancestors ---------------------------


def _answers(state, ids, personas):
    """What a state says when asked, beside its tables."""
    def may(author, claim_id):
        try:
            return state.may_revoke_member(author, claim_id)
        except Exception as exc:  # noqa: BLE001 - a refusal is an answer too
            return type(exc).__name__
    return (
        [state.precedes(a, b) for a, b in itertools.product(ids, ids)],
        [state.claim_revoked(p) for p in personas],
        [may(a, m) for a in personas for m in sorted(x.claim_id for x in state.members.values())],
    )


def check_ancestors_only(ledger, heads) -> None:
    """The state at *heads* in the whole ledger is the one in a ledger that
    holds only their ancestors, also after ``let_go``. Kept states of a private
    group's chain are carried over to the next chain because of this."""
    whole = fold(ledger, heads=list(heads))
    keep = ledger.ancestry(heads)
    small = Ledger()
    small.ingest([e for e in ledger.events() if e.event_id in keep])
    alone = fold(small, heads=list(heads))

    def tables(state):
        return {k: v for k, v in vars(state).items() if k != "_folder"}

    ids = sorted(keep)[:5] + sorted(ledger.all_ids() - keep)[:1]
    personas = sorted(alone.claimed_personas) + [alone.root, "00" * 32]
    expected = (alone.fingerprint(), tables(alone), _answers(alone, ids, personas))
    assert (whole.fingerprint(), tables(whole), _answers(whole, ids, personas)) == expected
    whole.let_go(ledger)
    assert (whole.fingerprint(), tables(whole), _answers(whole, ids, personas)) == expected


@pytest.fixture(autouse=True)
def every_ledger_is_checked_for_ancestors_only(monkeypatch):
    """Runs behind every test here, on the largest ledgers it built."""
    made, init = [], Ledger.__init__

    def remember(self, *args, **kwargs):
        init(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(Ledger, "__init__", remember)
    yield
    monkeypatch.setattr(Ledger, "__init__", init)
    rng = random.Random(7)
    largest = sorted((x for x in made if type(x) is Ledger and len(x.all_ids()) > 3),
                     key=lambda x: -len(x.all_ids()))[:2]
    for ledger in largest:
        ids = sorted(ledger.all_ids())
        for heads in [(i,) for i in rng.sample(ids, min(6, len(ids)))] + [tuple(rng.sample(ids, 2))]:
            check_ancestors_only(ledger, heads)
