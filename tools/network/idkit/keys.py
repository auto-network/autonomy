"""Ed25519 key handling.

A key id in idkit is simply the hex encoding of the raw 32-byte Ed25519
public key (64 lowercase hex chars) — unambiguous, self-describing, and
directly usable as a signature-verification key.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .errors import MalformedError, SignatureError

PUBLIC_KEY_HEX_LEN = 64  # 32 raw bytes
SIGNATURE_HEX_LEN = 128  # 64 raw bytes


def _decode_hex(value: str, expected_len: int, what: str) -> bytes:
    # Full-match, not fromhex: bytes.fromhex skips ASCII whitespace, and
    # string-anchored derivations (derive_persona) must never accept a
    # padded variant as a distinct valid input.
    if not isinstance(value, str) or not re.fullmatch(
        "[0-9a-f]{%d}" % expected_len, value
    ):
        raise MalformedError(f"{what} must be {expected_len} lowercase hex chars")
    return bytes.fromhex(value)


class KeyPair:
    """An Ed25519 keypair. Generate fresh or load from a stored private hex."""

    def __init__(self, private_key: Ed25519PrivateKey):
        self._private_key = private_key
        self._public_hex = private_key.public_key().public_bytes_raw().hex()

    @classmethod
    def generate(cls) -> "KeyPair":
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def from_private_hex(cls, private_hex: str) -> "KeyPair":
        raw = _decode_hex(private_hex, 64, "private key")
        return cls(Ed25519PrivateKey.from_private_bytes(raw))

    @property
    def public_hex(self) -> str:
        return self._public_hex

    @property
    def key_id(self) -> str:
        """Key id == hex of the raw public key."""
        return self._public_hex

    @property
    def private_hex(self) -> str:
        return self._private_key.private_bytes_raw().hex()

    def sign(self, data: bytes) -> bytes:
        return self._private_key.sign(data)

    def sign_hex(self, data: bytes) -> str:
        return self.sign(data).hex()


def load_public_key(public_hex: str) -> Ed25519PublicKey:
    raw = _decode_hex(public_hex, PUBLIC_KEY_HEX_LEN, "public key")
    try:
        return Ed25519PublicKey.from_public_bytes(raw)
    except ValueError as exc:
        raise MalformedError("public key bytes are not a valid Ed25519 point") from exc


#: Checks that came out good in this process, by a digest of everything that
#: went into them: whoever builds a ledger anew checks the same entries again,
#: thousands of times for one save into a private group. A yes for the same
#: key, signature and bytes is a yes for good. A no is never kept, and nothing
#: else is: not the bytes, and not what they permit.
_GOOD_KEPT = 32768
_GOOD_MAX_BYTES = 64 * 1024     # longer ones cost as much to digest as to check
_good: "OrderedDict[bytes, None]" = OrderedDict()
_good_lock = threading.Lock()   # nothing is waited for under it


def verify_signature(public_hex: str, sig_hex: str, data: bytes) -> None:
    """Verify *sig_hex* over *data* against *public_hex*.

    Raises :class:`SignatureError` on mismatch, :class:`MalformedError` on
    undecodable inputs. Returns None on success.
    """
    key = _decode_hex(public_hex, PUBLIC_KEY_HEX_LEN, "public key")
    sig = _decode_hex(sig_hex, SIGNATURE_HEX_LEN, "signature")
    # Both have a fixed length, so no two different checks share a digest.
    check = hashlib.sha256(key + sig + data).digest() if len(data) <= _GOOD_MAX_BYTES else None
    if check is not None:
        with _good_lock:
            if check in _good:
                _good.move_to_end(check)
                return
    try:
        load_public_key(public_hex).verify(sig, data)
    except InvalidSignature as exc:
        raise SignatureError("signature does not verify") from exc
    if check is not None:
        with _good_lock:
            _good[check] = None
            while len(_good) > _GOOD_KEPT:
                _good.popitem(last=False)
