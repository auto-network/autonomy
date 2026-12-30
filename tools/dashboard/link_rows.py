"""The rows of an organization's share links, as this computer reads them.

Every member's computer holds the link rows of the whole organization. What a
link opens, and with which key, is decided on its member's own computers by
that member's rows: where they hold a row for a link, another member's row for
the same link takes no part. Every reader of link grants goes through here.
"""
from __future__ import annotations

from tools.graph import settings_ops
from tools.graph.db import GraphDBMissing
from tools.graph.schemas.network_identity import NETWORK_LINK_GRANT_REVISION, NETWORK_LINK_GRANT_SET_ID


def own_persona(org: str | None) -> str | None:
    """This computer's member in *org*, or None where rows carry no member."""
    from tools.dashboard import service_publication

    try:
        return service_publication._own_persona(org)
    except GraphDBMissing:
        return None     # no store on this computer, so no rows either


def is_mine(row, own: str | None) -> bool:
    """Whether *row* is this member's. An unsigned one is, as everywhere."""
    return getattr(row, "terminal_persona", None) in (None, own)


def mine_first(own: str | None) -> dict:
    """The argument for ``settings_ops`` reads that puts *own*'s rows first."""
    return {} if own is None else {"mine": lambda persona: persona in (None, own)}


def _rows(org: str | None, own: str | None) -> list:
    """Every grant row *org* holds, this member's before all others."""
    members = settings_ops.read_owned_set(
        NETWORK_LINK_GRANT_SET_ID, org=org, target_revision=NETWORK_LINK_GRANT_REVISION,
        **mine_first(own)).members
    return sorted(members, key=lambda m: not is_mine(m, own))


def _names(row) -> set:
    payload = row.payload if isinstance(row.payload, dict) else {}
    return {row.key, payload.get("grant_id"), payload.get("token")} - {None}


def grants(org: str | None) -> list:
    """The grant rows of *org* for a list, this member's first, without other
    members' rows that name one of this member's links."""
    own = own_persona(org)
    rows = _rows(org, own)
    held = {name for row in rows if is_mine(row, own) for name in _names(row)}
    return [row for row in rows if is_mine(row, own) or not held & _names(row)]


def grant(org: str | None, token: str, grant_id: str | None = None):
    """The grant row of one link, or None.

    By the row key the registry handed over with the token; or, when the
    caller holds only the token, by the key or the token written into the
    row: this member's row before another's, then the one with that key."""
    if grant_id is not None:
        return next((row for row in _rows(org, own_persona(org)) if row.key == grant_id), None)
    return next(iter(naming(org, token)), None)


def naming(org: str | None, token: str, keys=()) -> list:
    """The rows with *token*, as key or written in, or under one of *keys*:
    this member's before another's, then the one keyed by the token."""
    own = own_persona(org)
    found = [row for row in _rows(org, own) if row.key == token or row.key in keys or (
        isinstance(row.payload, dict) and row.payload.get("token") == token)]
    return sorted(found, key=lambda row: (not is_mine(row, own), row.key != token))
