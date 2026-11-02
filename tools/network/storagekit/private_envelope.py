"""Private-group envelopes: the sealed rows of ``autonomy.org.private-envelope``.

A private group's whole record — its log, its roster key, its key control
and its content — travels as rows of one org-homed pool that every replica
stores and forwards, and only the group's managers and members can open
(design of record graph://912cc9da-fb3 §2a). A non-member learns the pool's
row count, sizes and timestamps and nothing else (decision D4), so every
row must look like every other:

    row = enc (32) || body            padded to exactly one of BUCKETS

- A **roster grant** is anonymous HPKE (``idkit.sealing``, suite 1 pinned
  by this format) to one manager's or member's org ``PersonaKemCredential``:
  ``enc`` is the HPKE encapsulated key, the suite byte is dropped on seal
  and restored on open.
- Every **other kind** is ChaCha20-Poly1305 under the epoch's roster key.
  Its ``enc`` is a fresh, real X25519 public key that nobody uses again; the
  nonce is derived from it. Both kinds therefore begin with a genuine curve
  point, so no curve, twist or constant-byte test tells a grant from any
  other row — grant counts would reveal roster size and churn.

The kind is the first plaintext byte, inside the ciphertext.

**Roster epochs.** An epoch is one roster key ``R_e`` and one signed
:class:`EpochStatement` naming the group, the previous epoch, the
recipients (managers ∪ members, persona ids), the org and group heads it was
minted at (for a newcomer, ``cited_heads`` is the group's chain head) and an
HMAC commitment to ``R_e``. A grant is constant-size, ``{epoch_id, R_e}``,
whatever the roster; the statement travels once per epoch, in the epoch's
**bridge** row under ``R_e`` together with ``R_{e-1}`` (null for a group's
first epoch), so a holder of the current key walks back through the whole
log. An epoch counts only once its statement verifies — signed by its
signer, committing to the very ``R_e`` that opened it — so a removed member
who still knows the group id cannot hand the roster a key of their own
without a statement the caller's fold check then judges (signer and
recipients against managers ∪ members at ``cited_heads``, B3).

Every way a row can fail to open — wrong key, altered byte, foreign row,
bad padding, a statement that does not verify — is the same outcome: the
row is not opened, and nothing distinguishes why.

Pure crypto, no I/O: ``tools.network.storagekit.private_pool`` reads and
writes the rows.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
import struct
from dataclasses import dataclass, field, fields, replace

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand

from tools.network.idkit import KeyPair, canonical_json
from tools.network.idkit import seal as hpke_seal
from tools.network.idkit import seal_open as hpke_open
from tools.network.idkit import verify_signature as idkit_verify_signature
from tools.network.idkit.errors import IdkitError
from tools.network.idkit.sealing import SUITE_X25519_HKDF_SHA256_CHACHA20POLY1305

from .errors import MalformedRecordError, StorageError
from .records import parse_canonical, record_id, signing_input
from .state import _require_hex, _require_id_tuple  # shared field validators

#: Every row's sealed bytes are exactly one of these lengths (§2a).
BUCKETS = (512, 2048, 8192, 32768)
MAX_ROW_BYTES = BUCKETS[-1]
ENC_LEN = 32
TAG_LEN = 16
NONCE_LEN = 12
ROSTER_KEY_LEN = 32
#: kind (1) || body length (4, big-endian) || body || zero padding
_FRAME_HEADER = 5
#: Every mint appends a multiple of this many grant rows, real and decoy, so
#: a non-member counting a burst learns nothing of a roster up to this size.
GRANT_PAD = 100
#: A grant's sealed length: its body is constant, so it is always this bucket.
GRANT_ROW_BYTES = BUCKETS[0]

#: The one HPKE suite a pool row is sealed under; its identifier is not on
#: the wire (a constant byte would mark every grant).
POOL_SEAL_SUITE = SUITE_X25519_HKDF_SHA256_CHACHA20POLY1305
GRANT_PURPOSE = "autonomy/private-envelope/v1/roster-grant"
STATEMENT_DOMAIN = b"autonomy.private-envelope.epoch-statement.v1\n"
_COMMIT_LABEL = b"autonomy/private-envelope/v1/key-commitment"
_EPOCH_KEY_INFO = b"autonomy/private-envelope/v1/epoch-aead\n"
_NONCE_LABEL = b"autonomy/private-envelope/v1/nonce\n"
_AEAD_AAD = b"autonomy/private-envelope/v1"

STATEMENT_VERSION = 1
_ID_HEX_LEN = 64
_KEY_HEX_LEN = 64
_SIG_HEX_LEN = 128

# Envelope kinds (§2a table). The value is the first plaintext byte.
ROSTER_GRANT = 1
EPOCH_BRIDGE = 2
LOG_EVENT = 3
KEY_CONTROL = 4
CLASS_GENERATION = 5
CONTENT_OBJECT = 6
#: Kinds sealed under an epoch's roster key; a grant is HPKE only.
EPOCH_KINDS = frozenset({EPOCH_BRIDGE, LOG_EVENT, KEY_CONTROL, CLASS_GENERATION, CONTENT_OBJECT})
#: Kinds whose body is the caller's own bytes (the signed record it carries).
PAYLOAD_KINDS = frozenset({LOG_EVENT, KEY_CONTROL, CLASS_GENERATION, CONTENT_OBJECT})


class EnvelopeError(StorageError):
    """A row cannot be sealed: the body is over the cap, or an input is malformed."""


# --------------------------------------------------------------------------- #
# Epoch statements.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EpochStatement:
    """The signed description of one roster epoch.

    ``epoch_id`` is the SHA-256 of :meth:`signing_input` — the statement
    without its signature. Verifying it here proves only that ``signer``
    signed these fields and that a roster key matches ``key_commitment``;
    whether ``signer`` may mint for the group, and whether ``recipients``
    equal managers ∪ members at ``cited_heads``, is the caller's fold check.
    """

    version: int
    group_id: str
    prev_epoch_id: "str | None"
    recipients: tuple
    cited_heads: tuple
    key_commitment: str
    signer: str
    signature: str

    def signed_dict(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        del d["signature"]
        d["recipients"] = list(d["recipients"])
        d["cited_heads"] = list(d["cited_heads"])
        return d

    def signing_input(self) -> bytes:
        return signing_input(STATEMENT_DOMAIN, self.signed_dict())

    @property
    def epoch_id(self) -> str:
        return record_id(self.signing_input())

    def to_json(self) -> bytes:
        return canonical_json({**self.signed_dict(), "signature": self.signature})

    @classmethod
    def from_json(cls, wire: bytes) -> "EpochStatement":
        data = parse_canonical(_STATEMENT_FIELDS, wire)
        for name in ("recipients", "cited_heads"):
            if not isinstance(data[name], list):
                raise MalformedRecordError(f"{name} must be a list")
            data[name] = tuple(data[name])
        statement = cls(**data)
        _check_statement(statement)
        return statement


_STATEMENT_FIELDS = tuple(f.name for f in fields(EpochStatement))


def _check_statement(statement: EpochStatement) -> None:
    if statement.version != STATEMENT_VERSION:
        raise MalformedRecordError(f"unsupported statement version: {statement.version!r}")
    _require_hex(statement.group_id, _ID_HEX_LEN, "group_id")
    if statement.prev_epoch_id is not None:
        _require_hex(statement.prev_epoch_id, _ID_HEX_LEN, "prev_epoch_id")
    _require_id_tuple(statement.recipients, "recipients")
    if not statement.recipients:
        raise MalformedRecordError("an epoch has at least one recipient")
    _require_id_tuple(statement.cited_heads, "cited_heads")
    _require_hex(statement.key_commitment, _ID_HEX_LEN, "key_commitment")
    _require_hex(statement.signer, _KEY_HEX_LEN, "signer")
    _require_hex(statement.signature, _SIG_HEX_LEN, "signature")


def key_commitment(roster_key: bytes) -> str:
    return hmac.new(roster_key, _COMMIT_LABEL, hashlib.sha256).hexdigest()


def verify_statement(statement: EpochStatement, roster_key: bytes) -> bool:
    """Whether *statement* is signed by its ``signer`` and commits to
    *roster_key*. Authority (may the signer mint, are the recipients the
    roster) is not judged here."""
    try:
        _check_statement(statement)
        idkit_verify_signature(statement.signer, statement.signature, statement.signing_input())
    except (MalformedRecordError, IdkitError):
        return False
    return (
        isinstance(roster_key, bytes) and len(roster_key) == ROSTER_KEY_LEN
        and hmac.compare_digest(key_commitment(roster_key), statement.key_commitment)
    )


def epoch_matches(statement: EpochStatement, required_recipients) -> bool:
    """The epoch rule (§2a): a write for the group may be sealed under this
    epoch only if its recipients are exactly *required_recipients* (managers
    ∪ members at the writer's frontier); otherwise the writer mints anew."""
    return set(statement.recipients) == set(required_recipients)


# --------------------------------------------------------------------------- #
# Row format.
# --------------------------------------------------------------------------- #
def _frame(kind: int, body: bytes, overhead: int, min_bytes: int = 0) -> bytes:
    """Kind, length and zero padding, sized so the sealed row lands exactly
    on the smallest bucket that holds it (and at least *min_bytes*)."""
    if not isinstance(body, (bytes, bytearray)):
        raise EnvelopeError("envelope body must be bytes")
    needed = max(overhead + _FRAME_HEADER + len(body), min_bytes)
    bucket = next((b for b in BUCKETS if b >= needed), None)
    if bucket is None:
        raise EnvelopeError(
            f"envelope body of {len(body)} bytes exceeds the {MAX_ROW_BYTES}-byte row cap"
        )
    plaintext = bytes([kind]) + struct.pack(">I", len(body)) + bytes(body)
    return plaintext + bytes(bucket - overhead - len(plaintext))


def _unframe(plaintext: bytes) -> "tuple[int, bytes] | None":
    if len(plaintext) < _FRAME_HEADER:
        return None
    kind = plaintext[0]
    (length,) = struct.unpack(">I", plaintext[1:_FRAME_HEADER])
    end = _FRAME_HEADER + length
    if end > len(plaintext) or any(plaintext[end:]):
        return None
    return kind, plaintext[_FRAME_HEADER:end]


def _fresh_point() -> bytes:
    return X25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def epoch_aead(epoch_id: str, roster_key: bytes) -> ChaCha20Poly1305:
    """The AEAD every non-grant row of the epoch is sealed under: a key
    expanded from ``R_e`` and bound to the epoch id, so a key paired with
    the wrong epoch opens nothing."""
    key = HKDFExpand(
        algorithm=hashes.SHA256(), length=32, info=_EPOCH_KEY_INFO + epoch_id.encode("ascii"),
    ).derive(roster_key)
    return ChaCha20Poly1305(key)


def _nonce(enc: bytes) -> bytes:
    return hashlib.sha256(_NONCE_LABEL + enc).digest()[:NONCE_LEN]


def seal_under_epoch(kind: int, epoch_id: str, roster_key: bytes, body: bytes,
                     *, min_bytes: int = 0) -> bytes:
    """One row of *kind* (any but a grant) sealed under the epoch's key, in
    the smallest bucket that holds it and at least *min_bytes*."""
    if kind not in EPOCH_KINDS:
        raise EnvelopeError(f"kind {kind!r} is not sealed under an epoch key")
    _require_hex(epoch_id, _ID_HEX_LEN, "epoch_id")
    if not isinstance(roster_key, bytes) or len(roster_key) != ROSTER_KEY_LEN:
        raise EnvelopeError("roster key must be 32 bytes")
    enc = _fresh_point()
    plaintext = _frame(kind, body, ENC_LEN + TAG_LEN, min_bytes)
    return enc + epoch_aead(epoch_id, roster_key).encrypt(_nonce(enc), plaintext, _AEAD_AAD)


def seal_grant(epoch_id: str, roster_key: bytes, recipient_kem_public_key: str) -> bytes:
    """One roster grant: ``{epoch_id, R_e}``, sealed anonymously to one
    recipient's org KEM public key. Constant size whatever the roster: the
    epoch's statement travels once, in its bridge row."""
    body = canonical_json({
        "epoch_id": _require_hex(epoch_id, _ID_HEX_LEN, "epoch_id"),
        "roster_key": base64.b64encode(roster_key).decode("ascii"),
    })
    plaintext = _frame(ROSTER_GRANT, body, ENC_LEN + TAG_LEN)
    record = hpke_seal(plaintext, recipient_kem_public_key, GRANT_PURPOSE, POOL_SEAL_SUITE)
    return record[1:]   # the pinned suite byte is not on the wire


def decoy_grant() -> bytes:
    """A row no key opens, shaped as a grant to a key nobody here holds: a
    fresh, real X25519 point and uniform bytes to the grant's length. The
    HPKE ciphertext of a real grant is uniform to anyone without its
    recipient's key, so neither a non-member nor another recipient can tell
    the two apart."""
    return _fresh_point() + os.urandom(GRANT_ROW_BYTES - ENC_LEN)


def grant_slots(recipient_count: int) -> int:
    """How many grant rows a mint for *recipient_count* appends: GRANT_PAD
    for a roster up to it, else the next multiple of it."""
    return max(1, -(-recipient_count // GRANT_PAD)) * GRANT_PAD


def _open_grant(row: bytes, kem_private_key: str) -> "tuple[str, bytes] | None":
    try:
        plaintext = hpke_open(bytes([POOL_SEAL_SUITE]) + row, kem_private_key, GRANT_PURPOSE)
    except IdkitError:
        return None
    framed = _unframe(plaintext)
    if framed is None or framed[0] != ROSTER_GRANT:
        return None
    try:
        data = parse_canonical(("epoch_id", "roster_key"), framed[1])
        epoch_id = _require_hex(data["epoch_id"], _ID_HEX_LEN, "epoch_id")
        roster_key = base64.b64decode(str(data["roster_key"]), validate=True)
    except (MalformedRecordError, binascii.Error, ValueError, TypeError):
        return None
    return (epoch_id, roster_key) if len(roster_key) == ROSTER_KEY_LEN else None


def _open_under(row: bytes, aead: ChaCha20Poly1305) -> "tuple[int, bytes] | None":
    try:
        plaintext = aead.decrypt(_nonce(row[:ENC_LEN]), row[ENC_LEN:], _AEAD_AAD)
    except InvalidTag:
        return None
    framed = _unframe(plaintext)
    if framed is None or framed[0] not in EPOCH_KINDS:
        return None
    return framed


def bridge_body(statement: EpochStatement, prev_roster_key: "bytes | None") -> bytes:
    """The epoch's one bridge row: its signed statement, and ``R_{e-1}``
    (null for a group's first epoch)."""
    if (statement.prev_epoch_id is None) != (prev_roster_key is None):
        raise EnvelopeError("a bridge carries the previous key exactly when the statement names one")
    return canonical_json({
        "statement": statement.to_json().decode("utf-8"),
        "prev_roster_key": None if prev_roster_key is None
        else base64.b64encode(prev_roster_key).decode("ascii"),
    })


def _open_bridge(
    body: bytes, epoch_id: str, roster_key: bytes,
) -> "tuple[EpochStatement, bytes | None] | None":
    """The statement and previous key of a bridge opened under
    ``(epoch_id, R_e)``, or None unless the statement is this epoch's,
    signed by its signer, and commits to the very ``R_e`` that opened it."""
    try:
        data = parse_canonical(("statement", "prev_roster_key"), body)
        statement = EpochStatement.from_json(str(data["statement"]).encode("utf-8"))
        prev = data["prev_roster_key"]
        prev_key = None if prev is None else base64.b64decode(str(prev), validate=True)
    except (MalformedRecordError, binascii.Error, ValueError, TypeError):
        return None
    if statement.epoch_id != epoch_id or not verify_statement(statement, roster_key):
        return None
    if (statement.prev_epoch_id is None) != (prev_key is None):
        return None
    if prev_key is not None and len(prev_key) != ROSTER_KEY_LEN:
        return None
    return statement, prev_key


# --------------------------------------------------------------------------- #
# Minting an epoch.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class MintedEpoch:
    statement: EpochStatement
    roster_key: bytes
    #: ``grant_slots(n)`` grant rows (one per recipient credential, the rest
    #: decoys, in random order), then the epoch's bridge row: the pool rows
    #: to append.
    rows: tuple

    @property
    def epoch_id(self) -> str:
        return self.statement.epoch_id


def mint_epoch(
    signer: KeyPair,
    *,
    group_id: str,
    recipients,
    cited_heads,
    prev: "tuple[str, bytes] | None" = None,
) -> MintedEpoch:
    """Mint a roster epoch for *recipients* (``PersonaKemCredential``s of
    managers ∪ members): a fresh ``R_e``, the statement *signer* (the
    minter's storage delegate) signs, a grant to each recipient, and the
    bridge row carrying the statement and, when there is a *prev*
    ``(epoch_id, R_prev)``, the key back to it. Uses only public keys, so it
    runs unattended.

    A non-member counting the rows and bytes of the burst learns only
    ``grant_slots(n)``: the grants are padded with decoys to it and
    shuffled (append order would otherwise reveal n), and the bridge, whose
    statement lists the recipients, is padded to the bucket the same
    statement would need with that many recipients (the largest bucket when
    that would not fit)."""
    credentials = list(recipients)
    personas = sorted({c.persona for c in credentials})
    if len(personas) != len(credentials):
        raise EnvelopeError("each recipient persona appears once")
    roster_key = os.urandom(ROSTER_KEY_LEN)
    unsigned = EpochStatement(
        version=STATEMENT_VERSION,
        group_id=_require_hex(group_id, _ID_HEX_LEN, "group_id"),
        prev_epoch_id=None if prev is None else _require_hex(prev[0], _ID_HEX_LEN, "prev_epoch_id"),
        recipients=_require_id_tuple(personas, "recipients"),
        cited_heads=_require_id_tuple(sorted(set(cited_heads)), "cited_heads"),
        key_commitment=key_commitment(roster_key),
        signer=signer.public_hex,
        signature="0" * _SIG_HEX_LEN,
    )
    statement = replace(unsigned, signature=signer.sign_hex(unsigned.signing_input()))
    _check_statement(statement)
    epoch_id = statement.epoch_id
    slots = grant_slots(len(credentials))
    rows = [seal_grant(epoch_id, roster_key, c.kem_public_key) for c in credentials]
    rows += [decoy_grant() for _ in range(slots - len(rows))]
    secrets.SystemRandom().shuffle(rows)
    prev_key = None if prev is None else prev[1]
    padded = replace(statement, recipients=tuple(f"{i:064x}" for i in range(slots)))
    floor = min(ENC_LEN + TAG_LEN + _FRAME_HEADER + len(bridge_body(padded, prev_key)),
                MAX_ROW_BYTES)
    rows.append(seal_under_epoch(
        EPOCH_BRIDGE, epoch_id, roster_key, bridge_body(statement, prev_key), min_bytes=floor,
    ))
    return MintedEpoch(statement, roster_key, tuple(rows))


# --------------------------------------------------------------------------- #
# Trial decryption.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Opened:
    row_key: str
    kind: int
    epoch_id: str
    #: Bridge: the bridge body (statement and previous key). Grant: empty.
    #: Otherwise the caller's bytes as sealed.
    body: bytes


@dataclass
class PoolReader:
    """One member's trial decryption of the pool, kept in memory for the
    life of a sign-in and fed incrementally.

    Each row is HPKE-tried against the member's KEM key once, ever; a row no
    held epoch key opens waits and is re-tried only with keys learned later
    (a grant, or a bridge walking back). An epoch counts only once its
    bridge row has opened and its statement verified against the key that
    opened it: until then nothing sealed under it is reported. Nothing here
    is written to disk.
    """

    kem_private_key: str
    #: epoch_id -> R_e, every epoch key held so far, verified or not.
    epoch_keys: dict = field(default_factory=dict)
    #: epoch_id -> the verified statement.
    statements: dict = field(default_factory=dict)
    _opened: dict = field(default_factory=dict, repr=False)
    _aeads: dict = field(default_factory=dict, repr=False)
    _seen: set = field(default_factory=set, repr=False)
    _waiting: dict = field(default_factory=dict, repr=False)

    @property
    def opened(self) -> dict:
        """row_key -> :class:`Opened`, for rows of verified epochs only."""
        return {k: o for k, o in self._opened.items() if o.epoch_id in self.statements}

    def ingest(self, rows) -> list:
        """Try each new ``(row_key, sealed bytes)``; returns what became
        visible, including older rows a newly learned key reached."""
        learned: list[str] = []
        before = set(self.opened)
        for row_key, sealed in rows:
            if row_key in self._seen:
                continue
            self._seen.add(row_key)
            if not isinstance(sealed, (bytes, bytearray)) or len(sealed) not in BUCKETS:
                continue
            sealed = bytes(sealed)
            if self._try_epochs(row_key, sealed, self._aeads, learned):
                continue
            grant = _open_grant(sealed, self.kem_private_key)
            if grant is not None:
                epoch_id, roster_key = grant
                self._opened[row_key] = Opened(row_key, ROSTER_GRANT, epoch_id, b"")
                self._learn(epoch_id, roster_key, learned)
                continue
            self._waiting[row_key] = sealed
        while learned:
            batch = {eid: self._aeads[eid] for eid in learned}
            learned = []
            for row_key, sealed in list(self._waiting.items()):
                if self._try_epochs(row_key, sealed, batch, learned):
                    del self._waiting[row_key]
        return [o for k, o in self.opened.items() if k not in before]

    def _learn(self, epoch_id: str, roster_key: bytes, learned: list) -> None:
        if epoch_id in self.epoch_keys:
            return
        self.epoch_keys[epoch_id] = roster_key
        self._aeads[epoch_id] = epoch_aead(epoch_id, roster_key)
        learned.append(epoch_id)

    def _try_epochs(self, row_key: str, sealed: bytes, aeads: dict, learned: list) -> bool:
        for epoch_id, aead in list(aeads.items()):
            framed = _open_under(sealed, aead)
            if framed is None:
                continue
            kind, body = framed
            if kind == EPOCH_BRIDGE:
                bridge = _open_bridge(body, epoch_id, self.epoch_keys[epoch_id])
                if bridge is None:
                    return False
                statement, prev_key = bridge
                self.statements[epoch_id] = statement
                if prev_key is not None:
                    self._learn(statement.prev_epoch_id, prev_key, learned)
            self._opened[row_key] = Opened(row_key, kind, epoch_id, body)
            return True
        return False

    def bridges(self) -> dict:
        """epoch_id -> previous epoch_id, for every verified epoch that has one."""
        return {eid: s.prev_epoch_id for eid, s in self.statements.items()
                if s.prev_epoch_id is not None}
