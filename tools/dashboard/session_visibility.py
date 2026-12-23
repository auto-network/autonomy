"""Who may see whose sessions: the one place that decides it.

The operator's rule (2026-12-23): host terminals and sessions of the personal
organization see everyone; everyone sees host terminals; otherwise a session
sees its own organization's. ``dashboard.session.visibility`` can open it to
everyone. A session whose organization cannot be told is not seen.

It decides what is listed and who can be written to. What a session may CHANGE
is decided by the route guards and is the same under either value.

A member of an organization who is another person sees that organization's
sessions and nothing else: not the operator's terminals, under either value.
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


@dataclass(frozen=True)
class Viewer:
    everyone: bool
    org: str | None = None
    session: str | None = None
    another_person: bool = False


def viewer(request) -> Viewer:
    p = api_auth.principal_from_request(request)
    return Viewer(everyone=not p.org_bound or p.org == "personal", org=p.org, session=p.subject,
                  another_person=p.kind is api_auth.ApiPrincipalKind.REMOTE_MEMBER)


def may_see(who: Viewer, *, kind: str | None, org: str | None) -> bool:
    """Whether *who* sees a session of type *kind* that works for *org*."""
    if who.everyone:
        return True
    same = bool(org) and org == who.org
    if who.another_person:
        return same
    return same or kind == "host" or mode() == ALL


def about(name: str) -> tuple[str | None, str | None]:
    """(type, organization) of the session at *name*, a tmux name here or
    name@machine; (None, None) when nothing is known of it."""
    from tools.dashboard import session_board_settings, session_presence
    from tools.dashboard.dao import dashboard_db
    key = session_board_settings.session_key(name)
    here = session_board_settings.local_name(key)
    if here is not None:
        row = dashboard_db.get_session(here)
        return (row.get("type"), session_presence.session_org(row)) if row else (None, None)
    session, _, machine = key.rpartition("@")
    return session_presence.said_there(machine, session)


def sees(who: Viewer, name: str) -> bool:
    if who.everyone or name == who.session:
        return True
    kind, org = about(name)
    return may_see(who, kind=kind, org=org)


def sees_row(who: Viewer, row: dict[str, Any]) -> bool:
    """:func:`sees` for a row of a list, from what the row itself says."""
    if who.everyone:
        return True
    from tools.dashboard import session_presence
    name = str(row.get("tmux_name") or row.get("session_id") or row.get("id") or "")
    if name == who.session:
        return True
    if row.get("remote"):
        return may_see(who, kind=row.get("type"), org=row.get("org"))
    if row.get("project"):
        return may_see(who, kind=row.get("type") or row.get("session_type"), org=session_presence.session_org(row))
    return sees(who, name)


def rows(request, listed: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    who = viewer(request)
    return [row for row in listed if sees_row(who, row)]
