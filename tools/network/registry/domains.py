"""Allocation library for administrator-assigned organization serving domains.

Callers must hold registry-administrator authority. The ordinary org tunnel
can consume these records, never create them. No billing rules live here.
"""
from __future__ import annotations

import re
import uuid

BASE_DOMAIN = "serve.auto.network"
#: The second domain: a free name stands under one of our words,
#: ``maya12.home.uni.lat``. A name directly under it is given to nobody here.
UNI_DOMAIN = "uni.lat"
#: Each is public for good once a name stands under it: add, never remove.
UNI_WORDS = ("serve", "auto", "home", "nest", "base", "cabin", "garden", "harbor", "orbit", "meadow")
#: Everything a name can be given under.
NAME_DOMAINS = (BASE_DOMAIN, *(f"{word}.{UNI_DOMAIN}" for word in UNI_WORDS))
#: What our name servers answer for, whether a name is given or not.
PLATFORM_ZONES = (BASE_DOMAIN, UNI_DOMAIN)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def validate_managed_domain(domain: str) -> str:
    """Return a normalized single-label platform domain."""
    if not isinstance(domain, str):
        raise ValueError("domain must be a string")
    domain = domain.strip().rstrip(".").lower()
    label, _, under = domain.partition(".")
    if under not in NAME_DOMAINS or not _LABEL.fullmatch(label):
        raise ValueError(
            "expected an allocatable <name>.serve.auto.network or <name>.<word>.uni.lat domain")
    return domain


def is_platform_name(domain: str) -> bool:
    """Whether *domain* lies in the network's own domains, given out or not:
    nobody brings such a one along as a domain of their own."""
    return any(domain == own or domain.endswith("." + own) for own in ("auto.network", UNI_DOMAIN))


def is_managed_domain(domain: str) -> bool:
    try:
        return validate_managed_domain(domain) == domain
    except ValueError:
        return False


def member_label_owner(store, domain: str) -> "str | None":
    """Addresses with the digits of a key stand under the first domain only."""
    label, _, under = domain.partition(".")
    return store.get_serving_label_owner(label) if under == BASE_DOMAIN else None


def show_domain(store, domain: str) -> dict:
    domain = validate_managed_domain(domain)
    row = store.get_serve_zone(domain)
    member_owner = member_label_owner(store, domain)
    return {"domain": domain, "available": row is None and member_owner is None,
            "reservation": row, "member_owner": member_owner}


def reserve_domain(store, domain: str, org: str, *, now: int) -> dict:
    domain = validate_managed_domain(domain)
    if not isinstance(org, str) or str(uuid.UUID(org)) != org:
        raise ValueError("org must be a canonical registry organization UUID")
    return store.reserve_managed_zone(domain, org=org, now=now)
