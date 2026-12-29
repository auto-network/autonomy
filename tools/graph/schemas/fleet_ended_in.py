"""``autonomy.fleet.ended-in``: which of a person's organizations were told that
a computer of theirs is out, and by which key (autonomy.org.ended-computer).

A key says nothing of the computer it belongs to, and working it out needs the
person's root. So the removal keeps the pair here, for the page that says who
hasn't been told yet. The word itself is the signed row in the organization:
one that isn't there was not told, whatever stands here.
"""

from __future__ import annotations

from .registry import SettingSchema, field, home, keyed_per_entity, publication_band

ENDED_IN_SET_ID = "autonomy.fleet.ended-in"
ENDED_IN_REVISION = 1

SYNOPSIS = {
    "summary": "The key a removed computer used in an organization that was told of the removal.",
    "nouns": ["removed computer", "organization", "ended key"],
    "related_set_ids": ["autonomy.org.ended-computer#1", "autonomy.fleet.roster#2"],
}


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="machine_id:genesis_id")
class FleetEndedInV1(SettingSchema):
    """One removed computer in one organization."""

    set_id = ENDED_IN_SET_ID
    schema_revision = ENDED_IN_REVISION

    key: str = field(required=True, description="The public key it used there (64 hex).")
