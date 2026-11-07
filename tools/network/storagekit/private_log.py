"""A member's augmented ledger: the organization's events plus private group events.

A private group's charter and membership events are full signed ledger
events that never enter the replicated organization ledger (design of record
graph://912cc9da-fb3 §2a). A member who can open them folds them together
with the public events in one in-memory :class:`Ledger`, and runs the
unchanged ``fold``: ``FoldState.groups`` then includes the private groups,
and ⊆, cascade (intersection with the roster), concurrent-revoke-outranks,
the admin-set rule and the per-group loss heads all apply as written. The
ledger's own ancestry is the union ancestry acceptance needs.

This module takes the DECRYPTED private events as its input; where they are
stored and how they are opened is the envelope pool's (B2), and joining the
two is B3's.

A private event's parents are the organization heads plus its group's heads,
so organization events never cite a private one. A private event is only ever
a group record or a group's content entry: any other kind of event carried
privately would give the members who hold it a different organization fold
from everyone else. A content entry changes no organization state.
"""

from __future__ import annotations

from tools.network.ledger import Ledger, fold

from .errors import MalformedRecordError
from .groups import CHARTER_EVENT, EVENT_TYPE_FOR_OP, record_from_ledger_payload

#: A private group's content entry: every row of the group (content or
#: secured-layer generation) counts only through one (auto-9wy3r.1).
CONTENT_EVENT = "group.content"
PRIVATE_EVENT_TYPES = frozenset({CHARTER_EVENT, *EVENT_TYPE_FOR_OP.values(), CONTENT_EVENT})


def event_group_id(event) -> str:
    """The group a private event belongs to: a content entry names it, a
    charter, add or remove carries it as its record's charter id."""
    if event.type == CONTENT_EVENT:
        return event.payload["group_id"]
    return record_from_ledger_payload(event.payload).charter_id


def content_entry_payload(group_id: str, digest: str, signer: str, object_id: str) -> dict:
    """The payload of the entry that anchors one row in the group's chain:
    the row (its digest and signer) and the slot it writes (*object_id*)."""
    return {"type": CONTENT_EVENT, "group_id": group_id, "digest": digest, "signer": signer,
            "object": object_id}


def augmented_ledger(public: Ledger, private_events) -> Ledger:
    """A fresh in-memory ledger holding *public*'s events and *private_events*.

    Raises :class:`MalformedRecordError` for a private event that is not a
    group charter, add or remove, and the ledger's own errors for one that
    does not verify or whose parents are in neither set.
    """
    private_events = list(private_events)
    for event in private_events:
        if event.type not in PRIVATE_EVENT_TYPES:
            raise MalformedRecordError(
                f"a private event must be a group record, not {event.type!r}"
            )
    ledger = Ledger()
    ledger.ingest([*public.events(), *private_events])
    return ledger


def ledger_seams(ledger: Ledger, now=None) -> tuple:
    """``(frontier, fold_at, ancestry)`` over *ledger*, in the shape a vault
    sealer's ``ledger_provider`` returns."""
    return (
        fold(ledger, now=now),
        lambda heads: fold(ledger, heads=list(heads), now=now),
        ledger.ancestry,
    )
