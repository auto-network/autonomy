"""Deposit validators for the kinds of the well-known secret registry.

A definition's ``kind`` (``autonomy.vault.definition``) selects one of these;
the Central deposit route runs it on the typed value before anything is
sealed, so a malformed value is refused while it can still be inspected
(graph://52d41773-fb9 §9; bead auto-9ynrc.1).

Each validator returns ``None`` or raises :class:`KindRefused`, whose message
names what was expected and never echoes the value.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

GITHUB_USER_URL = "https://api.github.com/user"
_GITHUB_TIMEOUT_SECONDS = 10


class KindRefused(ValueError):
    """The deposited value is not a valid secret of the definition's kind."""


def _ssh_private_key(value: str, **_context) -> None:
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


_PGP_BEGIN = "-----BEGIN PGP PRIVATE KEY BLOCK-----"
_PGP_END = "-----END PGP PRIVATE KEY BLOCK-----"
_PGP_SECRET_KEY_TAG = 5


def _gpg_private_key(value: str, **_context) -> None:
    """An ASCII-armored OpenPGP private key whose first packet is a Secret-Key
    packet (RFC 9580 §5.5.1.3)."""
    lines = [line.strip() for line in value.strip().splitlines()]
    if not lines or lines[0] != _PGP_BEGIN or _PGP_END not in lines:
        raise KindRefused("the value is not an ASCII-armored GPG private key block")
    body = lines[1:lines.index(_PGP_END)]
    # Armor headers ("Comment: ...") end at the first blank line.
    if "" in body:
        body = body[body.index("") + 1:]
    data_lines = [line for line in body if line and not line.startswith("=")]
    try:
        packets = base64.b64decode("".join(data_lines), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise KindRefused("the GPG private key block is not valid base64") from exc
    if not packets or not packets[0] & 0x80:
        raise KindRefused("the GPG private key block holds no OpenPGP packet")
    first = packets[0]
    tag = first & 0x3F if first & 0x40 else (first >> 2) & 0x0F
    if tag != _PGP_SECRET_KEY_TAG:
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


def mapped_github_owners(entry: str, *, org: str) -> list[str]:
    """The GitHub owners ``org``'s ``autonomy.github.credential`` maps to the
    vault entry ``entry`` (the existing owner → entry map, read in reverse)."""
    from tools.graph import settings_ops
    from tools.graph.schemas.github_credential import SET_ID

    members = settings_ops.read_set(
        SET_ID, org=org, peers=[], where_payload={"credential": entry},
    ).members
    return sorted(member.key for member in members)


def _github_token(value: str, *, entry: str, org: str | None, **_context) -> None:
    login = github_user_login(value.strip())
    owners = mapped_github_owners(entry, org=org) if org else []
    # An entry no map row names has no owner to compare against.
    if owners and login.casefold() not in {owner.casefold() for owner in owners}:
        raise KindRefused(
            f"the token belongs to GitHub account {login!r}, but {entry!r} is "
            f"the credential for {', '.join(owners)}"
        )


def _any_value(value: str, **_context) -> None:
    """``file`` and ``password``: any non-empty value (the deposit route
    already refuses an empty one and bounds the size)."""


VALIDATORS = {
    "ssh-private-key": _ssh_private_key,
    "gpg-private-key": _gpg_private_key,
    "github-token": _github_token,
    "file": _any_value,
    "password": _any_value,
}


def validate(kind: str, value: str, *, entry: str, org: str | None) -> None:
    """Run ``kind``'s validator on ``value`` deposited at vault entry ``entry``."""
    validator = VALIDATORS.get(kind)
    if validator is None:
        raise KindRefused(f"no validator for secret kind {kind!r}")
    validator(value, entry=entry, org=org)


__all__ = [
    "GITHUB_USER_URL",
    "KindRefused",
    "VALIDATORS",
    "github_user_login",
    "mapped_github_owners",
    "validate",
]
