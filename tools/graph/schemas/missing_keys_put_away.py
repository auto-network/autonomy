"""``dashboard.session.missing-keys-put-away#1`` — the missing keys a person
has put away.

A session whose workspace names a key this computer doesn't have starts
without it and says so (auto-7xk6f). Put away, the sentence stays away in
every later session of that workspace here, for the same keys; another key
that is missing is said again.

Machine-homed: which keys are missing is a fact about this computer. One
machine store serves every organization, so the organization is in the key.
"""

from __future__ import annotations

from typing import Any

from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)

SET_ID = "dashboard.session.missing-keys-put-away"
SCHEMA_REVISION = 1

SYNOPSIS = {
    "summary": "The keys a workspace names and this machine lacks, whose notice a person has put away",
    "nouns": ["missing key", "missing secret", "notice", "put away"],
    "related_set_ids": ["autonomy.workspace#1", "autonomy.vault.definition#1"],
}


@publication_band(max="raw")
@home("machine")
@keyed_per_entity(
    key_strategy="org:workspace_id",
    key_references={"workspace_id": "autonomy.workspace"},
)
class MissingKeysPutAwayV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    entries: list = field(
        required=True, description="The vault entries put away, as the workspace names them, never a value",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not all(isinstance(entry, str) and entry for entry in payload["entries"]):
            raise SchemaValidationError(f"{cls.__name__}: 'entries' must be names of vault entries")
