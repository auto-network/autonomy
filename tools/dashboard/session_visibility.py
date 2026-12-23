"""Who may see whose sessions: the one place that decides it.

The operator's rule (2026-12-23): host terminals and sessions of the personal
organization see everyone; everyone sees host terminals; otherwise a session
sees its own organization's. ``dashboard.session.visibility`` can open it to
everyone. A session whose organization cannot be told is not seen.

It decides what is listed and who can be written to. What a session may CHANGE
is decided by the route guards and is the same under either value.

All of it is said of one person. A session belongs to the member it was started
for, else to the operator of these machines (:func:`whose`), and nobody reaches
another person's: not to see, read, write or type, on one machine or across
two. :func:`of_another_person` is where that is decided for every route.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Iterable

from tools.dashboard import api_auth
from tools.graph.schemas.session_visibility import (
    ALL, OWN, SESSION_VISIBILITY_KEY, SESSION_VISIBILITY_REVISION, SESSION_VISIBILITY_SET_ID,
)

logger = logging.getLogger(__name__)

_KEPT_S = 5.0
_mode: tuple[float, str] = (float("-inf"), OWN)


def mode() -> str:
    """``own`` or ``all``; anything missing, unreadable or unknown is ``own``."""
    global _mode
    if time.monotonic() - _mode[0] >= _KEPT_S:
        value = OWN
        try:
            from tools.graph import settings_ops
            row = settings_ops.read_set_member(SESSION_VISIBILITY_SET_ID, SESSION_VISIBILITY_KEY, org="personal")
            value = ALL if row is not None and (row.payload or {}).get("sees") == ALL else OWN
        except Exception:  # noqa: BLE001
            logger.warning("session visibility: the setting could not be read; own organization only", exc_info=True)
        _mode = (time.monotonic(), value)
    return _mode[1]


def set_mode(value: str) -> None:
    global _mode
    from tools.graph import settings_ops
    settings_ops.upsert_by_key(SESSION_VISIBILITY_SET_ID, SESSION_VISIBILITY_REVISION, SESSION_VISIBILITY_KEY,
                               {"sees": value}, org="personal")
    _mode = (float("-inf"), OWN)


#: The operator of these machines, as :func:`whose` names them.
OPERATOR = None


def own_persona(org: str | None) -> str | None:
    """The operator's own persona in *org*; None when this machine has no record of it."""
    from tools.dashboard import member_message_client
    from tools.graph import org_ops
    genesis = member_message_client.genesis_of(org) if org else None
    return org_ops.persona_pub_for_org(genesis) if genesis else None


def whose(persona: str | None, org: str | None) -> str | None:
    """The person behind *persona* in *org*: :data:`OPERATOR`, or another
    member by their persona. No persona is the operator: a session is stamped
    with one only when it was started for a member."""
    return OPERATOR if not persona or persona == own_persona(org) else persona


def session_person(row: dict[str, Any] | None, org: str | None) -> str | None:
    """Whose the session *row* of *org* is."""
    return whose((row or {}).get("owner_persona"), org)


def caller_person(principal) -> str | None:
    """Whom a request acts for: the member the connection proved, or whose the calling session is."""
    if principal.kind is api_auth.ApiPrincipalKind.REMOTE_MEMBER:
        return whose(principal.persona_id, principal.org)
    if principal.kind is api_auth.ApiPrincipalKind.ORG_SESSION:
        from tools.dashboard.dao import dashboard_db
        return session_person(dashboard_db.get_session(principal.subject), principal.org)
    return OPERATOR


def of_another_person(principal, row: dict[str, Any] | None) -> bool:
    """Whether the session *row* is another person's than *principal*. The
    operator's own authority on their machine passes."""
    return principal.org_bound and session_person(row, principal.org) != caller_person(principal)


@dataclass(frozen=True)
class Viewer:
    everyone: bool
    org: str | None = None
    session: str | None = None
    person: str | None = OPERATOR
    #: Reached through another machine: its own organization's sessions only.
    from_afar: bool = False


def viewer(request) -> Viewer:
    p = api_auth.principal_from_request(request)
    return Viewer(everyone=not p.org_bound or p.org == "personal", org=p.org, session=p.subject, person=caller_person(p),
                  from_afar=p.kind is api_auth.ApiPrincipalKind.REMOTE_MEMBER)


def may_see(who: Viewer, *, kind: str | None, org: str | None, persona: str | None = None) -> bool:
    """Whether *who* sees a session of type *kind* that works for *org* and was
    started for *persona*."""
    if who.everyone:
        return True
    if whose(persona, org) != who.person:
        return False
    same = bool(org) and org == who.org
    if who.from_afar or who.person != OPERATOR:
        return same
    return same or kind == "host" or mode() == ALL


def about(name: str) -> tuple[str | None, str | None, str | None]:
    """(type, organization, persona it was started for) of the session at
    *name*, a tmux name here or name@machine; all None when nothing is known of
    it. Of another machine's session the persona is not said there: that
    machine asks whose it is itself."""
    from tools.dashboard import session_board_settings, session_presence
    from tools.dashboard.dao import dashboard_db
    key = session_board_settings.session_key(name)
    here = session_board_settings.local_name(key)
    if here is not None:
        row = dashboard_db.get_session(here)
        return (row.get("type"), session_presence.session_org(row), row.get("owner_persona")) if row else (None, None, None)
    session, _, machine = key.rpartition("@")
    return (*session_presence.said_there(machine, session), None)


def sees(who: Viewer, name: str) -> bool:
    if who.everyone or name == who.session:
        return True
    kind, org, persona = about(name)
    return may_see(who, kind=kind, org=org, persona=persona)


def sees_row(who: Viewer, row: dict[str, Any]) -> bool:
    """:func:`sees` for a row of a list, from what the row itself says."""
    if who.everyone:
        return True
    from tools.dashboard import session_presence
    name = str(row.get("tmux_name") or row.get("session_id") or row.get("id") or "")
    if name == who.session:
        return True
    if row.get("remote"):
        return may_see(who, kind=row.get("type"), org=row.get("org"), persona=row.get("persona_pub"))
    if row.get("project"):
        from tools.dashboard.dao import dashboard_db
        kept = row if "owner_persona" in row else dashboard_db.get_session(name) or {}
        return may_see(who, kind=row.get("type") or row.get("session_type"), org=session_presence.session_org(row),
                       persona=kept.get("owner_persona"))
    return sees(who, name)


def rows(request, listed: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    who = viewer(request)
    return [row for row in listed if sees_row(who, row)]
