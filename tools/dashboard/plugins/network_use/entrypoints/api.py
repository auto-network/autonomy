"""HTTP surface of the ``network_use`` plugin: is anybody using the network.

``GET /api/network-use`` asks, from this computer and for its operator only:

* the network's registry for its hourly totals, signed with the key this
  computer announces itself with. The registry answers only the organization
  its administrator named, everybody else gets a plain 404;
* the parts a stranger needs, whether they answer;
* the public record of certificates, which new addresses got one.

What isn't known is ``None`` or a ``state``, never a zero.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth
from tools.dashboard.plugins.network_use import numbers

logger = logging.getLogger(__name__)

TIMEOUT_S = 8.0
KEEP_S = 60.0
#: The public record allows a few questions an hour without an account.
CERTIFICATES_KEEP_S = 30 * 60.0
CERTIFICATE_PAGES = 5
CERTIFICATE_RECORD = "https://api.certspotter.com/v1/issuances"

_kept: tuple[float, dict] | None = None
_certificates: dict = {"asked": None, "issued": [], "after": None, "complete": False}
_lock: asyncio.Lock | None = None


def _domain() -> str:
    """The registered domain people's addresses stand under."""
    from tools.graph.schemas.serve_zone import SERVE_BASE_DOMAIN

    return ".".join(SERVE_BASE_DOMAIN.split(".")[-2:])


def _signer() -> tuple | None:
    from tools.dashboard import fleet_enrollment_routes

    return fleet_enrollment_routes.reachability_signer()


def _totals(signer: tuple | None) -> tuple[str, dict | None]:
    from tools.network import fleet_reachability

    if signer is None:
        return "signed_out", None
    url, org_uuid, key, cert = signer
    try:
        answer = fleet_reachability.network_totals(
            url, org_uuid, key, cert, hours=numbers.hours_to_ask(int(time.time())),
            timeout=TIMEOUT_S)
    except Exception as exc:
        status = fleet_reachability.http_failure(exc).get("http_status")
        logger.info("network use: no totals (%s)", status or type(exc).__name__)
        if status == 404:
            return "not_operator", None
        return ("refused" if status in fleet_reachability.REFUSED_STATUSES
                else "unreachable"), None
    if "joined" not in answer:
        return "older", None                # it doesn't count people yet
    return "ok", answer


def _answers(url: str) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": "autonomy-network-use/1"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            return reply.status < 400
    except (OSError, ValueError):
        return False


def _name_server_answers(server: str) -> bool:
    import dns.resolver
    import socket

    from tools.graph.schemas.serve_zone import SERVE_BASE_DOMAIN

    try:
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = [socket.getaddrinfo(server, 53, type=socket.SOCK_DGRAM)[0][4][0]]
        resolver.timeout = resolver.lifetime = 4.0
        resolver.resolve(SERVE_BASE_DOMAIN, "SOA", search=False)
        return True
    except dns.resolver.NoAnswer:
        return True
    except Exception:
        return False


def _asked(one: tuple) -> bool | None:
    """Whether a part answers; None when it couldn't be asked from here, which
    says nothing about the part."""
    name, ask, what = one
    try:
        return ask(what)
    except Exception:
        logger.exception("network use: %s couldn't be asked", name)
        return None


def _parts(registry_url: str | None) -> list[dict]:
    from tools.dashboard.acme_dns01 import AUTHORITATIVE_NAMESERVERS
    from tools.graph.schemas.network_identity import NETWORK_PUBLIC_LINK_BASE_URL

    asked = [
        ("The website", _answers, f"https://{_domain()}/"),
        *([("The registry", _answers, f"{registry_url.rstrip('/')}/healthz")]
          if registry_url else []),
        ("The relay", _answers, f"{NETWORK_PUBLIC_LINK_BASE_URL}/healthz"),
        *(("A name server", _name_server_answers, server) for server in AUTHORITATIVE_NAMESERVERS),
    ]
    with ThreadPoolExecutor(len(asked)) as pool:
        seen = list(pool.map(_asked, asked))
    return [{"name": name, "answers": ok} for (name, _ask, _what), ok in zip(asked, seen)]


def _record_page(after: str | None) -> list[dict]:
    query = [("domain", _domain()), ("include_subdomains", "true"),
             ("expand", "dns_names"), ("expand", "issuer")]
    if after:
        query.append(("after", after))
    request = urllib.request.Request(f"{CERTIFICATE_RECORD}?{urllib.parse.urlencode(query)}",
                                     headers={"User-Agent": "autonomy-network-use/1"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
        return json.loads(reply.read())


def _issued() -> tuple[list[dict], bool]:
    """Every certificate on record so far; later questions ask only for newer
    ones. False when the record didn't tell all."""
    kept = _certificates
    if kept["asked"] is not None and time.monotonic() - kept["asked"] < CERTIFICATES_KEEP_S:
        return kept["issued"], kept["complete"]
    kept["asked"], kept["complete"] = time.monotonic(), False
    try:
        for _ in range(CERTIFICATE_PAGES):
            page = _record_page(kept["after"])
            if not page:
                kept["complete"] = True
                break
            for one in page:
                if (one.get("issuer") or {}).get("friendly_name") == "Let's Encrypt":
                    kept["issued"].append({
                        "names": one["dns_names"],
                        "at": int(datetime.fromisoformat(
                            one["not_before"].replace("Z", "+00:00")).timestamp())})
                kept["after"] = one["id"]
    except (OSError, ValueError, KeyError) as exc:
        logger.info("network use: the certificate record didn't answer (%s)", type(exc).__name__)
    return kept["issued"], kept["complete"]


def _look() -> dict:
    signer = _signer()
    with ThreadPoolExecutor(3) as pool:
        totals, issued = pool.submit(_totals, signer), pool.submit(_issued)
        parts = pool.submit(_parts, signer[0] if signer else None)
        state, answer = totals.result()
        certificates, complete = issued.result()
        result = {"state": state, "parts": parts.result(),
                  "use": numbers.summary(answer) if answer else None}
    result["certificates"] = numbers.certificates(
        certificates, int(time.time()), complete=complete,
        addresses_new=(answer or {}).get("addresses_new_7_days")) \
        if complete or certificates else None
    return result


async def get_network_use(request: Request) -> JSONResponse:
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    global _kept, _lock
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if _kept is None or time.monotonic() - _kept[0] >= KEEP_S:
            _kept = (time.monotonic(), await asyncio.to_thread(_look))
        return JSONResponse(_kept[1])


routes = [Route("/api/network-use", get_network_use, methods=["GET"])]
