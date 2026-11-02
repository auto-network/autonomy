"""Real ledger events for the member-removal tests (auto-r2lpw.18): admit a
member on a key-bound invitation, appended to a founded org ledger exactly as
the production events are shaped, and charter a secret group, held in a
member's private view and never appended (graph://912cc9da-fb3 §2a)."""
from __future__ import annotations

import dataclasses

from tools.network.idkit import KeyPair
from tools.network.ledger.events import HLC, make_event
from tools.network.storagekit.groups import create_charter, ledger_payload


def admit(store, sponsor: KeyPair, persona: KeyPair, ts: int, role: str = "owner") -> str:
    """Admit *persona* on a key-bound invite *sponsor* mints; return the claim id."""
    invite_id = store.append(make_event(
        sponsor,
        {
            "type": "invite",
            "granted_role": role,
            "expiry": ts + 100_000_000_000,
            "sponsor": sponsor.public_hex,
            "invite_pub": persona.public_hex,
        },
        list(store.heads()),
        HLC(ts, 0),
    ))
    return store.append(make_event(
        persona,
        {
            "type": "member.claim",
            "invite_ref": invite_id,
            "persona_pub": persona.public_hex,
            "profile": {},
            "approvals": [],
        },
        list(store.heads()),
        HLC(ts, 1),
    ))


def retired_public_charter(author: KeyPair, name: str, admins, members, created_hlc):
    """A PUBLIC charter: the form chartered before public placement was
    retired (graph://912cc9da-fb3 §2g), which stays on the organization
    ledger as residue the fold treats as inert."""
    private = create_charter(author, name, admins, members, created_hlc)
    unsigned = dataclasses.replace(private, visibility="public", signature="")
    return dataclasses.replace(unsigned, signature=author.sign(unsigned.signing_input()).hex())


def private_charter_event(store, author: KeyPair, members, ts: int, name: str = "infra"):
    """A private group of *members* chartered by *author* (admin): the signed
    event citing the ledger's heads, as a member's private view holds it.
    Returns ``(event, group_id)``; fold it over
    ``private_log.augmented_ledger``."""
    charter = create_charter(author, name, [author.public_hex], list(members), (ts, 0))
    event = make_event(author, ledger_payload(charter), list(store.heads()), HLC(ts, 0))
    return event, charter.group_id


def group_event_count(store) -> int:
    return sum(1 for e in store.events() if e.type.startswith("group."))
