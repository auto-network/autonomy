"""The Secrets tab's data: the audiences this member is in (bead B7, auto-zatod).

``GET /api/orgs/{slug}/audiences`` (graph://912cc9da-fb3 §2f). Only an
audience the viewer is a CURRENT member of AND holds an openable content
generation for is listed, so there is never a "pending" section (R6): the
organization, and each private group in this dashboard's private view. A
group the viewer only manages is not listed (coordinator ruling Q1); a
public group is retired placement (D1) and is not listed. No person is
named anywhere (§7.2, 7a): a manager's roster is ``GET /api/vault/groups``.

Everything is read from what this dashboard already holds: the
organization's store (its own audience's rows only, §2d item 5), the
private view, and the key cache. Nothing is written.
"""

from __future__ import annotations

from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
)
from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID

_TIERS = ((ORG_VAULT_AUDITED_SET_ID, "audited"), (ORG_VAULT_SECURED_SET_ID, "secured"))


def _openable_domains(org: str, view, cache) -> set:
    """The storage domains of whose states this dashboard's key cache holds
    a generation key: the organization's (its replicated key control) and,
    with a view, each private group's (the view's in-memory key control)."""
    from tools.network.storagekit.keycontrol import KeyControlStore
    from tools.vault.key_holder import _scoped_db

    held = set((cache.secrets if cache is not None else {}) or {})
    domains = set()
    with KeyControlStore(_scoped_db(ORG_VAULT_AUDITED_SET_ID, org)) as kc:
        domains.update(d.domain_id for sid, d in kc.states.items() if sid in held)
    if view is not None:
        domains.update(d.domain_id for sid, d in view.key_control.states.items() if sid in held)
    return domains


def _credential_names(workspace, org: str) -> set:
    """The ``<org>:<name>`` secret names *workspace* uses: its
    ``credential:`` env values and its vault links."""
    from agents.session_launcher import _credential_keys_in_env

    keys = _credential_keys_in_env(workspace.env) | {link.key for link in workspace.vault_links}
    prefix = f"{org}:"
    return {key[len(prefix):] for key in keys if key.startswith(prefix)}


def _organization_secrets(org: str) -> list:
    """``(name, tier, access)`` of the organization's own rows: a read of
    the organization's vaulted sets ignores rows sealed to any other
    audience (``settings_ops.held_in_organization``)."""
    from tools.graph import settings_ops

    out = []
    for set_id, tier in _TIERS:
        for member in settings_ops.read_set(set_id, org=org, peers=[]).members:
            out.append((member.key, tier, member.vault_access or "all"))
    return out


def _group_secrets(org: str, group_id: str) -> list:
    from tools.graph import settings_ops

    return [(row.key, tier, (row.payload or {}).get("access") or "all")
            for set_id, tier in _TIERS
            for row in settings_ops.list_private(org, set_id, group_id)]


def _organization_definitions(org: str) -> dict:
    """``{name: payload}`` of the organization's own organization-scope
    definitions whose audience is the organization."""
    from tools.graph import settings_ops
    from tools.graph.schemas.vault_definition import ORGANIZATION_AUDIENCE

    out = {}
    for member in settings_ops.read_set(DEFINITION_SET_ID, org=org, peers=[]).members:
        payload = member.payload or {}
        if payload.get("scope") == "organization" \
                and payload.get("audience", ORGANIZATION_AUDIENCE) == ORGANIZATION_AUDIENCE:
            out[member.key] = payload
    return out


def _group_definitions(org: str, group_id: str) -> dict:
    from tools.graph import settings_ops

    return {member.key: member.payload or {}
            for _gid, member in settings_ops.read_private_set(
                org, DEFINITION_SET_ID, group_id=group_id)
            if (member.payload or {}).get("scope") == "organization"}


def _section(audience: dict, key, workspaces: list, secrets: list, definitions: dict,
             uses: dict) -> dict:
    names = {name for name, _tier, _access in secrets}
    return {
        "audience": audience,
        "key": key,
        "workspaces": [{"id": ws.id, "title": ws.name} for ws in workspaces],
        "secrets": [{"name": name, "tier": tier, "access": access,
                     "defined": name in definitions,
                     "used_by": sorted(uses.get(name, ()))}
                    for name, tier, access in sorted(secrets)],
        "definitions_unfilled": [
            {"name": name, "title": d.get("title"), "tier": d.get("tier")}
            for name, d in sorted(definitions.items()) if name not in names],
    }


def _key(generations: dict, audience_id: str):
    current = generations.get(audience_id)
    if current is None:
        return None          # no secured layer yet: its first secured deposit mints one
    return {"generation": current["generation"], "cycled_at": current["minted_at"],
            "cycle_pending": current["cycle_pending"]}


def audiences(org: str, *, view, cache, viewer: "str | None") -> list:
    """§2f: the audiences the key *viewer* (this dashboard's storage
    delegate) is a current member of and holds an openable content
    generation for, in order: the organization, then its private groups
    by name."""
    from agents import workspace_settings
    from tools.graph import org_ops
    from tools.network.ledger import LedgerStore, org_ledger_db_path
    from tools.network.ledger.projections import organization_content_domain_id
    from tools.network.storagekit.acceptance import resolve_member_key
    from tools.vault.org_secured_layer import current_generations, viewer_is_member
    from tools.vault.private_domain import private_groups

    if viewer is None or not org_ledger_db_path(org).exists():
        return []
    if view is not None:
        view.refresh()
        fold = view.seams()[0]
    else:
        with LedgerStore(org_ledger_db_path(org)) as store:
            fold = store.fold()
    openable = _openable_domains(org, view, cache)
    generations = current_generations(org, view=view)
    workspaces = workspace_settings._workspaces_in_org(org)

    groups = []
    for group_id in private_groups(fold):
        view_of = fold.groups[group_id]
        if viewer_is_member(fold, viewer, group_id) and view_of.domain_id in openable:
            groups.append((group_id, view_of.charter))
    group_secrets = {gid: _group_secrets(org, gid) for gid, _charter in groups}

    # Each workspace's names resolve in its own group first, then the
    # organization (session_launcher._resolve_credential).
    uses: dict = {None: {}, **{gid: {} for gid, _c in groups}}
    for ws in workspaces.values():
        own = {name for name, _t, _a in group_secrets.get(ws.audience, ())}
        for name in _credential_names(ws, org):
            target = ws.audience if name in own else None
            if target in uses:
                uses[target].setdefault(name, set()).add(ws.id)

    out = []
    if resolve_member_key(fold, viewer) is not None \
            and organization_content_domain_id(fold.genesis_id) in openable:
        identity = ((org_ops.show_org(org) or {}).get("identity") or {}).get("payload") or {}
        out.append(_section(
            {"kind": "organization", "id": fold.genesis_id,
             "name": identity.get("name") or org, "description": identity.get("byline") or ""},
            _key(generations, fold.genesis_id),
            [ws for ws in workspaces.values() if ws.audience is None],
            _organization_secrets(org), _organization_definitions(org), uses[None]))
    for group_id, charter in sorted(groups, key=lambda g: (g[1].name, g[0])):
        out.append(_section(
            {"kind": "group", "id": group_id, "name": charter.name,
             "description": charter.description},
            _key(generations, group_id),
            [ws for ws in workspaces.values() if ws.audience == group_id],
            group_secrets[group_id], _group_definitions(org, group_id), uses[group_id]))
    return out
