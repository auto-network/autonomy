"""Organization-shared folders: the folder row and its head row
(graph://0fba493b-78d v6, "Synchronization and the folder service").

A shared folder is a directory an organization's agents all read, kept as
one copy on every machine that uses it and changed by one lease-holding
session at a time. Two rows describe it, both homed in the organization so
the existing sync loop replicates them to every member machine like any
other Setting, and both keyed by folder id:

- ``autonomy.org.shared-folder`` — the folder: its name and description,
  and (rev 2) the repository whose bare base-branch mirror it holds, if any.
  Which repository a folder mirrors is a fact about the folder, so it is
  stated here once: every workspace whose repositories include it gets the
  mirror, with no row of its own (operator, 2026-11-30).
- ``autonomy.org.shared-folder-head`` — its current generation: number,
  manifest hash, when it was committed, the commit delta's name (the
  SHA-256 of its bytes) and size, and the folder's size.

History is not a row per generation. Manifests and delta objects are
content-addressed objects moved by RaptorQ, never Settings; a head row is a
few hundred bytes whatever the folder's size. When two machines that could
not reach each other both commit, the sync loop settles the head row on the
newest write everywhere, and every machine follows the winning row by its
manifest hash, never by the higher generation number.
"""

from __future__ import annotations

import re
from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    register_upconverter,
    SettingSchema,
    field,
    home,
    host_readable,
    keyed_per_entity,
    publication_band,
)

SHARED_FOLDER_SET_ID = "autonomy.org.shared-folder"
SHARED_FOLDER_REVISION = 2
SHARED_FOLDER_HEAD_SET_ID = "autonomy.org.shared-folder-head"
SHARED_FOLDER_HEAD_REVISION = 1

#: Both sets whose arrival by sync a folder service must see in that round.
SHARED_FOLDER_SET_IDS = (SHARED_FOLDER_SET_ID, SHARED_FOLDER_HEAD_SET_ID)

SYNOPSIS = {
    "summary": (
        "Organization-shared folders: one row per folder (name, description) "
        "and one head row per folder (generation, manifest hash, commit time, "
        "commit delta name and size, folder size), both keyed by folder id "
        "and replicated by the sync loop."
    ),
    "nouns": [
        "shared folder", "folder head", "generation", "manifest",
        "commit delta", "shared mount", "organization",
    ],
    "related_set_ids": [
        "autonomy.workspace.mount#3",
    ],
}

FOLDER_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def valid_folder_id(value: object) -> bool:
    """Whether *value* is a well-formed folder id (the key of both sets)."""
    return isinstance(value, str) and FOLDER_ID_PATTERN.fullmatch(value) is not None


def _require_int(cls: type, payload: dict, name: str, *, minimum: int) -> int:
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise SchemaValidationError(
            f"{cls.__name__}: {name!r} must be an integer >= {minimum}"
        )
    return value


def _require_hex64(cls: type, payload: dict, name: str) -> None:
    if not _HEX64.fullmatch(str(payload.get(name, ""))):
        raise SchemaValidationError(f"{cls.__name__}: {name!r} must be 64 lowercase hex")


@host_readable
@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="folder_id")
class SharedFolderV1(SettingSchema):
    """One organization-shared folder. The key is the folder id."""

    set_id = SHARED_FOLDER_SET_ID
    schema_revision = 1

    name: str = field(
        required=True,
        description="Short display name for the folder (a title, at most 60 characters)",
    )
    description: str = field(
        required=False, description="What the folder holds and who uses it",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 60:
            raise SchemaValidationError(
                f"{cls.__name__}: 'name' must be 1 to 60 characters"
            )


def git_mirror_repo(payload: Any) -> str | None:
    """The repository name a shared-folder row says it mirrors, or None."""
    mirror = payload.get("git_mirror") if isinstance(payload, dict) else None
    return mirror.get("repo") if isinstance(mirror, dict) else None


@host_readable
@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="folder_id")
class SharedFolderV2(SharedFolderV1):
    """Rev 1 plus ``git_mirror``: the repository whose bare base-branch
    mirror (``<repo>.git`` at the folder's top) the folder holds. The key is
    the folder id."""

    # Declared here, not inherited: registration reads this class's own
    # attributes.
    set_id = SHARED_FOLDER_SET_ID
    schema_revision = SHARED_FOLDER_REVISION

    git_mirror: dict = field(
        required=False,
        description="{repo: <managed repository name>}: the repository whose bare "
                    "base-branch mirror (<repo>.git) this folder holds",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict) or payload.get("git_mirror") is None:
            return
        mirror = payload["git_mirror"]
        repo = mirror.get("repo") if isinstance(mirror, dict) else None
        if not isinstance(mirror, dict) or set(mirror) != {"repo"} or not isinstance(repo, str) \
                or not repo or len(repo) > 200 or "/" in repo or repo in (".", "..") \
                or repo.endswith(".git") or repo.strip() != repo:
            raise SchemaValidationError(
                f"{cls.__name__}: 'git_mirror' must be {{repo: <repository name>}}, "
                f"a name, not a path: {mirror!r}")


# Rev 1 rows mirror nothing: the field is absent.
register_upconverter(SHARED_FOLDER_SET_ID, 1, 2, lambda payload: dict(payload))


@host_readable
@home("organization")
@publication_band(max="raw")
@keyed_per_entity(
    key_strategy="folder_id",
    key_references={"folder_id": SHARED_FOLDER_SET_ID},
)
class SharedFolderHeadV1(SettingSchema):
    """The current generation of one shared folder. The key is the folder id.

    Written by the host that ran the commit. Machines follow the row that
    wins in the sync loop by ``manifest_sha256``; ``generation`` is for
    people, not for ordering. Pullers one generation behind request the
    commit delta by ``delta_sha256``.
    """

    set_id = SHARED_FOLDER_HEAD_SET_ID
    schema_revision = SHARED_FOLDER_HEAD_REVISION

    generation: int = field(
        required=True, description="This generation's number; the first commit is 1",
    )
    manifest_sha256: str = field(
        required=True,
        description="SHA-256 (64 hex) of this generation's manifest; identifies its contents",
    )
    committed_at: int = field(
        required=True, description="Unix seconds the commit was written",
    )
    delta_sha256: str = field(
        required=True,
        description=(
            "SHA-256 (64 hex) of the commit delta object (previous generation "
            "to this one): its name, under which every machine holding it serves it"
        ),
    )
    delta_bytes: int = field(
        required=True, description="Size in bytes of the commit delta object",
    )
    folder_bytes: int = field(
        required=True, description="Total size in bytes of the folder's files at this generation",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _require_int(cls, payload, "generation", minimum=1)
        _require_int(cls, payload, "committed_at", minimum=0)
        _require_int(cls, payload, "delta_bytes", minimum=0)
        _require_int(cls, payload, "folder_bytes", minimum=0)
        _require_hex64(cls, payload, "manifest_sha256")
        _require_hex64(cls, payload, "delta_sha256")
