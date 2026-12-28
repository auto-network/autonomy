"""Blocking an organization on this network, and taking it back.

A block is an act of the people who run the network, by the administrator
CLI over the registry host's root access::

    admin --target root@registry.auto.network block set <org_uuid> --by <who> --why <reason>
    admin --target root@registry.auto.network block remove <org_uuid> --by <who> --why <reason>
    admin --target root@registry.auto.network block list
    admin --target root@registry.auto.network block log

While it stands, the organization's machines cannot connect, its links and
published pages do not open, and its signed requests are refused, each with
:data:`BLOCKED_WORD`. Nobody can register another organization with the same
root key. Nothing it owns here is deleted, so removing the block restores all
of it; its connectors come back by themselves.

The rows live in the registry database: a restart keeps them, and so does a
restore, back to the hour of the backup.
"""

from __future__ import annotations

import asyncio
import logging

from tools.network.relaykit.close_codes import CLOSE_ORG_BLOCKED

logger = logging.getLogger("registry.blocks")

#: What the organization and its visitors are told. The reason stays here.
BLOCKED_WORD = "this organization is blocked on this network by the people who run it"
#: Seconds between looks for blocked organizations that are still connected.
#: New connections are refused at once; this ends the ones already open.
ENFORCE_S = 10.0


async def close_blocked(hub, store, host_routes=None) -> int:
    """End every live connection of every blocked organization."""
    closed = 0
    for row in store.org_blocks():
        for tunnel in list(hub.tunnels_for(row["org_uuid"])):
            hub.unregister(tunnel)
            if host_routes is not None:
                host_routes.drop_connection(tunnel)
            try:
                await tunnel.close_all_viewers(CLOSE_ORG_BLOCKED)
                await tunnel.ws.close(code=CLOSE_ORG_BLOCKED, reason=BLOCKED_WORD)
            except Exception as exc:  # noqa: BLE001 -- the peer may be gone already
                logger.info("closing a blocked organization's connection: %s", type(exc).__name__)
            closed += 1
    return closed


async def enforce_forever(hub, store, host_routes=None, switches=None, room=None) -> None:
    while True:
        try:
            await close_blocked(hub, store, host_routes)
            if switches is not None:
                switches.close_open_visits(hub)
            if room is not None:
                room.apply()
        except Exception:
            logger.exception("ending what is blocked or switched off failed; trying again")
        await asyncio.sleep(ENFORCE_S)
