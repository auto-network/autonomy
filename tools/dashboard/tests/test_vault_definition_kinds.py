"""Deposit validators for registry kinds (auto-9ynrc.1)."""

from __future__ import annotations

import io
import subprocess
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


@pytest.fixture(scope="module")
def gpg_keys(tmp_path_factory):
    """A real throwaway GPG key pair, exported armored (secret and public)."""
    home = tmp_path_factory.mktemp("gpg-home")
    gpg = ["gpg", "--homedir", str(home), "--batch", "--pinentry-mode", "loopback",
           "--passphrase", ""]
    subprocess.run([*gpg, "--quick-gen-key", "Throwaway <t@example.test>",
                    "ed25519", "sign", "never"], check=True, capture_output=True)
    secret = subprocess.run([*gpg, "--armor", "--export-secret-keys"],
                            check=True, capture_output=True).stdout.decode()
    public = subprocess.run([*gpg, "--armor", "--export"],
                            check=True, capture_output=True).stdout.decode()
    subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"], capture_output=True)
    return secret, public


def test_ssh_private_key_must_open_without_a_passphrase():
    kinds.validate("ssh-private-key", _ssh_key())
    with pytest.raises(kinds.KindRefused, match="passphrase"):
        kinds.validate("ssh-private-key", _ssh_key(b"pw"))
    with pytest.raises(kinds.KindRefused, match="not an SSH private key"):
        kinds.validate("ssh-private-key", "ssh-ed25519 AAAA public-half")


def test_gpg_private_key_must_be_an_armored_secret_key_block(gpg_keys):
    secret, public = gpg_keys
    kinds.validate("gpg-private-key", secret)
    with pytest.raises(kinds.KindRefused, match="does not start with a secret key"):
        kinds.validate("gpg-private-key", public)
    # The validator's finding: a bad armor CRC and a truncated packet body.
    bogus = ("-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nxQMEAAA=\n=bad!\n"
             "-----END PGP PRIVATE KEY BLOCK-----\n")
    for value in (bogus, "not a key"):
        with pytest.raises(kinds.KindRefused, match="not a valid GPG private key"):
            kinds.validate("gpg-private-key", value)


def test_file_and_password_take_any_value():
    kinds.validate("file", "anything\nat all")
    kinds.validate("password", "hunter2")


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


def test_github_token_needs_only_a_successful_get_user(monkeypatch):
    seen = []
    monkeypatch.setattr(kinds, "github_user_login", lambda token: seen.append(token) or "anyone")
    kinds.validate("github-token", "tok\n")
    assert seen == ["tok"]


def test_an_unknown_kind_is_refused():
    with pytest.raises(kinds.KindRefused):
        kinds.validate("certificate", "x")
