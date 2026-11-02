"""Schema: ``autonomy.vault.definition#1`` — the well-known secret registry.

One row per well-known secret name an organization manages: what the secret
is, how a member obtains it, and where a deposit of it is stored. A
definition holds no secret material and no public identity (a vaulted key's
public half is a result of vaulting it, never a presupposition).

Consumers (graph://52d41773-fb9 §9): the Central ``vault_seal`` deposit
prompt (``tools/dashboard/vault_seal_central.py``: a request for a defined
name shows ``title`` and ``description`` and seals to ``scope``, ``tier``,
``audience`` and ``access``), member onboarding, workspace ``vault_links``,
``graph vault list`` and the workspace doctor. It is never consulted at
release; release checks only the secret.

Organization-homed and advisory: any member may create or update a
definition, and every row in an organization store is signed and attributed
(``@signer``). Bead auto-9ynrc.1.
"""

from __future__ import annotations

from collections.abc import Mapping

from .registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    signer,
)


SET_ID = "autonomy.vault.definition"
SCHEMA_REVISION = 1

#: Each kind names a built-in deposit validator
#: (``tools/dashboard/vault_definition_kinds.py``).
KINDS = ["ssh-private-key", "gpg-private-key", "github-token", "file", "password"]
SCOPES = ["member", "organization"]
TIERS = ["audited", "secured"]
ACCESS = ["dashboard", "session", "all"]
#: The audience that is not a secret group (graph://52d41773-fb9 §5.2).
ORGANIZATION_AUDIENCE = "organization"


SYNOPSIS = {
    "summary": (
        "The organization's well-known secret registry: one definition per "
        "secret name (title, description with creation links, kind, scope, "
        "tier, audience, access, onboard, expiry). Drives the Central "
        "deposit prompt; holds no secret material."
    ),
    "nouns": [
        "secret definition", "well-known secret", "secret registry",
        "deposit prompt", "onboarding secret",
    ],
    "related_set_ids": [
        "autonomy.vault.audited#1",
        "autonomy.vault.secured#1",
        "autonomy.github.credential#1",
    ],
}


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="credential_name")
@signer("delegate")
class VaultDefinitionV1(SettingSchema):
    """One well-known secret name. The key is the name (``github.token``)."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    title: str = field(
        required=True,
        description="Short name of the secret, shown as the deposit prompt's title.",
    )
    description: str = field(
        required=True,
        description=(
            "The deposit prompt text: what the secret is and how to obtain it. "
            "https links (for example a pre-filled GitHub token creation URL) "
            "render clickable."
        ),
    )
    kind: str = field(
        required=True, enum=KINDS,
        description="Selects the built-in validator a deposited value must pass.",
    )
    scope: str = field(
        required=True, enum=SCOPES,
        description=(
            "member: each member deposits their own, into their personal "
            "store. organization: one value in the organization store."
        ),
    )
    tier: str = field(
        required=True, enum=TIERS,
        description="The vault tier a deposit seals to.",
    )
    audience: str = field(
        default=ORGANIZATION_AUDIENCE,
        description=(
            "'organization' or the name of a secret group: who an "
            "organization-scope secret is sealed to by default, for either tier."
        ),
    )
    access: str = field(
        default="all", enum=ACCESS,
        description=(
            "The access stored on the secret at deposit: dashboard (never "
            "delivered into a session), session, or all."
        ),
    )
    onboard: bool = field(
        default=False,
        description=(
            "Whether member onboarding requests it. Member-scope definitions only."
        ),
    )
    expiry: str = field(
        default="",
        description=(
            "Advisory: when the issued credential expires (for example "
            "'365 days'). Not enforced."
        ),
    )


def read_definition(org: str, name: str, *, private: "bool | str | None" = True) -> dict | None:
    """``org``'s registry definition of ``name`` (``autonomy.vault.definition``),
    or ``None`` when the name is not defined there. *private* True also reads
    the member's private groups; a group id reads that one group only; False
    or None reads the organization's own registry only (for a requester who
    is not the member: an organization session is told nothing of a private
    group but its launching workspace's own)."""
    from tools.graph import settings_ops

    row = settings_ops.read_set_key(SET_ID, name, org=org, peers=[])
    payload = (row or {}).get("payload")
    held = dict(payload) if isinstance(payload, Mapping) else None
    # A definition inside a private group this member opens (graph://912cc9da-fb3
    # §2b): its audience is the group it lives in. The same name defined in
    # the organization and a group, or in two groups, is ambiguous (ValueError).
    if not private:
        return held
    private = settings_ops.read_private(org, SET_ID, name,
                                        None if private is True else private)
    if private is None:
        return held
    if held is not None:
        raise ValueError(f"{name!r} is defined in the organization and in a private group")
    return {**private.payload, "audience": private.group_id}
