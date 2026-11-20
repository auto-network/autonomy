"""Ledger events: the authority vocabulary, signing, and wire form.

Every event is ``{v, author_key, parents, hlc, payload, sig}``:

- ``author_key`` — hex Ed25519 public key of the signer.
- ``parents`` — sorted, duplicate-free list of event ids (the author's
  seen-heads); empty only for ``genesis``.
- ``hlc`` — ``[ts_ms, count]`` ordering hint (see :mod:`.hlc`).
- ``payload`` — ``{"type": <kind>, ...}`` from the closed vocabulary below.
- ``sig`` — Ed25519 over ``EVENT_DOMAIN || canonical_json(dict minus sig)``.

The event id is the SHA-256 hex of the canonical wire bytes (signature
included), so ids commit to the signature the way git commit ids do.

**L8 lives here**: ``validate_payload`` accepts *only* the authority
vocabulary. Anything else — content views, reads, ad-hoc kinds — raises
:class:`~.errors.SchemaError` before the event can exist at all.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from tools.network.idkit import KeyPair, canonical_json, verify_signature
from tools.network.idkit.errors import (
    MalformedError as _IdkitMalformed,
    SignatureError as _IdkitSignatureError,
)
from tools.network.idkit.keys import PUBLIC_KEY_HEX_LEN, SIGNATURE_HEX_LEN, _decode_hex

from .errors import MalformedEventError, SchemaError, SignatureError
from .hlc import HLC
from .scopes import validate_scope, validate_scope_list

EVENT_DOMAIN = b"autonomy.ledger.event.v1\n"
APPROVAL_DOMAIN = b"autonomy.ledger.approval.v1\n"
ROTATE_DOMAIN = b"autonomy.ledger.rotate-continuity.v1\n"
REKEY_CONTINUITY_DOMAIN = b"autonomy.ledger.member-rekey-continuity.v1\n"
ROTATE_RECOVERY_DOMAIN = b"autonomy.ledger.rotate-recovery.v1\n"
#: A member's recovery co-signature over a member.rekey (auto-c3yl1): the third
#: door on the credential axis, authorising a rekey with the member's enrolled
#: recovery key rather than the current key or the org root. DISTINCT from
#: REKEY_CONTINUITY_DOMAIN (the new key's possession proof) and from
#: ROTATE_RECOVERY_DOMAIN (the ORG root's recovery, keyed by genesis+key pair,
#: not persona) so no one signature can ever substitute for another.
REKEY_RECOVERY_DOMAIN = b"autonomy.ledger.member-rekey-recovery.v1\n"
#: Frozen, byte-identical to storagekit.credentials.CREDENTIAL_DOMAIN —
#: the fold verifies an embedded kem_credential with idkit only, and a
#: cross-package fidelity test keeps the two constants from drifting.
KEM_CREDENTIAL_DOMAIN = b"autonomy.storage.persona-kem-credential.v1\n"
EVENT_VERSION = 1

EVENT_HASH_HEX_LEN = 64
MAX_PARENTS = 32
MAX_EVENT_BYTES = 16_384
MAX_APPROVALS = 16
MAX_STR = 256
MAX_ROLE_NAME = 64

CLAIM_REQUIRES = ("admin-ack", "self", "sponsor")

_ROLE_NAME_OK = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-._")

_EVENT_FIELDS = frozenset({"v", "author_key", "parents", "hlc", "payload", "sig"})


def _require_str(value: object, what: str, max_len: int = MAX_STR) -> str:
    if not isinstance(value, str) or not value or len(value) > max_len:
        raise SchemaError(f"{what} must be a non-empty string of at most {max_len} chars")
    return value


def _require_key(value: object, what: str) -> str:
    _require_str(value, what, max_len=PUBLIC_KEY_HEX_LEN)
    try:
        _decode_hex(value, PUBLIC_KEY_HEX_LEN, what)
    except _IdkitMalformed as exc:
        raise SchemaError(str(exc)) from None
    return value


def _require_hash(value: object, what: str) -> str:
    _require_str(value, what, max_len=EVENT_HASH_HEX_LEN)
    try:
        _decode_hex(value, EVENT_HASH_HEX_LEN, what)
    except _IdkitMalformed as exc:
        raise SchemaError(str(exc)) from None
    return value


def require_hash_list(
    value: object,
    what: str,
    max_len: int,
    *,
    allow_empty: bool = True,
    exc: type = SchemaError,
) -> list:
    """A sorted, duplicate-free list of event ids — the one hash-list
    grammar shared by sync messages and bundle manifests (F3)."""
    if not isinstance(value, list) or len(value) > max_len:
        raise exc(f"{what} must be a list of at most {max_len} event ids")
    if not value and not allow_empty:
        raise exc(f"{what} must not be empty")
    for entry in value:
        try:
            _require_hash(entry, f"{what} entry")
        except SchemaError as e:
            raise exc(str(e)) from None
    if value != sorted(set(value)):
        raise exc(f"{what} must be sorted and free of duplicates")
    return value


def _require_ts(value: object, what: str) -> int:
    if type(value) is not int or value < 0 or value > 2**63 - 1:
        raise SchemaError(f"{what} must be an integer unix-ms timestamp in [0, 2**63)")
    return value


def _require_role_name(value: object, what: str = "role") -> str:
    _require_str(value, what, max_len=MAX_ROLE_NAME)
    if not set(value) <= _ROLE_NAME_OK:
        raise SchemaError(f"{what} must use only [a-z0-9-._]")
    return value


def _require_fields(payload: dict, kind: str, required: frozenset, optional: frozenset = frozenset()):
    present = set(payload) - {"type"}
    unknown = present - required - optional
    if unknown:
        raise SchemaError(f"{kind} payload carries unknown fields: {sorted(unknown)}")
    missing = required - present
    if missing:
        raise SchemaError(f"{kind} payload is missing fields: {sorted(missing)}")


def _require_approvals(value: object, what: str = "approvals") -> list:
    if not isinstance(value, list) or len(value) > MAX_APPROVALS:
        raise SchemaError(f"{what} must be a list of at most {MAX_APPROVALS} entries")
    keys = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"key", "sig"}:
            raise SchemaError(f"{what} entries must be objects with exactly {{key, sig}}")
        _require_key(entry["key"], f"{what}.key")
        _require_str(entry["sig"], f"{what}.sig", max_len=SIGNATURE_HEX_LEN)
        try:
            _decode_hex(entry["sig"], SIGNATURE_HEX_LEN, f"{what}.sig")
        except _IdkitMalformed as exc:
            raise SchemaError(str(exc)) from None
        keys.append(entry["key"])
    if keys != sorted(set(keys)):
        raise SchemaError(f"{what} must be sorted by key and free of duplicate keys")
    return value


_KEM_CREDENTIAL_V1_FIELDS = frozenset(
    {
        "version",
        "suite_id",
        "genesis_id",
        "persona",
        "kem_public_key",
        "kem_key_id",
        "authority_heads",
        "created_hlc",
        "signature",
    }
)
#: Contract §5 credential record, one exact field set per version: version 1
#: has these nine fields; version 2 adds the member's ORG persona class
#: recipient public key (graph://52d41773-fb9 §5.4). Mirrors
#: storagekit.credentials.CREDENTIAL_FIELDS.
_KEM_CREDENTIAL_FIELDS = {
    1: _KEM_CREDENTIAL_V1_FIELDS,
    2: _KEM_CREDENTIAL_V1_FIELDS | {"org_persona_class_recipient"},
}
MAX_KEM_CREDENTIAL_BYTES = 1024
#: Canonical bytes version 2's field adds: ,"org_persona_class_recipient":"<64 hex>".
_KEM_CREDENTIAL_V2_FIELD_BYTES = len(b',"org_persona_class_recipient":""') + 64
#: Per-version size bound: the recipient field never costs an authority head.
MAX_KEM_CREDENTIAL_BYTES_BY_VERSION = {
    1: MAX_KEM_CREDENTIAL_BYTES,
    2: MAX_KEM_CREDENTIAL_BYTES + _KEM_CREDENTIAL_V2_FIELD_BYTES,
}
MAX_KEM_CREDENTIAL_HEADS = 16


def _require_kem_credential(value: object, persona_pub: str) -> None:
    """Structural §5 checks on an embedded persona KEM credential.

    Deep acceptance (fold verification of signature/identifier/genesis)
    is the fold handler's; full currency/roster checks live in
    storagekit. Any violation raises :class:`SchemaError` (L8).
    """
    if not isinstance(value, dict):
        raise SchemaError("kem_credential must be an object")
    version = value.get("version")
    if type(version) is not int or version not in _KEM_CREDENTIAL_FIELDS:
        raise SchemaError(
            "kem_credential.version must be one of "
            f"{sorted(_KEM_CREDENTIAL_FIELDS)}"
        )
    expected = _KEM_CREDENTIAL_FIELDS[version]
    if set(value) != expected:
        raise SchemaError(
            f"kem_credential version {version} must carry exactly the "
            f"contract §5 fields: {sorted(expected)}"
        )
    # The seal-suite identifier is idkit's integer wire tag; exact-type,
    # bool-rejecting (the require_suite discipline).
    if type(value["suite_id"]) is not int or not 0 <= value["suite_id"] <= 255:
        raise SchemaError("kem_credential.suite_id must be an integer wire tag in [0, 255]")
    _require_hash(value["genesis_id"], "kem_credential.genesis_id")
    _require_key(value["persona"], "kem_credential.persona")
    _require_key(value["kem_public_key"], "kem_credential.kem_public_key")
    if version >= 2:
        _require_key(
            value["org_persona_class_recipient"],
            "kem_credential.org_persona_class_recipient",
        )
        if value["org_persona_class_recipient"] == value["kem_public_key"]:
            raise SchemaError(
                "kem_credential.org_persona_class_recipient must not be the persona KEM key"
            )
    _require_hash(value["kem_key_id"], "kem_credential.kem_key_id")
    require_hash_list(
        value["authority_heads"],
        "kem_credential.authority_heads",
        MAX_KEM_CREDENTIAL_HEADS,
        allow_empty=False,
    )
    hlc = value["created_hlc"]
    if (
        not isinstance(hlc, list)
        or len(hlc) != 2
        or any(type(v) is not int or v < 0 for v in hlc)
    ):
        raise SchemaError("kem_credential.created_hlc must be [ts_ms, count], non-negative ints")
    _require_str(value["signature"], "kem_credential.signature", max_len=SIGNATURE_HEX_LEN)
    try:
        _decode_hex(value["signature"], SIGNATURE_HEX_LEN, "kem_credential.signature")
    except _IdkitMalformed as exc:
        raise SchemaError(str(exc)) from None
    try:
        raw = canonical_json(value)
    except _IdkitMalformed as exc:
        raise SchemaError(f"kem_credential is not canonical-JSON-safe: {exc}") from None
    limit = MAX_KEM_CREDENTIAL_BYTES_BY_VERSION[version]
    if len(raw) > limit:
        raise SchemaError(f"kem_credential exceeds {limit} canonical bytes")
    if value["persona"] != persona_pub:
        # A claim cannot bind another persona's credential onto its record.
        raise SchemaError("kem_credential.persona must equal the event's persona")


def _profile_size_ok(profile: object) -> None:
    if not isinstance(profile, dict):
        raise SchemaError("profile must be an object")
    try:
        raw = canonical_json(profile)
    except _IdkitMalformed as exc:
        raise SchemaError(f"profile is not canonical-JSON-safe: {exc}") from None
    if len(raw) > 2048:
        raise SchemaError("profile exceeds 2048 canonical bytes")


# -- per-type payload validators ---------------------------------------------


def _v_genesis(p: dict) -> None:
    _require_fields(
        p, "genesis",
        frozenset({"org", "root_pub"}), frozenset({"recovery"}),
    )
    _require_str(p["org"], "genesis.org", max_len=128)
    _require_key(p["root_pub"], "genesis.root_pub")
    # A genesis with no `recovery` declares policy "none": no co-factor, so an
    # in-possession key.rotate needs only the root's own continuity proof.
    if "recovery" in p:
        _v_genesis_recovery(p["recovery"])
        # The recovery factor MUST be a distinct key. If recovery_pub == root_pub
        # the "second signature" is the root itself, so a stolen root signs both
        # the possession proof and the recovery co-signature -- silently
        # defeating the whole "a stolen root alone cannot rotate" property this
        # event exists to establish. Reject at genesis, fail closed.
        if p["recovery"].get("recovery_pub") == p["root_pub"]:
            raise SchemaError(
                "genesis.recovery.recovery_pub must differ from root_pub -- the "
                "recovery factor must be a key the root does not control"
            )


def _v_genesis_recovery(value: object) -> None:
    # {"policy": "none"|"recovery-key", "recovery_pub"?: key}. An unknown policy
    # is refused now (fail closed) -- future modes (e.g. a vouch quorum) are
    # added by the recovery epic's schema revision, never silently tolerated.
    if not isinstance(value, dict):
        raise SchemaError("genesis.recovery must be an object")
    _require_fields(
        value, "genesis.recovery",
        frozenset({"policy"}), frozenset({"recovery_pub"}),
    )
    if value["policy"] not in ("none", "recovery-key"):
        raise SchemaError("genesis.recovery.policy must be 'none' or 'recovery-key'")
    if value["policy"] == "recovery-key":
        if "recovery_pub" not in value:
            raise SchemaError(
                "genesis.recovery.policy 'recovery-key' requires recovery_pub"
            )
        _require_key(value["recovery_pub"], "genesis.recovery.recovery_pub")
    elif "recovery_pub" in value:
        raise SchemaError("genesis.recovery.policy 'none' forbids recovery_pub")


def _v_delegate(p: dict) -> None:
    _require_fields(
        p, "delegate",
        frozenset({"child_pub", "scope", "can_redelegate", "proof",
                   "grant_nonce"}),
        frozenset({"ttl"}),
    )
    _require_key(p["child_pub"], "delegate.child_pub")
    validate_scope_list(p["scope"], "delegate.scope")
    if not isinstance(p["can_redelegate"], bool):
        raise SchemaError("delegate.can_redelegate must be a boolean")
    _require_str(p["grant_nonce"], "delegate.grant_nonce",
                 max_len=GRANT_NONCE_HEX_LEN)
    try:
        _decode_hex(p["grant_nonce"], GRANT_NONCE_HEX_LEN, "delegate.grant_nonce")
    except _IdkitMalformed as exc:
        raise SchemaError(str(exc)) from None
    # Presence and shape only: verifying the proof needs the genesis and the
    # issuing member's key, which the payload alone does not carry — the
    # fold verifies it where the event is admitted (auto-le0kg), in the
    # manner of the recovery-rotation continuity proof.
    _require_str(p["proof"], "delegate.proof", max_len=SIGNATURE_HEX_LEN)
    try:
        _decode_hex(p["proof"], SIGNATURE_HEX_LEN, "delegate.proof")
    except _IdkitMalformed as exc:
        raise SchemaError(str(exc)) from None
    if "ttl" in p:
        if type(p["ttl"]) is not int or p["ttl"] <= 0 or p["ttl"] > 2**63 - 1:
            raise SchemaError("delegate.ttl must be a positive integer (milliseconds)")


def _v_revoke(p: dict) -> None:
    _require_fields(p, "revoke", frozenset(), frozenset({"target_event", "target_key", "reason"}))
    has_event = "target_event" in p
    has_key = "target_key" in p
    if has_event == has_key:
        raise SchemaError("revoke must carry exactly one of target_event / target_key")
    if has_event:
        _require_hash(p["target_event"], "revoke.target_event")
    else:
        _require_key(p["target_key"], "revoke.target_key")
    if "reason" in p:
        _require_str(p["reason"], "revoke.reason")


def _v_role_define(p: dict) -> None:
    _require_fields(
        p,
        "role.define",
        frozenset({"name", "scope_set", "claim_requires", "version"}),
        frozenset({"approver_threshold", "content_granting"}),
    )
    _require_role_name(p["name"], "role.define.name")
    # Whether holding this role makes a member a reader of the organization's
    # content (contract graph://bb971a32-ed1 §4, "content-granting role").
    # Absent means true: every role defined before the field existed grants,
    # and its event is byte-identical to what it was.
    if "content_granting" in p and type(p["content_granting"]) is not bool:
        raise SchemaError("role.define.content_granting must be a boolean")
    validate_scope_list(p["scope_set"], "role.define.scope_set", allow_empty=True)
    if p["claim_requires"] not in CLAIM_REQUIRES:
        raise SchemaError(f"role.define.claim_requires must be one of {list(CLAIM_REQUIRES)}")
    if type(p["version"]) is not int or p["version"] < 1 or p["version"] > 2**31:
        raise SchemaError("role.define.version must be a positive integer")
    if "approver_threshold" in p:
        # Register D16: a TAGGED value, mirroring the recovery-quorum rule —
        # the static integer is v1; future forms arrive as new kinds with
        # their own validation, never by reinterpreting an integer.
        if p["claim_requires"] != "admin-ack":
            raise SchemaError(
                "role.define.approver_threshold requires claim_requires == 'admin-ack'"
            )
        value = p["approver_threshold"]
        if not isinstance(value, dict) or set(value) != {"kind", "count"}:
            raise SchemaError(
                "role.define.approver_threshold must be a tagged object with "
                "exactly {kind, count}"
            )
        if value["kind"] != "static":
            raise SchemaError(
                f"role.define.approver_threshold.kind {value['kind']!r} is not "
                "recognized (v1 defines 'static' only; unknown kinds fail closed)"
            )
        count = value["count"]
        if type(count) is not int or count < 1 or count > MAX_APPROVALS:
            raise SchemaError(
                "role.define.approver_threshold.count must be an integer in "
                f"[1, {MAX_APPROVALS}]"
            )


def _v_role_grant(p: dict) -> None:
    _require_fields(p, "role.grant", frozenset({"persona", "role"}))
    _require_key(p["persona"], "role.grant.persona")
    _require_role_name(p["role"], "role.grant.role")


def _v_role_revoke(p: dict) -> None:
    _require_fields(p, "role.revoke", frozenset({"persona", "role"}), frozenset({"reason"}))
    _require_key(p["persona"], "role.revoke.persona")
    _require_role_name(p["role"], "role.revoke.role")
    if "reason" in p:
        _require_str(p["reason"], "role.revoke.reason")


def _v_invite(p: dict) -> None:
    _require_fields(
        p,
        "invite",
        frozenset({"granted_role", "expiry", "sponsor"}),
        frozenset({"invite_pub", "token_hash", "max_uses"}),
    )
    has_pub = "invite_pub" in p
    has_token = "token_hash" in p
    if has_pub == has_token:
        raise SchemaError("invite must carry exactly one of invite_pub / token_hash")
    if has_pub:
        _require_key(p["invite_pub"], "invite.invite_pub")
    else:
        _require_hash(p["token_hash"], "invite.token_hash")
    if "max_uses" in p:
        # A key-bound invite is inherently single-use (one keypair, one claim);
        # a use bound is meaningful only for a shareable token_hash link.
        if has_pub:
            raise SchemaError(
                "invite.max_uses is valid only with token_hash, not invite_pub"
            )
        max_uses = p["max_uses"]
        if isinstance(max_uses, bool) or not isinstance(max_uses, int) or max_uses < 1:
            raise SchemaError("invite.max_uses must be an integer >= 1")
    _require_role_name(p["granted_role"], "invite.granted_role")
    _require_ts(p["expiry"], "invite.expiry")
    _require_key(p["sponsor"], "invite.sponsor")


def _v_member_recovery(value: object, persona_pub: str) -> None:
    """A member's recovery enrollment (auto-c3yl1), same shape as
    ``genesis.recovery`` one level down: ``{"policy": "none"|"recovery-key",
    "recovery_pub"?: key}``. The recovery key must differ from ``persona_pub`` —
    equal, and one stolen credential signs both the possession proof and the
    recovery co-signature, so the second factor is no factor. (That it must
    derive from the recovery factor rather than the personal root is a
    client-side property the fold cannot see and does not assert here.)
    """
    if not isinstance(value, dict):
        raise SchemaError("member.claim.recovery must be an object")
    _require_fields(
        value, "member.claim.recovery",
        frozenset({"policy"}), frozenset({"recovery_pub"}),
    )
    if value["policy"] not in ("none", "recovery-key"):
        raise SchemaError("member.claim.recovery.policy must be 'none' or 'recovery-key'")
    if value["policy"] == "recovery-key":
        if "recovery_pub" not in value:
            raise SchemaError(
                "member.claim.recovery.policy 'recovery-key' requires recovery_pub"
            )
        _require_key(value["recovery_pub"], "member.claim.recovery.recovery_pub")
        if value["recovery_pub"] == persona_pub:
            raise SchemaError(
                "member.claim.recovery.recovery_pub must differ from persona_pub -- "
                "one credential cannot be both the possession proof and the recovery key"
            )
    elif "recovery_pub" in value:
        raise SchemaError("member.claim.recovery.policy 'none' forbids recovery_pub")


def _v_member_claim(p: dict) -> None:
    _require_fields(
        p,
        "member.claim",
        frozenset({"invite_ref", "persona_pub", "profile", "approvals"}),
        frozenset({"token", "kem_credential", "recovery"}),
    )
    _require_hash(p["invite_ref"], "member.claim.invite_ref")
    _require_key(p["persona_pub"], "member.claim.persona_pub")
    _profile_size_ok(p["profile"])
    _require_approvals(p["approvals"], "member.claim.approvals")
    if "token" in p:
        _require_str(p["token"], "member.claim.token", max_len=128)
    if "kem_credential" in p:
        _require_kem_credential(p["kem_credential"], p["persona_pub"])
    if "recovery" in p:
        _v_member_recovery(p["recovery"], p["persona_pub"])


#: Room for the carried claim inside an admission event, leaving the
#: envelope and approvals under MAX_EVENT_BYTES.
MAX_CARRIED_CLAIM_BYTES = 12_000


def _v_member_admission(p: dict) -> None:
    """An approver-authored admission (OrgAdmission.tla admission event,
    operator ruling 2026-09-25): the invitee's signed member.claim, carried
    unchanged as its wire, plus the approvals gathered for it. The fold
    verifies the carried claim and admits on it."""
    _require_fields(p, "member.admission", frozenset({"claim", "approvals"}))
    _require_str(p["claim"], "member.admission.claim", max_len=MAX_CARRIED_CLAIM_BYTES)
    _require_approvals(p["approvals"], "member.admission.approvals")


def _v_member_rekey(p: dict) -> None:
    _require_fields(
        p, "member.rekey",
        frozenset({"persona", "old_pub", "new_pub", "continuity", "approvals"}),
        frozenset({"recovery_sig"}),
    )
    _require_key(p["persona"], "member.rekey.persona")
    _require_key(p["old_pub"], "member.rekey.old_pub")
    _require_key(p["new_pub"], "member.rekey.new_pub")
    # The new key signs the rekey binding, proving it possessed new_pub at
    # rekey time — so a rekey cannot name a successor its author never held
    # (x97iz). Malformed hex is an L8 schema rejection, not a raised idkit
    # error, so a peer feeding a junk continuity is rejected, not a crash.
    _require_str(p["continuity"], "member.rekey.continuity", max_len=SIGNATURE_HEX_LEN)
    try:
        _decode_hex(p["continuity"], SIGNATURE_HEX_LEN, "member.rekey.continuity")
    except _IdkitMalformed as exc:
        raise SchemaError(str(exc)) from None
    # Optional recovery co-signature (auto-c3yl1): the enrolled recovery key
    # signs rekey_recovery_input, authorising the third door. Structurally a
    # signature; the fold verifies it against the member's enrolled recovery key.
    if "recovery_sig" in p:
        _require_str(p["recovery_sig"], "member.rekey.recovery_sig", max_len=SIGNATURE_HEX_LEN)
        try:
            _decode_hex(p["recovery_sig"], SIGNATURE_HEX_LEN, "member.rekey.recovery_sig")
        except _IdkitMalformed as exc:
            raise SchemaError(str(exc)) from None
    _require_approvals(p["approvals"], "member.rekey.approvals")


def _v_key_rotate(p: dict) -> None:
    _require_fields(
        p, "key.rotate",
        frozenset({"old_pub", "new_pub", "continuity"}),
        frozenset({"recovery_continuity"}),
    )
    _require_key(p["old_pub"], "key.rotate.old_pub")
    _require_key(p["new_pub"], "key.rotate.new_pub")
    _require_str(p["continuity"], "key.rotate.continuity", max_len=SIGNATURE_HEX_LEN)
    try:
        _decode_hex(p["continuity"], SIGNATURE_HEX_LEN, "key.rotate.continuity")
    except _IdkitMalformed as exc:
        raise SchemaError(str(exc)) from None
    # The recovery factor's co-signature (present iff the rotation carries one;
    # whether it is REQUIRED is the fold's call, per the org's declared policy).
    if "recovery_continuity" in p:
        _require_str(
            p["recovery_continuity"], "key.rotate.recovery_continuity",
            max_len=SIGNATURE_HEX_LEN,
        )
        try:
            _decode_hex(
                p["recovery_continuity"], SIGNATURE_HEX_LEN,
                "key.rotate.recovery_continuity",
            )
        except _IdkitMalformed as exc:
            raise SchemaError(str(exc)) from None


def _v_checkpoint(p: dict) -> None:
    _require_fields(p, "checkpoint", frozenset({"state_hash", "signers"}))
    _require_hash(p["state_hash"], "checkpoint.state_hash")
    signers = p["signers"]
    if not isinstance(signers, list) or not signers or len(signers) > MAX_APPROVALS:
        raise SchemaError(f"checkpoint.signers must be a non-empty list of at most {MAX_APPROVALS} keys")
    for s in signers:
        _require_key(s, "checkpoint.signers entry")
    if signers != sorted(set(signers)):
        raise SchemaError("checkpoint.signers must be sorted and free of duplicates")


def _v_key_epoch(p: dict) -> None:
    """A member marking a new key epoch (F-001).

    Carries nothing but the persona it advances for. It has no authority
    meaning at all -- its ONLY effect is that it exists, so that a credential
    minted after it cites a frontier which strictly descends the incumbent's
    instead of tying with it.
    """
    _require_fields(p, "key.epoch", frozenset({"persona"}))
    _require_key(p["persona"], "key.epoch.persona")


def _v_member_credential(p: dict) -> None:
    """A member superseding their PersonaKemCredential (auto-biqme): the
    version-2 credential that publishes their ORG persona class recipient
    (graph://52d41773-fb9 §5.4). Only version 2 travels here, so the event
    can never retract a published recipient. The persona signs its own
    event; the fold checks that and the credential's signature."""
    _require_fields(p, "member.credential", frozenset({"persona", "kem_credential"}))
    _require_key(p["persona"], "member.credential.persona")
    _require_kem_credential(p["kem_credential"], p["persona"])
    if p["kem_credential"]["version"] < 2:
        raise SchemaError("member.credential carries a version 2 credential")


def _v_group_record(p: dict) -> None:
    """A secret-group charter or membership change (decision note
    graph://52d41773-fb9 §7.1): the signed ``groups.py`` record under
    ``record``. Shape only — its signature, its author's standing and the
    admission predicate are judged by the fold, so an unauthorized group
    event still replicates and is marked invalid with a named reason."""
    # Imported here: storagekit imports the ledger, never the reverse at load.
    from tools.network.storagekit.errors import MalformedRecordError
    from tools.network.storagekit.groups import record_from_ledger_payload

    try:
        record_from_ledger_payload(p)
    except MalformedRecordError as exc:
        raise SchemaError(f"{p.get('type')}: {exc}") from None


def _v_group_content(p: dict) -> None:
    """A private group's content entry (auto-9wy3r.1): one row of the group,
    named by the digest of its signed plaintext, the key that signed it, and
    the slot it writes (``object``: the row's object id, object_id_for(G,
    set_id, key); a class generation's own digest), so the slot's winner is
    chosen over entries even when a row is gone (graph://bcb3e06d-a57 Q3).
    It lives only in a member's augmented ledger, never the organization's
    (the store refuses it), and its authority is the fold's to judge: the
    signer and the entry's author resolve to one group member at the entry's
    own ancestry, and no removal of that member is concurrent with it."""
    _require_fields(p, "group.content", frozenset({"group_id", "digest", "signer", "object"}))
    _require_hash(p["group_id"], "group.content.group_id")
    _require_hash(p["digest"], "group.content.digest")
    _require_hash(p["object"], "group.content.object")
    _require_key(p["signer"], "group.content.signer")


#: The closed authority vocabulary (L8). Nothing else enters the ledger.
EVENT_TYPES = {
    "genesis": _v_genesis,
    "delegate": _v_delegate,
    "revoke": _v_revoke,
    "role.define": _v_role_define,
    "role.grant": _v_role_grant,
    "role.revoke": _v_role_revoke,
    "invite": _v_invite,
    "member.claim": _v_member_claim,
    "member.admission": _v_member_admission,
    "member.rekey": _v_member_rekey,
    "member.credential": _v_member_credential,
    "key.rotate": _v_key_rotate,
    "key.epoch": _v_key_epoch,
    "checkpoint": _v_checkpoint,
    "group.charter": _v_group_record,
    "group.add": _v_group_record,
    "group.remove": _v_group_record,
    "group.content": _v_group_content,
}


def validate_payload(payload: object) -> str:
    """Schema-check *payload*; return its type. SchemaError enforces L8."""
    if not isinstance(payload, dict):
        raise SchemaError("payload must be a JSON object")
    kind = payload.get("type")
    if not isinstance(kind, str):
        raise SchemaError("payload.type must be a string")
    validator = EVENT_TYPES.get(kind)
    if validator is None:
        raise SchemaError(
            f"event type {kind!r} is outside the authority vocabulary "
            "(the ledger holds authority events only — L8)"
        )
    validator(payload)
    return kind


# -- the event ----------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    author_key: str
    parents: tuple
    hlc: HLC
    payload: dict
    sig: str
    v: int = EVENT_VERSION
    event_id: str = field(init=False, compare=False, default="")

    def __post_init__(self):
        object.__setattr__(
            self, "event_id", hashlib.sha256(canonical_json(self.to_dict())).hexdigest()
        )

    @property
    def type(self) -> str:
        return self.payload["type"]

    # -- serialization --------------------------------------------------------

    def payload_dict(self) -> dict:
        """The signed portion: everything except ``sig``."""
        return {
            "v": self.v,
            "author_key": self.author_key,
            "parents": list(self.parents),
            "hlc": self.hlc.to_list(),
            "payload": self.payload,
        }

    def signing_input(self) -> bytes:
        return EVENT_DOMAIN + canonical_json(self.payload_dict())

    def to_dict(self) -> dict:
        data = self.payload_dict()
        data["sig"] = self.sig
        return data

    def to_json(self) -> bytes:
        """Canonical wire bytes (full event including signature)."""
        return canonical_json(self.to_dict())

    def verify_sig(self) -> None:
        """Raise :class:`SignatureError` unless the author signature holds."""
        try:
            verify_signature(self.author_key, self.sig, self.signing_input())
        except _IdkitSignatureError as exc:
            raise SignatureError(f"event {self.event_id[:12]} signature does not verify") from exc
        except _IdkitMalformed as exc:
            raise MalformedEventError(str(exc)) from exc

    # -- parsing --------------------------------------------------------------

    @classmethod
    def from_dict(cls, data: object) -> "Event":
        if not isinstance(data, dict):
            raise MalformedEventError("event must be a JSON object")
        unknown = set(data) - _EVENT_FIELDS
        if unknown:
            raise MalformedEventError(f"event carries unknown fields: {sorted(unknown)}")
        missing = _EVENT_FIELDS - set(data)
        if missing:
            raise MalformedEventError(f"event is missing fields: {sorted(missing)}")
        if data["v"] != EVENT_VERSION:
            raise MalformedEventError(f"unsupported event version: {data['v']!r}")

        author = data["author_key"]
        try:
            _decode_hex(author, PUBLIC_KEY_HEX_LEN, "author_key")
            _decode_hex(data["sig"], SIGNATURE_HEX_LEN, "sig")
        except _IdkitMalformed as exc:
            raise MalformedEventError(str(exc)) from None

        parents = data["parents"]
        if not isinstance(parents, list) or len(parents) > MAX_PARENTS:
            raise MalformedEventError(f"parents must be a list of at most {MAX_PARENTS} hashes")
        for parent in parents:
            try:
                _decode_hex(parent, EVENT_HASH_HEX_LEN, "parent hash")
            except _IdkitMalformed as exc:
                raise MalformedEventError(str(exc)) from None
        if parents != sorted(set(parents)):
            raise MalformedEventError("parents must be sorted and free of duplicates")

        hlc = HLC.from_value(data["hlc"])
        kind = validate_payload(data["payload"])
        if kind == "genesis":
            if parents:
                raise MalformedEventError("genesis must have no parents")
        elif not parents:
            raise MalformedEventError(f"{kind} event must have at least one parent")

        return cls(
            author_key=author,
            parents=tuple(parents),
            hlc=hlc,
            payload=data["payload"],
            sig=data["sig"],
        )

    @classmethod
    def from_json(cls, raw) -> "Event":
        """Parse canonical wire bytes. Strictly anti-malleable: any byte form
        other than the one :meth:`to_json` produces — reordered keys,
        whitespace, unicode escapes, duplicate keys — is rejected, so a given
        event has exactly one accepted wire encoding (and thus one id)."""
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MalformedEventError("event bytes are not valid UTF-8") from exc
        if not isinstance(raw, str):
            raise MalformedEventError("event JSON must be str or bytes")
        if len(raw) > MAX_EVENT_BYTES:
            raise MalformedEventError(f"event exceeds {MAX_EVENT_BYTES} bytes")
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise MalformedEventError("event is not valid JSON") from exc
        event = cls.from_dict(data)
        if event.to_json() != raw.encode("utf-8"):
            raise MalformedEventError("event is not in canonical wire form")
        return event


def make_event(author: KeyPair, payload: dict, parents, hlc: HLC) -> Event:
    """Mint and sign an event. Validates the payload schema (L8) first."""
    validate_payload(payload)
    parents = sorted(set(parents))
    unsigned = {
        "v": EVENT_VERSION,
        "author_key": author.public_hex,
        "parents": parents,
        "hlc": hlc.to_list(),
        "payload": payload,
    }
    sig = author.sign_hex(EVENT_DOMAIN + canonical_json(unsigned))
    return Event(
        author_key=author.public_hex,
        parents=tuple(parents),
        hlc=hlc,
        payload=payload,
        sig=sig,
    )


# -- approvals & continuity ----------------------------------------------------


def approval_core(kind: str, payload: dict) -> dict:
    """The dict an approval signature covers, per approvable event kind."""
    if kind == "member.claim":
        return {
            "kind": "member.claim",
            "invite_ref": payload["invite_ref"],
            "persona_pub": payload["persona_pub"],
        }
    if kind == "member.rekey":
        return {
            "kind": "member.rekey",
            "persona": payload["persona"],
            "old_pub": payload["old_pub"],
            "new_pub": payload["new_pub"],
        }
    raise MalformedEventError(f"event kind {kind!r} does not take approvals")


def approval_signing_input(kind: str, payload: dict) -> bytes:
    return APPROVAL_DOMAIN + canonical_json(approval_core(kind, payload))


def sign_approval(approver: KeyPair, kind: str, payload: dict) -> dict:
    """An ``{key, sig}`` approval entry for a claim/rekey payload."""
    return {
        "key": approver.public_hex,
        "sig": approver.sign_hex(approval_signing_input(kind, payload)),
    }


def rotate_continuity_input(old_pub: str, new_pub: str) -> bytes:
    return ROTATE_DOMAIN + canonical_json({"old_pub": old_pub, "new_pub": new_pub})


def sign_rotate_continuity(new_key: KeyPair, old_pub: str) -> str:
    """The continuity proof: the NEW root key signs the rotation binding,
    proving possession — a rotation cannot point at a key its author does
    not control."""
    return new_key.sign_hex(rotate_continuity_input(old_pub, new_key.public_hex))


def rekey_continuity_input(persona: str, old_pub: str, new_pub: str) -> bytes:
    """member.rekey's continuity binding — a DISTINCT domain from key.rotate,
    and persona-bound, so a proof valid for one can never be replayed as the
    other even for an identical key pair (x97iz cross-event-type defence)."""
    return REKEY_CONTINUITY_DOMAIN + canonical_json(
        {"persona": persona, "old_pub": old_pub, "new_pub": new_pub}
    )


def sign_rekey_continuity(new_key: KeyPair, persona: str, old_pub: str) -> str:
    """The NEW persona key signs the rekey binding, proving it controls the
    key the persona is rotating onto."""
    return new_key.sign_hex(
        rekey_continuity_input(persona, old_pub, new_key.public_hex)
    )


def rekey_recovery_input(
    genesis_id: str, persona: str, old_pub: str, new_pub: str
) -> bytes:
    """member.rekey's RECOVERY co-signature binding (auto-c3yl1).

    Genesis-bound AND persona-bound, under a domain distinct from the rekey
    continuity proof: the enrolled recovery key signs THIS to authorise moving a
    (possibly stolen) persona onto ``new_pub``, and because the domain differs
    from ``REKEY_CONTINUITY_DOMAIN`` the recovery signature can never stand in
    for the new key's possession proof, nor the reverse. The genesis binding
    stops a recovery signature minted for one organization being replayed in
    another where the member enrolled the same recovery key.
    """
    return REKEY_RECOVERY_DOMAIN + canonical_json(
        {
            "genesis_id": genesis_id,
            "persona": persona,
            "old_pub": old_pub,
            "new_pub": new_pub,
        }
    )


def sign_rekey_recovery(
    recovery_key: KeyPair, genesis_id: str, persona: str, old_pub: str, new_pub: str
) -> str:
    """The enrolled RECOVERY key signs the recovery-rekey binding, proving the
    owner authorises the move off the current (stolen) key."""
    return recovery_key.sign_hex(
        rekey_recovery_input(genesis_id, persona, old_pub, new_pub)
    )


DELEGATE_CONSENT_DOMAIN = b"autonomy.ledger.delegate-consent.v2\n"

#: A grant nonce is 32 random bytes, hex-encoded. Single-use per child key:
#: the fold admits at most one delegate event per (child_pub, grant_nonce).
GRANT_NONCE_HEX_LEN = 64


def mint_grant_nonce() -> str:
    """A fresh single-use grant nonce. Child-generated by preference (the
    signer of the consent proof), but either side may mint it — the child
    signs the whole proof input and the fold enforces uniqueness, so who
    chose the nonce carries no security weight."""
    import os

    return os.urandom(GRANT_NONCE_HEX_LEN // 2).hex()


def delegate_proof_input(
    genesis_id: str,
    issuer_key: str,
    child_pub: str,
    scope,
    *,
    can_redelegate: bool,
    ttl=None,
    grant_nonce: str,
) -> bytes:
    """The bytes a delegate's consent proof covers (auto-le0kg, v2).

    Binds the organization's GENESIS, the ISSUING member's key, the child
    key itself and the FULL GRANT TERMS — scopes, ``can_redelegate``,
    ``ttl`` — plus a SINGLE-USE ``grant_nonce``. The terms are covered so
    a grant the child consented to cannot be reissued with wider
    authority under the child's own signature; the nonce is what makes
    consent REVOCABLE rather than perpetual — without it, a revoked grant
    can be republished byte-identically with the original proof, and the
    republication carries the revocation in its ancestry so the kill
    check never reaches it.

    The scope SORT IS PART OF THE BINDING, not tidiness: a scope set has
    no order, and signing the caller's list order would make the same
    grant produce two different signatures. ``ttl`` binds the grant's
    DURATION and is omitted from the input when absent, mirroring the
    payload; the expiry position needs no binding because nonce
    uniqueness already refuses a re-publication at any later position.
    """
    body = {
        "genesis_id": genesis_id,
        "issuer_key": issuer_key,
        "child_pub": child_pub,
        "scope": sorted(set(scope)),
        "can_redelegate": bool(can_redelegate),
        "grant_nonce": grant_nonce,
    }
    if ttl is not None:
        body["ttl"] = int(ttl)
    return DELEGATE_CONSENT_DOMAIN + canonical_json(body)


def sign_delegate_proof(
    child_key: KeyPair,
    genesis_id: str,
    issuer_key: str,
    scope,
    *,
    can_redelegate: bool = False,
    ttl=None,
    grant_nonce: str,
) -> str:
    """The named delegate key signs the grant that names it — proof of
    possession AND consent over the grant's full terms. Possession is what
    makes concurrent grants over one key equally legitimate rather than
    one of them forged, and stops a member publishing a grant over a
    public key they merely observed; the terms-plus-nonce binding is what
    makes that consent specific to THIS grant and withdrawable (see
    :func:`delegate_proof_input`). Every renewal therefore requires a
    fresh signature from the child — an issuer can no longer extend a
    delegate's lifetime alone."""
    return child_key.sign_hex(
        delegate_proof_input(
            genesis_id, issuer_key, child_key.public_hex, scope,
            can_redelegate=can_redelegate, ttl=ttl, grant_nonce=grant_nonce,
        )
    )


def rotate_recovery_input(genesis_id: str, old_pub: str, new_pub: str) -> bytes:
    """The org's declared recovery factor's co-signature binding on a root
    rotation. Its OWN domain, distinct from the new-key possession proof
    (ROTATE_DOMAIN), so the two signatures can never substitute for each other;
    bound to the exact {old_pub, new_pub}, so a co-signature minted for one
    rotation authorises no other; and bound to the org's genesis_id, so a
    recovery co-signature can never be replayed across orgs BY CONSTRUCTION --
    not merely because old_pub (the current root) is org-unique today. This is
    the org's constitutional root rotation, so the binding must not rest on an
    assumption a future change could weaken."""
    return ROTATE_RECOVERY_DOMAIN + canonical_json(
        {"genesis_id": genesis_id, "old_pub": old_pub, "new_pub": new_pub}
    )


def sign_rotate_recovery(
    recovery_key: KeyPair, genesis_id: str, old_pub: str, new_pub: str,
) -> str:
    """The declared recovery key co-signs the rotation — the second factor a
    stolen root alone cannot supply."""
    return recovery_key.sign_hex(rotate_recovery_input(genesis_id, old_pub, new_pub))
