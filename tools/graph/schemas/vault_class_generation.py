"""``autonomy.org.vault.class-generation`` — one organization audience's
secured-layer generation (auto-189ri, graph://52d41773-fb9 §7.1).

Every audience (the organization, or a chartered secret group) has a secured
layer: a policy class whose generations are wrapped only to the audience's
members' ORG persona class recipients. A row is one generation, signed by its
author's persona; a later row naming the same ``gen_id`` is that generation
extended to a newcomer. The class has no membership of its own: a row is
valid only against the audience at the frontier it cites
(``tools/vault/org_secured_layer.py``). Minting, extending and cycling run in
the member's browser; no class key is ever in a row.
"""

from __future__ import annotations

from .registry import (
    SettingSchema,
    append_only_log,
    field,
    home,
    publication_band,
    signer,
)

CLASS_GENERATION_SET_ID = "autonomy.org.vault.class-generation"
CLASS_GENERATION_REVISION = 1


SYNOPSIS = {
    "summary": (
        "One secured-layer generation of an organization audience (the "
        "organization, or a secret group): a class key wrapped to each "
        "member's ORG persona class recipient, persona-signed, holding no "
        "secret."
    ),
    "nouns": [
        "secured layer", "class generation", "policy class", "audience",
        "secret group", "cycle", "extend",
    ],
    "related_set_ids": [
        "autonomy.org.vault.audited#1",
        "autonomy.vault.policy-class#1",
    ],
}


@home("organization")
@publication_band(max="raw")
@append_only_log(strict=True, key="audience:gen_id")
@signer("persona")
class OrgClassGenerationV1(SettingSchema):
    """One generation of an audience's secured layer, or its extension."""

    set_id = CLASS_GENERATION_SET_ID
    schema_revision = CLASS_GENERATION_REVISION

    class_id: str = field(
        required=True,
        description="The audience: the organization's genesis id, or a group_id.",
    )
    gen_id: str = field(required=True, description="The generation's id.")
    frontier: list = field(
        required=True,
        description="The organization ledger heads the wraps were computed at.",
    )
    minted_at: str = field(
        required=True,
        description=(
            "ISO-8601 UTC time the generation was minted, set by the minting "
            "browser and copied unchanged by every extension: when the key was "
            "last cycled (§7.2 flow 7a)."
        ),
    )
    sealing_public_key: str = field(
        required=True,
        description="The generation's public sealing key (64 lowercase hex).",
    )
    wraps: list = field(
        required=True,
        description=(
            "One wrap per audience member with a published recipient: "
            "{factor_id (persona), factor_type 'organization-persona', role "
            "'single', public_key (the ORG persona class recipient), wrapped}."
        ),
    )
