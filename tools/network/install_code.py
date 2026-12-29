"""The install code a node was started with (``AUTONOMY_FLEET_INVITE``).

"Add another computer" on somebody's first computer gives it. It stands in the
environment at every start, and it is only ever a wish: the start never
depends on it. A computer that has a person passes over it. One that has none
and can't use it yet says what it waits for and asks again; it never offers to
begin as a new person by itself, because then somebody would become a second
one. Going on as a new person is a choice of its own (:func:`pass_over`).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_PREFIX = "AUTONOMY_FLEET_INVITE="
_PASSED_OVER_KEY = "passed-over"
#: One try, however the network answers.
TRY_S = 20.0


def clean(code: str | None) -> str:
    return (code or "").strip().removeprefix(_PREFIX).strip()


def given() -> str:
    return clean(os.environ.get("AUTONOMY_FLEET_INVITE"))


def somebody_here(store=None) -> bool:
    """Whether this computer has a person who didn't come with a code: one
    whose keys another computer has just delivered is still joining."""
    from tools.network import fleet_tunnel_server
    from tools.network.fleet_enrollment_client import FleetJoinStateStore

    return fleet_tunnel_server._personal_root_pub() is not None \
        and (store or FleetJoinStateStore()).latest_any() is None


def _digest(code: str) -> str:
    return "sha256:" + hashlib.sha256(code.encode()).hexdigest()


def passed_over(code: str) -> bool:
    from tools.graph import settings_ops
    from tools.graph.schemas.fleet_joining import FLEET_JOINING_REVISION, FLEET_JOINING_SET_ID

    row = settings_ops.read_owned_set(
        FLEET_JOINING_SET_ID, org="machine", target_revision=FLEET_JOINING_REVISION,
    ).to_dict().get(_PASSED_OVER_KEY)
    return row is not None and row.payload.get("invite_id") == _digest(code)


def pass_over(store=None) -> bool:
    """Go on as a new person here, also after a restart with the same code.
    False, and nothing changed, once there is a person or the other computer
    has said yes."""
    from datetime import datetime, timezone

    from tools.graph import settings_ops
    from tools.graph.schemas.fleet_joining import FLEET_JOINING_REVISION, FLEET_JOINING_SET_ID
    from tools.network import fleet_tunnel_server, machine_boot
    from tools.network.fleet_enrollment_client import FleetJoinStateStore

    store, code = store or FleetJoinStateStore(), given()
    asked = store.latest_any()
    if not code or machine_boot.has_identity() or fleet_tunnel_server._personal_root_pub() is not None \
            or asked is not None and store.load_delivery(asked.request_id) is not None:
        return False
    settings_ops.upsert_by_key(
        FLEET_JOINING_SET_ID, FLEET_JOINING_REVISION, _PASSED_OVER_KEY,
        {"invite_id": _digest(code), "since": datetime.now(timezone.utc).isoformat()}, org="machine", state="raw")
    while asked is not None:
        store.delete(asked.request_id)
        asked = store.latest_any()
    machine_boot.clear_joining()
    return True


def _is_for(code: str, asked) -> bool:
    """Whether the request *asked* came from *code*. One that can't be read
    counts as the same: it is no reason to leave a request."""
    from tools.network import fleet_invite

    try:
        return fleet_invite.decode(code).invite_id == asked.invite.invite_id
    except fleet_invite.FleetInviteError:
        return True


def waiting(store=None) -> str | None:
    """The code this computer still has to use, or None: there is none, it was
    asked already, it was passed over, or somebody is here. An unanswered
    request of an earlier code doesn't stand in the way of a new one."""
    from tools.network import fleet_tunnel_server, machine_boot
    from tools.network.fleet_enrollment_client import FleetJoinStateStore

    code = given()
    if not code or machine_boot.has_identity() or passed_over(code):
        return None
    store = store or FleetJoinStateStore()
    if fleet_tunnel_server._personal_root_pub() is not None:
        return None
    asked = store.latest_any()
    if asked is not None and (store.load_delivery(asked.request_id) is not None or _is_for(code, asked)):
        return None
    return code


async def ask(code: str, client) -> dict:
    """Send the request the code is for. ``{status: pending, code,
    request_id_prefix}``, or why not: ``unreadable``, ``expired`` (by its own
    date, or because the other computer says so), ``unknown`` (withdrawn, or
    not known just now: that can't be told apart), ``mismatch`` (the answer is
    another person's), or ``unreachable`` with *where*, the relay's name when
    it is the relay that doesn't answer. Never raises."""
    import httpx

    from tools.network import fleet_invite
    from tools.network.fleet_enrollment_client import (
        FleetInvitationExpired, FleetInvitationMismatch, FleetInvitationUnknown)

    try:
        invite = fleet_invite.decode(clean(code))
        fleet_invite.verify(invite)
    except fleet_invite.FleetInviteError:
        return {"status": "unreadable"}
    try:
        recovery = await asyncio.wait_for(client.start_or_recover(invite), TRY_S)
    except FleetInvitationExpired:
        return {"status": "expired"}
    except FleetInvitationUnknown as exc:
        logger.info("install code: %s", exc)
        return {"status": "unknown"}
    except FleetInvitationMismatch as exc:
        logger.warning("install code: %s", exc)
        return {"status": "mismatch"}
    except httpx.TransportError as exc:
        logger.info("install code: the relay doesn't answer: %s", exc)
        host = urlsplit(invite.rendezvous).hostname or ""
        return {"status": "unreachable", "where": "auto.network" if host.endswith("auto.network") else host}
    except Exception as exc:  # noqa: BLE001 - whatever it is, this computer goes on and asks again
        logger.info("install code: the other computer doesn't answer: %s: %s", type(exc).__name__, exc)
        return {"status": "unreachable", "where": ""}
    return {"status": "pending", "code": recovery.verification_code, "request_id_prefix": recovery.request_id[:12]}
