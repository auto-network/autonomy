"""A domain of the person's own for this dashboard: ``studio.maya.home.example.com``.

``maya.home.example.com`` is handed to the network's name servers with two NS
records at the person's own DNS provider. The records carry the person's number
at the registry, so the same two records prove whose domain it is. The computer
is the one piece in front of it, as with a name of the network's (own_name.py).

The registry asks the DNS itself and is the only one to say that the records are
there. Nothing is asked before the person's yes to the network.
"""

from __future__ import annotations

from tools.dashboard.own_name import SCOPE

#: As the registry reads them (relay.zone_token_names).
BINDING = "ns-token"
SERVERS = ("ns1.auto.network", "ns2.auto.network")


def _person() -> str:
    """The person's number at the registry, or a refusal."""
    from tools.dashboard.service_publication import ServicePublicationError
    from tools.network import fleet_runtime, fleet_tunnel_server

    root_pub = fleet_tunnel_server._personal_root_pub()
    if not root_pub:
        raise ServicePublicationError("persona_not_configured", 409)
    return fleet_runtime.personal_org_uuid(root_pub)


def _own(domain: object) -> str:
    """*domain* as the registry writes it; ValueError for anything that isn't a
    domain, and for the network's own."""
    from tools.dashboard import service_publication
    from tools.network.registry.domains import is_platform_name

    zone = service_publication.validate_zone(domain)
    if is_platform_name(zone):
        raise ValueError("a domain of the network's own")
    return zone


def _have(zone: str) -> bool:
    """Whether it was the person's when the registry last could tell."""
    from tools.dashboard import service_publication

    row = service_publication.active_zone(SCOPE, zone)
    return bool(row) and row["binding_kind"] == BINDING


def records(domain: object) -> list[dict]:
    """The two records for *domain*; ValueError when it can't be one."""
    zone = _own(domain)
    person = _person()
    return [{"type": "NS", "name": zone, "value": f"{person}.{server}"} for server in SERVERS]


def look(domain: object) -> dict:
    """Whether the records are there, asked at the registry; found, the domain
    is the person's from then on. ``{domain, records, state: found|waiting|
    owned_elsewhere|unknown|not_asked}``."""
    from tools.dashboard import own_name, service_publication

    rows = records(domain)
    answer = {"domain": rows[0]["name"], "records": rows}
    if not own_name._registered():
        return {**answer, "state": "not_asked"}
    try:
        of(answer["domain"])
    except service_publication.ServicePublicationError as exc:
        return {**answer, "state": {"zone_unverified": "waiting", "zone_unknown": "waiting",
                                    "zone_owned_elsewhere": "owned_elsewhere"}.get(exc.code, "unknown")}
    return {**answer, "state": "found"}


def of(domain: object) -> str:
    """*domain* once the registry says that it is the person's, or a refusal.
    One they have stays theirs while the registry can't tell."""
    from tools.dashboard import service_publication

    zone = _own(domain)
    try:
        service_publication.claim_zone(SCOPE, zone, BINDING)
    except service_publication.ServicePublicationError as exc:
        if exc.code in {"zone_unverified", "zone_owned_elsewhere"} or not _have(zone):
            raise
    return zone


def in_use() -> str | None:
    """The own domain this computer's address stands under, also one that rests
    while another way in is chosen, or None."""
    from tools.dashboard import remote_access, service_publication

    row = remote_access.current() or {}
    had = row if row.get("mode") == "autonomy" else row.get("paused_relay") or {}
    host = remote_access._host_of(str(had.get("origin") or ""))
    return next((zone["zone"] for zone in service_publication.list_zones(SCOPE)
                 if zone["binding_kind"] == BINDING and zone["state"] == "active"
                 and host.endswith("." + zone["zone"])), None)
