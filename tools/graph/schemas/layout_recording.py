"""Schema: ``dashboard.layout-recording#1``.

Measurements from the installed iPhone app, kept so a layout fault that only a
real phone shows can be read and replayed. Written by ``POST /api/diag/layout``
(tools/dashboard/layout_recordings.py), which accepts numbers and fixed words
only, and only while the ``layout.recorder_enabled`` feature flag is on.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    append_only_log,
    cache,
    field,
    home,
    publication_band,
)

LAYOUT_RECORDING_SET_ID = "dashboard.layout-recording"
LAYOUT_RECORDING_REVISION = 1
MAX_ROWS = 240

SYNOPSIS = {
    "summary": (
        "Capped log of window, viewport, safe-area, header and composer "
        "positions measured by the installed iPhone app. No content."
    ),
    "nouns": ["layout recording", "viewport recording", "iphone layout", "app height"],
    "related_set_ids": ["dashboard.feature_flags#1"],
}


@home("personal")
@publication_band(max="raw")
@cache(ttl=timedelta(days=30))
@append_only_log
class LayoutRecordingV1(SettingSchema):
    """One recording: the last few minutes of layout measurements."""

    set_id = LAYOUT_RECORDING_SET_ID
    schema_revision = LAYOUT_RECORDING_REVISION

    reason: str = field(required=True, description="Why it was saved: baseline, composer-low, ...")
    recorded_at: float = field(required=True, description="Unix time the server received it.")
    user_agent: str = field(required=True, description="The phone's own version string.")
    page_age_ms: int = field(required=True, description="Milliseconds since the page started.")
    screen: dict = field(required=True, description="Screen width, height and pixel ratio.")
    early: list = field(required=True, description="Readings taken before the recorder loaded.")
    columns: list = field(required=True, description="Column names of each row.")
    rows: list = field(required=True, description="Measurements, oldest first.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if isinstance(payload, dict) and len(payload.get("rows") or []) > MAX_ROWS:
            raise SchemaValidationError(f"rows must hold at most {MAX_ROWS} measurements")
