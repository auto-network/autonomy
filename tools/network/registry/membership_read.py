"""Read an organization's membership state from the registry as a member.

The registry answers ``POST /v1/orgs/{org}/membership/query`` only for a
request signed by the org root, a key delegated from it, or a member
persona's delegate carrying a membership proof under any checkpoint it has
adopted (auto-qy39h; the anonymous ``GET .../membership`` is retired, and
every refusal is the unknown-org 404). Callers: the dashboard's sign-on and
adopt paths, its serving connector, and a host service. Standard library
only, so a host service can load it.

A registry deployed before that route answers the signed POST with its
framework's bare "Not Found" (or 405); only then is the old anonymous GET
tried, so callers deploy ahead of the registry.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Optional


class MembershipReadError(Exception):
    """The registry refused or could not answer; *status* is its HTTP
    status (0 when it could not be reached) and *detail* its own words."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


def _detail(error: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(error.read().decode("utf-8"))
        return str(body.get("detail", body)) if isinstance(body, dict) else str(body)
    except Exception:
        return error.reason if isinstance(error.reason, str) else str(error)


def route_missing(status: int, detail: str) -> bool:
    """The registry predates the signed route: its framework's own answer."""
    return status == 405 or (status == 404 and detail == "Not Found")


def _get(url: str, timeout: float) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise MembershipReadError(error.code, _detail(error)) from None
    except (urllib.error.URLError, OSError) as error:
        raise MembershipReadError(0, f"registry unreachable: {error}") from None


def read_membership_state(registry_url: str, org_uuid: str, key=None, cert=None, *,
                          proof: Optional[dict] = None, envelope: Optional[dict] = None,
                          timeout: float = 10.0, ts: Optional[int] = None) -> dict:
    """The registry's adopted membership tuple for *org_uuid*, read with an
    envelope signed by *key* (with *cert* when *key* is delegated, and the
    membership *proof* rider when the chain anchors at a member persona), or
    with *envelope*, one already signed over ``POST .../membership/query``
    (a browser holding the org root). With neither, the read is the
    anonymous GET, which only a registry from before auto-qy39h answers.
    Raises :class:`MembershipReadError` with the registry's status and
    words."""
    from tools.network.registry.signing import sign_request

    base = registry_url.rstrip("/")
    anonymous = f"{base}/v1/orgs/{org_uuid}/membership"
    path = f"/v1/orgs/{org_uuid}/membership/query"
    if envelope is None:
        if key is None:
            return _get(anonymous, timeout)
        envelope = sign_request(key, "POST", path, {},
                                ts=int(time.time()) if ts is None else ts, cert=cert)
        if proof is not None:
            envelope["membership_proof"] = proof
    request = urllib.request.Request(
        base + path, data=json.dumps(envelope).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        status, detail = error.code, _detail(error)
        if not route_missing(status, detail):
            raise MembershipReadError(status, detail) from None
    except (urllib.error.URLError, OSError) as error:
        raise MembershipReadError(0, f"registry unreachable: {error}") from None
    # A registry from before auto-qy39h: its anonymous read still answers.
    return _get(anonymous, timeout)
