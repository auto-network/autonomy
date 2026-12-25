"""Ed25519 keypair basics: generation, signing, storage round-trip."""

from __future__ import annotations

import pytest

from tools.network.idkit import KeyPair, MalformedError, SignatureError, verify_signature


def test_generate_produces_hex_identifiers():
    kp = KeyPair.generate()
    assert len(kp.public_hex) == 64
    assert kp.public_hex == kp.public_hex.lower()
    bytes.fromhex(kp.public_hex)
    assert kp.key_id == kp.public_hex


def test_generate_is_not_deterministic():
    assert KeyPair.generate().public_hex != KeyPair.generate().public_hex


def test_sign_and_verify_roundtrip():
    kp = KeyPair.generate()
    sig = kp.sign_hex(b"payload")
    assert len(sig) == 128
    verify_signature(kp.public_hex, sig, b"payload")


def test_verify_rejects_wrong_key():
    kp, other = KeyPair.generate(), KeyPair.generate()
    sig = kp.sign_hex(b"payload")
    with pytest.raises(SignatureError):
        verify_signature(other.public_hex, sig, b"payload")


def test_verify_rejects_tampered_data():
    kp = KeyPair.generate()
    sig = kp.sign_hex(b"payload")
    with pytest.raises(SignatureError):
        verify_signature(kp.public_hex, sig, b"payloae")


def test_private_hex_roundtrip_restores_identity():
    kp = KeyPair.generate()
    restored = KeyPair.from_private_hex(kp.private_hex)
    assert restored.public_hex == kp.public_hex
    # Ed25519 signing is deterministic: same key + payload -> same signature.
    assert restored.sign_hex(b"data") == kp.sign_hex(b"data")


@pytest.mark.parametrize(
    "bad_pub",
    [
        "",  # empty
        "ab" * 31,  # too short
        "ab" * 33,  # too long
        "AB" * 32,  # uppercase
        "zz" * 32,  # not hex
        "  " + "ab" * 31,  # right length, but bytes.fromhex would skip whitespace
        "ab" * 31 + "\n\t",  # trailing whitespace
        None,
        1234,
    ],
)
def test_verify_rejects_malformed_public_key(bad_pub):
    kp = KeyPair.generate()
    sig = kp.sign_hex(b"payload")
    with pytest.raises(MalformedError):
        verify_signature(bad_pub, sig, b"payload")


@pytest.mark.parametrize("bad_sig", ["", "ab" * 63, "AB" * 64, "zz" * 64, None])
def test_verify_rejects_malformed_signature(bad_sig):
    kp = KeyPair.generate()
    with pytest.raises(MalformedError):
        verify_signature(kp.public_hex, bad_sig, b"payload")


def test_from_private_hex_rejects_malformed_input():
    with pytest.raises(MalformedError):
        KeyPair.from_private_hex("nope")


# ── a check that came out good isn't made twice ───────────────────────────


@pytest.fixture
def remembered(monkeypatch):
    """Nothing remembered yet; counts the checks really made."""
    from collections import OrderedDict

    from tools.network.idkit import keys

    monkeypatch.setattr(keys, "_good", OrderedDict())
    made = []
    real = keys.load_public_key
    monkeypatch.setattr(keys, "load_public_key", lambda key: made.append(key) or real(key))
    return keys, made


def test_the_same_check_is_made_once_and_every_other_one_is_made(remembered):
    keys, made = remembered
    kp, other = KeyPair.generate(), KeyPair.generate()
    sig = kp.sign_hex(b"payload")
    for _ in range(3):
        verify_signature(kp.public_hex, sig, b"payload")
    assert len(made) == 1
    # Not for other bytes, another key, or another signature, and not after the good one either.
    for wrong in ((kp.public_hex, sig, b"payloae"), (other.public_hex, sig, b"payload"),
                  (kp.public_hex, other.sign_hex(b"payload"), b"payload"),
                  (kp.public_hex, sig, b""), (kp.public_hex, sig, b"payload" + b"\0")):
        with pytest.raises(SignatureError):
            verify_signature(*wrong)


def test_a_no_is_never_remembered(remembered):
    keys, made = remembered
    kp = KeyPair.generate()
    wrong = kp.sign_hex(b"another")
    for _ in range(3):
        with pytest.raises(SignatureError):
            verify_signature(kp.public_hex, wrong, b"payload")
    assert len(made) == 3 and not keys._good


def test_what_is_malformed_is_refused_before_anything_is_looked_up(remembered):
    keys, made = remembered
    kp = KeyPair.generate()
    sig = kp.sign_hex(b"payload")
    verify_signature(kp.public_hex, sig, b"payload")
    for key, signature in ((kp.public_hex.upper(), sig), (kp.public_hex + " ", sig),
                           (kp.public_hex, sig.upper()), (kp.public_hex, sig + "\n")):
        with pytest.raises(MalformedError):
            verify_signature(key, signature, b"payload")


def test_it_holds_no_bytes_and_no_more_than_its_measure(remembered, monkeypatch):
    keys, made = remembered
    monkeypatch.setattr(keys, "_GOOD_KEPT", 4)
    kp = KeyPair.generate()
    signed = [(kp.sign_hex(bytes([n])), bytes([n])) for n in range(6)]
    for sig, data in signed:
        verify_signature(kp.public_hex, sig, data)
        verify_signature(kp.public_hex, *signed[0])         # the one in use stays
    assert len(keys._good) == 4 and all(len(kept) == 32 for kept in keys._good)
    before = len(made)
    verify_signature(kp.public_hex, *signed[0])
    assert len(made) == before
    verify_signature(kp.public_hex, *signed[1])             # gone: checked again, still good
    assert len(made) == before + 1
    long = b"x" * (keys._GOOD_MAX_BYTES + 1)
    sig = kp.sign_hex(long)
    kept = set(keys._good)
    verify_signature(kp.public_hex, sig, long)
    assert set(keys._good) == kept, "a long one is checked each time"


def test_many_threads_at_once(remembered):
    from concurrent.futures import ThreadPoolExecutor

    kp = KeyPair.generate()
    sig = kp.sign_hex(b"payload")

    def ask(n):
        if n % 2:
            verify_signature(kp.public_hex, sig, b"payload")
            return True
        with pytest.raises(SignatureError):
            verify_signature(kp.public_hex, sig, b"other")
        return True
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(ask, range(400)))
