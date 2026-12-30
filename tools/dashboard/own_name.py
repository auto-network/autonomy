"""The person's own name on the network: ``maya12.serve.auto.network``, or
``maya12.home.uni.lat``, under one of the endings the network gives names under.

The registry decides (tools/network/registry/names.py); this asks it over the
person's own connection and says what came back. That connection runs only
while something is published, so before the first publish it is brought up for
the question, as for a first share link (ServingSupervisor.start).

``not_asked``: the person hasn't said yes to the network, so nothing went out.
What needs no question is said all the same: the endings there are, a name
made from the person's own, and what is wrong with a name by itself.
``unknown``: they said yes, but there is no connection, or the network's server
knows no names. Nobody gets another kind of address instead
(remote_access.publish, ``name_needed``).
"""

from __future__ import annotations

import logging
import re
import secrets
import time
import unicodedata
from typing import Callable

from tools.network.registry import names
from tools.network.registry.domains import NAME_DOMAINS

logger = logging.getLogger(__name__)

#: The endings a name can have, as the choice offers them. One is here only
#: when the network's server really gives names out under it.
#: Once a name can stand under an ending, the ending stays.
DOMAINS = NAME_DOMAINS
#: The endings this release offers before somebody has joined, the first one
#: chosen: those that work for everybody. Another one is one line more, once its
#: entries at the domain exist and an address under it has opened.
BEFORE_ASKING = (
    "serve.auto.network",
)

SCOPE = "personal"
#: How long the first question waits for the connection, and one while typing.
#: A connection's first start took eight seconds on a slow computer, and who
#: isn't answered in time is never offered a name.
FIRST_WAIT_S, TYPING_WAIT_S = 25.0, 4.0
POLL_S = 0.4

#: The registry's word for a refusal -> (state, reason) for the page.
_SAID = {
    "too_short": ("refused", "short"), "invalid": ("refused", "letters"),
    "lookalike": ("refused", "looks_alike"), "reserved": ("refused", "reserved"),
    "have_one": ("refused", "have_one"), "taken": ("taken", None),
}
#: ... and for the publish call.
_ERROR = {"taken": "name_taken", "have_one": "name_have_one"}


class NameUnknown(Exception):
    """The network can't be asked, or doesn't know names."""


def _registered() -> bool:
    """The person said yes to registering, didn't take it back, and it's done."""
    from tools.dashboard import registration_choice

    now = registration_choice.state()
    return bool(now.get("registry") and now.get("bound"))


def _ask(op: str, name: str, *, wait_s: float, control: Callable | None = None,
         sleep: Callable[[float], None] = time.sleep, **args) -> dict:
    """One question to the registry. Blocking: off the event loop."""
    from tools.dashboard import link_serving_supervisor as supervisor

    if not _registered():
        # Nothing goes out to the network before the person's yes to it: no
        # connection, no look at an address.
        raise NameUnknown("not registered")
    control = control or supervisor.control
    started, deadline = False, time.monotonic() + wait_s
    while True:
        try:
            reply = control(SCOPE, op, {"name": name, **args})
            if (reply or {}).get("error") == "too-fast" and time.monotonic() < deadline:
                sleep(1.0)      # one question a second (names.ASKS_PER_SECOND)
                continue
            break
        except Exception as exc:  # no connector, no tunnel yet, a socket fault
            if not started:
                started = True
                state = supervisor.get_supervisor().start(SCOPE)
                if not state.get("running"):
                    raise NameUnknown(str(state.get("reason"))) from exc
            if time.monotonic() >= deadline:
                raise NameUnknown(str(exc)) from exc
            sleep(POLL_S)
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise NameUnknown(str((reply or {}).get("error")))
    return reply


def _try(op: str, name: str, wait_s: float, **args) -> dict | None:
    try:
        return _ask(op, name, wait_s=wait_s, **args)
    except NameUnknown as exc:
        logger.info("own name: can't be asked (%s)", exc)
    except Exception:
        logger.warning("own name: the question failed", exc_info=True)
    return None


def suggested(display_name: object) -> str:
    """A person's name made fit for an address: "Maya Chen" ->
    ``maya-chen``, "" when nothing usable is left. Never lengthened: what
    is too short is theirs to change, and the check says so."""
    if not isinstance(display_name, str):
        return ""
    text = unicodedata.normalize("NFKD", display_name.replace("\u00df", "ss"))
    text = text.encode("ascii", "ignore").decode("ascii").lower().replace("'", "")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:names.MAX_LENGTH].strip("-")


def state(display_name: object = None) -> dict:
    """The choice as the page shows it on its first look, and which name is
    already this person's."""
    answer = {"domain": BEFORE_ASKING[0], "domains": list(BEFORE_ASKING), "state": "not_asked",
              "suggested": suggested(display_name), "mine": None}
    if not _registered():
        return answer
    # An empty name is nobody's: the answer only says that names exist.
    reply = _try("serve.name.check", "", FIRST_WAIT_S)
    if reply is None:
        return {**answer, "state": "unknown"}
    # An older server gives names under the first ending only and says none.
    given = [domain for domain in DOMAINS if domain in (reply.get("endings") or DOMAINS[:1])]
    mine, under = reply.get("mine"), reply.get("mine_under") or DOMAINS[0]
    if mine is None and (known := recorded()):
        mine, _, under = known.partition(".")       # theirs under another ending than the one asked for
    if mine is not None and under in given:
        given = [under, *(domain for domain in given if domain != under)]
    return {**answer, "state": "ready", "domains": given, "domain": given[0], "mine": mine}


def check(name: str, domain: str | None = None) -> dict:
    """What the page says of *name* under *domain* (one of DOMAINS, the first
    when it isn't named)."""
    name, domain = name.strip().lower(), _one_of_ours(domain)
    answer = {"name": name, "domain": domain, "address": f"{name}.{domain}",
              "state": "unknown", "reason": None, "mine": None}
    if not _registered():
        # The registry's own rule about the name itself (registry/names.py).
        wrong = names.own_rule(name, domain)
        answer["state"], answer["reason"] = ("not_asked", None) if wrong is None \
            else _SAID.get(wrong, ("refused", None))
        return answer
    reply = _try_with_ticket("serve.name.check", name, domain, TYPING_WAIT_S)
    if reply is None:
        return answer
    answer["mine"] = reply.get("mine")
    if reply.get("free"):
        theirs = (answer["mine"], reply.get("mine_under") or DOMAINS[0]) == (name, domain)
        answer["state"] = "yours" if theirs else "free"
    else:
        answer["state"], answer["reason"] = _SAID.get(reply.get("why"), ("refused", None))
    return answer


def _one_of_ours(domain: object) -> str:
    from tools.dashboard.service_publication import ServicePublicationError

    if domain is None:
        known = recorded()
        return known.partition(".")[2] if known else DOMAINS[0]
    if domain not in DOMAINS:
        raise ServicePublicationError("domain_unknown", 400)
    return domain


def claim(name: str, domain: str | None = None) -> str:
    """Make *name* this person's and record it here; its domain. Asking again
    for one's own name is no second claim."""
    from tools.dashboard import service_publication
    from tools.dashboard.service_publication import ServicePublicationError

    domain = _one_of_ours(domain)
    if not isinstance(name, str):
        raise ServicePublicationError("name_refused", 409)
    name = name.strip().lower()
    reply = _try_with_ticket("serve.name.claim", name, domain, FIRST_WAIT_S)
    if reply is None:
        raise ServicePublicationError("name_unavailable", 409)
    if not reply.get("free"):
        raise ServicePublicationError(_ERROR.get(reply.get("why"), "name_refused"), 409)
    try:
        service_publication.claim_zone(SCOPE, reply["zone"], "registry")
    except ServicePublicationError as exc:
        # The name is theirs at the registry; the next try records it.
        raise ServicePublicationError("name_unavailable", 409, exc.detail) from exc
    return reply["zone"]


def recorded() -> str | None:
    """The domain of the name this person has, as recorded here. Of two, one
    under each of the network's domains, the one this computer's address uses."""
    from tools.dashboard import remote_access, service_publication

    zones = [row["zone"] for row in service_publication.list_zones(SCOPE)
             if row["binding_kind"] == "registry" and row["state"] == "active"]
    if len(zones) > 1:
        host = remote_access._host_of(str((remote_access.current() or {}).get("origin") or ""))
        return next((zone for zone in zones if host.endswith("." + zone)), zones[0])
    return zones[0] if zones else None


# -- a set-up that was never finished ----------------------------------------
#
# Its name can be given back in its first week, over the connection that still
# speaks for it, while nothing but this dashboard stands under it. It is then
# kept 90 days for this computer (the ticket) and free for others afterwards.


def _tickets() -> dict:
    """{name: ticket} of the names this computer gave back."""
    from tools.graph import settings_ops
    from tools.graph.schemas import own_name_ticket as schema

    try:
        return {row.key: row.payload["ticket"] for row in settings_ops.read_owned_set(
            schema.OWN_NAME_TICKET_SET_ID, org="machine").members}
    except Exception:
        logger.warning("own name: the tickets can't be read", exc_info=True)
        return {}


def _under(domain: str) -> dict:
    """Said only for another ending than the first: an older server knows none."""
    return {} if domain == DOMAINS[0] else {"under": domain}


def _ticket_key(name: str, domain: str) -> str:
    return name if domain == DOMAINS[0] else f"{name}.{domain}"


def _try_with_ticket(op: str, name: str, domain: str, wait_s: float) -> dict | None:
    """A question about *name* under *domain*, with the ticket if this computer
    gave it back. A registry that knows no tickets is asked once more without."""
    ticket = _tickets().get(_ticket_key(name, domain)) if name else None
    if ticket is not None:
        reply = _try(op, name, wait_s, ticket=ticket, **_under(domain))
        if reply is not None:
            return reply
    return _try(op, name, wait_s, **_under(domain))


def _keep_ticket(name: str, ticket: str) -> None:
    from tools.graph import settings_ops
    from tools.graph.schemas import own_name_ticket as schema

    settings_ops.upsert_by_key(
        schema.OWN_NAME_TICKET_SET_ID, schema.OWN_NAME_TICKET_REVISION, name,
        {"ticket": ticket, "given_back_at": time.time()}, org="machine")


def give_back(*, only_ask: bool = False) -> str:
    """Call before an unfinished set-up starts again, while its person is still
    here; never for a finished one. ``"free"``: this computer can choose the
    name again. ``"stays"``: it is taken for good (older than a week, in use,
    or the network can't be asked). ``"none"``: there is no name. *only_ask*
    changes nothing. Never raises: starting again doesn't wait for this."""
    try:
        zone = recorded()
        if zone is None:
            return "none"
        name, _, domain = zone.partition(".")
        key = _ticket_key(name, domain)
        ticket = _tickets().get(key)
        args = _under(domain)
        if not only_ask:
            # Kept here first: a ticket nobody holds would lock the name. And
            # one that is here is never replaced: after a try that broke off
            # it may be the only one that fits.
            if ticket is None:
                ticket = secrets.token_hex(32)
                _keep_ticket(key, ticket)
            args["ticket"] = ticket
        reply = _try("serve.name.give-back", name, FIRST_WAIT_S, **args) or {}
        if only_ask and (reply.get("can") is True
                         or reply.get("why") == "given_back" and ticket is not None):
            return "free"
        if reply.get("given_back") is True:
            return "free"
        logger.info("own name: stays taken (%s)", reply.get("why"))
    except Exception:
        logger.warning("own name: could not be given back", exc_info=True)
    return "stays"
