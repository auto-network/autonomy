"""Who may see whose sessions: the one place that decides it.

The operator's rule (2026-12-23): host terminals and sessions of the personal
organization see everyone; everyone sees host terminals; otherwise a session
sees its own organization's. ``dashboard.session.visibility`` can open it to
everyone. A session whose organization cannot be told is not seen.

It decides what is listed and who can be sent a message, for every member of an
organization alike. What a session may CHANGE is decided by the route guards
and is the same under either value.

A session belongs to the member it was started for, else to the operator of
these machines (:func:`whose`). Another person of the same organization sees
that it is there, by its title and state (:data:`OUTLINE`), and can write a
message to it. What is said in it stays with its person: nobody else reads it,
types into it or changes it, on one machine or across two.
:func:`of_another_person` is where that is decided for every route,
:func:`reads` for the message log.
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


#: The operator's personas this process has read, by organization. One never
#: becomes somebody else's, so an answer holds while a store is busy, being
#: restored or not there yet.
_own: dict[str, frozenset[str]] = {}
_unknown: set[str] = set()


def own_personas(org: str | None) -> frozenset[str]:
    """The operator's own personas in *org*: the recorded one, and the one in
    the certificate with which this machine speaks for them there. Another
    machine's sessions come from the organization's list only while that
    certificate is held, so whoever can read that list knows which are theirs.
    Empty is "this machine doesn't know who the operator is there", said in
    the log once; it says nothing about anybody else."""
    if not org:
        return frozenset()
    from tools.dashboard import member_message_client, session_presence
    from tools.graph import org_ops
    try:
        genesis = member_message_client.genesis_of(org)
        recorded = org_ops.persona_pub_for_org(genesis) if genesis else None
    except Exception:  # noqa: BLE001
        recorded = None
    found = {recorded, *(s.persona_pub for s in session_presence.org_sinks() if s.org == org)} - {None, ""}
    if found or org in _own:
        _own[org] = _own.get(org, frozenset()) | found
        _unknown.discard(org)
        return _own[org]
    if org not in _unknown:
        _unknown.add(org)
        logger.warning("session visibility: this machine has no record of who the operator is in %s; their sessions there go on, "
                       "one started for a member stays that member's", org)
    return frozenset()


def whose(persona: str | None, org: str | None) -> str | None:
    """The person behind *persona* in *org*: :data:`OPERATOR`, or another
    member by their persona. No persona is the operator, without asking who
    they are there: a session is stamped with one only when it was started for
    a member."""
    return OPERATOR if not persona or persona in own_personas(org) else persona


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
    same = bool(org) and org == who.org
    if who.from_afar or who.person != OPERATOR or whose(persona, org) != who.person:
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


def reads(who: Viewer, name: str) -> bool:
    """Whether *who* sees the session at *name* and may read what it writes and
    is written: not another person's."""
    if who.everyone or name == who.session:
        return True
    kind, org, persona = about(name)
    return whose(persona, org) == who.person and may_see(who, kind=kind, org=org, persona=persona)


#: What another person of the organization sees of a session in a list. The
#: rest of a row can quote it: its last message, its to-dos, its status lines.
OUTLINE = frozenset({
    "tmux_name", "session_id", "id", "alive", "type", "session_type", "env", "label", "title", "state", "is_live",
    "lifecycle_state", "activity_state", "startup_state", "org", "project", "harness", "model", "role", "machine",
    "machine_pub", "persona_pub", "remote", "local", "reachable", "unreachable_since", "since", "started", "started_at",
    "created_at", "last_activity", "ended_at"})


def _outlined(who: Viewer, row: dict[str, Any], members: dict[str, str]) -> dict[str, Any]:
    from tools.dashboard import session_presence
    name = _name(row)
    persona = row.get("persona_pub") if row.get("remote") else members.get(name)
    org = row.get("org") if row.get("remote") else session_presence.session_org(row)
    if name == who.session or whose(persona, org if isinstance(org, str) else who.org) == who.person:
        return row
    return {key: value for key, value in row.items() if key in OUTLINE}


def _name(row: dict[str, Any]) -> str:
    return str(row.get("tmux_name") or row.get("session_id") or row.get("id") or "")


def sees_row(who: Viewer, row: dict[str, Any], members: dict[str, str] | None = None) -> bool:
    """:func:`sees` for a row of a list, from what the row itself says and
    *members*, the sessions here that were started for a member."""
    if who.everyone:
        return True
    from tools.dashboard import session_presence
    name = _name(row)
    if name == who.session:
        return True
    if row.get("remote"):
        return may_see(who, kind=row.get("type"), org=row.get("org"), persona=row.get("persona_pub"))
    if row.get("project"):
        if members is None:
            from tools.dashboard.dao import dashboard_db
            members = dashboard_db.sessions_of_members([name])
        return may_see(who, kind=row.get("type") or row.get("session_type"), org=session_presence.session_org(row),
                       persona=members.get(name))
    return sees(who, name)


def rows(request, listed: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    who = viewer(request)
    if who.everyone:
        return list(listed)
    from tools.dashboard.dao import dashboard_db
    listed = list(listed)
    members = dashboard_db.sessions_of_members([_name(row) for row in listed])       # one read for the whole list
    return [_outlined(who, row, members) for row in listed if sees_row(who, row, members)]
