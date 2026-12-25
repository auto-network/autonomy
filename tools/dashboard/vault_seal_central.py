"""Settings-native ``vault_seal``: an agent asks the operator to vault a secret.

The write side of the vault already exists — ``graph vault seal`` seals a value
the caller HOLDS. What no path offered was the other direction: an agent that
needs a credential it does not have, and must ask the operator to deposit it.
This kind is that ask, on Central:

1. The session POSTs ``kind=vault_seal`` naming the credential, the tier and
   why it needs it. The planner freezes the destination from the BEARER (the
   ``<org>:name`` writeback key an org session may address, or the bare
   personal name) — the requester never chooses where its secret lands.
   A name the requester's organization defines in its well-known secret
   registry (``autonomy.vault.definition``, graph://52d41773-fb9 §9) takes
   the definition's title, description and tier, and freezes its kind (the
   deposit validator) and access. An organization-scope audited definition
   deposits into that organization's own store (``autonomy.org.vault.audited``,
   auto-r2lpw.7); an organization-scope secured one is refused until
   auto-r2lpw.10 builds its set.
   The operator may raise the request for themselves (member onboarding,
   auto-9ynrc.2): the requester is then the deciding person, and there is
   no session to wake.
2. Central shows the request; the operator opens it, reads the description,
   types the secret and approves.
3. The browser first POSTs the value to ``/api/vault/deposit/{approval_id}``
   (``vault_routes``), which seals it into the frozen destination through the
   same ``settings_ops.write_by_key`` seam ``graph vault seal`` uses. Only the
   resulting row id crosses back.
4. The decision carries that ``setting_id`` and nothing else; the validator
   proves the row exists at the frozen destination before the resolution is
   committed. A granted ``vault_seal`` therefore always names a deposited
   secret — the record never says "granted" for a secret that was not written.
   (``vault_open`` orders these the other way round — Grant, then deliver —
   because its key must not ride a replicated resolution and delivery can be
   repeated; a deposit's proof is the row itself, so it comes first.)
5. The resolution commit reaches :class:`VaultSealCoordinator` as a Settings
   change event, which wakes the requesting session by task-notification
   (``graph vault read <name>`` is the next step; a secured name still goes
   through ``vault_open``).

The plaintext exists in the browser and, transiently, in the deposit handler.
It is never in a request, a decision, a resolution, an inbox row or a wake.

Mirrors mailbox_central.py / vault_open_central.py (planner, inbox text, HTTP
adapter, coordinator).
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from collections.abc import Mapping
from typing import Any

from tools.dashboard import api_auth
from tools.dashboard.approval_http_bridge import (
    ApprovalHttpBridgeError,
    ApprovalHttpKindAdapter,
    CanonicalLegacyDecision,
)
from tools.dashboard.approval_kind_registry import (
    ApprovalDecisionContext,
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
)
from tools.dashboard.approval_service import (
    ApprovalRequestRefused, ApprovalServiceError, ApprovalStatus,
)
from tools.dashboard.dashboard_access_central import (
    DashboardAccessCoordinator,
    _bounded_approval_id,
)
from tools.dashboard.mailbox_central import _requesting_session
from tools.graph import schemas, settings_ops
from tools.graph.schemas.vault_definition import ORGANIZATION_AUDIENCE, read_definition
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
    VAULT_AUDITED_SET_ID,
    VAULT_CREDENTIAL_REVISION,
    VAULT_SECURED_SET_ID,
)
from tools.vault.storage_object import DASHBOARD_ONLY

logger = logging.getLogger(__name__)

KIND = "vault_seal"
APPLICATION_SCOPE = "vault"
RENDERER_ID = "approval.vault_seal.review"
CONSUMER_ID = "vault_seal.deposit.v1"

#: tier -> set id; the tier is the NAME of the destination set, never a field.
TIER_SET = {
    "secured": VAULT_SECURED_SET_ID,
    "audited": VAULT_AUDITED_SET_ID,
}
#: tier -> the organization-homed set an organization-scope definition
#: deposits to (graph://52d41773-fb9 §7.1); secured arrives with auto-r2lpw.10.
ORGANIZATION_TIER_SET = {
    "audited": ORG_VAULT_AUDITED_SET_ID,
    "secured": ORG_VAULT_SECURED_SET_ID,
}
TIER_LABELS = {
    "secured": "Requires your approval each time it is read",
    "audited": "Released unattended to authorized sessions",
}
DEFAULT_TIER = "secured"

#: A credential name is the whole contract with what consumes it (``github.token``,
#: ``claude.oauth.refresh``): letters, digits, dots, dashes, underscores. The
#: organization prefix is server-derived, so ``:`` is refused outright.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_DESCRIPTION_CHARS = 2000
#: The vault stores UTF-8 text; a 64 KiB bound covers every key file in use
#: and stops a browser from posting an arbitrary blob through the sealer.
MAX_VALUE_BYTES = 64 * 1024
_ALLOWED_REQUEST_FIELDS = {"name", "definition", "tier", "description", "replace"}
_SETTING_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_PERSONA_RE = re.compile(r"^[0-9a-f]{64}$")
_EVENT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
#: A secret-group event (graph://52d41773-fb9 §7.2 flow 9): the operator
#: signs it in the same dialog after a root unlock.
GROUP_OPS = ("charter", "add", "remove", "delete")


def _clean_text(value: Any, *, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApprovalRequestRefused(f"vault_seal {label} must be a non-empty string")
    text = value.strip()
    if len(text) > maximum:
        raise ApprovalRequestRefused(f"vault_seal {label} must be at most {maximum} characters")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in text) or "\x7f" in text:
        raise ApprovalRequestRefused(f"vault_seal {label} must not contain control characters")
    return text


def routed_key(context: ApprovalPlanningContext, set_id: str, name: str) -> str:
    """The only store key this requester may address for ``name``.

    An organization session writes under its bearer-derived ``<org>:`` prefix
    into the operator's personal store (the same derivation ``graph vault
    seal`` and ``vault_open`` use); the operator's terminal naming an
    organization writes under that one (``context.operator_org``); a local or
    personal session otherwise names the operator's own bare key. The
    requester supplies a suffix only.
    """
    if context.operator_org:
        # The operator's terminal named the organization (auto-kx7uo).
        return schemas.derive_org_writeback_key(set_id, context.operator_org, name)
    kind = context.requester_principal_kind
    org = context.requester_org
    if kind == api_auth.ApiPrincipalKind.ORG_SESSION.value and org not in (None, "", "personal"):
        return schemas.derive_org_writeback_key(set_id, org, name)
    return name


def definition_org(context: ApprovalPlanningContext) -> str | None:
    """The organization whose registry defines this requester's names: the
    one the operator's terminal named, or an organization session's own."""
    if context.operator_org:
        return context.operator_org
    org = context.requester_org
    if (context.requester_principal_kind == api_auth.ApiPrincipalKind.ORG_SESSION.value
            and org not in (None, "", "personal")):
        return org
    return None




def operator_display_name() -> str | None:
    """The operator's own name (``autonomy.identity.personal``
    ``display_name``): how a request the operator raised names its requester."""
    from tools.dashboard.personal_profile import personal_identity_member

    member = personal_identity_member()
    payload = member.payload if member is not None else None
    return payload.get("display_name") if isinstance(payload, Mapping) else None


def existing_row_id(set_id: str, key: str) -> str | None:
    """The live base row for ``key`` in the operator's store, or ``None``.

    A pure existence probe: nothing is decrypted, so it answers the same when
    the vault is cold. Both tiers live in the personal store, so ``org=None``.
    """
    return settings_ops._existing_base_id(set_id, VAULT_CREDENTIAL_REVISION, key, None)


def _one_line(value: Any) -> Any:
    """A description written on several lines, as one: Central's approval
    record keeps review text single-line (no control characters), so line
    breaks (LF, CRLF, CR) and tabs are joined with " · " rather than the
    request refused (auto-gf08k)."""
    if not isinstance(value, str):
        return value
    lines = [" ".join(line.split()) for line in value.replace("\r\n", "\n")
             .replace("\r", "\n").split("\n")]
    return " · ".join(line for line in lines if line)


#: How the review presents a request filed by a server-side capability (the
#: browser's sign-in secrets). Set only by :func:`request_from_capability`
#: around its own create; an /api/approvals body never reaches it, and a body
#: field of that name is refused like any unknown field (personal-p26).
_CAPABILITY_PRESENTATION: ContextVar[dict | None] = ContextVar(
    "vault_seal_capability_presentation", default=None)
_ORIGIN_RE = re.compile(r"^https://[a-z0-9.-]{1,253}(?::[0-9]{1,5})?$")
#: The browser capability's own workspace form, "<org>/<workspace>"
#: (plugins/browser/entrypoints/api.py, _WORKSPACE_REF_RE).
_WORKSPACE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}/[a-z0-9][a-z0-9._-]{0,127}$")


def _browser_presentation(value: Any) -> dict:
    """The one presentation a capability may set, validated field by field."""
    if not isinstance(value, Mapping) or set(value) != {
            "kind", "origin", "frame", "field", "workspaces"}:
        raise ValueError("presentation carries kind, origin, frame, field and workspaces")
    if value["kind"] != "browser_sign_in":
        raise ValueError("presentation kind must be browser_sign_in")
    for name in ("origin", "frame"):
        if not (value[name] is None and name == "frame") and not (
                isinstance(value[name], str) and _ORIGIN_RE.fullmatch(value[name])):
            raise ValueError(f"presentation {name} must be an https origin")
    if value["field"] not in ("username", "password"):
        raise ValueError("presentation field must be username or password")
    workspaces = value["workspaces"]
    if (not isinstance(workspaces, (list, tuple)) or not 1 <= len(workspaces) <= 16
            or not all(isinstance(w, str) and _WORKSPACE_RE.fullmatch(w) for w in workspaces)):
        raise ValueError("presentation workspaces must be 1-16 workspace ids")
    return {"kind": "browser_sign_in", "origin": value["origin"], "frame": value["frame"],
            "field": value["field"], "workspaces": list(workspaces)}


def request_from_capability(principal: api_auth.ApiPrincipal, *, name: str, tier: str,
                            description: str, presentation: Mapping[str, Any]) -> str:
    """File a vault_seal for a server-side capability, with its presentation.

    The same request an agent files, plus how the review presents it; only
    server code can call this, so no requester can dress its own request up
    as the capability's."""
    from tools.dashboard.approvals_routes import _approval_http_bridge

    token = _CAPABILITY_PRESENTATION.set(_browser_presentation(presentation))
    try:
        return _approval_http_bridge().create(KIND, principal, {
            "name": name, "tier": tier, "description": description, "replace": False})
    finally:
        _CAPABILITY_PRESENTATION.reset(token)


#: Set only by :func:`request_persona_signature` around its own create: the
#: value is already sealed and waits for the member's persona signature
#: (auto-r2lpw.15), so the review asks for an unlock, not a value.
_PERSONA_SIGNATURE: ContextVar[bool] = ContextVar("vault_seal_persona_signature", default=False)
#: With it, the pending row's own destination when it is an organization's
#: (auto-r2lpw.10): {"org", "set_id", "key", "group_id"}.
_PERSONA_DESTINATION: ContextVar[dict | None] = ContextVar(
    "vault_seal_persona_destination", default=None)

#: Set only by :func:`request_persona_signature` when the write changes an
#: existing secret's access (``graph vault access``, auto-7xl03): the review
#: then reads as an access change, not a deposit. The
#: operator's rule: the title names the act, and the section right under it
#: names the secret.
_ACCESS_CHANGE: ContextVar[dict | None] = ContextVar("vault_seal_access_change", default=None)

PERSONA_SIGNATURE_DESCRIPTION = (
    "A session sent this secret to be stored; it is stored only once you approve."
)

#: Each approval's title, a fixed string per action (operator, 2026-11-02).
TITLES = {
    "deposit": "Securely vault a secret",
    "browser_sign_in": "Vault a browser sign-in",
    "restrict": "Restrict session access to a secret",
    "allow": "Allow session access to a secret",
    "charter": "Create a new private group",
    "add": "Add a new member to a group",
    "remove": "Remove a member from a group",
    "delete": "Delete a private group",
}


def title_for(review: Mapping[str, Any]) -> str:
    """The fixed title for a request, from what its review describes."""
    group = review.get("group")
    if isinstance(group, Mapping):
        return TITLES.get(group.get("op"), TITLES["charter"])
    change = review.get("access_change")
    if isinstance(change, Mapping):
        return TITLES["restrict" if change.get("to") == "dashboard" else "allow"]
    presentation = review.get("presentation")
    if isinstance(presentation, Mapping) and presentation.get("kind") == "browser_sign_in":
        return TITLES["browser_sign_in"]
    return TITLES["deposit"]


def organization_name(org: str | None) -> str | None:
    """An organization's display name, else its slug; ``None`` without one."""
    if not org:
        return None
    try:
        from tools.dashboard.org_identity import resolve_org_identity

        return str(resolve_org_identity(org).get("name") or org)[:200]
    except Exception:  # noqa: BLE001 - the slug still names it
        return org


def _group_name(org: str, context: ApprovalPlanningContext, group_id: str) -> str | None:
    """The group's name from the member's own (private) view, or ``None``."""
    try:
        group = _requester_fold(org, context).groups.get(group_id)
        name = group.charter.name if group is not None else None
    except Exception:  # noqa: BLE001 - the review omits what it cannot read
        return None
    return name if isinstance(name, str) and name else None


def request_persona_signature(principal: api_auth.ApiPrincipal, *, name: str, tier: str,
                              replace: bool, operator_org: str | None = None,
                              destination: dict | None = None,
                              access_change: dict | None = None) -> str:
    """File the ``vault_seal`` request that carries a session's sealed write
    to the member for their persona signature (``graph vault seal``, the
    value already sent). Only server code can call this."""
    from tools.dashboard.approvals_routes import _approval_http_bridge

    token = _PERSONA_SIGNATURE.set(True)
    where = _PERSONA_DESTINATION.set(destination)
    change = _ACCESS_CHANGE.set(access_change)
    try:
        return _approval_http_bridge().create(KIND, principal, {
            "name": name, "tier": tier, "description": PERSONA_SIGNATURE_DESCRIPTION,
            "replace": replace}, operator_org=operator_org)
    finally:
        _PERSONA_DESTINATION.reset(where)
        _ACCESS_CHANGE.reset(change)
        _PERSONA_SIGNATURE.reset(token)


def build_request_planner():
    def plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        # The planner's OWN input checks raise ApprovalRequestRefused: each is
        # written for the requester and returned to them as the reason. What
        # a helper raises stays an opaque invalid_request (auto-gf08k).
        if isinstance(body, Mapping) and "group" in body:
            return _plan_group(context, body)
        if not isinstance(body, Mapping) or set(body) - _ALLOWED_REQUEST_FIELDS:
            raise ApprovalRequestRefused(
                "vault_seal request accepts only name, definition, tier, "
                "description, and replace"
            )
        named = body.get("definition")
        name = body.get("name", named)
        if not isinstance(name, str) or ":" in name:
            raise ApprovalRequestRefused(
                "vault_seal name is an unprefixed credential name; the "
                "organization namespace is derived from your session"
            )
        if not _NAME_RE.fullmatch(name):
            raise ApprovalRequestRefused(
                "vault_seal name must be 1-128 characters of letters, digits, "
                "'.', '_' or '-'"
            )
        # A defined name (graph://52d41773-fb9 §9) is stored where its
        # organization's definition says, with the definition's own prompt.
        # A capability's own secret (the browser's sign-ins) is the person's,
        # whichever session asked: no organization defines or keeps it.
        presentation = _CAPABILITY_PRESENTATION.get()
        org = definition_org(context) if presentation is None else None
        try:
            private, own_group = requester_scope(context)
            definition = (read_definition(org, name, private=True if private else own_group)
                          if org else None)
        except ValueError as exc:   # a name defined in two places (R-d)
            raise ApprovalRequestRefused(str(exc)) from exc
        if named is not None and definition is None:
            raise ApprovalRequestRefused(
                f"{name!r} has no definition in this organization's registry"
            )
        if definition is not None:
            if body.get("tier", definition["tier"]) != definition["tier"]:
                raise ApprovalRequestRefused(
                    f"{name!r} is defined at the {definition['tier']} tier"
                )
            tier = definition["tier"]
            description_text = definition.get("description")
        else:
            tier = body.get("tier", DEFAULT_TIER)
            description_text = body.get("description")
        if tier not in TIER_SET:
            raise ApprovalRequestRefused("vault_seal tier must be 'secured' or 'audited'")
        description = _clean_text(
            _one_line(description_text), label="description",
            maximum=MAX_DESCRIPTION_CHARS,
        )
        replace = body.get("replace", False)
        if not isinstance(replace, bool):
            raise ApprovalRequestRefused("vault_seal replace must be a boolean")
        # The session name is proven from the frozen requester identity and
        # kept only to wake it; the row still stores no raw subject as identity.
        # The operator raising their own deposit (member onboarding,
        # auto-9ynrc.2) has no session to wake.
        session = (None if context.requester_ref.get("kind") == "person"
                   else _requesting_session(context))
        group_id = None
        persona_destination = _PERSONA_DESTINATION.get()
        if persona_destination is not None:
            # A session's sealed write to an organization store, awaiting the
            # member's persona signature: freeze where the row already is.
            dest_org = persona_destination["org"]
            set_id, key = persona_destination["set_id"], persona_destination["key"]
            group_id = persona_destination.get("group_id")
        elif definition is not None and definition.get("scope") == "organization":
            # The organization's own store, keyed by the bare name (auto-r2lpw.7),
            # for the definition's audience: the organization or a secret
            # group (auto-r2lpw.10, graph://52d41773-fb9 §5.2).
            dest_org = org
            set_id = ORGANIZATION_TIER_SET[tier]
            key = name
            audience = definition.get("audience", ORGANIZATION_AUDIENCE)
            if audience != ORGANIZATION_AUDIENCE:
                from tools.network.storagekit import groups
                from tools.network.storagekit.errors import StorageError

                try:
                    group_id = groups.resolve_group(_requester_fold(org, context), audience)
                except StorageError as exc:
                    raise ApprovalRequestRefused(str(exc)) from exc
        else:
            dest_org = None
            set_id = TIER_SET[tier]
            key = routed_key(context, set_id, name) if presentation is None else name
        # Tier is immutable per name (mirrors ``graph vault seal``): a deposit
        # must never silently move a secret between release rules, and an
        # accidental re-request must not overwrite a live credential.
        other_tier = "audited" if tier == "secured" else "secured"
        if dest_org is None and existing_row_id(TIER_SET[other_tier], key) is not None:
            raise ApprovalRequestRefused(
                f"{name!r} already exists at the {other_tier} tier; remove it or "
                f"request the {other_tier} tier"
            )
        if dest_org is None and not replace and existing_row_id(set_id, key) is not None:
            raise ApprovalRequestRefused(
                f"{name!r} already exists at the {tier} tier; pass replace to "
                "rotate it"
            )
        label = (operator_display_name() if session is None
                 else context.requester_ref.get("label") or session)
        safe_review = {
            "detail": description,
            "requester_label": label,
            "approval_id": context.approval_id,
            "name": name,
            "key": key,
            "tier": tier,
            "tier_label": TIER_LABELS[tier],
            "replace": replace,
        }
        if presentation is not None:
            safe_review["presentation"] = presentation
        if _PERSONA_SIGNATURE.get():
            safe_review["sign_only"] = True
        if dest_org is not None and tier == "secured":
            # The depositor's browser mints the audience's first secured-layer
            # generation in this unlock if it has none (rows 12, 28).
            safe_review["org"] = dest_org
            safe_review["audience_id"] = group_id or organization_fold(dest_org).genesis_id
        if _ACCESS_CHANGE.get() is not None:
            safe_review["access_change"] = dict(_ACCESS_CHANGE.get())
        # What the dialog's fields show: the registry's friendly name for the
        # secret, the organization and the group it is stored for.
        if definition and isinstance(definition.get("title"), str) and definition["title"]:
            safe_review["friendly_name"] = definition["title"]
        if dest_org is not None:
            if (org_name := organization_name(dest_org)):
                safe_review["organization_name"] = org_name
            if group_id is not None and (group := _group_name(dest_org, context, group_id)):
                safe_review["group_name"] = group
        safe_review = {"title": title_for(safe_review), **safe_review}
        staged = {"v": 1, "set_id": set_id, "key": key, "tier": tier, "session": session}
        if dest_org is not None:
            staged["org"] = dest_org
        if group_id is not None:
            staged["group_id"] = group_id
        if _ACCESS_CHANGE.get() is not None:
            # Frozen with the destination, so the signature step rebuilds the
            # change from the request after a dashboard restart.
            staged["access_change"] = dict(_ACCESS_CHANGE.get())
        if presentation is not None:
            staged["access"] = DASHBOARD_ONLY       # the capability uses it, no session
        if definition is not None:
            # Frozen with the destination: the deposit validates the value by
            # kind, and access is the default stored on the secret.
            staged["definition"] = {
                "name": name, "kind": definition["kind"],
                "access": definition.get("access", "all"),
            }
        return ApprovalRequestPlan(
            subject_ref=f"vault-seal:{set_id}/{key}",
            safe_review=safe_review,
            request={
                "name": name, "tier": tier, "description": description,
                "replace": replace,
            },
            staged=staged,
        )

    return plan


# ── Secret-group events (auto-bwfsh) ────────────────────────────────────


def _personas(value: Any, *, label: str, minimum: int) -> list:
    if (not isinstance(value, list) or len(value) < minimum
            or not all(isinstance(p, str) and _PERSONA_RE.fullmatch(p) for p in value)):
        raise ApprovalRequestRefused(f"vault_seal group {label} must be persona keys")
    return list(value)


def organization_fold(org: str):
    """``org``'s folded authority state at its current heads."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    path = org_ledger_db_path(org)
    if not path.exists():
        raise ApprovalRequestRefused("this organization's ledger is not founded here")
    with LedgerStore(path) as store:
        return store.fold(heads=store.heads())


def member_fold(org: str, *, private: bool = True, own_group: "str | None" = None):
    """``org``'s fold as this member's dashboard sees it: augmented with the
    private groups its view opens (graph://912cc9da-fb3 §2a), or the public
    fold when it holds no view. A group resolves only here.

    *private* False is the fold for a caller who is not the member (an
    organization session, ruling Q3): no group is in it, so one resolves
    exactly as a group that does not exist -- except *own_group*, the group
    the session's launching workspace lives in."""
    view = settings_ops.private_view(org) if private or own_group else None
    fold = view.seams()[0] if view is not None else organization_fold(org)
    if private:
        return fold
    return _ScopedFold(fold, {gid: v for gid, v in fold.groups.items() if gid == own_group})


class _ScopedFold:
    """A fold whose ``groups`` a non-member caller may name."""

    def __init__(self, fold, groups):
        self._fold, self.groups = fold, groups

    def __getattr__(self, name):
        return getattr(self._fold, name)


def requester_scope(context: ApprovalPlanningContext) -> tuple:
    """``(private, own_group)`` for an approval's requester: *private* when
    it acts as this dashboard's member (the operator in Central, their
    terminal, their host session, or the dashboard itself); otherwise an
    organization session, told of no private group but its launching
    workspace's own (ruling Q3)."""
    kind = context.requester_principal_kind
    if kind in (None, "person") or context.operator_org \
            or api_auth.ApiPrincipal(api_auth.ApiPrincipalKind(kind)).global_authority:
        return True, None
    try:
        session = _requesting_session(context)
    except ValueError:
        return False, None
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(session) or {}
    return False, api_auth.workspace_group(row.get("project"))


def _requester_fold(org: str, context: ApprovalPlanningContext):
    private, own_group = requester_scope(context)
    return member_fold(org, private=private, own_group=own_group)


def _group_review(org: str, state, personas) -> dict[str, Any]:
    """What a group dialog shows beside the frozen event (auto-13ed7, design
    016c03bc revision c5fd4476): the organization's name and image, the name
    each person chose for this organization (a person the directory lacks is
    absent, and the dialog shows their key short), and which of them is the
    member approving. Keys index the directory; the dialog renders names."""
    from tools.dashboard import member_directory
    from tools.dashboard.org_identity import resolve_org_identity
    from tools.graph import org_ops

    names = {row["persona_pub"]: row["display_name"] for row in member_directory.rows(org)
             if row.get("display_name")}
    identity = resolve_org_identity(org)
    viewer = org_ops.persona_pub_for_org(state.genesis_id)
    return {"organization": {"name": identity.get("name") or org,
                             "image": identity.get("icon_data_uri") or identity.get("favicon") or ""},
            "directory": {p: {"display_name": names[p]} for p in personas if p in names},
            "viewer_persona": viewer}


def _plan_group(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
    """A charter, add or remove for the requester's organization, frozen
    for the operator to sign in the browser (flow 9), or a whole-group
    delete, frozen for the operator to approve with a click."""
    from tools.network.storagekit import groups
    from tools.network.storagekit.errors import StorageError

    org = definition_org(context)
    group = body.get("group")
    if set(body) != {"group"} or not isinstance(group, Mapping) or org is None:
        raise ApprovalRequestRefused(
            "a vault_seal group request carries only group, from an organization")
    op = group.get("op")
    if op not in GROUP_OPS:
        raise ApprovalRequestRefused("vault_seal group op must be charter, add, remove or delete")
    if op == "charter":
        if set(group) - {"op", "name", "description", "admins", "members"}:
            raise ApprovalRequestRefused("a charter carries name, description, admins and members")
        name = group.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ApprovalRequestRefused("vault_seal group name must be a non-empty string")
        description = group.get("description", "")
        if not isinstance(description, str):
            raise ApprovalRequestRefused("vault_seal group description must be a string")
        # Every new group is private from the start (graph://912cc9da-fb3
        # D1): its charter is sealed into the envelope pool, never the ledger.
        frozen = {"op": op, "org": org, "name": name, "description": description,
                  "admins": _personas(group.get("admins"), label="admins", minimum=1),
                  "members": _personas(group.get("members", []), label="members", minimum=0),
                  "visibility": "private"}
        state = _requester_fold(org, context)
        shown = dict(frozen)
    elif op == "delete":
        if set(group) != {"op", "group"} or not isinstance(group.get("group"), str):
            raise ApprovalRequestRefused("a delete carries only the group")
        state = _requester_fold(org, context)
        try:
            group_id = groups.resolve_group(state, group["group"])
        except StorageError as exc:
            raise ApprovalRequestRefused(str(exc)) from exc
        charter = state.groups[group_id].charter
        frozen = {"op": op, "org": org, "group_id": group_id, "name": charter.name,
                  "visibility": charter.visibility}
        shown = {**frozen, "admins": list(charter.admins),
                 "members": sorted(state.group_members(group_id))}
    else:
        if set(group) != {"op", "group", "subject"} or not isinstance(group.get("group"), str):
            raise ApprovalRequestRefused("an add or remove carries group and subject")
        # The member's own fold: a private group resolves only in its view.
        state = _requester_fold(org, context)
        try:
            group_id = groups.resolve_group(state, group["group"])
        except StorageError as exc:
            raise ApprovalRequestRefused(str(exc)) from exc
        charter = state.groups[group_id].charter
        name = charter.name
        subject = _personas([group.get("subject")], label="subject", minimum=1)[0]
        frozen = {"op": op, "org": org, "group_id": group_id, "name": name, "subject": subject,
                  "visibility": charter.visibility}
        # The dialog shows the roster before the change; it derives "after".
        shown = {**frozen, "admins": list(charter.admins),
                 "members": sorted(state.group_members(group_id))}
    session = (None if context.requester_ref.get("kind") == "person"
               else _requesting_session(context))
    label = (operator_display_name() if session is None
             else context.requester_ref.get("label") or session)
    return ApprovalRequestPlan(
        subject_ref=f"vault-group:{op}/{frozen.get('group_id') or frozen['name']}",
        safe_review={"title": TITLES[op], "detail": frozen.get("description", ""),
                     "requester_label": label, "approval_id": context.approval_id,
                     "name": frozen["name"], "group": shown,
                     # A charter, add or remove is signed by the persona; a
                     # delete signs nothing and is approved with a click
                     # (operator 2026-11-07).
                     **({} if op == "delete" else {"sign_only": True}),
                     **_group_review(org, state, {*shown["admins"], *shown["members"],
                                                  *filter(None, [shown.get("subject")])})},
        request={"group": dict(group)},
        staged={"v": 1, "group": frozen, "session": session},
    )


def frozen_group(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """The frozen group event of a group request, or ``None`` for a deposit."""
    staged = payload.get("staged")
    group = staged.get("group") if isinstance(staged, Mapping) else None
    return dict(group) if isinstance(group, Mapping) else None


def event_matches_group(event, frozen: Mapping[str, Any]) -> bool:
    """Whether ledger ``event`` is exactly the frozen group request, signed by
    the record's own author."""
    from tools.network.storagekit import groups
    from tools.network.storagekit.errors import StorageError

    if frozen["op"] == "charter":
        if event.type != groups.CHARTER_EVENT:
            return False
    elif event.type != groups.EVENT_TYPE_FOR_OP[frozen["op"]]:
        return False
    try:
        record = groups.record_from_ledger_payload(event.payload)
    except StorageError:
        return False
    if record.author != event.author_key:
        return False
    if frozen["op"] == "charter":
        return (record.name == frozen["name"] and record.description == frozen["description"]
                and record.visibility == "private"
                and list(record.admins) == frozen["admins"]
                and list(record.initial_members) == frozen["members"])
    return (record.charter_id == frozen["group_id"] and record.op == frozen["op"]
            and record.subject == frozen["subject"])


def _group_in_view(frozen: Mapping[str, Any]) -> bool:
    """Whether the frozen group still folds in this member's private view."""
    from tools.vault.private_domain import private_groups

    view = settings_ops.private_view(frozen["org"])
    return view is not None and frozen["group_id"] in private_groups(view.seams()[0])


def _group_event_in_ledger(event_id: str, frozen: Mapping[str, Any]) -> bool:
    """Whether *event_id* is the frozen group event in this member's view of
    the envelope pool, where every group's log lives (graph://912cc9da-fb3
    §2d item 4)."""
    view = settings_ops.private_view(frozen["org"])
    if view is None:
        return False
    event = view.events.get(event_id)
    return event is not None and event_matches_group(event, frozen)


def frozen_destination(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The server-frozen destination of one request, or ``ValueError``."""
    staged = payload.get("staged")
    request = payload.get("request")
    org = staged.get("org") if isinstance(staged, Mapping) else None
    if (
        not isinstance(staged, Mapping) or staged.get("v") != 1
        or not isinstance(request, Mapping)
        or staged.get("tier") not in TIER_SET
        or (org is None and staged.get("set_id") != TIER_SET[staged["tier"]])
        or not isinstance(staged.get("key"), str) or not staged["key"]
    ):
        raise ValueError("this request has no frozen vault destination")
    return {
        "org": org,
        "group_id": staged.get("group_id"),
        "set_id": staged["set_id"],
        "key": staged["key"],
        "tier": staged["tier"],
        "name": request.get("name"),
        "replace": bool(request.get("replace", False)),
        "session": staged.get("session"),
        "definition": dict(staged["definition"]) if isinstance(
            staged.get("definition"), Mapping) else None,
        "access_change": dict(staged["access_change"]) if isinstance(
            staged.get("access_change"), Mapping) else None,
        "access": staged.get("access"),
    }


def row_matches_destination(setting_id: str, destination: Mapping[str, Any]) -> bool:
    """Whether ``setting_id`` is a live row at exactly the frozen destination.

    Reads the store's rows for the frozen key, never the row named by the
    decision: a setting id from another set or key cannot be smuggled in as
    proof of deposit. Nothing is decrypted. A private group's deposit is
    proven the same way in this member's view: the live revision of the
    frozen key in the frozen group is the one the setting id derives.
    """
    org, group_id = destination.get("org"), destination.get("group_id")
    if settings_ops.private_writer_for(org, group_id) is not None:
        from tools.vault.storage_object import revision_id_for

        row = settings_ops.read_private(org, destination["set_id"], destination["key"], group_id)
        return row is not None and row.revision_id == revision_id_for(
            row.header.genesis_id, setting_id)
    layers = settings_ops.layers_for(
        destination["set_id"], destination["key"], org=destination.get("org"),
    )
    base = layers.get("base")
    candidates = []
    if isinstance(base, Mapping) and base.get("id"):
        candidates.append(base["id"])
    for override in layers.get("overrides") or []:
        if isinstance(override, Mapping) and override.get("id"):
            candidates.append(override["id"])
    return setting_id in candidates


def _validate_decision(
    _context: ApprovalDecisionContext,
    request_payload: Mapping[str, Any],
    decision: Mapping[str, Any],
    is_grant: bool,
) -> dict[str, Any]:
    if not is_grant:
        if decision:
            raise ValueError("a declined vault_seal carries no decision payload")
        return {}
    frozen = frozen_group(request_payload)
    if frozen is not None and frozen["op"] == "delete":
        deleted = decision.get("deleted") if isinstance(decision, Mapping) else None
        if (set(decision or {}) != {"deleted"} or isinstance(deleted, bool)
                or not isinstance(deleted, int) or deleted < 0):
            raise ValueError("a vault_seal group delete carries only the rows deleted")
        if _group_in_view(frozen):
            raise ValueError("the group is still in this dashboard's view: nothing was deleted")
        return {"op": "delete", "deleted": deleted}
    if frozen is not None:
        event_id = decision.get("event_id") if isinstance(decision, Mapping) else None
        if (set(decision or {}) != {"event_id"} or not isinstance(event_id, str)
                or not _EVENT_ID_RE.fullmatch(event_id)):
            raise ValueError("a vault_seal group approval carries only the appended event_id")
        if not _group_event_in_ledger(event_id, frozen):
            raise ValueError("the named event is not the frozen group event")
        return {"event_id": event_id, "op": frozen["op"]}
    if not isinstance(decision, Mapping) or set(decision) != {"setting_id"}:
        raise ValueError("vault_seal approval carries only the deposited setting_id")
    setting_id = decision.get("setting_id")
    if not isinstance(setting_id, str) or not _SETTING_ID_RE.fullmatch(setting_id):
        raise ValueError("vault_seal setting_id is malformed")
    destination = frozen_destination(request_payload)
    if not row_matches_destination(setting_id, destination):
        raise ValueError("the named row is not a deposit at the frozen destination")
    return {
        "setting_id": setting_id,
        "set_id": destination["set_id"],
        "key": destination["key"],
        "tier": destination["tier"],
    }


def build_approval_runtime() -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(),
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, payload, _decision: payload["subject_ref"],
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    name = review.get("friendly_name") or review.get("name") or "a secret"
    label = review.get("requester_label") or "A session"
    group = review.get("group")
    if isinstance(group, Mapping):
        return title_for(review), f"{label}: the {group.get('name') or review.get('name') or '?'} group."
    if review.get("access_change"):
        return title_for(review), f"{label}: {name}."
    return title_for(review), f"{label} asks you to store {name}."


def project_result(status: ApprovalStatus) -> Mapping[str, Any] | None:
    """What the requester (and the operator's review) learn from a grant.

    The deposit happened before the decision, so the resolution IS the
    application result: no consumer, no retry, no second store. Value-free.
    """
    resolution = status.resolution
    if resolution is None or resolution.payload.get("outcome") != "granted":
        return None
    decision = resolution.payload.get("decision")
    if isinstance(decision, Mapping) and decision.get("op") == "delete":
        return {"approved": True, "execution": {
            "ok": True, "op": "delete", "deleted": decision.get("deleted")}}
    if isinstance(decision, Mapping) and decision.get("event_id"):
        return {"approved": True, "execution": {
            "ok": True, "op": decision.get("op"), "event_id": decision["event_id"]}}
    if not isinstance(decision, Mapping) or not decision.get("setting_id"):
        raise RuntimeError("vault_seal resolution names no deposited row")
    request = status.request.payload.get("request") or {}
    return {
        "approved": True,
        "execution": {
            "ok": True,
            "name": request.get("name"),
            "set_id": decision.get("set_id"),
            "key": decision.get("key"),
            "tier": decision.get("tier"),
            "setting_id": decision.get("setting_id"),
        },
    }


def build_http_adapter() -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if isinstance(request, Mapping) and isinstance(request.get("group"), Mapping):
            return {"group": dict(request["group"])}
        if not isinstance(request, Mapping) or not request.get("name"):
            raise RuntimeError("vault_seal request is unavailable")
        return {
            "name": request.get("name"),
            "tier": request.get("tier"),
            "description": request.get("description"),
            "replace": bool(request.get("replace", False)),
        }

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        if (
            isinstance(body, Mapping)
            and set(body) == {"approved", "setting_id"}
            and body.get("approved") is True
        ):
            return CanonicalLegacyDecision("granted", {"setting_id": body["setting_id"]})
        raise ApprovalHttpBridgeError("invalid_decision")

    return ApprovalHttpKindAdapter(
        kind=KIND,
        request_projector=project_request,
        result_projector=project_result,
        legacy_decision_mapper=map_decision,
    )


# ── Wake the requester ──────────────────────────────────────────────────


def notification(status: ApprovalStatus) -> dict[str, Any] | None:
    """The value-free wake a decided request sends its session, or ``None``."""
    resolution = status.resolution
    if resolution is None:
        return None
    request = status.request.payload.get("request") or {}
    name = request.get("name") or "secret"
    approval_id = status.request.approval_id
    spec = {"notification_id": f"vault-seal:{approval_id}", "kind": "vault-seal"}
    outcome = resolution.payload.get("outcome")
    frozen = frozen_group(status.request.payload)
    if frozen is not None:
        what = f"secret group {frozen['name']} ({frozen['op']})"
        signed = outcome == "granted"
        spec.update(status="signed" if signed else str(outcome or "closed"),
                    summary=f"{'Signed' if signed else 'Not signed'}: {what}",
                    body=(f"The operator signed the {what}." if signed
                          else f"The operator did not sign the {what} ({outcome})."))
        return spec
    staged = status.request.payload.get("staged") or {}
    change = staged.get("access_change") if isinstance(staged, Mapping) else None
    if isinstance(change, Mapping):
        what = f"access change of {name} from {change.get('from')} to {change.get('to')}"
        signed = outcome == "granted"
        spec.update(status="signed" if signed else str(outcome or "closed"),
                    summary=f"{'Access changed' if signed else 'Access unchanged'}: {name}",
                    body=(f"The operator signed the {what}; the value is unchanged." if signed
                          else f"The operator did not sign the {what} ({outcome})."))
        return spec
    if outcome == "granted":
        tier = request.get("tier") or DEFAULT_TIER
        how = (
            "It releases unattended: run `graph vault read " + name + "`."
            if tier == "audited"
            else "It is secured: `graph vault read " + name + "` asks the operator to release it."
        )
        spec.update(
            status="deposited",
            summary=f"Vault secret deposited: {name}",
            body=f"The operator vaulted {name!r} at the {tier} tier. {how}",
        )
    elif outcome == "declined":
        spec.update(
            status="declined",
            summary=f"Vault request declined: {name}",
            body="The operator declined to vault this secret. Ask again with more context if it is still needed.",
        )
    else:
        spec.update(
            status=str(outcome or "closed"),
            summary=f"Vault request closed: {name}",
            body=f"The request to vault {name!r} ended without a deposit ({outcome}).",
        )
    return spec


def _notify(session: str | None, spec: Mapping[str, Any]) -> str:
    """Best-effort, deduped task-notification into the requesting session."""
    if not isinstance(session, str) or not session:
        return "absent"
    from tools.dashboard import session_notify

    return session_notify.deliver_task_notification_sync(
        session,
        spec["notification_id"],
        kind=spec["kind"],
        status=spec["status"],
        summary=spec["summary"],
        body=spec.get("body", ""),
    )


class VaultSealCoordinator(DashboardAccessCoordinator):
    """Tells the requesting session how its ``vault_seal`` request ended.

    Runs once per approval change event. The deposit itself never happens
    here — it happened in the browser's deposit call before the Grant — so
    the only reconciliation is the wake, deduped by notification id.
    """

    def __init__(self, *, approvals, notify=_notify) -> None:
        super().__init__(approvals=approvals, consumer=None)
        self._notify = notify

    def reconcile_exact(self, approval_id: str) -> ApprovalStatus | None:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except (ApprovalServiceError, ValueError) as exc:
            if isinstance(exc, ValueError) or exc.code == "not_found":
                return None
            raise
        payload = status.request.payload
        if payload.get("kind") != KIND:
            return None
        if status.resolution is not None:
            # A decided request's waiting write is forgotten, and a value held
            # for an audience's first secured secret is zeroed (auto-8xaro).
            from tools.dashboard.vault_routes import drop_persona_write

            drop_persona_write(status.request.approval_id)
        spec = notification(status)
        if spec is not None:
            try:
                self._notify((payload.get("staged") or {}).get("session"), spec)
            except Exception:
                # The resolution is committed; a wake failure never rolls it back.
                logger.warning("vault_seal: requester wake failed for %s", approval_id)
        return status


__all__ = [
    "APPLICATION_SCOPE",
    "CONSUMER_ID",
    "KIND",
    "MAX_VALUE_BYTES",
    "RENDERER_ID",
    "TIER_LABELS",
    "TIER_SET",
    "VaultSealCoordinator",
    "build_approval_runtime",
    "build_http_adapter",
    "definition_org",
    "existing_row_id",
    "frozen_destination",
    "inbox_text",
    "notification",
    "project_result",
    "request_persona_signature",
    "routed_key",
    "row_matches_destination",
]
