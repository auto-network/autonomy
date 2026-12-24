"""``autonomy.commit.identity#1`` — who the operator's session commits are by.

One row per organization, keyed by its slug: the ``name`` and ``email`` every
session commit for that organization is authored, committed and signed off
as. Worktree setup writes it into each session worktree's own config
(``config.worktree``) and a VM session's clone gets it in its launch bundle,
so neither the managed clone's shared config nor anything a session writes
there decides the author (2026-12-01: sessions had written their own
identities into shared clones, and 102 commits went out under one).

An organization with no row gets the person's own name and an address that
gives nothing away (agents/commit_author.py); a row always comes first.

Lives in the operator's own database: it is the operator's identity per
organization, as their signing key is.
"""

from .registry import (
    publication_band,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
)


COMMIT_IDENTITY_SET_ID = "autonomy.commit.identity"
COMMIT_IDENTITY_REVISION = 1


SYNOPSIS = {
    "summary": (
        "Per-organization git author identity (name, email) for session "
        "commits, written into every session worktree and VM clone."
    ),
    "nouns": [
        "commit identity", "git identity", "git author", "user.email",
        "sign-off identity",
    ],
    "related_set_ids": [
        "autonomy.commit.signing-key#1",
        "autonomy.commit.policy#1",
    ],
}


@home("personal")
#: The operator's identity per organization stays in their own database.
@publication_band(max="raw")
@keyed_per_entity(key_strategy="org_slug")
class CommitIdentityV1(SettingSchema):
    """The operator's git identity for one organization's session commits."""

    set_id = COMMIT_IDENTITY_SET_ID
    schema_revision = COMMIT_IDENTITY_REVISION

    name: str = field(required=True, description="git user.name, e.g. 'Jeremy Spilman'.")
    email: str = field(required=True, description="git user.email for this organization.")
