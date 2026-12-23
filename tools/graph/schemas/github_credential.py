"""Schema: ``autonomy.github.credential#1``.

Which audited vault entry holds the GitHub token the dashboard uses for the
repositories of one owner (a GitHub organization or user account).

The dashboard acts on GitHub host-side with the member's own token, and one
organization's work can span several owners: Anchore's repositories, and the
operator's personal forks of them (``operator-gh/scanner-db``), are reached with
different fine-grained tokens. The repository owner is the one thing every
GitHub operation already knows, so it is the key.

Organization-homed: the row lives in the organization's own database, so an
organization's map can only name that organization's slots of the vault
(``<org>:<name>``) -- the vault read is scoped to the same organization, and
an entry outside that namespace is never opened. The row names a credential,
never holds one; each member's dashboard opens the entry in that member's own
vault.

Design: graph://96a69f45-524 (decision D1); bead auto-0zlbj.
"""

from __future__ import annotations

from .registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)
from .vault_credential import VAULT_AUDITED_SET_ID


SET_ID = "autonomy.github.credential"
SCHEMA_REVISION = 1


SYNOPSIS = {
    "summary": (
        "Maps a GitHub repository owner to the audited vault entry holding "
        "the token the dashboard uses for that owner's repositories. Names "
        "the entry, never the secret."
    ),
    "nouns": [
        "github credential", "github token", "repository owner",
        "owner credential map", "host-side github",
    ],
    "related_set_ids": [
        "autonomy.vault.audited#1",
    ],
}


def entry_here(credential: str, org: str) -> str:
    """The vault entry a row's *credential* names on THIS computer.

    The row is shared by every member, and an organization may be called
    differently on each computer; the part before the colon is its writer's
    name for it and always means the organization the row belongs to (its
    module's rule). A personal store's entries have no such part."""
    from .workspace import _UNPREFIXED_VAULT_STORES

    _, colon, name = credential.partition(":")
    return f"{org}:{name}" if colon and org not in _UNPREFIXED_VAULT_STORES else credential


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="owner")
class GithubCredentialV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    credential: str = field(
        required=True,
        references=VAULT_AUDITED_SET_ID,
        description=(
            "The audited vault entry, ``<org>:<name>`` (for example "
            "``anchore:github.token``), in this organization's namespace. "
            "The key is the repository owner as it appears in "
            "``<owner>/<repo>``."
        ),
    )
