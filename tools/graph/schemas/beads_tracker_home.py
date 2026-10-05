"""``autonomy.beads.tracker-home#1`` — which machine holds an organization's beads.

An organization's bead tracker is ONE Dolt database on ONE machine: the
history lives there, and there is no replication between trackers. Every
other machine of the operator's fleet reaches it by forwarding its bead
routes to that machine (remote_api, scoped to the caller's organization).

This is a placement fact, not an election. It is written by the machine that
holds the tracker -- when it provisions the organization's database, or, for
a tracker that predates this record, when that machine first sees its own
tracker with no record yet -- and a machine refuses to provision a second
tracker for an organization recorded elsewhere, so two diverging bead
databases cannot arise. Moving a tracker is a deliberate operator step (copy
the database, rewrite this row). It is NOT the fleet's singular-owner
designation (fleet_tunnel_server), which moves freely between machines.

Personal home: the operator's fleet shares it. Keyed by organization slug.
"""

from .registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)

TRACKER_HOME_SET_ID = "autonomy.beads.tracker-home"
TRACKER_HOME_REVISION = 1

SYNOPSIS = {
    "summary": (
        "Which of the operator's machines holds an organization's bead tracker; "
        "other machines forward bead routes there."
    ),
    "nouns": ["bead tracker", "beads home", "tracker placement", "dolt home"],
    "related_set_ids": [],
}


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="org_slug")
class BeadsTrackerHomeV1(SettingSchema):
    """The machine that holds one organization's bead tracker."""

    set_id = TRACKER_HOME_SET_ID
    schema_revision = TRACKER_HOME_REVISION

    machine_pub: str = field(
        required=True,
        description="The holding machine's roster key (machine_pub).",
    )
    recorded_by: str = field(
        default="",
        description="How the row came to be: 'provisioned' or 'existing tracker'.",
    )
