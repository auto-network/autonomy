"""The session relay's receiving half (design graph://11b8d0f1-4b0 §3.3,
§10.5 Contract R; bead auto-xnsqb).

A session running in a microVM holds no session bearer. Its calls to this
dashboard reach the host service over the VM's own vsock socket, and the host
forwards each one here as the session-control/1 ``api`` op, with
``relayed_session: {grant_id}`` in the op envelope, a field the guest cannot
write. This module accepts that envelope and runs the request as the session
the grant names, exactly as that session's bearer would run it:

* only from the host the grant names: the caller the session:control
  handshake proved is the session record's ``host_machine_pub``;
* only for a live grant this dashboard issued: a session record holds that
  ``grant_id`` and is not ended (milestone 1 has no revocation; that arrives
  with ``POST /api/host/grants/revoke``, milestone 2);
* as the principal ``(tmux_name, org)``, which
  ``server.authenticate_session_request`` returns for a relayed request as it
  does for a token, so the identity middleware and every handler that asks
  for the calling session see the same answer.

Unlike the remote API, any ``/api/`` route a local session may call is
dispatched, not only ``@remote`` ones: the relayed caller is a session, not a
remote machine or member. Its request headers cross as a remote API call's do
(``remote_api.forwarded_headers``: content type, accept, range), so a
credential the guest sent (Authorization, a dashboard Cookie, X-Autonomy-*)
never reaches the app (register §11 P2): identity is the channel.
Grant expiry is not checked: §3.4 limits expiry to start, resume and git, and
a running VM keeps working.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: In-process only: an ASGI scope key no HTTP request can set.
SCOPE_KEY = "autonomy.relayed_session"
#: The op envelope field the host service stamps (Contract R).
ENVELOPE_FIELD = "relayed_session"

MALFORMED = "relay-malformed"
#: No session record on this dashboard holds the grant: not issued here.
GRANT_UNKNOWN = "relay-grant-unknown"
#: The grant's session has ended (or failed): the grant is no longer live.
SESSION_ENDED = "relay-session-ended"
#: The grant names another host than the one that forwarded the call.
WRONG_HOST = "relay-wrong-host"
#: The session belongs to no organization this dashboard knows: a relayed
#: session is never a local (org-less) caller, so it is refused.
NO_ORG = "relay-session-org-unknown"

@dataclass(frozen=True)
class RelayedSession:
    """Who a relayed request runs as: the grant's session, its organization,
    and the host that carried it."""

    session: str
    org: str
    grant_id: str
    host_machine_pub: str


def _live_ended(row: dict) -> bool:
    return row.get("state") in ("ENDED", "FAILED")


def accept(envelope, peer: str) -> tuple[RelayedSession | None, tuple[str, str] | None]:
    """The relayed session an ``api`` op envelope names, as forwarded by the
    fleet machine *peer*: ``(RelayedSession, None)``, or ``(None, (refusal,
    detail))``."""
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    grant_id = envelope.get("grant_id") if isinstance(envelope, dict) else None
    if not isinstance(grant_id, str) or not grant_id:
        return None, (MALFORMED, f"{ENVELOPE_FIELD} must be {{grant_id}}")
    row = dashboard_db.get_session_by_grant(grant_id)
    if row is None:
        return None, (GRANT_UNKNOWN, "no session here holds that grant")
    if _live_ended(row):
        return None, (SESSION_ENDED, f"{row.get('tmux_name')} has ended")
    host = row.get("host_machine_pub")
    if not host or host != peer:
        return None, (WRONG_HOST, "the grant names another host")
    org = session_presence.session_org(row)
    if not org:
        return None, (NO_ORG, f"{row.get('tmux_name')} belongs to no known organization")
    return RelayedSession(session=row["tmux_name"], org=org, grant_id=grant_id,
                          host_machine_pub=host), None


def from_scope(scope) -> RelayedSession | None:
    """The relayed session an ASGI scope runs as, or None for any request
    that did not arrive through :func:`dispatch`."""
    relayed = (scope or {}).get(SCOPE_KEY)
    return relayed if isinstance(relayed, RelayedSession) else None


async def dispatch(app, payload: dict, relayed: RelayedSession, request_body=None):
    """Run one relayed request through *app* as *relayed*: a refusal record,
    or the app's response streamed as the remote API streams one."""
    from tools.dashboard import remote_api
    from tools.dashboard import session_control_client as scc

    method, path = payload.get("method"), payload.get("path")
    if not isinstance(method, str) or not isinstance(path, str) or not path.startswith("/api/"):
        remote_api._discard(request_body)
        return scc.refusal(MALFORMED, "method and an /api/ path are required")
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method.upper(), "scheme": "https", "path": path,
        "raw_path": path.encode("utf-8"), "root_path": "",
        "query_string": str(payload.get("query") or "").encode("latin-1"),
        "headers": remote_api.forwarded_headers(payload.get("headers")) + [(b"host", b"relay")],
        "client": ("relay", 0), "server": ("relay", 0), "app": app,
        SCOPE_KEY: relayed,
    }
    # A local session's request has no body bound and no deadline to start
    # its response: long polls (``?wait=55``, ``--wait 300``) hold it open
    # server-side. The host cancels the op when the guest goes away, which
    # cancels the app.
    reply = remote_api._StreamedResponse(app, scope, request_body, max_body=None,
                                         start_timeout=None)
    refused = await reply.start()
    logger.info("session relay %s %s as %s via %s -> %s", method, path, relayed.session,
                relayed.host_machine_pub[:12],
                refused.get("refusal") if refused is not None else reply.status)
    if refused is not None:
        remote_api._discard(request_body)
        return refused
    return reply


def accept_from_host(envelope, caller) -> tuple[RelayedSession | None, tuple[str, str] | None]:
    """The relayed session an ``api`` op envelope names, as forwarded in an
    organization's scope by *caller* (``remote_api.RemoteCaller``): accepted
    only from a host caller that IS the session's host -- its serving key
    and its persona as the record names them, in the session's organization
    (auto-yhsbs.5, decision note d8214670-eb6 Q10)."""
    from tools.dashboard import remote_api, session_presence
    from tools.dashboard.dao import dashboard_db

    grant_id = envelope.get("grant_id") if isinstance(envelope, dict) else None
    if not isinstance(grant_id, str) or not grant_id:
        return None, (MALFORMED, f"{ENVELOPE_FIELD} must be {{grant_id}}")
    if caller.kind != remote_api.HOST:
        return None, (WRONG_HOST, "a relayed session call is accepted only from its host")
    row = dashboard_db.get_session_by_grant(grant_id)
    if row is None:
        return None, (GRANT_UNKNOWN, "no session here holds that grant")
    if _live_ended(row):
        return None, (SESSION_ENDED, f"{row.get('tmux_name')} has ended")
    org = session_presence.session_org(row)
    if not org:
        return None, (NO_ORG, f"{row.get('tmux_name')} belongs to no known organization")
    if (not row.get("host_machine_pub") or row.get("host_machine_pub") != caller.machine_pub
            or not row.get("host_persona_pub") or row.get("host_persona_pub") != caller.persona
            or org != caller.org):
        return None, (WRONG_HOST, "the grant names another host")
    return RelayedSession(session=row["tmux_name"], org=org, grant_id=grant_id,
                          host_machine_pub=caller.machine_pub), None


async def relay_org_op(app, body: dict, caller, request_body=None):
    """The member-message ``api`` op for an envelope carrying
    ``relayed_session``, from the organization *caller* the hello proved."""
    from tools.dashboard import member_message_client as mmc
    from tools.dashboard import remote_api

    relayed, refusal = await asyncio.to_thread(accept_from_host, body.get(ENVELOPE_FIELD),
                                               caller)
    if refusal is not None:
        remote_api._discard(request_body)
        logger.info("session relay refused from %s in %s: %s (%s)", caller.machine_pub[:12],
                    caller.org, *refusal)
        return mmc.refusal(*refusal)
    return await dispatch(app, body, relayed, request_body)


async def relay_op(app, body: dict, peer: str, request_body=None):
    """The session-control ``api`` op for an envelope carrying
    ``relayed_session``, from the fleet machine *peer*."""
    from tools.dashboard import remote_api
    from tools.dashboard import session_control_client as scc

    relayed, refusal = await asyncio.to_thread(accept, body.get(ENVELOPE_FIELD), peer)
    if refusal is not None:
        remote_api._discard(request_body)
        logger.info("session relay refused from %s: %s (%s)", peer[:12], *refusal)
        return scc.refusal(*refusal)
    return await dispatch(app, body, relayed, request_body)
