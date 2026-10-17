"""``autonomy.machine.serve-publish#1`` — THIS machine's record of each serve
link it published for an approved ``serve_publish`` request.

The Central approval replicates to every personal machine; only the machine
whose session asked (its frozen ``result_destination_id``) can bind that
session's container, and this row makes the publication happen once: it is
written ``claimed`` before the reservation and target are written and
completed ``applied`` or ``failed`` after. A ``claimed`` row found later means
the process stopped mid-way; it becomes ``unknown`` and is not retried (the
session simply asks again). It also holds the result the requester polls for.

Machine-homed: the row records a side effect of this machine's publication
engine. Key: the Central approval id.
"""
from __future__ import annotations

from .registry import SettingSchema, field, home, keyed_per_entity, publication_band

SERVE_PUBLISH_SET_ID = "autonomy.machine.serve-publish"
SERVE_PUBLISH_REVISION = 1
PUBLISH_STATES = ("claimed", "applied", "failed", "unknown")

SYNOPSIS = {
    "summary": (
        "This machine's once-only record of a serve link published for an "
        "approved serve_publish request: claimed before the write, then applied, "
        "failed or unknown. Machine-homed, keyed by the Central approval id."
    ),
    "nouns": ["serve publish", "serve link approval", "publication journal"],
    "related_set_ids": [
        "autonomy.central.approval-request#1",
        "autonomy.network.namespace-reservation#1",
        "autonomy.network.service-target#2",
    ],
}


@home("machine")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="approval_id")
class ServePublishV1(SettingSchema):
    """One approved serve-link publication's outcome on this machine."""

    set_id = SERVE_PUBLISH_SET_ID
    schema_revision = SERVE_PUBLISH_REVISION

    state: str = field(required=True, enum=list(PUBLISH_STATES),
                       description="claimed (before the write) | applied | failed | unknown")
    claimed_at: float = field(required=True, description="Epoch seconds the publication was claimed.")
    finished_at: float = field(required=False, description="Epoch seconds the outcome was recorded.")
    result: dict = field(required=False,
                         description="The published reservation and target projections.")
    error: str = field(required=False, description="Why publishing failed, or why it is unknown.")
