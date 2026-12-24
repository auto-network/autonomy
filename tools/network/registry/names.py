"""A name of one's own, chosen by the person: ``maya12.serve.auto.network``, or
under one of the words of the second domain, ``maya12.home.uni.lat``.

A signed-in person claims one free name for themselves over their own
connection; the first one has it. A claimed name is an allocated domain like
the administrator's (domains.py): same row, same routing, same certificate
path. Addresses that carry the digits of their owner's key are another kind
and stay as they are.

The rules (operator, 4 December 2026): at least six characters, nothing that
reads like a name already given out under the same ending, one name for each
person under each of the two domains. No list of forbidden words, except the
ones people would take for the platform itself; under the second domain also the
ones of reserved_names.txt, which claim to be an office, a bank or a sign-in.

A name is never given to somebody else, with one exception: a set-up begun and
never finished, whose key is lost. In the name's first week its owner's own
connection may give it back, while nothing else hangs on it. It is then kept
for KEPT_S for whoever holds the ticket made at that moment, which is the same
computer starting again; and only then free for anybody. By that time every
certificate the first set-up got for it has run out.

Pure functions, no I/O. :func:`skeleton` is also what the dashboard compares
with (tools/dashboard/label_lookalike.py).
"""

from __future__ import annotations

import hashlib
import functools
import re
import uuid
from pathlib import Path
from typing import Iterable, Optional

from .domains import BASE_DOMAIN, NAME_DOMAINS, UNI_DOMAIN

MIN_LENGTH, MAX_LENGTH = 6, 40
_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")
#: How an address with the digits of its owner's key ends (relay.py).
_KEY_DIGITS = re.compile(r"-[0-9a-f]{20}\Z")

#: Names nobody may read as: the platform and its infrastructure words.
PLATFORM_NAMES = frozenset({
    "autonomy", "autonomynetwork", "auto", "network", "dashboard", "relay",
    "registry", "serve", "www", "api", "admin", "login", "auth", "support",
})
#: Inside a longer name these read as the platform's own ("autonomy-help").
BRANDS = ("autonomy", "autonetwork")

_SINGLE = str.maketrans({
    "0": "o", "1": "l", "i": "l", "5": "s", "2": "z", "8": "b", "6": "b",
    "9": "g", "3": "e", "4": "a", "7": "t",
})
# Letter pairs that fuse at a glance. "cl"/"d" and "nn"/"m" are left out on
# purpose: they turn ordinary words (clock, anna) into other ordinary words.
_PAIRS = (("rn", "m"), ("vv", "w"))

#: How long after its claim a name can be given back, and how long it is then
#: kept for the ticket: a certificate made in that week lasts 90 days.
GIVE_BACK_S = 7 * 24 * 3600
KEPT_S = 90 * 24 * 3600
GIVEN_BACK = "given-back"

#: How often one connection may ask: a person who types, not a list read out.
ASKS_BURST, ASKS_PER_SECOND = 20, 1.0

# Why a name can't be had; the dashboard has the words.
SHORT, INVALID, RESERVED, TAKEN, LOOKALIKE, HAVE_ONE = (
    "too_short", "invalid", "reserved", "taken", "lookalike", "have_one")


def skeleton(label: str) -> str:
    """The shape a reader perceives: confusables folded, hyphens dropped."""
    folded = label.lower().replace("-", "").translate(_SINGLE)
    for pair, single in _PAIRS:
        folded = folded.replace(pair, single)
    return folded


def is_person(org_uuid: str) -> bool:
    """Somebody's own area: its number is made from their key, every other
    organization's is random (fleet_runtime.personal_org_uuid)."""
    try:
        return uuid.UUID(org_uuid).version == 5
    except ValueError:
        return False


@functools.lru_cache(maxsize=1)
def _reserved_shapes() -> frozenset[str]:
    lines = Path(__file__).with_name("reserved_names.txt").read_text().splitlines()
    return frozenset(skeleton(word) for line in lines
                     for word in line.partition("#")[0].split())


def domain_of(name: str, under: str = BASE_DOMAIN) -> str:
    return f"{name}.{under}"


def _family(under: str) -> str:
    """One name for each person counts for the domain, not for each word."""
    return UNI_DOMAIN if under.endswith("." + UNI_DOMAIN) else under


def own_rule(name: object, under: str = BASE_DOMAIN) -> Optional[str]:
    """What is wrong with the name itself, whoever asks for it."""
    if not isinstance(name, str) or len(name) > MAX_LENGTH or _NAME.fullmatch(name) is None \
            or name[2:4] == "--" or _KEY_DIGITS.search(name):
        return INVALID
    if len(name) < MIN_LENGTH:
        return SHORT
    shape = skeleton(name)
    if shape in {skeleton(word) for word in PLATFORM_NAMES} \
            or any(skeleton(brand) in shape for brand in BRANDS):
        return RESERVED
    if _family(under) == UNI_DOMAIN and shape in _reserved_shapes():
        return RESERVED
    return None


_TICKET = re.compile(r"[0-9a-f]{64}\Z")


def ticket_mark(ticket: object) -> Optional[str]:
    """What the registry keeps of a ticket, None for no ticket at all."""
    if not isinstance(ticket, str) or _TICKET.fullmatch(ticket) is None:
        return None
    return hashlib.sha256(bytes.fromhex(ticket)).hexdigest()


def refusal(name: str, org: str, given: Iterable[tuple[str, str, str]],
            under: str = BASE_DOMAIN) -> Optional[str]:
    """Why *org* can't have *name* under *under*, None when it can or has it
    already. *given*: (domain, its owner, its state) for every name ever given
    out: a name is never given twice, also when its owner gave it up. Its owner
    gets it back then ("revoked", what serve.zone.release writes), but not out
    of any other state: somebody else put it there."""
    wrong = own_rule(name, under)
    given = [(*domain.partition(".")[::2], owner, state) for domain, owner, state in given]
    for other, ending, owner, state in given:
        if (other, ending, owner) == (name, under, org):
            return None if state in ("active", "revoked") else TAKEN
    if wrong is not None:
        return wrong
    if any(owner == org and _family(ending) == _family(under)
           for _name, ending, owner, _state in given):
        return HAVE_ONE
    shape = skeleton(name)
    for other, ending, _owner, _state in given:
        if ending != under:
            continue            # maya12 under another word is somebody else's
        if other == name:
            return TAKEN
        if skeleton(other) == shape:
            return LOOKALIKE
    return None


def held(org: str, given: Iterable[tuple[str, str, str]], under: str) -> Optional[str]:
    """The domain *org* has already where only one is given, or None."""
    return next((domain for domain, owner, state in given
                 if owner == org and state != GIVEN_BACK
                 and _family(domain.partition(".")[2]) == _family(under)), None)
