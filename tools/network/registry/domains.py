"""Allocation library for administrator-assigned organization serving domains.

Callers must hold registry-administrator authority. The ordinary org tunnel
can consume these records, never create them. No billing rules live here.
"""
from __future__ import annotations

import re
import uuid

#: The words names stand under: ``maya12.home.uni.lat``. A name directly under
#: a domain is given to nobody here. Each word is public for good once a name
#: stands under it: add, never remove.
WORDS = ("home", "serve", "host", "hub", "base", "run", "build", "make", "live", "share")
AUTO_DOMAIN, UNI_DOMAIN, TAPLINK_DOMAIN = "auto.network", "uni.lat", "taplink.net"
ROOT_DOMAINS = (AUTO_DOMAIN, UNI_DOMAIN, TAPLINK_DOMAIN)
#: The first ending there was: what is meant where none is named, and the only
#: one with addresses that carry the digits of a key.
BASE_DOMAIN = "serve." + AUTO_DOMAIN


def words_of(root: str) -> tuple[str, ...]:
    return tuple(f"{word}.{root}" for word in WORDS)


#: Everything a name can be given under, the first ending first.
NAME_DOMAINS = (BASE_DOMAIN, *(ending for root in ROOT_DOMAINS for ending in words_of(root)
                               if ending != BASE_DOMAIN))
#: What our name servers answer for, whether a name is given or not. uni.lat is
#: theirs as a whole; of the two others, which hold more, only the words are.
PLATFORM_ZONES = (*words_of(AUTO_DOMAIN), UNI_DOMAIN, *words_of(TAPLINK_DOMAIN))
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def validate_managed_domain(domain: str) -> str:
    """Return a normalized single-label platform domain."""
    if not isinstance(domain, str):
        raise ValueError("domain must be a string")
    domain = domain.strip().rstrip(".").lower()
    label, _, under = domain.partition(".")
    if under not in NAME_DOMAINS or not _LABEL.fullmatch(label):
        raise ValueError(
            "expected an allocatable <name>.<word>.<domain>, with one of the network's words and domains")
    return domain


def is_platform_name(domain: str) -> bool:
    """Whether *domain* lies in the network's own domains, given out or not:
    nobody brings such a one along as a domain of their own. taplink.net beside
    the words is not: an organization has its own domain there."""
    return any(domain == own or domain.endswith("." + own)
               for own in (AUTO_DOMAIN, *PLATFORM_ZONES))


def root_of(ending: str) -> str:
    """``uni.lat`` for ``home.uni.lat``."""
    return ending.partition(".")[2]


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
