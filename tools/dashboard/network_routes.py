"""auto.network identity routes — C1/C2 ceremonies' server side.

Read routes backing the C2 sign-on ceremony in
``static/js/network-signon.mjs`` (spec §6.3):

* ``GET /api/network/org-key`` — the org root key as its passphrase-
  encrypted armor (``autonomy.network.org-key``). Same discipline as
  ``/api/sign-key``: the server stores and serves the ENCRYPTED blob
  only; decryption happens in the operator's browser (invariant I1).
* ``GET /api/network/binding`` — the org's registry binding row
  (``autonomy.network.binding``): org UUID, root pub, registry URL. The
  ceremony pins the minted cert's org to this and refuses an org key
  whose public half disagrees with the bound root.
* ``POST /api/network/revocations`` — forwards a browser-minted,
  root-signed revocation record to the registry (``POST
  /v1/revocations``, spec §4.5). The record is self-authorizing; this
  route adds no authority, it only bridges the browser to the registry
  so revocation works without cross-origin registry access. Nothing here
  ever signs anything (I1 applied to the root, §6.3 to the session key).

Write routes backing the C1 create-org-identity ceremony in
``static/js/network-identity.js`` (spec §6.2–6.3, bead auto-40fob):

* ``GET /api/network/registry`` — the registry destination this
  deployment registers against. Server-configured
  (``AUTONOMY_NETWORK_REGISTRY_URL``), never taken from the browser —
  the same frozen-destination discipline C3's approval executor uses,
  so a compromised page cannot point the ceremony at a hostile registry.
* ``POST /api/network/org-key`` — stores the armored root key. The body
  must parse as the canonical idkit armor (``tools/network/idkit/
  armor.py``); anything plaintext-shaped is refused (I1 tested
  rejection). Refuses to overwrite an existing identity (409).
* ``POST /api/network/register`` — forwards the browser's ROOT-DIRECT
  registration envelope to the configured registry (``POST /v1/orgs``,
  §4.1) and, on 201, persists ``autonomy.network.binding``. The
  envelope must be self-signed by the root whose encrypted armor is
  ALREADY stored — registering an unstorable identity would strand the
  org. This route holds no keys and signs nothing (I1).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import hashlib
import hmac
import json
import os
import re
import time
import urllib.parse
from pathlib import Path

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tools.network.registry.switches import NO_NEW_ORGANIZATIONS
from tools.dashboard import remote_api

from tools.data_paths import resolve_store
# Safe at module scope: api_auth imports only starlette, and defers its one
# unlock_routes import into the call. The reverse edge is what is circular.
from tools.dashboard.api_auth import (
    organization_scope_from_request,
    principal_from_request,
    require_global_api_authority,
    resolve_scoped_org,
)
from tools.graph import schemas, settings_ops
# Importing registers the autonomy.network.* Setting schemas (they
# self-register on import).
from tools.graph.schemas.network_identity import (  # noqa: F401
    NETWORK_BINDING_REVISION,
    NETWORK_BINDING_REVISION_2,
    NETWORK_BINDING_SET_ID,
    NETWORK_ORG_KEY_REVISION,
    NETWORK_ORG_KEY_SET_ID,
    SERVE_CERT_SCOPE,
)
from tools.graph.schemas.personal_identity import PERSONAL_IDENTITY_SET_ID

from tools.network.invitation import DEFAULT_REGISTRY_URL  # noqa: E402,F401
_PERSONA_PUB_RE = re.compile(r"^[0-9a-f]{64}\Z")
_BINDING_GENERATION_RE = re.compile(r"^[0-9a-f]{64}\Z")
_BINDING_OUTCOMES = frozenset({"claimed", "already_bound_self", "reclaimed_expired"})


def _canonical_binding_policy(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    if value == {"mode": "none"}:
        return {"mode": "none"}
    if (
        set(value) == {"mode", "recovery_pub"}
        and value.get("mode") == "recovery-key"
        and isinstance(value.get("recovery_pub"), str)
        and _PERSONA_PUB_RE.fullmatch(value["recovery_pub"])
    ):
        return {"mode": "recovery-key", "recovery_pub": value["recovery_pub"]}
    return None


def _validated_binding_response(value, *, registration: bool) -> dict | None:
    if not isinstance(value, dict):
        return None
    expected = {
        "org_uuid", "root_pub", "binding_generation", "expires_at", "recovery_policy"
    }
    if registration:
        expected.add("outcome")
    if set(value) != expected:
        return None
    if (
        not isinstance(value.get("org_uuid"), str)
        or not isinstance(value.get("root_pub"), str)
        or _PERSONA_PUB_RE.fullmatch(value["root_pub"]) is None
        or not isinstance(value.get("binding_generation"), str)
        or _BINDING_GENERATION_RE.fullmatch(value["binding_generation"]) is None
        or type(value.get("expires_at")) is not int
        or value["expires_at"] < 0
        or value["expires_at"] > 9_007_199_254_740_991
        or _canonical_binding_policy(value.get("recovery_policy")) is None
    ):
        return None
    if registration and value.get("outcome") not in _BINDING_OUTCOMES:
        return None
    return dict(value)

def _serve_child_used_by_another_local_org(
    child_pub: str, current_org
) -> bool:
    """Refuse cross-org child-key reuse using only this machine's store.

    This is the client-side A1 check. The registry deliberately keeps no
    cross-org key index because such an index would itself be an identity
    correlation mechanism. Every organization's serving credential on this
    machine is one row of the machine-homed set ``autonomy.machine.serve-cert``
    keyed by org_uuid (graph://67d0aa5f-885 D5), so the scan is one read. A
    pinned GRAPH_DB represents a single settings scope and has no machine
    store to compare.
    """
    if os.environ.get("GRAPH_DB"):
        return False
    from tools.dashboard.link_serving_supervisor import _binding_org_uuid
    from tools.graph.schemas.machine_serve_cert import MACHINE_SERVE_CERT_SET_ID

    current_uuid = _binding_org_uuid(current_org)
    try:
        members = settings_ops.read_set(MACHINE_SERVE_CERT_SET_ID, org="machine")
    except Exception:
        # Fresh-per-org serving children are a privacy boundary. A store we
        # cannot inspect is not evidence that the child is new.
        return True
    for member in members:
        if member.key == current_uuid or not isinstance(member.payload, dict):
            continue
        if member.payload.get("child_pub") == child_pub:
            return True
    return False


def _registry_url() -> str:
    """The registry destination — server config only, never the request."""
    return os.environ.get("AUTONOMY_NETWORK_REGISTRY_URL") or DEFAULT_REGISTRY_URL


def _mock_mode() -> bool:
    # The mock dashboard has no settings DB and no org identity; the
    # chrome must land deterministically signed-out there.
    return bool(os.environ.get("DASHBOARD_MOCK"))


def _first_member(set_id: str, org: str | None):
    """Lexically-first member of a keyed set, or None. One row is the
    common case; with several, the lexically first key wins
    deterministically (v1: no selector, matching link_approvals)."""
    members = sorted(
        settings_ops.read_owned_set(set_id, org=org).members, key=lambda m: m.key
    )
    for m in members:
        if isinstance(m.payload, dict):
            return m
    return None


def _registration_binding_context(org: str | None):
    """Return the one exact local V1/V2 binding used by registration.

    Registration is also the root-direct refresh/reclaim transport.  Once a
    local binding exists, its coordinates and registry destination are the
    server-owned context; mere row presence is not enough authority to replace
    it.  Fail closed on partial, multiple, malformed, or key/payload-mismatched
    state instead of choosing one row and contacting the default registry.
    """
    result = settings_ops.read_owned_set(NETWORK_BINDING_SET_ID, org=org)
    if any(result.dropped.values()):
        raise ValueError("binding query returned partial or dropped state")
    if not result.members:
        return None
    if len(result.members) != 1:
        raise ValueError("registration requires exactly one local binding")
    member = result.members[0]
    if member.stored_revision not in (
        NETWORK_BINDING_REVISION,
        NETWORK_BINDING_REVISION_2,
    ):
        raise ValueError("local binding has an unsupported schema revision")
    if not isinstance(member.payload, dict):
        raise ValueError("local binding payload is malformed")
    schemas.validate_payload(
        NETWORK_BINDING_SET_ID, member.stored_revision, member.payload
    )
    registry_url = member.payload.get("registry_url")
    binding_key = (
        urllib.parse.urlsplit(registry_url).netloc or registry_url
        if isinstance(registry_url, str)
        else None
    )
    if not binding_key or member.key != binding_key:
        raise ValueError("local binding key does not match its registry URL")
    if _canonical_binding_policy(member.payload.get("recovery_policy")) is None:
        raise ValueError("local binding recovery policy is malformed")
    return member


def _same_registration_binding(left, right) -> bool:
    if left is None or right is None:
        return left is right
    return (
        left.id == right.id
        and left.key == right.key
        and left.stored_revision == right.stored_revision
        and left.payload == right.payload
    )


def _root_pub_has_stored_armor(org: str | None, root_pub: str) -> bool:
    """True when ``root_pub``'s encrypted armor is already persisted, so a
    registration binding it cannot strand the key when the page closes.

    A normal org proves recoverability with its ``NetworkOrgKeyV2`` org-key.
    The PERSONAL org (``org is None``) binds the personal root itself, whose
    armor is the personal identity row (``autonomy.identity.personal``) — the
    reachability cert the fleet mints is signed by that same personal root, so
    the personal org must bind it, and the personal identity satisfies the
    identical recoverability invariant without a redundant org-key.
    """
    org_key = _first_member(NETWORK_ORG_KEY_SET_ID, org)
    if org_key is not None and org_key.payload.get("root_pub") == root_pub:
        return True
    # Personal org: the scope resolves to the personal store (the CALLER_ORG
    # sentinel collapses to None when no org is stamped), the bound root IS the
    # personal root, and its recoverable armor is the personal identity row —
    # gate the fallback on true personal scope so a NAMED org still requires its
    # own org-key.
    if settings_ops._resolve_org_arg(org) is None:
        personal = _first_member(PERSONAL_IDENTITY_SET_ID, None)
        if (
            personal is not None
            and personal.payload.get("root_pub") == root_pub
            and personal.payload.get("armored_private_key")
        ):
            return True
    return False


async def get_org_key(request: Request) -> JSONResponse:
    """The org's armored (encrypted) network root key, or 404.

    Operator-only (auto-6ff9b). :func:`_scoped_org` refuses a caller that
    NAMES another org, which is a different question from whether the caller
    may read at all: an unauthenticated request for its OWN org passed that
    check and received the key. The blob is passphrase-encrypted or sealed
    rather than plaintext, so this is not immediate compromise — it is
    unauthenticated disclosure of offline-attackable material, which is the
    same severity argument that closed ``auto-1wwpf.2``.

    Every browser caller reaches this AFTER the session cookie exists, so the
    guard costs them nothing: unlock's serving-credential maintenance runs
    downstream of ``POST /api/identity/unlock/password`` (``unlock.js``
    awaits the cookie-issuing call before it starts maintenance), and the
    network-identity and worktrees screens are behind the human gate.
    """
    if _mock_mode():
        return JSONResponse({"error": "no network org key configured"}, status_code=404)
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    org, refused = resolve_scoped_org(request.query_params.get("org"), request=request)
    if refused is not None:
        return refused
    try:
        member = _first_member(NETWORK_ORG_KEY_SET_ID, org)
    except Exception as e:
        return JSONResponse({"error": f"could not read the org key setting: {e}"},
                            status_code=500)
    payload = member.payload if member is not None else {}
    # Two armor generations: revision-1 password armor and the revision-2
    # Option-B seal the founding ceremony writes. The browser opens either
    # with the one personal password; refusing to serve the sealed shape
    # made every ceremony-created org unable to sign on at all (auto-05tom).
    if not (payload.get("armored_private_key") or payload.get("sealed_root_key")):
        return JSONResponse({"error": (
            "This computer doesn't have this organization's key. Do this on the computer it was created on."
        )}, status_code=404)
    out = {"label": member.key, "root_pub": payload.get("root_pub")}
    for field in ("armored_private_key", "sealed_root_key",
                  "owner_kem_pub", "seal_purpose"):
        if payload.get(field):
            out[field] = payload[field]
    return JSONResponse(out)


async def get_binding(request: Request) -> JSONResponse:
    """The org's registry binding row, or 404."""
    if _mock_mode():
        return JSONResponse({"error": "no network binding configured"}, status_code=404)
    org, refused = resolve_scoped_org(request.query_params.get("org"), request=request)
    if refused is not None:
        return refused
    try:
        member = _first_member(NETWORK_BINDING_SET_ID, org)
    except Exception as e:
        return JSONResponse({"error": f"could not read the binding setting: {e}"},
                            status_code=500)
    if member is None:
        return JSONResponse({"error": (
            "This organization is not registered on auto.network yet."
        )}, status_code=404)
    payload = member.payload
    if not payload.get("org_uuid") or not payload.get("root_pub") \
            or not payload.get("registry_url"):
        return JSONResponse({"error": "the org's network binding row is malformed"},
                            status_code=500)
    return JSONResponse({"registry": member.key, **payload})


def _registry_client(base_url: str) -> httpx.AsyncClient:
    """Factory seam: tests swap this for an ASGITransport-backed client
    pointed at an in-process registry app."""
    return httpx.AsyncClient(base_url=base_url, timeout=15.0)


async def post_revocation(request: Request) -> JSONResponse:
    """Forward a root-signed revocation record to the registry (§4.5).

    Body: ``{org?: <graph org slug>, record: <RevocationRecord wire JSON>,
    revoked_cert: <DelegationCert wire JSON>}``. The registry verifies the
    record against the bound root; a bad record is ITS 403, not ours.
    """
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard has no registry"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"},
                            status_code=400)
    # Refuse a cross-org revocation before touching the (foreign) binding.
    org, refused = resolve_scoped_org(body.get("org"), request=request)
    if refused is not None:
        return refused
    if not isinstance(body.get("record"), str) \
            or not isinstance(body.get("revoked_cert"), str):
        return JSONResponse({"ok": False, "error": (
            "body must carry 'record' and 'revoked_cert' as canonical wire "
            "JSON strings"
        )}, status_code=400)
    try:
        member = _first_member(NETWORK_BINDING_SET_ID, org)
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the binding setting: {e}"},
                            status_code=500)
    if member is None:
        return JSONResponse({"ok": False,
                             "error": "this org has no auto.network binding"},
                            status_code=404)
    binding = member.payload
    forward = {
        "org": binding["org_uuid"],
        "record": body["record"],
        "revoked_cert": body["revoked_cert"],
    }
    try:
        async with _registry_client(binding["registry_url"]) as client:
            resp = await client.post("/v1/revocations", json=forward)
    except httpx.HTTPError as e:
        return JSONResponse({"ok": False, "error": (
            f"could not reach the registry at {binding['registry_url']}: {e}"
        )}, status_code=502)
    if resp.status_code != 201:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        return JSONResponse({"ok": False, "error": (
            f"registry refused the revocation ({resp.status_code}): {detail}"
        )}, status_code=502)
    return JSONResponse({"ok": True, **resp.json()})


async def get_registry(request: Request) -> JSONResponse:
    """The server-configured registry destination for the C1 ceremony."""
    return JSONResponse({"registry_url": _registry_url()})


def _validate_founding_wires(wires: list, org_id: str) -> list:
    """The four founding events, verified in an isolated in-memory ledger:
    genesis, role.define, invite, member.claim, each naming only its
    predecessor, the genesis binding *org_id*. Raises ValueError/LedgerError.
    Shared by the ledger install and the registry-first seed (auto-awyxd)."""
    from tools.network.ledger.events import Event
    from tools.network.ledger.store import LedgerStore

    events = [Event.from_json(wire) for wire in wires]
    expected_types = ["genesis", "role.define", "invite", "member.claim"]
    if [event.type for event in events] != expected_types:
        raise ValueError(
            "founding events must be genesis, role.define, invite, "
            "member.claim in that order"
        )
    if events[0].payload.get("org") != org_id:
        raise ValueError("genesis org must equal the local organization's stable id")
    if events[0].parents:
        raise ValueError("genesis must have no parents")
    for previous, event in zip(events, events[1:]):
        if event.parents != (previous.event_id,):
            raise ValueError("each founding event must name only its predecessor")
    with LedgerStore() as candidate:
        for event in events:
            candidate.append(event)
        candidate.refresh_projections(now=events[-1].hlc.ts)
    return events


async def post_ledger_found(request: Request) -> JSONResponse:
    """Atomically install one client-signed organization founding batch.

    The client supplies four canonical wire events; this route contributes
    no signatures and sees no root plaintext. The complete batch is verified
    in an isolated LedgerStore before a temporary durable store is atomically
    promoted into place, so a bad later event cannot strand a partial genesis.
    """
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"ok": False, "error": "body must be JSON"},
            status_code=400,
        )
    if not isinstance(body, dict):
        return JSONResponse(
            {"ok": False, "error": "body must be a JSON object"},
            status_code=400,
        )
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"ok": False, "error": "body must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    wires = body.get("events")
    if (
        not isinstance(wires, list)
        or len(wires) != 4
        or any(not isinstance(wire, str) for wire in wires)
    ):
        return JSONResponse(
            {
                "ok": False,
                "error": "events must be exactly four canonical wire strings",
            },
            status_code=400,
        )

    from tools.graph import org_ops
    from tools.network.ledger import LedgerError
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path

    org_ref = org_ops.get_org(requested_org)
    if org_ref is None:
        return JSONResponse(
            {"ok": False, "error": "local organization does not exist"},
            status_code=404,
        )
    store_path = org_ledger_db_path(requested_org)

    # Every LedgerStore open/fold/append below runs in a worker thread: an
    # append waits on the org DB write lock (up to the busy timeout) and must
    # never stall the event loop (auto-kd6tl).
    try:
        events = await asyncio.to_thread(_validate_founding_wires, wires, org_ref.id)
    except (LedgerError, ValueError, TypeError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"founding batch rejected: {exc}"},
            status_code=400,
        )
    batch_ids = [event.event_id for event in events]

    def _persist_batch() -> tuple[list | None, bool]:
        # The ledger tables are co-located inside the existing organization
        # database. Never replace that file: doing so would erase the orgs
        # row, graph content, and schema stamp. The complete batch has already
        # passed isolated validation above, so only verified events reach this
        # durable append path. A ledger that already holds EXACTLY this batch
        # is a resumed founding (auto-awyxd D2): nothing is appended, and the
        # records below run again.
        with LedgerStore(store_path) as durable:
            if len(durable) > 0:
                held = sorted(event.event_id for event in durable.events())
                if held == sorted(batch_ids):
                    return batch_ids, True
                return None, False
            event_ids = [durable.append(event) for event in events]
            durable.refresh_projections(now=events[-1].hlc.ts)
            return event_ids, False

    try:
        event_ids, resumed = await asyncio.to_thread(_persist_batch)
    except (LedgerError, OSError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"could not persist founding batch: {exc}"},
            status_code=500,
        )
    if event_ids is None:
        return JSONResponse(
            {
                "ok": False,
                "error": "organization ledger is already founded",
            },
            status_code=409,
        )

    # Every machine of the operator's fleet learns which organizations exist
    # from the fleet org roster (personal sync carries it; each machine then
    # materializes the store and pulls it -- fleet_sync_scheduler.
    # materialize_org_scopes_from_roster). Founding is the moment an
    # organization comes to exist, so this is where it joins the roster;
    # without it the organization stays on this machine alone.
    warnings = []
    roster_recorded = True
    try:
        from tools.network import fleet_org_roster

        await asyncio.to_thread(fleet_org_roster.publish_org, requested_org, org_ref.id)
    except Exception as exc:
        roster_recorded = False
        warnings.append(f"founded, but not added to the fleet org roster: {exc}")

    # Record WHICH member this node is. The ledger says the founder's persona
    # is a member; it cannot say that persona is US, because that depends on
    # who holds which seed -- and the seed never leaves the browser. The
    # persona's PUBLIC half is in the claim event the client just signed, so
    # this is read from the folded batch rather than derived from anything
    # secret. Without it a browser-founded organization has no record of who
    # its owner is on this node (auto-jdba4 follow-up).
    persona_recorded = True
    try:
        org_ops._record_persona_setting(
            requested_org,
            event_ids[0],
            events[3].payload["persona_pub"],
            source="found",
        )
        # The founder's own member-profile row is written when their storage
        # delegate is accepted (org_storage_delegate.accept), not here: this
        # process holds no signer for the organization yet, and an unsigned
        # row is refused by every other member's store.
    except Exception as exc:
        # The ledger is already durable and correct; failing the whole
        # founding here would leave a founded org the client believes failed.
        # Report it instead, so the gap is visible rather than silent.
        persona_recorded = False
        warnings.append(f"founded, but the owner persona was not recorded: {exc}")

    founded = {
        "ok": True,
        "genesis_id": event_ids[0],
        "event_ids": event_ids,
        "persona_recorded": persona_recorded,
        "roster_recorded": roster_recorded,
    }
    if resumed:
        founded["resumed"] = True
    if warnings:
        founded["warning"] = "; ".join(warnings)
    return JSONResponse(founded)


async def get_ledger_heads(request: Request) -> JSONResponse:
    """Return the founded ledger's identity and current signing frontier."""
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    requested_org = request.query_params.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"ok": False, "error": "query must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused

    from tools.network.ledger import LedgerError, LedgerStore, org_ledger_db_path

    store_path = org_ledger_db_path(requested_org)
    if not store_path.exists():
        return JSONResponse(
            {"ok": False, "error": "organization ledger is not founded"},
            status_code=404,
        )

    # Ledger read runs in a worker thread, off the event loop (auto-kd6tl).
    def _read_heads() -> JSONResponse:
        with LedgerStore(store_path) as store:
            genesis_id = store.ledger.genesis_id
            if genesis_id is None:
                return JSONResponse(
                    {"ok": False, "error": "organization ledger is not founded"},
                    status_code=409,
                )
            genesis = store.get(genesis_id).payload
            return JSONResponse(
                {
                    "genesis_id": genesis_id,
                    "heads": list(store.heads()),
                    # What the genesis declares, for a later registration.
                    "org_id": genesis.get("org"),
                    "recovery_pub": (genesis.get("recovery") or {}).get("recovery_pub"),
                }
            )

    try:
        return await asyncio.to_thread(_read_heads)
    except (LedgerError, OSError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"could not read authority ledger: {exc}"},
            status_code=500,
        )


def _claim_http_response(envelope: dict) -> JSONResponse:
    """Map one claim-service outcome to HTTP without changing its body."""
    discriminator = envelope.get("status")
    if discriminator in {"ok", "admitted", "pending", "ready", "absent"}:
        code = 200
    elif discriminator == "gone":
        code = {
            "invite-expired": 410,
            "invite-already-claimed": 409,
        }.get(envelope.get("reason"), 404)
    elif discriminator == "rejected":
        reason = envelope.get("reason")
        if reason in {
            "claim-bad-token",
            "claim-wrong-key",
            "approver-not-authorized",
        }:
            code = 403
        elif reason in {
            "invite-already-claimed",
            "persona-exists",
            "stale-heads",
        }:
            code = 409
        else:
            code = 400
    else:
        code = 500
    return JSONResponse(envelope, status_code=code)


def _claim_http_fault(exc: Exception) -> JSONResponse:
    """Malformed/internal exceptions are outside normal protocol outcomes."""
    from tools.network.ledger import LedgerError

    if isinstance(exc, FileNotFoundError):
        return JSONResponse(
            {"status": "gone", "reason": "unknown-org"},
            status_code=404,
        )
    if isinstance(exc, (LedgerError, TypeError, ValueError)):
        return JSONResponse(
            {
                "status": "rejected",
                "reason": "malformed-input",
                "detail": str(exc),
            },
            status_code=400,
        )
    return JSONResponse(
        {"status": "rejected", "reason": "internal-error"},
        status_code=500,
    )


def _claim_key_matches(
    claim_key: str,
    invite_ref: object,
    persona_pub: object,
) -> bool:
    if not isinstance(invite_ref, str) or not isinstance(persona_pub, str):
        return False
    try:
        material = (invite_ref + persona_pub).encode("ascii")
    except UnicodeEncodeError:
        return False
    return hashlib.sha256(material).hexdigest() == claim_key


def _membership_read_signer(slug: str | None):
    """``(key, cert, proof)`` for reading the registry's membership state as
    this node's member (auto-qy39h): the org's ``ok`` serving delegate from
    the machine vault, its certificate, and a membership-proof rider under a
    checkpoint this node retains (None when the persona cannot prove one). None
    when no serving delegate can be opened here; the read is then anonymous,
    which only a registry from before auto-qy39h answers."""
    if not slug:
        return None
    try:
        from tools.dashboard.link_serving_supervisor import serve_cert_state, serving_key_hex
        from tools.dashboard.org_sync_channels import _SlugSource
        from tools.network.idkit import DelegationCert, KeyPair
        from tools.network.org_member_channel import read_proof

        state = serve_cert_state(slug)
        if state.get("status") != "ok":
            return None
        cert = DelegationCert.from_json(state["cert"])
        key = KeyPair.from_private_hex(serving_key_hex(state))
        return key, cert, read_proof(_SlugSource(slug), str(cert.subject.id))
    except Exception:
        return None


def _registry_membership_state(
    binding: dict, *, slug: str | None = None, envelope: dict | None = None,
) -> tuple[dict | None, str | None]:
    """One registry read of the org's current membership checkpoint tuple
    ({seq, members_root, checkpointers_root, ledger_head}); (state, None) or
    (None, why). Sent as *envelope* when the browser signed one (a founding,
    with the org root in hand), else signed as *slug*'s member when this node
    holds its serving delegate (:func:`_membership_read_signer`)."""
    from tools.network.registry.membership_read import (
        MembershipReadError,
        read_membership_state,
    )

    org_uuid, registry_url = binding.get("org_uuid"), binding.get("registry_url")
    if not isinstance(org_uuid, str) or not isinstance(registry_url, str):
        return None, "binding names no registry"
    key, cert, proof = (None, None, None) if envelope is not None \
        else _membership_read_signer(slug) or (None, None, None)
    try:
        state = read_membership_state(registry_url, org_uuid, key, cert,
                                      proof=proof, envelope=envelope, timeout=8.0)
    except MembershipReadError as exc:
        if exc.status == 0:
            return None, exc.detail
        # Only the registry's own 404 says no membership state; anything else
        # (an unknown org, an expired registration, a 5xx) is named by its
        # answer, since this text reaches the operator through founding's
        # last step (auto-eztkg).
        if exc.status == 404 and exc.detail.startswith(_REGISTRY_NO_MEMBERSHIP_STATE):
            return None, "registry has no membership state"
        return None, (f"the registry's membership state could not be read "
                      f"({exc.status}: {exc.detail})")
    except Exception as exc:
        return None, f"registry unreachable: {exc}"
    if not isinstance(state, dict):
        return None, "registry membership state is malformed"
    return state, None


async def _membership_probe(client, org_uuid: str, signer) -> tuple:
    """``(response, signed)``: the registry's answer to a read of
    *org_uuid*'s membership state over *client* (an httpx client based at the
    registry), and whether the signed route gave it. The signed POST
    ``.../membership/query`` when *signer* (``(key, cert, proof)``) is given
    (auto-qy39h), falling back to the anonymous GET only when the registry
    predates that route, or the anonymous GET when there is no signer."""
    from tools.network.registry.membership_read import route_missing
    from tools.network.registry.signing import sign_request

    if signer is not None:
        key, cert, proof = signer
        path = f"/v1/orgs/{org_uuid}/membership/query"
        envelope = sign_request(key, "POST", path, {}, ts=int(time.time()), cert=cert)
        if proof is not None:
            envelope["membership_proof"] = proof
        probe = await client.post(path, json=envelope)
        try:
            detail = str(probe.json().get("detail", ""))
        except Exception:
            detail = ""
        if not route_missing(probe.status_code, detail):
            return probe, True
    return await client.get(f"/v1/orgs/{org_uuid}/membership"), False


def _adopt_state_by_fold(
    slug: str, state: object, *, source: str, bound: dict | None = None,
) -> dict:
    """Adopt a membership checkpoint *state* ({seq, members_root,
    checkpointers_root, ledger_head}) for *slug* when this node's own ledger
    reproduces it: fold at the state's ledger_head and require members_root
    equality (OrgAdmission.tla rule bundle_adopt; lemma AdoptedIsAuthentic
    holds because the root is recomputed, never trusted). *source* names where
    the state came from for the error text. Pure local; never signs.

    *bound* is the registry's current tuple, given when *state* comes from a
    party that is not the seq authority (a sponsor's bundle). The registry
    assigns seqs, so no genuine record has a seq above the registry's, and
    the record AT the registry's seq is the registry's: a sponsor cannot
    plant a seq that later genuine records would fail to exceed, nor a
    different roster under the registry's own seq.
    """
    from tools.dashboard import membership_checkpoint as cp
    from tools.network.ledger import membership_commitment as mc

    binding_member = _first_member(NETWORK_BINDING_SET_ID, slug)
    binding = binding_member.payload if binding_member is not None else None
    if not isinstance(binding, dict) or not isinstance(binding.get("org_uuid"), str):
        return {"ok": False, "error": "no registry binding"}
    org_uuid = binding["org_uuid"]
    if not isinstance(state, dict):
        return {"ok": False, "error": f"{source} carried no membership checkpoint"}
    try:
        seq = int(state["seq"])
        members_root, checkpointers_root = str(state["members_root"]), str(state["checkpointers_root"])
        ledger_head = str(state["ledger_head"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "error": f"{source} membership checkpoint is malformed"}
    if "org" in state and state["org"] != org_uuid:
        return {"ok": False, "error": f"{source} membership checkpoint is for another organization"}
    if bound is not None:
        try:
            bound_seq = int(bound["seq"])
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "error": "registry membership state is malformed"}
        if seq > bound_seq:
            return {"ok": False, "error": (
                f"{source} membership checkpoint claims seq {seq}; the registry is at {bound_seq}"
            )}
        if seq == bound_seq and (
            bound.get("members_root") != members_root or bound.get("ledger_head") != ledger_head
        ):
            return {"ok": False, "error": (
                f"{source} membership checkpoint at seq {seq} is not the registry's record"
            )}
    # A record that claims the org root's signature is verified as such before
    # anything else: the joiner's binding names the root, so a sponsor cannot
    # pass off a fabricated record under the root's name. A member-signed
    # record needs its prev chain, which no source here supplies, so only its
    # members_root is authenticated, by the fold below, and only the state
    # tuple is retained: a retained signed form is always a verified one.
    signer = state.get("signer")
    root_signed = isinstance(signer, str) and signer == binding.get("root_pub")
    if root_signed:
        try:
            mc.validate_checkpoint(state, root_pub=str(binding["root_pub"]))
        except mc.MembershipCommitmentError as exc:
            return {"ok": False, "error": f"{source} root-signed checkpoint does not verify: {exc}"}
    cached = cp._cached_adopted(slug)
    if isinstance(cached, dict) and int(cached.get("seq", -1)) >= seq:
        if (int(cached["seq"]) == seq and mc.chain_record_for(cached) is None
                and cached.get("members_root") == members_root
                and cached.get("checkpointers_root") == checkpointers_root
                and cached.get("ledger_head") == ledger_head):
            # Same record, retained before its signed bytes were available
            # (a cache from before the registry served them, or a bundle
            # from such a sponsor): attach the chain in place. Same seq,
            # same roots, so nothing regresses (reviewer G1 on 1c68b9dd).
            chain = _chain_record_of(state, seq, members_root, checkpointers_root, ledger_head)
            if chain is not None:
                cp.record_adopted(slug, {**cached, "chain_record": chain})
                return {"ok": True, "action": "chain-attached", "seq": seq}
        return {"ok": True, "action": "up-to-date", "seq": int(cached["seq"])}
    try:
        folded = cp._fold_at(slug, [ledger_head]) if cp._is_head(ledger_head) else None
    except Exception as exc:
        return {"ok": False, "error": f"this node's ledger has no head {ledger_head[:12]}: {exc}"}
    if folded is None or mc.members_root(folded) != members_root:
        return {"ok": False, "error": (
            f"the {source} members_root does not match this node's ledger at that head"
        )}
    if mc.checkpointers_root(folded) != checkpointers_root:
        return {"ok": False, "error": (
            f"the {source} checkpointers_root does not match this node's ledger at that head"
        )}
    record = dict(state) if root_signed else {
        "org": org_uuid, "seq": seq, "members_root": members_root,
        "checkpointers_root": checkpointers_root, "ledger_head": ledger_head,
    }
    if not root_signed:
        # Keep the signed bytes this state came with, for CHAINING only: the
        # next checkpoint's prev is the hash of the registry's stored record,
        # which a node that adopted by fold otherwise never holds. Trust
        # still comes from the fold above, never from these bytes.
        chain = _chain_record_of(state, seq, members_root, checkpointers_root, ledger_head)
        if chain is not None:
            record["chain_record"] = chain
    cp.record_adopted(slug, record)
    return {"ok": True, "action": "adopted", "seq": seq}


def _chain_record_of(state: dict, seq: int, members_root: str,
                     checkpointers_root: str, ledger_head: str) -> dict | None:
    """The signed record carried by *state* (itself when signed, else its
    ``checkpoint`` from the registry or ``chain_record`` from a bundle),
    when it describes exactly this state."""
    candidates = [state, state.get("checkpoint"), state.get("chain_record")]
    for candidate in candidates:
        if not isinstance(candidate, dict) or not isinstance(candidate.get("sig"), str):
            continue
        if not isinstance(candidate.get("signer"), str):
            continue
        try:
            same = (int(candidate["seq"]) == seq
                    and candidate["members_root"] == members_root
                    and candidate["checkpointers_root"] == checkpointers_root
                    and candidate["ledger_head"] == ledger_head)
        except (KeyError, TypeError, ValueError):
            continue
        if same:
            return {k: v for k, v in candidate.items() if k != "chain_record"}
    return None


def _adopt_registry_checkpoint(slug: str, read: dict | None = None) -> dict:
    """Adopt the registry's current membership checkpoint for *slug* when it
    agrees with this node's own ledger: one registry read, then
    :func:`_adopt_state_by_fold`. Used by sign-on preparation and the adopt
    route; the join install adopts the checkpoint carried in its bundle
    instead, bounded by the same read (post_join_outcome). *read* is a
    browser-signed read envelope (:func:`_registry_membership_state`)."""
    binding_member = _first_member(NETWORK_BINDING_SET_ID, slug)
    binding = binding_member.payload if binding_member is not None else None
    if not isinstance(binding, dict):
        return {"ok": False, "error": "no registry binding"}
    if read is not None:
        state, why = _registry_membership_state(binding, slug=slug, envelope=read)
    else:
        state, why = _registry_membership_state(binding, slug=slug)
    if state is None:
        return {"ok": False, "error": why}
    return _adopt_state_by_fold(slug, state, source="registry's")


def _adopt_bundle_checkpoint(slug: str, state: object) -> dict:
    """Join install: adopt the sponsor's bundled checkpoint by fold, bounded
    by the registry's current record (OrgAdmission.tla rule bundle_adopt).
    The registry's own record is retained too when this ledger holds its
    head; when it does not (a later admission this joiner has not pulled),
    the bundle's record still admits this joiner under E-any-adm."""
    binding_member = _first_member(NETWORK_BINDING_SET_ID, slug)
    binding = binding_member.payload if binding_member is not None else None
    if not isinstance(binding, dict):
        return {"ok": False, "error": "no registry binding"}
    bound, why = _registry_membership_state(binding, slug=slug)
    if bound is None:
        return {"ok": False, "error": f"cannot bound the bundle's checkpoint: {why}"}
    result = _adopt_state_by_fold(slug, state, source="join bundle's", bound=bound)
    if result.get("ok"):
        result["registry"] = _adopt_state_by_fold(slug, bound, source="registry's")
    return result


async def post_membership_checkpoint_adopt(request: Request) -> JSONResponse:
    """POST /api/network/membership-checkpoint/adopt {org, read?}: adopt the
    registry's current checkpoint when it matches this node's ledger. *read*
    is a read envelope the browser signed with the org root over the
    registry's ``POST .../membership/query`` (a founding, before this node
    holds a serving delegate to read with, auto-qy39h)."""
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard adopts nothing"}, status_code=502)
    try:
        body = await request.json()
    except Exception:
        body = {}
    org, refused = resolve_scoped_org((body or {}).get("org"), request=request)
    if refused is not None:
        return refused
    read = (body or {}).get("read")
    if read is not None and not isinstance(read, dict):
        return JSONResponse({"ok": False, "error": "'read' must be a signed envelope"},
                            status_code=400)
    result = await asyncio.to_thread(_adopt_registry_checkpoint, org, read)
    return JSONResponse(result, status_code=200 if result.get("ok") else 409)


async def join_workspace_access(request: Request) -> JSONResponse:
    """GET and PUT /api/network/join/workspace-access?invite_ref=: how far the
    person will trust the organization they ask to join (PUT ``{full}``). Kept
    by the invitation, and counts once the joining is through
    (organization_trust.joined). ``{full: null}``: nothing chosen yet."""
    from agents import organization_trust
    from tools.dashboard import api_auth
    from tools.dashboard.attention_routes import operator_mutation_guard

    put = request.method == "PUT"
    refused = operator_mutation_guard(request) if put else api_auth.require_global_api_authority(request)
    if refused is not None:
        return refused
    invite_ref = request.query_params.get("invite_ref") or ""
    if not re.fullmatch(r"[0-9a-f]{64}", invite_ref):
        return JSONResponse({"error": "invite_ref is required"}, status_code=400)
    if put:
        try:
            full = (await request.json())["full"]
        except Exception:
            full = None
        if not isinstance(full, bool):
            return JSONResponse({"error": "full must be true or false"}, status_code=400)
        await asyncio.to_thread(organization_trust.choose, invite_ref, full)
    return JSONResponse({"full": await asyncio.to_thread(organization_trust.chosen, invite_ref)})


async def post_join_outcome(request: Request) -> JSONResponse:
    """Install an organization this node was just ADMITTED to (punch list 34).

    The browser join flow ends with the inviting organization's ledger saying
    ``admitted``; until this route nothing on the joiner's machine knew the
    organization existed. The page fetches the organization's bootstrap
    material over the same authenticated org:join channel it joined through
    and hands it here: every ledger event as canonical wire, the founder's
    registry binding, and the organization's presentation. This route trusts
    none of it on arrival. The events are re-folded from genesis in an
    isolated store; the genesis must name the org uuid the invitation named
    and the root key the binding names; and the fold must admit
    ``persona_pub``. Only then is the org DB created with the SAME stable id
    as the founder's, the ledger promoted into place, the binding stored so
    this node knows the org's registry, and the persona recorded exactly as
    the headless join records it. No key material passes through here: the
    joiner's KEM custody and its sync credential are separate ceremonies.
    """
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard installs no organizations"},
                            status_code=502)
    # Installing an organization is the human operator's act, from the join
    # page: no session bearer, personal or org-bound, may do it (N9).
    from tools.dashboard.attention_routes import operator_mutation_guard

    refused = operator_mutation_guard(request)
    if refused is not None:
        return refused
    # Joined inside the set-up: recorded here, as founding does.
    from tools.dashboard import onboarding_state
    from tools.dashboard.server import _welcome_gate_open
    setup_was_open = await asyncio.to_thread(_welcome_gate_open)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"}, status_code=400)

    def _text(key, limit=200):
        value = body.get(key)
        return value.strip()[:limit] if isinstance(value, str) else ""

    org_uuid = _text("org_uuid", 36)
    genesis_id = _text("genesis_id", 64)
    invite_ref = _text("invite_ref", 64)
    persona_pub = _text("persona_pub", 64)
    org_name = _text("org_name", 120)
    wires = body.get("events")
    binding_in = body.get("binding")
    if not re.fullmatch(r"[0-9a-f-]{32,36}", org_uuid) \
            or not re.fullmatch(r"[0-9a-f]{64}", genesis_id) \
            or not re.fullmatch(r"[0-9a-f]{64}", invite_ref) \
            or not re.fullmatch(r"[0-9a-f]{64}", persona_pub) \
            or not org_name \
            or not isinstance(wires, list) or not wires \
            or any(not isinstance(w, str) or not w for w in wires) \
            or not isinstance(binding_in, dict):
        return JSONResponse({"ok": False, "error": (
            "org_uuid, genesis_id, invite_ref, persona_pub, org_name, events "
            "and binding are required"
        )}, status_code=400)

    from tools.dashboard.org_storage_delegate import _is_founder
    from tools.graph import org_ops
    from tools.network.ledger import LedgerError
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path

    # Verify the material before touching disk: fold from genesis in isolation.
    # The ledger work runs in a worker thread, off the event loop (auto-kd6tl).
    def _verify_material():
        from tools.network.ledger.install import verify_bootstrap

        verified = verify_bootstrap(wires, org_uuid=org_uuid, genesis_id=genesis_id,
                                    persona_pub=persona_pub, binding=binding_in)
        return verified.events, verified.stable_id, verified.registry_url

    try:
        events, stable_id, registry_url = await asyncio.to_thread(_verify_material)
    except _BindingRootDisagrees as exc:
        return JSONResponse({"ok": False, "refusal": BINDING_ROOT_DISAGREES,
                             "error": f"organization material rejected: {exc}"},
                            status_code=409)
    except (LedgerError, ValueError, TypeError, KeyError, IndexError) as exc:
        return JSONResponse({"ok": False, "error": f"organization material rejected: {exc}"},
                            status_code=400)

    # Install: the org DB under the founder's stable id, the ledger, the
    # binding, the persona. Idempotent on a repeat with the same org.
    # Runs in a worker thread: the durable append waits on the org DB write
    # lock and must not stall the event loop (auto-kd6tl).
    def _install():
        from agents import organization_trust
        # First of all, before anything of it lies here: how far it is trusted.
        organization_trust.joined(genesis_id, invite_ref)
        slug = org_ops.local_slug_for_org(org_name, stable_id, own=body.get("org_slug"))
        identity = {"name": org_name}
        for key, limit in (("byline", 300), ("description", 300), ("color", 16)):
            value = body.get("org_" + key)
            if isinstance(value, str) and value.strip():
                identity[key] = value.strip()[:limit]
        if org_ops.get_org(slug) is None:
            org_ops.create_org(slug, type_="shared", identity_payload=identity,
                               org_id=stable_id)
        store_path = org_ledger_db_path(slug)
        with LedgerStore(store_path) as durable:
            known = {event.event_id for event in durable.events()}
            if known and events[0].event_id not in known:
                return None, JSONResponse({"ok": False, "error": (
                    "a different ledger already lives under this organization"
                )}, status_code=409)
            durable.append_bundle([e for e in events if e.event_id not in known])
            durable.refresh_projections(now=max(e.hlc.ts for e in events))
        if _is_founder(slug, persona_pub):
            organization_trust.joined_their_own(genesis_id)     # on a new computer
        binding = {
            key: binding_in[key] for key in (
                "org_uuid", "root_pub", "registry_url", "recovery_policy",
                "binding_generation", "binding_expires_at", "last_renewed_at",
            ) if key in binding_in
        }
        if _first_member(NETWORK_BINDING_SET_ID, slug) is None:
            binding_key = urllib.parse.urlsplit(registry_url).netloc or registry_url
            settings_ops.upsert_by_key(
                NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, binding_key,
                binding, org=slug,
            )
        org_ops._record_persona_setting(
            slug, genesis_id, persona_pub, source="join", invite_ref=invite_ref,
        )
        # This person's own directory row is written when their storage
        # delegate is accepted at sign-on (org_storage_delegate.accept): the
        # install holds no signer for the organization yet.
        from tools.dashboard import org_install_seed
        # Everything the sponsor served (directory rows, reachability
        # rows) is other members' facts. It is kept in the MACHINE store as
        # an install seed, read only where no replicated row exists yet:
        # written into the org sets it would replicate back to every member
        # as this member's own writes (finding 2026-09-13).
        org_install_seed.install(
            slug, genesis_id,
            member_profiles=body.get("member_profiles"),
            reachability_rows=body.get("reachability_rows"),
            skip_persona=persona_pub,
        )
        return slug, None

    warnings = []

    def _come_in():
        # One the person had left counts as left until the fleet's list has it
        # again, and what was left is cleared away: not while it comes in.
        with org_ops.COMING_IN:
            slug, conflict = _install()
            if conflict is None:
                # Every machine of the operator's fleet learns its organizations
                # from the fleet org roster; joining is the moment this one comes
                # to belong, as founding is for a founder (auto-5pafd). After a
                # Forget, publish_org re-enrols it citing the kick, so the rejoin
                # is fleet-wide too.
                try:
                    from tools.network import fleet_org_roster

                    fleet_org_roster.publish_org(slug, stable_id)
                except Exception as exc:
                    warnings.append(f"joined, but not added to the fleet org roster: {exc}")
        return slug, conflict

    try:
        slug, conflict = await asyncio.to_thread(_come_in)
    except (LedgerError, OSError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": f"installing the organization failed: {exc}"},
                            status_code=500)
    except Exception as exc:  # a store fault must not masquerade as success
        return JSONResponse({"ok": False, "error": f"installing the organization failed: {exc}"},
                            status_code=500)
    if conflict is not None:
        return conflict
    # create_org writes the organization's identity row directly, so nothing
    # told the process-wide list of names: any page read before the join had
    # filled it, and the organization showed its slug until a restart. The
    # founding route does the same (api_orgs_create).
    from agents import workspace_settings
    workspace_settings.invalidate_caches()
    # Adopt the checkpoint the sponsor served with the bundle, by folding the
    # just-installed ledger at its head (OrgAdmission.tla rule bundle_adopt),
    # bounded by the registry's seq. The registry's record is not what this
    # joiner proves under: it can predate this admission, and adopting only
    # it left every earlier joiner unable to prove membership (calibration
    # TransitionDowngradeNoJoinAdopt).
    adoption = await asyncio.to_thread(_adopt_bundle_checkpoint, slug, body.get("checkpoint"))
    await asyncio.to_thread(onboarding_state.note_org_made, setup_was_open)
    return JSONResponse({"ok": True, "org": slug, "org_id": stable_id,
                         "org_uuid": org_uuid, "genesis_id": genesis_id,
                         "events": len(events), "checkpoint": adoption,
                         **({"warnings": warnings} if warnings else {})})


async def post_ledger_claim(request: Request) -> JSONResponse:
    """Thin HTTP adapter for transport-neutral claim submit/finalize."""
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"error": "body must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    wire = body.get("event")
    if not isinstance(wire, str):
        return JSONResponse(
            {"error": "body must carry an event canonical wire string"},
            status_code=400,
        )
    from tools.dashboard import claim_service
    try:
        return _claim_http_response(
            await asyncio.to_thread(claim_service.submit, requested_org, wire)
        )
    except Exception as exc:
        return _claim_http_fault(exc)


def _approver_guard(request: Request):
    """Before an approval goes to the person's other computer that holds the
    request: the signed-in person, from this dashboard's own page."""
    from tools.dashboard import attention_routes

    return attention_routes.operator_mutation_guard(request)


@remote_api.remote("fleet", forward_guard=_approver_guard)
async def post_ledger_admission(request: Request) -> JSONResponse:
    """The approver's admission event (OrgAdmission.tla admission event):
    ``{org, event}`` where event is the approver-signed member.admission
    wire carrying the invitee's staged claim and the approvals."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse({"error": "body must carry the local org slug"}, status_code=400)
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    wire = body.get("event")
    if not isinstance(wire, str):
        return JSONResponse({"error": "body must carry an event canonical wire string"},
                            status_code=400)
    from tools.dashboard import claim_service
    try:
        return _claim_http_response(await asyncio.to_thread(claim_service.admit, requested_org, wire))
    except Exception as exc:
        return _claim_http_fault(exc)


async def get_ledger_claim_context(request: Request) -> JSONResponse:
    """Thin HTTP adapter for public invite/authority minting context."""
    if _mock_mode():
        return JSONResponse(
            {"error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    requested_org = request.query_params.get("org")
    invite_ref = request.query_params.get("invite_ref")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"error": "query must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    from tools.dashboard import claim_service
    try:
        return _claim_http_response(
            await asyncio.to_thread(claim_service.context, requested_org, invite_ref)
        )
    except Exception as exc:
        return _claim_http_fault(exc)


async def get_ledger_claim(request: Request) -> JSONResponse:
    """Thin HTTP adapter for pending/admitted/absent claim status."""
    if _mock_mode():
        return JSONResponse(
            {"error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    claim_key = request.path_params["claim_key"]
    requested_org = request.query_params.get("org")
    invite_ref = request.query_params.get("invite_ref")
    persona_pub = request.query_params.get("persona_pub")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"error": "query must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    if not _claim_key_matches(claim_key, invite_ref, persona_pub):
        return JSONResponse(
            {"status": "rejected", "reason": "claim-key-mismatch"},
            status_code=400,
        )
    from tools.dashboard import claim_service
    try:
        return _claim_http_response(
            await asyncio.to_thread(
                claim_service.status, requested_org, invite_ref, persona_pub
            )
        )
    except Exception as exc:
        return _claim_http_fault(exc)


@remote_api.remote("fleet", forward_guard=_approver_guard)
async def post_ledger_claim_approval(request: Request) -> JSONResponse:
    """Thin HTTP adapter for signature-verified countersignature merge."""
    if _mock_mode():
        return JSONResponse(
            {"error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    claim_key = request.path_params["claim_key"]
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "body must be a JSON object"}, status_code=400)
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"error": "body must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    invite_ref = body.get("invite_ref")
    persona_pub = body.get("persona_pub")
    if not _claim_key_matches(claim_key, invite_ref, persona_pub):
        return JSONResponse(
            {"status": "rejected", "reason": "claim-key-mismatch"},
            status_code=400,
        )
    entry = body.get("approval")
    if not isinstance(entry, dict):
        return JSONResponse(
            {"error": "body must carry one approval object"},
            status_code=400,
        )
    from tools.dashboard import claim_service
    try:
        return _claim_http_response(
            await asyncio.to_thread(
                claim_service.countersign,
                requested_org,
                invite_ref,
                persona_pub,
                entry,
            )
        )
    except Exception as exc:
        return _claim_http_fault(exc)


async def post_invite_email(request: Request) -> JSONResponse:
    """Send one already-minted secret org:join link through host SMTP."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"ok": False, "error": "body must be JSON"},
            status_code=400,
        )
    if not isinstance(body, dict):
        return JSONResponse(
            {"ok": False, "error": "body must be a JSON object"},
            status_code=400,
        )

    requested_org = body.get("org")
    if requested_org is not None and (
        not isinstance(requested_org, str) or not requested_org
    ):
        return JSONResponse(
            {"ok": False, "error": "org must be a non-empty slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused

    to_addr = body.get("to")
    join_link = body.get("join_link")
    expiry = body.get("expiry")
    from tools.dashboard.invite_email import (
        InviteEmailError,
        send_invite_email,
        validate_delivery,
    )

    try:
        validate_delivery(to_addr, join_link, expiry)
    except InviteEmailError as exc:
        return JSONResponse(
            {"ok": False, "error": str(exc)},
            status_code=400,
        )

    # org-scope: request — an invite belongs to the org whose join link it
    # carries; the SMTP install is resolved from that org. No ambient
    # fallback exists, so an unnamed org is refused by name.
    org = requested_org
    if not org:
        return JSONResponse(
            {"ok": False, "error": (
                "name the org this invite is for (body 'org') — its SMTP "
                "install is what sends the mail"
            )},
            status_code=400,
        )
    try:
        receipt = await asyncio.to_thread(
            send_invite_email,
            to_addr,
            join_link,
            expiry,
            org,
        )
    except InviteEmailError as exc:
        return JSONResponse(
            {"ok": False, "error": str(exc)},
            status_code=502,
        )
    return JSONResponse({"ok": True, **receipt})


async def post_ledger_delegate(request: Request) -> JSONResponse:
    """Append one client-signed storage delegate event (auto-pw9bs.2).

    The unattended agent delegate is minted in the BROWSER, where the persona
    key lives — this process may hold the delegate's signing key (crib §12) but
    never the persona's, so it cannot mint one itself. The browser signs the
    delegation event and posts it here to be made durable.

    Durability is the whole point. A delegate that exists only in the minting
    process resolves against that process's fold and nowhere else, so the first
    thing to re-open the ledger — a key holder, a sealer — cannot resolve the
    author to a member and every write fails with an authority error that names
    the wrong cause.

    This route contributes no signatures and inspects no secret. It verifies
    the event is a delegate, is self-consistent, and cites the current heads,
    then appends it.
    """
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"},
                            status_code=400)
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse({"ok": False, "error": "body must carry the local org slug"},
                            status_code=400)
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    wire = body.get("event")
    if not isinstance(wire, str):
        return JSONResponse({"ok": False, "error": (
            "body must carry the delegate event as a canonical wire string"
        )}, status_code=400)

    from tools.network.ledger import Event, LedgerError, LedgerStore, org_ledger_db_path

    try:
        event = Event.from_json(wire)
        if event.type != "delegate":
            raise ValueError(f"event type must be delegate, got {event.type!r}")
        event.verify_sig()
    except (LedgerError, ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": f"delegate rejected: {exc}"},
                            status_code=400)

    store_path = org_ledger_db_path(requested_org)
    if not store_path.exists():
        return JSONResponse({"ok": False, "error": (
            "this store has no founded ledger — a delegate is authorized by "
            "membership, and there is no roster to resolve against"
        )}, status_code=404)
    # Ledger open/fold/append runs in a worker thread: an append waits on
    # the org DB write lock and must not stall the event loop (auto-kd6tl).
    def _append_delegate():
        with LedgerStore(store_path) as store:
            current = store.heads()
            if tuple(event.parents) != tuple(current):
                # Refuse rather than append at a stale frontier: the fold that
                # authorizes this delegate would not be the one it cited.
                return JSONResponse({"ok": False, "error": (
                    "authority ledger advanced; re-mint the delegate at the "
                    "current heads and retry"
                )}, status_code=409)
            event_id = store.append(event)
        return event_id

    try:
        outcome = await asyncio.to_thread(_append_delegate)
    except LedgerError as exc:
        return JSONResponse({"ok": False, "error": f"delegate refused: {exc}"},
                            status_code=400)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": (
            f"could not append the delegate: {exc}"
        )}, status_code=500)
    if isinstance(outcome, JSONResponse):
        return outcome
    event_id = outcome
    return JSONResponse({"ok": True, "event_id": event_id})


async def post_ledger_invite(request: Request) -> JSONResponse:
    """Authorize and append one client-signed routine invitation."""
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"ok": False, "error": "body must be JSON"},
            status_code=400,
        )
    if not isinstance(body, dict):
        return JSONResponse(
            {"ok": False, "error": "body must be a JSON object"},
            status_code=400,
        )
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"ok": False, "error": "body must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    wire = body.get("event")
    if not isinstance(wire, str):
        return JSONResponse(
            {
                "ok": False,
                "error": "body must carry an event canonical wire string",
            },
            status_code=400,
        )

    from tools.dashboard.org_authority import authorize
    from tools.network.ledger import (
        Event,
        LedgerError,
        LedgerStore,
        org_ledger_db_path,
        scope_invite,
    )

    try:
        event = Event.from_json(wire)
        if event.type != "invite":
            raise ValueError("event type must be invite")
        if event.payload["sponsor"] != event.author_key:
            raise ValueError("invite sponsor must equal its author")
        event.verify_sig()
    except (LedgerError, ValueError, TypeError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"invitation rejected: {exc}"},
            status_code=400,
        )

    store_path = org_ledger_db_path(requested_org)
    if not store_path.exists():
        return JSONResponse(
            {"ok": False, "error": "organization ledger is not founded"},
            status_code=404,
        )
    # Ledger open/fold/append runs in a worker thread: an append waits on
    # the org DB write lock and must not stall the event loop (auto-kd6tl).
    def _append_invite():
        with LedgerStore(store_path) as store:
            current_heads = store.heads()
            if event.parents != current_heads:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "authority ledger advanced; refresh and retry",
                    },
                    status_code=409,
                )
            state = store.fold(heads=current_heads)
            if event.payload["granted_role"] not in state.role_defs:
                return JSONResponse(
                    {"ok": False, "error": "invitation role is not defined"},
                    status_code=400,
                )
            try:
                permitted = authorize(
                    requested_org,
                    event.author_key,
                    scope_invite(event.payload["granted_role"]),
                    at_head=current_heads,
                )
            except Exception:
                permitted = False
            if not permitted:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "sponsor lacks authority to issue this invitation",
                    },
                    status_code=403,
                )
            invite_id = store.append(event)
            store.refresh_projections()
        return invite_id

    try:
        outcome = await asyncio.to_thread(_append_invite)
    except (LedgerError, OSError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"could not append invitation: {exc}"},
            status_code=400,
        )
    if isinstance(outcome, JSONResponse):
        return outcome
    invite_id = outcome
    return JSONResponse({"ok": True, "invite_id": invite_id})


def _rewrite_private_groups(org: str) -> None:
    """After an organization revoke: rewrite, on a worker thread, every
    private group of this dashboard's view with a row under an epoch whose
    recipients include someone no longer in it (graph://cf0d6b23-7ee)."""
    from tools.dashboard.unlock_routes import _agent_delegate
    from tools.dashboard.vault_routes import _rewrite_in_background
    from tools.graph import settings_ops

    view = settings_ops.private_view(org)
    author = _agent_delegate(org) if view is not None else None
    if view is not None and author is not None:
        _rewrite_in_background(view, None, author)


def _missing_for_host(store_path, event, host_heads: list) -> list:
    """The revoke's ancestry the host, at *host_heads*, does not hold: the
    ledger sync's own answer to what a peer at those heads lacks
    (ledger.sync.SyncPeer.missing_for; heads this ledger does not know add
    nothing), kept to the revoke's ancestry (a delivery is that removal)."""
    from tools.network.ledger import LedgerStore
    from tools.network.ledger.sync import SyncPeer

    with LedgerStore(store_path) as store:
        ancestry = store.ledger.ancestry(event.parents)
        return [e.to_json().decode("utf-8") for e in SyncPeer(store).missing_for(host_heads)
                if e.event_id in ancestry]


async def _deliver_removal(org: str, target: tuple, store_path, event) -> dict:
    """Deliver the revoke of a host's own claim to that host (auto-lndht): it
    is asked for its ledger heads (GET /api/host/ledger), then sent, in one
    request, exactly the revoke's ancestry it lacks and the revoke (POST).
    The host keeps only valid events and closes the organization out when
    its merged ledger shows the removal. A delivery over the api op's body
    bound (remote_api.MAX_BODY_BYTES) is not sent. The report, ``{delivered,
    removed?, error?}``, goes back in the revoke route's answer, for the
    operator; an undelivered removal is not recorded, except when the host
    answers its heads read that it no longer serves the organization
    (``already_closed_out``: an earlier delivery closed it out)."""
    import json

    from tools.dashboard import remote_api

    pub = target[1]["machine_pub"][:12]
    try:
        status, data, record = await remote_api.call_json(
            target, "GET", "/api/host/ledger")
        if status == 404 and isinstance(data, dict) and data.get("refusal") == "unknown-organization":
            # The host no longer serves the organization: an earlier delivery
            # closed it out (a Remove run again after its append failed).
            logger.info("ledger revoke: host %s… had already closed %s out", pub, org)
            return {"delivered": False, "already_closed_out": True,
                    "text": "the host had already closed the organization out"}
        if status != 200:
            raise ConnectionError(f"its heads: {status or record.get('refusal')} "
                                  f"{(data or {}).get('error') if isinstance(data, dict) else ''}")
        missing = await asyncio.to_thread(_missing_for_host, store_path, event, data["heads"])
        body = {"events": missing + [event.to_json().decode("utf-8")]}
        size = len(json.dumps(body))
        if size > remote_api.MAX_BODY_BYTES:
            raise ValueError(f"the host lacks {len(missing)} event(s) of the removal's ancestry "
                             f"({size} bytes), over the {remote_api.MAX_BODY_BYTES}-byte bound "
                             "of one delivery")
        status, data, record = await remote_api.call_json(
            target, "POST", "/api/host/ledger", body)
        if status != 200:
            raise ConnectionError(f"{status or record.get('refusal')} "
                                  f"{(data or {}).get('error') if isinstance(data, dict) else ''}")
    except Exception as exc:
        logger.warning("ledger revoke: delivering the removal to host %s… of %s failed: %s",
                       pub, org, exc)
        return {"delivered": False, "error": str(exc).strip()}
    logger.info("ledger revoke: host %s… of %s took its removal: %s", pub, org, data)
    return {"delivered": True, "removed": bool(data.get("removed"))}


async def post_ledger_revoke(request: Request) -> JSONResponse:
    """Append one client-signed revoke that deactivates an invitation or
    removes a member.

    The browser mints and signs the revoke (Membership screen, auto-j1833;
    member removal, auto-r2lpw.18); this route verifies the signature, gates
    on current heads, TRIAL-FOLDS the event so an unauthorized revoke is
    refused rather than appended as an invalid row, and restricts targets to
    invite and member claim/admission events — delegations and keys are
    revoked through their own surfaces.
    """
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"ok": False, "error": "body must be JSON"},
            status_code=400,
        )
    if not isinstance(body, dict):
        return JSONResponse(
            {"ok": False, "error": "body must be a JSON object"},
            status_code=400,
        )
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"ok": False, "error": "body must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    wire = body.get("event")
    if not isinstance(wire, str):
        return JSONResponse(
            {
                "ok": False,
                "error": "body must carry an event canonical wire string",
            },
            status_code=400,
        )

    from tools.network.ledger import (
        Event,
        Ledger,
        LedgerError,
        LedgerStore,
        org_ledger_db_path,
    )
    from tools.network.ledger.fold import fold

    try:
        event = Event.from_json(wire)
        if event.type != "revoke":
            raise ValueError("event type must be revoke")
        if "target_event" not in event.payload:
            raise ValueError("this route revokes by target_event")
        event.verify_sig()
    except (LedgerError, ValueError, TypeError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"revocation rejected: {exc}"},
            status_code=400,
        )

    store_path = org_ledger_db_path(requested_org)
    if not store_path.exists():
        return JSONResponse(
            {"ok": False, "error": "organization ledger is not founded"},
            status_code=404,
        )
    # Ledger open/fold/append runs in a worker thread: an append waits on
    # the org DB write lock and must not stall the event loop (auto-kd6tl).
    def _check_revoke():
        """The revoke checked against the current heads, its target and a
        trial fold: ``(refusal, host)``. *host*, when the target is an
        organization host's own claim, is that host's call target, read from
        the fold that still lists it (auto-lndht)."""
        with LedgerStore(store_path) as store:
            current_heads = store.heads()
            if event.parents != current_heads:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "authority ledger advanced; refresh and retry",
                    },
                    status_code=409,
                ), None
            try:
                target = store.get(event.payload["target_event"])
            except Exception:
                target = None
            if target is None or target.type not in (
                "invite", "member.claim", "member.admission",
            ):
                return JSONResponse(
                    {"ok": False, "error": "target is not an invitation or a member"},
                    status_code=400,
                ), None
            # Trial-fold before appending: an unauthorized revoke must be a
            # refusal, never an invalid row in every replica forever.
            scratch = Ledger()
            scratch.ingest(store.ledger.events())
            scratch.add(event)
            verdict = fold(scratch)
            if not verdict.valid.get(event.event_id, False):
                return JSONResponse(
                    {
                        "ok": False,
                        "error": (
                            "revocation refused: "
                            + verdict.reasons.get(event.event_id, "invalid")
                        ),
                    },
                    status_code=403,
                ), None
        from tools.dashboard import fleet_machines, remote_api
        host = next((h for h in fleet_machines.org_hosts([requested_org])
                     if h["claim_id"] == event.payload["target_event"]), None)
        if host is None:
            return None, None
        call = {k: host[k] for k in ("org", "persona_pub", "machine_pub")}
        return None, (remote_api.ORG, call)

    def _append_revoke():
        with LedgerStore(store_path) as store:
            # The heads may have moved while the host was told: the browser
            # re-signs on the new heads and posts again (signAndPostRevoke's
            # retry on 409), and a repeated delivery is a no-op on the host.
            if event.parents != store.heads():
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "authority ledger advanced; refresh and retry",
                    },
                    status_code=409,
                )
            revoke_id = store.append(event)
            store.refresh_projections()
        # A withdrawn invitation takes its waiting request out of Central.
        from tools.dashboard import org_join_central
        org_join_central.settle(requested_org)
        return revoke_id

    try:
        refused, delivery = await asyncio.to_thread(_check_revoke)
    except (LedgerError, OSError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"could not append revocation: {exc}"},
            status_code=400,
        )
    if refused is not None:
        return refused
    delivery = (await _deliver_removal(requested_org, delivery, store_path, event)
                if delivery is not None else None)
    if delivery is not None and not delivery["delivered"] and not delivery.get("already_closed_out"):
        # The host must take its removal before the organization records it
        # (auto-lndht): an undelivered removal is not appended.
        return JSONResponse(
            {"ok": False, "host_delivery": delivery,
             "error": "the host was not told of its removal (" + delivery["error"]
                      + "): the removal was not recorded"},
            status_code=502)
    try:
        outcome = await asyncio.to_thread(_append_revoke)
    except (LedgerError, OSError) as exc:
        outcome = JSONResponse(
            {"ok": False, "error": f"could not append revocation: {exc}"},
            status_code=400,
        )
    if isinstance(outcome, JSONResponse):
        if delivery is None:
            return outcome
        refusal = json.loads(outcome.body)
        # Whether the host was told goes back in every answer (auto-lndht).
        refusal["host_delivery"] = delivery
        if delivery.get("removed"):
            # The host closed the organization out, but this dashboard did
            # not record the removal: say so plainly.
            refusal["error"] = (
                "the host received its removal and closed the organization out, but the "
                "organization did not record the removal (" + str(refusal.get("error"))
                + "): run Remove again")
        elif delivery.get("delivered"):
            refusal["error"] = (
                "the host took the delivery but did not close the organization out, and the "
                "organization did not record the removal (" + str(refusal.get("error"))
                + "): run Remove again")
        return JSONResponse(refusal, status_code=outcome.status_code)
    revoke_id = outcome
    # Removing someone from the organization rewrites every private group
    # they were in (operator 2026-11-05, OQ3 = (b)): a deletion signed with
    # their old lock is valid from any source.
    _rewrite_private_groups(requested_org)
    from tools.dashboard import membership_checkpoint as cp
    checkpoint = await asyncio.to_thread(cp.publish_after_membership_change, requested_org)
    body = {"ok": True, "revoke_id": revoke_id, "checkpoint": checkpoint}
    if delivery is not None:
        # Whether the host was told (auto-lndht), for the operator.
        body["host_delivery"] = delivery
    return JSONResponse(body)



# -- role events: define / grant / revoke ----------------------------------
#
# Three client-signed append routes for the ledger's role vocabulary
# (roles design of record graph://d1b3db8f-879, bead auto-7l0ku). They share
# one core with the invite and revoke routes: the browser signs, this process
# verifies the signature, gates on the current heads, TRIAL-FOLDS the event so
# an unauthorized or malformed change is a refusal that names the fold's
# reason rather than an invalid row replicated forever, then appends. The
# route contributes no signatures and inspects no secret. Who may define a
# role is the fold's rule alone: the org root passes; anyone else needs held
# ``role:define`` and a delegable closure covering the set, and role-held
# scopes are never delegable, so in practice a define is root-signed.

_ROLE_EVENT_KINDS = ("role.define", "role.grant", "role.revoke")


def _names_private_group(org: str, event) -> bool:
    """Whether *event* is an add or remove of a group chartered private in
    this member's view: its log lives in the envelope pool, and the ledger
    must never carry it (graph://912cc9da-fb3 §2a). The ledger store itself
    refuses a private charter."""
    from tools.network.storagekit.errors import StorageError
    from tools.network.storagekit.groups import EVENT_TYPE_FOR_OP, record_from_ledger_payload
    from tools.graph import settings_ops
    from tools.vault.private_domain import is_private_group

    if event.type not in EVENT_TYPE_FOR_OP.values():
        return False
    view = settings_ops.private_view(org)
    if view is None:
        return False
    try:
        charter_id = record_from_ledger_payload(event.payload).charter_id
    except StorageError:
        return False
    return is_private_group(view.seams()[0], charter_id)


def append_client_signed_event(org: str, event, *, label: str, check=None):
    """Append one browser-signed, signature-verified ledger ``event`` to
    ``org``'s ledger: gate on the current heads, run ``check(state, event)``
    (a refusal or ``None``), TRIAL-FOLD so an unauthorized event is a refusal
    naming the fold's reason, then append. Returns the event id or a
    ``JSONResponse`` refusal. Blocking: call it from a worker thread."""
    from tools.network.ledger import Ledger, LedgerStore, org_ledger_db_path
    from tools.network.ledger.fold import fold

    if _names_private_group(org, event):
        return JSONResponse(
            {"ok": False, "error": "a private group's events never enter the "
                                   "organization ledger"},
            status_code=400,
        )
    store_path = org_ledger_db_path(org)
    if not store_path.exists():
        return JSONResponse(
            {"ok": False, "error": "organization ledger is not founded"},
            status_code=404,
        )
    with LedgerStore(store_path) as store:
        current_heads = store.heads()
        if event.parents != current_heads:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "authority ledger advanced; refresh and retry",
                },
                status_code=409,
            )
        if check is not None:
            refused = check(store.fold(heads=current_heads), event)
            if refused is not None:
                return refused
        scratch = Ledger()
        scratch.ingest(store.ledger.events())
        scratch.add(event)
        verdict = fold(scratch)
        if not verdict.valid.get(event.event_id, False):
            reason = verdict.reasons.get(event.event_id, "invalid")
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"{label} refused: {reason}",
                    "reason": reason,
                },
                status_code=403,
            )
        event_id = store.append(event)
        store.refresh_projections()
    return event_id


async def _append_role_event(request: Request, kind: str) -> JSONResponse:
    if kind not in _ROLE_EVENT_KINDS:  # pragma: no cover - programming error
        raise ValueError(kind)
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"ok": False, "error": "body must be JSON"}, status_code=400,
        )
    if not isinstance(body, dict):
        return JSONResponse(
            {"ok": False, "error": "body must be a JSON object"}, status_code=400,
        )
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"ok": False, "error": "body must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    wire = body.get("event")
    if not isinstance(wire, str):
        return JSONResponse(
            {"ok": False, "error": "body must carry an event canonical wire string"},
            status_code=400,
        )

    from tools.network.ledger import Event, LedgerError

    noun = kind.split(".", 1)[1]
    try:
        event = Event.from_json(wire)
        if event.type != kind:
            raise ValueError(f"event type must be {kind}, got {event.type!r}")
        event.verify_sig()
    except (LedgerError, ValueError, TypeError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"role {noun} rejected: {exc}"},
            status_code=400,
        )

    def _role_check(state, event):
        if kind == "role.define":
            # Versions are contiguous per name: the fold resolves a name
            # to its highest version, so a gap or a replay would either
            # silently lose to the current definition or shadow one the
            # author never saw. The browser computes max+1 from the same
            # projection; this re-check keeps a stale client honest.
            current = state.role_defs.get(event.payload["name"])
            expected = (current.version + 1) if current is not None else 1
            if event.payload["version"] != expected:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": (
                            f"role definition version must be {expected}"
                            f" for {event.payload['name']!r}"
                        ),
                        "expected_version": expected,
                    },
                    status_code=400,
                )
        elif event.payload["role"] not in state.role_defs:
            return JSONResponse(
                {"ok": False, "error": "role is not defined"},
                status_code=400,
            )
        return None

    def _append_role():
        return append_client_signed_event(
            requested_org, event, label=f"role {noun}", check=_role_check)

    try:
        outcome = await asyncio.to_thread(_append_role)
    except (LedgerError, OSError) as exc:
        return JSONResponse(
            {"ok": False, "error": f"could not append role {noun}: {exc}"},
            status_code=400,
        )
    if isinstance(outcome, JSONResponse):
        return outcome
    event_id = outcome
    # A role change can change the checkpointer set (P2 triggers on either
    # root differing from the newest retained record).
    from tools.dashboard import membership_checkpoint as cp
    checkpoint = await asyncio.to_thread(cp.publish_after_membership_change, requested_org)
    return JSONResponse({"ok": True, "event_id": event_id, "checkpoint": checkpoint})


async def post_ledger_invite_bearer(request: Request) -> JSONResponse:
    """Retain an invitation's bearer on its grant row, after proving it.

    Decision of record graph://e75ebdde-6df. The bearer is what lets its
    holder ASK to join; admission still needs a countersignature, so the
    organization keeps it rather than showing it once and losing it. It does
    NOT ride the ``link_publish`` approval request — that would persist a
    secret in the approval record too — so the minting browser posts it here
    once the link exists.

    This route stores nothing it has not verified: it hashes the submitted
    token and refuses unless the digest equals the ``token_hash`` on the
    named invite event in the org's own ledger. A wrong or malicious bearer
    cannot be written, and a caller learns nothing from a refusal it did not
    already know.
    """
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"},
                            status_code=400)
    requested_org = body.get("org")
    if not isinstance(requested_org, str) or not requested_org:
        return JSONResponse(
            {"ok": False, "error": "body must carry the local org slug"},
            status_code=400,
        )
    _org, refused = resolve_scoped_org(requested_org, request=request)
    if refused is not None:
        return refused
    invite_ref = body.get("invite_ref")
    token = body.get("token")
    if not isinstance(invite_ref, str) or not re.fullmatch(r"[0-9a-f]{64}", invite_ref):
        return JSONResponse({"ok": False, "error": "invite_ref must be 64 lowercase hex"},
                            status_code=400)
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        return JSONResponse({"ok": False, "error": "token must be 64 lowercase hex"},
                            status_code=400)

    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import (
        NETWORK_LINK_GRANT_REVISION,
        NETWORK_LINK_GRANT_SET_ID,
    )
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    store_path = org_ledger_db_path(requested_org)
    if not store_path.exists():
        return JSONResponse({"ok": False, "error": "organization ledger is not founded"},
                            status_code=404)
    # Ledger open/fold/append runs in a worker thread: an append waits on
    # the org DB write lock and must not stall the event loop (auto-kd6tl).
    def _verify_bearer():
        with LedgerStore(store_path) as store:
            try:
                invite = store.get(invite_ref)
            except Exception:
                invite = None
            if invite is None or invite.type != "invite":
                return JSONResponse({"ok": False, "error": "no such invitation"},
                                    status_code=404)
            token_hash = invite.payload.get("token_hash")
            if not isinstance(token_hash, str) or not token_hash:
                return JSONResponse(
                    {"ok": False, "error": "that invitation is key-bound and has no bearer"},
                    status_code=400,
                )
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(digest, token_hash):
                return JSONResponse(
                    {"ok": False, "error": "that token is not this invitation's bearer"},
                    status_code=403,
                )
        return None

    try:
        outcome = await asyncio.to_thread(_verify_bearer)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"could not read the invitation: {exc}"},
                            status_code=400)
    if isinstance(outcome, JSONResponse):
        return outcome

    try:
        members = settings_ops.read_owned_set(
            NETWORK_LINK_GRANT_SET_ID, org=requested_org,
            target_revision=NETWORK_LINK_GRANT_REVISION,
        ).members
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"could not read the grant cache: {exc}"},
                            status_code=400)
    # The publisher keys a grant row by its grant_id (legacy rows: by the
    # registry token). Retaining the bearer under any other key wrote a
    # second row for the same link, and the Membership screen then showed
    # whichever row it met last — often the one without the bearer.
    from tools.dashboard.link_approvals import is_published_grant

    grant = grant_key = None
    for member in members:
        payload = member.payload or {}
        # Only a published row: one the publisher wrote before create-link
        # (or a failed publish left) has no token or url yet.
        if (payload.get("target_type") == "org:join"
                and payload.get("invite_ref") == invite_ref
                and is_published_grant(payload)):
            key = payload.get("grant_id") or payload.get("token")
            if grant is None or member.key == key:
                grant, grant_key = payload, key
            if member.key == key:
                break
    if grant is None:
        return JSONResponse(
            {"ok": False, "error": "that invitation has no published link"},
            status_code=404,
        )
    if grant.get("bearer") == token:
        return JSONResponse({"ok": True, "token": grant["token"], "stored": False})
    try:
        settings_ops.upsert_by_key(
            NETWORK_LINK_GRANT_SET_ID, NETWORK_LINK_GRANT_REVISION,
            grant_key, {**grant, "bearer": token}, org=requested_org,
        )
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"could not retain the bearer: {exc}"},
                            status_code=400)
    return JSONResponse({"ok": True, "token": grant["token"], "stored": True})


async def post_ledger_role_define(request: Request) -> JSONResponse:
    """Append one client-signed ``role.define`` (a new role, or a new version
    of an existing one). The fold decides authority; this route additionally
    requires the version to be exactly one past the current definition."""
    return await _append_role_event(request, "role.define")


async def post_ledger_role_grant(request: Request) -> JSONResponse:
    """Append one client-signed ``role.grant`` conferring a defined role on a
    persona. Authority is ``role:grant:<role>`` held by the signer, or root."""
    return await _append_role_event(request, "role.grant")


async def post_ledger_role_revoke(request: Request) -> JSONResponse:
    """Append one client-signed ``role.revoke`` stripping a role from a
    persona. Authority is root, the persona itself (self-renounce), or a
    holder of ``role:grant:<role>``."""
    return await _append_role_event(request, "role.revoke")


async def post_org_recovery_key(request: Request) -> JSONResponse:
    """Store an organization's sealed recovery key in the operator's personal
    store (auto-60mc9). Body: ``{org, genesis_id, recovery_pub,
    recipient_public_key, sealed_recovery_key}``, minted in the founding
    browser and sealed to the founder's recovery code. Refused unless the
    organization's own ledger genesis declares exactly this recovery_pub, so
    nothing but the declared recovery factor is ever stored for it, and never
    replaces a stored one (an identical re-send succeeds). Operator-only. The
    row holds ciphertext and public halves only."""
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard stores no recovery keys"},
                            status_code=502)
    # Operator-only, refused BEFORE the body is read, like the sibling
    # post_sealed_org_key: founding is an operator act, and an org-bound
    # agent session is deliberately too narrow for it.
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    fields = {"org", "genesis_id", "recovery_pub", "recipient_public_key", "sealed_recovery_key"}
    if not isinstance(body, dict) or set(body) != fields:
        return JSONResponse({"ok": False, "error": (
            f"body must carry exactly {sorted(fields)}")}, status_code=400)
    org, refused = resolve_scoped_org(body["org"], request=request)
    if refused is not None:
        return refused

    from tools.graph.schemas.network_identity import (
        NETWORK_ORG_RECOVERY_KEY_REVISION,
        NETWORK_ORG_RECOVERY_KEY_SET_ID,
    )
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path

    def _declared():
        path = org_ledger_db_path(org)
        if not path.exists():
            return None
        with LedgerStore(path) as store:
            genesis_id = store.genesis_id
            if genesis_id is None:
                return None
            recovery = store.get(genesis_id).payload.get("recovery") or {}
            return genesis_id, recovery.get("recovery_pub")

    declared = await asyncio.to_thread(_declared)
    if declared is None:
        return JSONResponse({"ok": False, "error": "this organization's ledger is not founded"},
                            status_code=409)
    genesis_id, recovery_pub = declared
    if body["genesis_id"] != genesis_id or body["recovery_pub"] != recovery_pub:
        return JSONResponse({"ok": False, "error": (
            "the organization's genesis does not declare this recovery key")},
            status_code=409)
    payload = {
        "recovery_pub": body["recovery_pub"],
        "recipient_public_key": body["recipient_public_key"],
        "sealed_recovery_key": body["sealed_recovery_key"],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    # The founder's only copy: never replaced. Insert-if-absent in ONE
    # transaction (no read-then-write: two concurrent first writers would
    # both see nothing). An identical re-send (a resumed founding) is a
    # success that writes nothing; anything else is refused, operator
    # included.
    try:
        await asyncio.to_thread(
            settings_ops.upsert_by_key, NETWORK_ORG_RECOVERY_KEY_SET_ID,
            NETWORK_ORG_RECOVERY_KEY_REVISION, genesis_id, payload, org=None,
            if_absent=True)
    except settings_ops.SettingExists as held:
        stored = held.payload or {}
        if all(stored.get(k) == payload[k]
               for k in ("recovery_pub", "recipient_public_key", "sealed_recovery_key")):
            return JSONResponse({"ok": True, "genesis_id": genesis_id, "already_stored": True})
        return JSONResponse({"ok": False, "error": (
            "a recovery key is already stored for this organization and is never replaced")},
            status_code=409)
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"could not store the recovery key: {e}"},
                            status_code=400)
    return JSONResponse({"ok": True, "genesis_id": genesis_id})


async def post_sealed_org_key(request: Request) -> JSONResponse:
    """Persist an org root key the BROWSER sealed (I1, auto-jdba4).

    Body: ``{org?, root_pub, sealed_root_key, owner_kem_pub, seal_purpose}``.
    The org root is generated in the operator's browser and sealed there to
    the owner's derived encapsulation key, so only sealed material arrives
    here: no passphrase and no root plaintext reaches the server. This is
    the client-driven counterpart of the server-side seal the founding
    ceremony used to perform under a password.

    Idempotent while the ledger is UN-FOUNDED -- the seal-then-fold window
    and its retries. Once founded, the ledger has committed to this root and
    the key can never be replaced (409).
    """
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard stores no org keys"},
            status_code=502,
        )
    # Operator-only (auto-6ff9b), refused BEFORE the body is read: founding an
    # organization is an operator act, and an org-bound agent session is
    # deliberately too narrow for it even when it names its own org. An agent
    # that legitimately drives a founding presents operator credentials.
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse(
            {"ok": False, "error": "body must be a JSON object"}, status_code=400,
        )

    # Refuse a cross-org write BEFORE processing the (foreign) payload.
    org, refused = resolve_scoped_org(body.get("org"), request=request)
    if refused is not None:
        return refused

    from tools.graph import org_ops

    # The sealed key lives in one organization's own database and is looked up
    # by slug, so the caller-org sentinel must collapse to a literal here; a
    # scopeless write has no org whose ledger could lock the key.
    slug = settings_ops._resolve_org_arg(org)
    if not isinstance(slug, str) or not slug:
        return JSONResponse(
            {"ok": False, "error": (
                "no organization scope resolved — name the org whose root key "
                "this is"
            )},
            status_code=400,
        )

    sealed = {
        k: body.get(k)
        for k in ("root_pub", "sealed_root_key", "owner_kem_pub", "seal_purpose")
    }
    try:
        org_ops.store_sealed_org_key(slug, sealed)
    except org_ops.OrgNotFoundError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=404)
    except org_ops.OrgExistsError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=409)
    except org_ops.OrgError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse(
            {"ok": False, "error": f"could not store the sealed org key: {e}"},
            status_code=500,
        )
    return JSONResponse({"ok": True, "root_pub": sealed["root_pub"]})


def _current_root_pub(org: str) -> str | None:
    """*org*'s current root (the fold's verified chain), or None when it has
    no ledger (auto-1k1rf)."""
    from tools.graph import org_ops

    return org_ops.current_root_pub(org)


def _binding_expired(payload: dict) -> bool:
    """Whether a local binding row's ``binding_expires_at`` has passed."""
    from datetime import datetime, timezone

    expires = datetime.fromisoformat(payload["binding_expires_at"].replace("Z", "+00:00"))
    return expires <= datetime.now(timezone.utc)


async def post_register(request: Request) -> JSONResponse:
    """Forward the C1 registration envelope to the registry (§4.1).

    Body: ``{org?, envelope}`` — nothing else; in particular the request
    can NOT name a registry destination (frozen server-side, C3
    discipline). The envelope must be root-direct (no cert — the binding
    does not exist yet) and self-signed by the root_pub it binds, and
    that root's encrypted armor must already be stored for the org: a
    binding whose private key was never persisted is a stranded org.
    On the registry's 201 the binding row is persisted locally.
    """
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard has no registry"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("envelope"), dict):
        return JSONResponse({"ok": False, "error": (
            "body must carry the signed registration 'envelope' as an object"
        )}, status_code=400)
    unknown = set(body) - {"org", "envelope"}
    if unknown:
        # Tested rejection: the destination (or anything else) cannot ride
        # in on the request — {org, envelope} is the whole vocabulary.
        return JSONResponse({"ok": False, "error": (
            f"unexpected keys {sorted(unknown)}: the registration request "
            "carries only 'org' and 'envelope' — the registry destination "
            "is fixed server-side"
        )}, status_code=400)

    # Refuse a cross-org registration BEFORE processing the foreign envelope.
    org, refused = resolve_scoped_org(body.get("org"), request=request)
    if refused is not None:
        return refused

    envelope = body["envelope"]
    payload = envelope.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("root_pub"), str) \
            or not isinstance(payload.get("org_uuid"), str):
        return JSONResponse({"ok": False, "error": (
            "envelope.payload must carry org_uuid and root_pub"
        )}, status_code=400)
    if envelope.get("cert") is not None:
        return JSONResponse({"ok": False, "error": (
            "registration is root-direct: the envelope must carry no cert"
        )}, status_code=400)
    if envelope.get("signer") != payload["root_pub"]:
        return JSONResponse({"ok": False, "error": (
            "registration must be self-signed by the root_pub being bound"
        )}, status_code=403)

    # A founded organization registers its CURRENT root and no other key:
    # the genesis root, advanced by every verified key.rotate (auto-1k1rf).
    # The stored org-key row is unsigned and arrives by sync (R3). The
    # personal org has no ledger.
    current_root = await asyncio.to_thread(_current_root_pub, org)
    if current_root is not None and payload["root_pub"] != current_root:
        return JSONResponse({"ok": False, "error": (
            "the registration's root_pub is not the organization's current root"
        )}, status_code=409)

    try:
        recoverable = _root_pub_has_stored_armor(org, payload["root_pub"])
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the stored key armor: {e}"},
                            status_code=500)
    if not recoverable:
        return JSONResponse({"ok": False, "error": (
            "the registration's root_pub matches no stored key armor — "
            "store the encrypted armor first (an org-key for a normal org, or "
            "the personal identity for the personal org), or the identity "
            "would be unrecoverable the moment this page closes"
        )}, status_code=409)

    # A genuinely unbound organization uses the code-owned default registry.
    # Once a binding exists, the exact validated row freezes the UUID, root,
    # policy, destination and binding key for refresh/reclaim.  None of those
    # coordinates is a caller-selectable replacement operation.
    try:
        existing_binding = _registration_binding_context(org)
    except Exception as e:
        return JSONResponse(
            {"ok": False, "error": f"existing binding is unavailable: {e}"},
            status_code=409,
        )
    claim_policy: dict = {"mode": payload.get("recovery_policy")}
    if payload.get("recovery_pub") is not None:
        claim_policy["recovery_pub"] = payload["recovery_pub"]
    claim_policy = _canonical_binding_policy(claim_policy)
    if claim_policy is None:
        return JSONResponse(
            {"ok": False, "error": "registration recovery policy is malformed"},
            status_code=400,
        )
    # The local binding must AGREE with the ledger's current root (auto-1k1rf,
    # ruled 2026-11-21): a disagreement is named, and neither side is
    # silently followed.
    if existing_binding is not None and current_root is not None \
            and existing_binding.payload.get("root_pub") != current_root:
        return JSONResponse({"ok": False, "refusal": BINDING_ROOT_DISAGREES, "error": (
            "this organization's registry binding names a different root than "
            "its ledger's current root; nothing was registered"
        )}, status_code=409)
    if existing_binding is not None and (
        payload["org_uuid"] != existing_binding.payload.get("org_uuid")
        or payload["root_pub"] != existing_binding.payload.get("root_pub")
        or claim_policy != existing_binding.payload.get("recovery_policy")
    ):
        return JSONResponse(
            {
                "ok": False,
                "error": (
                    "signed registration coordinates do not match the existing "
                    "binding — refresh/reclaim cannot replace local authority"
                ),
            },
            status_code=409,
        )
    allowed_outcomes = (
        _BINDING_OUTCOMES
        if existing_binding is None
        else frozenset({"already_bound_self", "reclaimed_expired"})
    )

    registry_url = (
        _registry_url()
        if existing_binding is None
        else existing_binding.payload["registry_url"]
    )
    try:
        async with _registry_client(registry_url) as client:
            resp = await client.post("/v1/orgs", json=envelope)
    except httpx.HTTPError as e:
        return JSONResponse({"ok": False, "error": (
            f"could not reach the registry at {registry_url}: {e}"
        ), "reached": False}, status_code=502)
    if resp.status_code == 409:
        # The registry already holds a binding for this UUID. A registry taught
        # same-root idempotency returns 201 (claim_org's already_bound_self); a
        # registry not yet running that fix still 409s a same-root
        # re-registration. Treat the 409 as idempotent success ONLY when our own
        # persisted binding proves the org is ours (same org_uuid + root_pub) —
        # a genuine different-root conflict still fails below. This lets a
        # re-unlock sail past register to serve-cert provisioning without
        # depending on the production registry being redeployed, and it is the
        # reason registration must be safe to repeat: the personal org derives a
        # deterministic org_uuid, so every unlock re-attempts it.
        #
        # Not for a RECLAIM (auto-hic4t): when our own binding has expired, the
        # registry may hold a live binding only for a different root (an
        # expired one is replaced by the same root, and a different root on
        # an expired UUID is refused as the same conflict), so the 409 says
        # another key now holds the organization. Calling it success left the
        # organization down with nothing shown.
        if (
            existing_binding is not None
            and existing_binding.payload.get("org_uuid") == payload["org_uuid"]
            and existing_binding.payload.get("root_pub") == payload["root_pub"]
            and isinstance(existing_binding.payload.get("binding_generation"), str)
            and _BINDING_GENERATION_RE.fullmatch(
                existing_binding.payload["binding_generation"]
            ) is not None
            and not _binding_expired(existing_binding.payload)
        ):
            return JSONResponse({
                "ok": True,
                "registry": existing_binding.key,
                "binding": existing_binding.payload,
                "outcome": "already_bound_self",
                "already_registered": True,
            })
        if existing_binding is not None and _binding_expired(existing_binding.payload):
            return JSONResponse({"ok": False, "error": (
                "registry refused the reclaim (409): another key now holds this "
                "organization on the registry"
            ), "reached": True}, status_code=502)
    if resp.status_code != 201:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        # ``reached``: it answered, so nobody looks for the fault in their own
        # connection. The one answer with a page of its own has a word for it.
        closed = resp.status_code == 503 and detail == NO_NEW_ORGANIZATIONS
        return JSONResponse({"ok": False, "error": (
            f"registry refused the registration ({resp.status_code}): {detail}"
        ), "reached": True, **({"refusal": "no-new-organizations"} if closed else {})}, status_code=502)

    reg = _validated_binding_response(resp.json(), registration=True)
    # Persist the registry's AUTHORITATIVE 201 claim, never the caller's
    # echoed request: the binding the dashboard trusts must be what the
    # registry actually bound (org_uuid + root_pub come from the response,
    # not from payload).
    if reg is None:
        return JSONResponse({"ok": False, "error": (
            "registry returned a malformed authoritative binding "
            "— binding not persisted"
        ), "reached": True}, status_code=502)
    if reg["outcome"] not in allowed_outcomes:
        return JSONResponse({"ok": False, "error": (
            f"registry outcome {reg['outcome']!r} is invalid for this binding context "
            "— binding not persisted"
        ), "reached": True}, status_code=502)
    reg_org_uuid = reg["org_uuid"]
    reg_root_pub = reg["root_pub"]
    expires_at = reg["expires_at"]
    # The registry must bind the SAME root the operator just proved control
    # of. A different root_pub means the 201 is not an authoritative confirm
    # of that key — refuse rather than persist a binding for a foreign root.
    if reg_org_uuid != payload["org_uuid"] or reg_root_pub != payload["root_pub"]:
        return JSONResponse({"ok": False, "error": (
            "registry bound different UUID/root coordinates than the signed claim — "
            "refusing to persist authority we did not prove"
        ), "reached": True}, status_code=502)
    policy = claim_policy
    if reg["recovery_policy"] != policy:
        return JSONResponse({"ok": False, "error": (
            "registry returned a different recovery policy than the frozen claim "
            "— binding not persisted"
        ), "reached": True}, status_code=502)
    binding = {
        "org_uuid": reg_org_uuid,
        "root_pub": reg_root_pub,
        "binding_generation": reg["binding_generation"],
        "registry_url": registry_url,
        "recovery_policy": policy,
        "binding_expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                            time.gmtime(expires_at)),
        "last_renewed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    binding_key = (
        urllib.parse.urlsplit(registry_url).netloc or registry_url
        if existing_binding is None
        else existing_binding.key
    )
    # NetworkBindingV1 is @home("organization"): an org-homed set refuses a
    # scopeless (org=None) WRITE — it must name a store (operator ruling
    # 2026-08-20, no default scope). The personal org's store is the operator's
    # own — "personal" — which resolves to the same personal.db that the fleet
    # reads back via _load_binding(None). A named org keeps its own slug.
    write_org = "personal" if settings_ops._resolve_org_arg(org) is None else org
    try:
        current_binding = _registration_binding_context(org)
        if not _same_registration_binding(existing_binding, current_binding):
            return JSONResponse(
                {
                    "ok": False,
                    "error": (
                        "local binding changed during registry registration "
                        "— authoritative response not persisted"
                    ),
                },
                status_code=409,
            )
        settings_ops.upsert_by_key(
            NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, binding_key,
            binding, org=write_org,
        )
    except Exception as e:
        return JSONResponse({"ok": False, "error": (
            f"registry accepted the binding but persisting it locally failed: {e}"
        )}, status_code=500)
    return JSONResponse({
        "ok": True,
        "registry": binding_key,
        "binding": binding,
        "outcome": reg["outcome"],
    })


def _registry_detail(resp) -> str:
    try:
        return str(resp.json().get("detail", resp.text))
    except Exception:
        return resp.text


async def _renewal_membership_rider(client, org, org_uuid: str, cert_wire: str):
    """The membership rider for a member's persona-certified renewal:
    ``(rider, None)``, ``(None, refusal)``, or ``(None, None)`` when a current
    registry refused this node's read (the renewal is then forwarded bare). Built against the checkpoint the
    registry has actually adopted, as the serving connector builds its own."""
    from tools.dashboard import membership_plane
    from tools.network.idkit import DelegationCert

    try:
        persona_pub = DelegationCert.from_json(cert_wire).subject.id
    except Exception as e:
        return None, JSONResponse({"ok": False, "error": (
            f"renewal cert does not parse: {e}")}, status_code=400)
    signer = await asyncio.to_thread(_membership_read_signer, org)
    probe, signed = await _membership_probe(client, org_uuid, signer)
    if probe.status_code != 200:
        # Name the registry's actual cause: an expired binding (410) is not a
        # missing seed (the auto-ddlex mislabel).
        try:
            detail = str(probe.json().get("detail", probe.text))
        except Exception:
            detail = probe.text
        if signed and probe.status_code == 404 \
                and detail.startswith(_REGISTRY_UNKNOWN_ORG_BINDING):
            # A current registry gives every refused member read, an expired
            # binding included, its unknown-org 404 (auto-qy39h). The renewal
            # goes on without a rider, so the renew route names its own cause.
            return None, None
        if probe.status_code == 410:
            return None, JSONResponse({"ok": False, "expired": True, "error": (
                f"registry refused the renewal ({probe.status_code}): {detail}"
            )}, status_code=502)
        if probe.status_code == 404 and detail.startswith("no membership state"):
            return None, JSONResponse({"ok": False, "refusal": MEMBERSHIP_SEED_MISSING, "error": (
                "the registry holds no membership for this organization, so a "
                "member cannot renew its binding yet"
            )}, status_code=409)
        return None, JSONResponse({"ok": False, "error": (
            f"could not read the registry's membership ({probe.status_code}): {detail}"
        )}, status_code=502)
    try:
        rider = await asyncio.to_thread(
            membership_plane.rider_for_org, org, persona_pub, probe.json())
    except Exception as e:
        return None, JSONResponse({"ok": False, "error": (
            f"this node cannot prove its membership to the registry: {e}"
        )}, status_code=409)
    return rider, None


async def post_renew(request: Request) -> JSONResponse:
    """Forward a signed binding-renewal heartbeat to the registry (§4.2).

    Body: ``{org?, envelope}`` — the browser-signed renew envelope
    ``{payload:{requested_ttl?}, signer, [cert], signature}``, signed over
    POST and the registry's own renew path. Renewal is the weakest mutation:
    it only extends the binding's liveness and never changes the bound root or
    recovery policy. The registry destination and org UUID are taken from the
    STORED binding, frozen server-side — a heartbeat cannot redirect itself to
    a foreign registry or a UUID the caller names. An ALREADY-EXPIRED binding
    cannot be renewed (the registry returns 410); reclaiming it is a fresh
    root-direct registration, which the sign-in path does instead.

    A member's renewal is persona-certified (auto-bs93h); this route attaches
    the node's membership rider before forwarding it.

    On the registry's 200 the local binding's expiry is advanced.
    """
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard has no registry"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("envelope"), dict):
        return JSONResponse({"ok": False, "error": (
            "body must carry the signed renewal 'envelope' as an object"
        )}, status_code=400)
    unknown = set(body) - {"org", "envelope"}
    if unknown:
        return JSONResponse({"ok": False, "error": (
            f"unexpected keys {sorted(unknown)}: renewal carries only 'org' "
            "and 'envelope' — the registry destination is fixed server-side"
        )}, status_code=400)
    org, refused = resolve_scoped_org(body.get("org"), request=request)
    if refused is not None:
        return refused
    try:
        member = _first_member(NETWORK_BINDING_SET_ID, org)
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the binding setting: {e}"},
                            status_code=500)
    if member is None:
        return JSONResponse({"ok": False, "error": (
            "this organization has no binding to renew — register it first"
        )}, status_code=404)
    binding = dict(member.payload)
    org_uuid = binding.get("org_uuid")
    registry_url = binding.get("registry_url")
    if not org_uuid or not registry_url:
        return JSONResponse({"ok": False, "error": "the org's binding row is malformed"},
                            status_code=500)

    envelope = body["envelope"]
    try:
        async with _registry_client(registry_url) as client:
            if isinstance(envelope.get("cert"), str) and "membership_proof" not in envelope:
                # A MEMBER's renewal (auto-bs93h): persona-certified, so the
                # registry needs this node's proof that the persona is in its
                # adopted member set. The rider is public proof built from the
                # local fold, outside the signature; it grants nothing alone.
                rider, refusal = await _renewal_membership_rider(
                    client, org, org_uuid, envelope["cert"])
                if refusal is not None:
                    return refusal
                if rider is not None:
                    envelope = {**envelope, "membership_proof": rider}
            resp = await client.post(f"/v1/orgs/{org_uuid}/renew", json=envelope)
    except httpx.HTTPError as e:
        return JSONResponse({"ok": False, "error": (
            f"could not reach the registry at {registry_url}: {e}"
        )}, status_code=502)
    if resp.status_code != 200:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        # 410 is the registry saying the binding already died — the caller
        # must reclaim it with a fresh registration, not a heartbeat.
        return JSONResponse({"ok": False, "expired": resp.status_code == 410,
                             "error": (
            f"registry refused the renewal ({resp.status_code}): {detail}"
        )}, status_code=502)

    reg = _validated_binding_response(resp.json(), registration=False)
    if reg is None:
        return JSONResponse({"ok": False, "error": (
            "registry returned a malformed authoritative binding — renewal not persisted"
        )}, status_code=502)
    local_policy = _canonical_binding_policy(binding.get("recovery_policy"))
    if (
        reg["org_uuid"] != org_uuid
        or reg["root_pub"] != binding.get("root_pub")
        or local_policy is None
        or reg["recovery_policy"] != local_policy
        or (
            binding.get("binding_generation") is not None
            and reg["binding_generation"] != binding.get("binding_generation")
        )
    ):
        return JSONResponse({"ok": False, "error": (
            "registry renewal authority does not match the frozen local binding "
            "— no V2 binding was written"
        )}, status_code=502)
    expires_at = reg["expires_at"]
    binding["binding_generation"] = reg["binding_generation"]
    binding["recovery_policy"] = reg["recovery_policy"]
    binding["binding_expires_at"] = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires_at))
    binding["last_renewed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    # See post_register: an org-homed set refuses a scopeless write, so the
    # personal binding is written under the operator's own store ("personal").
    write_org = "personal" if settings_ops._resolve_org_arg(org) is None else org
    try:
        settings_ops.upsert_by_key(
            NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, member.key,
            binding, org=write_org,
        )
    except Exception as e:
        return JSONResponse({"ok": False, "error": (
            f"registry renewed the binding but persisting it locally failed: {e}"
        )}, status_code=500)
    return JSONResponse({"ok": True, "registry": member.key, "binding": binding})


def _store_serving_credential(org_uuid: str, private_key_hex: str, row: dict) -> str | None:
    """Store one serving credential the way the design of record says
    (graph://67d0aa5f-885 D4, D5): the private key as the machine-vault row
    ``serving-key.<org_uuid>.<child_pub>`` (sealed cold to the operator's audited
    delegate recipient, opened unattended once the vault is warm, never
    replicated), then the certificates as this machine's
    ``autonomy.machine.serve-cert`` row keyed by *org_uuid*. No file anywhere.

    Returns None on success or the error text. The key is written first: a
    row that names a key not yet in the vault would read ``key-unvaulted``
    and re-mint, whereas a vaulted key with no row is inert and is overwritten
    by the next mint. Legacy key files for this organization under the
    connector working directory are deleted once the row is durable (D6:
    migration is the next sign-on; no dual read).
    """
    from tools.graph.schemas.machine_serve_cert import (
        MACHINE_SERVE_CERT_REVISION, MACHINE_SERVE_CERT_SET_ID, serving_key_vault_key,
    )
    from tools.graph.schemas.machine_vault import (
        MACHINE_VAULT_AUDITED_REVISION, MACHINE_VAULT_AUDITED_SET_ID,
    )

    vault_key = serving_key_vault_key(org_uuid, row["child_pub"])
    try:
        settings_ops.write_by_key(
            MACHINE_VAULT_AUDITED_SET_ID, MACHINE_VAULT_AUDITED_REVISION,
            vault_key, {"value": private_key_hex.strip()}, org="machine",
        )
    except Exception as e:
        return f"could not seal the serving key into the machine vault: {e}"
    payload = dict(row)
    payload["vault_key"] = vault_key
    try:
        settings_ops.upsert_by_key(
            MACHINE_SERVE_CERT_SET_ID, MACHINE_SERVE_CERT_REVISION, org_uuid,
            payload, org="machine",
        )
    except Exception as e:
        # The previous row still names its own key, which is untouched; the
        # new key's row is inert and is overwritten or removed by the next
        # successful mint.
        return f"could not store the serve cert: {e}"
    # The switch is durable: retire every other serving key of this org.
    with contextlib.suppress(Exception):
        for member in settings_ops.read_set(MACHINE_VAULT_AUDITED_SET_ID, org="machine"):
            if member.key.startswith(f"serving-key.{org_uuid}.") and member.key != vault_key:
                settings_ops.remove_setting(member.id, org="machine")
    _delete_legacy_serving_key_files(org_uuid)
    return None


def _delete_legacy_serving_key_files(org_uuid: str) -> None:
    """Remove the pre-2026-09-20 mode-0600 key files for *org_uuid* from the
    connector working directory, in both names they were ever written under
    (``serve-<org_uuid>.key`` until July 2026, ``serve-<org_uuid>-<child>.key``
    after). Best-effort; the directory keeps the connector's certificate,
    log, control and lock files."""
    try:
        directory = resolve_store("serving_keys")
        for pattern in (f"serve-{org_uuid}.key", f"serve-{org_uuid}-*.key"):
            for path in directory.glob(pattern):
                with contextlib.suppress(OSError):
                    path.unlink()
    except Exception:
        pass


#: Renew a serving credential once fewer than this many days remain. The
#: delegate is minted for 30 days, so renewing under 20 means a fresh
#: credential is left alone for its first 10 days: signing in every day still
#: mints at most once per 10 days, while any sign-in in the final third
#: replaces it well before it dies.
logger = logging.getLogger(__name__)

#: A serving credential refused because the registry holds no membership for
#: the organization yet: its seed checkpoint was never published (auto-2msul).
MEMBERSHIP_SEED_MISSING = "membership-seed-missing"
#: A registry binding names a different root than the organization's ledger
#: (auto-1k1rf). The one typed cause for every reader that compares them.
from tools.network.ledger.install import BindingRootDisagrees as _BindingRootDisagrees
BINDING_ROOT_DISAGREES = _BindingRootDisagrees.code
#: A serving credential refused because the org's registry binding expired:
#: the registry answers 410, and only the founder's root can renew it
#: (auto-ddlex).
REGISTRY_BINDING_EXPIRED = "registry-binding-expired"
#: A serving credential refused because the registry's membership state for
#: the organization could not be read: an unexpected answer, or no answer
#: (auto-l95i5). Not a missing seed: nothing is known about the seed.
REGISTRY_MEMBERSHIP_UNREADABLE = "registry-membership-unreadable"
#: A serving credential refused because the registry has no binding for the
#: organization at all: its membership probe answers 404 "unknown org
#: binding" (registry/app.py _require_binding). Not a missing seed: there is
#: no registration to publish one under (auto-q7uex).
REGISTRY_BINDING_UNKNOWN = "registry-binding-unknown"
#: The registry's own 404 details for the membership probe.
_REGISTRY_NO_MEMBERSHIP_STATE = "no membership state"
_REGISTRY_UNKNOWN_ORG_BINDING = "unknown org binding"
#: The registry's words when a checkpoint resent is the one it holds
#: (registry/app.py CHECKPOINT_HELD).
_REGISTRY_CHECKPOINT_HELD = "this record is the checkpoint this registry holds"

#: The renewal window, and the rule that consumes it, live with
#: serve_cert_state as link_serving_supervisor.serve_cert_requirement — one
#: definition, so this route and the unlock plan cannot drift apart. (Imported
#: lazily inside the handlers, as every supervisor use here is.)

#: Last browser-side unlock maintenance report, for reading back off-device.
_LAST_UNLOCK_MAINTENANCE: dict = {}


async def get_serve_cert_status(request: Request) -> JSONResponse:
    """Cheap pre-unlock check: does this org need a fresh serving credential?

    No certificate bytes or identity are returned. The browser uses this only
    to decide whether the organization root it is about to unlock should also
    sign the context-specific serving certificates.
    """
    org, refused = resolve_scoped_org(request.query_params.get("org"), request=request)
    if refused is not None:
        return refused
    from tools.dashboard.link_serving_supervisor import serve_cert_requirement

    # The rule itself lives with serve_cert_state (renew before it dies, and
    # upgrade a pre-narrowing credential). The unlock plan resolves the SAME
    # function, so the ceremony's serve-cert gate and this pre-unlock answer
    # are the same verdict by construction rather than by two copies agreeing.
    return JSONResponse(serve_cert_requirement(org))


def _serve_cert_body_signer(org: str, body: dict):
    """``(key, cert, proof)`` from a persona-signed provisioning *body*: its
    serving child, its certificate, and a membership-proof rider for its
    persona under a checkpoint this node retains. None when the material does
    not parse."""
    try:
        from tools.dashboard.org_sync_channels import _SlugSource
        from tools.network.idkit import DelegationCert, KeyPair
        from tools.network.org_member_channel import read_proof

        cert = DelegationCert.from_json(body["cert"])
        key = KeyPair.from_private_hex(body["private_key"].strip())
        if key.public_hex != cert.child_pub:
            return None
        return key, cert, read_proof(_SlugSource(org), str(body["persona_pub"]))
    except Exception:
        return None


async def _post_serve_cert_v3(request: Request, body: dict) -> JSONResponse:
    """Store a PERSONA-signed serving credential (revision 3, auto-55vwi).

    Body: ``{org?, cert, dns01_cert?, persona_pub, private_key}``. The
    persona signed both certificates over one fresh serving child; the org
    root was never opened. Field-level and cryptographic validation is the
    NetworkServeCertV3 schema's, run by the settings write — this route only
    handles key-file custody, cross-org child reuse, idempotent retry, and
    the connector reconcile.
    """
    if not isinstance(body.get("cert"), str) \
            or not isinstance(body.get("persona_pub"), str) \
            or not isinstance(body.get("private_key"), str) \
            or not (body.get("dns01_cert") is None
                    or isinstance(body.get("dns01_cert"), str)):
        return JSONResponse({"ok": False, "error": (
            "a persona-signed provisioning carries 'cert', 'persona_pub', "
            "'private_key', and optionally 'dns01_cert'"
        )}, status_code=400)

    org, refused = resolve_scoped_org(body.get("org"), request=request)
    if refused is not None:
        return refused
    binding_member = _first_member(NETWORK_BINDING_SET_ID, org)
    if binding_member is None:
        return JSONResponse({"ok": False, "error": (
            "this org is not registered on auto.network yet — register before "
            "provisioning a serving delegate"
        )}, status_code=409)
    binding_payload = binding_member.payload or {}
    org_uuid = binding_payload.get("org_uuid")
    if not isinstance(org_uuid, str):
        return JSONResponse({"ok": False, "error": "the org's binding row is malformed"},
                            status_code=500)

    # ROLLOUT GATE (auto-tmers owns removing it): a persona-signed credential
    # only authenticates at a registry that (a) runs the v3 hello with
    # membership riders and (b) has adopted this org's seed checkpoint.
    # Storing one before then would strand serving at the next connector
    # launch — the renewal window (10+ days) absorbs the refusal, the browser
    # reports it per org, and the existing credential keeps serving.
    registry_url = binding_payload.get("registry_url")
    probe_status = None
    probe_failure = None
    probe_detail = ""
    signer, probe_signed = None, False
    if isinstance(registry_url, str) and registry_url:
        # Read as the member this credential will serve as (auto-qy39h): the
        # fresh serving child under its persona certificate, proving under a
        # checkpoint this node retains. Unparseable material reads
        # anonymously; the checks below refuse it anyway.
        signer = await asyncio.to_thread(_serve_cert_body_signer, org, body)
        try:
            async with httpx.AsyncClient(base_url=registry_url, verify=True,
                                         timeout=8.0) as client:
                probe, probe_signed = await _membership_probe(client, org_uuid, signer)
            probe_status = probe.status_code
            if probe_status == 404:
                try:
                    probe_detail = str(probe.json().get("detail", probe.text))
                except Exception:
                    probe_detail = probe.text
        except httpx.HTTPError as exc:
            # No answer (timeout, TLS, connection): its own cause, named.
            probe_failure = type(exc).__name__
    else:
        probe_failure = "no registry URL in the binding"
    if probe_status == 410:
        # The registry's answer for an expired binding: not a missing seed.
        # Only the founder's root renews a binding (auto-ddlex), and the
        # relay admits no tunnel for a lapsed binding (registry/relay.py,
        # "no live binding for org"), so the links are already down.
        expired_at = binding_payload.get("binding_expires_at")
        return JSONResponse({"ok": False, "refusal": REGISTRY_BINDING_EXPIRED,
                             "expired_at": expired_at, "error": (
            f"the organization's registration on the registry expired on "
            f"{expired_at}; only its founder can renew it, so a serving "
            f"credential cannot be issued, and the relay no longer admits "
            f"this organization's links"
        )}, status_code=409)
    if probe_status == 404 and probe_detail.startswith(_REGISTRY_UNKNOWN_ORG_BINDING) \
            and probe_signed and signer[2] is None:
        # The registry answers only members (auto-qy39h), and this node holds
        # no adopted checkpoint proving the persona, so the refusal says
        # nothing about the registration or the seed.
        return JSONResponse({"ok": False, "refusal": REGISTRY_MEMBERSHIP_UNREADABLE, "error": (
            "the registry's membership state for this org could not be read: "
            "this node holds no adopted membership checkpoint proving the "
            "persona, and the registry answers only members; the serving "
            "credential was not renewed, and the current credential keeps serving"
        )}, status_code=409)
    if probe_status == 404 and probe_detail.startswith(_REGISTRY_UNKNOWN_ORG_BINDING):
        # The registry has no registration for this org at all: no seed can
        # be published under it, so this is not the missing seed (auto-q7uex).
        return JSONResponse({"ok": False, "refusal": REGISTRY_BINDING_UNKNOWN, "error": (
            "the registry has no record of this organization's registration "
            f"({probe_detail}), so a serving credential cannot be issued"
        )}, status_code=409)
    if probe_status == 404 and not probe_detail.startswith(_REGISTRY_NO_MEMBERSHIP_STATE):
        # A 404 that is neither of the registry's answers: nothing is known
        # about the seed.
        probe_status, probe_failure = None, f"HTTP 404: {probe_detail}"
    if probe_status not in (200, 404):
        detail = f"HTTP {probe_status}" if probe_status is not None else probe_failure
        return JSONResponse({"ok": False, "refusal": REGISTRY_MEMBERSHIP_UNREADABLE, "error": (
            f"the registry's membership state for this org could not be read "
            f"({detail}); the serving credential was not renewed, and the "
            f"current credential keeps serving"
        )}, status_code=409)
    if probe_status == 404:
        # Typed, so the sign-on's step report groups every organization with
        # this one cause into one notice (auto-2msul); the text is kept.
        return JSONResponse({"ok": False, "refusal": MEMBERSHIP_SEED_MISSING, "error": (
            "the registry has no verified membership state for this org yet — "
            "a persona-signed serving credential cannot authenticate until the "
            "seed checkpoint is published (migration bead auto-tmers); the "
            "current credential keeps serving"
        )}, status_code=409)

    from tools.network.idkit import DelegationCert, KeyPair
    try:
        cert = DelegationCert.from_json(body["cert"])
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"serving cert does not parse: {e}"},
                            status_code=400)
    if cert.org != org_uuid:
        return JSONResponse({"ok": False, "error": (
            "cert org does not match the org's binding"
        )}, status_code=400)
    try:
        if KeyPair.from_private_hex(body["private_key"].strip()).public_hex != cert.child_pub:
            raise ValueError("public half does not match cert child_pub")
    except Exception as e:
        return JSONResponse({"ok": False, "error": (
            f"private_key does not match the cert's delegate key: {e}"
        )}, status_code=400)
    if await asyncio.to_thread(_serve_child_used_by_another_local_org, cert.child_pub, org):
        return JSONResponse({"ok": False, "error": (
            "serving child keys are organization-scoped and cannot be reused "
            "across local organizations"
        )}, status_code=409)

    from tools.dashboard.link_serving_supervisor import machine_serve_cert_row
    write_org = "personal" if settings_ops._resolve_org_arg(org) is None else org
    previous_serve = await asyncio.to_thread(machine_serve_cert_row, org_uuid)
    if previous_serve is not None and previous_serve.get("cert") == body["cert"]:
        try:
            from tools.dashboard.link_serving_supervisor import get_supervisor
            await asyncio.to_thread(get_supervisor().ensure, write_org)
        except Exception:
            pass  # reconcile is best-effort; the watchdog retries
        return JSONResponse({"ok": True, "child_pub": cert.child_pub,
                             "not_after": cert.not_after})

    payload = {"cert": body["cert"], "persona_pub": body["persona_pub"],
               "not_after": cert.not_after, "child_pub": cert.child_pub}
    if body.get("dns01_cert") is not None:
        payload["dns01_cert"] = body["dns01_cert"]
    error = await asyncio.to_thread(
        _store_serving_credential, org_uuid, body["private_key"], payload,
    )
    if error is not None:
        return JSONResponse({"ok": False, "error": error}, status_code=400)

    try:
        from tools.dashboard.link_serving_supervisor import get_supervisor
        # Off the event loop, like the unchanged-credential branch above:
        # ensure() reads the sealed serving key and starts the connector,
        # which held the loop for 10.6 s during a founding on Windows
        # (auto-lcsqr, node i-0bcdb5aeb752645f6, 2026-09-26).
        await asyncio.to_thread(get_supervisor().ensure, write_org)
    except Exception:
        pass  # reconcile is best-effort; the watchdog retries
    return JSONResponse({"ok": True, "child_pub": cert.child_pub,
                         "not_after": cert.not_after})


def _rekey_plan(org: str | None) -> dict:
    """The §1d opportunistic-rekey verdict for one org.

    There is no ``/api/network/rekey-policy`` handler and no policy Setting
    behind one: the client's per-org probe 404s every time, which
    ``_evaluateRekey`` reads as ``no-interval-configured`` and skips. So the
    honest verdict today is "never due", and stating it here is what lets the
    ceremony stop paying a 404 round-trip per org to rediscover it. When a
    policy source does land, it is read HERE and the client needs no change.
    """
    return {"due": False, "interval_seconds": None,
            "reason": "no-interval-configured"}


async def get_unlock_plan(request: Request) -> JSONResponse:
    """The pre-unlock to-do list: for each org slug, the verdict the unlock
    ceremony needs to decide LOCALLY which steps to run — one fold per org, no
    persona, no signing (design graph://914adcc6-b77). The client prefetches
    this once (page load, before unlock) and gates each per-org step against it,
    so a member/org/unlock that needs nothing makes ZERO further calls. It
    replaces the ~5-round-trips-per-org probe storm the old per-step design ran
    every unlock, and its verdicts subsume the scoping/recovery fixes:
    committed_membership_org=false for personal/local stores (no checkpoint /
    persona-serve attempt); a missing credential mints fresh instead of
    deadlocking; a persona absent from checkpointer_pubs never checkpoints.

    Every verdict here is RESOLVED from the same function its own route uses —
    ``serve_cert_requirement`` for serving, ``checkpoint_status`` for
    membership — never re-derived. A plan that computed its own simpler
    version of a rule would gate the ceremony on a different answer than the
    rule's owner gives, which is the failure this endpoint exists to end.
    """
    if _mock_mode():
        return JSONResponse(
            {"ok": False, "error": "mock dashboard has no authority ledger"},
            status_code=502)
    raw = request.query_params.get("orgs") or ""
    slugs = [s for s in (p.strip() for p in raw.split(",")) if s]
    if not slugs:
        return JSONResponse(
            {"ok": False, "error": "query must carry orgs=<comma-separated slugs>"},
            status_code=400)
    try:
        from tools.data_paths import LOCAL_STORE_KEYS
    except Exception:
        LOCAL_STORE_KEYS = ()

    plan = {}
    for slug in slugs:
        org, refused = resolve_scoped_org(slug, request=request)
        if refused is not None:
            plan[slug] = {"slug": slug, "error": "scope-refused"}
            continue
        # ONE SLUG CANNOT COST THE OTHERS. A slug whose store does not exist
        # yet raises out of the very first settings read, and an uncaught raise
        # here would 500 the whole plan — the ceremony would then have no
        # verdict for ANY org and fall back to probing all of them. Isolating
        # each slug is the same rule the step runner enforces one level down.
        try:
            # Folds the org ledger: off the event loop (auto-kd6tl).
            plan[slug] = await asyncio.to_thread(
                _org_unlock_plan, slug, org, LOCAL_STORE_KEYS,
            )
        except Exception as e:
            logger.info("unlock plan: %s unavailable (%s)", slug, e)
            plan[slug] = {"slug": slug, "error": "unavailable"}
    return JSONResponse({"ok": True, "plan": plan})


def _org_unlock_plan(slug: str, org: str, local_store_keys) -> dict:
    """One org's verdicts. Every one is RESOLVED from the rule's owner."""
    from tools.dashboard.link_serving_supervisor import serve_cert_requirement
    from tools.dashboard import membership_checkpoint as cp
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    binding_member = _first_member(NETWORK_BINDING_SET_ID, org)
    binding = binding_member.payload if binding_member is not None else {}
    bound = bool(binding.get("org_uuid") and binding.get("root_pub")
                 and binding.get("registry_url"))
    okey = _first_member(NETWORK_ORG_KEY_SET_ID, org)

    genesis_id = None
    try:
        path = org_ledger_db_path(org)
        if path.exists():
            with LedgerStore(path) as store:
                genesis_id = store.ledger.genesis_id
    except Exception:
        genesis_id = None

    # This is the organization's ledger model, not possession of its root.
    # Joined members and other fleet machines need persona-signed maintenance
    # and storage delegates without the founder's non-replicated org-key row.
    committed = bool(bound and genesis_id and org not in local_store_keys)

    # The SAME verdict the pre-unlock status route serves, resolved from the
    # one definition — never a re-derivation here (a simpler copy would skip
    # the renewal window and let a live credential die).
    try:
        serve = serve_cert_requirement(org)
    except Exception:
        serve = {"required": True, "status": "unknown", "days_remaining": None}

    checkpoint = (cp.checkpoint_status(org) if committed
                  else {"needed": False, "checkpointer_pubs": []})

    return {
        "slug": slug,
        "org_uuid": binding.get("org_uuid"),
        "root_pub": binding.get("root_pub"),
        "registry_url": binding.get("registry_url"),
        "binding_expires_at": binding.get("binding_expires_at"),
        "recovery_policy": binding.get("recovery_policy"),
        "genesis_id": genesis_id,
        "committed_membership_org": committed,
        "has_sealed_org_key": bool(
            okey is not None and okey.payload.get("sealed_root_key")),
        "serve_cert": serve,
        "checkpoint": checkpoint,
        "rekey": _rekey_plan(org),
    }


async def get_membership_checkpoint_decision(request: Request) -> JSONResponse:
    """Is a membership checkpoint due for this org, and if so the UNSIGNED
    record to sign (auto-tmers). Pure local fold + cache compare; no registry
    call and no signing. The browser signs the returned record (root for a
    seq-0 seed, persona otherwise) and POSTs it back to
    ``/api/network/membership-checkpoint``.
    """
    org, refused = resolve_scoped_org(request.query_params.get("org"), request=request)
    if refused is not None:
        return refused
    persona_pub = request.query_params.get("persona")
    genesis_id = request.query_params.get("genesis_id")
    if not isinstance(persona_pub, str) or not persona_pub \
            or not isinstance(genesis_id, str) or not genesis_id:
        return JSONResponse({"ok": False, "error": (
            "persona and genesis_id query params are required"
        )}, status_code=400)
    # The registry identity for record["org"] is the org's bound uuid, not the
    # local slug; without a binding there is no registry to publish to, so the
    # slug stands in and the eventual forward would 409 unregistered anyway.
    binding_member = _first_member(NETWORK_BINDING_SET_ID, org)
    org_uuid = binding_member.payload.get("org_uuid") if binding_member else None
    from tools.dashboard import membership_checkpoint as cp
    try:
        # checkpoint_due folds the org ledger: off the event loop (auto-kd6tl).
        decision = await asyncio.to_thread(
            lambda: cp.checkpoint_due(
                org, persona_pub, ts=int(time.time()), genesis_id=genesis_id,
                org_uuid=org_uuid))
        if decision.action == "chain-missing":
            # Adopted by fold without the signed bytes: the registry serves
            # its record with the tuple; one read, then decide again.
            await asyncio.to_thread(_adopt_registry_checkpoint, org)
            decision = await asyncio.to_thread(
                lambda: cp.checkpoint_due(
                    org, persona_pub, ts=int(time.time()), genesis_id=genesis_id,
                    org_uuid=org_uuid))
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"checkpoint check failed: {e}"},
                            status_code=500)
    out = {"ok": True, "action": decision.action}
    if decision.action == "assemble":
        out["record"] = decision.record
        out["sign_with"] = decision.sign_with
    if decision.reason:
        out["reason"] = decision.reason
    return JSONResponse(out)


def _mc_chain_refusals() -> tuple:
    from tools.network.ledger.membership_commitment import CHAIN_REFUSALS

    return CHAIN_REFUSALS


@remote_api.remote("fleet", forward_guard=_approver_guard)
async def post_membership_checkpoint(request: Request) -> JSONResponse:
    """Forward a SIGNED membership checkpoint to the registry and, on success,
    cache it as adopted (auto-tmers). The record is self-authenticating, so it
    rides the registry's bare checkpoint route, not a request envelope."""
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard stores no checkpoints"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    record = body.get("record") if isinstance(body, dict) else None
    if not isinstance(record, dict) or not isinstance(record.get("org"), str):
        return JSONResponse({"ok": False, "error": (
            "body must carry a signed checkpoint 'record' with an 'org'"
        )}, status_code=400)
    org, refused = resolve_scoped_org(body.get("org"), request=request)
    if refused is not None:
        return refused
    binding_member = _first_member(NETWORK_BINDING_SET_ID, org)
    if binding_member is None:
        return JSONResponse({"ok": False, "error": (
            "this org is not registered on auto.network yet"
        )}, status_code=409)
    binding = binding_member.payload
    org_uuid = binding.get("org_uuid")
    if record.get("org") != org_uuid:
        return JSONResponse({"ok": False, "error": (
            "checkpoint org does not match the org's binding"
        )}, status_code=400)
    from tools.dashboard import membership_checkpoint as cp
    # Only a record this node's ledger reproduces at its own head is forwarded.
    why = await asyncio.to_thread(cp.forward_refusal, org, record)
    if why is not None:
        return JSONResponse({"ok": False, "error": f"checkpoint not forwarded: {why}"},
                            status_code=409)
    try:
        async with _registry_client(binding["registry_url"]) as client:
            resp = await client.post(
                f"/v1/orgs/{org_uuid}/membership-checkpoints", json=record)
    except httpx.HTTPError as e:
        return JSONResponse({"ok": False, "error": (
            f"could not reach the registry at {binding['registry_url']}: {e}"
        )}, status_code=502)
    if resp.status_code != 201:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        if resp.status_code == 403 and any(
                marker in str(detail) for marker in _SUPERSEDED_CHECKPOINT_REFUSALS):
            return await _adopt_and_republish(org, record, detail)
        return JSONResponse({"ok": False, "error": (
            f"registry refused the checkpoint ({resp.status_code}): {detail}"
        )}, status_code=502)
    cp.record_adopted(org, record)
    return JSONResponse({"ok": True, "seq": record.get("seq")})


#: The registry's refusals that mean it already holds a newer record than
#: the one this sign-on built: another checkpointer, or this node's own
#: delegate, published first; or this machine's cache was behind
#: (auto-f9azb). The chain refusals (seq, prev) and a seed replay.
_SUPERSEDED_CHECKPOINT_REFUSALS = (
    *_mc_chain_refusals(),
    "a root-signed checkpoint must advance the stored seq",
)


async def _adopt_and_republish(org: str, record: dict, detail) -> JSONResponse:
    """The background path's recovery, on the sign-on's checkpoint
    (membership_checkpoint._publish_after_membership_change): adopt the
    registry's record, then publish this node's members on it when they still
    differ. Nothing is unpublished: the registry already holds a newer list."""
    from tools.dashboard import membership_checkpoint as cp

    adopted = await asyncio.to_thread(_adopt_registry_checkpoint, org)
    if not adopted.get("ok"):
        return JSONResponse({"ok": False, "error": (
            f"the registry holds a newer membership checkpoint ({detail}), and "
            f"adopting it failed: {adopted.get('error')}"
        )}, status_code=502)
    outcome = await asyncio.to_thread(cp.publish_after_membership_change, org)
    if outcome.get("action") in ("published", "up-to-date"):
        return JSONResponse({"ok": True, "seq": outcome.get("seq"), "adopted_registry": True,
                             "outcome": outcome["action"]})
    return JSONResponse({"ok": False, "error": (
        "the registry holds a newer membership checkpoint, now adopted; publishing "
        f"this node's members on it: {outcome.get('reason') or outcome.get('action')}"
    )}, status_code=502)


async def post_serve_cert(request: Request) -> JSONResponse:
    """Provision the org's tunnel serving delegate (§5.1).

    Body: ``{org?, cert, viewer_cert, dns01_cert, private_key}`` — two
    direct-root ``tunnel:serve`` certificates plus one exact-scope
    ``serve:dns-01`` certificate over one Ed25519 serving child,
    minted in the operator's browser during ordinary organization sign-on when
    the cheap status check says repair is required. The persona certificate is
    for registry admission; the identity-neutral certificate is for viewer
    handshakes. This route writes the shared key to its mode-0600 file, records
    the serving row (pointing at that file — never the key itself), and
    reconciles the serving connector.

    The delegate must chain to the org's OWN bound root (authoritative, from
    the binding — never a caller-supplied root) with ``tunnel:serve`` scope,
    and the supplied key must match the cert's ``child_pub``, or nothing is
    written. Registering the org must have happened first (serving needs a
    binding's registry_url + org_uuid); otherwise 409.
    """
    if _mock_mode():
        return JSONResponse({"ok": False, "error": "mock dashboard stores no serve certs"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"},
                            status_code=400)
    # PERSONA-SIGNED shape (revision 3, auto-55vwi): {org?, cert, dns01_cert?,
    # persona_pub, private_key} — no viewer certificate (viewers verify the
    # per-link channel key, graph://807b4e11-3e9), no root involvement.
    if "persona_pub" in body:
        return await _post_serve_cert_v3(request, body)
    if not isinstance(body.get("cert"), str) \
            or not isinstance(body.get("viewer_cert"), str) \
            or not isinstance(body.get("dns01_cert"), str) \
            or not isinstance(body.get("private_key"), str):
        return JSONResponse({"ok": False, "error": (
            "body must carry 'cert' (registry admission cert), 'viewer_cert' "
            "(identity-neutral viewer cert), 'dns01_cert' (exact-scope DNS "
            "delegate), and 'private_key' (their shared "
            "delegate key hex)"
        )}, status_code=400)

    # Refuse a cross-org write BEFORE processing the (foreign) payload.
    org, refused = resolve_scoped_org(body.get("org"), request=request)
    if refused is not None:
        return refused

    # Serving needs the org's binding — its authoritative root (the pin the
    # viewer handshake verifies) and the registry_url/org_uuid the connector
    # dials. Register first; a serve-cert without a binding would strand.
    binding_member = _first_member(NETWORK_BINDING_SET_ID, org)
    if binding_member is None:
        return JSONResponse({"ok": False, "error": (
            "this org is not registered on auto.network yet — register before "
            "provisioning a serving delegate"
        )}, status_code=409)
    binding = binding_member.payload
    root_pub = binding.get("root_pub")
    org_uuid = binding.get("org_uuid")
    if not isinstance(root_pub, str) or not isinstance(org_uuid, str):
        logger.warning(
            "post_serve_cert: binding row for org=%r is malformed -- "
            "root_pub=%r org_uuid=%r",
            org, root_pub, org_uuid,
        )
        return JSONResponse({"ok": False, "error": "the org's binding row is malformed"},
                            status_code=500)

    from tools.network.idkit import (
        DelegationCert,
        IdkitError,
        KeyPair,
        verify_chain,
    )
    try:
        cert = DelegationCert.from_json(body["cert"])
        viewer_cert = DelegationCert.from_json(body["viewer_cert"])
        dns01_cert = DelegationCert.from_json(body["dns01_cert"])
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"serving cert does not parse: {e}"},
                            status_code=400)
    if tuple(cert.scope) != (SERVE_CERT_SCOPE,):
        return JSONResponse({"ok": False, "error": (
            f"cert scope must be exactly [{SERVE_CERT_SCOPE!r}]"
        )}, status_code=400)
    if cert.subject.kind != "persona" or not _PERSONA_PUB_RE.match(cert.subject.id):
        return JSONResponse({"ok": False, "error": (
            "cert subject must be the canonical organization-scoped persona"
        )}, status_code=400)
    if (
        viewer_cert.subject.kind != "operator"
        or viewer_cert.subject.id != viewer_cert.child_pub
    ):
        return JSONResponse({"ok": False, "error": (
            "viewer cert must be identity-neutral: subject must be exactly "
            "{kind: operator, id: child_pub}"
        )}, status_code=400)
    if (
        viewer_cert.child_pub != cert.child_pub
        or viewer_cert.org != cert.org
        or tuple(viewer_cert.scope) != tuple(cert.scope)
        or viewer_cert.not_before != cert.not_before
        or viewer_cert.not_after != cert.not_after
    ):
        return JSONResponse({"ok": False, "error": (
            "registry and viewer certs must name the same child key, "
            "organization, scope, and validity window"
        )}, status_code=400)
    if viewer_cert.parent_cert is not None:
        return JSONResponse({"ok": False, "error": (
            "viewer serving delegates must be issued directly by the org root"
        )}, status_code=400)
    now = int(time.time())
    if cert.not_after <= now:
        return JSONResponse({"ok": False, "error": "cert is already expired"},
                            status_code=400)
    if (
        dns01_cert.child_pub != cert.child_pub
        or dns01_cert.org != cert.org
        or tuple(dns01_cert.scope) != ("serve:dns-01",)
        or dns01_cert.not_before != cert.not_before
        or dns01_cert.not_after != cert.not_after
        or dns01_cert.parent_cert is not None
        or dns01_cert.subject != cert.subject
    ):
        return JSONResponse({"ok": False, "error": (
            "dns01 cert must be a direct-root serve:dns-01 delegate over "
            "the same child key, organization, persona, and validity window"
        )}, status_code=400)
    if cert.org != org_uuid:
        return JSONResponse({"ok": False, "error": (
            "cert org does not match the org's binding"
        )}, status_code=400)
    # The supplied key must be the one the cert delegates to.
    try:
        if KeyPair.from_private_hex(body["private_key"].strip()).public_hex != cert.child_pub:
            raise ValueError("public half does not match cert child_pub")
    except Exception as e:
        return JSONResponse({"ok": False, "error": (
            f"private_key does not match the cert's delegate key: {e}"
        )}, status_code=400)
    if await asyncio.to_thread(_serve_child_used_by_another_local_org, cert.child_pub, org):
        return JSONResponse({"ok": False, "error": (
            "serving child keys are organization-scoped and cannot be reused "
            "across local organizations"
        )}, status_code=409)
    # Chain to the org's OWN root (not a caller-supplied one) with tunnel:serve.
    try:
        for candidate, required_scope in (
            (cert, SERVE_CERT_SCOPE),
            (viewer_cert, SERVE_CERT_SCOPE),
            (dns01_cert, "serve:dns-01"),
        ):
            verified = verify_chain(
                candidate,
                root_pub,
                org=org_uuid,
                now=now,
                required_scope=required_scope,
            )
            if verified.depth != 1:
                raise IdkitError(
                    "serving delegates must be issued directly by the org root"
                )
    except IdkitError as e:
        return JSONResponse({"ok": False, "error": (
            f"cert does not chain to this org's root with {SERVE_CERT_SCOPE} scope: {e}"
        )}, status_code=400)

    # THIS machine's credential for this organization, from the machine-homed
    # row (graph://67d0aa5f-885 D5); never a peer's, because the machine
    # store holds only this machine's rows.
    from tools.dashboard.link_serving_supervisor import machine_serve_cert_row
    previous_serve = machine_serve_cert_row(org_uuid)
    if previous_serve is not None:
        try:
            previous_cert = DelegationCert.from_json(previous_serve.get("cert"))
        except Exception:
            previous_cert = None
        if previous_cert is not None and previous_cert.child_pub == cert.child_pub:
            # A network retry of the exact successful request is idempotent;
            # reissuing a different certificate over the same child violates
            # the fresh-key-per-provisioning privacy contract.
            if (
                previous_serve.get("cert") == body["cert"]
                and previous_serve.get("viewer_cert") == body["viewer_cert"]
                and previous_serve.get("dns01_cert") == body["dns01_cert"]
            ):
                from tools.dashboard.link_serving_supervisor import serve_cert_state

                if serve_cert_state(org, now=now).get("status") == "ok":
                    return JSONResponse({
                        "ok": True,
                        "child_pub": cert.child_pub,
                        "not_after": cert.not_after,
                    })
            return JSONResponse({"ok": False, "error": (
                "every serving credential provisioning must use a fresh "
                "organization-scoped child key"
            )}, status_code=409)
    # The personal org's credential is written under the machine store like
    # every other organization's; "personal" only names the supervisor scope
    # the reconcile below is asked for.
    write_org = "personal" if settings_ops._resolve_org_arg(org) is None else org
    if write_org == "personal":
        # Before its first use: the person's other computers can end it then.
        from tools.dashboard import removed_computers
        await asyncio.to_thread(removed_computers.record_or_log, body["cert"])
    error = await asyncio.to_thread(
        _store_serving_credential, org_uuid, body["private_key"],
        {"cert": body["cert"], "viewer_cert": body["viewer_cert"],
         "dns01_cert": body["dns01_cert"],
         "root_pub": root_pub, "not_after": cert.not_after,
         "child_pub": cert.child_pub},
    )
    if error is not None:
        logger.warning("post_serve_cert: %s (org=%r)", error, org)
        return JSONResponse({"ok": False, "error": error}, status_code=500)

    # Reconcile serving now (a publish's grant may already be cached, or the
    # publish that triggered this will cache one and re-ensure). Best-effort:
    # a launch failure is not a provisioning failure — the watchdog retries.
    try:
        from tools.dashboard.link_serving_supervisor import get_supervisor
        await asyncio.to_thread(get_supervisor().ensure, write_org)
    except Exception:
        pass

    return JSONResponse({"ok": True, "child_pub": cert.child_pub,
                         "not_after": cert.not_after})


def _relay_bases(relay_host: str):
    """Split a pasted relay origin into its ``(https base, wss base)``.

    Accepts a full origin (``https://relay.host``) or a bare host; a bare
    host defaults to https/wss. Returns ``(http_base, ws_base, None)`` or
    ``(None, None, JSONResponse)`` on a malformed value.
    """
    raw = relay_host.strip()
    parsed = urllib.parse.urlsplit(raw if "//" in raw else "https://" + raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None, None, JSONResponse(
            {"ok": False, "error": "relay_host must be an http(s) origin"},
            status_code=400,
        )
    http_base = f"{parsed.scheme}://{parsed.netloc}"
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    return http_base, f"{ws_scheme}://{parsed.netloc}", None


def _relay_client(base_url: str) -> httpx.AsyncClient:
    """Factory seam for the link-envelope GET (tests swap it for an
    in-process registry app)."""
    return httpx.AsyncClient(base_url=base_url, timeout=10.0)


async def _fetch_link_envelope(http_base: str, token: str) -> dict | None:
    """Fetch untrusted public routing metadata, never an authentication pin.

    No fragment value is sent. Return None on transport/shape failure.
    """
    try:
        async with _relay_client(http_base) as client:
            resp = await client.get(f"/v1/links/{token}/envelope")
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        return None
    try:
        body = resp.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def post_invite_resolve(request: Request) -> JSONResponse:
    """Resolve public routing locally; authentication stays in the browser."""
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or set(body) != {"relay_host", "channel_token"}:
        return JSONResponse({"ok": False, "error": "only relay_host and channel_token are accepted"}, status_code=400)
    relay_host, token = body["relay_host"], body["channel_token"]
    if not isinstance(relay_host, str) or not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        return JSONResponse({"ok": False, "error": "invalid relay_host or channel_token"}, status_code=400)
    http_base, _, refused = _relay_bases(relay_host)
    if refused is not None:
        return refused
    envelope = await _fetch_link_envelope(http_base, token)
    if not envelope or envelope.get("target_type") != "org:join":
        return JSONResponse({"ok": False, "reason": "unreachable"})
    org, invite_ref = envelope.get("org"), envelope.get("invite_ref")
    if not (isinstance(org, str) and re.fullmatch(r"[0-9a-f-]{32,36}", org)
            and isinstance(invite_ref, str) and re.fullmatch(r"[0-9a-f]{64}", invite_ref)):
        return JSONResponse({"ok": False, "reason": "unreachable"})
    return JSONResponse({"ok": True, "org": org, "invite_ref": invite_ref})


async def post_unlock_maintenance_report(request: Request) -> JSONResponse:
    """Record what the unlock's maintenance pass actually did, per org.

    Serving repair and the org-key migration run in the browser, so their
    outcome has until now existed only in a console. An operator on a phone
    has no console, and a failure nobody can read is the reporting defect that
    let three organizations drift to the edge of expiry unnoticed. The browser
    posts its report here so the result is on the server, where it can be read
    without the machine that produced it.

    Diagnostic only: it carries statuses and error strings, never key
    material, and is logged rather than stored.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse(
            {"ok": False, "error": "body must be a JSON object"}, status_code=400,
        )
    logger.warning("[unlock-maintenance] %s", json.dumps(body, default=str)[:4000])
    _LAST_UNLOCK_MAINTENANCE.clear()
    _LAST_UNLOCK_MAINTENANCE.update(body)
    _LAST_UNLOCK_MAINTENANCE["received_at"] = int(time.time())
    # Vault access and the serving DNS delegate are now warm regardless of
    # which root factor proved the ceremony. Certificate convergence is one
    # factor-agnostic post-unlock action and runs outside this HTTP response.
    from tools.dashboard import service_certificate_manager

    service_certificate_manager.request_reconcile()
    return JSONResponse({"ok": True})


async def get_unlock_maintenance_report(request: Request) -> JSONResponse:
    """The most recent unlock maintenance report, or an empty object."""
    return JSONResponse(dict(_LAST_UNLOCK_MAINTENANCE))


def _service_publication_error(
    code: str, status_code: int = 400, detail: str = ""
) -> JSONResponse:
    body = {"ok": False, "error": code}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status_code)


def _service_publication_org(request: Request) -> tuple[str | None, JSONResponse | None]:
    refused = require_global_api_authority(request)
    if refused is not None:
        return None, refused
    org = organization_scope_from_request(request)
    if not isinstance(org, str) or not org:
        return None, _service_publication_error("organization_required")
    return org, None


def _publishing_session(request: Request) -> str | None:
    """The agent session an org-bound request comes from, or None.

    A session may publish and control links whose target is ITSELF without
    the operator's dashboard authority; everything else stays operator-only.
    """
    from tools.dashboard.api_auth import ApiPrincipalKind, principal_from_request

    principal = principal_from_request(request)
    if principal.global_authority:
        return None
    if principal.kind in (ApiPrincipalKind.ORG_SESSION, ApiPrincipalKind.LOCAL_SESSION) \
            and isinstance(principal.subject, str) and principal.subject:
        return principal.subject
    return None


def _service_publication_scope(request: Request) -> tuple[str | None, str | None, JSONResponse | None]:
    """``(org, session, refused)``: the operator gets ``session=None``; an
    agent session gets its own name, scoped to its organization."""
    session = _publishing_session(request)
    if session is None:
        org, refused = _service_publication_org(request)
        return org, None, refused
    org = organization_scope_from_request(request)
    if not isinstance(org, str) or not org:
        return None, None, _service_publication_error("organization_required")
    return org, session, None


def _session_owns_target(org: str, reservation_id: object, session: str) -> bool:
    """Whether the reservation's bound target is *session*'s own container on
    this machine. An unbound reservation belongs to no session."""
    from tools.dashboard import service_publication

    if not isinstance(reservation_id, str) or not reservation_id:
        return False
    member = service_publication._target_member_by_key(org, reservation_id)
    payload = getattr(member, "payload", None)
    if not isinstance(payload, dict):
        return False
    return (
        payload.get("kind", service_publication.SESSION_TARGET_KIND) == service_publication.SESSION_TARGET_KIND
        and payload.get("session_id") == session
        and payload.get("machine_id") == service_publication._read_local_machine_id()
    )


def _service_publication_owner(request: Request) -> tuple[str | None, JSONResponse | None]:
    """The operator, or the agent session the addressed link's target is."""
    org, session, refused = _service_publication_scope(request)
    if refused is not None or session is None:
        return org, refused
    if not _session_owns_target(org, request.path_params.get("reservation_id"), session):
        return None, _service_publication_error(
            "not_this_sessions_link", 403,
            "a session may control only links whose target is that session",
        )
    return org, None


async def get_service_reservations(request: Request) -> JSONResponse:
    org, _session, refused = _service_publication_scope(request)
    if refused is not None:
        return refused
    from tools.dashboard import service_publication

    return JSONResponse({"reservations": service_publication.list_reservations(org)})


def _not_registered(org: str) -> str | None:
    """What to do first when *org* isn't registered with auto.network, or
    None. A registration that can't be read is no reason to refuse."""
    from tools.dashboard import link_operations

    try:
        link_operations._binding_or_refuse(org)
    except link_operations.LinkOperationError as exc:
        return (exc.detail or exc.code) if exc.code == link_operations.NOT_REGISTERED else None
    return None


async def _open_publication_approval(request: Request, org: str, session: str,
                                     plan, body: dict) -> JSONResponse:
    """The session's change needs the operator: prove its port is live (as
    the immediate path does, before anything is written), open the Central
    approval for exactly this request, and answer 202 with its id. The
    session polls GET /api/approvals/<id>?wait= for the result."""
    from tools.dashboard import attention_routes, service_publication
    from tools.dashboard.api_auth import principal_from_request
    from tools.dashboard.approval_service import ApprovalServiceError

    # Said before anybody is asked for a yes: without the registration the
    # address leads nowhere. The same words as for a share link.
    unregistered = await asyncio.to_thread(_not_registered, org)
    if unregistered is not None:
        return _service_publication_error("not_registered", 409, unregistered)
    try:
        await service_publication._validated_live_target(org, session, plan.port)
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    desk = attention_routes.approval_runtime().serve_publish_desk
    try:
        approval_id = await asyncio.to_thread(
            desk.open, principal_from_request(request), {**body, "org_slug": org})
    except ApprovalServiceError as exc:
        if exc.code == "invalid_request":
            return _service_publication_error(
                "invalid_request", 400, getattr(exc, "public_detail", None) or "")
        return _service_publication_error("approval_unavailable", 503)
    return JSONResponse({
        "ok": False, "error": "approval_required", "approval_id": approval_id,
        "change": plan.change, "origin": plan.origin,
        "detail": f"the operator must approve publishing {plan.origin} to port "
                  f"{plan.port} ({plan.access_mode}); poll GET /api/approvals/"
                  f"{approval_id}?wait=60 for the result",
    }, status_code=202)


async def _reserve_for_session(request: Request, org: str, session: str, body: dict) -> JSONResponse:
    from tools.dashboard import serve_publish_central, service_publication

    try:
        # Creating a link, pointing an existing one elsewhere, or widening its
        # access is the operator's decision (serve_publish_central); a change
        # to a link already bound to this session is made here and now.
        plan = await asyncio.to_thread(
            serve_publish_central.plan_publication, org, session, body.get("app_label"),
            body.get("zone"), body.get("port"), body.get("access_mode"))
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    if plan.needs_approval:
        return await _open_publication_approval(request, org, session, plan, body)
    try:
        projection, created = await asyncio.to_thread(
            service_publication.reserve_origin, org, plan.app_label, plan.zone)
        target, _bound = await service_publication.bind_service_target(
            org, projection["reservation_id"], session, plan.port, access_mode=plan.access_mode)
        if projection.get("state") != "active":
            projection, _changed = service_publication.transition_reservation(
                org, projection["reservation_id"], "active")
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    await _reconcile_serving_after_publication(org)
    return JSONResponse({"reservation": projection, "target": target},
                        status_code=201 if created else 200)


async def post_service_reservation(request: Request) -> JSONResponse:
    org, session, refused = _service_publication_scope(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return _service_publication_error("invalid_json")
    if not isinstance(body, dict):
        return _service_publication_error("invalid_json")
    if session is not None:
        # An agent session reserves and binds its own link in one call, so no
        # unbound reservation exists that another session could claim.
        if not {"app_label", "port"} <= set(body) <= {"app_label", "zone", "port", "access_mode"}:
            return _service_publication_error("unknown_fields")
        return await _reserve_for_session(request, org, session, body)
    if not {"app_label"} <= set(body) <= {"app_label", "zone"}:
        return _service_publication_error("unknown_fields")
    from tools.dashboard import service_publication

    zone = body.get("zone")
    if "zone" in body and zone is not None:
        try:
            zone = service_publication.validate_zone(zone)
        except ValueError as exc:
            return _service_publication_error("zone_invalid", 400, str(exc))
    try:
        # reserve_origin opens the org ledger: off the event loop (auto-kd6tl).
        projection, created = await asyncio.to_thread(
            service_publication.reserve_origin, org, body.get("app_label"), zone
        )
    except ValueError:
        return _service_publication_error("invalid_app_label")
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    return JSONResponse(
        {"reservation": projection}, status_code=201 if created else 200
    )


async def get_serve_zones(request: Request) -> JSONResponse:
    org, refused = _service_publication_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import service_publication

    return JSONResponse({"zones": service_publication.list_zones(org)})


async def post_serve_zone(request: Request) -> JSONResponse:
    """Claim an organization-owned delegated zone. The registry verifies the
    parent's delegation and binding over the org's serving tunnel; a row is
    recorded only on its verdict."""
    org, refused = _service_publication_org(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return _service_publication_error("invalid_json")
    if not isinstance(body, dict):
        return _service_publication_error("invalid_json")
    if not {"zone"} <= set(body) <= {"zone", "binding_kind"}:
        return _service_publication_error("unknown_fields")
    from tools.dashboard import service_publication

    # The token binding is the standard: one set of NS records carries the
    # organization id. parent-txt remains accepted for zones bound that way.
    binding_kind = body.get("binding_kind", "ns-token")
    try:
        projection, created = await asyncio.to_thread(
            service_publication.claim_zone, org, body.get("zone"), binding_kind
        )
    except ValueError as exc:
        return _service_publication_error("zone_invalid", 400, str(exc))
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    return JSONResponse({"zone": projection}, status_code=201 if created else 200)


async def delete_serve_zone(request: Request) -> Response:
    org, refused = _service_publication_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import service_publication

    try:
        projection = await asyncio.to_thread(
            service_publication.release_zone, org, request.path_params.get("zone", "")
        )
    except ValueError as exc:
        return _service_publication_error("zone_invalid", 400, str(exc))
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    return JSONResponse({"zone": projection})


async def put_service_reservation_state(request: Request) -> JSONResponse:
    org, refused = _service_publication_owner(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return _service_publication_error("invalid_json")
    if not isinstance(body, dict):
        return _service_publication_error("invalid_json")
    if set(body) != {"state"}:
        return _service_publication_error("unknown_fields")
    state = body.get("state")
    if state not in {"active", "paused", "released"}:
        return _service_publication_error("invalid_state")
    from tools.dashboard import service_publication

    try:
        projection, _changed = service_publication.transition_reservation(
            org, request.path_params.get("reservation_id", ""), state
        )
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code)
    if state == "active":
        await _reconcile_serving_after_publication(org)
    return JSONResponse({"reservation": projection})


async def _reconcile_serving_after_publication(org: str) -> None:
    """A live publication is a reason for the scope's connector to serve:
    reconcile it now, as a kept background task so the response does not
    wait on the connector launch (link_serving_supervisor.
    reconcile_after_publication logs the outcome and never raises; the
    watchdog retries)."""
    from tools.dashboard.link_serving_supervisor import schedule_reconcile_after_publication

    schedule_reconcile_after_publication(org)


async def get_service_targets(request: Request) -> JSONResponse:
    org, _session, refused = _service_publication_scope(request)
    if refused is not None:
        return refused
    from tools.dashboard import service_publication

    return JSONResponse({"targets": service_publication.list_service_targets(org)})


def _share_platform_url(target_type: object, target_uuid: object) -> str:
    prefix = {
        "note": "/graph/",
        "design": "/design/",
        "present": "/present/",
        # Share grants still resolve through the legacy/freeform Mission store.
        # Structured Mission Control uses /mission/, but those IDs are not what
        # the current link-grant ceremony records.
        "mission": "/missions/",
    }.get(target_type, "/graph/")
    return prefix + urllib.parse.quote(str(target_uuid or ""), safe="")


async def get_published_links(request: Request) -> JSONResponse:
    """Project the selected org's durable Service and Share Settings for UI.

    This is deliberately a read model.  Namespace reservations, targets, and
    link grants remain owned by their existing schemas and lifecycle APIs.
    """
    org, _session, refused = _service_publication_scope(request)
    if refused is not None:
        return refused

    from datetime import datetime, timezone
    from tools.dashboard import link_approvals, service_publication, service_auth
    from tools.dashboard.link_channel_key import fragment_url
    from tools.dashboard.dao import dashboard_db
    from tools.graph.schemas.network_identity import (
        NETWORK_LINK_GRANT_REVISION,
        NETWORK_LINK_GRANT_SET_ID,
    )

    targets = {
        row["reservation_id"]: row
        for row in service_publication.list_service_targets(org)
    }
    publishers = service_publication.reservation_publishers(org)
    local_machine = service_publication._read_local_machine_id()
    services = []
    for reservation in service_publication.list_reservations(org):
        if reservation.get("state") == "released":
            continue
        target = targets.get(reservation["reservation_id"])
        dashboard_target = bool(target) and target.get("kind") == "dashboard"
        session = (dashboard_db.get_session(target["session_id"])
                   if target and target.get("session_id") else None)
        serving_machine = (target or {}).get("machine_id")
        services.append({
            **reservation,
            "target": target,
            "session_title": ("This dashboard" if dashboard_target else
                              (session or {}).get("label") or
                              (target or {}).get("session_id") or "Target unavailable"),
            # Who published it (rows are organization-wide) and whether the
            # hosting session is on THIS dashboard, so the card can link to
            # it here or say it lives on another member's machine.
            "publisher": publishers.get(reservation["reservation_id"]),
            "session_local": session is not None,
            # Where it is served (auto-q5xni). This read model says nothing
            # about health -- "active" is a Settings fact, not a reachable
            # link -- so the screen renders these rows instantly and then
            # asks GET /service-targets/{id}/status per row. A row whose
            # target is bound to another machine is Remote: a location
            # badge the status probe honours by using the public HEAD only.
            "serving_machine": serving_machine,
            "remote": bool(serving_machine) and serving_machine != local_machine,
        })
        if dashboard_target:
            # No session hosts it; it is local exactly when this machine serves it.
            services[-1]["session_local"] = serving_machine == local_machine

    shares = []
    now = datetime.now(timezone.utc)
    for member in settings_ops.read_owned_set(
        NETWORK_LINK_GRANT_SET_ID,
        org=org,
        target_revision=NETWORK_LINK_GRANT_REVISION,
    ).members:
        payload = member.payload
        if not isinstance(payload, dict) or payload.get("target_type") in {
            "org:join", "fleet:join", "file",
        }:
            continue
        if not link_approvals.is_published_grant(payload):
            continue  # in flight, or left by a failed publish: no link yet
        # Resolving a target may open the org ledger: off the event loop
        # (auto-kd6tl).
        resolved = await asyncio.to_thread(
            link_approvals._resolve_target,
            payload.get("target_type", ""), payload.get("target_uuid", ""), org,
        )
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        expires_at = None
        ttl = meta.get("ttl")
        try:
            issued = datetime.fromisoformat(payload["issued_at"].replace("Z", "+00:00"))
            if type(ttl) is int and ttl > 0:
                expires_at = int((issued.timestamp() + ttl))
        except (KeyError, TypeError, ValueError):
            expires_at = None
        shares.append({
            "token": payload.get("token"),
            "target_uuid": payload.get("target_uuid"),
            "type": payload.get("target_type"),
            "title": resolved.get("title") or payload.get("target_uuid"),
            "description": meta.get("label") or "",
            "url": (fragment_url(payload["url"], payload["channel_pub"])
                    if payload.get("channel_pub") else payload.get("url")),
            "platform_url": _share_platform_url(
                payload.get("target_type"), payload.get("target_uuid")
            ),
            "issued_at": payload.get("issued_at"),
            "expires_at": expires_at,
            "expired": expires_at is not None and expires_at <= int(now.timestamp()),
        })

    from tools.dashboard import service_certificate_manager
    certificate_states = [
        state for state in service_certificate_manager.certificate_states()
        if state.get("org") == org and state.get("state") != "current"
    ]
    warning = None
    if certificate_states and services:
        state = certificate_states[0]
        warning = state.get("reason") or "A Service certificate needs attention."

    zones = [
        row for row in service_publication.list_zones(org) if row.get("state") == "active"
    ]
    persona_domain = None
    try:
        persona_pub, display_name = await asyncio.to_thread(
            service_publication._persona_for_org, org
        )
        persona_domain = (
            service_publication.bound_persona_label(org, persona_pub)
            or service_publication.normalize_persona_label(display_name, persona_pub)
        ) + ".serve.auto.network"
    except Exception:
        persona_domain = None
    binding, _binding_error = link_approvals._load_binding(org)
    return JSONResponse({
        "services": services,
        "shares": shares,
        "service_warning": warning,
        # Where a Service may be published: the persona's serve.auto.network
        # apex plus every zone this organization has claimed.
        "zones": zones,
        "persona_domain": persona_domain,
        # The parent-zone TXT binding value a custom domain must carry.
        "org_uuid": (binding or {}).get("org_uuid"),
        "authentication": service_auth.configuration(org),
    })


async def put_service_auth(request: Request) -> JSONResponse:
    org, refused = _service_publication_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import service_auth, service_publication
    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) - {"provider", "issuer", "client_id", "client_secret", "default_access"}:
            return _service_publication_error("unknown_fields")
        return JSONResponse({"authentication": service_auth.save_config(org, body)})
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code)
    except ValueError as exc:
        return _service_publication_error("invalid_configuration", 400, str(exc))


async def get_service_gateway(request: Request) -> JSONResponse:
    _org, refused = _service_publication_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import web_gateway_supervisor

    return JSONResponse({"gateway": web_gateway_supervisor.status()})


async def put_service_target(request: Request) -> JSONResponse:
    # A session may re-point only its own link, and only at itself.
    org, refused = _service_publication_owner(request)
    if refused is not None:
        return refused
    session = _publishing_session(request)
    try:
        body = await request.json()
    except Exception:
        return _service_publication_error("invalid_json")
    if not isinstance(body, dict):
        return _service_publication_error("invalid_json")
    from tools.dashboard import service_publication

    # {session_id, port[, access_mode]} binds a session container, as before;
    # {kind: "dashboard"[, port][, access_mode]} binds this node's own dashboard
    # on its plain-HTTP listener (port defaults to 8081). Nothing else.
    kind = body.get("kind", service_publication.SESSION_TARGET_KIND)
    if kind not in service_publication.TARGET_KINDS:
        return _service_publication_error("invalid_kind")
    if kind == service_publication.DASHBOARD_TARGET_KIND:
        required, allowed = {"kind"}, {"kind", "port", "access_mode"}
        port = body.get("port", service_publication.DASHBOARD_TARGET_DEFAULT_PORT)
    else:
        required, allowed = {"session_id", "port"}, {"kind", "session_id", "port", "access_mode"}
        port = body.get("port")
    if not required <= set(body) <= allowed:
        return _service_publication_error("unknown_fields")
    if session is not None and (kind != service_publication.SESSION_TARGET_KIND
                                or body.get("session_id") != session):
        return _service_publication_error(
            "not_this_sessions_link", 403, "a session may bind a link only to itself")
    if session is not None:
        # Its own link: another port or wider access is the operator's call.
        from tools.dashboard import serve_publish_central

        try:
            plan = await asyncio.to_thread(
                serve_publish_central.plan_for_reservation, org, session,
                request.path_params.get("reservation_id", ""), port, body.get("access_mode"))
        except service_publication.ServicePublicationError as exc:
            return _service_publication_error(exc.code, exc.status_code, exc.detail)
        if plan.needs_approval:
            approval_body = {"app_label": plan.app_label, "port": plan.port,
                             "reservation_id": plan.reservation_id}
            if "access_mode" in body:
                approval_body["access_mode"] = body["access_mode"]
            return await _open_publication_approval(request, org, session, plan, approval_body)

    try:
        projection, created = await service_publication.bind_service_target(
            org,
            request.path_params.get("reservation_id", ""),
            body.get("session_id"),
            port,
            kind=kind,
            **({"access_mode": body["access_mode"]} if "access_mode" in body else {}),
        )
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code)
    await _reconcile_serving_after_publication(org)
    return JSONResponse(
        {"target": projection}, status_code=201 if created else 200
    )


async def delete_service_target(request: Request) -> Response:
    org, refused = _service_publication_owner(request)
    if refused is not None:
        return refused
    if await request.body():
        return _service_publication_error("unknown_fields")
    from tools.dashboard import service_publication

    try:
        service_publication.unbind_service_target(
            org, request.path_params.get("reservation_id", "")
        )
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code)
    return Response(status_code=204)


async def check_service_target(request: Request) -> JSONResponse:
    org, refused = _service_publication_owner(request)
    if refused is not None:
        return refused
    from tools.dashboard import service_publication

    try:
        descriptor = await service_publication.resolve_service_target(
            org, request.path_params.get("reservation_id", "")
        )
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code)
    # Refresh re-checks the TARGET; force a gateway reload too so a stale
    # gateway/connection binding is rebuilt — a plain re-check never touched the
    # gateway, which is why "Refresh says Live" could not clear a serve-gateway
    # 502 (graph note ce276e04-7e2). Best-effort: a reload failure must not fail
    # the refresh the operator asked for.
    try:
        from tools.dashboard import web_gateway_supervisor
        await web_gateway_supervisor.request_reload()
    except Exception:
        pass
    return JSONResponse(
        {
            "ok": True,
            "target": {
                "reservation_id": request.path_params["reservation_id"],
                "kind": descriptor.kind,
                "session_id": descriptor.session_id,
                "port": descriptor.port,
                "checked_at": descriptor.checked_at,
                "expires_at": descriptor.expires_at,
            },
        }
    )


async def get_service_target_status(request: Request) -> JSONResponse:
    """Read-only per-link status (auto-q5xni): the four-word verdict plus
    the seven serve-path stages for a local link, the public HEAD alone for
    a remote one. Never mutates connector, relay, or Settings state."""
    org, refused = _service_publication_owner(request)
    if refused is not None:
        return refused
    from tools.dashboard import service_publication, service_status

    try:
        result = await service_status.service_status(
            org, request.path_params.get("reservation_id", "")
        )
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    return JSONResponse({"ok": True, "status": result})


async def post_service_target_refresh(request: Request) -> JSONResponse:
    """Mutating (auto-q5xni): re-establish and verify the whole serve path
    for one local link and re-declare its machine pin, reporting each
    stage. Takes no body."""
    org, refused = _service_publication_owner(request)
    if refused is not None:
        return refused
    if await request.body():
        return _service_publication_error("unknown_fields")
    from tools.dashboard import service_publication, service_status

    try:
        result = await service_status.refresh_service(
            org, request.path_params.get("reservation_id", "")
        )
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    return JSONResponse({"ok": True, "status": result})


async def get_remote_access_label_check(request: Request) -> JSONResponse:
    """The onboarding label question's live check (F6): well-formed, not a
    look-alike of the platform, a reserved name or the operator's own labels.
    Local only; the persona digest suffix makes labels unique per persona.
    Scoped like the publish call it validates (_remote_access_org): onboarding
    asks before any organization exists, so no selection means personal."""
    org, refused = _remote_access_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import remote_access

    app_label = request.query_params.get("app_label")
    if app_label is not None:
        # The machine piece of the address (its first label).
        from tools.dashboard import service_publication

        try:
            checked = service_publication.validate_app_label(app_label)
            answer = {"label": checked, "ok": True, "code": ""}
        except ValueError:
            answer = {"label": app_label, "ok": False, "code": "invalid_app_label"}
        return JSONResponse({"ok": True, "app_label": answer},
                            headers={"Cache-Control": "no-store"})
    label = request.query_params.get("label")
    if label is None or label == "":
        # No candidate: just whether this persona already has its permanent label.
        try:
            bound = remote_access.bound_slug(org)
        except remote_access.LabelCheckUnavailable:
            return JSONResponse({"ok": False, "error": "unavailable"}, status_code=503,
                                headers={"Cache-Control": "no-store"})
        return JSONResponse({"ok": True, "bound": bool(bound), "bound_label": bound},
                            headers={"Cache-Control": "no-store"})
    result = remote_access.check_label(org, label)
    return JSONResponse({"ok": True, "label": result.as_dict()},
                        headers={"Cache-Control": "no-store"})


def _remote_access_org(request: Request) -> tuple[str | None, JSONResponse | None]:
    """Operator authority; the organization selection when one was made, else
    the personal scope (the default publisher: onboarding's publish call
    arrives before any organization exists)."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return None, refused
    from tools.dashboard import remote_access

    org = organization_scope_from_request(request)
    return (org if isinstance(org, str) and org else remote_access.DEFAULT_PUBLISHER), None


async def get_remote_access_name(request: Request) -> JSONResponse:
    """The person's own name on the network (own_name.py). Without ``name``:
    ``{domain, domains, state: not_asked|ready|unknown, suggested, mine}``,
    ``suggested`` made from ``for``, the person's name, and ``machine``, this computer's; with it whether that one
    can be had under ``domain`` (the first of them when it isn't said): ``{name, domain, address, state:
    free|yours|taken|refused|not_asked|unknown, reason, mine}``. Always 200.
    ``not_asked``: before the person's yes to the network."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    from tools.dashboard import own_name

    from tools.dashboard.service_publication import ServicePublicationError

    asked = request.query_params
    try:
        answer = await asyncio.to_thread(*(
            (own_name.check, asked["name"], asked.get("domain")) if asked.get("name")
            else (own_name.state, asked.get("for"))))
        if not asked.get("name"):
            from tools.dashboard import remote_access

            answer = {**answer, "machine": await asyncio.to_thread(remote_access.default_machine_label)}
    except ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


async def post_remote_access_own_domain(request: Request) -> JSONResponse:
    """``{domain}``: the two DNS records that hand it to the network, and
    whether they are there (own_domain.py). Asked again by the page until then."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    from tools.dashboard import own_domain
    from tools.dashboard.service_publication import ServicePublicationError

    try:
        body = await request.json()
    except Exception:
        return _service_publication_error("invalid_json")
    if not isinstance(body, dict) or set(body) != {"domain"}:
        return _service_publication_error("unknown_fields")
    try:
        answer = await asyncio.to_thread(own_domain.look, body["domain"])
    except ValueError as exc:
        return _service_publication_error("zone_invalid", 400, str(exc))
    except ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


async def post_remote_access_publish(request: Request) -> JSONResponse:
    """One call performs the whole publish (graph://c9d72ea4-feb §10):
    {mode, app_label?}. Idempotent; returns the recorded row."""
    org, refused = _remote_access_org(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return _service_publication_error("invalid_json")
    if not isinstance(body, dict) or not {"mode"} <= set(body) <= {
            "mode", "app_label", "label", "origin", "name", "domain", "own_domain"}:
        return _service_publication_error("unknown_fields")
    if "domain" in body and "name" not in body:
        return _service_publication_error("unknown_fields")
    if "origin" in body and body.get("mode") != "tailscale":
        return _service_publication_error("unknown_fields")
    if ("name" in body or "own_domain" in body) and body.get("mode") != "autonomy" \
            or "name" in body and "own_domain" in body:
        return _service_publication_error("unknown_fields")
    from tools.dashboard import remote_access, service_publication

    # A publish is a local-listener operation: through the published relay
    # route it is refused outright, like enrollment/open (reviewer).
    recorded = remote_access.current() or {}
    if remote_access.request_came_through_gateway(request.headers, recorded.get("origin")
                                                  if recorded.get("mode") == "autonomy" else None):
        return _service_publication_error("through_gateway", 403)
    # The origin the operator reached the dashboard on: recorded for the local
    # and Tailscale modes, taken from the request itself (never from the body)
    # and validated per mode by remote_access.validate_request_origin.
    request_origin = (f"{request.url.scheme}://{request.headers['host']}"
                      if request.headers.get("host") else None)
    try:
        row = await remote_access.publish(
            body.get("mode"), org=org, app_label=body.get("app_label"), label=body.get("label"),
            request_origin=request_origin, origin=body.get("origin"), name=body.get("name"),
            domain=body.get("domain"), own_domain=body.get("own_domain"))
    except service_publication.ServicePublicationError as exc:
        return _service_publication_error(exc.code, exc.status_code, exc.detail)
    except ValueError:
        return _service_publication_error("invalid_app_label")
    return JSONResponse({"ok": True, "remote_access": row}, headers={"Cache-Control": "no-store"})


def _remote_access_through_gateway(request: Request) -> JSONResponse | None:
    """Re-open, close, revoke and the mode switch are local-listener or
    fleet-peer operations: through the published relay route they are
    refused outright (graph://c9d72ea4-feb §10)."""
    from tools.dashboard import remote_access

    recorded = remote_access.current() or {}
    if remote_access.request_came_through_gateway(request.headers, recorded.get("origin")
                                                  if recorded.get("mode") == "autonomy" else None):
        return _service_publication_error("through_gateway", 403)
    return None


def _remote_access_machine(request: Request, body: dict | None = None) -> tuple[str | None, JSONResponse | None]:
    """The machine a remote-access request is about: ``machine`` in the query
    (GET/DELETE) or the body (POST) names another active fleet machine, whose
    dashboard runs this same route through the remote API (auto-fnj20,
    graph://9642ab99-bae T5a). Returns (machine_pub, None) for a peer,
    (None, None) for this machine, and a refusal for a machine this fleet
    does not know."""
    from tools.dashboard import session_control_client

    if request.scope.get(remote_api.SCOPE_KEY) is not None:
        # Arrived through the remote API: it was addressed to this machine.
        return None, None
    machine = (body or {}).get("machine") if isinstance(body, dict) else None
    if machine is None:
        machine = request.query_params.get("machine")
    if not machine:
        return None, None
    if not isinstance(machine, str):
        return None, _service_publication_error("unknown_fields")
    local = _is_this_machine(machine)
    if local is None:
        return None, _service_publication_error("unknown_machine", 404)
    return (None if local else session_control_client.resolve_machine(machine)), None


def _is_this_machine(machine: str | None) -> bool | None:
    """True when *machine* names this machine, False when it names another
    active fleet machine, None when it names nothing this fleet knows."""
    from tools.dashboard import session_control_client, session_presence

    if not machine:
        return True
    local = session_presence.local_machine()
    if local is not None and machine == local.machine_pub:
        return True
    pub = session_control_client.resolve_machine(machine)
    if pub is None:
        return None
    return local is not None and pub == local.machine_pub


async def _forwarded(request: Request, machine_pub: str) -> Response:
    """Run this same route on the fleet machine *machine_pub* through the
    remote API. The request still names that machine, which there is the
    machine itself, so its dashboard performs the operation; it decides on
    the machine the handshake proved, never a body field."""
    from tools.dashboard import remote_api

    return await remote_api.forward(request, (remote_api.FLEET, machine_pub))


def _opener(request: Request) -> str:
    """Who opened an enrollment: the fleet machine the remote API's
    handshake proved, else the local operator."""
    from tools.dashboard.api_auth import ApiPrincipalKind

    principal = principal_from_request(request)
    if principal.kind is ApiPrincipalKind.REMOTE_MACHINE:
        return f"fleet:{(principal.subject or '')[:12]}"
    return str(getattr(principal, "subject", None) or "operator")


@remote_api.remote("fleet")
async def post_remote_access_enrollment_open(request: Request) -> JSONResponse:
    """POST /api/network/remote-access/enrollment/open — mint a fresh one-time
    gate enrollment token (F3/F4): operator authority, never through the
    gated route. Returns {enrollment_url, expires_at}."""
    _org, refused = _remote_access_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import passkey_gate, remote_access

    refused = _remote_access_through_gateway(request)
    if refused is not None:
        return refused
    body = await _optional_json(request)
    machine, refused = _remote_access_machine(request, body)
    if refused is not None:
        return refused
    if machine is not None:
        return await _forwarded(request, machine)
    recorded = remote_access.current() or {}
    if recorded.get("mode") != "autonomy":
        return _service_publication_error("not_published", 409)
    minted = await asyncio.to_thread(passkey_gate.open_enrollment, opened_by=_opener(request))
    return JSONResponse({
        "ok": True,
        "enrollment_url": f"{recorded['origin']}/oauth2/enroll?token={minted['token']}",
        "expires_at": minted["expires_at"],
    })


@remote_api.remote("fleet")
async def post_remote_access_enrollment_close(request: Request) -> JSONResponse:
    _org, refused = _remote_access_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import passkey_gate

    refused = _remote_access_through_gateway(request)
    if refused is not None:
        return refused
    machine, refused = _remote_access_machine(request, await _optional_json(request))
    if refused is not None:
        return refused
    if machine is not None:
        return await _forwarded(request, machine)
    await asyncio.to_thread(passkey_gate.close_enrollment)
    return JSONResponse({"ok": True})


async def _optional_json(request: Request) -> dict | None:
    """A POST body when one was sent; the enrollment routes take none or
    ``{machine}``."""
    raw = await request.body()
    if not raw:
        return None
    try:
        body = json.loads(raw)
    except Exception:
        return None
    return body if isinstance(body, dict) else None


@remote_api.remote("fleet")
async def delete_remote_access_gate_passkey(request: Request) -> JSONResponse:
    """DELETE /api/network/remote-access/gate/passkeys/{credential_id} —
    revoke one gate passkey (U4): operator authority, never through the
    gated route; the gate's cookie key rotates with it so every existing
    gate session is refused from the next request. ``?machine=`` performs
    it on another fleet machine."""
    _org, refused = _remote_access_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import passkey_gate

    refused = _remote_access_through_gateway(request)
    if refused is not None:
        return refused
    credential_id = request.path_params.get("credential_id") or ""
    machine, refused = _remote_access_machine(request)
    if refused is not None:
        return refused
    if machine is not None:
        return await _forwarded(request, machine)
    try:
        saved = await asyncio.to_thread(passkey_gate.revoke_credential, credential_id)
    except passkey_gate.GateRefusal as exc:
        return _service_publication_error(exc.code, exc.status)
    except Exception:  # noqa: BLE001 - not done: the passkey is still listed, and it can be tried again
        logger.warning("a gate passkey could not be removed", exc_info=True)
        return _service_publication_error("passkey_not_removed", 503)
    return JSONResponse({"ok": True, "enrolled": len(saved.get("credentials") or [])},
                        headers={"Cache-Control": "no-store"})


def _gate_helper_refused(request: Request) -> JSONResponse | None:
    """The gate helper's callbacks: only the helper's own scoped service
    token (minted by passkey_gate.helper_secret, materialized into its
    runtime directory) may call them."""
    from tools.dashboard import passkey_gate

    if not passkey_gate.helper_authorized(request):
        return JSONResponse({"ok": False, "error": "helper_unauthorized"}, status_code=403)
    return None


async def post_remote_access_gate_registered(request: Request) -> JSONResponse:
    """POST /api/network/remote-access/gate/registered — the helper verified a
    registration under the open token: record it, close enrollment."""
    refused = _gate_helper_refused(request)
    if refused is not None:
        return refused
    from tools.dashboard import passkey_gate

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
    try:
        saved = await asyncio.to_thread(passkey_gate.register_credential, body if isinstance(body, dict) else {})
    except passkey_gate.GateRefusal as exc:
        return JSONResponse({"ok": False, "error": exc.code}, status_code=exc.status)
    if saved.get("pending"):
        # A first use without a token: held until the operator decides in Central.
        return JSONResponse({"ok": True, "pending": True, "approval_id": saved["approval_id"]})
    return JSONResponse({"ok": True, "enrolled": len(saved.get("credentials") or [])})


async def post_remote_access_gate_sign_count(request: Request) -> JSONResponse:
    refused = _gate_helper_refused(request)
    if refused is not None:
        return refused
    from tools.dashboard import passkey_gate

    try:
        body = await request.json()
        credential_id, sign_count = str(body["credential_id"]), int(body["sign_count"])
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
    await asyncio.to_thread(passkey_gate.update_sign_count, credential_id, sign_count)
    return JSONResponse({"ok": True})


#: Sign-in methods a handoff may continue (a human's own session; never a
#: bearer or a service principal).
_HANDOFF_METHODS = frozenset({"bootstrap", "password", "passkey"})


async def post_remote_access_handoff(request: Request) -> JSONResponse:
    """POST /api/network/remote-access/handoff — carry this signed-in session
    to the published address (tools/dashboard/session_handoff.py): returns
    the URL to open, ``<origin>/oauth2/handoff#t=<token>``, single use, ten
    minutes. Minted at the moment of navigation; asking again mints anew."""
    from tools.dashboard import remote_access, session_handoff, unlock_routes

    session = unlock_routes.session_from_request(request)
    if session is None or session.get("method") not in _HANDOFF_METHODS:
        return JSONResponse({"ok": False, "error": "sign_in_required"}, status_code=401)
    recorded = remote_access.current() or {}
    origin = recorded.get("origin")
    if recorded.get("mode") != "autonomy" or not isinstance(origin, str) or not origin:
        return _service_publication_error("not_published", 409)
    try:
        body = await request.json() if await request.body() else {}
    except ValueError:
        return _service_publication_error("invalid_json", 400)
    if body not in ({}, {"sign_in": False}):
        return _service_publication_error("unknown_fields", 400)
    minted = session_handoff.mint(origin, method=session["method"], sign_in=not body,
                                  session_expires_at=int(session["exp"]))
    logger.info("session handoff minted for %s", origin)
    return JSONResponse({"ok": True, "url": minted["url"], "expires_at": minted["expires_at"]},
                        headers={"Cache-Control": "no-store"})


async def post_remote_access_gate_handoff(request: Request) -> JSONResponse:
    """POST /api/network/remote-access/gate/handoff — the gate helper redeems
    a handoff for the host it stands in front of: the token is burned, and
    the answer is the dashboard session cookie for the gate to set (same
    method and expiry as the session that minted it)."""
    refused = _gate_helper_refused(request)
    if refused is not None:
        return refused
    from tools.dashboard import session_handoff, unlock_routes

    try:
        body = await request.json()
        token, host = str(body["token"]), str(body["host"])
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
    redeemed = session_handoff.redeem(token, host)
    if redeemed is None:
        logger.warning("session handoff refused for %s (used, expired, or another host)", host)
        return JSONResponse({"ok": False, "error": "handoff_expired"}, status_code=403)
    if not redeemed["sign_in"]:
        logger.info("session handoff redeemed for %s, to sign in there", host)
        return JSONResponse({"ok": True, "sign_in_there": True}, headers={"Cache-Control": "no-store"})
    value = await asyncio.to_thread(
        unlock_routes.mint_session_token, redeemed["method"],
        expires_at=redeemed["session_expires_at"])
    logger.info("session handoff redeemed for %s", host)
    return JSONResponse({"ok": True, "cookie": {
        "name": unlock_routes.SESSION_COOKIE, "value": value,
        "max_age": max(0, redeemed["session_expires_at"] - int(time.time())),
    }}, headers={"Cache-Control": "no-store"})


@remote_api.remote("fleet")
async def get_remote_access_status(request: Request) -> JSONResponse:
    """The staged progress onboarding polls every few seconds. ``?stored=1``:
    only what is recorded, at once; the progress is tried from outside first,
    which can take many seconds just after somebody arrived there."""
    _org, refused = _remote_access_org(request)
    if refused is not None:
        return refused
    from tools.dashboard import remote_access

    recorded = remote_access.current() or {}
    local = not remote_access.request_came_through_gateway(
        request.headers, recorded.get("origin") if recorded.get("mode") == "autonomy" else None)
    machine, refused = _remote_access_machine(request)
    if refused is not None:
        return refused
    if machine is not None:
        if not local:
            return _service_publication_error("through_gateway", 403)
        return await _forwarded(request, machine)
    if request.query_params.get("stored") == "1":
        return JSONResponse({"ok": True, "status": await asyncio.to_thread(remote_access.stored)},
                            headers={"Cache-Control": "no-store"})
    return JSONResponse({"ok": True, "status": await remote_access.status(enrollment_link=local)},
                        headers={"Cache-Control": "no-store"})


async def get_registration_choice(request: Request) -> JSONResponse:
    """The person's auto.network registration choice and whether sign-in does
    the personal registry work (auto-m2op1)."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    from tools.dashboard import registration_choice

    return JSONResponse({"ok": True, **await asyncio.to_thread(registration_choice.state)},
                        headers={"Cache-Control": "no-store"})


async def post_registration_choice(request: Request) -> JSONResponse:
    """Record the person's answer to the registration offer: {choice:
    opted_in|declined, reason?}. Written by registry-offer.js on Confirm and
    on Continue without it; every later sign-in follows it (auto-m2op1)."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
    if not isinstance(body, dict) or not {"choice"} <= set(body) <= {"choice", "reason"}:
        return JSONResponse({"ok": False, "error": "unknown_fields"}, status_code=400)
    from tools.dashboard import registration_choice

    try:
        row = await asyncio.to_thread(registration_choice.record, body["choice"], body.get("reason"))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": "invalid_choice", "detail": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "registration_choice": row,
                         **await asyncio.to_thread(registration_choice.state)},
                        headers={"Cache-Control": "no-store"})


ROUTES = [
    Route("/api/network/registration-choice", get_registration_choice, methods=["GET"]),
    Route("/api/network/registration-choice", post_registration_choice, methods=["POST"]),
    Route("/api/network/remote-access/label/check", get_remote_access_label_check, methods=["GET"]),
    Route("/api/network/remote-access/name", get_remote_access_name, methods=["GET"]),
    Route("/api/network/remote-access/own-domain", post_remote_access_own_domain, methods=["POST"]),
    Route("/api/network/remote-access/publish", post_remote_access_publish, methods=["POST"]),
    Route("/api/network/remote-access/status", get_remote_access_status, methods=["GET"]),
    Route("/api/network/remote-access/enrollment/open", post_remote_access_enrollment_open, methods=["POST"]),
    Route("/api/network/remote-access/enrollment/close", post_remote_access_enrollment_close, methods=["POST"]),
    Route("/api/network/remote-access/gate/registered", post_remote_access_gate_registered, methods=["POST"]),
    Route("/api/network/remote-access/gate/sign-count", post_remote_access_gate_sign_count, methods=["POST"]),
    Route("/api/network/remote-access/gate/handoff", post_remote_access_gate_handoff, methods=["POST"]),
    Route("/api/network/remote-access/handoff", post_remote_access_handoff, methods=["POST"]),
    Route("/api/network/remote-access/gate/passkeys/{credential_id}", delete_remote_access_gate_passkey, methods=["DELETE"]),
    Route("/api/network/service-reservations", get_service_reservations, methods=["GET"]),
    Route("/api/network/service-reservations", post_service_reservation, methods=["POST"]),
    Route("/api/network/serve-zones", get_serve_zones, methods=["GET"]),
    Route("/api/network/serve-zones", post_serve_zone, methods=["POST"]),
    Route("/api/network/serve-zones/{zone}", delete_serve_zone, methods=["DELETE"]),
    Route(
        "/api/network/service-reservations/{reservation_id}/state",
        put_service_reservation_state,
        methods=["PUT"],
    ),
    Route("/api/network/service-targets", get_service_targets, methods=["GET"]),
    Route("/api/network/published-links", get_published_links, methods=["GET"]),
    Route("/api/network/service-auth", put_service_auth, methods=["PUT"]),
    Route("/api/network/service-gateway", get_service_gateway, methods=["GET"]),
    Route(
        "/api/network/service-targets/{reservation_id}",
        put_service_target,
        methods=["PUT"],
    ),
    Route(
        "/api/network/service-targets/{reservation_id}",
        delete_service_target,
        methods=["DELETE"],
    ),
    Route(
        "/api/network/service-targets/{reservation_id}/check",
        check_service_target,
        methods=["POST"],
    ),
    Route(
        "/api/network/service-targets/{reservation_id}/status",
        get_service_target_status,
        methods=["GET"],
    ),
    Route(
        "/api/network/service-targets/{reservation_id}/refresh",
        post_service_target_refresh,
        methods=["POST"],
    ),
    Route("/api/network/org-key", get_org_key, methods=["GET"]),
    Route("/api/network/org-key/sealed", post_sealed_org_key, methods=["POST"]),
    Route("/api/network/binding", get_binding, methods=["GET"]),
    Route("/api/network/registry", get_registry, methods=["GET"]),
    Route("/api/network/ledger/found", post_ledger_found, methods=["POST"]),
    Route("/api/network/ledger/heads", get_ledger_heads, methods=["GET"]),
    Route("/api/network/ledger/delegate", post_ledger_delegate, methods=["POST"]),
    Route("/api/network/ledger/invite", post_ledger_invite, methods=["POST"]),
    Route("/api/network/ledger/revoke", post_ledger_revoke, methods=["POST"]),
    Route("/api/network/ledger/invite/bearer", post_ledger_invite_bearer, methods=["POST"]),
    Route("/api/network/ledger/role-define", post_ledger_role_define, methods=["POST"]),
    Route("/api/network/ledger/role-grant", post_ledger_role_grant, methods=["POST"]),
    Route("/api/network/ledger/role-revoke", post_ledger_role_revoke, methods=["POST"]),
    Route("/api/network/ledger/claim", post_ledger_claim, methods=["POST"]),
    Route("/api/network/ledger/admission", post_ledger_admission, methods=["POST"]),
    Route("/api/network/join/outcome", post_join_outcome, methods=["POST"]),
    Route("/api/network/join/workspace-access", join_workspace_access, methods=["GET", "PUT"]),
    Route("/api/network/membership-checkpoint/adopt", post_membership_checkpoint_adopt, methods=["POST"]),
    Route(
        "/api/network/ledger/claim/context",
        get_ledger_claim_context,
        methods=["GET"],
    ),
    Route("/api/network/ledger/claim/{claim_key}", get_ledger_claim, methods=["GET"]),
    Route(
        "/api/network/ledger/claim/{claim_key}/approval",
        post_ledger_claim_approval,
        methods=["POST"],
    ),
    Route("/api/network/invite/email", post_invite_email, methods=["POST"]),
    Route("/api/network/invite/resolve", post_invite_resolve, methods=["POST"]),
    Route("/api/network/register", post_register, methods=["POST"]),
    Route("/api/network/renew", post_renew, methods=["POST"]),
    Route("/api/network/org-recovery-key", post_org_recovery_key, methods=["POST"]),
    Route("/api/network/serve-cert", get_serve_cert_status, methods=["GET"]),
    Route("/api/network/unlock-report", get_unlock_maintenance_report),
    Route("/api/network/unlock-report", post_unlock_maintenance_report, methods=["POST"]),
    Route("/api/network/serve-cert", post_serve_cert, methods=["POST"]),
    # The sign-on hook GETs the DECISION at .../decision (network-signon.mjs
    # _publishMembershipCheckpoint). The bare GET is kept as a back-compat
    # alias; the POST submit shares the bare path. A path mismatch here 404s
    # into a silent 'unavailable' no-op, so it is asserted in
    # test_membership_checkpoint_routes against the JS's literal path.
    Route("/api/network/unlock-plan", get_unlock_plan, methods=["GET"]),
    Route("/api/network/membership-checkpoint/decision",
          get_membership_checkpoint_decision, methods=["GET"]),
    Route("/api/network/membership-checkpoint",
          get_membership_checkpoint_decision, methods=["GET"]),
    Route("/api/network/membership-checkpoint",
          post_membership_checkpoint, methods=["POST"]),
    Route("/api/network/revocations", post_revocation, methods=["POST"]),
]
