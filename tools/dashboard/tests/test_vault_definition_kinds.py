"""Deposit validators for registry kinds (auto-9ynrc.1)."""

from __future__ import annotations

import base64
import io
import urllib.error

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from tools.dashboard import vault_definition_kinds as kinds


def _ssh_key(password: bytes | None = None) -> str:
    key = ed25519.Ed25519PrivateKey.generate()
    if password:
        # PKCS#8: encrypting the OpenSSH format needs the optional bcrypt module.
        return key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(password),
        ).decode()
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()


def _armor(packet: bytes, kind: str = "PRIVATE") -> str:
    body = base64.b64encode(packet).decode()
    return (f"-----BEGIN PGP {kind} KEY BLOCK-----\nComment: test\n\n{body}\n=abcd\n"
            f"-----END PGP {kind} KEY BLOCK-----\n")


def test_ssh_private_key_must_open_without_a_passphrase():
    kinds.validate("ssh-private-key", _ssh_key(), entry="e", org=None)
    with pytest.raises(kinds.KindRefused, match="passphrase"):
        kinds.validate("ssh-private-key", _ssh_key(b"pw"), entry="e", org=None)
    with pytest.raises(kinds.KindRefused, match="not an SSH private key"):
        kinds.validate("ssh-private-key", "ssh-ed25519 AAAA public-half", entry="e", org=None)


def test_gpg_private_key_must_be_an_armored_secret_key_block():
    # New-format packet header, tag 5 (Secret-Key), then a stub body.
    kinds.validate("gpg-private-key", _armor(bytes([0xC5, 3, 4, 0, 0])), entry="e", org=None)
    # Old-format header for tag 5: 0x80 | (5 << 2).
    kinds.validate("gpg-private-key", _armor(bytes([0x94, 3, 4, 0, 0])), entry="e", org=None)
    with pytest.raises(kinds.KindRefused, match="ASCII-armored"):
        kinds.validate("gpg-private-key", _armor(bytes([0xC6, 1, 4]), "PUBLIC"), entry="e", org=None)
    with pytest.raises(kinds.KindRefused, match="does not start with a secret key"):
        kinds.validate("gpg-private-key", _armor(bytes([0xC6, 1, 4])), entry="e", org=None)
    with pytest.raises(kinds.KindRefused, match="base64"):
        kinds.validate("gpg-private-key",
                       "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n!!!\n-----END PGP PRIVATE KEY BLOCK-----",
                       entry="e", org=None)


def test_file_and_password_take_any_value():
    kinds.validate("file", "anything\nat all", entry="e", org=None)
    kinds.validate("password", "hunter2", entry="e", org=None)


def test_github_user_login_makes_one_get_user_call(monkeypatch):
    calls = []

    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        calls.append((request.full_url, request.get_method(), request.headers["Authorization"]))
        return _Response(b'{"login": "operator-gh"}')

    monkeypatch.setattr(kinds.urllib.request, "urlopen", urlopen)
    assert kinds.github_user_login("tok") == "operator-gh"
    assert calls == [("https://api.github.com/user", "GET", "Bearer tok")]


def test_github_user_login_refuses_a_failed_call_without_echoing_the_token(monkeypatch):
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "Bad credentials", {}, None)

    monkeypatch.setattr(kinds.urllib.request, "urlopen", urlopen)
    with pytest.raises(kinds.KindRefused, match="returned 401") as info:
        kinds.github_user_login("secret-token")
    assert "secret-token" not in str(info.value)


def test_github_token_compares_the_owner_only_when_the_map_names_the_entry(monkeypatch):
    monkeypatch.setattr(kinds, "github_user_login", lambda _t: "operator-gh")
    owners = {"anchore:github.token.fork": ["operator-gh"], "anchore:github.token": ["anchore"]}
    monkeypatch.setattr(kinds, "mapped_github_owners", lambda entry, *, org: owners.get(entry, []))
    kinds.validate("github-token", "t", entry="anchore:github.token.fork", org="anchore")
    kinds.validate("github-token", "t", entry="anchore:unmapped", org="anchore")
    with pytest.raises(kinds.KindRefused, match="credential for anchore"):
        kinds.validate("github-token", "t", entry="anchore:github.token", org="anchore")


def test_an_unknown_kind_is_refused():
    with pytest.raises(kinds.KindRefused):
        kinds.validate("certificate", "x", entry="e", org=None)
