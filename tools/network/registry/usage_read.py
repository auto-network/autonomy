"""Ask a relay how much an organization sent through it, as one of its members.

``POST /v1/orgs/{org}/usage/query``, signed like the membership read
(membership_read.py) and with the same proof. Every relay that runs this code
answers alike; one that doesn't know the question is no error, the dashboard
then shows only which relay is in use. Standard library only.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Optional

from .membership_read import MembershipReadError, _detail, route_missing


def read_usage(registry_url: str, org_uuid: str, key, cert=None, *,
               proof: Optional[dict] = None, days: int = 31,
               timeout: float = 10.0, ts: Optional[int] = None) -> Optional[dict]:
    """The relay's answer, or None when it doesn't know the question. Raises
    :class:`MembershipReadError` when it refuses or can't be reached."""
    from tools.network.registry.signing import sign_request

    path = f"/v1/orgs/{org_uuid}/usage/query"
    envelope = sign_request(key, "POST", path, {"days": days},
                            ts=int(time.time()) if ts is None else ts, cert=cert)
    if proof is not None:
        envelope["membership_proof"] = proof
    request = urllib.request.Request(
        registry_url.rstrip("/") + path, data=json.dumps(envelope).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        status, detail = error.code, _detail(error)
        if route_missing(status, detail):
            return None
        raise MembershipReadError(status, detail) from None
    except (urllib.error.URLError, OSError) as error:
        raise MembershipReadError(0, f"relay unreachable: {error}") from None
