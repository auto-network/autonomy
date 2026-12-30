"""Personal identity + passkey enrollment routes — the onboarding server side.

Backs the "Get started" flow in ``static/js/network-onboarding.js``
(model notes ``graph://53f65f2f-d73`` two-gate matrix, ``graph://
80ef5131-9f0`` fail-open-then-enforce, mockup design d49be06b). This
module is ENROLLMENT ONLY: it creates state; the sign-in gate that
enforces it lives in :mod:`unlock_routes` (passkey assert + password
unlock + the HumanGateMiddleware). Two touch points back: a successful
``POST /api/identity/personal`` mints the BOOTSTRAP session (the
enrolling browser must survive the gate turning itself on mid-flow),
and both write paths bust the gate's enrollment cache.

* ``GET  /api/identity/status`` — what exists: personal identity
  (public metadata only), enrolled passkeys, and whether onboarding is
  still needed (no personal identity OR no passkey — the activation
  condition, true for accounts that predate the identity system: running
  the flow ADDS identity on top of existing data).
* ``GET/POST /api/identity/personal`` — the PERSONAL root key, distinct
  from the org key (``/api/network/org-key``). Same I1 discipline: the
  server stores and serves the password-encrypted armor only; the
  canonical-armor check lives in the ``autonomy.identity.personal``
  schema so every write path shares it. Refuses overwrite (409) — one
  personal root per person; replacing it is a recovery concern.
* ``POST /api/identity/passkey/register-options`` — mints WebAuthn
  registration options (py_webauthn). The RP ID is derived from the
  REQUEST host, so the same dashboard enrolls working passkeys on both
  ``localhost`` and its ``.ts.net`` name (passkeys are domain-bound).
  The challenge + RP ID + origin are frozen server-side per ceremony;
  the verify step accepts only what this step pinned.
* ``POST /api/identity/passkey/register`` — verifies the authenticator's
  attestation response against the pinned challenge/origin/RP ID and
  stores the credential (``autonomy.identity.passkey``, keyed by
  credential id — one row per enrolled device/install). Ceremony
  binding (Codex validation): the completion request must arrive on the
  SAME host that minted the options, and minting new options
  invalidates prior pending ceremonies for the same personal identity + RP ID.
  Tested rejections: unknown/expired/replayed/superseded challenge,
  cross-host completion, origin or RP ID mismatch, duplicate
  credential, malformed attestation.

The pending-challenge store is in-process (the dashboard runs as one
uvicorn process); a restart mid-ceremony just means re-requesting
options, which the browser flow does anyway.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import uuid
import tempfile
import time

_LOG = logging.getLogger("autonomy.dashboard.identity")

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.graph import settings_ops
from tools.dashboard import api_auth, first_setup, store_saves, unfinished_setup
from tools.dashboard.network_routes import _mock_mode
from tools.dashboard import personal_profile
from tools.dashboard.personal_profile import personal_identity_member
# Importing registers the autonomy.identity.* Setting schemas.
from tools.graph.schemas.personal_identity import (  # noqa: F401
    FACTOR_METADATA_REVISION,
    FACTOR_METADATA_SET_ID,
    FACTOR_RECIPIENT_METADATA_REVISION,
    FACTOR_RECIPIENT_METADATA_SET_ID,
    PASSKEY_REVISION,
    PASSKEY_SET_ID,
    PASSKEY_TRANSPORTS,
    PERSONAL_IDENTITY_REVISION,
    PERSONAL_IDENTITY_SET_ID,
    _RP_ID_RE,
)

#: The sets that say who may sign in: the identity with its signed policy, and
#: the enrolled passkeys.
SIGN_IN_SET_IDS = frozenset({PERSONAL_IDENTITY_SET_ID, PASSKEY_SET_ID})

RP_NAME = "Autonomy"

#: A registration ceremony (options → authenticator → verify) is a human
#: gesture away; 10 minutes is generous, and expiry is a tested rejection.
PENDING_TTL_S = 600
#: Backstop against an abandoned-ceremony flood; oldest rows fall off.
PENDING_MAX = 64

#: challenge(b64url, unpadded) → {rp_id, origin, expires}
_pending: dict[str, dict] = {}


def _now() -> float:
    return time.time()


def _prune_pending(*, reserve: int = 0) -> None:
    cutoff = _now()
    for challenge in [c for c, p in _pending.items() if p["expires"] <= cutoff]:
        _pending.pop(challenge, None)
    limit = max(PENDING_MAX - reserve, 0)
    while len(_pending) > limit:
        _pending.pop(next(iter(_pending)))


def _is_ip_literal(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


def _rp_from_request(request: Request):
    """Derive (rp_id, origin) from the request the browser actually made.

    The RP ID is the request's host name — that is the WebAuthn contract
    (credentials are scoped to the domain the page is on), and it is what
    makes the SAME dashboard enroll working passkeys on ``localhost`` AND
    on its ``.ts.net`` name. IP literals cannot be RP IDs (WebAuthn
    requires a registrable domain; ``localhost`` is the blessed
    exception), so those are refused with a pointer to use a name.

    Returns ``(rp_id, origin, None)`` or ``(None, None, JSONResponse)``.
    """
    host = (request.headers.get("host") or "").strip()
    if not host:
        return None, None, JSONResponse(
            {"error": "request carries no Host header — cannot derive the "
                      "passkey RP ID"}, status_code=400)
    if host.startswith("["):  # bracketed IPv6 literal, with or without port
        hostname = host.split("]")[0].lstrip("[")
    else:
        hostname = host.rsplit(":", 1)[0] if ":" in host else host
    hostname = hostname.strip().lower().rstrip(".")
    if _is_ip_literal(hostname):
        return None, None, JSONResponse(
            {"error": (
                f"passkeys cannot be bound to an IP address ({hostname!r}) — "
                "open the dashboard by name (localhost or its .ts.net name) "
                "to enroll"
            )}, status_code=400)
    if not _RP_ID_RE.match(hostname):
        return None, None, JSONResponse(
            {"error": f"request host {hostname!r} is not a valid domain name"},
            status_code=400)
    scheme = (request.headers.get("x-forwarded-proto")
              or request.url.scheme or "https").split(",")[0].strip()
    return hostname, f"{scheme}://{host.lower()}", None



#: The one label a personal identity is ever written under (post_personal
#: defaults to it and refuses overwrite — one root per person).
PERSONAL_CANONICAL_LABEL = "default"


class StablePersonalIdentityUnavailable(RuntimeError):
    """The canonical personal root cannot safely identify a durable owner."""


def resolve_stable_personal_root_public_key() -> str:
    """Return the one canonical personal root anchor, fail closed otherwise.

    Durable device-shaped records must never fall back to the first arbitrary
    identity row.  They bind only to the personal-scope ``default`` member and
    verify that an explicit public anchor agrees with the encrypted armor.
    """

    try:
        result = settings_ops.read_set(
            PERSONAL_IDENTITY_SET_ID, org=None, peers=[],
        )
        if any(result.dropped.values()):
            raise StablePersonalIdentityUnavailable(
                "personal identity resolution dropped stored rows"
            )
        rows = result.to_dict()
        if set(rows) != {PERSONAL_CANONICAL_LABEL}:
            raise StablePersonalIdentityUnavailable(
                "exactly one canonical personal identity is required"
            )
        payload = rows[PERSONAL_CANONICAL_LABEL].payload
        if not isinstance(payload, dict):
            raise StablePersonalIdentityUnavailable("personal identity is malformed")
        explicit = payload.get("root_pub")
        if explicit is not None and (
            not isinstance(explicit, str)
            or not re.fullmatch(r"[0-9a-f]{64}", explicit)
        ):
            raise StablePersonalIdentityUnavailable("personal root anchor is malformed")
        armor = payload.get("armored_private_key")
        if not isinstance(armor, str):
            raise StablePersonalIdentityUnavailable("personal identity armor is missing")
        from tools.network.idkit.armor import armor_root_pub

        derived = armor_root_pub(armor)
        if not isinstance(derived, str) or not re.fullmatch(r"[0-9a-f]{64}", derived):
            raise StablePersonalIdentityUnavailable("personal root anchor is malformed")
        if explicit is not None and not hmac.compare_digest(explicit, derived):
            raise StablePersonalIdentityUnavailable("personal root anchors disagree")
        return explicit or derived
    except StablePersonalIdentityUnavailable:
        raise
    except Exception as exc:
        raise StablePersonalIdentityUnavailable(
            "personal identity is unavailable"
        ) from exc

# A root-authorized transition binds the optimistic-concurrency base, the
# complete staged operation list, and the byte-exact candidate armor.  The
# candidate also carries its own root signature (verified at every use); this
# distinct signature makes the *change request* non-malleable and non-replayable
# across generations without requiring another operator gesture.
FACTOR_POLICY_TRANSITION_DOMAIN = b"autonomy.identity.factor-policy-transition.v1\n"


# The canonical personal-identity row selection now lives in
# :mod:`tools.dashboard.personal_profile` (``personal_identity_member``) so the
# profile service and the identity routes share one implementation. The old
# name stays as a module-level alias: every ``from identity_routes import
# _personal_member`` snapshot and every ``monkeypatch.setattr(identity_routes,
# "_personal_member", ...)`` keeps working unchanged.
_personal_member = personal_identity_member


def _passkey_rows():
    members = sorted(
        settings_ops.read_owned_set(PASSKEY_SET_ID, org=None).members,
        key=lambda m: m.key,
    )
    return [m for m in members if isinstance(m.payload, dict)]


def _entered_passkeys() -> frozenset[str] | None:
    """The passkeys that let somebody in; None where that isn't known."""
    from tools.dashboard import unlock_routes
    try:
        let_in = unlock_routes.passkeys_let_in()
    except Exception:       # noqa: BLE001 - the sign-in itself says what is wrong
        return None
    return let_in and let_in.entering


#: A passkey is entered in the same step that makes it.
_ENTERED_WITHIN_S = 600


def _never_entered(payload: dict) -> bool:
    """Whether this passkey was just made and the step that enters it broke
    off. It has opened nothing, so nothing of it has to end."""
    from tools.network.idkit.armor import armor_version
    from tools.network.idkit.root_factor_policy import parse_armored_envelope
    try:
        made = calendar.timegm(time.strptime(payload["created_at"], "%Y-%m-%dT%H:%M:%SZ"))
        armor = _personal_member().payload["armored_private_key"]
        return (0 <= time.time() - made < _ENTERED_WITHIN_S and armor_version(armor) == 3
                and payload["credential_id"] not in {f.get("credential_id") for f in parse_armored_envelope(armor)["factors"]})
    except Exception:       # noqa: BLE001 - not known: then as for any other
        return False


def _factor_metadata_rows() -> dict[str, dict]:
    members = settings_ops.read_owned_set(FACTOR_METADATA_SET_ID, org=None).members
    return {
        member.key: dict(member.payload)
        for member in members
        if isinstance(member.payload, dict)
    }


def _factor_recipient_metadata_rows() -> dict[tuple[str, str], dict]:
    members = settings_ops.read_owned_set(
        FACTOR_RECIPIENT_METADATA_SET_ID, org=None,
    ).members
    return {
        (member.payload.get("factor_id"), member.payload.get("recipient_public_key")):
            dict(member.payload)
        for member in members
        if isinstance(member.payload, dict)
    }


def _factor_recipient_metadata_key(factor_id: str, public_key: str) -> str:
    return hashlib.sha256(f"{factor_id}\n{public_key}".encode("utf-8")).hexdigest()


def _passkey_prf_input(payload: dict) -> str | None:
    """The PRF input a passkey row is evaluated on, read from its signed
    statement (the row's convenience copy is required to match it). ``None``
    means the legacy fixed input."""
    value = (payload.get("statement") or {}).get("prf_input")
    return value if isinstance(value, str) else None


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


# ── status ────────────────────────────────────────────────────────────


async def get_status(request: Request) -> JSONResponse:
    """Personal identity, enrollment, and current dashboard access state.

    Personal identity never follows the caller-org context. The shell stamps
    ``X-Graph-Org`` on app data requests, and allowing that header to select
    this read would make the same person appear to vanish between org views.
    A literal ``org=None`` pins the read to the personal database.
    """
    # Late import: unlock_routes imports from this module at load time.
    from tools.dashboard.unlock_routes import (
        gate_disabled,
        human_auth_enrolled,
        session_from_request,
    )
    disabled = gate_disabled()
    if _mock_mode():
        # The mock dashboard has no settings DB; land deterministically
        # enrolled-enough that no onboarding overlay covers the fixtures.
        return JSONResponse({"personal_identity": None, "passkeys": [],
                             "profile": None,
                             "onboarding_needed": False,
                             "rp_id": None, "passkeys_for_host": 0,
                             "signed_in": False, "method": None,
                             "session_credential_id": None,
                             "enforced": False,
                             "gate_disabled": disabled})
    rp_id, _origin, _rp_err = _rp_from_request(request)
    try:
        personal = _personal_member()
        passkeys = _passkey_rows()
    except Exception as e:
        return JSONResponse({"error": f"could not read identity settings: {e}"},
                            status_code=500)
    session = session_from_request(request)
    # Which exact credential authenticated this session. The token claims
    # carry only the method; the credential is in the durable session row.
    session_credential_id = session_root_proof = None
    if session is not None:
        from tools.dashboard.dao import identity_sessions
        try:
            row = identity_sessions.get_session(session["sid"], now=time.time())
            session_credential_id = (row or {}).get("credential_id")
            session_root_proof = identity_sessions.opened_with_root_proof(session["sid"])
        except Exception:
            session_credential_id = None
    identity = None
    if personal is not None and personal.payload.get("armored_private_key"):
        identity = {
            "label": personal.key,
            "display_name": personal.payload.get("display_name"),
            "root_pub": personal.payload.get("root_pub"),
            "created_at": personal.payload.get("created_at"),
            # The current MFA policy, so the sign-on UI can show whether a
            # required pair is in force before offering to change it.
            "require_pair": bool(personal.payload.get("require_pair", False)),
        }
    entered = _entered_passkeys()
    rows = [{
        "credential_id": m.payload.get("credential_id"),
        "label": m.payload.get("label"),
        "rp_id": m.payload.get("rp_id"),
        "transports": m.payload.get("transports") or [],
        "created_at": m.payload.get("created_at"),
        # The passkey's public vault-factor key, present only when the passkey
        # was enrolled with PRF. Its presence is "promotable"; the factor UI
        # uses it to seal the root to this passkey when promoting it.
        "provisioning_public_key":
            (m.payload.get("statement") or {}).get("provisioning_public_key"),
        # The PRF input this passkey is evaluated on, from its signed
        # statement; null for a passkey on the legacy input.
        "prf_input": _passkey_prf_input(m.payload),
        # Whether it signs anybody in. Its row alone doesn't: the signed
        # policy has to name it.
        "lets_in": m.payload.get("credential_id") in entered if entered is not None else True,
    } for m in passkeys]
    # The mutable Personal profile (autonomy.user#1) — the SAME serialized
    # shape GET /api/identity/profile returns. Additive: personal_identity
    # (above) keeps its display-name-only legacy shape unchanged.
    try:
        profile = personal_profile.serialize_profile(
            personal_profile.get_effective_profile())
    except Exception:
        profile = None
    # Asked only where "Secure your account" would open by itself: an
    # organization here waits for one more sign-in, and that comes first.
    sign_in_first = False
    if identity is not None and not rows and session is not None:
        from tools.dashboard import org_sync_channels
        sign_in_first = bool(await asyncio.to_thread(org_sync_channels.waiting_for_sign_in))
    gate = False
    if session is not None:
        from tools.dashboard import passkey_gate
        with contextlib.suppress(Exception):    # only a sentence of the Credentials page
            gate = await asyncio.to_thread(passkey_gate.in_use)
    # Name and key are here, the password isn't yet (unfinished_setup.py).
    setup = None
    if identity is not None and await asyncio.to_thread(unfinished_setup.held, personal.payload["armored_private_key"]):
        setup = {"unfinished": True, **await asyncio.to_thread(first_setup.where, request.scope),
                 "recovery_saved": _factor_policy_state(personal)["recovery"] is not None,
                 # A sign-in outlives a restart of the computer, the open vault
                 # doesn't; without it the address can't come.
                 "locked": not settings_ops.personal_delegate_audited_is_warm()}
    return JSONResponse({
        **({"setup": setup} if setup else {}),
        # Removing a passkey ends the gate's sessions: Credentials says so.
        **({"gate_in_use": True} if gate else {}),
        **({"sign_in_first": True} if sign_in_first else {}),
        "personal_identity": identity,
        "profile": profile,
        "passkeys": rows,
        # The activation condition (this bead's §4): no personal identity
        # or no passkey anywhere → the Get-started flow applies, including
        # on accounts that predate the identity system.
        "onboarding_needed": identity is None or not rows,
        # Which of the stored passkeys could assert on THIS host —
        # informational today, the gate's input later.
        "rp_id": rp_id,
        "passkeys_for_host": sum(1 for r in rows if r["rp_id"] == rp_id and r["lets_in"]),
        "signed_in": session is not None,
        "method": (session or {}).get("method"),
        # The passkey credential that opened this session (null for password
        # sessions) — lets factor UIs mark "the one you are".
        "session_credential_id": session_credential_id,
        # Whether that passkey came with a root proof (null: not known); it
        # decides which change ends this session (unlock_routes.shut_out).
        "session_root_proof": session_root_proof,
        "enforced": human_auth_enrolled() and not disabled,
        # DASHBOARD_AUTH kill-switch state — the indicator renders its
        # forced-open marker from this, never from probing the gate.
        "gate_disabled": disabled,
        # When and by which door this dashboard was first set up; null for
        # one set up before that was kept, or that joined a fleet.
        "first_setup": first_setup.recorded(),
    })


# ── personal identity (I1: encrypted armor only) ──────────────────────


async def get_personal(request: Request) -> JSONResponse:
    """The armored (password-encrypted) personal root key, or 404."""
    if _mock_mode():
        return JSONResponse({"error": "no personal identity configured"},
                            status_code=404)
    try:
        member = _personal_member()
    except Exception as e:
        return JSONResponse({"error": f"could not read the personal identity: {e}"},
                            status_code=500)
    if member is None or not member.payload.get("armored_private_key"):
        return JSONResponse({"error": (
            "no personal identity is stored — run the Get started flow first"
        )}, status_code=404)
    return JSONResponse({
        "label": member.key,
        "display_name": member.payload.get("display_name"),
        "armored_private_key": member.payload["armored_private_key"],
        "root_pub": member.payload.get("root_pub"),
        "created_at": member.payload.get("created_at"),
        "require_pair": bool(member.payload.get("require_pair", False)),
    })


#: One new key at a time: the look whether somebody is here already, the copy
#: of the stores and the write belong together, and the copy takes its time.
#: A change of the key and beginning again take the same turn.
_KEY_CHANGES = asyncio.Lock()


def _refused_meanwhile() -> JSONResponse | None:
    """For whoever waited for a turn while the set-up began again."""
    if not unfinished_setup.begins_again():
        return None
    return JSONResponse({"ok": False, "error": unfinished_setup.BEGINS_AGAIN_SENTENCE,
                         "code": unfinished_setup.BEGINS_AGAIN}, status_code=409)


async def post_personal(request: Request) -> JSONResponse:
    await request.body()        # kept by the request: a slow line holds up no turn
    async with _KEY_CHANGES:
        return _refused_meanwhile() or await _create_personal(request)


async def _create_personal(request: Request) -> JSONResponse:
    """Store the personal root key's password-encrypted armor (step 1, 'You').

    Body: ``{label?, display_name, armored_private_key, root_pub?,
    delegate_audited_public_key, local_roster_entry?}``. The browser supplies
    its root-signed first-machine entry in this same creation request.
    The canonical-armor check (I1) lives in the PersonalIdentityV1 schema
    — shared by every write path — but is ALSO applied here so the error
    surfaces as a 400 with a clear message rather than a schema string.
    An existing personal identity gets 409: one root per person, and the
    create flow never overwrites it.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard stores no identities"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("armored_private_key"), str):
        return JSONResponse({"ok": False, "error": (
            "body must carry 'armored_private_key' as the armor text"
        )}, status_code=400)
    display_name = body.get("display_name")
    if not isinstance(display_name, str) or not display_name.strip() \
            or len(display_name) > 120:
        return JSONResponse({"ok": False, "error": (
            "body must carry 'display_name' as a non-empty string (at most "
            "120 chars)"
        )}, status_code=400)
    display_name = display_name.strip()

    door = first_setup.door_name(request.scope)

    from tools.network.idkit.armor import (
        ArmorError,
        armor_root_pub,
        armor_version,
        canonicalize_armor,
    )
    from tools.network.idkit.root_factor_policy import parse_armored_envelope
    try:
        # Either armor version: existing identities are v1, new ones are v2.
        canonical_armor = canonicalize_armor(body["armored_private_key"])
        armor_data = {"root_pub": armor_root_pub(canonical_armor)}
        if armor_version(canonical_armor) == 3:
            unfinished_setup.no_longer_a_hold(parse_armored_envelope(canonical_armor)["factors"])
    except (ArmorError, ValueError) as e:
        return JSONResponse({"ok": False, "error": (
            f"refusing to store: not a canonical password-encrypted key "
            f"armor (I1 — plaintext key material must never be persisted): {e}"
        )}, status_code=400)
    root_pub = armor_data["root_pub"]
    if body.get("root_pub") is not None and body["root_pub"] != root_pub:
        return JSONResponse({"ok": False, "error": (
            "root_pub does not match the armor's enclosed public key"
        )}, status_code=400)

    label = body.get("label") or "default"
    if not isinstance(label, str) or len(label) > 64:
        return JSONResponse({"ok": False, "error": "label must be a short string"},
                            status_code=400)
    try:
        existing = _personal_member()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the personal identity: {e}"},
                            status_code=500)
    if existing is not None:
        return JSONResponse({"ok": False, "error": (
            "a personal identity already exists — the Get started flow "
            "never overwrites your root key"
        )}, status_code=409)
    audited_public = body.get("delegate_audited_public_key")
    if not isinstance(audited_public, str) or not re.fullmatch(r"[0-9a-f]{64}", audited_public):
        return JSONResponse({"ok": False, "error": (
            "delegate_audited_public_key must be the root-derived X25519 public key as 64 lowercase hex characters"
        )}, status_code=400)
    # A key that only the browser's hold opens: the person may have to begin
    # again, so the stores are copied as they are now (start_again.py).
    if armor_version(canonical_armor) == 3 and unfinished_setup.held(canonical_armor):
        from tools.dashboard import start_again
        try:
            await asyncio.to_thread(start_again.keep)
        except Exception:
            _LOG.exception("the set-up can't be made repeatable; no key stored")
            return JSONResponse({"ok": False, "error": "This computer couldn\u2019t store what it needs. Nothing was made; try again."},
                                status_code=500)
    payload = {
        "armored_private_key": canonical_armor,
        "root_pub": root_pub,
        "display_name": display_name,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    # First-machine enrollment rides the existing identity ceremony. Only a
    # public, root-signed roster entry crosses this boundary; no machine seed.
    # Keep older identity-only callers compatible, but the production create
    # UI always supplies this evidence. Validate before identity persistence.
    from tools.network import fleet_roster, machine_boot
    local_entry = None
    if "local_roster_entry" in body:
        try:
            local_entry = fleet_roster.RosterEntry.from_dict(body["local_roster_entry"])
            machine_boot.validate_local_bootstrap(local_entry, anchor_root_pub=root_pub)
        except (ValueError, TypeError, machine_boot.MachineBootError) as exc:
            return JSONResponse({"ok": False, "error": f"invalid first-machine enrollment: {exc}"},
                                status_code=400)

    def store_it() -> None:              # once more from the start does no harm
        from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
        from tools.vault.key_holder import _scoped_db
        from tools.vault.store import VaultStore

        # Initial enrollment already establishes this identity. Publish its
        # public recipient before the next sign-in needs encrypted preparation.
        # This does not install any private key or warm the vault.
        with VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None)) as store:
            store.put_delegate_audited_recipient(audited_public)
        # The identity sets are write-protected against the generic
        # settings API; the enrollment routes carry the capability.
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION, label,
                payload, org=None,
            )
        if local_entry is not None:
            machine_boot.accept_local_bootstrap(local_entry, anchor_root_pub=root_pub)

    try:
        await store_saves.save(None, store_it)
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not store the personal identity: {e}"},
                            status_code=500)
    response = JSONResponse({"ok": True, "label": label, "root_pub": root_pub,
                             "display_name": display_name})
    await asyncio.to_thread(first_setup.record, door)
    # Creating the identity is the moment the unlock gate turns itself ON
    # (fail-open-then-enforce). The browser that created it — in the
    # fail-open window, by definition the operator's — gets the FIRST
    # session, so onboarding continues seamlessly into the now-gated
    # passkey-enrollment step instead of locking its own user out.
    #
    # Best-effort: if the session-secret store is unwritable (read-only
    # mount, full disk) minting throws — but the identity is already
    # persisted, and failing the whole request here would 500 AFTER the
    # write, leaving the operator with a 409-on-retry and a gate they
    # can't pass. Swallow it: they land on /unlock and the password floor
    # still works (it re-mints on the same store, surfacing the real
    # error there if it persists).
    from tools.dashboard import unlock_routes
    unlock_routes.bust_enforce_cache()
    try:
        # Whatever the key cache holds now is an erased dashboard's.
        unlock_routes._clear_vault_snapshot()
    except OSError:
        _LOG.warning("the key cache could not be cleared", exc_info=True)
    try:
        unlock_routes.attach_session_cookie(
            response, request,
            unlock_routes.mint_session_token("bootstrap", request=request),
        )
    except Exception:
        pass
    return response


# ── mutable Personal profile (autonomy.user#1) ────────────────────────
#
# GET/PATCH the person's ONE Personal presentation record — the source Profile
# Settings edits and the invitation "Joining as" preview reads. The service
# lives in :mod:`tools.dashboard.personal_profile`; both routes pin the read
# and write to the personal store (``org=None``, ``peers=[]``) regardless of
# the request organization, so a caller-org header can never move Personal
# presentation into an organization database.


async def get_profile(request: Request) -> JSONResponse:
    """The mutable Personal profile, or ``{"profile": null}``.

    With a personal root but no profile row, returns an UNPERSISTED baseline
    (root display name, blank biography, derived initials, no avatar,
    ``persisted: false``) without writing anything.
    """
    if _mock_mode():
        return JSONResponse({"profile": None})
    try:
        effective = personal_profile.get_effective_profile()
    except Exception as e:
        return JSONResponse(
            {"error": f"could not read the personal profile: {e}"},
            status_code=500)
    return JSONResponse({"profile": personal_profile.serialize_profile(effective)})


async def patch_profile(request: Request) -> JSONResponse:
    """Merge a PATCH of the Personal profile's text fields.

    Accepts exactly ``display_name``, ``biography``, and ``initials`` (at least
    one); omitted values and every avatar reference are preserved. Refuses
    (409) until a canonical personal identity exists.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard stores no profiles"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    from tools.graph.schemas.registry import SchemaValidationError
    try:
        profile = personal_profile.update_profile(body)
    except personal_profile.NoPersonalIdentity as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=409)
    except (personal_profile.ProfileValidationError, SchemaValidationError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse(
            {"ok": False, "error": f"could not store the personal profile: {e}"},
            status_code=500)
    return JSONResponse({"ok": True, "profile": profile})


# ── Personal avatar (server-owned references) ─────────────────────────
#
# POST/DELETE the person's Personal profile PHOTO. These are thin persistence
# adapters around the shared :mod:`tools.dashboard.profile_image` seam — the
# same processor and error vocabulary the organization-icon route uses, applied
# to Personal scope. The browser supplies an explicit normalized crop; the
# processor emits a canonical 512x512 WebP; ONLY those bytes are stored (as a
# Personal attachment) and only its id enters ``autonomy.user#2``. Every screen
# renders the photo from ``/api/attachment/<id>?org=personal``; there is no
# inline icon (operator ruling 2026-09-13: the photo is the attachment).
# Originals, EXIF, filenames, paths, and the upload MIME are discarded. Decided
# by ``graph://4f9e881c-a9`` §7 and comment ``8cc8b2ed-5ae``.
#
# The attachment is pinned to the ``"personal"`` store EXPLICITLY (not org=None):
# the request contextvar carries whatever org the shell stamped via
# ``X-Graph-Org``, and a scopeless ``attach_file`` would follow it into that
# org's database. The Personal profile SETTING is home-pinned by its schema, but
# an attachment has no such home — so we name the personal store to keep the
# canonical bytes out of every organization store (design of record: Personal
# presentation never lands in an org database).

#: The personal (non-org) local store the Personal avatar attachment lives in —
#: the same home the ``autonomy.user`` schema declares. Named explicitly so the
#: attachment cannot follow the caller-org contextvar into an org database.
_PERSONAL_ATTACHMENT_ORG = "personal"

#: The multipart request body may exceed the 10 MiB image bound only by the
#: framing overhead (boundaries, part headers, the small crop JSON field). This
#: bound is enforced against a declared Content-Length BEFORE buffering and
#: again while streaming, so neither a missing nor a dishonest header can cause
#: unbounded memory use.
_AVATAR_MULTIPART_OVERHEAD = 64 * 1024


def _max_avatar_request_bytes() -> int:
    from tools.dashboard import profile_image
    return profile_image.MAX_INPUT_BYTES + _AVATAR_MULTIPART_OVERHEAD


class _RequestTooLarge(Exception):
    """The request body exceeds the bounded avatar-upload budget."""


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    """Buffer the request body, refusing to exceed ``max_bytes``.

    A declared ``Content-Length`` over the bound is rejected before a single
    chunk is read; the running total is checked as the body streams so a
    missing or dishonest header cannot defeat the bound. Raises
    :class:`_RequestTooLarge` in either case.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > max_bytes:
                raise _RequestTooLarge()
        except ValueError:
            # An unparseable header is treated as absent — the streaming bound
            # below still holds.
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise _RequestTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_avatar_multipart(content_type: str, body: bytes):
    """Return ``(avatar_bytes, crop_text)`` from an already-buffered multipart
    body.

    Parses with the stdlib email machinery so the route depends on no optional
    ``python-multipart`` package and operates on the bounded bytes we already
    read (Starlette's own parser would re-consume the stream). Raises
    :class:`ValueError` for a non-multipart or malformed body; a missing
    ``avatar`` file or ``crop`` field comes back as ``None`` for the caller to
    turn into a specific 400.
    """
    from email.parser import BytesParser
    from email.policy import default as email_policy

    if "multipart/form-data" not in content_type:
        raise ValueError("invalid multipart form")
    envelope = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
        + body
    )
    message = BytesParser(policy=email_policy).parsebytes(envelope)
    if not message.is_multipart():
        raise ValueError("invalid multipart form")
    avatar_bytes: bytes | None = None
    crop_text: str | None = None
    avatar_parts = 0
    crop_parts = 0
    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        content = part.get_payload(decode=True) or b""
        if str(name) == "avatar" and part.get_filename() is not None:
            avatar_parts += 1
            if avatar_parts > 1:
                raise ValueError("duplicate avatar part")
            avatar_bytes = content
        elif str(name) == "crop":
            crop_parts += 1
            if crop_parts > 1:
                raise ValueError("duplicate crop part")
            charset = part.get_content_charset() or "utf-8"
            try:
                crop_text = content.decode(charset)
            except UnicodeDecodeError:
                crop_text = content.decode("utf-8", errors="replace")
    return avatar_bytes, crop_text


def _safe_unlink(path: str | None) -> None:
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


async def post_avatar(request: Request) -> JSONResponse:
    """POST /api/identity/profile/avatar — normalize + store the Personal photo.

    Multipart with exactly one ``avatar`` file and one ``crop`` JSON part
    (``{x, y, size}`` normalized coordinates in the EXIF-oriented image). The
    bytes are read through a bounded request path, normalized through the shared
    :mod:`profile_image` seam (all decoding, orientation, cropping, sRGB
    conversion, metadata stripping, and derivative bounds live there), and the
    canonical 512x512 WebP is stored as a Personal attachment; its id is then
    activated on ``autonomy.user#2`` through :func:`personal_profile.set_avatar`.

    Order matters: process → attach → activate. A processing or attachment
    failure leaves the previous active profile unchanged; only a final
    profile-write failure may leave an unreferenced (and harmless) immutable
    blob. Returns ``{ok, avatar_attachment_id, avatar_url}`` — the URL every
    screen renders the photo from — never a filename, path, original bytes,
    EXIF, or the upload MIME.
    """
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard stores no profiles"},
                            status_code=502)

    from tools.dashboard import profile_image

    try:
        body = await _read_bounded_body(request, _max_avatar_request_bytes())
    except _RequestTooLarge:
        return JSONResponse(
            {"error": "the upload exceeds the accepted size bound",
             "code": "request_too_large"},
            status_code=413,
        )
    try:
        avatar_bytes, crop_text = _parse_avatar_multipart(
            request.headers.get("content-type", ""), body,
        )
    except Exception:
        return JSONResponse(
            {"error": "the request must be multipart/form-data",
             "code": "bad_request"},
            status_code=400,
        )
    if avatar_bytes is None:
        # An ABSENT avatar part is a missing field; a present-but-empty file is
        # a decode concern the processor reports as ``empty``.
        return JSONResponse(
            {"error": "an avatar file is required", "code": "missing_avatar"},
            status_code=400,
        )
    if crop_text is None:
        return JSONResponse(
            {"error": "a crop is required", "code": "missing_crop"},
            status_code=400,
        )
    try:
        crop_obj = json.loads(crop_text)
    except Exception:
        return JSONResponse(
            {"error": "crop must be a JSON object", "code": "invalid_crop"},
            status_code=400,
        )

    def _process_and_store() -> str:
        from tools.graph import ops as graph_ops
        # Refuse before any attachment is created when there is no person to
        # profile — a no-identity upload leaves NO orphan blob behind.
        if personal_profile._canonical_identity_member() is None:
            raise personal_profile.NoPersonalIdentity(
                "no canonical personal identity exists — create the personal "
                "root before setting a Personal avatar"
            )
        # Normalize FIRST — a bad image or crop never creates an attachment.
        processed = profile_image.process_profile_image(avatar_bytes, crop_obj)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".webp") as tmp:
                tmp.write(processed.canonical_webp)
                tmp_path = tmp.name
            att = graph_ops.attach_file(
                tmp_path, org=_PERSONAL_ATTACHMENT_ORG,
                alt_text="Personal profile avatar",
                original_filename="profile-avatar.webp",
            )
        finally:
            _safe_unlink(tmp_path)
        attachment_id = att["id"]
        # Activate the reference LAST. Only a failure here can strand the
        # (immutable, content-addressed) blob just stored.
        personal_profile.set_avatar(attachment_id)
        return attachment_id

    try:
        attachment_id = await asyncio.to_thread(_process_and_store)
    except personal_profile.NoPersonalIdentity as exc:
        return JSONResponse(
            {"error": str(exc), "code": "no_personal_identity"},
            status_code=409,
        )
    except profile_image.ProfileImageError as exc:
        return JSONResponse(
            {"error": str(exc), "code": exc.code}, status_code=400,
        )
    except Exception:
        _LOG.exception("personal avatar upload failed")
        return JSONResponse(
            {"error": "the avatar could not be stored", "code": "store_failed"},
            status_code=500,
        )
    return JSONResponse({
        "ok": True,
        "avatar_attachment_id": attachment_id,
        "avatar_url": personal_profile.avatar_url(attachment_id),
    })


async def delete_avatar(request: Request) -> JSONResponse:
    """DELETE /api/identity/profile/avatar — clear the Personal avatar refs.

    Idempotent: clears ``avatar_attachment_id`` from ``autonomy.user#2``
    (preserving every text field), returning the person
    to the initials/color fallback. The immutable attachment blob is NOT deleted.
    Refuses (409) until a canonical personal identity exists.
    """
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard stores no profiles"},
                            status_code=502)
    try:
        profile = await asyncio.to_thread(personal_profile.clear_avatar)
    except personal_profile.NoPersonalIdentity as exc:
        return JSONResponse(
            {"ok": False, "error": str(exc), "code": "no_personal_identity"},
            status_code=409,
        )
    except Exception as exc:
        return JSONResponse(
            {"ok": False,
             "error": f"could not clear the personal avatar: {exc}"},
            status_code=500,
        )
    return JSONResponse({"ok": True, "profile": profile})


# The root signs the re-factored armor so the server knows the submitter opened
# the CURRENT armor (held a valid factor) rather than crafting a substitute.
# Distinct domain so the signature cannot be replayed as any other record.


def _root_reachable(factor_types: list, require_pair: bool) -> bool:
    """The backend copy of the sign-on machine's invariant (note 464c7021):
    the identity must keep a DAY-TO-DAY opener, and a required pair keeps a
    both-required opener.

    The daily openers are the password factor, a passkey armor factor, and the
    COMBINED (MFA) factor — the last one reaches the root only with BOTH the
    password and a passkey together, which is exactly the "require both" it
    embodies. The recovery factor is the emergency floor, never a day-to-day
    unlock, so an armor left with only recovery is refused. ``require_pair``
    (the MFA policy) demands a both-required opener: the combined factor is one
    (the current model), and the legacy two-standalone-factors form also
    satisfies it. This is enforcement, not a UX courtesy — the browser check is
    a courtesy; this is the gate.
    """
    has_password = "password" in factor_types
    has_passkey = "passkey" in factor_types
    has_combined = "combined" in factor_types
    if require_pair:
        return has_combined or (has_password and has_passkey)
    return has_password or has_passkey or has_combined


def _factor_policy_state(member) -> dict:
    from tools.network.idkit.armor import armor_version
    from tools.network.idkit.root_factor_policy import (
        factor_roles,
        parse_armored_envelope,
    )

    armor_text = member.payload["armored_private_key"]
    version = armor_version(armor_text)
    if version == 3:
        envelope = parse_armored_envelope(armor_text)
        return {
            "armor_version": 3,
            "generation": envelope["generation"],
            "root_pub": envelope["root_pub"],
            "factors": envelope["factors"],
            "access": envelope["access"],
            "root_policy": envelope["policy"],
            "roles": factor_roles(
                envelope["policy"], envelope["factors"], envelope["access"],
            ),
            "recovery": envelope.get("recovery"),
            "envelope": envelope,
            "migration_required": False,
        }
    raise ValueError(
        "this identity's armor is in a retired format and cannot be described "
        "by the factor-policy editor"
    )


def _factor_policy_view(state: dict) -> dict:
    try:
        metadata = _factor_metadata_rows()
        recipient_metadata = _factor_recipient_metadata_rows()
        passkeys = {
            row.payload.get("credential_id"): row.payload for row in _passkey_rows()
        }
    except Exception:
        metadata, recipient_metadata, passkeys = {}, {}, {}
    factors = []
    for factor in state["factors"]:
        factor_id = factor["factor_id"]
        role = state["roles"].get(factor_id, {
            "access": "disabled", "root_role": "none",
        })
        meta = metadata.get(factor_id, {})
        credential = passkeys.get(factor.get("credential_id"), {})
        label = (
            meta.get("label")
            or credential.get("label")
            or ("Password" if factor["type"] == "password" else "Passkey")
        )
        row = {
            "factor_id": factor_id,
            "type": factor["type"],
            "label": label,
            "purpose": meta.get("purpose"),
            "access": role["access"],
            "root_role": role["root_role"],
            "capabilities": {
                "dashboard": role["access"] == "enabled",
                "root": (
                    role["root_role"] != "none"
                    and (
                        factor["type"] == "password"
                        or bool(factor.get("recipients"))
                    )
                ),
            },
        }
        if factor["type"] == "password":
            protector = factor.get("protector") or {}
            kdf = protector.get("kdf") or {}
            row["kdf"] = {
                "name": kdf.get("name"),
                "hash": kdf.get("hash"),
                "iterations": kdf.get("iterations"),
            }
        else:
            recipients = []
            for recipient in factor.get("recipients") or []:
                displayed = dict(recipient)
                override = recipient_metadata.get((
                    factor_id, recipient.get("recipient_public_key"),
                ))
                if override:
                    displayed["label"] = override["label"]
                recipients.append(displayed)
            row.update({
                "credential_id": factor.get("credential_id"),
                "rp_id": credential.get("rp_id"),
                "transports": credential.get("transports") or [],
                "created_at": credential.get("created_at"),
                "backup_eligible": credential.get("backup_eligible"),
                "backed_up": credential.get("backed_up"),
                "prf_input": _passkey_prf_input(credential),
                "recipients": recipients,
            })
        factors.append(row)
    recovery = state.get("recovery")
    return {
        "version": 1,
        "armor_version": state["armor_version"],
        "generation": state["generation"],
        "root_pub": state["root_pub"],
        "root_policy": state["root_policy"],
        "factors": factors,
        "migration_required": state["migration_required"],
        # The recovery code is the emergency floor, surfaced (presence + the
        # code's declared signing key) so the panel can show it enrolled and
        # hide the "set up" banner. The sealed material stays in the armor.
        "recovery": None if recovery is None else {
            "recovery_pub": recovery["recovery_pub"],
            "created_at": recovery.get("created_at"),
        },
        "allowed_operations": [
            "enroll_password", "enroll_passkey", "change_password",
            "add_passkey_recipient", "remove_passkey_recipient",
            "remove_factor", "set_access", "set_root_policy", "set_recovery",
        ],
    }


def _project_factor_policy(state: dict, operations: object) -> dict:
    from tools.network.idkit.root_factor_policy import (
        POLICY_VERSION,
        project_operations,
        validate_state,
    )
    if not isinstance(operations, list) or not operations:
        raise ValueError("operations must be a non-empty array")
    return project_operations({
        "generation": state["generation"],
        "root_pub": state["root_pub"],
        "factors": state["factors"],
        "access": state["access"],
        "policy": state["root_policy"],
        "recovery": state.get("recovery"),
    }, operations)


def _validate_passkey_bindings(projected: dict) -> None:
    enrolled = {
        row.payload.get("credential_id") for row in _passkey_rows()
        if isinstance(row.payload.get("credential_id"), str)
    }
    unknown = sorted({
        factor["credential_id"] for factor in projected["factors"]
        if factor["type"] == "passkey"
        and factor["credential_id"] not in enrolled
    })
    if unknown:
        raise ValueError(
            "root policy names passkeys that are not enrolled for dashboard "
            f"access: {unknown}"
        )


async def get_factor_policy(request: Request) -> JSONResponse:
    """Return the canonical root policy and the derived per-factor roles."""
    if _mock_mode():
        return JSONResponse({"error": "mock dashboard has no factor policy"},
                            status_code=404)
    try:
        member = _personal_member()
        if member is None or not member.payload.get("armored_private_key"):
            return JSONResponse({"error": "no personal identity is stored"},
                                status_code=404)
        return JSONResponse(_factor_policy_view(_factor_policy_state(member)))
    except Exception as exc:
        return JSONResponse({"error": f"could not read factor policy: {exc}"},
                            status_code=500)


async def post_factor_policy_preview(request: Request) -> JSONResponse:
    """Validate a staged batch against its final projected state only."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict) or set(body) != {"base_generation", "operations"}:
        return JSONResponse({"ok": False, "error": (
            "body must carry exactly base_generation and operations"
        )}, status_code=400)
    if not isinstance(body["base_generation"], int) \
            or isinstance(body["base_generation"], bool) \
            or body["base_generation"] < 0:
        return JSONResponse({"ok": False, "error": (
            "base_generation must be a non-negative integer"
        )}, status_code=400)
    try:
        member = _personal_member()
        if member is None:
            return JSONResponse({"ok": False, "error": "no personal identity is stored"},
                                status_code=404)
        state = _factor_policy_state(member)
        if body["base_generation"] != state["generation"]:
            return JSONResponse({"ok": False, "error": (
                "factor policy changed while you were editing; refresh and reapply"
            ), "generation": state["generation"]}, status_code=409)
        projected = _project_factor_policy(state, body["operations"])
        _validate_passkey_bindings(projected)
        unfinished_setup.no_longer_a_hold(projected["factors"], before=state["factors"])
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "base_generation": projected["base_generation"],
        "generation": projected["generation"],
        "root_policy": projected["root_policy"],
        "factors": projected["factors"],
        "access": projected["access"],
        "roles": projected["roles"],
        # Echo the projected recovery slot so the client builds a candidate
        # armor whose (randomized-seal) recovery field matches byte-for-byte.
        "recovery": projected.get("recovery"),
        "change_count": 1,
    })


def _transition_message(base_generation: int, operations: list, armor: str) -> bytes:
    from tools.network.idkit.canonical import canonical_json
    return FACTOR_POLICY_TRANSITION_DOMAIN + canonical_json({
        "base_generation": base_generation,
        "candidate_sha256": hashlib.sha256(armor.encode("utf-8")).hexdigest(),
        "operations": operations,
    })


def _policy_credential_ids(factors: list) -> set[str]:
    """The passkey credential ids a factor list names, in any factor."""
    return {f["credential_id"] for f in factors if f.get("credential_id")}


def _retire_passkey_records(credential_ids: set[str]) -> tuple[list[dict], list[str]]:
    """Exclude the enrollment rows of *credential_ids*. Returns the removed
    ``[{credential_id, rp_id}]`` and the ids whose row could not be removed."""
    removed: list[dict] = []
    failed: list[str] = []
    if not credential_ids:
        return removed, failed
    try:
        rows = _passkey_rows()
    except Exception:
        _LOG.exception("passkey records could not be read after a policy commit")
        return removed, sorted(credential_ids)
    for row in rows:
        credential_id = row.payload.get("credential_id")
        if credential_id not in credential_ids:
            continue
        try:
            with settings_ops.identity_write_context():
                settings_ops.exclude_setting(row.id, org=None)
            removed.append({"credential_id": credential_id,
                            "rp_id": row.payload.get("rp_id")})
        except Exception:
            _LOG.exception("a passkey record could not be removed after a policy commit")
            failed.append(credential_id)
    return removed, failed


def _password_gone(before: list, after: list) -> bool:
    """Whether a password of *before* was changed or removed."""
    now = {f["factor_id"]: f for f in after}
    return any(f["type"] == "password" and now.get(f["factor_id"]) != f for f in before)


def _other_computers() -> bool:
    """Whether the person has other computers; yes when it can't be told."""
    from tools.dashboard import fleet_machines
    try:
        return bool(fleet_machines.other_machines())
    except Exception:
        _LOG.warning("the person's other computers could not be read", exc_info=True)
        return True


def _with_sessions_ended(request: Request, body: dict, *, removed: str | None = None,
                         password_gone: bool = False) -> JSONResponse:
    """The answer to a stored change of who may sign in, the sessions it
    shuts out ended, those of the passkey *removed* by it, and with
    *password_gone* every other one a password opened. The asking browser's own ends after the answer is out."""
    from starlette.background import BackgroundTask

    from tools.dashboard import unlock_routes

    own = unlock_routes.request_sid(request)
    said = unlock_routes.end_sessions_not_let_in(own=own, removed=removed)
    failed = said["failed"]
    if password_gone:       # what the page tells the person of the old one
        left = unlock_routes.end_password_sessions(own)
        failed += left
        body = {**body, "old_password": {"ended": not left, "other_computers": _other_computers()}}
    return JSONResponse(
        {**body, "signed_out": said["own"], "sessions_not_ended": failed},
        background=BackgroundTask(unlock_routes.end_passkey_session, own) if said["own"] else None)


def _end_gate_sessions() -> JSONResponse | None:
    """Before a passkey is removed: a session of the gate doesn't say which
    passkey opened it, so all of them end. The refusal when that can't be
    done; then nothing is removed either, and it can be tried again."""
    from tools.dashboard import passkey_gate
    try:
        passkey_gate.end_sessions()
    except Exception:
        _LOG.warning("the passkey gate's sessions could not be ended; no passkey removed", exc_info=True)
        return JSONResponse({"ok": False, "error": (
            "That didn\u2019t work. The passkey is still on the list; try again."
        )}, status_code=503)
    return None


def _refresh_passkey_gate(*, removed: bool = False) -> None:
    """The passkey gate holds its own copy of the passkeys it admits: write
    it anew when they or the policy changed, not at the next gateway plan."""
    try:
        from tools.dashboard import passkey_gate
        passkey_gate._rematerialize()
        if removed:
            passkey_gate.end_sessions_since()
    except Exception:
        _LOG.warning("passkey gate not refreshed", exc_info=True)


def _onto_the_disk() -> None:
    """What was just stored in the person's store survives a power cut."""
    from contextlib import closing

    from tools.graph.db import _org_db_path
    try:
        with closing(sqlite3.connect(str(_org_db_path("personal")), timeout=15)) as conn:
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA wal_checkpoint(FULL)")
    except sqlite3.Error:
        _LOG.warning("the finished key is stored; when it reaches the disk is left to SQLite", exc_info=True)


async def post_carry(request: Request) -> JSONResponse:
    """What a set-up hands over to its final address, sealed (carried_hold.py)."""
    from tools.dashboard import carried_hold, unlock_routes
    if unlock_routes.session_from_request(request) is None:
        return JSONResponse({"ok": False, "error": "sign_in_required"}, status_code=401)
    body = await _object_of(request)
    if not await asyncio.to_thread(unfinished_setup.unfinished):
        return JSONResponse({"ok": False, "error": "This account is finished. Sign in with your password."}, status_code=409)
    if not carried_hold.keep(body.get("name"), body.get("sealed")):
        return JSONResponse({"ok": False, "error": "That didn\u2019t work. Try again."}, status_code=400)
    return JSONResponse({"ok": True})


async def post_carry_take(request: Request) -> JSONResponse:
    """Hand it out, once. Asked before there is a sign-in; the answer is the
    sealed piece or none, whatever the reason."""
    from tools.dashboard import carried_hold
    return JSONResponse({"ok": True, "sealed": carried_hold.take((await _object_of(request)).get("name"))},
                        headers={"Cache-Control": "no-store"})


async def _object_of(request: Request) -> dict:
    """A small JSON object, or an empty one."""
    raw = b""
    async for piece in request.stream():
        raw += piece
        if len(raw) > 1024:
            return {}
    try:
        body = json.loads(raw)
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def start_setup_again(request: Request) -> JSONResponse:
    """GET: what would become of the chosen name. POST {"start_again": true}:
    begin the unfinished set-up again (start_again.py). Only at the computer."""
    from starlette.background import BackgroundTask

    from tools.dashboard import start_again
    if not (await asyncio.to_thread(first_setup.where, request.scope))["at_computer"]:
        return JSONResponse({"ok": False, "error": "Go to the computer Autonomy runs on. It can begin again only there."}, status_code=403)
    if await asyncio.to_thread(_personal_member) is None:
        # Begun again already: a second tap, or the first one's answer was lost.
        return JSONResponse({"ok": True, "name": "none"})
    unfinished_setup.bust()
    if not await asyncio.to_thread(unfinished_setup.unfinished):
        return JSONResponse({"ok": False, "error": "Password already saved"}, status_code=409)
    if request.method == "GET":
        return JSONResponse({"ok": True, "name": await asyncio.to_thread(start_again.name_after)})
    try:
        body = await request.json()
    except Exception:
        body = None
    if body != {"start_again": True}:
        return JSONResponse({"ok": False, "error": "send start_again"}, status_code=400)
    async with _KEY_CHANGES:
        # Our turn: nothing changes the key now, and from the mark on nothing
        # else is written for a request. Only then is it looked at again.
        if unfinished_setup.begins_again():     # a second tap; the first one is through
            return JSONResponse({"ok": True, "name": "none"})
        unfinished_setup.begins_again(True)
        try:
            name = await asyncio.to_thread(start_again.start_again)
        except start_again.Refused as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
        except Exception:
            _LOG.exception("the set-up could not begin again")
            return JSONResponse({"ok": False, "error": "That didn\u2019t work. Try again."}, status_code=500)
    return JSONResponse({"ok": True, "name": name}, background=BackgroundTask(start_again.end_worker))


async def post_factor_policy_commit(request: Request) -> JSONResponse:
    """Atomically install one root-authorized factor-policy generation. Never
    beside a set-up that begins again: whichever came first counts, and the
    other one is refused with a sentence."""
    await request.body()        # kept by the request: a slow line holds up no turn
    async with _KEY_CHANGES:
        return _refused_meanwhile() or await _commit_factor_policy(request)


def _hold_of(state: dict) -> dict | None:
    return next((f for f in state["factors"] if f["factor_id"] == unfinished_setup.HOLD_FACTOR), None)


async def _commit_factor_policy(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    expected = {"base_generation", "operations", "candidate_armor", "root_signature"}
    if not isinstance(body, dict) or set(body) != expected \
            or not isinstance(body.get("candidate_armor"), str) \
            or not isinstance(body.get("root_signature"), str):
        return JSONResponse({"ok": False, "error": (
            "body must carry exactly base_generation, operations, "
            "candidate_armor, and root_signature"
        )}, status_code=400)
    if not isinstance(body["base_generation"], int) \
            or isinstance(body["base_generation"], bool) \
            or body["base_generation"] < 0:
        return JSONResponse({"ok": False, "error": (
            "base_generation must be a non-negative integer"
        )}, status_code=400)
    try:
        member = _personal_member()
        if member is None:
            return JSONResponse({"ok": False, "error": "no personal identity is stored"},
                                status_code=404)
        state = _factor_policy_state(member)
        if body["base_generation"] != state["generation"]:
            return JSONResponse({"ok": False, "error": (
                "factor policy changed while you were editing; refresh and reapply"
            ), "generation": state["generation"]}, status_code=409)
        projected = _project_factor_policy(state, body["operations"])
        _validate_passkey_bindings(projected)
        unfinished_setup.no_longer_a_hold(projected["factors"], before=state["factors"])

        from tools.network.idkit.armor import canonicalize_armor
        from tools.network.idkit.canonical import canonical_json
        from tools.network.idkit.keys import verify_signature
        from tools.network.idkit.root_factor_policy import parse_armored_envelope
        canonical_armor = canonicalize_armor(body["candidate_armor"])
        if canonical_armor != body["candidate_armor"]:
            raise ValueError("candidate_armor must already be canonical")
        candidate = parse_armored_envelope(canonical_armor)
        expected_state = {
            "generation": projected["generation"],
            "root_pub": projected["root_pub"],
            "factors": projected["factors"],
            "access": projected["access"],
            "policy": projected["root_policy"],
            "recovery": projected.get("recovery"),
        }
        candidate_state = {
            "generation": candidate["generation"],
            "root_pub": candidate["root_pub"],
            "factors": candidate["factors"],
            "access": candidate["access"],
            "policy": candidate["policy"],
            "recovery": candidate.get("recovery"),
        }
        if canonical_json(candidate_state) != canonical_json(expected_state):
            raise ValueError(
                "candidate armor does not encode the previewed final policy"
            )
        verify_signature(
            state["root_pub"], body["root_signature"],
            _transition_message(
                body["base_generation"], body["operations"], canonical_armor,
            ),
        )
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": (
            "the factor-policy authorization did not verify against your root"
        )}, status_code=403)

    payload = dict(member.payload)
    payload["armored_private_key"] = canonical_armor
    payload["root_pub"] = state["root_pub"]
    payload.pop("require_pair", None)
    payload["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    retired = _policy_credential_ids(state["factors"]) - _policy_credential_ids(projected["factors"])
    if retired and (refused := _end_gate_sessions()) is not None:
        return refused
    try:
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION,
                member.key, payload, org=None,
            )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": (
            f"could not store factor-policy generation: {exc}"
        )}, status_code=500)
    if unfinished_setup.held(member.payload["armored_private_key"]) and not unfinished_setup.held(canonical_armor):
        # The password took the hold's place, and the browser forgets the hold
        # once this is answered: so it is on the disk before.
        from tools.dashboard import start_again
        await asyncio.to_thread(_onto_the_disk)
        await asyncio.to_thread(start_again.forget)
    if _hold_of(state) not in (None, _hold_of(projected)):
        from tools.dashboard import unlock_routes
        await asyncio.to_thread(unlock_routes.end_all_others, unlock_routes.request_sid(request))
    # The enrollment row and the armor's factor go together: a credential the
    # new policy no longer names loses its row in the same request. After the
    # armor is stored, so a refused or failed commit removes nothing.
    removed, failed = _retire_passkey_records(retired)
    from tools.dashboard import unlock_routes
    unlock_routes.bust_enforce_cache()
    _refresh_passkey_gate(removed=bool(retired))
    installed = _factor_policy_state(_personal_member())
    return _with_sessions_ended(request, {"ok": True, **_factor_policy_view(installed),
                                          "removed_passkeys": removed,
                                          "passkeys_not_removed": failed},
                                password_gone=_password_gone(state["factors"], projected["factors"]))


async def patch_factor_metadata(request: Request) -> JSONResponse:
    """Rename or describe a factor without re-armoring the root."""
    factor_id = request.path_params.get("factor_id")
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict) or not body or not set(body) <= {"label", "purpose"}:
        return JSONResponse({"ok": False, "error": (
            "body may carry only label and purpose"
        )}, status_code=400)
    try:
        member = _personal_member()
        state = _factor_policy_state(member) if member is not None else None
        if state is None or factor_id not in {
            factor["factor_id"] for factor in state["factors"]
        }:
            return JSONResponse({"ok": False, "error": "no such factor"},
                                status_code=404)
        old = _factor_metadata_rows().get(factor_id, {})
        label = body.get("label", old.get("label"))
        purpose = body.get("purpose", old.get("purpose"))
        if not isinstance(label, str) or not label.strip():
            return JSONResponse({"ok": False, "error": "label must be non-empty"},
                                status_code=400)
        payload = {
            "label": label.strip(),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if purpose is not None:
            if not isinstance(purpose, str) or not purpose.strip():
                return JSONResponse({"ok": False, "error": (
                    "purpose must be a non-empty string when supplied"
                )}, status_code=400)
            payload["purpose"] = purpose.strip()
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                FACTOR_METADATA_SET_ID, FACTOR_METADATA_REVISION,
                factor_id, payload, org=None,
            )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"could not update factor: {exc}"},
                            status_code=400)
    return JSONResponse({"ok": True, **payload})


async def post_personal_persona(request: Request) -> JSONResponse:
    """Store the root's binding of ``persona_personal`` on the personal
    identity row (auto-r2lpw.16 fields, written here by auto-r2lpw.15).

    The browser signs it at every root unlock. It is self-authenticating:
    the identity schema verifies the signature against the row's own root
    before anything is written, so only the root can name its persona. A
    binding equal to the one held writes nothing."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or set(body) != {"persona_pub", "persona_binding_sig"}:
        return JSONResponse({"ok": False, "error": (
            "body carries exactly persona_pub and persona_binding_sig"
        )}, status_code=400)
    member = _personal_member()
    if member is None or not isinstance(member.payload, dict):
        return JSONResponse({"ok": False, "error": "no personal identity"}, status_code=409)
    if all(member.payload.get(k) == body[k] for k in body):
        return JSONResponse({"ok": True, "changed": False})
    from tools.graph.schemas.registry import SchemaValidationError

    payload = {**member.payload, **body}
    try:
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION,
                member.key, payload, org=None,
            )
    except SchemaValidationError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "changed": True})


async def patch_factor_recipient_metadata(request: Request) -> JSONResponse:
    """Rename one passkey device without changing the signed generation."""
    factor_id = request.path_params.get("factor_id")
    public_key = request.path_params.get("recipient_public_key")
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict) or set(body) != {"label"} \
            or not isinstance(body.get("label"), str) or not body["label"].strip():
        return JSONResponse({"ok": False, "error": (
            "body must carry exactly one non-empty label"
        )}, status_code=400)
    if len(body["label"].strip()) > 120:
        return JSONResponse({"ok": False, "error": "label is too long"},
                            status_code=400)
    try:
        member = _personal_member()
        state = _factor_policy_state(member) if member is not None else None
        factor = next(
            row for row in (state["factors"] if state is not None else [])
            if row["factor_id"] == factor_id and row["type"] == "passkey"
        )
        if public_key not in {
            row["recipient_public_key"] for row in factor.get("recipients") or []
        }:
            raise StopIteration
    except (StopIteration, TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "no such passkey recipient"},
                            status_code=404)
    payload = {
        "factor_id": factor_id,
        "recipient_public_key": public_key,
        "label": body["label"].strip(),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                FACTOR_RECIPIENT_METADATA_SET_ID,
                FACTOR_RECIPIENT_METADATA_REVISION,
                _factor_recipient_metadata_key(factor_id, public_key),
                payload,
                org=None,
            )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": (
            f"could not update passkey recipient: {exc}"
        )}, status_code=400)
    return JSONResponse({"ok": True, **payload})


# ── passkey enrollment (WebAuthn) ─────────────────────────────────────


async def post_register_options(request: Request) -> JSONResponse:
    """Mint WebAuthn registration options (step 2, 'This device').

    Requires the personal identity to exist first — the flow order is
    You → This device. Each passkey gets a fresh random user handle; an
    optional ``label`` (the device name) is appended to the user name the
    operator's password manager shows, so entries stay distinguishable.
    The challenge, RP ID, and origin are frozen here, server-side; the
    verify step accepts only this tuple.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard enrolls no passkeys"},
                            status_code=502)
    try:
        body = await request.json() if await request.body() else {}
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"},
                            status_code=400)
    rp_id, origin, rp_err = _rp_from_request(request)
    if rp_err is not None:
        return rp_err

    try:
        personal = _personal_member()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the personal identity: {e}"},
                            status_code=500)
    if personal is None or not personal.payload.get("root_pub"):
        return JSONResponse({"ok": False, "error": (
            "create your personal identity first — the passkey enrolls "
            "against it"
        )}, status_code=409)

    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    try:
        existing = _passkey_rows()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read enrolled passkeys: {e}"},
                            status_code=500)
    # Exclude only passkeys enrolled with their own PRF input. A passkey from
    # the earlier scheme (no prf_input) must not block creating its
    # replacement on the same device, nor one that lets nobody in.
    exclude, entered = [], _entered_passkeys()
    for row in existing:
        if row.payload.get("rp_id") != rp_id or not row.payload.get("prf_input") \
                or entered is not None and row.payload.get("credential_id") not in entered:
            continue
        try:
            exclude.append(PublicKeyCredentialDescriptor(
                id=_b64url_decode(row.payload["credential_id"])))
        except Exception:
            continue

    display = personal.payload.get("display_name") or "you"
    label = body.get("label")
    if isinstance(label, str) and label.strip():
        user_name = f"{display} ({label.strip()[:64]})"
    else:
        user_name = display
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name=RP_NAME,
        # A fresh, unpublished user handle for every passkey, never the root
        # public key: no other relying party can register a passkey under the
        # same handle. Nothing server-side reads the handle back; sign-in
        # matches credential ids.
        user_id=secrets.token_bytes(32),
        user_name=user_name,
        user_display_name=user_name,
        # A passkey proper: discoverable on the device, user-verified
        # (Face ID / Touch ID / PIN) — this is the Gate-1 access factor.
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=exclude or None,
    )

    # Two browsers can enroll concurrently on the same RP ID.  Challenges are
    # independently single-use; exact FIFO capacity bounds abandoned options.
    _prune_pending(reserve=1)
    challenge_key = _b64url(options.challenge)
    # A single-use nonce the enrollment statement binds (idkit.enrollment):
    # frozen here alongside the challenge so post_register can confirm the
    # root-signed statement is for THIS ceremony, not one replayed from another.
    nonce = secrets.token_hex(32)
    _pending[challenge_key] = {
        "rp_id": rp_id,
        "origin": origin,
        "nonce": nonce,
        "expires": _now() + PENDING_TTL_S,
    }
    return JSONResponse({
        "ok": True,
        "rp_id": rp_id,
        "origin": origin,
        "nonce": nonce,
        "options": json.loads(options_to_json(options)),
    })


def _client_challenge(credential: dict) -> str | None:
    """The challenge the authenticator actually signed over, from
    clientDataJSON — used ONLY to look up the pending ceremony; the
    cryptographic comparison is py_webauthn's."""
    try:
        raw = _b64url_decode(credential["response"]["clientDataJSON"])
        parsed = json.loads(raw)
        challenge = parsed.get("challenge")
        return challenge if isinstance(challenge, str) else None
    except Exception:
        return None


async def post_register(request: Request) -> JSONResponse:
    """Verify + store an authenticator's registration response.

    Body: ``{label?, credential: <RegistrationResponseJSON>}``.
    The pending ceremony is looked up by the challenge inside the
    response's clientDataJSON and CONSUMED (single use — a replay of the
    same response is a tested rejection). Verification is pinned to the
    tuple frozen at options time: challenge bytes, RP ID, origin.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard enrolls no passkeys"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("credential"), dict):
        return JSONResponse({"ok": False, "error": (
            "body must carry 'credential' — the JSON-serialized "
            "navigator.credentials.create() result"
        )}, status_code=400)
    label = body.get("label") or "This device"
    if not isinstance(label, str) or not label.strip() or len(label) > 120:
        return JSONResponse({"ok": False, "error": "label must be a short string"},
                            status_code=400)
    label = label.strip()

    credential = body["credential"]
    challenge_key = _client_challenge(credential)
    _prune_pending()
    pending = _pending.pop(challenge_key, None) if challenge_key else None
    if pending is None:
        return JSONResponse({"ok": False, "error": (
            "no pending passkey ceremony matches this response — request "
            "fresh registration options and retry (challenges are single-"
            "use and expire after 10 minutes)"
        )}, status_code=400)
    # The COMPLETION request must arrive on the same host the ceremony
    # was minted for (Codex finding 1): without this, a credential could
    # be stored bound to a host the user isn't actually on — passkeys
    # are domain-bound, so that row could never assert where the user
    # signs in. The ceremony is already consumed (single-use): a
    # cross-host completion burns it; re-request options on the right
    # host.
    rp_id, origin, rp_err = _rp_from_request(request)
    if rp_err is not None:
        return rp_err
    if rp_id != pending["rp_id"] or origin != pending["origin"]:
        return JSONResponse({"ok": False, "error": (
            f"this passkey ceremony was started on {pending['origin']} but "
            f"is being completed from {origin} — ceremonies must complete "
            "on the host that minted them; request fresh registration "
            "options from this host"
        )}, status_code=400)

    from webauthn import verify_registration_response
    from webauthn.helpers.exceptions import InvalidRegistrationResponse

    try:
        verification = verify_registration_response(
            credential=credential,
            expected_challenge=_b64url_decode(challenge_key),
            expected_rp_id=pending["rp_id"],
            expected_origin=pending["origin"],
            require_user_verification=True,
        )
    except InvalidRegistrationResponse as e:
        return JSONResponse({"ok": False, "error": (
            f"passkey registration did not verify: {e}"
        )}, status_code=400)
    except Exception as e:
        return JSONResponse({"ok": False, "error": (
            f"malformed passkey registration response: {e}"
        )}, status_code=400)

    credential_id = _b64url(verification.credential_id)

    # The root-signed enrollment statement (idkit.enrollment) is what turns this
    # row from an agent-writable claim into evidence. Verify it against the root
    # resolved from autonomy.identity.personal — NEVER the statement's own signer
    # (the fatal one-liner verify() warns about) — and confirm it describes the
    # credential THIS ceremony just registered.
    statement_data = body.get("statement")
    if not isinstance(statement_data, dict):
        return JSONResponse({"ok": False, "error": (
            "body must carry 'statement' — the root-signed enrollment statement"
        )}, status_code=400)
    try:
        personal = _personal_member()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the personal identity: {e}"},
                            status_code=500)
    if personal is None or not personal.payload.get("root_pub"):
        return JSONResponse({"ok": False, "error": (
            "no personal identity to verify the enrollment statement against"
        )}, status_code=409)
    from tools.network.idkit import enrollment
    from tools.network.idkit.errors import IdkitError
    try:
        statement = enrollment.verify(
            statement_data, root_pub=personal.payload["root_pub"],
        )
    except IdkitError as e:
        return JSONResponse({"ok": False, "error": (
            f"enrollment statement did not verify: {e}"
        )}, status_code=400)
    # The browser sends the COSE key exactly as the authenticator emitted it;
    # py_webauthn stores its canonical re-encoding. Compare canonical-to-canonical
    # with py_webauthn's own helpers, so a non-minimal-but-valid encoding from the
    # device is accepted while a wrong key is not. No round trip: both values are
    # already in hand from the single request.
    from webauthn.helpers import encode_cbor, parse_cbor
    try:
        _stmt_cose = encode_cbor(parse_cbor(bytes.fromhex(statement.credential_public_key)))
    except Exception:  # noqa: BLE001 — malformed key hex/CBOR is just a mismatch
        _stmt_cose = None
    _stmt_bad = next((name for name, ok in (
        ("credential_id", statement.credential_id == credential_id),
        ("credential_public_key", _stmt_cose == verification.credential_public_key),
        ("rp_id", statement.rp_id == pending["rp_id"]),
        ("origin", statement.origin == pending["origin"]),
        ("nonce", statement.nonce == pending.get("nonce")),
        ("initial_sign_count",
         statement.initial_sign_count == verification.sign_count),
    ) if not ok), None)
    if _stmt_bad is not None:
        return JSONResponse({"ok": False, "error": (
            "the enrollment statement does not match the registered credential "
            f"({_stmt_bad})"
        )}, status_code=400)
    # The PRF input this passkey evaluates on is the statement's SIGNED value.
    # A body that names a different one is refused rather than reconciled.
    if "prf_input" in body and body.get("prf_input") != statement.prf_input:
        return JSONResponse({"ok": False, "error": (
            "the enrollment statement does not match the registered credential "
            "(prf_input)"
        )}, status_code=400)

    try:
        existing = {row.key for row in _passkey_rows()}
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read enrolled passkeys: {e}"},
                            status_code=500)
    if credential_id in existing:
        return JSONResponse({"ok": False, "error": (
            "this credential is already enrolled on this dashboard"
        )}, status_code=409)

    raw_transports = (credential.get("response") or {}).get("transports") or []
    transports = [t for t in raw_transports
                  if isinstance(t, str) and t in PASSKEY_TRANSPORTS]
    payload = {
        "credential_id": credential_id,
        "public_key": _b64url(verification.credential_public_key),
        "sign_count": verification.sign_count,
        "rp_id": pending["rp_id"],
        "origin": pending["origin"],
        "label": label,
        "transports": transports,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if verification.aaguid:
        payload["aaguid"] = verification.aaguid
    device_type = getattr(verification, "credential_device_type", None)
    payload["backup_eligible"] = (
        getattr(device_type, "value", None) == "multi_device"
    )
    payload["backed_up"] = bool(
        getattr(verification, "credential_backed_up", False)
    )
    if statement.prf_input is not None:
        payload["prf_input"] = statement.prf_input
    payload["statement"] = statement.to_dict()
    try:
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                PASSKEY_SET_ID, PASSKEY_REVISION, credential_id, payload, org=None,
            )
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not store the credential: {e}"},
                            status_code=500)
    # A first passkey also flips the unlock gate on (fail-open-then-
    # enforce) — make enforcement see it immediately.
    from tools.dashboard import unlock_routes
    unlock_routes.bust_enforce_cache()
    _refresh_passkey_gate()
    return JSONResponse({"ok": True, "credential_id": credential_id,
                         "rp_id": pending["rp_id"], "label": label,
                         "transports": transports})


_LOCK_NOT_READ = ("This passkey can\u2019t be removed right now, because we can\u2019t check your lock. "
                  "Try again later.")
#: What is said by the passkey's part in the root policy (factor_roles).
_STILL_IN_THE_LOCK = {
    "individual": "This passkey still opens your vault. Remove it from the ways to unlock first.",
    "mfa-member": "This passkey is half of your Multi-Factor lock. Turn Multi-Factor off first, "
                  "or you couldn\u2019t unlock any more.",
    "none": "This passkey is still one of your ways to sign in. Remove it from them first.",
}


def _role_in_the_lock(credential_id: str) -> str | None:
    """The passkey's part in the root policy, None when the signed lock doesn't
    name it. Raises where there is no lock that can be read."""
    from tools.network.idkit.root_factor_policy import factor_roles, parse_armored_envelope
    lock = parse_armored_envelope(_personal_member().payload["armored_private_key"])
    roles = factor_roles(lock["policy"], lock["factors"], lock["access"])
    return next((roles[factor["factor_id"]]["root_role"] for factor in lock["factors"]
                 if factor.get("credential_id") == credential_id.rstrip("=")), None)


async def delete_passkey(request: Request) -> JSONResponse:
    """Remove an enrolled passkey (removeKey).

    Refused while the signed lock names it, on its own or as a part of
    Multi-Factor, and refused when the lock can't be read. It is taken out of
    the lock first, so that the list and the lock never disagree.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard enrolls no passkeys"},
                            status_code=502)
    credential_id = request.path_params.get("credential_id")
    try:
        rows = _passkey_rows()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read enrolled passkeys: {e}"},
                            status_code=500)
    target = next((m for m in rows
                   if m.payload.get("credential_id") == credential_id), None)
    if target is None:
        return JSONResponse({"ok": False, "error": (
            "no enrolled passkey has that credential id"
        )}, status_code=404)

    try:
        role = _role_in_the_lock(credential_id)
    except Exception:       # noqa: BLE001 - not known is not "no part of it"
        _LOG.warning("a passkey stays: the lock could not be read", exc_info=True)
        return JSONResponse({"ok": False, "error": _LOCK_NOT_READ}, status_code=503)
    if role is not None:
        return JSONResponse({"ok": False, "error": _STILL_IN_THE_LOCK[role]}, status_code=409)

    # The gate's sessions don't say which passkey opened them, so all end with
    # one: also of whoever is at the address just now, in the middle of a set-up.
    opened_nothing = _never_entered(target.payload)
    if not opened_nothing and (refused := _end_gate_sessions()) is not None:
        return refused
    try:
        with settings_ops.identity_write_context():
            settings_ops.exclude_setting(target.id, org=None)
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not remove the passkey: {e}"},
                            status_code=500)
    from tools.dashboard import unlock_routes
    unlock_routes.bust_enforce_cache()
    _refresh_passkey_gate(removed=not opened_nothing)
    return _with_sessions_ended(request, {"ok": True, "credential_id": credential_id}, removed=credential_id)


_CEREMONY_ERR_STACK_MAX = 4000
# Bounded like the Agent Test telemetry so the log cannot grow without limit.
MAX_CLIENT_ERRORS = 500


def _clip(value, limit=400):
    return "" if value is None else str(value)[:limit]


async def post_ceremony_error(request: Request) -> JSONResponse:
    """Capture a client-side ceremony failure so it survives past the browser.

    The factor and unlock ceremonies run their crypto in the BROWSER — the root
    never leaves the page (I1) — so their exceptions never reach the server on
    their own; before this they lived only in a red banner an operator on a phone
    cannot inspect (the same blind spot the network unlock-report closed). The
    failure is written to the dashboard log AND to a capped, personal-scoped
    append-only Settings log (``autonomy.identity.client-error``), trimmed to the
    most recent ``MAX_CLIENT_ERRORS`` exactly as the Agent Test telemetry bounds
    itself. DIAGNOSTIC ONLY: an error name/message/stack plus non-secret context
    (which transition, which factors are present). The client must never send —
    and this must never store — a password, PRF output, root seed, CEK, or armor
    plaintext; only failure descriptions and code locations belong here.
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - diagnostics must never 500
        body = {}
    if not isinstance(body, dict):
        body = {}

    ctx = body.get("context")
    entry = {
        "ceremony": _clip(body.get("ceremony"), 80) or "unknown",
        "action": _clip(body.get("action"), 80),
        "name": _clip(body.get("name"), 120),
        "message": _clip(body.get("message"), 600),
        "stack": _clip(body.get("stack"), _CEREMONY_ERR_STACK_MAX),
        "context": _clip(
            json.dumps(ctx, sort_keys=True) if isinstance(ctx, (dict, list)) else ctx, 600,
        ),
        "recorded_at": time.time(),
    }
    _LOG.warning(
        "client ceremony error: ceremony=%s action=%s name=%s message=%s "
        "context=%s\n%s",
        entry["ceremony"], entry["action"] or "-", entry["name"] or "-",
        entry["message"] or "-", entry["context"] or "-", entry["stack"],
    )
    if not _mock_mode():
        try:
            from tools.graph.schemas.client_error import (
                CLIENT_ERROR_REVISION, CLIENT_ERROR_SET_ID,
            )
            with settings_ops.identity_write_context():
                settings_ops.append_log_entries(
                    CLIENT_ERROR_SET_ID, CLIENT_ERROR_REVISION,
                    [(str(uuid.uuid4()), entry)], org=None,
                )
                members = list(settings_ops.read_owned_set(
                    CLIENT_ERROR_SET_ID, org=None).members)
                members.sort(
                    key=lambda m: (float(m.payload.get("recorded_at") or 0),
                                   m.created_at, m.id),
                    reverse=True,
                )
                stale = [m.id for m in members[MAX_CLIENT_ERRORS:]]
                if stale:
                    settings_ops.remove_raw_settings(stale, org=None)
        except Exception as exc:  # noqa: BLE001 - diagnostics must never 500
            _LOG.warning("client ceremony error not persisted: %s", exc)
    return JSONResponse({"ok": True})


async def get_ceremony_errors(request: Request) -> JSONResponse:
    """The most recent client ceremony failures, newest first (bounded)."""
    try:
        limit = min(int(request.query_params.get("limit", "50")), MAX_CLIENT_ERRORS)
    except (TypeError, ValueError):
        limit = 50
    from tools.graph.schemas.client_error import CLIENT_ERROR_SET_ID
    members = list(settings_ops.read_owned_set(CLIENT_ERROR_SET_ID, org=None).members)
    members.sort(
        key=lambda m: (float(m.payload.get("recorded_at") or 0), m.created_at, m.id),
        reverse=True,
    )
    return JSONResponse({"errors": [m.payload for m in members[:limit]]})


def _oxford(items: list) -> str:
    """"a", "a and b", "a, b, and c" — the affected-scope lists the flag
    balloons and the restart prompt read."""
    items = [str(x) for x in items]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _refused_since(since: object) -> str:
    """"8pm" — a short local-clock stamp for the first refusal, or '' when
    it isn't known. The count matters; when it started makes it legible."""
    if not isinstance(since, (int, float)):
        return ""
    try:
        return time.strftime("%-I%p", time.localtime(since)).lower()
    except Exception:
        return ""


def _service_certificate_message(item: dict, scope: str, message) -> dict:
    """The catalog message for one persona Service TLS pair. Certbot's own
    error text stays in the Published Links banner and the attempt log; the
    tile names the state only."""
    state = item.get("state")
    if state == "issuance_failed":
        held = item.get("next_attempt_at")
        if held:
            at = time.strftime("%H:%M:%S UTC", time.gmtime(held))
            return message("certificates.service.failed_retrying", scope=scope, at=at)
        return message("certificates.service.failed", scope=scope)
    if state == "issuing":
        return message("certificates.service.issuing", scope=scope)
    if state == "missing":
        return message("certificates.service.missing", scope=scope)
    if state == "expired":
        return message("certificates.service.expired", scope=scope)
    if state == "renewal_due":
        return message("certificates.service.renewal_due", scope=scope)
    return message("certificates.service.current", scope=scope)


async def get_unlock_state(request: Request) -> JSONResponse:
    """Pre-auth status for the profile/locked-screen flag tray.

    Seven live indicators the tray (static/js/identity-indicator.js) renders,
    each ``{needs: bool, detail: str, value?: str, ...}``. ``needs`` lights the
    tile amber; ``detail`` is the balloon text (what the flag IS when dim, what
    is broken when lit); ``value`` is the corner readout. The three cold-vault
    signals (identity, delegate, session) are read directly; the infra signals
    (certificate, tunnel, sync, approvals) are best-effort and degrade to a
    non-alarming "unavailable" rather than fabricate a state — a false green
    here would be worse than a dim tile. The ``sync`` flag asks each serving
    connector, over the control channel the CLI already uses, whether it is
    armed (holds its memory-only credential) and current (running the installed
    code); a scope never set up to serve is a quiet note, never a lit tile.
    """
    from tools.dashboard.operator_messages import message, render_all
    from tools.dashboard.unlock_routes import _VAULT_CACHE, session_from_request

    flags: dict = {}

    def tile(messages: list, **fields) -> dict:
        """One flag: its catalog messages and the detail they render."""
        return {**fields, "detail": render_all(messages), "messages": messages}

    # domain — the personal identity is anchored to this dashboard.
    try:
        personal = _personal_member()
        anchored = bool(personal is not None
                        and personal.payload.get("armored_private_key"))
    except Exception:
        anchored = False
    flags["domain"] = tile(
        [message("domain.anchored") if anchored else message("domain.missing")],
        needs=not anchored)

    # Personal unattended reads need the audited decryption recipient, not
    # membership authority or a signing delegate.
    try:
        delegate = _VAULT_CACHE.get("audited_delegate")
    except Exception:
        delegate = None

    # ttl — how long this dashboard session stays open.
    try:
        session = session_from_request(request)
    except Exception:
        session = None
    if not session:
        flags["ttl"] = tile([message("ttl.signed_out")], needs=True)
    else:
        remaining = int(session.get("exp") or 0) - int(_now())
        low = remaining < 3600
        hours = max(0, remaining // 3600)
        flags["ttl"] = tile(
            [message("ttl.low") if low else message("ttl.remaining", hours=hours)],
            needs=low)

    # The same tile covers personal warmth and organization signing-key health.
    if session:
        try:
            from tools.dashboard import org_storage_delegate
            flags["agent"] = await asyncio.to_thread(
                org_storage_delegate.status,
                warm=delegate is not None, now_ms=int(_now() * 1000))
        except Exception:
            _LOG.exception("organization delegate status unreadable")
            flags["agent"] = tile([message("agent.unreadable")],
                                  needs=True, value="Unknown")
    else:
        # This endpoint is available before authentication: do not disclose orgs.
        flags["agent"] = tile([message("agent.signed_out")],
                              needs=True, value="Sign in")

    # certificates + sync are two questions about the SAME set of serving
    # connectors, so one pass over the serving scopes computes both. A scope
    # that was never set up to serve (no cert row at all) is a
    # quiet fact, not a fault: it must never light the tray, or the tray stays
    # permanently amber for something that isn't broken (bead auto-sdrsa).
    cert_states: list[dict] = []  # actual state of every relevant certificate
    cert_never: list = []       # scopes never provisioned to serve (quiet note)
    serving_setup: list = []    # scopes provisioned to serve (any cert row)
    provisioned: list = []      # (raw scope, label) for every scope above
    sync_unarmed: list = []     # serving scopes holding no credential
    sync_stale: list = []       # serving scopes running older code than on disk
    sync_refusals = 0
    sync_since = None
    try:
        from tools.dashboard import link_serving_supervisor as _sup
        from tools.network import build_version as _bv

        try:
            disk_commit = _bv.disk_head()
        except Exception:
            disk_commit = None
        try:
            serving_scopes = _sup._discover_startup_orgs()
        except Exception:
            serving_scopes = []

        for scope in serving_scopes:
            try:
                cert_status = _sup.serve_cert_state(scope).get("status", "missing")
            except Exception:
                continue
            label = scope
            if cert_status == "missing":
                cert_never.append(label)
                continue
            serving_setup.append(label)
            provisioned.append((scope, label))
            if cert_status == "ok":
                cert_states.append({"scope": label, "state": "current", "message":
                                    message("certificates.serving.current", scope=label)})
            elif cert_status == "expired":
                cert_states.append({"scope": label, "state": "expired", "message":
                                    message("certificates.serving.expired", scope=label)})
            elif cert_status == "legacy-root-signed":
                # Not broken — superseded. Say what the operator must DO,
                # since a sign-in is the entire repair.
                cert_states.append({"scope": label, "state": "renewal_due", "message":
                                    message("certificates.serving.legacy", scope=label)})
            else:
                cert_states.append({"scope": label, "state": "issuance_failed", "message":
                                    message("certificates.serving.invalid", scope=label)})
            # Fleet sync is anchored on the PERSONAL root: activate_local_runtime
            # publishes the fleet-runtime credential with org=None, so ONLY the
            # personal connector is ever armed for Fleet sync. A shared org's
            # database does not sync over the personal engine, so its connector
            # reports fleet_runtime_configured=False by design and holds no
            # sync credential BECAUSE IT NEVER SHOULD. Asking the org scopes the
            # fleet-sync question invented a fault that cannot exist — it lit the
            # tray with "these organizations hold no serving
            # credential" on connectors that are behaving exactly as intended.
            # fleet_doctor already skips org scopes for this check (644c88d74);
            # the tray must too. So the fleet-sync questions (armed? current
            # code? refusing pulls?) are asked of the personal scope alone; org
            # serve certs are still checked above, because an org connector does
            # serve its own grant-gated targets — that is a different question.
            if scope != "personal":
                continue
            try:
                reply = _sup.control(scope, "connector-status", {})
            except Exception:
                # The personal connector won't answer — from the fleet's side it
                # is refusing every sync pull; count it as unarmed.
                sync_unarmed.append(label)
                continue
            if not reply.get("fleet_runtime_configured"):
                sync_unarmed.append(label)
            process_commit = reply.get("process_commit")
            if disk_commit and process_commit and process_commit != disk_commit:
                sync_stale.append(label)
            try:
                sync_refusals += int(reply.get("locked_refusals") or 0)
            except (TypeError, ValueError):
                pass
            since = reply.get("locked_refusal_since")
            if isinstance(since, (int, float)) and (
                sync_since is None or since < sync_since
            ):
                sync_since = since
        # The persona wildcard TLS pair is the second certificate lifecycle
        # carried by this same operator-facing flag. It is relevant once this
        # node is configured to serve at least one scope; it is not a new
        # identity flag or a second key-unlock concept.
        from tools.dashboard import service_certificate_manager as _service_tls
        for item in _service_tls.certificate_states():
            scope = f"{item['org']} / {item['persona_label']}"
            cert_states.append({
                "scope": scope,
                "state": item["state"],
                "message": _service_certificate_message(item, scope, message),
            })
        cert_available = True
    except Exception:
        cert_available = False

    if not cert_available:
        flags["certificates"] = tile([message("certificates.unavailable")],
                                     needs=False, value="")
    else:
        labels = {
            "missing": "Missing",
            "issuing": "Issuing",
            "current": "Current",
            "renewal_due": "Renewal due",
            "expired": "Expired",
            "issuance_failed": "Issuance failed",
        }
        priority = {
            "issuance_failed": 5,
            "expired": 4,
            "missing": 3,
            "issuing": 2,
            "renewal_due": 1,
            "current": 0,
        }
        headline = max(
            cert_states,
            key=lambda item: priority.get(item["state"], 5),
            default={"state": "current"},
        )["state"]
        problems = [item for item in cert_states if item["state"] != "current"]
        shown = [item["message"] for item in (problems or cert_states)]
        cert = tile(
            shown or [message("certificates.all_current")],
            needs=bool(problems),
            scopes=sorted(item["scope"] for item in problems),
            value=labels[headline],
            state=headline,
        )
        if cert_never:
            note = message(
                "certificates.not_serving.one" if len(cert_never) == 1
                else "certificates.not_serving.many",
                orgs=_oxford(sorted(cert_never)))
            cert["note"] = render_all([note])
            cert["note_messages"] = [note]
        flags["certificates"] = cert

    # Only the fleet's DESIGNATED tunnel server ever holds a serving credential:
    # the relay does not yet support multi-homed tunnels, so exactly one machine
    # runs the tunnel and every other machine syncs THROUGH it, not with it. A
    # machine that is not designated holds no serving credential by design and
    # never will until it is designated — reporting that as a fault raises an
    # alarm on a machine behaving exactly as intended, and its "unlock with your
    # root" remedy does nothing because unlocking cannot arm a non-server. So we
    # consult tunnel-server designation before treating a missing credential as a
    # problem, exactly as fleet_doctor was corrected to do for org scopes
    # (644c88d74). Only a MANAGED fleet has a designated leader; an unmanaged
    # (legacy single-node) install keeps the original serve-everywhere behavior.
    # Computed BEFORE the tunnel/sync flags because both gate on it.
    # May this machine serve at all? Since auto-clune.7 (activated at
    # 46eed6d5) every authorized machine runs its own connector, so this is
    # tunnel_serving_permitted() and NOT state().allowed. The latter is the
    # singular-ownership election for credential refresh, usage-row
    # maintenance and enrollment targeting -- gating the tunnel tile on it
    # told every machine but one that having no tunnel was expected, which
    # made a genuinely dead connector read as normal.
    tunnel_permitted = True
    try:
        from tools.network import fleet_tunnel_server
        tunnel_permitted = fleet_tunnel_server.tunnel_serving_permitted()[0]
    except Exception:
        pass

    # tunnel — is THIS dashboard reachable from outside. Every authorized
    # machine runs its own tunnel now, so a missing tunnel here is
    # expected, not a fault (same rule as the sync flag). Where serving is
    # permitted, serving() is a deterministic control-socket handshake: a dead
    # connector reads Down, never a swallowed "unavailable". (Before
    # ServingSupervisor.serving() existed this call AttributeError'd every
    # time and the except below silently degraded the tile to "unavailable",
    # so it could never show Down — the false-green root cause.)
    if not tunnel_permitted:
        flags["tunnel"] = tile([message("tunnel.not_permitted")],
                               needs=False, value="")
    else:
        try:
            from tools.dashboard.link_serving_supervisor import get_supervisor
            supervisor = get_supervisor()
        except Exception:
            supervisor = None
        if supervisor is None:
            flags["tunnel"] = tile([message("tunnel.unavailable")],
                                   needs=False, value="")
        else:
            # serving() is contractually non-raising, so it is called OUTSIDE a
            # blanket except. Wrapping it was how the missing-method bug read as
            # a green tile for weeks; a contract violation should surface, not
            # be laundered into "unavailable".
            # ASK EVERY PROVISIONED SCOPE, not only personal. Since auto-clune.7
            # (46eed6d5) a machine serves each org it holds a cert and grant
            # for, as its own connector process that can fail on its own. This
            # tile asked serving() with no argument, which defaults to the
            # personal scope, so an org connector could be dead for hours while
            # the tile read "Up" -- observed live on sjc-2 2026-09-09, three org
            # connectors exiting every watchdog interval on a cold vault
            # ("no runtime machine key is available for this scope") with every
            # indicator green.
            #
            # A scope never provisioned to serve is NOT included: `provisioned`
            # is built from the cert loop above, which already drops the
            # no-cert-row case as a quiet fact (auto-sdrsa). And this asks only
            # "does this connector answer as serving", never the fleet-sync
            # question -- org connectors report fleet_runtime_configured=False
            # BY DESIGN, and asking them that invented a fault that could not
            # exist. Liveness and armed-for-sync are different questions.
            from tools.dashboard.link_serving_supervisor import (
                scopes_not_serving,
            )
            down = scopes_not_serving(provisioned or None)
            # The personal tunnel is the registry's relay: for a person who
            # did not opt in to registering (auto-m2op1) it not serving is
            # their choice, never a fault on this tile.
            personal_expected_down = False
            if "personal" in down:
                try:
                    from tools.dashboard import registration_choice
                    personal_expected_down = not registration_choice.registry_enabled()
                except Exception:
                    personal_expected_down = False
            if personal_expected_down:
                down = [label for label in down if label != "personal"]
            personal_down = any(
                label in ("personal",) for label in down
            )
            serving = not down
            if serving and personal_expected_down:
                tunnel_message = message("tunnel.not_registered")
            elif serving:
                tunnel_message = message("tunnel.up")
            elif personal_down:
                tunnel_message = message("tunnel.personal_down")
            else:
                # State the observation, name no cause, prescribe no remedy.
                # This probe knows one thing: the connector did not answer its
                # control socket as serving. It does not know WHY, and the
                # first version of this string guessed — it copied the phrase
                # from link_serving's own exit message ("the vault is not warm
                # yet") and told the operator to unlock with their root key.
                # Live on sjc-2 2026-09-10 that was false twice over: the vault
                # WAS warm, and the connectors' actual blocker is that nothing
                # ever arms an org scope's runtime cache (auto-oj5pt), which no
                # unlock can change. The operator did as instructed and nothing
                # happened. A tile that invents a cause is worse than a tile
                # that reports a fault, because it spends the reader's time on
                # the wrong repair.
                if len(down) == 1:
                    tunnel_message = message("tunnel.orgs_down.one", orgs=down[0])
                else:
                    tunnel_message = message("tunnel.orgs_down.many",
                                             count=len(down), orgs=", ".join(down))
            flags["tunnel"] = tile(
                [tunnel_message],
                needs=bool(down),
                value=("" if personal_expected_down else "Up") if serving
                else ("Down" if personal_down else "Degraded"),
                scopes=down,
            )

    # sync — can the fleet's other machines sync WITH this one. Lit ONLY when a
    # serving connector is unarmed (holds no credential — the memory-only one
    # that dies on restart), which the root ceremony fixes. It deliberately
    # does NOT light on "the connector's git commit differs from disk": that is
    # a developer deploy-hygiene probe (fleet_doctor's STALE-CODE top line),
    # not a user sync fault — it fires on ANY code change, including a frontend
    # edit that cannot affect sync at all, and actual schema/version
    # incompatibility is guarded exactly and cross-machine by the
    # compatibility digest (the "Paused" state), not by a local commit compare.
    # The scopeless (org=None) and "personal" scopes resolve to the SAME
    # database, so a label under both names is reported once (bead auto-9yp8r).
    unarmed_scopes = sorted(set(sync_unarmed))
    # sync_stale (connector commit != disk) is intentionally NOT surfaced here;
    # it remains a fleet_doctor developer diagnostic.
    stale_scopes = sorted(set(sync_stale))
    if not tunnel_permitted:
        # This machine may not serve at all, so holding no serving credential
        # is expected, not a fault. Report it quietly and never light.
        flags["sync"] = tile(
            [message("sync.not_permitted")],
            needs=False, value="", unarmed=[], stale=[], scopes=[],
            count=0, since=None)
    else:
        sync_needs = bool(unarmed_scopes)
        if sync_needs:
            sync_messages = [message("sync.cannot_sync")]
            if sync_refusals:
                since = _refused_since(sync_since)
                if sync_refusals == 1:
                    sync_messages.append(
                        message("sync.refused.one_since", since=since) if since
                        else message("sync.refused.one"))
                else:
                    sync_messages.append(
                        message("sync.refused.many_since", count=sync_refusals, since=since)
                        if since else message("sync.refused.many", count=sync_refusals))
            # Only the personal fleet connector serves sync, so name it in plain
            # words — never the internal scope label ("personal"), which is
            # jargon to the operator.
            sync_messages.append(message("sync.no_credential"))
            sync_value = "Locked"
        else:
            sync_messages = [message("sync.idle")]
            sync_value = "Serving" if serving_setup else ""
        flags["sync"] = tile(
            sync_messages,
            needs=sync_needs, value=sync_value, unarmed=unarmed_scopes,
            stale=[], scopes=unarmed_scopes, count=sync_refusals, since=sync_since)

    # approvals — requests waiting on you. Not yet wired to a live pending count
    # (there is no clean count accessor); honest no-alert default until it is.
    flags["approvals"] = tile([message("approvals.none")], needs=False)

    return JSONResponse(flags)


ROUTES = [
    Route("/api/identity/status", get_status, methods=["GET"]),
    Route("/api/identity/unlock-state", get_unlock_state, methods=["GET"]),
    Route("/api/identity/personal", get_personal, methods=["GET"]),
    Route("/api/identity/personal", post_personal, methods=["POST"]),
    Route("/api/identity/unfinished/start-again", start_setup_again, methods=["GET", "POST"]),
    Route("/api/identity/unfinished/carry", post_carry, methods=["POST"]),
    Route("/api/identity/unfinished/carry/take", post_carry_take, methods=["POST"]),
    Route("/api/identity/profile", get_profile, methods=["GET"]),
    Route("/api/identity/profile", patch_profile, methods=["PATCH"]),
    Route("/api/identity/profile/avatar", post_avatar, methods=["POST"]),
    Route("/api/identity/profile/avatar", delete_avatar, methods=["DELETE"]),
    Route("/api/identity/personal-persona", post_personal_persona, methods=["POST"]),
    Route("/api/identity/factor-policy", get_factor_policy, methods=["GET"]),
    Route("/api/identity/factor-policy/preview", post_factor_policy_preview,
          methods=["POST"]),
    Route("/api/identity/factor-policy/commit", post_factor_policy_commit,
          methods=["POST"]),
    Route("/api/identity/factors/{factor_id}/metadata", patch_factor_metadata,
          methods=["PATCH"]),
    Route(
        "/api/identity/factors/{factor_id}/recipients/"
        "{recipient_public_key}/metadata",
        patch_factor_recipient_metadata,
        methods=["PATCH"],
    ),
    Route("/api/identity/passkey/register-options", post_register_options,
          methods=["POST"]),
    Route("/api/identity/passkey/register", post_register, methods=["POST"]),
    Route("/api/identity/passkey/{credential_id}", delete_passkey,
          methods=["DELETE"]),
    Route("/api/identity/ceremony-error", post_ceremony_error, methods=["POST"]),
    Route("/api/identity/ceremony-error", get_ceremony_errors, methods=["GET"]),
]
