"""Operator-authenticated HTTP surface for the password vault engine.

The route layer deliberately has no database-path argument.  It resolves the
personal database through the same declared-home resolver as settings and
content, then opens a short-lived :class:`VaultStore` for each request.
Passwords never cross this boundary; the browser submits canonical armor and
ephemeral opener seeds when an operation needs to open a class.
"""
from __future__ import annotations

import asyncio
import json

from datetime import datetime, timezone
import logging
from types import SimpleNamespace

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth
from tools.vault import service
from tools.vault.errors import VaultError
from tools.vault.store import VaultStore
from tools.vault.key_holder import _scoped_db
from tools.vault.policy_class import extend_class
from tools.vault.root_anchor import RootAnchorRecord
from tools.dashboard.identity_routes import _personal_member
from tools.graph import settings_ops
from tools.graph.schemas import registry as schema_registry
from tools.graph.schemas.registry import SchemaValidationError
from tools.graph.schemas.vault_credential import (
    VAULT_CREDENTIAL_REVISION,
    VAULT_SECURED_SET_ID,
)

_HOME_SET = "autonomy.identity.personal"
logger = logging.getLogger(__name__)


def _store():
    return VaultStore(_scoped_db(_HOME_SET, None))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _guard(request):
    return api_auth.require_global_api_authority(request)


async def factors(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    with _store() as store:
        return JSONResponse({
            "factors": [f.__dict__ for f in store.factors()],
            "classes": [store.get_class(i).to_dict() for i in store.class_ids()],
            "secrets": store.secret_names(),
        })


def _personal_root_pub() -> str:
    member = _personal_member()
    if member is None or not isinstance(member.payload, dict):
        raise VaultError("no personal root is enrolled")
    root_pub = member.payload.get("root_pub")
    if not isinstance(root_pub, str) or len(root_pub) != 64:
        raise VaultError("the personal root has no canonical public key")
    return root_pub


async def root_anchors(request: Request):
    """Inventory the stable personal recipients and their bound classes."""
    if (denied := _guard(request)) is not None:
        return denied
    return JSONResponse(root_anchor_inventory())


def root_anchor_inventory():
    """Existing public inventory, reusable inside encrypted preparation."""
    root_pub = _personal_root_pub()
    with _store() as store:
        anchors = [
            anchor.to_dict()
            for anchor in (store.get_root_anchor(i) for i in store.root_anchor_ids())
            if anchor.root_pub == root_pub
        ]
        org_persona_anchors = [
            anchor.to_dict()
            for anchor in (store.get_root_anchor(i) for i in store.org_persona_anchor_ids())
            if anchor.root_pub == root_pub
        ]
        anchor_ids = {anchor["anchor_id"] for anchor in anchors}
        classes = [
            record.to_dict()
            for record in (store.get_class(i) for i in store.class_ids())
            if record.governance
            and record.governance.get("form") == "root-reachable"
            and record.governance.get("anchor_id") in anchor_ids
        ]
    return {"anchors": anchors, "classes": classes,
            "org_persona_anchors": org_persona_anchors}


async def enroll_root_anchor(request: Request):
    """Persist a browser-created anchor only after its root signature verifies."""
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        if set(body) != {"anchor"}:
            raise VaultError("root anchor enrollment accepts only anchor")
        anchor = RootAnchorRecord.from_dict(body["anchor"])
        if anchor.root_pub != _personal_root_pub():
            raise VaultError("root anchor is signed by a different personal root")
        with _store() as store:
            service.enroll_root_anchor(store, anchor.to_dict())
        return JSONResponse({"anchor": anchor.to_dict()}, status_code=201)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def create_root_class(request: Request):
    """Store the class a browser minted and root-signed for an enrolled anchor."""
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        if set(body) != {"policy_class"}:
            raise VaultError("root class creation accepts only policy_class")
        with _store() as store:
            before = set(store.class_ids())
            class_id = service.enroll_root_policy_class(
                store,
                request.path_params["anchor_id"],
                body["policy_class"],
                root_pub=_personal_root_pub(),
            )
            record = store.get_class(class_id)
        return JSONResponse(
            {"policy_class": record.to_dict()},
            status_code=200 if class_id in before else 201,
        )
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def append_root_class_generation(request: Request):
    """Append a browser-minted, root-signed generation (legacy unsigned classes)."""
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        if set(body) != {"generation"}:
            raise VaultError("generation append accepts only generation")
        with _store() as store:
            record = store.get_class(request.path_params["class_id"])
            if (record.governance or {}).get("anchor_id") != request.path_params["anchor_id"]:
                raise VaultError("the class is not bound to this anchor")
            record = service.append_root_generation(
                store, record.class_id, body["generation"], root_pub=_personal_root_pub(),
            )
        return JSONResponse({"policy_class": record.to_dict()}, status_code=201)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


def resolve_personal_root_class_id(class_id: str) -> str:
    """The policy class a personal secured seal targets, proven root-reachable.

    ``"personal-root"`` is a selector, not a class id: it names the one
    current root-reachable class carried by the operator's personal root. An
    explicit id is accepted only when it is such a class. Shared by the
    ``graph vault seal`` route and the Central ``vault_seal`` deposit so both
    seal to exactly the same recipient.
    """
    with _store() as store:
        if class_id == "personal-root":
            root_pub = _personal_root_pub()
            candidates = [
                record
                for record in (store.get_class(i) for i in store.class_ids())
                if record.governance
                and record.governance.get("form") == "root-reachable"
                and store.get_root_anchor(
                    record.governance["anchor_id"]
                ).root_pub == root_pub
            ]
            if len(candidates) != 1:
                raise VaultError(
                    "personal-root policy selector requires exactly one "
                    "current root-reachable class"
                )
            class_id = candidates[0].class_id
        policy_class = store.get_class(class_id)
        if (
            not policy_class.governance
            or policy_class.governance.get("form") != "root-reachable"
        ):
            raise VaultError("the selected class is not personal-root reachable")
        anchor = store.get_root_anchor(policy_class.governance["anchor_id"])
        if anchor.root_pub != _personal_root_pub():
            raise VaultError("the selected class is not carried by the current personal root")
    return class_id


def is_operator_terminal(principal) -> bool:
    """The operator in person: the dashboard cookie, or a HOST terminal --
    a session the dashboard launched as ``type = host`` (tmux on the host,
    not a container). Personal agent containers also carry non-org bearers;
    they are not the operator's terminal."""
    if principal.kind is api_auth.ApiPrincipalKind.OPERATOR_COOKIE:
        return True
    if principal.kind is not api_auth.ApiPrincipalKind.LOCAL_SESSION or not principal.subject:
        return False
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(principal.subject)
    return bool(row) and row.get("type") == "host"


def operator_named_org_refusal(slug: str) -> str | None:
    """Why the operator cannot seal into organization *slug*, or None. The
    slug arrives as a raw ``X-Graph-Org`` header, so it is checked as a slug
    AND as an organization this machine holds: a typo must not mint a row
    under a namespace no organization reads."""
    from tools.graph import org_ops

    try:
        org_ops._validate_slug(slug)
    except Exception as exc:  # noqa: BLE001 -- the reason is the message
        return f"organization {slug!r}: {exc}"
    if org_ops.get_org(slug) is None:
        return f"no organization named {slug!r} on this machine"
    return None


class NamedOrgRefused(Exception):
    """A request named an organization it may not address."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def operator_org_for_request(request, principal) -> str | None:
    """The organization the OPERATOR names on this request, or None.

    Every vault verb that takes a name resolves it through this one answer
    (auto-kx7uo): when the operator's terminal names ``--org SLUG`` the name
    is ``SLUG:<name>``. None when no org is named, or when the caller is an
    org session (its bearer already fixes the namespace). Raises
    :class:`NamedOrgRefused` when any other caller names an org, or the slug
    is not an organization this machine holds."""
    requested = api_auth.organization_scope_from_request(request)
    if not isinstance(requested, str) or requested in ("personal", "machine"):
        return None
    if principal.org_bound:
        return None
    if not is_operator_terminal(principal):
        raise NamedOrgRefused(
            f"cannot address organization {requested!r}: only the operator's "
            "host terminal or dashboard, or a session of that organization, may",
            403,
        )
    if (refusal := operator_named_org_refusal(requested)) is not None:
        raise NamedOrgRefused(refusal, 400)
    return requested


async def seal_personal_setting(request: Request):
    """Route one submitted secret into the personal secured store.

    This is the narrow W2 application-routing seam, not a vault write ACL.
    An authenticated session bearer is accepted so ``graph set seal`` can
    submit personal-destined material without widening the generic Settings
    API across stores. The bearer is attribution only: this handler fixes the
    schema, publication state, and personal destination, then public-key seals
    immediately. Operator-cookie calls use the identical seam.
    """
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return denied
    try:
        body = await request.json()
        if set(body) != {"key", "value", "policy_class_id"}:
            raise VaultError(
                "personal secured writes accept only key, value, and policy_class_id"
            )
        key = body.get("key")
        value = body.get("value")
        class_id = body.get("policy_class_id")
        if not isinstance(key, str) or not key.strip() or len(key) > 256:
            raise VaultError("credential key must be a short non-empty string")
        if not isinstance(value, str) or not value:
            raise VaultError("credential value must be a non-empty string")
        if not isinstance(class_id, str) or not class_id:
            raise VaultError("policy_class_id must be a non-empty string")
        principal = api_auth.principal_from_request(request)
        # A NAMED org lands under that org's ``<org>:`` key, never the bare
        # personal key (auto-ha7se). The operator (dashboard cookie or a host
        # terminal) names any organization directly (auto-kx7uo, operator
        # ruling 2026-10-01); an org session's org comes from its bearer; any
        # other caller naming an org is refused (operator_org_for_request).
        try:
            operator_org = operator_org_for_request(request, principal)
        except NamedOrgRefused as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
        if operator_org is not None:
            routed_key = schema_registry.derive_org_writeback_key(
                VAULT_SECURED_SET_ID, operator_org, key.strip(),
            )
        elif principal.kind in {
            api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
            api_auth.ApiPrincipalKind.LOCAL_SESSION,
        } or (
            principal.kind is api_auth.ApiPrincipalKind.ORG_SESSION
            and principal.org == "personal"
        ):
            routed_key = key.strip()
        elif principal.kind is api_auth.ApiPrincipalKind.ORG_SESSION:
            if not principal.org:
                return JSONResponse(
                    {"error": "organization session has no trusted organization"},
                    status_code=403,
                )
            if (
                schema_registry.declared_home(VAULT_SECURED_SET_ID) != "personal"
                or schema_registry.declared_org_writeback_key_strategy(
                    VAULT_SECURED_SET_ID
                )
                != "org_slug:credential_name"
            ):
                logger.warning(
                    "personal_vault_write_refused caller=%s caller_org=%s "
                    "reason=set-not-org-keyed set_id=%s",
                    principal.subject,
                    principal.org,
                    VAULT_SECURED_SET_ID,
                )
                return JSONResponse({
                    "error": (
                        "this personal-homed secured set does not declare an "
                        "organization-keyed writeback slot"
                    ),
                }, status_code=403)
            # The token's stamped organization is the ONLY prefix source on a
            # cross-org writeback. The request supplies only the suffix.
            routed_key = schema_registry.derive_org_writeback_key(
                VAULT_SECURED_SET_ID, principal.org, key.strip(),
            )
        else:
            return JSONResponse(
                {"error": "a session or operator principal is required"},
                status_code=403,
            )
        class_id = resolve_personal_root_class_id(class_id)
        args = (VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, routed_key, {"value": value})
        kwargs = dict(org=None, state="raw", vault_policy_class_id=class_id)
        try:
            setting_id = settings_ops.write_by_key(*args, **kwargs)
        except settings_ops.VaultNameInOtherTier as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except settings_ops.SettingsSignerRefused as refused:
            if refused.reason != "signer_tier_persona_required":
                return _signer_refused_response(refused)
            return _raise_persona_signature(principal, operator_org, key.strip(), args, kwargs)
        logger.info(
            "personal_vault_sealed caller_kind=%s caller=%s caller_org=%s "
            "key=%s policy_class=%s setting_id=%s",
            principal.kind.value,
            principal.subject,
            principal.org,
            routed_key,
            class_id,
            setting_id,
        )
        return JSONResponse({
            "id": setting_id,
            "set_id": VAULT_SECURED_SET_ID,
            "key": routed_key,
            "policy_class_id": class_id,
            "sealed": True,
        }, status_code=201)
    except SchemaValidationError as exc:
        return JSONResponse({"error": f"schema validation failed: {exc}"}, status_code=400)
    except settings_ops.VaultSealerMissing as exc:
        return JSONResponse({"error": str(exc)}, status_code=423)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def seal_org_setting(request: Request):
    """POST /api/vault/org-seal {name, value, tier, to?}: ``graph vault seal
    --org`` (auto-r2lpw.10). Seals into the organization's own set of that
    tier, for the audience *to* names (a secret group, by name or id) or the
    organization. An audited write stores now; a secured one is signed by the
    member's persona in Central after a root unlock (§7.2 flows 1, 2)."""
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return denied
    from tools.dashboard import vault_seal_central
    from tools.network.storagekit import groups
    from tools.network.storagekit.errors import StorageError
    from tools.vault.key_sealer import NoSecuredLayer, VaultSealerNotReady

    body = await request.json()
    principal = api_auth.principal_from_request(request)
    try:
        operator_org = operator_org_for_request(request, principal)
    except NamedOrgRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    org = operator_org or (principal.org if principal.kind is api_auth.ApiPrincipalKind.ORG_SESSION
                           and principal.org not in (None, "", "personal") else None)
    if org is None:
        return JSONResponse({"error": "name the organization"}, status_code=400)
    name, tier = body["name"], body["tier"]
    set_id = vault_seal_central.ORGANIZATION_TIER_SET[tier]
    group_id = None
    if body.get("to"):
        try:
            # The operator's terminal (it named the org) or dashboard sees the
            # member's private groups; a session only its launching
            # workspace's own (ruling Q3).
            member = operator_org is not None or api_auth.sees_private_groups(request)
            group_id = groups.resolve_group(vault_seal_central.member_fold(
                org, private=member,
                own_group=None if member else api_auth.launching_group(request)), body["to"])
        except StorageError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
    args = (set_id, VAULT_CREDENTIAL_REVISION, name, {"value": body["value"]})
    kwargs = dict(org=org, state="raw", vault_group_id=group_id)
    destination = {"org": org, "set_id": set_id, "key": name, "group_id": group_id}
    try:
        setting_id = settings_ops.write_by_key(*args, **kwargs)
    except settings_ops.SettingsSignerRefused as refused:
        if refused.reason != "signer_tier_persona_required":
            return _signer_refused_response(refused)
        return _raise_persona_signature(principal, operator_org, name, args, kwargs,
                                        destination=destination)
    except NoSecuredLayer:
        # The audience's first secured secret (auto-8xaro): the member's
        # signature of the storage prompt mints its layer in their browser
        # first, then this value is sealed and signed.
        return _raise_persona_signature(principal, operator_org, name, args, kwargs,
                                        destination=destination)
    except VaultSealerNotReady as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    return JSONResponse({"id": setting_id, "set_id": set_id, "key": name}, status_code=201)


async def deposit_vault_secret(request: Request):
    """POST /api/vault/deposit/{approval_id}  {"value": ...} -> the sealed row.

    The operator's half of a Central ``vault_seal`` request: the value typed in
    the browser is sealed into the destination the request FROZE (tier, set
    and ``<org>:name`` key), through the same ``write_by_key`` seam ``graph
    vault seal`` uses. The browser then commits the decision with only the
    returned ``setting_id``; the validator proves that row sits at the frozen
    destination before the grant is recorded.

    Authority is the verified human operator session — the same actor that
    may decide the request — and the request must still be open. The value
    is never logged, never stored outside the sealed row, and never echoed.
    """
    # Local imports: the approval machinery must not load with this module.
    from tools.dashboard import vault_definition_kinds, vault_seal_central
    from tools.dashboard.approval_service import (
        ApprovalServiceError,
        resolve_human_approval_actor,
    )
    from tools.dashboard.attention_routes import approval_runtime

    try:
        actor = resolve_human_approval_actor(request)
    except ApprovalServiceError as exc:
        status = 503 if exc.code == "not_configured" else 401
        return JSONResponse({"error": exc.code}, status_code=status)
    approval_id = request.path_params["approval_id"]
    try:
        status = approval_runtime().approvals.status(approval_id)
    except ApprovalServiceError as exc:
        if exc.code == "not_found":
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse({"error": "unavailable"}, status_code=503)
    payload = status.request.payload
    if payload.get("kind") != vault_seal_central.KIND:
        return JSONResponse({"error": "not found"}, status_code=404)
    if payload.get("decider") != {"kind": "person", "id": actor.decider_ref}:
        return JSONResponse({"error": "not found"}, status_code=404)
    if status.resolution is not None:
        return JSONResponse(
            {"error": "this request has already been decided"}, status_code=409,
        )
    try:
        body = await request.json()
    except Exception:
        body = None
    frozen_group = vault_seal_central.frozen_group(payload)
    if frozen_group is not None:
        return await _group_deposit(frozen_group, body)
    try:
        destination = vault_seal_central.frozen_destination(payload)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if isinstance(body, dict) and set(body) <= {"signature"}:
        # The second step of a write that needs the member's persona
        # signature (auto-r2lpw.15): {} returns the record to sign,
        # {"signature"} stores the row with it.
        return _persona_deposit(approval_id, destination, body.get("signature"))
    if not isinstance(body, dict) or set(body) != {"value"}:
        return JSONResponse(
            {"error": "vault deposit accepts only value, or a signature"}, status_code=400,
        )
    value = body.get("value")
    if not isinstance(value, str) or not value:
        return JSONResponse(
            {"error": "refusing to vault an empty secret"}, status_code=400,
        )
    if len(value.encode("utf-8")) > vault_seal_central.MAX_VALUE_BYTES:
        return JSONResponse(
            {"error": "the secret exceeds the vault size limit"}, status_code=400,
        )
    from tools.vault.key_sealer import VaultSealerNotReady

    try:
        if (
            destination["org"] is None
            and not destination["replace"]
            and vault_seal_central.existing_row_id(
                destination["set_id"], destination["key"],
            ) is not None
        ):
            raise VaultError(
                f"{destination['name']!r} already exists; the request did not "
                "ask to replace it"
            )
        definition = destination["definition"]
        if definition is not None:
            # The registry definition's kind: refused here, before sealing,
            # while the value can still be inspected (auto-9ynrc.1).
            vault_definition_kinds.validate(definition["kind"], value)
        class_id = None
        if destination["tier"] == "secured" and destination["org"] is None:
            class_id = resolve_personal_root_class_id("personal-root")
        args = (destination["set_id"], VAULT_CREDENTIAL_REVISION, destination["key"],
                {"value": value})
        # An organization destination seals to its audience (auto-r2lpw.10):
        # the organization, or the frozen secret group.
        kwargs = dict(org=destination["org"], state="raw", vault_policy_class_id=class_id,
                      vault_group_id=destination["group_id"],
                      # The access the registry definition declares is stored
                      # on the secret at deposit (vault_definition: "dashboard
                      # (never delivered into a session), session, or all").
                      vault_access=definition["access"] if definition is not None else None)
        try:
            setting_id = settings_ops.write_by_key(*args, **kwargs)
        except settings_ops.SettingsSignerRefused as refused:
            if refused.reason != "signer_tier_persona_required":
                raise
            # The member must sign this write in their browser: prepare the
            # sealed row and hand back the record (the value goes no further).
            _PERSONA_WRITES[approval_id] = settings_ops.prepare_persona_write(*args, **kwargs)
            return _sign_response(approval_id)
    except settings_ops.SettingsSignerRefused as refused:
        return _signer_refused_response(refused)
    except SchemaValidationError as exc:
        return JSONResponse({"error": f"schema validation failed: {exc}"}, status_code=400)
    except settings_ops.VaultSealerMissing as exc:
        return JSONResponse({"error": str(exc)}, status_code=423)
    except VaultSealerNotReady as exc:
        # An organization audience with no secured layer, at either seal: the
        # same 409 and remedy as the CLI path.
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        value = ""
        body = None
    return _deposit_receipt(approval_id, destination, setting_id)


async def _group_deposit(frozen: dict, body) -> JSONResponse:
    """The operator's half of a secret-group event (auto-bwfsh, flow 9).

    ``{}`` returns what the browser signs: the frozen event and the
    organization's genesis id, from which it derives the persona after a root
    unlock, and for a private group the parents its event cites.
    ``{"event"}`` is the ledger event it signed, carrying the signed groups
    record: it must be exactly the frozen request, and the fold decides
    authority before it is kept. A private group's event is sealed into the
    envelope pool and never touches the ledger (graph://912cc9da-fb3 §2a); a
    public group's (until B10) is appended to the ledger. A group add then
    provisions the newcomer through the one provisioning call; a private
    group's remove adopts the departed signer's rows (§2c).
    """
    from tools.dashboard import vault_seal_central
    from tools.dashboard.network_routes import append_client_signed_event
    from tools.network.ledger import Event, LedgerError

    private = frozen.get("visibility") == "private"
    if body == {}:
        try:
            genesis_id = vault_seal_central.organization_fold(frozen["org"]).genesis_id
        except Exception as exc:  # noqa: BLE001 — the planner's own refusal text
            return JSONResponse({"error": str(exc)}, status_code=404)
        reply = {**frozen, "genesis_id": genesis_id}
        if private:
            view = settings_ops.private_view(frozen["org"])
            if view is None:
                return JSONResponse({"error": _NO_PRIVATE_VIEW}, status_code=409)
            reply["parents"] = await asyncio.to_thread(view.event_parents,
                                                       frozen.get("group_id"))
        return JSONResponse({"sign_group": reply}, status_code=202)
    if not isinstance(body, dict) or set(body) != {"event"} or not isinstance(body["event"], str):
        return JSONResponse({"error": "a group event deposit carries only event"}, status_code=400)
    try:
        event = Event.from_json(body["event"])
        event.verify_sig()
    except (LedgerError, ValueError, TypeError) as exc:
        return JSONResponse({"error": f"group event rejected: {exc}"}, status_code=400)
    if not vault_seal_central.event_matches_group(event, frozen):
        return JSONResponse({"error": "the signed event is not this request's group event"},
                            status_code=400)
    try:
        if private:
            outcome = await asyncio.to_thread(_seal_private_group_event, frozen, event)
        else:
            outcome = await asyncio.to_thread(
                append_client_signed_event, frozen["org"], event, label=f"group {frozen['op']}")
    except (LedgerError, OSError) as exc:
        return JSONResponse({"error": f"could not append the group event: {exc}"}, status_code=400)
    if isinstance(outcome, JSONResponse):
        return outcome
    from tools.dashboard.unlock_routes import adopt_private_rows, provision_organization_members

    if frozen["op"] == "add":
        await asyncio.to_thread(provision_organization_members, frozen["org"])
    elif frozen["op"] == "remove" and private:
        # The departed member's audited rows this dashboard accepted before
        # are resealed now, not only at the next sign-in (auto-99oc2).
        await asyncio.to_thread(adopt_private_rows, frozen["org"])
    return JSONResponse({"event_id": outcome, "op": frozen["op"]}, status_code=201)


_NO_PRIVATE_VIEW = ("this dashboard holds no private view of the organization; "
                    "unlock it and try again")


def _seal_private_group_event(frozen: dict, event):
    """Seal one browser-signed private group event into the envelope pool
    from this member's view: gate on the parents the sign step handed out
    (the organization's heads and the group's), TRIAL-FOLD it in the
    augmented ledger so an unauthorized event is a refusal naming the fold's
    reason and writes nothing, then seal it under the epoch of the roster it
    produces, authored by this dashboard's storage delegate. Returns the
    event id or a refusal. Blocking: call it from a worker thread."""
    from tools.dashboard.unlock_routes import _agent_delegate
    from tools.vault.key_sealer import VaultSealerNotReady

    org = frozen["org"]
    view = settings_ops.private_view(org)
    if view is None:
        return JSONResponse({"error": _NO_PRIVATE_VIEW}, status_code=409)
    author = _agent_delegate(org)
    if author is None:
        return JSONResponse({"error": "this dashboard holds no storage delegate for the "
                                      "organization; unlock it and try again"}, status_code=423)
    if sorted(event.parents) != view.event_parents(frozen.get("group_id")):
        return JSONResponse({"error": "the organization or the group advanced; "
                                      "refresh and retry"}, status_code=409)
    verdict = view.seams([event])[0]
    if not verdict.valid.get(event.event_id, False):
        reason = verdict.reasons.get(event.event_id, "invalid")
        return JSONResponse({"ok": False, "error": f"group {frozen['op']} refused: {reason}",
                             "reason": reason}, status_code=403)
    try:
        view.emit_event(event, author)
    except VaultSealerNotReady as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    return event.event_id


def _raise_persona_signature(principal, operator_org, name: str, args: tuple,
                             kwargs: dict, destination: dict | None = None) -> JSONResponse:
    """A session's write that needs the member's persona signature
    (auto-r2lpw.15): the value is sealed now and the member signs the record
    in Central, through the ``vault_seal`` approval, after a root unlock."""
    from tools.dashboard import vault_seal_central

    from tools.vault.key_sealer import NoSecuredLayer, VaultSealerNotReady

    try:
        pending = settings_ops.prepare_persona_write(*args, **kwargs)
    except NoSecuredLayer:
        # No class key to seal to until the member's browser mints the
        # audience's first generation in the signature's unlock (auto-8xaro):
        # the value waits in this process's memory only.
        pending = DeferredPersonaWrite.hold(args, kwargs)
    except settings_ops.VaultNameInOtherTier as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except settings_ops.SettingsSignerRefused as refused:
        return _signer_refused_response(refused)
    except VaultSealerNotReady as exc:
        # An organization audience with no secured layer yet: refused with the
        # remedy (coordinator ruling A, pending the operator's answer).
        return JSONResponse({"error": str(exc)}, status_code=409)
    from tools.dashboard.approval_http_bridge import ApprovalHttpBridgeError

    # A replacement is a replacement in either store: probe where the row is.
    key = args[2] if isinstance(pending, DeferredPersonaWrite) else pending.record["key"]
    if getattr(pending, "private", None) is not None:
        existing = settings_ops.read_private(pending.org, args[0], key, pending.group_id)
    elif destination is not None:
        existing = settings_ops._existing_base_id(args[0], args[1], key, destination["org"])
    else:
        existing = vault_seal_central.existing_row_id(args[0], key)
    try:
        approval_id = vault_seal_central.request_persona_signature(
            principal, name=name, tier=schema_registry.declared_vault_tier(args[0]),
            replace=existing is not None,
            operator_org=operator_org, destination=destination,
        )
    except ApprovalHttpBridgeError as exc:
        if isinstance(pending, DeferredPersonaWrite):
            pending.zero()
        return JSONResponse({"error": f"the signature request was refused: {exc}"},
                            status_code=409)
    _PERSONA_WRITES[approval_id] = pending
    if isinstance(pending, DeferredPersonaWrite):
        pending.expire_at(approval_id)
    logger.info(
        "personal_vault_seal_awaits_signature caller=%s key=%s approval=%s",
        principal.subject, key, approval_id,
    )
    return JSONResponse({
        "pending": True, "approval_id": approval_id,
        "set_id": args[0], "key": key,
    }, status_code=202)


#: Persona-signed writes prepared and awaiting the member's signature, by the
#: approval that raised them. In this process only: a restart drops them and
#: the deposit is made again.
_PERSONA_WRITES: dict = {}


class DeferredPersonaWrite:
    """A session's secured write to an audience with no secured layer yet
    (auto-8xaro), waiting for the member's signature. Nothing can be sealed
    until the member's browser mints the audience's first generation, so the
    value is held in this process's memory only, as bytes zeroed when it is
    dropped: at the signature step (once sealed), on the request's decision,
    at its expiry, or by a restart. Never on disk, in a log, or in any
    request, decision or resolution."""

    def __init__(self, args: tuple, kwargs: dict, value: bytearray):
        self.args, self.kwargs, self.value = args, kwargs, value
        self.timer = None

    @classmethod
    def hold(cls, args: tuple, kwargs: dict) -> "DeferredPersonaWrite":
        set_id, revision, key, payload = args
        return cls((set_id, revision, key), dict(kwargs),
                   bytearray(payload["value"].encode("utf-8")))

    @property
    def org(self):
        return self.kwargs.get("org")

    @property
    def group_id(self):
        return self.kwargs.get("vault_group_id")

    def expire_at(self, approval_id: str) -> None:
        """Drop the value at the request's deadline: an expired request is
        derived, never written, so no decision event will come."""
        import threading
        import time

        from tools.dashboard.attention_routes import approval_runtime

        deadline = approval_runtime().approvals.status(approval_id).request.payload.get(
            "expires_at")
        if deadline is None:
            return
        self.timer = threading.Timer(max(0.0, float(deadline) - time.time()),
                                     drop_persona_write, args=(approval_id,))
        self.timer.daemon = True
        self.timer.start()

    def prepare(self):
        """Seal and prepare the write now that the audience may have a layer;
        raises ``NoSecuredLayer`` while it still has none."""
        payload = {"value": self.value.decode("utf-8")}
        try:
            return settings_ops.prepare_persona_write(*self.args, payload, **self.kwargs)
        finally:
            payload.clear()

    def zero(self) -> None:
        self.value[:] = b"\x00" * len(self.value)
        if self.timer is not None:
            self.timer.cancel()


def drop_persona_write(approval_id: str) -> None:
    """Forget the write waiting on *approval_id*, zeroing a held value."""
    pending = _PERSONA_WRITES.pop(approval_id, None)
    if isinstance(pending, DeferredPersonaWrite):
        pending.zero()


def _signer_refused_response(refused) -> JSONResponse:
    return JSONResponse({
        "error": f"the write was refused: {refused.reason}",
        "reason": refused.reason,
    }, status_code=409)


def _sign_response(approval_id: str) -> JSONResponse:
    pending = _PERSONA_WRITES[approval_id]
    return JSONResponse({"sign": pending.record}, status_code=202)


def _deposit_receipt(approval_id: str, destination, setting_id: str) -> JSONResponse:
    logger.info(
        "vault_seal_deposited approval=%s tier=%s key=%s setting_id=%s",
        approval_id, destination["tier"], destination["key"], setting_id,
    )
    return JSONResponse({
        "setting_id": setting_id,
        "set_id": destination["set_id"],
        "key": destination["key"],
        "tier": destination["tier"],
        "name": destination["name"],
    }, status_code=201)


def _persona_deposit(approval_id: str, destination, signature) -> JSONResponse:
    """The record awaiting this approval's persona signature, or (given the
    signature) the row stored with it."""
    if approval_id not in _PERSONA_WRITES and destination.get("access_change"):
        if (refused := _prepare_access_change(approval_id, destination)) is not None:
            return refused
    pending = _PERSONA_WRITES.get(approval_id)
    if isinstance(pending, DeferredPersonaWrite) and signature is None:
        # The member's browser has minted the audience's first generation in
        # this unlock (auto-8xaro): seal now, and hand back the record to sign.
        from tools.vault.key_sealer import VaultSealerNotReady

        try:
            prepared = pending.prepare()
        except VaultSealerNotReady as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except settings_ops.SettingsSignerRefused as refused:
            return _signer_refused_response(refused)
        drop_persona_write(approval_id)
        _PERSONA_WRITES[approval_id] = pending = prepared
    if isinstance(pending, DeferredPersonaWrite):
        return JSONResponse({"error": "sign the sealed record first; deposit again"},
                            status_code=409)
    if pending is None or (pending.org, pending.record["set_id"], pending.record["key"],
                           pending.group_id) != (destination["org"], destination["set_id"],
                                                 destination["key"], destination["group_id"]):
        return JSONResponse(
            {"error": "no write is waiting for a signature on this request; deposit again"},
            status_code=409,
        )
    if signature is None:
        return _sign_response(approval_id)
    if not isinstance(signature, str):
        return JSONResponse({"error": "signature must be hex"}, status_code=400)
    try:
        setting_id = settings_ops.commit_persona_write(pending, signature)
    except settings_ops.SettingsSignerRefused as refused:
        return _signer_refused_response(refused)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    _PERSONA_WRITES.pop(approval_id, None)
    return _deposit_receipt(approval_id, destination, setting_id)


def _not_vaulted(set_id: str) -> JSONResponse:
    return JSONResponse({"error": f"{set_id!r} is not a vaulted set"}, status_code=400)


async def remove_vault_credential(request: Request):
    """Remove one sealed credential from the caller's own namespace.

    The caller names the bare credential name; the store key is derived
    through the same routing seam ``vault_open`` and ``seal`` use, so remove
    accepts exactly the address read accepts. An explicit organization
    prefix is refused with the derives-the-namespace message rather than
    half-matching another namespace's row.
    """
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return denied
    set_id = request.path_params["set_id"]
    name = request.path_params["name"]
    if schema_registry.declared_vault_tier(set_id) is None:
        return _not_vaulted(set_id)
    if schema_registry.declared_vault_tier(set_id) == "secured":
        # A session that could delete a secured secret could re-create it
        # unsigned (no live row left to replace) and have the next approved
        # release deliver its value (E4): removal is the operator's act.
        from tools.dashboard.attention_routes import operator_mutation_guard

        if (refused := operator_mutation_guard(request)) is not None:
            return refused
    # Local import: vault_open_approvals pulls in the approval machinery,
    # which this module must not load at import time.
    from tools.dashboard.vault_open_approvals import _setting_route
    principal = api_auth.principal_from_request(request)
    try:
        routed_key, scope = _setting_route(
            principal, set_id, name,
            operator_org=operator_org_for_request(request, principal))
        layers = settings_ops.layers_for(set_id, routed_key, org=scope)
        base = layers.get("base") or {}
        if not base.get("id"):
            return JSONResponse(
                {"error": (
                    f"no sealed credential named {name!r} in your vault "
                    "namespace"
                )},
                status_code=404,
            )
        if layers.get("shadowed_bases"):
            return JSONResponse(
                {"error": (
                    f"{name!r} resolves to more than one live row; removal "
                    "by name is ambiguous — name the setting id"
                )},
                status_code=409,
            )
        settings_ops.remove_setting(base["id"], org=scope)
    except NamedOrgRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except (ValueError, SchemaValidationError) as exc:
        # _setting_route names the operation it was written for; this is the
        # same derivation refusal, labelled for this verb.
        message = str(exc)
        if message.startswith("vault_open "):
            message = "vault_remove " + message[len("vault_open "):]
        return JSONResponse({"error": message}, status_code=400)
    logger.info(
        "vault_credential_removed caller_kind=%s caller=%s caller_org=%s "
        "set_id=%s key=%s setting_id=%s",
        principal.kind.value,
        principal.subject,
        principal.org,
        set_id,
        routed_key,
        base["id"],
    )
    return JSONResponse({"ok": True, "set_id": set_id, "key": routed_key})


async def enroll_password(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        if "password" in body:
            raise VaultError("plaintext passwords are not accepted over HTTP; submit armor and public_key")
        with _store() as store:
            f = service.enroll_password_factor_material(
                store, body["factor_id"], body["public_key"], body["armor"]
            )
        return JSONResponse({"factor_id": f.factor_id, "public_key": f.public_key}, status_code=201)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


def _openers(body):
    raw = body.get("openers")
    if not isinstance(raw, dict) or not raw:
        raise VaultError("openers must be a non-empty factor_id -> seed_hex object")
    try:
        return {k: bytes.fromhex(v) for k, v in raw.items()}
    except (TypeError, ValueError) as exc:
        raise VaultError("openers contain invalid seed hex") from exc


async def create_class(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        with _store() as store:
            cid = service.create_policy_class(store, body["policy"], body["factor_ids"], created_at=_now())
            record = store.get_class(cid)
        return JSONResponse(record.to_dict(), status_code=201)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def class_factor(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        with _store() as store:
            if "password" in body:
                raise VaultError("plaintext passwords are not accepted over HTTP; submit armor and public_key")
            factor = service.enroll_password_factor_material(
                store, body["factor_id"], body["public_key"], body["armor"]
            )
            record = store.get_class(request.path_params["class_id"])
            store.put_class(extend_class(record, _openers(body), factor))
            return JSONResponse(store.get_class(request.path_params["class_id"]).to_dict())
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def revoke(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    try:
        with _store() as store:
            service.revoke_and_rekey(store, request.path_params["class_id"], request.path_params["factor_id"], created_at=_now())
            return JSONResponse(store.get_class(request.path_params["class_id"]).to_dict())
    except VaultError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def show_class(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    try:
        with _store() as store:
            return JSONResponse(store.get_class(request.path_params["class_id"]).to_dict())
    except VaultError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)


async def seal(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        with _store() as store:
            service.seal_setting(
                store, request.path_params["name"], body["class_id"], body["genesis_id"],
                body["required_policy"],
            )
        # The CEK is an internal cryptographic intermediate, never a transport
        # result. This legacy low-level route records the wrap only; the real
        # Setting seal workflow is the operator-cookie ceremony.
        return JSONResponse({
            "setting_name": request.path_params["name"],
            "class_id": body["class_id"],
            "sealed": True,
        }, status_code=201)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def open_setting(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    return JSONResponse({
        "error": (
            "content-encryption keys are never returned; read the secured "
            "Setting through a vault_open approval"
        ),
    }, status_code=410)


async def reseal(request: Request):
    if (denied := _guard(request)) is not None:
        return denied
    try:
        body = await request.json()
        with _store() as store:
            service.reseal_setting(store, request.path_params["name"], _openers(body))
        return JSONResponse({"setting_name": request.path_params["name"], "resealed": True})
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)



async def share_vault_credential(request: Request):
    """Copy one AUDITED credential from the caller's namespace into another
    organization's namespace, re-sealed by the process delegate.

    POST /api/vault/credential/{set_id}/{name}/share  {"to_org": slug, "replace": bool}

    An audited secret opens unattended for its holder, so sharing it needs no
    human factor: the source session's own authority to read it IS the consent,
    and the delegate re-seals the one value into ``<to_org>:<name>`` through the
    ordinary vaulted write path. The plaintext exists only where an audited
    release already holds it. A SECURED secret is refused here: it needs the
    operator's factor at release and re-enrolment at the secured tier
    (bead auto-2pgaq, the two-ledger protocol).
    """
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return denied
    set_id = request.path_params["set_id"]
    name = request.path_params["name"]
    tier = schema_registry.declared_vault_tier(set_id)
    if tier is None:
        return _not_vaulted(set_id)
    if tier == "secured":
        return JSONResponse(
            {"error": (
                "a secured secret is shared with the operator's factor and "
                "re-enrolled at the secured tier; that ceremony is not built yet "
                "(auto-2pgaq). Only audited secrets can be shared unattended."
            )},
            status_code=400,
        )
    if schema_registry.declared_org_writeback_key_strategy(set_id) != "org_slug:credential_name":
        return JSONResponse(
            {"error": f"{set_id!r} has no organization namespace to share into"},
            status_code=400,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("to_org"), str):
        return JSONResponse({"error": "body must be {to_org: slug, replace?: bool}"}, status_code=400)
    to_org = body["to_org"].strip()
    replace = bool(body.get("replace", False))
    from tools.graph import org_ops
    try:
        org_ops._validate_slug(to_org)
    except Exception as exc:
        return JSONResponse({"error": f"to_org: {exc}"}, status_code=400)

    from tools.dashboard.vault_open_approvals import _setting_route
    from tools.graph.schemas.registry import derive_org_writeback_key
    principal = api_auth.principal_from_request(request)
    try:
        operator_org = operator_org_for_request(request, principal)
        source_key, _scope = _setting_route(principal, set_id, name,
                                            operator_org=operator_org)
    except NamedOrgRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except (ValueError, LookupError, SchemaValidationError) as exc:
        message = str(exc)
        if message.startswith("vault_open "):
            message = "vault_share " + message[len("vault_open "):]
        return JSONResponse({"error": message}, status_code=400)
    if (operator_org or principal.org) == to_org:
        return JSONResponse(
            {"error": f"{name!r} is already in the {to_org!r} namespace"}, status_code=400,
        )
    destination_key = derive_org_writeback_key(set_id, to_org, name)

    # The launcher's read: org=None routes to the personal store with no
    # prefix filter, and the delegate opens audited rows in-process.
    members = settings_ops.read_set(set_id, org=None, peers=[], key_equals=source_key)
    source = next(
        (m for m in (getattr(members, "members", None) or []) if getattr(m, "key", None) == source_key),
        None,
    )
    if source is None:
        return JSONResponse(
            {"error": f"no sealed credential named {name!r} in your vault namespace"},
            status_code=404,
        )
    if getattr(source, "vault_error", None) is not None:
        return JSONResponse(
            {"error": "the vault is cold; unlock the dashboard, then share again"},
            status_code=503,
        )
    payload = getattr(source, "payload", None)
    if not isinstance(payload, dict) or not payload:
        return JSONResponse({"error": "source credential is malformed"}, status_code=500)

    existing = settings_ops.layers_for(set_id, destination_key, org=None)
    if (existing.get("base") or {}).get("id") and not replace:
        return JSONResponse(
            {"error": f"{to_org}:{name} already exists; pass replace=true to overwrite"},
            status_code=409,
        )
    try:
        # The copy keeps the source's access, so sharing never widens who may
        # receive the secret (auto-r2lpw.12).
        setting_id = settings_ops.write_by_key(
            set_id, source.stored_revision, name, dict(payload), org=to_org,
            vault_access=source.vault_access,
        )
    except settings_ops.VaultNameInOtherTier as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except Exception as exc:
        logger.warning("vault_share write failed for %s -> %s: %s", source_key, destination_key, exc)
        return JSONResponse({"error": f"destination write failed: {type(exc).__name__}"}, status_code=500)
    logger.info(
        "vault_credential_shared caller_kind=%s caller=%s from=%s to=%s setting_id=%s replace=%s",
        principal.kind.value, principal.subject, source_key, destination_key, setting_id, replace,
    )
    return JSONResponse({
        "ok": True, "set_id": set_id, "from_key": source_key,
        "to_key": destination_key, "setting_id": setting_id,
    })


async def legacy_reseal(request: Request):
    """POST /api/vault/legacy-reseal {name, to}: move one AUDITED organization
    secret still sealed to a retired PUBLIC group into a private group, then
    delete the public row (B9 auto-cyi5p, graph://912cc9da-fb3 §2g steps 3-4).

    The one explicit legacy read of coordinator ruling Q2 (a): organization
    reads ignore the public group's row, so this route alone opens it. The
    operator only (their host terminal or dashboard naming the org); the
    value is opened and sealed again inside the dashboard, never returned.
    A retry after a write whose delete failed finds the same value already
    in the group and only deletes. B10 (auto-ty0e5) deletes this route."""
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return denied
    from tools.dashboard import vault_seal_central
    from tools.network.storagekit import groups
    from tools.network.storagekit.errors import StorageError
    from tools.vault.storage_object import parse_locator

    principal = api_auth.principal_from_request(request)
    try:
        org = operator_org_for_request(request, principal)
    except NamedOrgRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    if org is None:
        return JSONResponse({"error": "the operator names the organization (--org SLUG)"},
                            status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or set(body) != {"name", "to"} \
            or not all(isinstance(body[f], str) and body[f] for f in ("name", "to")):
        return JSONResponse({"error": "body must be {name, to}"}, status_code=400)
    name = body["name"]
    set_id = vault_seal_central.ORGANIZATION_TIER_SET["audited"]

    try:
        [source] = [m for m in settings_ops.read_set(
            set_id, org=org, peers=[], key_equals=name, public_group_residue=True).members
            if m.key == name] or [None]
    except VaultError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if source is None:
        return JSONResponse(
            {"error": f"no audited {org} secret named {name!r} is sealed to another audience"},
            status_code=404)
    locator = parse_locator(_stored_payload(org, source.id))
    public = {groups.group_content_domain_id(locator["genesis_id"], gid)
              for gid, view in vault_seal_central.organization_fold(org).groups.items()
              if getattr(view.charter, "visibility", "public") == "public"}
    if locator["domain_id"] not in public:
        return JSONResponse(
            {"error": f"{name!r} is not sealed to a public secret group"}, status_code=400)
    if source.vault_error is not None:
        return JSONResponse({"error": source.vault_error.message}, status_code=503)

    try:
        group_id = groups.resolve_group(vault_seal_central.member_fold(org), body["to"])
    except StorageError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    if settings_ops.private_writer_for(org, group_id) is None:
        return JSONResponse(
            {"error": f"{body['to']!r} is not a private group this dashboard holds"},
            status_code=400)

    value = source.payload["value"]
    held = settings_ops.read_private(org, set_id, name, group_id)
    if held is not None and held.value().get("value") != value:
        return JSONResponse(
            {"error": f"{name!r} already holds a different value in that group"},
            status_code=409)
    try:
        if held is None:
            settings_ops.write_by_key(set_id, source.stored_revision, name, {"value": value},
                                      org=org, vault_group_id=group_id,
                                      vault_access=source.vault_access)
        moved = settings_ops.read_private(org, set_id, name, group_id)
        if moved is None or moved.value().get("value") != value:
            return JSONResponse(
                {"error": f"{name!r} did not read back from the group; the public row is kept"},
                status_code=500)
        settings_ops.remove_setting(source.id, org=org)
    except settings_ops.SettingsSignerRefused as refused:
        return _signer_refused_response(refused)
    except (KeyError, TypeError, ValueError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    logger.info("vault_legacy_reseal org=%s key=%s group=%s removed=%s",
                org, name, group_id, source.id)
    return JSONResponse({"ok": True, "key": name, "group_id": group_id,
                         "removed": source.id}, status_code=201)


def _stored_payload(org: str, setting_id: str):
    """The stored payload (a locator) of one organization-store row."""
    db = settings_ops._open_read(org)
    try:
        row = db.conn.execute("SELECT payload FROM settings WHERE id = ?",
                              (setting_id,)).fetchone()
    finally:
        db.close()
    return json.loads(row["payload"])


async def change_vault_access(request: Request):
    """POST /api/vault/access/{name}  {"access": "dashboard"|"session"|"all"}

    Changes who an AUDITED secret is released to (auto-7xl03). Coordinator
    ruling 2026-11-01: open and re-seal inside the dashboard exactly as vault
    share does, never print or return the value, and commit only with the
    member's persona signature. Only the audited set is looked up. The value is opened here,
    sealed again with the new access, and stored when the member signs.
    """
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return denied
    from tools.dashboard import vault_seal_central
    from tools.dashboard.vault_open_approvals import _setting_route

    name = request.path_params["name"]
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or set(body) != {"access"}:
        return JSONResponse({"error": "body must be {access}"}, status_code=400)
    principal = api_auth.principal_from_request(request)
    set_id = vault_seal_central.TIER_SET["audited"]
    try:
        operator_org = operator_org_for_request(request, principal)
        key, _scope = _setting_route(principal, set_id, name, operator_org=operator_org)
    except NamedOrgRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except (ValueError, SchemaValidationError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    members = settings_ops.read_set(set_id, org=None, peers=[], key_equals=key)
    source = next((m for m in members.members if m.key == key), None)
    if source is None:
        return JSONResponse(
            {"error": f"no audited secret named {name!r} in your vault namespace"},
            status_code=404,
        )
    if source.vault_access == body["access"]:
        return JSONResponse({"key": key, "access": source.vault_access})
    if source.vault_error is not None:
        return JSONResponse(
            {"error": "the vault is cold; unlock the dashboard, then try again"},
            status_code=503,
        )
    from tools.dashboard.approval_http_bridge import ApprovalHttpBridgeError

    # The write is prepared when the member's browser asks for the record to
    # sign (_persona_deposit), as a deposit's is: a personal persona that is
    # not registered yet is then registered by the browser and the request
    # retried (depositWithSignature), instead of refusing here.
    try:
        approval_id = vault_seal_central.request_persona_signature(
            principal, name=name, tier="audited", replace=True, operator_org=operator_org,
            access_change={"from": source.vault_access or "all", "to": body["access"]},
        )
    except ApprovalHttpBridgeError as exc:
        return JSONResponse({"error": f"the signature request was refused: {exc}"},
                            status_code=409)
    return JSONResponse({"pending": True, "approval_id": approval_id,
                         "set_id": set_id, "key": key}, status_code=202)


def _prepare_access_change(approval_id: str, destination: dict) -> "JSONResponse | None":
    """Prepare a raised access change for signature from the request's frozen
    destination, so a dashboard restart while it waits loses nothing: the
    secret is read and sealed again with its new access now, so the value is
    never held while the request waits. ``None`` when prepared, else the
    refusal."""
    set_id, key = destination["set_id"], destination["key"]
    access = destination["access_change"]["to"]
    members = settings_ops.read_set(set_id, org=None, peers=[], key_equals=key)
    source = next((m for m in members.members if m.key == key), None)
    if source is None:
        return JSONResponse({"error": f"{key!r} no longer exists"}, status_code=409)
    if source.vault_error is not None:
        return JSONResponse(
            {"error": "the vault is cold; unlock the dashboard, then try again"},
            status_code=503,
        )
    try:
        _PERSONA_WRITES[approval_id] = settings_ops.prepare_persona_write(
            set_id, source.stored_revision, key, dict(source.payload),
            org=None, state="raw", vault_access=access,
        )
    except settings_ops.SettingsSignerRefused as refused:
        return _signer_refused_response(refused)
    except (SchemaValidationError, VaultError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return None


async def deliver_vault_credential(request: Request):
    """Deliver one AUDITED secret of any ``@vaulted`` set from the caller's
    namespace into the caller's own private session ramfs, unattended
    (auto-u0q28).

    POST /api/vault/credential/{set_id}/{name}/deliver  {"ttl_seconds": 0}

    The secured tier already delivers this way after the operator decides
    (vault_open_approvals → vault_release_delivery). An audited secret opens
    unattended for its holder, so the same delivery runs without a ceremony:
    the delegate opens the row, the privileged helper creates the session's
    private ``/run/secrets`` ramfs on first use and writes the file (0600), and
    only the receipt path crosses back. The value never enters a response.
    """
    if (denied := api_auth.require_authenticated_api_caller(request)) is not None:
        return denied
    set_id = request.path_params["set_id"]
    name = request.path_params["name"]
    tier = schema_registry.declared_vault_tier(set_id)
    if tier is None:
        return _not_vaulted(set_id)
    if tier == "secured":
        return JSONResponse(
            {"error": "a secured secret is released through the operator ceremony "
                      "(request_vault_open), not unattended"},
            status_code=400,
        )
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
    ttl = body.get("ttl_seconds", 0)
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or ttl < 0:
        return JSONResponse({"error": "ttl_seconds must be >= 0"}, status_code=400)

    principal = api_auth.principal_from_request(request)
    session = principal.subject
    from tools.dashboard.dao import dashboard_db
    if not isinstance(session, str) or not session or dashboard_db.get_session(session) is None:
        return JSONResponse(
            {"error": "delivery needs a live session container to deliver into; "
                      "this caller is not a session"},
            status_code=400,
        )
    if schema_registry.declared_home(set_id) == "machine" and principal.org_bound:
        # Operator decision C (2026-10-31): a machine-homed secret goes only
        # to a session launched on this machine (the live session row above)
        # with operator authority -- never an organization's session.
        return JSONResponse(
            {"error": "a machine secret is delivered only to sessions launched on "
                      "this machine with operator authority"},
            status_code=403,
        )
    from tools.dashboard.vault_open_approvals import _setting_route
    try:
        routed_key, scope = _setting_route(
            principal, set_id, name,
            operator_org=operator_org_for_request(request, principal))
    except NamedOrgRefused as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except (ValueError, LookupError, SchemaValidationError) as exc:
        message = str(exc)
        if message.startswith("vault_open "):
            message = "vault_deliver " + message[len("vault_open "):]
        return JSONResponse({"error": message}, status_code=400)

    members = settings_ops.read_set(set_id, org=scope, peers=[], key_equals=routed_key)
    source = next(
        (m for m in (getattr(members, "members", None) or []) if getattr(m, "key", None) == routed_key),
        None,
    )
    # The operator's own read (their terminal or dashboard) also finds a
    # secret inside a private group this dashboard is a member of, as
    # vault_open does for a secured one (B4 R-e); an organization session
    # is told nothing of a private group here (ruling Q3).
    try:
        private = settings_ops.read_private(scope, set_id, routed_key) \
            if principal.global_authority else None
    except ValueError as exc:            # the name is live in two private groups
        return JSONResponse({"error": str(exc)}, status_code=400)
    if private is not None and source is not None:
        return JSONResponse(
            {"error": f"{routed_key!r} is held by the organization and a private group"},
            status_code=400,
        )
    if private is not None:
        source = SimpleNamespace(vault_access=private.payload.get("access"), vault_error=None,
                                 payload=private.value())
    if source is None:
        return JSONResponse(
            {"error": f"no sealed credential named {name!r} in your vault namespace"},
            status_code=404,
        )
    from tools.vault.storage_object import DASHBOARD_ONLY

    if getattr(source, "vault_access", None) == DASHBOARD_ONLY:
        # Only the member's dashboard uses it; never a session (auto-r2lpw.12).
        return JSONResponse(
            {"error": "this secret is not released into sessions"}, status_code=403,
        )
    if getattr(source, "vault_error", None) is not None:
        return JSONResponse(
            {"error": "the vault is cold; unlock the dashboard, then read again"},
            status_code=503,
        )
    payload = getattr(source, "payload", None) or {}
    from tools.dashboard import vault_release_delivery
    import uuid as _uuid
    row = {
        "id": _uuid.uuid4().hex,
        "session": session,
        "request": {
            "ttl_seconds": ttl,
            "setting": {"set_id": set_id, "key": routed_key},
            "target": f"{set_id}/{routed_key}",
        },
    }
    try:
        receipt = await asyncio.to_thread(vault_release_delivery.deliver_payload, row, payload)
    except vault_release_delivery.VaultDeliveryError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    except Exception as exc:
        logger.warning("vault_deliver failed for %s into %s: %s", routed_key, session, type(exc).__name__)
        return JSONResponse({"error": f"delivery failed: {type(exc).__name__}"}, status_code=502)
    logger.info(
        "vault_credential_delivered caller_kind=%s session=%s key=%s path=%s",
        principal.kind.value, session, routed_key, receipt.get("path"),
    )
    return JSONResponse(receipt)


# ── An organization audience's secured layer (auto-189ri) ───────────────


async def secured_layer_state(request: Request):
    """GET /api/vault/secured-layer?org=<slug>: per audience its members'
    published recipients and its valid generation rows, for the member's
    browser to mint, extend or cycle (graph://52d41773-fb9 §5.5, §5.6)."""
    if (denied := _guard(request)) is not None:
        return denied
    from tools.dashboard.unlock_routes import _agent_delegate, private_view
    from tools.vault.org_secured_layer import audience_state

    org = request.query_params["org"]
    delegate = _agent_delegate(org)
    return JSONResponse(await asyncio.to_thread(
        audience_state, org, private_view(org),
        viewer=None if delegate is None else delegate.public_hex))


async def secured_layer_generation(request: Request):
    """POST /api/vault/secured-layer/{org}/generation: store one generation
    row the member's browser minted, signed by the member's persona, keyed
    ``<audience>:<gen_id>``.

    ``{"record": row}`` returns the record to sign; ``{"setting_id",
    "signature"}`` stores it -- the existing persona-signed write
    (prepare_persona_write / commit_persona_write)."""
    if (denied := _guard(request)) is not None:
        return denied
    from tools.graph.schemas.vault_class_generation import (
        CLASS_GENERATION_REVISION,
        CLASS_GENERATION_SET_ID,
    )

    body = await request.json()
    if "record" in body:
        record = body["record"]
        # The key names the generation; the signed record covers the key, so
        # the payload does not repeat it.
        payload = {k: v for k, v in record.items() if k not in ("class_id", "gen_id")}
        try:
            pending = settings_ops.prepare_persona_write(
                CLASS_GENERATION_SET_ID, CLASS_GENERATION_REVISION,
                f"{record['class_id']}:{record['gen_id']}", payload,
                org=request.path_params["org"],
            )
        except settings_ops.SettingsSignerRefused as refused:
            return _signer_refused_response(refused)
        _PERSONA_WRITES[pending.setting_id] = pending
        return JSONResponse({"sign": pending.record, "setting_id": pending.setting_id},
                            status_code=202)
    pending = _PERSONA_WRITES.get(body["setting_id"])
    if pending is None or pending.record.get("set_id") != CLASS_GENERATION_SET_ID:
        return JSONResponse({"error": "no generation is waiting for this signature"},
                            status_code=409)
    del _PERSONA_WRITES[body["setting_id"]]
    try:
        setting_id = _commit_generation(pending, body["signature"])
    except settings_ops.SettingsSignerRefused as refused:
        return _signer_refused_response(refused)
    return JSONResponse({"setting_id": setting_id}, status_code=201)


def _commit_generation(pending, signature: str) -> str:
    """Store a signed generation row: an org row, or, for a private group in
    this member's view, a pool row (graph://912cc9da-fb3 §2d item 1). The
    private row is judged as the org row is, at the member's augmented fold:
    the signature, the signer the member's own key, and the generation valid
    at the frontier it cites. Its epoch statement is signed by the member's
    storage delegate. Returns the stored row's key."""
    from tools.dashboard.unlock_routes import _agent_delegate, private_view
    from tools.vault.private_domain import is_private_group

    record, org = pending.record, pending.org
    class_id, gen_id = record["key"].split(":", 1)
    view = private_view(org)
    if view is not None:
        view.refresh()
    if view is None or not is_private_group(view.seams()[0], class_id):
        return settings_ops.commit_persona_write(pending, signature)

    from tools.network.idkit.errors import SignatureError
    from tools.network.settingskit.authority import (
        REFUSED_INVALID_GENERATION, persona_signed,
    )
    from tools.network.settingskit.envelope import EnvelopeFormatError, verify_record
    from tools.vault.org_secured_layer import generation_valid

    def refused(reason):
        return settings_ops.SettingsSignerRefused(org, record["set_id"], record["key"], reason)

    try:
        verify_record(record, signature)
    except (SignatureError, EnvelopeFormatError, ValueError, TypeError):
        raise refused("signature_invalid") from None
    frontier, fold_at, _ancestry = view.seams()
    if record["org"] != frontier.genesis_id:
        raise refused("signer_unknown")
    if not persona_signed(frontier, record["signing_key"]):
        raise refused("signer_tier_persona_required")
    row = {**record["payload"], "class_id": class_id, "gen_id": gen_id}
    if not generation_valid(row, record["signing_key"], fold_at):
        raise refused(REFUSED_INVALID_GENERATION)
    author = _agent_delegate(org)
    if author is None:
        raise refused("storage_delegate_unavailable")
    return view.publish_generation(class_id, record, signature, author)


# ── Private groups: secured adoption and the roster (auto-99oc2) ─────────


def _adoptable_secured(org: str) -> list:
    """The live SECURED rows of *org*'s private groups this dashboard adopts
    (graph://912cc9da-fb3 §2c): accepted here before their signer left."""
    from tools.dashboard.unlock_routes import _VAULT_CACHE

    view, cache = settings_ops.private_view(org), _VAULT_CACHE.get("cache")
    if view is None or cache is None:
        return []
    _live, adoptable = view.judge(cache)
    return [row for row in adoptable if row.tier == "secured"]


def _adopt_bundle(org: str, row) -> dict:
    """What the member's browser needs to open *row*'s content key: the
    generation its key is sealed under and the sealed key, as a vault_open
    bundle carries them. Nothing here opens anything."""
    from tools.dashboard.vault_open_approvals import _class_snapshot

    sealed, _body = row.value()
    snapshot, _record = _class_snapshot(sealed.policy_class_id, org,
                                        gen_id=sealed.sealed_cek.get("gen_id"))
    return {"class_id": sealed.policy_class_id, "policy": sealed.required_policy,
            "genesis_id": row.header.genesis_id, "setting_name": row.header.object_id,
            "sealed_cek": sealed.sealed_cek, "generation": snapshot["generation"]}


def _list_adoptable(org: str) -> dict:
    from tools.dashboard.vault_seal_central import organization_fold

    rows = []
    for row in _adoptable_secured(org):
        rows.append({"row_key": row.row_key, "group_id": row.group_id,
                     "bundle": _adopt_bundle(org, row)})
    return {"genesis_id": organization_fold(org).genesis_id, "rows": rows}


def _prepare_adoption(org: str, row_key: str, content_key_hex: str):
    """Reseal one adoptable secured row: open its body with the content key
    the member's browser opened, and prepare the same value as a new row of
    the group under its current secured layer, for the member's persona to
    sign. The value is in this process's memory for this call only."""
    from tools.vault.storage_object import open_secured_envelope

    row = next((r for r in _adoptable_secured(org) if r.row_key == row_key), None)
    if row is None:
        raise LookupError("that row is not one this dashboard adopts")
    content_key = bytearray.fromhex(content_key_hex)
    try:
        payload = open_secured_envelope(row.payload["body"], row.header, content_key)
    finally:
        content_key[:] = bytes(len(content_key))
    try:
        return settings_ops.prepare_persona_write(
            row.set_id, row.schema_revision, row.key, payload, org=org,
            state=row.record["publication_state"], vault_access=row.payload.get("access"),
            vault_group_id=row.group_id,
        )
    finally:
        payload = None


async def private_adopt(request: Request):
    """POST /api/vault/private-adopt/{org}: adopt by reseal for SECURED rows
    of a private group, in the member's browser (graph://912cc9da-fb3 §2c;
    audited rows are adopted by the dashboard alone).

    ``{}`` lists the adoptable rows, each with the bundle its content key
    opens from; ``{"row_key", "content_key"}`` reseals one under the group's
    current secured layer and returns the record to sign; ``{"setting_id",
    "signature"}`` stores it (the persona-signed private write)."""
    if (denied := _guard(request)) is not None:
        return denied
    org = request.path_params["org"]
    body = await request.json()
    if body == {}:
        return JSONResponse(await asyncio.to_thread(_list_adoptable, org))
    if not isinstance(body, dict):
        return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
    if set(body) == {"row_key", "content_key"}:
        try:
            pending = await asyncio.to_thread(_prepare_adoption, org, str(body["row_key"]),
                                              str(body["content_key"]))
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except settings_ops.SettingsSignerRefused as refused:
            return _signer_refused_response(refused)
        except (VaultError, ValueError, TypeError, KeyError) as exc:
            return JSONResponse({"error": f"the row could not be opened: {exc}"},
                                status_code=400)
        _PERSONA_WRITES[pending.setting_id] = pending
        return JSONResponse({"sign": pending.record, "setting_id": pending.setting_id},
                            status_code=202)
    if set(body) == {"setting_id", "signature"}:
        pending = _PERSONA_WRITES.get(body["setting_id"])
        if pending is None or pending.org != org or getattr(pending, "private", None) is None:
            return JSONResponse({"error": "no adoption is waiting for this signature"},
                                status_code=409)
        del _PERSONA_WRITES[body["setting_id"]]
        try:
            setting_id = await asyncio.to_thread(settings_ops.commit_persona_write, pending,
                                                 body["signature"])
        except settings_ops.SettingsSignerRefused as refused:
            return _signer_refused_response(refused)
        return JSONResponse({"setting_id": setting_id}, status_code=201)
    return JSONResponse({"error": "an adoption step carries {}, row_key and content_key, "
                                  "or setting_id and signature"}, status_code=400)


def group_roster(org: str) -> list:
    """The private groups this dashboard's view of *org* holds, each with its
    admins and members by name (a short key when the directory has none),
    and whether this dashboard's member is one of its admins. A dashboard
    with no view (a non-member, or before unlock) lists none."""
    from tools.dashboard import member_directory
    from tools.dashboard.unlock_routes import _agent_delegate
    from tools.network.storagekit.acceptance import resolve_member_key
    from tools.vault.private_domain import private_groups

    view = settings_ops.private_view(org)
    if view is None:
        return []
    frontier = view.seams()[0]
    names = {row["persona_pub"]: row["display_name"] for row in member_directory.rows(org)}
    author = _agent_delegate(org)

    def person(persona):
        return {"persona": persona, "display_name": names.get(persona),
                "short": persona[:8] + "…"}

    out = []
    for group_id in private_groups(frontier):
        charter = frontier.groups[group_id].charter
        out.append({
            "group_id": group_id, "name": charter.name, "description": charter.description,
            "admins": [person(p) for p in charter.admins],
            "members": [person(p) for p in sorted(frontier.group_members(group_id))],
            "viewer_is_admin": author is not None and resolve_member_key(
                frontier, author.public_hex, frozenset(charter.admins)) is not None,
        })
    return sorted(out, key=lambda g: (g["name"], g["group_id"]))


async def vault_groups(request: Request):
    """GET /api/vault/groups?org=<slug>: the private groups this member sees."""
    if (denied := _guard(request)) is not None:
        return denied
    org = request.query_params.get("org")
    if not org:
        return JSONResponse({"error": "org is required"}, status_code=400)
    return JSONResponse({"org": org, "groups": await asyncio.to_thread(group_roster, org)})


async def org_audiences(request: Request):
    """GET /api/orgs/{slug}/audiences: the audiences this member is in and
    can open, each with its key, workspaces, secrets and unfilled
    definitions; no person (graph://912cc9da-fb3 §2f, ``vault_audiences``)."""
    if (denied := _guard(request)) is not None:
        return denied
    from tools.dashboard import vault_audiences
    from tools.dashboard.unlock_routes import _VAULT_CACHE, _agent_delegate, private_view

    slug = request.path_params["slug"]
    delegate = _agent_delegate(slug)
    sections = await asyncio.to_thread(
        vault_audiences.audiences, slug, view=private_view(slug), cache=_VAULT_CACHE.get("cache"),
        viewer=None if delegate is None else delegate.public_hex)
    return JSONResponse({"org": slug, "audiences": sections})


ROUTES = [
    Route("/api/orgs/{slug}/audiences", org_audiences, methods=["GET"]),
    Route("/api/vault/secured-layer", secured_layer_state, methods=["GET"]),
    Route("/api/vault/private-adopt/{org}", private_adopt, methods=["POST"]),
    Route("/api/vault/groups", vault_groups, methods=["GET"]),
    Route("/api/vault/secured-layer/{org}/generation", secured_layer_generation,
          methods=["POST"]),
    Route("/api/identity/factors", factors, methods=["GET"]),
    Route("/api/identity/vault-anchors", root_anchors, methods=["GET"]),
    Route("/api/identity/vault-anchors", enroll_root_anchor, methods=["POST"]),
    Route(
        "/api/identity/vault-anchors/{anchor_id}/classes",
        create_root_class,
        methods=["POST"],
    ),
    Route(
        "/api/identity/vault-anchors/{anchor_id}/classes/{class_id}/generations",
        append_root_class_generation,
        methods=["POST"],
    ),
    Route("/api/identity/vault-settings", seal_personal_setting, methods=["POST"]),
    Route("/api/vault/deposit/{approval_id}", deposit_vault_secret, methods=["POST"]),
    Route("/api/vault/org-seal", seal_org_setting, methods=["POST"]),
    Route("/api/vault/legacy-reseal", legacy_reseal, methods=["POST"]),
    Route(
        "/api/vault/credential/{set_id}/{name}",
        remove_vault_credential,
        methods=["DELETE"],
    ),
    Route(
        "/api/vault/credential/{set_id}/{name}/share",
        share_vault_credential,
        methods=["POST"],
    ),
    Route("/api/vault/access/{name}", change_vault_access, methods=["POST"]),
    Route(
        "/api/vault/credential/{set_id}/{name}/deliver",
        deliver_vault_credential,
        methods=["POST"],
    ),
    Route("/api/identity/factors/password", enroll_password, methods=["POST"]),
    Route("/api/identity/classes", create_class, methods=["POST"]),
    Route("/api/identity/classes/{class_id}", show_class, methods=["GET"]),
    Route("/api/identity/classes/{class_id}/factors", class_factor, methods=["POST"]),
    Route("/api/identity/classes/{class_id}/factors/{factor_id}", revoke, methods=["DELETE"]),
    Route("/api/identity/settings/{name}/seal", seal, methods=["POST"]),
    Route("/api/identity/settings/{name}/open", open_setting, methods=["POST"]),
    Route("/api/identity/settings/{name}/reseal", reseal, methods=["POST"]),
]
