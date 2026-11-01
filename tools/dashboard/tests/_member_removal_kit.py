"""Real ledger events for the member-removal tests (auto-r2lpw.18): admit a
member on a key-bound invitation and charter a secret group, both appended
to a founded org ledger exactly as the production events are shaped."""
from __future__ import annotations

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


def charter_group(store, author: KeyPair, members, ts: int, name: str = "infra") -> str:
    """Charter a secret group with *author* as admin; return its group id."""
    charter = create_charter(author, name, [author.public_hex], list(members), (ts, 0))
    store.append(make_event(
        author, ledger_payload(charter), list(store.heads()), HLC(ts, 0),
    ))
    return charter.group_id


def group_event_count(store) -> int:
    return sum(1 for e in store.events() if e.type.startswith("group."))
