"""A reviewer's decision to keep a change out of the public repository."""

import re

from tools.graph.schemas.disclosure_verdict import KEY_RE
from tools.graph.schemas.registry import (
    SchemaValidationError, SettingSchema, field, home, keyed_per_entity,
    own_computers_only, publication_band, signer, written_by,
)

SET_ID = "autonomy.disclosure.mark"
REVISION = 1
BLOB_ID = re.compile(r"[0-9a-f]{40}")


@home("organization")
@own_computers_only
@publication_band(min="raw", max="raw")
@keyed_per_entity(key_strategy="disclosure_scan_key")
@written_by("dashboard")
@signer("delegate")
class DisclosureMarkV1(SettingSchema):
    """A publication mark and its protected Git blob IDs."""

    set_id = SET_ID
    schema_revision = REVISION

    marked: bool = field(required=True, description="Whether publication is refused for this change.")
    blobs: list = field(required=True, element=str, description="Git blob IDs of the protected file versions.")
    reviewer: str = field(required=True, description="The reviewer who set or cleared the mark.")

    @classmethod
    def validate_member_key(cls, key):
        if not KEY_RE.fullmatch(key):
            raise SchemaValidationError("A publication mark needs a disclosure scan key.")

    @classmethod
    def validate(cls, payload):
        super().validate(payload)
        if not all(isinstance(blob, str) and BLOB_ID.fullmatch(blob) for blob in payload["blobs"]):
            raise SchemaValidationError("Publication marks require full Git blob IDs.")
        if not payload["reviewer"] or (not payload["marked"] and payload["blobs"]):
            raise SchemaValidationError("A cleared mark has a reviewer and no protected blobs.")
