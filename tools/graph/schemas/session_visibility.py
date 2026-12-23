"""``dashboard.session.visibility#1``: whose sessions an organization's session
sees (operator, 2026-12-23; enforced by tools/dashboard/session_visibility.py).

One row in the operator's own store, so every machine of theirs answers alike.
Written only by the dashboard, on the operator's own request: a session cannot
open itself a view with ``graph set``.
"""
from __future__ import annotations

from tools.graph.schemas.registry import (
    SettingSchema,
    field,
    home,
    publication_band,
    singleton,
    written_by,
)

SESSION_VISIBILITY_SET_ID = "dashboard.session.visibility"
SESSION_VISIBILITY_REVISION = 1
SESSION_VISIBILITY_KEY = "default"
OWN, ALL = "own", "all"


@publication_band(min="raw", max="raw")
@home("personal")
@singleton(key=SESSION_VISIBILITY_KEY)
@written_by("dashboard")
class SessionVisibilityV1(SettingSchema):
    """What an organization's session sees of other sessions."""

    set_id = SESSION_VISIBILITY_SET_ID
    schema_revision = SESSION_VISIBILITY_REVISION

    sees: str = field(
        required=True, enum=[OWN, ALL],
        description="own: its own organization's sessions and the host terminals. all: every session. Without a row it is own.")
