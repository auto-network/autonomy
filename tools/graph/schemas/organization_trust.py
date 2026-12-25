"""How far the person trusts an organization on their own computers
(agents/organization_trust.py).

The words lie in the personal store, so one holds on all of their computers.
Only the dashboard's own code writes them.
"""

from __future__ import annotations

from tools.graph.schemas.registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    singleton,
    written_by,
)

SET_ID = "autonomy.organization-trust"
BEFORE_SET_ID = "autonomy.organization-trust.before"
ASKED_SET_ID = "autonomy.organization-trust.asked"
BEGAN_SET_ID = "autonomy.machine.organization-trust-began"
SCHEMA_REVISION = 1

SYNOPSIS = {
    "summary": "How far the person trusts each organization's workspaces on their own computers: fully, or inside a box",
    "nouns": ["trust", "organization trust", "full trust", "privileged", "nested docker", "workspace permission"],
    "related_set_ids": ["autonomy.workspace#2", "autonomy.network.persona"],
}


@publication_band(max="raw")
@written_by("dashboard")
@home("personal")
@keyed_per_entity(key_strategy="genesis_id")
class OrganizationTrustV1(SettingSchema):
    """Keyed by the id of the organization's first ledger event, not by its
    name: another organization of the same name has a word of its own."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    full: bool = field(required=True, description="Whether its workspaces may control the computer and use the person's own keys")
    by: str = field(required=True, description="person: they said it; join: from a joining; founder: the joining was of their own; left: they left it")
    said_at: str = field(required=True, description="Since when (ISO time)")


@publication_band(max="raw")
@written_by("dashboard")
@home("personal")
@keyed_per_entity(key_strategy="genesis_id")
class OrganizationTrustBeforeV1(SettingSchema):
    """An organization that was here before there was such a word: it keeps what
    it had. A row of its own, so that it never stands in the way of what the
    person said or of a joining, whichever of their computers was first."""

    set_id = BEFORE_SET_ID
    schema_revision = SCHEMA_REVISION

    at: str = field(required=True, description="When it was found here (ISO time)")


@publication_band(max="raw")
@written_by("dashboard")
@home("personal")
@keyed_per_entity(key_strategy="invite_ref")
class OrganizationTrustAskedV1(SettingSchema):
    """What the person chose when they asked to join by an invitation. It counts
    for nothing until that joining is through: which organization it is about is
    proven only then, so it is kept by the invitation."""

    set_id = ASKED_SET_ID
    schema_revision = SCHEMA_REVISION

    full: bool = field(required=True, description="Whether they chose full trust")
    at: str = field(required=True, description="When (ISO time)")
    genesis: str = field(required=False, description="The id of the organization they joined with it, once that is proven")


@publication_band(max="raw")
@written_by("dashboard")
@home("machine")
@singleton(key="default")
class OrganizationTrustBeganV1(SettingSchema):
    """That this computer has looked once which organizations were here before."""

    set_id = BEGAN_SET_ID
    schema_revision = SCHEMA_REVISION

    at: str = field(required=True, description="When (ISO time)")
