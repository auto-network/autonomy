"""The icon of a person's own workspace: which one, and in which color.

It stands for the personal organization wherever organizations show their icon.
The person's photo is something else: it stands for the person. The icons ship
with the software (static/emblems/emblems.json); one that this version doesn't
know shows as the first choice.
"""
from __future__ import annotations

from tools.graph.schemas.registry import SettingSchema, field, home, publication_band, singleton, written_by

EMBLEM_SET_ID = "dashboard.personal.emblem"
EMBLEM_REVISION = 1
EMBLEM_KEY = "mine"

SYNOPSIS = {
    "summary": "The icon and color a person chose for their own workspace.",
    "nouns": ["emblem", "personal icon", "icon of the personal organization"],
    "related_set_ids": ["dashboard.auto.choice"],
}


@publication_band(min="raw", max="raw")
@home("personal")
@singleton(key=EMBLEM_KEY)
@written_by("dashboard")
class DashboardPersonalEmblemV1(SettingSchema):
    """One row: what this person chose."""

    set_id = EMBLEM_SET_ID
    schema_revision = EMBLEM_REVISION

    icon: str = field(default="", description="Id of the icon, such as fingerprint; empty = the first choice")
    color: str = field(default="", description="Id of the color, such as violet; empty = the icon alone")
