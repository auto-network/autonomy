"""How a person's own Auto looks and sounds: which figure, which voice.

Chosen in the set-up beside the name and later in the profile. It is the
person's, so personal: the same on all their computers. It changes nothing
Auto does or may do. The figures and voices themselves ship with the software
(static/js/your-auto.js); an id this version doesn't know shows as the first.
"""
from __future__ import annotations

from tools.graph.schemas.registry import SettingSchema, field, home, publication_band, singleton, written_by

AUTO_CHOICE_SET_ID = "dashboard.auto.choice"
AUTO_CHOICE_REVISION = 1
AUTO_CHOICE_KEY = "mine"

SYNOPSIS = {
    "summary": "The figure and the voice a person chose for their own Auto.",
    "nouns": ["auto", "figure", "voice", "avatar of auto"],
    "related_set_ids": [],
}


@publication_band(min="raw", max="raw")
@home("personal")
@singleton(key=AUTO_CHOICE_KEY)
@written_by("dashboard")
class DashboardAutoChoiceV1(SettingSchema):
    """One row: what this person chose."""

    set_id = AUTO_CHOICE_SET_ID
    schema_revision = AUTO_CHOICE_REVISION

    figure: str = field(default="", description="Id of the figure, such as flame; empty = the first")
    voice: str = field(default="", description="Id of the voice, such as walt; empty = none chosen")
    aloud: bool = field(default=False, description="Whether Auto's page says its answers, where the computer has a voice")
