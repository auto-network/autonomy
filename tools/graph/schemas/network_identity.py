"""auto.network identity Settings — org key, binding, link-grant cache.

Four contracts back the dashboard side of the auto.network share-link
program (spec ``graph://a17c8657-939`` §4.6, §6.2, §6.6; invariants I1, I9):

* ``autonomy.network.org-key#1`` — the org root private key as an armored,
  passphrase-encrypted blob. Same storage discipline as
  ``autonomy.commit.signing-key``: the server only ever stores and serves
  the ENCRYPTED armor; plaintext exists solely in the operator's browser
  during ceremonies (invariant I1).
* ``autonomy.network.binding#1/#2`` — local record of the org's registry
  binding state. Revision 2 adds the registry-generated binding incarnation
  needed to distinguish expiry reclamation without inventing local authority.
* ``autonomy.network.link-grant#1`` — the dashboard-side grant cache. The
  dashboard serves a shared target only against a valid row here
  (invariant I9); rows carry the token, target, meta, and the issuing
  certificate's subject for attribution (invariant I6).
* ``autonomy.network.serve-cert#2`` — one org-scoped serving child key with
  two direct-root, short-lived ``tunnel:serve`` certificates: a persona
  certificate used only for registry admission and an identity-neutral
  certificate used only in viewer handshakes. The row points to the
  on-disk (mode-0600) key file the unattended connector signs with. The
  signing key is a filesystem credential, never settings-store data, so
  I1's no-plaintext-key discipline holds.

Vocabulary is pinned to A1 (``tools/network/idkit``): subject kinds,
token shape, and key-id hex length are duplicated here as constants so
this module stays importable without ``cryptography`` installed;
``test_network_identity_schemas.py`` asserts they match idkit exactly.
The org-key validator DOES import idkit — lazily, at validation time —
because the strict/canonical armor check is the I1 gate for every write
path (settings_ops, the dashboard route, POST /api/graph/setting) and
must fail closed when the verifier is unavailable.

Rung-2 reservations: subject kind ``persona`` and grant meta
``require_auth: true`` appear in the schema now but are rejected by
validators with a clear message until Track E (session linking) lands.
"""

from __future__ import annotations

import re
import uuid as uuid_mod
from datetime import datetime
from typing import Any

from .registry import register_upconverter as _register_upconverter
from .registry import (
    host_readable,
    publication_band,
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    own_computers_only,
    singleton,
    vaulted,
    written_by,
)


NETWORK_ORG_KEY_SET_ID = "autonomy.network.org-key"
NETWORK_ORG_KEY_REVISION = 1
NETWORK_ORG_KEY_REVISION_2 = 2
#: The sealing purpose label binding an org-root seal to the owner's
#: personal-root-derived X25519 recipient key (register B4, Option B).
ORG_ROOT_ARMOR_PURPOSE = "autonomy/org-root-armor/v1"
#: Hex length of a 32-byte seed sealed under idkit sealing suite 1:
#: 1 suite byte + 32 enc + 32 ct + 16 tag.
_SEALED_ROOT_KEY_HEX_LEN = 2 * (1 + 32 + 32 + 16)
NETWORK_BINDING_SET_ID = "autonomy.network.binding"
NETWORK_BINDING_REVISION = 1
NETWORK_BINDING_REVISION_2 = 2
#: Which persona this node holds the seed for, per org. Written org=None
#: (personal.db), keyed by the org's genesis id. See NetworkPersonaV1 for why
#: the scope is the load-bearing part.
NETWORK_PERSONA_SET_ID = "autonomy.network.persona"
NETWORK_PERSONA_REVISION = 1
#: Hex length of an org genesis event id. Mirrors idkit's persona derivation,
#: which anchors on the genesis id string.
GENESIS_ID_HEX_LEN = 64
#: The ceremony that produced a persona. There is no third: a persona comes
#: into existence either by founding an org or by claiming membership.
PERSONA_SOURCES = ("found", "join")
NETWORK_LINK_GRANT_SET_ID = "autonomy.network.link-grant"
NETWORK_LINK_GRANT_REVISION = 6
NETWORK_PUBLIC_LINK_BASE_URL = "https://relay.auto.network"
NETWORK_SERVE_CERT_SET_ID = "autonomy.network.serve-cert"
NETWORK_SERVE_CERT_REVISION = 2
SERVE_CERT_SCOPE = "tunnel:serve"


# ── A1 vocabulary pins (tools/network/idkit) ─────────────────
#
# Duplicated (not imported) so tools.graph never pulls the `cryptography`
# dependency at import time; a test asserts these match idkit's exports.

SUBJECT_KINDS_NETWORK = ("agent", "machine", "operator", "persona")
RESERVED_SUBJECT_KINDS = ("persona",)  # rung 2: session linking (Track E)
NETWORK_TOKEN_HEX_LEN = 32  # 128-bit CSPRNG token, lowercase hex (I2)
NETWORK_PUB_HEX_LEN = 64  # raw Ed25519 public key, lowercase hex (= key id)

TARGET_TYPES = (
    "design",
    "file",
    "mission",
    "note",
    "present",
    "org:join",
    "org:follow",
    "fleet:join",
    "fleet:sync",
)  # §6.1 artifact + membership resolvers

#: Grant target types whose link never expires unless revoked (TTL class
#: ``indefinite``, design of record graph://5f2f5a49-00d §10.1). Every other
#: type carries an explicit ``meta.ttl`` (or, for ``fleet:join``, the UI's
#: seven-day default); revocation stays the ``link_revoke`` approval path.
INDEFINITE_TTL_TARGET_TYPES = ("org:follow",)

RECOVERY_MODES = ("none", "recovery-key", "org-vouch", "blindhash-escrow")
RESERVED_RECOVERY_MODES = ("org-vouch", "blindhash-escrow")  # companion ledger spec

GRANT_META_KEYS = frozenset(
    {"ttl", "label", "require_auth", "participant_id", "ice_policy",
     # org:follow only: the followed org's slug and its founded UUID (§10.1).
     # The link server reads org_uuid to build the follow admission's scope.
     "org", "org_uuid"}
)
ICE_POLICIES = ("direct_allowed", "relay_only")

_ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_HEX_RE = re.compile(r"^[0-9a-f]+$")


SYNOPSIS = {
    "summary": (
        "auto.network identity state: the org root key as an armored, "
        "passphrase-encrypted blob (autonomy.network.org-key — encrypted "
        "armor only, plaintext never leaves the operator's browser), the "
        "org's registry binding record (autonomy.network.binding — UUID, "
        "root pub, recovery policy, TTL/renewal, endpoint hints), and the "
        "dashboard-side share-link grant cache (autonomy.network.link-grant "
        "— token, target, meta, issuing cert subject; the I9 serving check "
        "reads this), and one serving child certified separately for "
        "registry admission and identity-neutral viewer authentication."
    ),
    "nouns": [
        "network identity", "org root key", "auto.network", "share link",
        "link grant", "grant cache", "registry binding", "org binding",
        "recovery policy", "endpoint hints", "delegation", "token",
        "encrypted private key",
    ],
    "related_set_ids": [
        "autonomy.commit.signing-key#1",
        "autonomy.capability.operation_policy#1",
    ],
}


# ── shared validators ─────────────────────────────────────────


def _require_str(payload: dict, key: str, cls_name: str, *, max_len: int = 512) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value or len(value) > max_len:
        raise SchemaValidationError(
            f"{cls_name}: {key!r} must be a non-empty string of at most {max_len} chars"
        )
    return value


def _require_hex(payload: dict, key: str, cls_name: str, *, length: int) -> str:
    value = _require_str(payload, key, cls_name, max_len=length)
    if len(value) != length or not _HEX_RE.match(value):
        raise SchemaValidationError(
            f"{cls_name}: {key!r} must be exactly {length} lowercase hex chars"
        )
    return value


def _require_uuid(payload: dict, key: str, cls_name: str) -> str:
    value = _require_str(payload, key, cls_name, max_len=64)
    try:
        uuid_mod.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise SchemaValidationError(
            f"{cls_name}: {key!r} must be a valid UUID, got {value!r}"
        ) from exc
    return value


def _require_iso_ts(payload: dict, key: str, cls_name: str) -> str:
    value = _require_str(payload, key, cls_name, max_len=32)
    try:
        datetime.strptime(value, _ISO_FORMAT)
    except ValueError as exc:
        raise SchemaValidationError(
            f"{cls_name}: {key!r} must be an ISO-8601 UTC timestamp "
            f"like 2026-07-17T00:00:00Z, got {value!r}"
        ) from exc
    return value


# ── autonomy.network.org-key ──────────────────────────────────


#: An organization's own root key lives in that organization's database
#: -- there is one per org and it means nothing outside it.
#:
#: Banded because the row carries the SEALED ROOT SEED. Every write
#: passing state="raw" by hand is a convention; a band is enforced at
#: write, at promote, and at the federated read, each of which fails
#: independently.
#:
#: Own-computers-only: the row seals the org root to owner_kem_pub, a recipient
#: key derived from the owner's PERSONAL root (see the class docstring and the
#: sealed_org_root entry in tools/network/keyreg/registry.yaml). It is the
#: owner's own secret, sealed to their own key; no other member needs it.
#: @own_computers_only keeps it off the member surface (the MEMBER projection is
#: derived from the marked sets).
@home("organization")
@own_computers_only
@publication_band(max="raw")
@singleton(key="default")
@written_by("dashboard")
class NetworkOrgKeyV2(SettingSchema):
    """Revision 2 — the org root seed SEALED to the owner's key (B4/Option B).

    The seed is hybrid-public-key-encrypted (idkit sealing, auto-x9etu)
    to an X25519 recipient key derived from the owner's PERSONAL root
    under :data:`ORG_ROOT_ARMOR_PURPOSE` — one personal password unlocks
    every owned org, and re-sealing to another party's recipient key
    transfers or shares ownership without exposing the seed. Parallel to
    revision 1 (legacy passphrase-PBKDF2 armor, readable until the
    retrofit re-seals); no upconvert chain exists between them by design.
    I1 holds: only the sealed record is stored, never plaintext.
    """

    set_id = NETWORK_ORG_KEY_SET_ID
    schema_revision = NETWORK_ORG_KEY_REVISION_2

    root_pub: str = field(
        required=True,
        description="Hex org root public key (64 lowercase hex chars = key id).",
    )
    sealed_root_key: str = field(
        required=True,
        description=(
            "Hex of the idkit sealing wire record over the 32-byte org root "
            "seed, sealed to owner_kem_pub under seal_purpose. Opens only "
            "with the recipient key derived from the owner's personal root."
        ),
    )
    owner_kem_pub: str = field(
        required=True,
        description=(
            "The owner's X25519 recipient public key (64 lowercase hex), "
            "derived from the personal root under seal_purpose — re-derivable "
            "from the personal seed, stored for tooling and transfer flows."
        ),
    )
    seal_purpose: str = field(
        required=True,
        description=f"Must be exactly {ORG_ROOT_ARMOR_PURPOSE!r}.",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _require_hex(payload, "root_pub", cls.__name__, length=NETWORK_PUB_HEX_LEN)
        _require_hex(payload, "owner_kem_pub", cls.__name__, length=NETWORK_PUB_HEX_LEN)
        sealed = _require_str(
            payload, "sealed_root_key", cls.__name__, max_len=1024
        )
        # I1 tripwire: 64 hex chars is a raw Ed25519 seed, and nothing but
        # the fixed-size sealed record shape is storable at all.
        if len(sealed) != _SEALED_ROOT_KEY_HEX_LEN or not _HEX_RE.match(sealed):
            raise SchemaValidationError(
                f"{cls.__name__}: 'sealed_root_key' must be the "
                f"{_SEALED_ROOT_KEY_HEX_LEN}-char lowercase-hex idkit sealed "
                "record — plaintext or foreign formats are refused (I1)"
            )
        if payload.get("seal_purpose") != ORG_ROOT_ARMOR_PURPOSE:
            raise SchemaValidationError(
                f"{cls.__name__}: 'seal_purpose' must be exactly "
                f"{ORG_ROOT_ARMOR_PURPOSE!r} — the purpose label is part of "
                "the sealing context and is not caller-chosen"
            )


# ── autonomy.network.binding ──────────────────────────────────


#: Not forced into any one store. This records that the question was
#: ASKED -- must this live in the operator's own database, or on
#: this machine alone? -- and answered no, which is different
#: from nobody having considered it.
#:
#: It is not a prohibition. The operator owns workspaces, so
#: their database is the organizational home of their own
#: things; reading this as "anywhere but personal" refuses
#: writes that are correct.
@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="registry_host")
@written_by("dashboard")
class NetworkBindingV1(SettingSchema):
    """Local record of the org's auto.network registry binding (§4.1–4.3).

    Key: the registry authority this binding lives on, canonically its
    host (e.g. ``auto.network``) — one row per registry the org is bound
    to. The registry's own copy is authoritative; this row is the
    dashboard's working state for renewal heartbeats and ceremony UIs.
    """

    set_id = NETWORK_BINDING_SET_ID
    schema_revision = NETWORK_BINDING_REVISION

    org_uuid: str = field(
        required=True,
        description=(
            "The org's UUID on the registry. A name, not an authority — "
            "the root key is the authority (first-come binding, §4.1)."
        ),
    )
    root_pub: str = field(
        required=True,
        description=(
            "Hex-encoded Ed25519 org root public key the binding is "
            "anchored to (64 lowercase hex chars = the key id)."
        ),
    )
    registry_url: str = field(
        required=True,
        description="Base URL of the registry this binding lives on.",
    )
    recovery_policy: dict = field(
        required=True,
        description=(
            "Pre-declared rebind policy (I3: no rebind path outside it). "
            "{mode: none | recovery-key | org-vouch | blindhash-escrow, "
            "recovery_pub: hex pub, required iff mode=recovery-key}. "
            "org-vouch and blindhash-escrow are RESERVED (companion "
            "ledger spec) and rejected for now."
        ),
    )
    binding_expires_at: str = field(
        required=True,
        description=(
            "ISO-8601 UTC expiry of the binding TTL (§4.2, default 30d); "
            "renewal heartbeats push it forward (I7: everything carries "
            "a TTL)."
        ),
    )
    last_renewed_at: str = field(
        required=False,
        description="ISO-8601 UTC timestamp of the last successful renewal heartbeat.",
    )
    endpoint_hints: list = field(
        required=False,
        default_factory=list,
        element={"url": str},
        description=(
            "Org-signed endpoint hints served to identified sessions "
            "(§6.8): each entry names a dashboard endpoint ({url, ...}); "
            "endpoints must still prove themselves via /.well-known/"
            "autonomy + cert chain (I11). The URL is an identifier, never "
            "a secret (I10)."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _require_uuid(payload, "org_uuid", cls.__name__)
        _require_hex(payload, "root_pub", cls.__name__, length=NETWORK_PUB_HEX_LEN)
        registry_url = _require_str(payload, "registry_url", cls.__name__)
        if not registry_url.startswith(("https://", "http://")):
            raise SchemaValidationError(
                f"{cls.__name__}: 'registry_url' must be an http(s) URL, got {registry_url!r}"
            )
        _require_iso_ts(payload, "binding_expires_at", cls.__name__)
        if "last_renewed_at" in payload:
            _require_iso_ts(payload, "last_renewed_at", cls.__name__)

        policy = payload.get("recovery_policy")
        if not isinstance(policy, dict):
            raise SchemaValidationError(
                f"{cls.__name__}: 'recovery_policy' must be an object"
            )
        mode = policy.get("mode")
        if mode not in RECOVERY_MODES:
            raise SchemaValidationError(
                f"{cls.__name__}: recovery_policy.mode must be one of "
                f"{RECOVERY_MODES}, got {mode!r}"
            )
        if mode in RESERVED_RECOVERY_MODES:
            raise SchemaValidationError(
                f"{cls.__name__}: recovery_policy.mode {mode!r} is RESERVED "
                "for the org authority ledger (companion spec); declare "
                "'none' or 'recovery-key' for now"
            )
        if mode == "recovery-key":
            _require_hex(policy, "recovery_pub", cls.__name__, length=NETWORK_PUB_HEX_LEN)
        elif "recovery_pub" in policy:
            raise SchemaValidationError(
                f"{cls.__name__}: recovery_policy.recovery_pub is only valid "
                "with mode='recovery-key'"
            )

        hints = payload.get("endpoint_hints")
        if hints is not None:
            if not isinstance(hints, list):
                raise SchemaValidationError(
                    f"{cls.__name__}: 'endpoint_hints' must be a list"
                )
            for i, hint in enumerate(hints):
                if not isinstance(hint, dict) or not isinstance(hint.get("url"), str) \
                        or not hint.get("url"):
                    raise SchemaValidationError(
                        f"{cls.__name__}: endpoint_hints[{i}] must be an "
                        "object with a non-empty 'url'"
                    )


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="registry_host")
@written_by("dashboard")
class NetworkBindingV2(NetworkBindingV1):
    """Registry-authoritative binding incarnation.

    Revision 2 deliberately has no V1 upconverter. ``binding_generation``
    is minted by the registry and distinguishes an expired UUID reclaim even
    when the replacement uses the same root key. A Dashboard may recover a
    V1 row only by asking the frozen registry and persisting the generation it
    returns; local migration must never invent this authority coordinate.
    """

    set_id = NETWORK_BINDING_SET_ID
    schema_revision = NETWORK_BINDING_REVISION_2

    binding_generation: str = field(
        required=True,
        description=(
            "Registry-generated binding incarnation (32 CSPRNG bytes, "
            "encoded as exactly 64 lowercase hexadecimal characters)."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _require_hex(
            payload,
            "binding_generation",
            cls.__name__,
            length=NETWORK_PUB_HEX_LEN,
        )


# ── autonomy.network.link-grant ───────────────────────────────


#: Not forced into any one store. This records that the question was
#: ASKED -- must this live in the operator's own database, or on
#: this machine alone? -- and answered no, which is different
#: from nobody having considered it.
#:
#: It is not a prohibition. The operator owns workspaces, so
#: their database is the organizational home of their own
#: things; reading this as "anywhere but personal" refuses
#: writes that are correct.
@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="grant_token")
@written_by("dashboard")
class NetworkLinkGrantV1(SettingSchema):
    """Dashboard-side share-link grant cache (§4.4, §6.1; feeds I9).

    Key: the grant token itself — the same 32-hex string the registry
    minted, so the serving path's I9 check is one keyed read. The token is
    pure CSPRNG output, never derived from the target (I2 — enforced by
    construction in ``tools/network/idkit``); this row is where the
    token→target mapping lives on the dashboard side.
    """

    set_id = NETWORK_LINK_GRANT_SET_ID
    schema_revision = 1

    token: str = field(
        required=False,
        description=(
            "The 128-bit grant token as 32 lowercase hex chars — CSPRNG "
            "output, never target-derived (I2). The row key for grants "
            "minted before O-C (2026-09-20); since then the row is keyed by "
            "grant_id and the token is written in after the registry mints it."
        ),
    )
    target_uuid: str = field(
        required=True,
        description="UUID of the shared artifact this grant resolves to.",
    )
    target_type: str = field(
        required=True,
        enum=list(TARGET_TYPES),
        description="Artifact resolver kind (§6.1).",
    )
    meta: dict = field(
        required=False,
        default_factory=dict,
        description=(
            "Grant metadata: {ttl: seconds > 0, label: str, require_auth: "
            "bool, ice_policy: direct_allowed|relay_only}. ice_policy is "
            "immutable for the life of this signed grant; omission means "
            "direct_allowed. require_auth=true is RESERVED for rung 2 "
            "(Track E session linking; registry answers 501 until then) "
            "and is rejected for now."
        ),
    )
    subject: dict = field(
        required=True,
        description=(
            "The issuing delegation certificate's subject {kind, id} — "
            "every grant is attributable to a specific certificate "
            "subject (I6). kind 'persona' is RESERVED for rung 2."
        ),
    )
    issued_at: str = field(
        required=True,
        description="ISO-8601 UTC timestamp the grant was issued.",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        token = payload.get("token")
        if token is not None and (
            not isinstance(token, str) or len(token) != NETWORK_TOKEN_HEX_LEN
            or not _HEX_RE.match(token)
        ):
            raise SchemaValidationError(
                f"{cls.__name__}: 'token' must be exactly "
                f"{NETWORK_TOKEN_HEX_LEN} lowercase hex chars (a 128-bit "
                "CSPRNG token, I2)"
            )
        _require_uuid(payload, "target_uuid", cls.__name__)
        target_type = _require_str(payload, "target_type", cls.__name__, max_len=32)
        if target_type not in TARGET_TYPES:
            raise SchemaValidationError(
                f"{cls.__name__}: 'target_type' must be one of {TARGET_TYPES}, "
                f"got {target_type!r}"
            )
        _require_iso_ts(payload, "issued_at", cls.__name__)

        meta = payload.get("meta")
        if meta is not None:
            if not isinstance(meta, dict):
                raise SchemaValidationError(f"{cls.__name__}: 'meta' must be an object")
            unknown = set(meta) - GRANT_META_KEYS
            if unknown:
                raise SchemaValidationError(
                    f"{cls.__name__}: meta carries unknown keys {sorted(unknown)}; "
                    f"allowed: {sorted(GRANT_META_KEYS)}"
                )
            if "ttl" in meta:
                ttl = meta["ttl"]
                if type(ttl) is not int or ttl <= 0:
                    raise SchemaValidationError(
                        f"{cls.__name__}: meta.ttl must be a positive integer "
                        "of seconds"
                    )
            if "label" in meta and (not isinstance(meta["label"], str) or not meta["label"]):
                raise SchemaValidationError(
                    f"{cls.__name__}: meta.label must be a non-empty string"
                )
            if "require_auth" in meta:
                if not isinstance(meta["require_auth"], bool):
                    raise SchemaValidationError(
                        f"{cls.__name__}: meta.require_auth must be a boolean"
                    )
                if meta["require_auth"]:
                    raise SchemaValidationError(
                        f"{cls.__name__}: meta.require_auth=true is RESERVED "
                        "for rung 2 (Track E session linking); the registry "
                        "answers 501 for it today — issue the grant without "
                        "require_auth"
                    )
            if "ice_policy" in meta and meta["ice_policy"] not in ICE_POLICIES:
                raise SchemaValidationError(
                    f"{cls.__name__}: meta.ice_policy must be one of "
                    f"{ICE_POLICIES}, got {meta['ice_policy']!r}"
                )
            if target_type != "mission" and "participant_id" in meta:
                raise SchemaValidationError(
                    f"{cls.__name__}: meta.participant_id is only valid for "
                    "target_type='mission'"
                )
            # org:follow carries the followed org's identity in meta; org/
            # org_uuid are meaningful nowhere else (§10.1).
            if target_type != "org:follow" and (
                "org" in meta or "org_uuid" in meta
            ):
                raise SchemaValidationError(
                    f"{cls.__name__}: meta.org / meta.org_uuid are only valid "
                    "for target_type='org:follow'"
                )
            if target_type == "org:follow":
                if not isinstance(meta.get("org"), str) or not meta.get("org"):
                    raise SchemaValidationError(
                        f"{cls.__name__}: org:follow requires meta.org "
                        "(the followed org's slug)"
                    )
                _require_uuid(meta, "org_uuid", f"{cls.__name__}.meta")
            # An org:follow grant never expires unless revoked (TTL class
            # indefinite): meta.ttl is forbidden, the way org:join's is.
            if target_type == "org:follow" and "ttl" in meta:
                raise SchemaValidationError(
                    f"{cls.__name__}: org:follow never expires unless revoked "
                    "(TTL class indefinite); meta.ttl is forbidden"
                )

        # Deliberately OUTSIDE the `meta is not None` guard above: a mission
        # grant with no `meta` at all must fail this the same way one with
        # an empty meta does -- participant_id is required, not merely
        # validated-if-present. Same conditional-on-target_type shape as
        # invite_ref's own target_type=='org:join' check below, written
        # against a meta key rather than a typed top-level field: see
        # graph://ce07a01f-faa ("More information") for why a
        # schema_revision bump buys nothing once meta's own validator
        # applies the same rigor.
        if target_type == "mission":
            participant_id = (meta or {}).get("participant_id")
            if not isinstance(participant_id, str) or not participant_id:
                raise SchemaValidationError(
                    f"{cls.__name__}: meta.participant_id is required for "
                    "target_type='mission' (a mission grant is always "
                    "bound to one guest identity)"
                )

        subject = payload.get("subject")
        if not isinstance(subject, dict) or set(subject) != {"kind", "id"}:
            raise SchemaValidationError(
                f"{cls.__name__}: 'subject' must be an object with exactly "
                "{kind, id} (the issuing cert's subject, I6)"
            )
        kind = subject.get("kind")
        if kind not in SUBJECT_KINDS_NETWORK:
            raise SchemaValidationError(
                f"{cls.__name__}: subject.kind must be one of "
                f"{SUBJECT_KINDS_NETWORK}, got {kind!r}"
            )
        if kind in RESERVED_SUBJECT_KINDS:
            raise SchemaValidationError(
                f"{cls.__name__}: subject.kind 'persona' is RESERVED for "
                "rung 2 (Track E session linking); grants are issued by "
                "operator or agent subjects today"
            )
        if not isinstance(subject.get("id"), str) or not subject["id"]:
            raise SchemaValidationError(
                f"{cls.__name__}: subject.id must be a non-empty string"
            )


class NetworkLinkGrantV2(NetworkLinkGrantV1):
    """Current dashboard-side share-link grant.

    ``url`` is the canonical public presentation of the hostname-independent
    token. Consumers request this revision and always receive the complete
    current shape from Settings, regardless of the stored revision.
    """

    set_id = NETWORK_LINK_GRANT_SET_ID
    schema_revision = 2

    url: str = field(
        required=False,
        description=(
            "Public HTTPS URL returned by the issuing registry for this "
            "hostname-independent grant token."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        from urllib.parse import urlsplit

        super().validate(payload)
        if not isinstance(payload, dict):
            return
        url = payload.get("url")
        if url is None:
            return  # written in after the registry mints the token (O-C)
        url = _require_str(payload, "url", cls.__name__, max_len=512)
        parsed = urlsplit(url)
        expected_path = f"/l/{payload.get('token', '')}"
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.path != expected_path
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise SchemaValidationError(
                f"{cls.__name__}: 'url' must be an HTTPS /l/<token> URL "
                "for this grant, without credentials, query, or fragment"
            )

    @classmethod
    def upconvert_from_prev(cls, payload: dict) -> dict:
        current = dict(payload)
        current["url"] = f"{NETWORK_PUBLIC_LINK_BASE_URL}/l/{current['token']}"
        return current


class NetworkLinkGrantV3(NetworkLinkGrantV2):
    """Share-link grant with invitation join context (superseded by V4)."""

    set_id = NETWORK_LINK_GRANT_SET_ID
    schema_revision = 3

    invite_ref: str = field(
        required=False,
        description=(
            "The 64-hex event id of the invite admitted by an org:join "
            "link. Present only when target_type is org:join."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if payload.get("target_type") == "org:join":
            _require_hex(
                payload,
                "invite_ref",
                cls.__name__,
                length=NETWORK_PUB_HEX_LEN,
            )
        elif "invite_ref" in payload:
            raise SchemaValidationError(
                f"{cls.__name__}: 'invite_ref' is only valid for "
                "target_type='org:join'"
            )

    @classmethod
    def upconvert_from_prev(cls, payload: dict) -> dict:
        return dict(payload)


class NetworkLinkGrantV4(NetworkLinkGrantV3):
    """Current share-link grant, including the per-link channel public key.

    The channel keypair is the viewer-authentication mechanism ruled in
    graph://807b4e11-3e9: the PUBLIC key rides the link's URL fragment
    (presentation-side only — the stored ``url`` stays canonical and the
    registry never receives the fragment), and the PRIVATE seed lives in the
    org-vaulted ``autonomy.network.link-channel-key`` row under the same
    token. ``channel_pub`` here lets the dashboard re-render the full
    shareable URL without opening the vault. A row without it is a LEGACY
    link (pre-ruling): it keeps serving under the old handshake until
    re-minted; nothing upconverts a legacy row into a keyed one.
    """

    set_id = NETWORK_LINK_GRANT_SET_ID
    schema_revision = 4

    channel_pub: str = field(
        required=False,
        description=(
            "The link's channel PUBLIC key: raw Ed25519, 64 lowercase hex. "
            "Shared with viewers via the URL fragment; verifies the serving "
            "handshake. Absent on legacy rows minted before the per-link-key "
            "ruling."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if "channel_pub" in payload:
            _require_hex(
                payload, "channel_pub", cls.__name__,
                length=NETWORK_PUB_HEX_LEN,
            )

    @classmethod
    def upconvert_from_prev(cls, payload: dict) -> dict:
        return dict(payload)  # absent channel_pub == legacy link, by design


class NetworkLinkGrantV5(NetworkLinkGrantV4):
    """Share-link grant retaining an invitation's bearer.

    Decision of record graph://e75ebdde-6df. An ``org:join`` link's bearer
    is the secret that lets its holder ASK to join: the fold accepts a
    token-bound claim when ``sha256(token)`` equals the invite's stored
    ``token_hash`` and the persona signed the claim, and B6 then requires a
    countersignature before anyone is admitted. Possession therefore buys
    the right to ask, not membership, which is why the bearer is retained
    here in the clear rather than vaulted: the organization can re-render a
    working link instead of losing it after one showing.

    Only ``org:join`` grants carry it. Invitations also carry the independent
    per-link channel public key: the channel key authenticates the serving
    endpoint, while this bearer buys only the right to ask to join. A row
    without a retained bearer is a link minted before this revision: it keeps
    working and simply cannot be re-rendered.
    """

    set_id = NETWORK_LINK_GRANT_SET_ID
    schema_revision = 5

    bearer: str = field(
        required=False,
        description=(
            "The invitation's bearer token, 64 lowercase hex. Present only "
            "when target_type is org:join. Written only through the route "
            "that first verifies it against the invite event's token_hash."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if "bearer" not in payload:
            return
        if payload.get("target_type") != "org:join":
            raise SchemaValidationError(
                f"{cls.__name__}: 'bearer' is only valid for "
                "target_type='org:join'"
            )
        _require_hex(
            payload, "bearer", cls.__name__, length=NETWORK_PUB_HEX_LEN,
        )

    @classmethod
    def upconvert_from_prev(cls, payload: dict) -> dict:
        return dict(payload)  # absent bearer == minted before this revision


class NetworkLinkGrantV6(NetworkLinkGrantV5):
    """Current share-link grant, naming the machine that serves it.

    Design of record graph://96a4aa40-1c9 (bead auto-nh1po). A link whose
    target lives in a MACHINE-LOCAL store (``design``/``present`` in
    experiments.db, ``mission`` in the mission_control store — nothing
    fleet-synced) can only be served by the machine that published it. The
    publisher declares that machine here and on the registry's grant, and
    the relay routes the link ONLY to the tunnel whose authenticated hello
    named the same machine. Absent (or null) means org-wide: any member
    machine's connector may serve it, which is right for ``note`` (the org
    graph is fleet-synced) and for every grant minted before this revision.

    The value is the SERVING MACHINE KEY public hex — the ``machine`` the
    tunnel hello authenticates (``Tunnel.machine``, the
    ``serve_machine_keys`` allow-set) — not the fleet ``machine_id`` from
    ``autonomy.machine.identity``. The relay can enforce only what the hello
    proves, and the hello proves this key.
    """

    set_id = NETWORK_LINK_GRANT_SET_ID
    schema_revision = NETWORK_LINK_GRANT_REVISION

    serving_machine: str = field(
        required=False,
        description=(
            "Serving machine key public hex (64 lowercase hex) of the ONE "
            "machine that can serve this link — the machine the tunnel hello "
            "authenticates. Null or absent: org-wide, any member connector."
        ),
    )
    grant_id: str = field(
        required=False,
        description=(
            "Publisher-minted 32 lowercase hex id, the row key of this grant "
            "and of its channel key row, written BEFORE create-link so the "
            "link's requirement can name both rows (O-C, 2026-09-20). The "
            "registry stores it on the link and hands it to the serving "
            "member at every viewer open. Absent on grants minted earlier, "
            "whose row key is the token."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if payload.get("serving_machine") is not None:
            _require_hex(
                payload, "serving_machine", cls.__name__,
                length=NETWORK_PUB_HEX_LEN,
            )
        if payload.get("grant_id") is not None:
            _require_hex(
                payload, "grant_id", cls.__name__, length=NETWORK_TOKEN_HEX_LEN,
            )
        if payload.get("grant_id") is None and payload.get("token") is None:
            raise SchemaValidationError(
                f"{cls.__name__}: a grant carries a grant_id or a token"
            )

    @classmethod
    def upconvert_from_prev(cls, payload: dict) -> dict:
        return dict(payload)  # absent serving_machine == org-wide, by design


# ── autonomy.network.link-channel-key ─────────────────────────


NETWORK_LINK_CHANNEL_KEY_SET_ID = "autonomy.network.link-channel-key"
NETWORK_LINK_CHANNEL_KEY_REVISION = 1

_NETWORK_LINK_CHANNEL_KEY_TOPIC = {
    "description": (
        "Per-link channel PRIVATE seeds (graph://807b4e11-3e9): the "
        "org-synchronized half of a share link's channel keypair. Holding "
        "this seed is what authorizes an endpoint to serve the link; the "
        "viewer verifies against the public half carried in the link's URL "
        "fragment. Audited vault tier: any authorized member session reads "
        "it unattended and every read is on the record. Custody narrows to "
        "a chartered subgroup (graph://fe4499fa-0e9) by re-sealing — the "
        "row and its key never move."
    ),
    "nouns": [
        "share link", "channel key", "fragment", "serving", "vault",
        "audited", "link secret",
    ],
    "related_set_ids": [NETWORK_LINK_GRANT_SET_ID],
}


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="grant_token")
@vaulted("audited")
@written_by("dashboard")
class NetworkLinkChannelKeyV1(SettingSchema):
    """A share link's channel private seed, org-vaulted.

    One row per link, keyed by the same grant token as the link-grant row.
    The payload is the secret (``@vaulted`` encrypts it whole); the stored
    row holds only the opaque locator. Deleted when the link is revoked, so
    members stop being able to serve it.
    """

    set_id = NETWORK_LINK_CHANNEL_KEY_SET_ID
    schema_revision = NETWORK_LINK_CHANNEL_KEY_REVISION

    seed: str = field(
        required=True,
        description=(
            "The Ed25519 private seed, 64 lowercase hex (32 bytes). Its "
            "public key equals the grant row's channel_pub."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _require_hex(payload, "seed", cls.__name__, length=NETWORK_PUB_HEX_LEN)


# ── Organization delegate metadata (personal, fleet-replicated) ──

NETWORK_STORAGE_DELEGATE_SET_ID = "autonomy.network.storage-delegate"


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="genesis_id")
class NetworkStorageDelegateV1(SettingSchema):
    """Public index for an org signing key held in personal audited Settings."""

    set_id = NETWORK_STORAGE_DELEGATE_SET_ID
    schema_revision = 1
    organization: str = field(required=True, description="Local organization scope.")
    persona_pub: str = field(required=True, description="Issuing member public key.")
    public_key: str = field(required=True, description="Delegate public key.")
    key_reference: str = field(required=True, description="Personal audited Setting key.")
    expires_at: int = field(required=True, description="Grant expiry, epoch milliseconds.")
    grant_event_id: str = field(required=True, description="Organization delegation event.")


@home("machine")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="org_uuid")
class MachineServingConnectorV1(SettingSchema):
    """Supervisor-owned process credential index; never contains the bearer."""

    set_id = "autonomy.machine.serving-connector"
    schema_revision = 1
    token_hash: str = field(required=True, description="SHA256 of process bearer.")
    organization: str = field(required=True, description="Local owning graph scope.")
    org_uuid: str = field(required=True, description="Registry organization binding.")
    pid: int = field(required=True, description="Recorded connector process ID.")
    process_start: str = field(required=True, description="Kernel boot/start identity.")
    boot_commit: str = field(required=True, description="Loaded connector code generation.")
    protocol_version: int = field(required=True, description="Resolver wire version.")
    resolver_port: int = field(required=True, description="Warm dashboard loopback port.")


@home("machine")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="org_uuid")
class MachineServingConnectorV2(SettingSchema):
    """Supervisor-owned process credential index; never contains the bearer.

    Revision 2 drops ``org_uuid`` from the payload: the key already carries
    it (operator ruling 2026-09-22; a repeated key invites drift). Revision 1
    rows upconvert by dropping the field."""

    set_id = "autonomy.machine.serving-connector"
    schema_revision = 2
    token_hash: str = field(required=True, description="SHA256 of process bearer.")
    organization: str = field(required=True, description="Local owning graph scope.")
    pid: int = field(required=True, description="Recorded connector process ID.")
    process_start: str = field(required=True, description="Kernel boot/start identity.")
    boot_commit: str = field(required=True, description="Loaded connector code generation.")
    protocol_version: int = field(required=True, description="Resolver wire version.")
    resolver_port: int = field(required=True, description="Warm dashboard loopback port.")


MACHINE_SERVING_CONNECTOR_REVISION = 2
_register_upconverter(
    "autonomy.machine.serving-connector", 1, MACHINE_SERVING_CONNECTOR_REVISION,
    lambda payload: {k: v for k, v in dict(payload).items() if k != "org_uuid"},
)


# ── autonomy.network.membership-checkpoint (local adopted cache) ──


NETWORK_CHECKPOINT_CACHE_SET_ID = "autonomy.network.membership-checkpoint"
NETWORK_CHECKPOINT_CACHE_REVISION = 2
#: Adopted records retained per org, newest first. A verifier accepts a
#: proof under any retained record at or after the prover's admission
#: (OrgAdmission.tla rule E-any-adm), so the retained span bounds how far
#: behind a peer may be and still be admitted without catching up first.
NETWORK_CHECKPOINT_HISTORY_LIMIT = 64


def _validate_checkpoint_record(cls_name: str, seq: object, record: object, where: str) -> None:
    if type(seq) is not int or seq < 0:
        raise SchemaValidationError(f"{cls_name}: {where} seq must be a non-negative integer")
    if not isinstance(record, dict) or record.get("seq") != seq:
        raise SchemaValidationError(
            f"{cls_name}: {where} must be the checkpoint object whose seq matches")


@host_readable
@home("organization")
@publication_band(min="raw", max="raw")
@singleton(key="default")
class NetworkMembershipCheckpointV1(SettingSchema):
    """Revision 1 of the adopted-checkpoint cache: the newest adopted record
    only. Registered so stored rows reshape to revision 2 on read (their one
    record becomes the whole history)."""

    set_id = NETWORK_CHECKPOINT_CACHE_SET_ID
    schema_revision = 1

    seq: int = field(required=True, description="Sequence number of the adopted checkpoint.")
    record: dict = field(required=True, description="The adopted checkpoint record.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if isinstance(payload, dict):
            _validate_checkpoint_record(cls.__name__, payload.get("seq"), payload.get("record"), "'record'")


@host_readable
@home("organization")
@publication_band(min="raw", max="raw")
@singleton(key="default")
class NetworkMembershipCheckpointV2(SettingSchema):
    """The membership checkpoints this node has adopted: the newest, and a
    bounded history of earlier ones.

    ``seq``/``record`` are the newest adopted checkpoint (auto-tmers,
    graph://da0dd9fb-e75): sign-on decides whether a fresh checkpoint is due
    by comparing the current fold's roots to it, never by calling the
    registry, and the next checkpoint hash-links ``prev`` to it. ``history``
    keeps every adopted record by seq (as a string key, JSON) up to
    NETWORK_CHECKPOINT_HISTORY_LIMIT, newest kept: the org hello verifier
    accepts a peer's proof under any retained record at or after that
    peer's admission and proves back under the peer's seq (OrgAdmission.tla
    rules E-any-adm and prover-downgrade, auto-qrmlg.11), so a member that
    adopted a newer checkpoint before pulling its events still syncs with
    one that has not. Revision 2 adds ``history``; a revision-1 row upgrades
    with its one record as the whole history.
    """

    set_id = NETWORK_CHECKPOINT_CACHE_SET_ID
    schema_revision = NETWORK_CHECKPOINT_CACHE_REVISION

    seq: int = field(
        required=True,
        description="Sequence number of the newest adopted checkpoint.",
    )
    record: dict = field(
        required=True,
        description=(
            "The newest adopted checkpoint record (the membership_commitment "
            "checkpoint schema; signed when this node published or verified it, "
            "else the {org, seq, members_root, checkpointers_root, ledger_head} "
            "state it adopted by fold)."
        ),
    )
    history: dict = field(
        required=False,
        description=(
            "Adopted records by seq (string keys), the newest "
            "NETWORK_CHECKPOINT_HISTORY_LIMIT of them; always contains the newest."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _validate_checkpoint_record(cls.__name__, payload.get("seq"), payload.get("record"), "'record'")
        history = payload.get("history")
        if history is None:
            return
        if not isinstance(history, dict):
            raise SchemaValidationError(f"{cls.__name__}: 'history' must be an object keyed by seq")
        if len(history) > NETWORK_CHECKPOINT_HISTORY_LIMIT:
            raise SchemaValidationError(
                f"{cls.__name__}: 'history' holds at most {NETWORK_CHECKPOINT_HISTORY_LIMIT} records")
        for key, record in history.items():
            if not isinstance(key, str) or not key.isdigit():
                raise SchemaValidationError(f"{cls.__name__}: 'history' keys are decimal seq strings")
            _validate_checkpoint_record(cls.__name__, int(key), record, f"'history[{key}]'")
        if str(payload["seq"]) not in history:
            raise SchemaValidationError(f"{cls.__name__}: 'history' must contain the newest record")


_register_upconverter(
    NETWORK_CHECKPOINT_CACHE_SET_ID, 1, NETWORK_CHECKPOINT_CACHE_REVISION,
    lambda payload: {**dict(payload), "history": {str(payload["seq"]): payload["record"]}},
)


# ── autonomy.network.serve-cert ───────────────────────────────


def _validate_root_serve_cert(payload: dict, cls_name: str, *, require_key_path: bool = True) -> None:
    """The ROOT-signed serving credential's field and chain checks (revision 2 shape:
    cert, viewer_cert, dns01_cert?, root_pub, not_after). Shared by the
    organization-homed NetworkServeCertV2 row and the machine-homed
    autonomy.machine.serve-cert row, which carries no key_path because its key
    lives in the machine vault (graph://67d0aa5f-885)."""
    cert_wire = _require_str(payload, "cert", cls_name, max_len=16384)
    if require_key_path:
        _require_str(payload, "key_path", cls_name, max_len=4096)
    root_pub = _require_hex(payload, "root_pub", cls_name,
                           length=NETWORK_PUB_HEX_LEN)
    not_after = payload.get("not_after")
    if type(not_after) is not int or not_after <= 0:
        raise SchemaValidationError(
            f"{cls_name}: 'not_after' must be a positive epoch-seconds "
            "integer"
        )

    # Fail-closed crypto gate. Lazy import keeps tools.graph importable
    # without `cryptography`; unavailable verifier → no write.
    try:
        from tools.network.idkit import (
            DelegationCert,
            IdkitError,
            verify_chain,
        )
    except Exception as exc:  # pragma: no cover — env without idkit deps
        raise SchemaValidationError(
            f"{cls_name}: cannot verify the serve-cert — "
            f"tools.network.idkit is unavailable ({exc}); refusing the "
            "write (fail-closed)"
        ) from exc
    try:
        cert = DelegationCert.from_json(cert_wire)
        viewer_cert = DelegationCert.from_json(
            _require_str(payload, "viewer_cert", cls_name, max_len=16384)
        )
        dns01_wire = payload.get("dns01_cert")
        dns01_cert = (
            None if dns01_wire is None else DelegationCert.from_json(
                _require_str(payload, "dns01_cert", cls_name, max_len=16384)
            )
        )
    except Exception as e:
        raise SchemaValidationError(
            f"{cls_name}: serving certificate does not parse as a delegation "
            f"certificate: {e}"
        ) from e

    if tuple(cert.scope) != (SERVE_CERT_SCOPE,):
        raise SchemaValidationError(
            f"{cls_name}: cert scope must be exactly {SERVE_CERT_SCOPE!r}, "
            f"got {list(cert.scope)}"
        )
    if cert.parent_cert is not None:
        raise SchemaValidationError(
            f"{cls_name}: registry cert must be issued directly by the org root"
        )
    if (
        cert.subject.kind != "persona"
        or re.fullmatch(r"[0-9a-f]{64}", cert.subject.id) is None
    ):
        raise SchemaValidationError(
            f"{cls_name}: cert subject must be a canonical "
            "organization-scoped persona public key"
        )
    if cert.not_after != not_after:
        raise SchemaValidationError(
            f"{cls_name}: 'not_after' ({not_after}) does not match the "
            f"cert's not_after ({cert.not_after})"
        )
    if (
        viewer_cert.child_pub != cert.child_pub
        or viewer_cert.org != cert.org
        or tuple(viewer_cert.scope) != tuple(cert.scope)
        or viewer_cert.not_before != cert.not_before
        or viewer_cert.not_after != cert.not_after
    ):
        raise SchemaValidationError(
            f"{cls_name}: registry and viewer certificates must name "
            "the same child key, organization, scope, and validity window"
        )
    if viewer_cert.parent_cert is not None:
        raise SchemaValidationError(
            f"{cls_name}: viewer cert must be issued directly by the org root"
        )
    if (
        viewer_cert.subject.kind != "operator"
        or viewer_cert.subject.id != viewer_cert.child_pub
    ):
        raise SchemaValidationError(
            f"{cls_name}: viewer cert subject must be identity-neutral "
            "{kind: operator, id: child_pub}"
        )
    if dns01_cert is not None:
        if (
            dns01_cert.child_pub != cert.child_pub
            or dns01_cert.org != cert.org
            or tuple(dns01_cert.scope) != ("serve:dns-01",)
            or dns01_cert.not_before != cert.not_before
            or dns01_cert.not_after != cert.not_after
            or dns01_cert.parent_cert is not None
            or dns01_cert.subject != cert.subject
        ):
            raise SchemaValidationError(
                f"{cls_name}: dns01_cert must be a direct-root "
                "serve:dns-01 certificate over the same child, persona, "
                "organization, and validity window"
            )

    # Settings validation has no injected clock, so verify both chains at
    # a point inside their common validity window. The HTTP route and
    # supervisor separately enforce current-time validity.
    mid = (cert.not_before + cert.not_after) // 2
    try:
        candidates = [(cert, SERVE_CERT_SCOPE), (viewer_cert, SERVE_CERT_SCOPE)]
        if dns01_cert is not None:
            candidates.append((dns01_cert, "serve:dns-01"))
        for candidate, required_scope in candidates:
            verified = verify_chain(
                candidate,
                root_pub,
                org=cert.org,
                now=mid,
                required_scope=required_scope,
            )
            if verified.depth != 1:
                raise IdkitError(
                    "serving delegates must be issued directly by the org root"
                )
    except IdkitError as e:
        raise SchemaValidationError(
            f"{cls_name}: serving cert does not chain to root_pub with "
            f"{SERVE_CERT_SCOPE} scope: {e}"
        ) from e


def _validate_persona_serve_cert(payload: dict, cls_name: str, *, require_key_path: bool = True) -> None:
    """The PERSONA-signed serving credential's field and chain checks (revision 3
    shape: cert, dns01_cert?, persona_pub, not_after). Shared by the
    organization-homed NetworkServeCertV3 row and the machine-homed
    autonomy.machine.serve-cert row (graph://67d0aa5f-885)."""
    cert_wire = _require_str(payload, "cert", cls_name, max_len=16384)
    if require_key_path:
        _require_str(payload, "key_path", cls_name, max_len=4096)
    persona_pub = _require_hex(payload, "persona_pub", cls_name,
                               length=NETWORK_PUB_HEX_LEN)
    not_after = payload.get("not_after")
    if type(not_after) is not int or not_after <= 0:
        raise SchemaValidationError(
            f"{cls_name}: 'not_after' must be a positive epoch-seconds "
            "integer"
        )
    if "viewer_cert" in payload:
        raise SchemaValidationError(
            f"{cls_name}: viewer_cert is retired — viewers verify the "
            "per-link channel key (graph://807b4e11-3e9), not a certificate"
        )
    if "root_pub" in payload:
        raise SchemaValidationError(
            f"{cls_name}: root_pub is retired — the chain anchors at "
            "persona_pub; the root never signs serving credentials"
        )

    try:
        from tools.network.idkit import (
            DelegationCert,
            IdkitError,
            verify_chain,
        )
    except Exception as exc:  # pragma: no cover — env without idkit deps
        raise SchemaValidationError(
            f"{cls_name}: cannot verify the serve-cert — "
            f"tools.network.idkit is unavailable ({exc}); refusing the "
            "write (fail-closed)"
        ) from exc
    try:
        cert = DelegationCert.from_json(cert_wire)
        dns01_wire = payload.get("dns01_cert")
        dns01_cert = (
            None if dns01_wire is None else DelegationCert.from_json(
                _require_str(payload, "dns01_cert", cls_name, max_len=16384)
            )
        )
    except Exception as e:
        raise SchemaValidationError(
            f"{cls_name}: serving certificate does not parse as a "
            f"delegation certificate: {e}"
        ) from e

    if tuple(cert.scope) != (SERVE_CERT_SCOPE,):
        raise SchemaValidationError(
            f"{cls_name}: cert scope must be exactly {SERVE_CERT_SCOPE!r}, "
            f"got {list(cert.scope)}"
        )
    if cert.parent_cert is not None:
        raise SchemaValidationError(
            f"{cls_name}: the serving cert must be issued directly by "
            "the persona"
        )
    if cert.subject.kind != "persona" or cert.subject.id != persona_pub:
        raise SchemaValidationError(
            f"{cls_name}: cert subject must be exactly the anchoring "
            "persona ({kind: persona, id: persona_pub})"
        )
    if cert.not_after != not_after:
        raise SchemaValidationError(
            f"{cls_name}: 'not_after' ({not_after}) does not match the "
            f"cert's not_after ({cert.not_after})"
        )
    if dns01_cert is not None and (
        dns01_cert.child_pub != cert.child_pub
        or dns01_cert.org != cert.org
        or tuple(dns01_cert.scope) != ("serve:dns-01",)
        or dns01_cert.not_before != cert.not_before
        or dns01_cert.not_after != cert.not_after
        or dns01_cert.parent_cert is not None
        or dns01_cert.subject != cert.subject
    ):
        raise SchemaValidationError(
            f"{cls_name}: dns01_cert must be a direct persona-signed "
            "serve:dns-01 delegate over the same child key, organization, "
            "persona, and validity window"
        )

    mid = (cert.not_before + cert.not_after) // 2
    try:
        candidates = [(cert, SERVE_CERT_SCOPE)]
        if dns01_cert is not None:
            candidates.append((dns01_cert, "serve:dns-01"))
        for candidate, required_scope in candidates:
            verified = verify_chain(
                candidate,
                persona_pub,
                org=cert.org,
                now=mid,
                required_scope=required_scope,
            )
            if verified.depth != 1:
                raise IdkitError(
                    "serving delegates must be issued directly by the persona"
                )
    except IdkitError as e:
        raise SchemaValidationError(
            f"{cls_name}: serving cert does not chain to persona_pub "
            f"with {required_scope} scope: {e}"
        ) from e


#: Not forced into any one store. This records that the question was
#: ASKED -- must this live in the operator's own database, or on
#: this machine alone? -- and answered no, which is different
#: from nobody having considered it.
#:
#: It is not a prohibition. The operator owns workspaces, so
#: their database is the organizational home of their own
#: things; reading this as "anywhere but personal" refuses
#: writes that are correct.
@publication_band(min="raw", max="raw")
@home("organization")
#: ONE ROW PER MACHINE, not per org (auto-527te, graph://90ba11c8-3d3). This
#: was `@singleton(key="default")`, and that cardinality was the defect: the
#: row names a mode-0600 serving key FILE that is local to one machine and must
#: never replicate, while this set is org-homed and DOES replicate. A single
#: fleet-wide row therefore landed on every machine while only the minting one
#: held the key — every other machine read `key-missing` and could not serve,
#: and each new mint evicted the last working machine.
#:
#: The key is the owning machine's id. Keys are caller-supplied, so legacy
#: rows written at "default" remain valid and readable: the machine holding
#: that row's key file keeps serving off it uninterrupted, and every other
#: machine ignores it (link_serving_supervisor._rows_owned_by_this_machine).
@keyed_per_entity(key_strategy="machine_id")
class NetworkServeCertV2(SettingSchema):
    """One serving key with two context-specific root-signed certificates.

    DEPRECATED 2026-09-20 (graph://67d0aa5f-885 D5): no code reads or writes
    this set any more. This machine's serving credential is the machine-homed
    ``autonomy.machine.serve-cert`` row and its key is a machine-vault row.
    The class stays so existing rows still validate at their revision.

    ``cert`` is persona-bearing and used only for registry tunnel admission.
    ``viewer_cert`` is identity-neutral and is the only certificate permitted
    in viewer SERVER_HELLO bytes. Both certify the same fresh child key,
    organization, exact ``tunnel:serve`` scope, and validity window.

    The delegate's private key is DELIBERATELY not stored here. This is an
    unattended managed subprocess: it signs SERVER_HELLO for every viewer
    channel with no human present, so its key must be usable at rest — it
    cannot be a passphrase-sealed armor. Rather than weaken the org-key's I1
    discipline by admitting raw key material into the settings store, the
    serving key lives as a mode-0600 FILE on disk (the standard shape for an
    unattended service key), and this row records only its ``key_path``. New
    rows store a portable basename resolved against the manifest-rooted
    serving-key directory; legacy absolute rows remain readable in place. The
    settings store thus still holds no plaintext key material of any kind; the
    signing secret is a filesystem credential protected by file permissions.
    It is also only a narrow delegate
    (``tunnel:serve`` only), short-lived (30-day TTL, I7), and auto-expiring —
    never the sovereign root, which only the operator's browser ever holds and
    only to MINT this delegate.

    There is no compatibility conversion from the former single-certificate
    shape: a row missing ``viewer_cert`` is simply unusable and the next root
    unlock provisions a fresh credential.
    """

    set_id = NETWORK_SERVE_CERT_SET_ID
    schema_revision = NETWORK_SERVE_CERT_REVISION

    cert: str = field(
        required=True,
        description=(
            "The root-signed tunnel:serve delegation certificate in canonical "
            "idkit wire JSON (tools/network/idkit DelegationCert.to_json). "
            "Persona-bearing and used only for registry tunnel admission."
        ),
    )
    viewer_cert: str = field(
        required=True,
        description=(
            "The identity-neutral root-signed tunnel:serve certificate used "
            "only in viewer SERVER_HELLO bytes. Its subject is exactly "
            "{kind: operator, id: child_pub}."
        ),
    )
    dns01_cert: str | None = field(
        required=False,
        description=(
            "Optional direct-root serve:dns-01 certificate over the same "
            "serving child key. It authorizes only persona-scoped ACME TXT "
            "present/cleanup operations and is never exposed to Certbot."
        ),
    )
    key_path: str = field(
        required=True,
        description=(
            "Portable basename of the mode-0600 file holding the delegate's "
            "Ed25519 signing key (legacy absolute paths remain readable). The "
            "key is a server-side filesystem credential, never settings-store "
            "data; the supervisor resolves it within the manifest-rooted key "
            "directory and verifies it matches the cert's child_pub before "
            "launching the connector."
        ),
    )
    root_pub: str = field(
        required=True,
        description=(
            "The org root public key this delegate chains to (64 lowercase "
            "hex = the key id). The chain is verified against it at write."
        ),
    )
    not_after: int = field(
        required=True,
        description=(
            "Epoch seconds the delegate expires — mirrors the cert's "
            "not_after, so startup/serve paths can check expiry without "
            "parsing the cert."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _validate_root_serve_cert(payload, cls.__name__, require_key_path=True)


@publication_band(min="raw", max="raw")
@home("organization")
#: ONE ROW PER MACHINE — see the identical note on NetworkServeCertV2. The
#: serving key is a machine-local file; this set replicates; so the row that
#: names it cannot be a fleet-wide singleton.
@keyed_per_entity(key_strategy="machine_id")
class NetworkServeCertV3(SettingSchema):
    """One serving key with PERSONA-signed registry-facing certificates.

    DEPRECATED 2026-09-20 (graph://67d0aa5f-885 D5): no code reads or writes
    this set any more; see NetworkServeCertV2.

    The self-service serving credential (graph://da0dd9fb-e75, auto-55vwi):
    the member's persona signs the registry certificate (and the optional
    dns01 certificate) over a fresh serving child — the org root is never
    opened to provision serving, so any member can. The registry admits the
    tunnel because the hello's membership proof places the persona under the
    org's committed member set; the chain itself anchors at the persona.

    There is NO viewer certificate: viewers authenticate the serving side by
    the per-link channel key from the link's URL fragment
    (graph://807b4e11-3e9). A revision-2 row keeps serving through the
    migration window via the v2 hello path and is replaced — never
    converted — at the next provisioning repair.

    The private key stays a mode-0600 filesystem credential; the row records
    only ``key_path``, exactly as revision 2 did.
    """

    set_id = NETWORK_SERVE_CERT_SET_ID
    schema_revision = 3

    cert: str = field(
        required=True,
        description=(
            "The PERSONA-signed tunnel:serve delegation certificate in "
            "canonical idkit wire JSON. Subject and signer are the same "
            "persona; used only for registry tunnel admission (hello v3)."
        ),
    )
    dns01_cert: str | None = field(
        required=False,
        description=(
            "Optional persona-signed serve:dns-01 certificate over the same "
            "serving child key, same subject, same validity window."
        ),
    )
    key_path: str = field(
        required=True,
        description=(
            "Portable basename of the mode-0600 file holding the serving "
            "child's Ed25519 signing key (as in revision 2)."
        ),
    )
    persona_pub: str = field(
        required=True,
        description=(
            "The persona this credential chains to (64 lowercase hex): the "
            "chain anchor, and the identity the membership proof covers. "
            "Replaces revision 2's root_pub."
        ),
    )
    not_after: int = field(
        required=True,
        description="Epoch seconds the delegate expires (mirrors the cert).",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _validate_persona_serve_cert(payload, cls.__name__, require_key_path=True)

    # No upconvert: a revision-2 row targeted at revision 3 reads as absent,
    # and the provisioning repair mints a fresh credential — the crib's
    # serve-cert lifecycle rule. Revision-2 rows keep working at their own
    # revision through the migration window (the supervisor reads both).


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="genesis_id")
class NetworkPersonaV1(SettingSchema):
    """Which persona THIS NODE holds the seed for, in one organization.

    Home: the operator's own database, declared because the write site
    already depends on it (``org_ops._record_persona``: two members'
    personas on one shared org row would each read the other's identity).
    The declaration replaces the ``org=None``-means-personal convention the
    caller relied on before writes without an org were refused.

    Key: the org's genesis event id (64 lowercase hex) — the same value the
    persona was derived under. Not a label like ``default``: org-key uses one
    because "one org may hold more than one network identity", and that
    multiplicity does not exist here. ``derive_persona`` is deterministic, so
    one personal root plus one org yields exactly one persona; keying on the
    derivation input makes the row self-describing and makes a re-found org
    (new genesis, genuinely different persona) a second row rather than a
    silent overwrite of the first.

    Scope: written with ``org=None``, which resolves to ``personal.db`` — this
    operator's own database, NOT the org's shared one. That is the whole point.
    An org DB is shared by its members; this row answers "which persona is
    MINE", a question with a different answer for every reader, and a shared
    store has no "me". Two members writing it under ``org=<slug>`` would
    collide on one (set_id, key, org) row and each would read the other's
    identity — silent misattribution in the record whose purpose is correct
    attribution.

    The complementary fact — "persona P is a member of org O with role R" — is
    shared, and already lives in the org ledger: signed, replicated, and
    merge-defined by folding an event DAG. It is not duplicated here. What the
    ledger cannot say is which of its members is the caller, because that
    depends on who holds which seed. This row says only that, so it needs no
    merge rule, no sync, and no replication: a second node with the same
    personal root re-derives the same persona and writes the same row locally.

    Public halves only. The persona private key is re-derivable from the
    personal root seed whenever a signature is actually needed, so storing it
    would convert a public index into a secret store for no gain.
    """

    set_id = NETWORK_PERSONA_SET_ID
    schema_revision = NETWORK_PERSONA_REVISION

    persona_pub: str = field(
        required=True,
        description=(
            "The persona's Ed25519 PUBLIC key (64 lowercase hex = the key "
            "id): HKDF-SHA256(personal_root_seed, salt=persona-v1, "
            "info=genesis_id). Deterministic within an org, and a different "
            "key in each org. This is the stable member id bound at claim time — "
            "NOT the rotatable current signing key, which diverges from it at "
            "the first rekey."
        ),
    )
    derived_at: str = field(
        required=True,
        description="ISO-8601 UTC timestamp of the ceremony that derived it.",
    )
    source: str = field(
        required=True,
        description=(
            "Which ceremony produced the persona: 'found' (this node founded "
            "the org) or 'join' (this node claimed membership under an "
            "invite). Known with certainty because the row is written at that "
            "ceremony, which is the only moment the value exists without a "
            "passphrase."
        ),
    )
    invite_ref: str = field(
        required=False,
        description="The invite this persona claimed under; join only.",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _require_hex(payload, "persona_pub", cls.__name__, length=NETWORK_PUB_HEX_LEN)
        _require_iso_ts(payload, "derived_at", cls.__name__)
        source = _require_str(payload, "source", cls.__name__, max_len=16)
        if source not in PERSONA_SOURCES:
            raise SchemaValidationError(
                f"{cls.__name__}: 'source' must be one of "
                f"{list(PERSONA_SOURCES)}, got {source!r}"
            )
        if source == "join" and not payload.get("invite_ref"):
            raise SchemaValidationError(
                f"{cls.__name__}: 'invite_ref' is required when source='join'"
            )
        # A private key here would be a category error, not a typo: the whole
        # design rests on this row being public-only. Reject the shapes a
        # careless caller would reach for rather than trusting review.
        for banned in ("private_hex", "persona_priv", "seed", "personal_root_seed",
                       "armored_private_key", "sealed"):
            if banned in payload:
                raise SchemaValidationError(
                    f"{cls.__name__}: {banned!r} must never be stored — this "
                    "row is public-only; the private half is re-derived from "
                    "the personal root seed when a signature is needed"
                )


# ── autonomy.network.org-recovery-key ──────────────────────────
#: An organization's recovery key, sealed to its founder's recovery code
#: (auto-60mc9, graph://fb8f04e0-caa §1).
NETWORK_ORG_RECOVERY_KEY_SET_ID = "autonomy.network.org-recovery-key"
NETWORK_ORG_RECOVERY_KEY_REVISION = 1
#: The sealing purpose; byte-identical to founding.js ORG_RECOVERY_KEY_PURPOSE.
ORG_RECOVERY_KEY_PURPOSE = "autonomy/org-recovery-key/v1"


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="genesis_id")
class NetworkOrgRecoveryKeyV1(SettingSchema):
    """One organization's recovery key, sealed to its founder's recovery code.

    The key is the organization's declared recovery factor: its public half
    is in the ledger genesis (``recovery.recovery_pub``) and at the registry,
    and every root rotation needs its co-signature. Minted fresh per
    organization at founding, so recovery keys never link one person's
    organizations; its seed is sealed to the recipient key of the founder's
    personal recovery code (the armor's recovery slot), so only the printed
    code opens it, and a later theft of the root, the password or the
    machine does not.

    Home: the operator's own database, so every machine of theirs can recover
    the organization. Key: the organization's genesis id, the event the
    recovery key is declared in. Ciphertext and public halves only.
    """

    set_id = NETWORK_ORG_RECOVERY_KEY_SET_ID
    schema_revision = NETWORK_ORG_RECOVERY_KEY_REVISION

    recovery_pub: str = field(
        required=True,
        description=(
            "The recovery key's Ed25519 public key (64 lowercase hex), as "
            "declared in the genesis and at the registry."
        ),
    )
    recipient_public_key: str = field(
        required=True,
        description=(
            "The recovery code's X25519 recipient key the seed is sealed to "
            "(64 lowercase hex), from the personal armor's recovery slot."
        ),
    )
    sealed_recovery_key: str = field(
        required=True,
        description=(
            "Hex of the idkit sealing record over the recovery key's 32-byte "
            f"seed, sealed to recipient_public_key under {ORG_RECOVERY_KEY_PURPOSE!r}."
        ),
    )
    created_at: str = field(
        required=True,
        description="ISO-8601 UTC timestamp of the founding that minted it.",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _require_hex(payload, "recovery_pub", cls.__name__, length=NETWORK_PUB_HEX_LEN)
        _require_hex(payload, "recipient_public_key", cls.__name__, length=NETWORK_PUB_HEX_LEN)
        _require_iso_ts(payload, "created_at", cls.__name__)
        sealed = _require_str(payload, "sealed_recovery_key", cls.__name__, max_len=1024)
        if len(sealed) != _SEALED_ROOT_KEY_HEX_LEN or not _HEX_RE.match(sealed):
            raise SchemaValidationError(
                f"{cls.__name__}: 'sealed_recovery_key' must be the "
                f"{_SEALED_ROOT_KEY_HEX_LEN}-char lowercase-hex idkit sealed "
                "record of a 32-byte seed; plaintext is refused (I1)"
            )
