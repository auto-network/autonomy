"""The dashboard's side of its passkey gate (graph://c9d72ea4-feb, option O2d).

The gate helper (tools/network/passkey_gate.py) runs beside the Service
gateway and checks passkeys; this module owns the state it checks against:

* the gate record, ``autonomy.dashboard.passkey-gate`` (personal-homed):
  enrolled gate passkeys and the enrollment state;
* the one-time enrollment token: its sha256 in the record, its plaintext in
  the machine vault while enrollment is open (the onboarding reach step and
  the Remote access screen show the link until it is used or expires);
* the helper's runtime directory under the memory-backed keycache: the
  record's projection (``gate.json``), the cookie key and the helper
  secret, rewritten whenever the record changes, read by the helper on
  every request (no restart);
* the two callbacks the helper makes over the dashboard's plain listener,
  authenticated with a scoped service token minted for exactly those two
  routes (the dashboard's existing machine-credential primitive, as the
  voice gateway and the dispatcher use): a verified registration (which
  closes enrollment) and a new sign count. The plaintext token is the
  ``helper-secret`` file in the helper's runtime directory.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import json
import logging
import os
import secrets
import subprocess
import threading
import time
from pathlib import Path

from tools.dashboard.api_auth import ApiPrincipalKind, principal_from_request
from tools.dashboard.dao import auth_db
from tools.dashboard.service_auth import RUNTIME_ROOT, own_folder
from tools.graph import settings_ops
from tools.graph.schemas.dashboard_passkey_gate import (
    PASSKEY_GATE_KEY, PASSKEY_GATE_REVISION, PASSKEY_GATE_SET_ID,
)
from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID
from tools.network import passkey_gate as helper
from tools.network.storagekit.memory_cache import assert_memory_backed

logger = logging.getLogger(__name__)

HELPER_ID = helper.HELPER_ID
#: A one-time enrollment token is good for ten minutes (graph://c9d72ea4-feb Q2).
ENROLLMENT_TTL_S = 600
#: First-use passkeys awaiting Central approval: at most this many at once (a
#: public page can register them, so the operator's inbox is bounded), each
#: forgotten after an hour, as long as its approval stays open.
PENDING_MAX = 3
PENDING_TTL_S = 3600
#: The credential fields a trusted gate passkey keeps.
_CREDENTIAL_FIELDS = ("credential_id", "public_key", "sign_count", "transports", "rp_id", "created_at")
COOKIE_VAULT_KEY = "dashboard-passkey-cookie"
HELPER_VAULT_KEY = "dashboard-passkey-helper"
TOKEN_VAULT_KEY = "dashboard-passkey-enrollment"
#: The helper's service credential: a scoped service token good for exactly
#: its two callback routes, named so the routes can recognise its principal.
HELPER_TOKEN_NAME = "dashboard-passkey"
HELPER_TOKEN_TTL_S = 7 * 86400
HELPER_TOKEN_REMINT_S = 86400
HELPER_CAPABILITIES = (
    {"method": "POST", "path": helper.REGISTERED_PATH},
    {"method": "POST", "path": helper.SIGN_COUNT_PATH},
    {"method": "POST", "path": helper.HANDOFF_PATH},
)
#: Changes whenever the capability list does, so a token minted for an older
#: list is replaced instead of reused (it would lack the new route).
_CAPABILITIES_DIGEST = hashlib.sha256(
    json.dumps(HELPER_CAPABILITIES, sort_keys=True).encode()).hexdigest()[:16]

#: Every read-check-write of the record runs under this lock and re-reads
#: inside it: two registrations racing on one token must enroll exactly one
#: passkey (F3), and the helper's callbacks arrive on worker threads.
_record_lock = threading.RLock()


def _utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ── the record ────────────────────────────────────────────────────────────

def record() -> dict:
    """The gate record, or its empty shape before any enrollment."""
    row = settings_ops.read_set_key(PASSKEY_GATE_SET_ID, PASSKEY_GATE_KEY, org=None, peers=[])
    if row is None:
        return {"credentials": [], "enrollment": None, "pending": [], "updated_at": _utc_now()}
    payload = dict(row["payload"])
    payload.setdefault("credentials", [])
    payload.setdefault("enrollment", None)
    payload.setdefault("pending", [])
    return payload


def _save(payload: dict) -> dict:
    payload = dict(payload)
    payload["updated_at"] = _utc_now()
    if payload.get("enrollment") is None:
        payload.pop("enrollment", None)
    settings_ops.upsert_by_key(PASSKEY_GATE_SET_ID, PASSKEY_GATE_REVISION, PASSKEY_GATE_KEY, payload, org=None)
    return record()


def enrolled_count() -> int:
    return len(record().get("credentials") or [])


def credentials_summary(hostname: str | None = None) -> list[dict]:
    """The passkeys that open the gate, as the Remote access control lists
    them: id, when enrolled, transports and sign count. Never the public key.

    With *hostname* (the dashboard's address) the personal identity's
    passkeys for that exact host are listed too, ``source: "identity"``: the
    gate accepts them since one passkey opens gate and dashboard (operator,
    2026-12-03), and leaving them out showed "Reachable · no passkey" and
    "0 enrolled" to a person signed in through one (macOS run, 2026-12-04).
    They are managed in Credentials, not revoked here."""
    rows = []
    own = set()
    for row in record().get("credentials") or []:
        own.add(row.get("credential_id"))
        rows.append({
            "credential_id": row.get("credential_id"),
            "created_at": row.get("created_at"),
            "transports": list(row.get("transports") or []),
            "sign_count": int(row.get("sign_count") or 0),
            "source": "gate",
        })
    if hostname:
        for row in identity_credentials(hostname, exclude=own):
            rows.append({
                "credential_id": row["credential_id"],
                "created_at": None,
                "transports": list(row.get("transports") or []),
                "sign_count": int(row.get("sign_count") or 0),
                "source": "identity",
            })
    return rows


def enrollment_state(now: float | None = None) -> dict:
    """``{open, expires_at}`` as the status routes report it."""
    enrollment = record().get("enrollment") or {}
    now = time.time() if now is None else now
    is_open = bool(enrollment.get("open")) and float(enrollment.get("expires_at") or 0) > now
    return {"open": is_open, "expires_at": enrollment.get("expires_at") if is_open else None}


# ── enrollment token ──────────────────────────────────────────────────────

def open_enrollment(*, opened_by: str, now: float | None = None) -> dict:
    """Mint a fresh one-time token, record its hash and expiry, keep its
    plaintext in the machine vault while open. Returns ``{token, expires_at}``.
    Re-opening replaces any earlier token."""
    now = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    expires_at = int(now + ENROLLMENT_TTL_S)
    with _record_lock:
        payload = record()
        payload["enrollment"] = {
            "open": True, "token_sha256": helper.token_sha256(token),
            "expires_at": expires_at, "opened_by": opened_by,
        }
        _save(payload)
        settings_ops.write_by_key(MACHINE_VAULT_AUDITED_SET_ID, 1, TOKEN_VAULT_KEY,
                                  {"value": json.dumps({"token": token, "expires_at": expires_at})}, org="machine")
        _rematerialize()
    return {"token": token, "expires_at": expires_at}


def close_enrollment() -> None:
    with _record_lock:
        payload = record()
        if payload.get("enrollment"):
            payload["enrollment"] = None
            _save(payload)
        _clear_token()
        _rematerialize()


def open_token(now: float | None = None) -> dict | None:
    """The plaintext token while enrollment is open, else None (the vault
    row is read only here; a cold vault reads as no token)."""
    state = enrollment_state(now)
    if not state["open"]:
        return None
    try:
        row = settings_ops.read_set_key(MACHINE_VAULT_AUDITED_SET_ID, TOKEN_VAULT_KEY, org="machine", peers=[])
        value = json.loads(row["payload"]["value"]) if row else None
    except Exception:
        return None
    if not isinstance(value, dict) or not value.get("token"):
        return None
    if helper.token_sha256(value["token"]) != (record().get("enrollment") or {}).get("token_sha256"):
        return None
    return {"token": value["token"], "expires_at": state["expires_at"]}


def enrollment_url(origin: str | None, now: float | None = None) -> str | None:
    token = open_token(now)
    if not token or not origin:
        return None
    return f"{origin}/oauth2/enroll?token={token['token']}"


def _clear_token() -> None:
    try:
        settings_ops.write_by_key(MACHINE_VAULT_AUDITED_SET_ID, 1, TOKEN_VAULT_KEY, {"value": "{}"}, org="machine")
    except Exception:
        logger.warning("could not clear the enrollment token from the machine vault", exc_info=True)


# ── the helper's callbacks ────────────────────────────────────────────────

class GateRefusal(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def register_credential(body: dict, *, now: float | None = None) -> dict:
    """The helper verified a registration under the open token: record the
    credential and close enrollment. One passkey per token, by construction.
    A registration without a token is a first use (trust on first use,
    operator 2026-10-29): it is held as pending and the operator approves or
    declines it in Central (:func:`register_pending`)."""
    token = body.get("token") if isinstance(body, dict) else None
    if not token:
        return register_pending(body if isinstance(body, dict) else {}, now=now)
    credential = _credential_from(body)
    with _record_lock:
        payload = record()  # re-read under the lock: the token is spent by the first winner
        if not helper.enrollment_open(payload, token, now=now):
            raise GateRefusal("enrollment_closed", 403)
        if any(row.get("credential_id") == credential["credential_id"] for row in payload["credentials"]):
            raise GateRefusal("credential_exists", 409)
        payload["credentials"] = [*payload["credentials"], credential]
        payload["enrollment"] = None
        saved = _save(payload)
        _clear_token()
        _rematerialize()
    return saved


def _credential_from(body: dict) -> dict:
    try:
        return {
            "credential_id": str(body["credential_id"]),
            "public_key": str(body["public_key"]),
            "sign_count": int(body["sign_count"]),
            "transports": [t for t in (body.get("transports") or []) if isinstance(t, str)],
            "rp_id": str(body["rp_id"]),
            "created_at": _utc_now(),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise GateRefusal("invalid_credential", 400) from exc


def _pending_live(rows: list, now: float) -> list:
    """Pending rows younger than PENDING_TTL_S (the rest are forgotten)."""
    from datetime import datetime

    kept = []
    for row in rows:
        try:
            created = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        if now - created < PENDING_TTL_S:
            kept.append(row)
    return kept


def _approvals():
    from tools.dashboard.attention_routes import approval_runtime

    return approval_runtime().approvals


def register_pending(body: dict, *, now: float | None = None) -> dict:
    """A first-use passkey the helper verified without a token: hold it as
    pending and open a Central approval naming the host, the device and the
    address it came from. Returns ``{"pending": True, "approval_id"}``."""
    from tools.dashboard import passkey_gate_central

    now = time.time() if now is None else now
    credential = _credential_from(body)
    host = body.get("host")
    if not isinstance(host, str) or not host:
        raise GateRefusal("invalid_credential", 400)
    with _record_lock:
        payload = record()
        pending = _pending_live(payload.get("pending") or [], now)
        known = {row.get("credential_id") for row in [*payload["credentials"], *pending]}
        if credential["credential_id"] in known:
            raise GateRefusal("credential_exists", 409)
        if len(pending) >= PENDING_MAX:
            raise GateRefusal("too_many_pending", 429)
        approval = _approvals().create_from_producer(
            passkey_gate_central.KIND, passkey_gate_central.PRODUCER,
            passkey_gate_central.request_body(credential["credential_id"], host, body.get("user_agent")))
        payload["pending"] = [*pending, {**credential, "host": host,
                                         "approval_id": approval.approval_id}]
        _save(payload)
        _rematerialize()
    logger.info("passkey gate: first-use passkey at %s awaits approval %s", host, approval.approval_id)
    return {"pending": True, "approval_id": approval.approval_id}


def pending_state(approval_id: str) -> str | None:
    """``pending`` while the approval's passkey waits, ``trusted`` once it
    is a gate credential, else None (declined, expired or forgotten)."""
    payload = record()
    for row in payload.get("pending") or []:
        if row.get("approval_id") == approval_id:
            return "pending"
    for row in payload["credentials"]:
        if row.get("approval_id") == approval_id:
            return "trusted"
    return None


def apply_decision(approval_id: str, granted: bool) -> bool:
    """The operator decided a first-use passkey: a Grant makes it a gate
    credential, anything else forgets it. Idempotent; False when nothing
    here was waiting on *approval_id*."""
    with _record_lock:
        payload = record()
        row = next((r for r in payload.get("pending") or [] if r.get("approval_id") == approval_id), None)
        if row is None:
            return False
        payload["pending"] = [r for r in payload["pending"] if r is not row]
        if granted and not any(c.get("credential_id") == row["credential_id"] for c in payload["credentials"]):
            trusted = {name: row[name] for name in _CREDENTIAL_FIELDS}
            trusted["approval_id"] = approval_id
            payload["credentials"] = [*payload["credentials"], trusted]
        _save(payload)
        _rematerialize()
    logger.info("passkey gate: first-use passkey %s %s", approval_id, "trusted" if granted else "dropped")
    return True


def update_sign_count(credential_id: str, sign_count: int) -> None:
    with _record_lock:
        payload = record()
        for row in payload["credentials"]:
            if row.get("credential_id") == credential_id and int(sign_count) > int(row.get("sign_count") or 0):
                row["sign_count"] = int(sign_count)
                _save(payload)
                _rematerialize()
                return


def revoke_credential(credential_id: str) -> dict:
    """Drop the passkey AND rotate the gate cookie key: a gate cookie is not
    bound to a credential, so a lost device's session (U4) would otherwise
    keep access until its 12 hours ran out. Every existing cookie is refused
    from the next request. The key first: whatever fails, the passkey is still
    listed and the same act can be done again."""
    with _record_lock:
        payload = record()
        kept = [row for row in payload["credentials"] if row.get("credential_id") != credential_id]
        if len(kept) == len(payload["credentials"]):
            raise GateRefusal("unknown_credential", 404)
        rotate_cookie_secret()
        payload["credentials"] = kept
        saved = _save(payload)
        _rematerialize()
        end_sessions_since()
    return saved


def in_use() -> bool:
    """Whether this computer has a gate that may have let somebody in."""
    return (runtime_dir() / COOKIE_FILE).exists() or settings_ops.read_set_key(
        MACHINE_VAULT_AUDITED_SET_ID, COOKIE_VAULT_KEY, org="machine", peers=[]) is not None


def end_sessions() -> None:
    """Every session of the gate ends with the next request; nothing where
    there is no gate. Raises when it can't be done."""
    with _record_lock:
        if in_use():
            rotate_cookie_secret()


def end_sessions_since() -> None:
    """Once more after a passkey is off the list: until then it could still
    open a session with the new key. Best effort; the removal is done."""
    try:
        end_sessions()
    except Exception:
        logger.warning("the gate's key was not made anew after a removal", exc_info=True)


def helper_authorized(request) -> bool:
    """The helper's callbacks are authenticated by the API identity
    middleware as the helper's own scoped service token (an external-service
    principal named HELPER_TOKEN_NAME); nothing else may call them."""
    principal = principal_from_request(request)
    return (principal.kind is ApiPrincipalKind.EXTERNAL_SERVICE
            and principal.subject == HELPER_TOKEN_NAME)


# ── secrets ───────────────────────────────────────────────────────────────

# The helper's secrets are vaulted (machine audited set) and materialized into
# its RAM-backed runtime directory. The vault counts whenever it can be opened;
# the RAM copy the helper already runs on is used only while the vault is
# locked. A restart, or a worker crash that leaves the vault locked, therefore
# keeps the gate and the published dashboard behind it up, with every session
# of the gate valid (design graph://c9d72ea4-feb Q4). No secret gains a copy or
# a longer life: ramfs holds these by design and a reboot clears it.

COOKIE_FILE = "cookie-secret"
HELPER_FILE = "helper-secret"


class GateSecretUnavailable(RuntimeError):
    """The vault holds this secret and can't open it now."""


def _held(name: str) -> str | None:
    """What the helper runs on now, read only while the vault is locked."""
    try:
        return (runtime_dir() / name).read_text().strip() or None
    except OSError:
        return None


def _vault_row(key: str) -> dict | None:
    """The machine-vault row, None when there is none. One that can't be
    opened raises: it exists, and nothing may be minted over it."""
    row = settings_ops.read_set_key(MACHINE_VAULT_AUDITED_SET_ID, key, org="machine", peers=[])
    if row is not None and (row.get("vault_error") or row.get("payload") is None):
        reason = (row.get("vault_error") or {}).get("reason", "unopened")
        raise GateSecretUnavailable(f"{key} is vaulted but can't be opened here ({reason})")
    return row


def _machine_secret(key: str) -> str:
    row = _vault_row(key)
    if row is None:
        value = secrets.token_hex(32)
        settings_ops.write_by_key(MACHINE_VAULT_AUDITED_SET_ID, 1, key, {"value": value}, org="machine")
        return value
    return row["payload"]["value"]


def cookie_secret() -> bytes:
    try:
        return bytes.fromhex(_machine_secret(COOKIE_VAULT_KEY))
    except GateSecretUnavailable:
        held = _held(COOKIE_FILE)
        if held is None or len(held) != 2 * helper.COOKIE_KEY_BYTES:
            raise
        return bytes.fromhex(held)


def rotate_cookie_secret() -> None:
    """A fresh cookie key: every gate cookie minted so far stops verifying,
    in the vault and in the file the helper reads. When this returns, that is
    so; when it raises, the gate is closed or unchanged."""
    value = secrets.token_hex(32)
    settings_ops.write_by_key(MACHINE_VAULT_AUDITED_SET_ID, 1, COOKIE_VAULT_KEY,
                              {"value": value}, org="machine")
    path = runtime_dir() / COOKIE_FILE
    if not path.parent.is_dir():
        return                              # no helper runs: the next materialization writes it
    try:
        assert_memory_backed(RUNTIME_ROOT.parent)
        _write_whole(path, value.encode())
    except Exception:
        path.unlink(missing_ok=True)
        raise


def helper_secret(now: float | None = None) -> str:
    """The helper's bearer: a scoped service token for its two callback
    routes, kept (plaintext + expiry) in the machine vault so every
    materialization hands the helper the same one; re-minted a day before it
    expires, and the store keeps only its hash."""
    now = time.time() if now is None else now
    try:
        row = _vault_row(HELPER_VAULT_KEY)
    except GateSecretUnavailable:
        # The helper keeps the one it has, also past its day: the callbacks
        # refuse it then, which the gate survives, and a new one is minted
        # once the vault opens.
        held = _held(HELPER_FILE)
        if held is None:
            raise
        return held
    current = None
    try:
        current = json.loads(row["payload"]["value"]) if row else None
    except Exception:
        current = None
    if (isinstance(current, dict) and current.get("value")
            and current.get("capabilities") == _CAPABILITIES_DIGEST
            and float(current.get("expires_at") or 0) - now > HELPER_TOKEN_REMINT_S):
        return str(current["value"])
    token = secrets.token_urlsafe(32)
    expires_at = now + HELPER_TOKEN_TTL_S
    auth_db.insert_scoped_service_token(
        hashlib.sha256(token.encode()).hexdigest(), HELPER_TOKEN_NAME,
        capabilities=[dict(c) for c in HELPER_CAPABILITIES],
        application_scope="passkey-gate", resource_audience="dashboard-local",
        source_approval_id="gateway-supervisor", expires_at=expires_at,
    )
    settings_ops.write_by_key(MACHINE_VAULT_AUDITED_SET_ID, 1, HELPER_VAULT_KEY,
                              {"value": json.dumps({"value": token, "expires_at": expires_at,
                                                    "capabilities": _CAPABILITIES_DIGEST})}, org="machine")
    return token


# ── the helper's runtime directory ────────────────────────────────────────

def runtime_dir() -> Path:
    return RUNTIME_ROOT / HELPER_ID


def identity_credentials(rp_id: str, exclude: set | frozenset = frozenset()) -> list[dict]:
    """The personal identity's passkeys enrolled for the dashboard's own host
    (*rp_id* = that exact hostname), in the gate's credential shape: one
    passkey opens the gate and the dashboard there (operator, 2026-12-03).

    Exact host on purpose, never the shared ``<label>.serve.auto.network``
    suffix: identity passkeys unlock the root through PRF, and WebAuthn lets
    any page under a relying party's domain ask for an assertion with PRF, so
    a suffix-wide identity passkey could be evaluated by a session-published
    app at ``<app>.<label>.serve.auto.network`` (merge-coordinator review of
    0c39a651d). Scoped to the exact host, the gate's ``_rp_for`` uses it only
    at the dashboard's address; Personal services keep their own gate
    passkeys. The public key is the one the
    root-signed enrollment statement names, exactly as the dashboard's own
    sign-in checks it: passkey rows sync across the fleet unsigned (R4), so a
    row whose statement does not verify against the root is left out. The
    signed policy decides, not the row: only a passkey it lets into the
    dashboard is handed on, as at the sign-in. An identity from before the
    policy has none to ask; one whose policy cannot be read hands on none."""
    try:
        from tools.dashboard.identity_routes import _passkey_rows, _personal_member
        from tools.network.idkit import enrollment

        personal = _personal_member()
        root_pub = personal.payload.get("root_pub") if personal is not None else None
        if not root_pub:
            return []
        from tools.network.idkit.armor import armor_version
        from tools.network.idkit.root_factor_policy import (
            access_passkey_ids,
            parse_armored_envelope,
        )
        armor = personal.payload.get("armored_private_key")
        admitted = (access_passkey_ids(parse_armored_envelope(armor))
                    if armor and armor_version(armor) == 3 else None)
        out = []
        for row in _passkey_rows():
            payload = row.payload or {}
            if payload.get("rp_id") != rp_id or payload.get("credential_id") in exclude:
                continue
            if admitted is not None and payload.get("credential_id") not in admitted:
                continue
            try:
                statement = enrollment.verify(payload.get("statement"), root_pub=root_pub)
            except Exception:
                continue
            if statement.credential_id != payload.get("credential_id") or statement.rp_id != rp_id:
                continue
            out.append({
                "credential_id": statement.credential_id,
                "public_key": helper._b64url(bytes.fromhex(statement.credential_public_key)),
                "sign_count": int(payload.get("sign_count") or 0),
                "transports": payload.get("transports") or [],
                "rp_id": rp_id,
            })
        return out
    except Exception:
        logger.warning("identity passkeys not projected to the gate", exc_info=True)
        return []


def _setup_unfinished() -> bool:
    from tools.dashboard import unfinished_setup
    return unfinished_setup.unfinished()


def projection(hostname: str, dashboard_upstream: str, gated_hosts: tuple[str, ...] = ()) -> dict:
    """What the helper reads: public credential data and the enrollment
    hash, never the token, never the vault. The relying party is the
    operator's own suffix (helper.gate_rp_id), so one enrolled passkey covers
    the dashboard route and every Personal service in ``gated_hosts``
    (auto-z98nc); a passkey enrolled for the dashboard hostname alone, from
    before services, still opens that one host, and one enrolled at a host in
    a custom zone (registered for the zone's suffix) opens the zone's hosts."""
    payload = record()
    enrollment = payload.get("enrollment") or None
    rp_id = helper.gate_rp_id(hostname)
    hosts = {hostname, *gated_hosts}
    return {
        "rp_id": rp_id,
        "origin": f"https://{hostname}",
        "origins": sorted(f"https://{host}" for host in hosts),
        "dashboard_upstream": dashboard_upstream,
        "credentials": [
            {"credential_id": row["credential_id"], "public_key": row["public_key"],
             "sign_count": int(row.get("sign_count") or 0), "transports": row.get("transports") or [],
             "rp_id": row.get("rp_id")}
            for row in payload.get("credentials") or []
            if row.get("rp_id") == rp_id
            or any(helper._rp_covers(row.get("rp_id") or "", host) for host in hosts)
        ] + identity_credentials(hostname, exclude={row.get("credential_id")
                                                    for row in payload.get("credentials") or []}),
        "enrollment": (
            {"open": True, "token_sha256": enrollment["token_sha256"], "expires_at": enrollment["expires_at"]}
            if enrollment and enrollment.get("open") else None
        ),
        # No password yet: nobody registers here, they go on at the computer.
        "setup_unfinished": _setup_unfinished(),
        # Only ids: the helper reports "waiting for approval" to the page
        # that registered one, and nothing pending ever signs in.
        "pending": sorted(row["credential_id"] for row in payload.get("pending") or []),
    }


def _write_whole(path: Path, content: bytes) -> None:
    """Written beside and renamed: the helper reads these files on every
    request, and finds the one before or the new one, always whole."""
    beside = path.with_name(f".{path.name}.new")
    fd = os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
    os.replace(beside, path)


@functools.lru_cache(maxsize=1)
def _helper_code() -> bytes:
    """The helper's own program, as this worker has it: another one is another
    helper, so its container is made anew with an update, whatever was updated
    by whom. Read once: a changed file brings a new worker."""
    digest = hashlib.sha256()
    for module in (helper, helper.clock):       # all it has of ours
        digest.update(Path(module.__file__).read_bytes())
    return digest.digest()


def _which_folder(directory: Path) -> bytes:
    """A container holds on to the very folder it was started with. Removed
    and made anew it is another one, though its name is the same, and the
    running helper would find no file in it any more. It lies in memory
    (assert_memory_backed), where a folder's number isn't given out again."""
    at = directory.stat()
    return f"{at.st_dev}:{at.st_ino}".encode()


def materialize_helper(hostname: str, port: int, dashboard_upstream: str, gated_hosts: tuple[str, ...] = ()):
    """Write the helper's runtime files and describe its container. Called by
    the gateway planner for the dashboard's personal route (``hostname``) and
    every Personal service beside it (``gated_hosts``); the returned revision
    changes whenever the projection does, which re-renders the routes. Its
    container is made anew for another program or another folder, not for that: the helper reads the files at every
    request, and while a container is replaced the address answers nobody, in
    a set-up just when a passkey or the password has been saved."""
    from tools.dashboard.web_gateway_supervisor import AuthHelper

    gated_hosts = tuple(sorted(set(gated_hosts)))
    files = {
        "gate.json": json.dumps(projection(hostname, dashboard_upstream, gated_hosts), sort_keys=True).encode(),
        COOKIE_FILE: cookie_secret().hex().encode(),
        HELPER_FILE: helper_secret().encode(),
    }
    assert_memory_backed(RUNTIME_ROOT.parent)
    directory = own_folder(runtime_dir())
    # A running helper keeps the code and the folder it began with.
    made_for = hashlib.sha256(_helper_code() + _which_folder(directory)).hexdigest()
    digest = hashlib.sha256(made_for.encode())
    for name, content in files.items():
        path = directory / name
        digest.update(name.encode() + b"\0" + content)
        if not path.exists() or path.read_bytes() != content:
            _write_whole(path, content)
    image, app_mount = own_runtime()
    revision = digest.hexdigest()
    service = helper.render_helper_service(directory, made_for, image=image, port=port, app_mount=app_mount)
    _remember(hostname, port, dashboard_upstream, gated_hosts)
    return AuthHelper(HELPER_ID, str(directory), revision, service=service)


_last_materialization: dict | None = None


def _remember(hostname: str, port: int, dashboard_upstream: str, gated_hosts: tuple[str, ...] = ()) -> None:
    global _last_materialization
    _last_materialization = {"hostname": hostname, "port": port, "dashboard_upstream": dashboard_upstream,
                             "gated_hosts": tuple(gated_hosts)}


def _rematerialize() -> None:
    """Rewrite the helper's projection after a record change and ask the
    gateway to re-plan (best effort; the next plan rewrites it anyway)."""
    if _last_materialization is None:
        return
    try:
        materialize_helper(**_last_materialization)
    except Exception:
        logger.warning("could not rewrite the passkey gate projection", exc_info=True)
        return
    try:
        import asyncio

        from tools.dashboard import web_gateway_supervisor

        loop = asyncio.get_running_loop()
        loop.create_task(web_gateway_supervisor.request_reload())
    except Exception:
        pass


_own_runtime_cache: tuple[str, dict | None] | None = None


def own_runtime() -> tuple[str, dict | None]:
    """The dashboard container's image reference and its ``/app`` mount, so the
    helper runs exactly the code this dashboard runs (a release's pinned image
    on a published node; the bind-mounted checkout in the compose simulation).
    Read once per process; a host-process dashboard has neither and cannot
    publish itself as a Service anyway."""
    global _own_runtime_cache
    if _own_runtime_cache is not None:
        return _own_runtime_cache
    from tools.dashboard.service_publication import _own_dashboard_container_id

    container = _own_dashboard_container_id()
    if not container:
        raise RuntimeError("the dashboard is not running in a container")
    result = subprocess.run(["docker", "inspect", container], capture_output=True, text=True, timeout=5, check=False)
    documents = json.loads(result.stdout) if result.returncode == 0 else []
    if not isinstance(documents, list) or len(documents) != 1:
        raise RuntimeError("could not inspect the dashboard container")
    document = documents[0]
    image = (document.get("Config") or {}).get("Image") or document.get("Image")
    if not isinstance(image, str) or not image:
        raise RuntimeError("the dashboard container names no image")
    app_mount = None
    for mount in document.get("Mounts") or []:
        if not isinstance(mount, dict) or mount.get("Destination") != "/app":
            continue
        if mount.get("Type") == "volume" and mount.get("Name"):
            app_mount = {"type": "volume", "source": mount["Name"]}
        elif mount.get("Type") == "bind" and mount.get("Source"):
            app_mount = {"type": "bind", "source": mount["Source"]}
        break
    _own_runtime_cache = (image, app_mount)
    return _own_runtime_cache
