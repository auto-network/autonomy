"""Deposit validators for the kinds of the well-known secret registry.

A definition's ``kind`` (``autonomy.vault.definition``) selects one of these;
the Central deposit route runs it on the typed value before anything is
sealed, so a malformed value is refused while it can still be inspected
(graph://52d41773-fb9 §9; bead auto-9ynrc.1).

Each validator returns ``None`` or raises :class:`KindRefused`, whose message
names what was expected and never echoes the value.
"""

from __future__ import annotations

import binascii
import json
import logging
import subprocess
import tempfile
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

GITHUB_USER_URL = "https://api.github.com/user"
_GITHUB_TIMEOUT_SECONDS = 10


class KindRefused(ValueError):
    """The deposited value is not a valid secret of the definition's kind."""


def _ssh_private_key(value: str) -> None:
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization

    data = value.strip().encode("utf-8") + b"\n"
    for load in (serialization.load_ssh_private_key, serialization.load_pem_private_key):
        try:
            load(data, password=None)
            return
        except TypeError as exc:
            # cryptography raises TypeError when the key is encrypted.
            raise KindRefused(
                "the SSH private key is protected by a passphrase; deposit a "
                "key that opens without one"
            ) from exc
        except (ValueError, binascii.Error, UnsupportedAlgorithm):
            continue
    raise KindRefused("the value is not an SSH private key")


_GPG_TIMEOUT_SECONDS = 10


def _gpg_private_key(value: str) -> None:
    """``gpg --list-packets`` parses the value (armor CRC and packet bodies)
    and its first packet is a secret key. The value goes on stdin with a
    fresh empty home directory: nothing is written or imported."""
    with tempfile.TemporaryDirectory(prefix="vault-gpg-") as home:
        try:
            result = subprocess.run(
                ["gpg", "--batch", "--no-tty", "--homedir", home, "--list-packets"],
                input=value.encode("utf-8"), capture_output=True,
                timeout=_GPG_TIMEOUT_SECONDS, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise KindRefused(
                f"could not check the GPG key ({type(exc).__name__})"
            ) from None
    packets = [line for line in result.stdout.decode("utf-8", "replace").splitlines()
               if line.startswith(":")]
    if result.returncode != 0 or not packets:
        raise KindRefused("the value is not a valid GPG private key")
    if packets[0] != ":secret key packet:":
        raise KindRefused("the GPG key block does not start with a secret key")


def github_user_login(token: str) -> str:
    """The login GitHub reports for ``token`` (one ``GET /user``), or
    :class:`KindRefused` when the call does not succeed."""
    request = urllib.request.Request(GITHUB_USER_URL, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "autonomy-dashboard",
    })
    try:
        with urllib.request.urlopen(request, timeout=_GITHUB_TIMEOUT_SECONDS) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise KindRefused(
            f"GitHub refused the token (GET /user returned {exc.code})"
        ) from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise KindRefused(
            f"could not check the token with GitHub ({type(exc).__name__})"
        ) from None
    login = body.get("login") if isinstance(body, dict) else None
    if not isinstance(login, str) or not login:
        raise KindRefused("GitHub returned no account for the token")
    return login


def _github_token(value: str) -> None:
    """One ``GET /user`` with the token must succeed."""
    github_user_login(value.strip())


def _any_value(value: str) -> None:
    """``file`` and ``password``: any non-empty value (the deposit route
    already refuses an empty one and bounds the size)."""


VALIDATORS = {
    "ssh-private-key": _ssh_private_key,
    "gpg-private-key": _gpg_private_key,
    "github-token": _github_token,
    "file": _any_value,
    "password": _any_value,
}


def validate(kind: str, value: str) -> None:
    """Run ``kind``'s validator on a deposited ``value``."""
    validator = VALIDATORS.get(kind)
    if validator is None:
        raise KindRefused(f"no validator for secret kind {kind!r}")
    validator(value)


__all__ = [
    "GITHUB_USER_URL",
    "KindRefused",
    "VALIDATORS",
    "github_user_login",
    "validate",
]
