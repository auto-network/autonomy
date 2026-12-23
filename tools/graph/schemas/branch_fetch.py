"""``autonomy.branch_fetch.ended#1`` — a ``branch_fetch`` grant the operator took
back (tools/dashboard/branch_fetch_central.py). Keyed by the approval that
granted it; the row's presence ends the grant on every machine of the operator.
"""

from __future__ import annotations

from tools.graph.schemas.registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    written_by,
)

BRANCH_FETCH_ENDED_SET_ID = "autonomy.branch_fetch.ended"
BRANCH_FETCH_ENDED_REVISION = 1

SYNOPSIS = {
    "summary": (
        "A session's permission to fetch other machines' branches that the "
        "operator took back, keyed by the approval that granted it."
    ),
    "nouns": ["branch fetch", "landing permission"],
    "related_set_ids": [],
}


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="approval_id")
@written_by("dashboard")
class BranchFetchEndedV1(SettingSchema):
    """One grant taken back."""

    set_id = BRANCH_FETCH_ENDED_SET_ID
    schema_revision = BRANCH_FETCH_ENDED_REVISION

    session: str = field(required=True, description="The session that held the grant.")
    at: str = field(required=True, description="ISO-8601, UTC.")
