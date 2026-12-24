"""autonomy.network.own-name-ticket#1: a name this computer gave back when a
set-up was started again, and the ticket that takes it again
(tools/network/registry/names.py).

Home: the machine. The person it belonged to is gone with the set-up, so it
belongs to the computer, and it is right on no other. Good for one name only
and for 90 days; the registry keeps just its fingerprint. Key: the name.
"""

from __future__ import annotations

from tools.graph.schemas.registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)

SYNOPSIS = {
    "summary": "Names this computer gave back when a set-up started again, with their tickets",
    "nouns": ["own name", "address", "set-up", "start again"],
    "related_set_ids": ["autonomy.network.serve-zone#1"],
}

OWN_NAME_TICKET_SET_ID = "autonomy.network.own-name-ticket"
OWN_NAME_TICKET_REVISION = 1


@publication_band(max="raw")
@home("machine")
@keyed_per_entity(key_strategy="name")
class OwnNameTicketV1(SettingSchema):
    """One name given back on this computer."""

    set_id = OWN_NAME_TICKET_SET_ID
    schema_revision = OWN_NAME_TICKET_REVISION

    ticket: str = field(required=True, description="64 hex digits; shown to the registry to take the name again.")
    given_back_at: float = field(required=True, description="Epoch seconds.")
