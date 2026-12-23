"""``autonomy.session.base-image-build#1`` — the last build of the session
base images ON THIS MACHINE (auto-eamj8, graph://11b8d0f1-4b0 §6.7).

The base images are the four ``agents/build.sh --core-only`` builds
(autonomy-session, -platform, -host-terminal, -dind). Machine-homed for the
reason ``autonomy.workspace.image-build`` is: docker image stores are
per-machine. Written ONLY by ``agents.image_builder.build_base``; one row.
"""

from __future__ import annotations

from .registry import (
    SchemaValidationError,
    SettingSchema,
    home,
    publication_band,
    singleton,
)


SET_ID = "autonomy.session.base-image-build"
SCHEMA_REVISION = 1

_HEX = set("0123456789abcdef")


SYNOPSIS = {
    "summary": (
        "Per-machine build status of the session base images "
        "(agents/build.sh --core-only)"
    ),
    "nouns": ["base image", "image build", "build status", "session image"],
    "related_set_ids": ["autonomy.workspace.image-build#1"],
}


@publication_band(min="raw", max="curated")
@home("machine")
@singleton
class SessionBaseImageBuildV1(SettingSchema):
    """Shape of an ``autonomy.session.base-image-build#1`` payload."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    _field_metadata: dict[str, dict] = {
        "content_hash": {
            "type": "string",
            "required": True,
            "description": (
                "sha256 hex of the files build.sh builds the base images "
                "from (image_builder.BASE_INPUTS) at the commit this machine "
                "runs. The base images are rebuilt when it hashes "
                "differently."
            ),
        },
        "built_at": {
            "type": "string",
            "required": True,
            "description": "UTC ISO-8601 time the build finished",
        },
        "digest": {
            "type": "string",
            "description": (
                "The base identity on success (image_builder.base_identity: "
                "sha256 hex over the four images' ids); absent on failure"
            ),
        },
        "error": {
            "type": "string",
            "description": "Failure message on a failed build; absent on success",
        },
        "tries": {
            "type": "integer",
            "description": (
                "Failed builds in this series"
            ),
        },
        "next_try_at": {
            "type": "string",
            "description": (
                "UTC ISO-8601 time a failed build is tried again by itself; "
                "absent when it waits for a session or a start"
            ),
        },
        "failed_since": {
            "type": "string",
            "description": (
                "UTC ISO-8601 time of the first failed build for a newer "
                "version while the older images are there, on which sessions "
                "go on starting"
            ),
        },
        "waiting_since": {
            "type": "string",
            "description": (
                "UTC ISO-8601 time since when the renewal waits for full test "
                "passes to end; the next build's record has none"
            ),
        },
    }

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        if bool(payload.get("digest")) == bool(payload.get("error")):
            raise SchemaValidationError(
                f"{cls.__name__}: exactly one of 'digest' (success) or "
                f"'error' (failure) must be present"
            )
        content_hash = payload.get("content_hash", "")
        if len(content_hash) != 64 or not set(content_hash) <= _HEX:
            raise SchemaValidationError(
                f"{cls.__name__}: 'content_hash' must be 64 lowercase hex "
                f"chars (sha256)"
            )
