"""A rostered peer this machine cannot discover: say so, and say why if the
peer can tell us (auto-2a69z).

2026-11-02 14:56-15:45Z: SJC-2's registry announce was refused (HTTP 403),
so it could neither publish its address nor look up Home. Home logged
discovery_unavailable for it every few minutes and sync between the two
stopped for ~50 minutes until the operator signed in on SJC-2. Nothing told
the operator. Being signed out is the most common way sync pauses.

What this machine knows ALONE: the roster names the peer, and the sync
scheduler has recorded it ``discovery_unavailable`` since a time. That is
reported as "<machine> not discoverable since <time>" -- never with a cause,
because this machine cannot see one.

The peer's OWN reason travels over the one channel that does not go through
the registry: session-control/1 over the relay, the same ``GET
/api/machine/status`` the machine chooser reads (fleet_machines.remote_status;
the slot comes from the relay's live slot list). Its reply carries the peer's
discovery state; a registry refusal there becomes "<machine> synchronization
paused — sign in on <machine>". If that call fails, the reason stays unknown.

The peer is asked only while it is undiscoverable, once per poll. The
operator is notified through Web Push (``web_push.register_fleet_sync_paused_sync``)
and the /fleet row; the event is cancelled when the peer is discovered again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

#: How long a peer must be undiscoverable before it reads as paused: the fleet
#: page's existing 'away' threshold (plugins/fleet/page.js), not a new number.
PAUSE_AFTER_S = 5 * 60
#: Poll cadence while at least one peer is undiscoverable.
POLL_S = 60.0
#: How long to wait for one peer's status over the relay.
REMOTE_TIMEOUT_S = 8.0

#: machine_pub -> the last time it was asked and what it said:
#: ``{at, ok, refusal?, error?}``. In memory: it describes this process's
#: current asks, and the scheduler record it follows is in memory too.
_remote: dict[str, dict] = {}


def remote_reasons() -> dict:
    """What each undiscoverable peer last said over the relay (a copy)."""
    return {pub: dict(value) for pub, value in _remote.items()}


def since_text(since: float) -> str:
    when = datetime.fromtimestamp(float(since), tz=timezone.utc)
    if time.time() - float(since) >= 86400:
        return when.strftime("%Y-%m-%d %H:%MZ")
    return when.strftime("%H:%MZ")


def pause_text(label: str, since: float, refusal: dict | None) -> str:
    if refusal:
        return f"{label} synchronization paused — sign in on {label}"
    return f"{label} not discoverable since {since_text(since)}"


def paused_peers(missing: dict, remote: dict, label_of, now: float) -> dict:
    """``{machine_pub: {label, since, reason, text, event_id, refusal}}``
    for every peer undiscoverable for at least PAUSE_AFTER_S. Pure.

    ``reason`` is ``registry-refused`` only when the peer itself said so over
    the relay; otherwise ``unknown``. Never inferred."""
    out: dict = {}
    for pub, state in missing.items():
        since = (state or {}).get("since")
        if not isinstance(since, (int, float)) or now - since < PAUSE_AFTER_S:
            continue
        said = remote.get(pub) or {}
        refusal = said.get("refusal") if said.get("ok") else None
        label = label_of(pub)
        reason = "registry-refused" if refusal else "unknown"
        out[pub] = {
            "label": label,
            "since": since,
            "reason": reason,
            "refusal": refusal,
            "remote_error": None if said.get("ok") else said.get("error"),
            "text": pause_text(label, since, refusal),
            "event_id": f"fleet-paused:{pub[:16]}:{int(since)}:{reason}",
        }
    return out


def undiscoverable() -> dict:
    """The sync scheduler's rostered peers with no address (its own record)."""
    from tools.network.fleet_sync_scheduler import dashboard_fleet_sync_service

    scheduler = dashboard_fleet_sync_service.scheduler
    if scheduler is None:
        return {}
    return scheduler.discovery_unavailable()


def label_resolver():
    """``pub -> label`` from the roster and machine profiles, pub prefix else."""
    from tools.dashboard import fleet_machines, session_presence

    try:
        roster = session_presence._active_roster() or {}
    except Exception:
        roster = {}
    names = session_presence._machine_names()
    return lambda pub: fleet_machines._label(pub, roster, names)


def current_paused() -> dict:
    """:func:`paused_peers` for this process right now (status surfaces)."""
    missing = undiscoverable()
    if not missing:
        return {}
    return paused_peers(missing, remote_reasons(), label_resolver(), time.time())


async def _ask(pub: str) -> dict:
    from tools.dashboard import fleet_machines

    at = time.time()
    try:
        reply = await fleet_machines.remote_status(pub, timeout=REMOTE_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 -- recorded, never raised
        return {"at": at, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not reply.get("ok"):
        return {"at": at, "ok": False,
                "error": f"{reply.get('refusal')}: {reply.get('detail')}"}
    discovery = (reply.get("result") or {}).get("discovery")
    if not isinstance(discovery, dict):
        # A peer running code from before this field: reachable, reason unknown.
        return {"at": at, "ok": False, "error": "peer does not report discovery state"}
    return {"at": at, "ok": True, "refusal": discovery.get("refusal")}


async def tick() -> dict:
    """One poll: ask each undiscoverable peer, then notify or cancel."""
    from tools.dashboard import web_push

    missing = await asyncio.to_thread(undiscoverable)
    for pub in list(_remote):
        if pub not in missing:
            _remote.pop(pub, None)
    if missing:
        replies = await asyncio.gather(*(_ask(pub) for pub in missing))
        _remote.update(dict(zip(missing, replies)))
    label_of = await asyncio.to_thread(label_resolver) if missing else (lambda p: p[:12])
    paused = paused_peers(missing, _remote, label_of, time.time())
    for entry in paused.values():
        await asyncio.to_thread(
            web_push.register_fleet_sync_paused_sync, entry["event_id"], entry["text"],
        )
    await asyncio.to_thread(
        web_push.cancel_fleet_sync_paused_except,
        {entry["event_id"] for entry in paused.values()},
    )
    return paused


async def run() -> None:
    """The dashboard worker's loop (started at activation)."""
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("fleet pause watch: poll failed; retrying next interval")
        await asyncio.sleep(POLL_S)


__all__ = [
    "PAUSE_AFTER_S", "current_paused", "paused_peers", "pause_text", "remote_reasons", "run", "tick",
]
