"""``autonomy.host.release#1``: one audited vault value released to host processes.

A host cron job or a sidecar container cannot open the vault. The dashboard
can, so on every vault unlock it writes the value each row names into the
host's ramfs key cache, one value per file
(``/run/autonomy-keycache/<subdir>/<file>``, tools/dashboard/host_release.py).

Key: ``<subdir>:<file>``, the released file itself, so two rows can never
claim one file. The rows of one *subdir* are one consumer's set and are
released all or nothing.

Home: the operator's personal store. The row decides that a secret of the
operator's own audited vault is written to a file on their machines, so it is
theirs, the same on each machine, and never an organization's: the set
declares no organization namespace, so an organization session's write is
refused by its home. Secured values are not releasable: a row names only an
``autonomy.vault.audited`` key.
"""

from __future__ import annotations

import re

from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)
from .vault_credential import VAULT_AUDITED_SET_ID

HOST_RELEASE_SET_ID = "autonomy.host.release"
HOST_RELEASE_REVISION = 1

#: One path component: no separator, no leading dot (so no ``..`` and no
#: collision with the writer's own dot-prefixed temporary files).
_COMPONENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

SYNOPSIS = {
    "summary": (
        "One audited vault value the dashboard releases, on every vault "
        "unlock, into a file of the host's ramfs key cache for a host cron "
        "job or sidecar that cannot open the vault. Keyed <subdir>:<file>."
    ),
    "nouns": [
        "host release", "key cache", "keycache", "cron credential",
        "host job secret", "sidecar credential", "released file",
    ],
    "related_set_ids": ["autonomy.vault.audited#1"],
}


def parse_key(key: str) -> tuple[str, str]:
    """``(subdir, file)`` of a row key; SchemaValidationError unless each is
    one plain path component."""
    parts = key.split(":") if isinstance(key, str) else []
    if len(parts) != 2 or not all(_COMPONENT_RE.fullmatch(p) for p in parts):
        raise SchemaValidationError(
            f"{HOST_RELEASE_SET_ID}: the key is <subdir>:<file>, each letters, "
            f"digits, '.', '_' or '-' and not starting with '.', got {key!r}")
    return parts[0], parts[1]


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="subdir:file")
class HostReleaseV1(SettingSchema):
    """One vault value released to one host file."""

    set_id = HOST_RELEASE_SET_ID
    schema_revision = HOST_RELEASE_REVISION

    vault_key: str = field(
        required=True,
        references=VAULT_AUDITED_SET_ID,
        description=(
            "The audited vault key whose value is released, as sealed with "
            "`graph vault seal <key> --tier audited`."
        ),
    )
    purpose: str = field(
        required=True,
        description="Which host job or sidecar reads the file, and what for.",
    )

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        parse_key(key)

    @classmethod
    def validate(cls, payload) -> None:
        super().validate(payload)
        for name in ("vault_key", "purpose"):
            value = payload.get(name) if isinstance(payload, dict) else None
            if isinstance(value, str) and not value.strip():
                raise SchemaValidationError(f"{cls.__name__}: {name!r} must not be empty")
