"""A removed computer lets go of the network.

A computer connects to the network's server with a certificate over a key made
on that computer. Each computer records
its certificate for the others (schemas/fleet_connection.py), and the removal
ends every recorded key of the computer under the open personal root. The
signed word is stored with the removal and sent to the server by every
computer that has it, until the server took it.

It covers the personal area: the person's own addresses and the connection
their computers reach each other over. A removal never waits for any of this;
:func:`state` says how far it is, and never "ended" for what isn't known.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

logger = logging.getLogger(__name__)

#: No certificate runs longer (network-signon.mjs, MAX_TTL_S): what a removed
#: computer still held has run out this long after its removal.
CERT_LIFE_S = 30 * 24 * 3600
#: Between two attempts to tell the server, and between two looks at whether
#: this computer's own certificate is recorded.
RETRY_S, LOOK_S = 30.0, 300.0

#: What the page is told of a removed computer.
ENDED, RETRYING, UNSIGNED, CONNECTED, UNKNOWN = (
    "ended", "retrying", "unsigned", "connected", "unknown")

_accepted: set[str] = set()      # keys the server took in this process's time
_next_try = 0.0
_slots: tuple[float, set | None] | None = None
_gone: set[str] = set()
_wake: asyncio.Event | None = None


def _rows(set_id: str) -> dict[str, dict]:
    from tools.graph import settings_ops

    return {m.key: m.payload for m in settings_ops.read_owned_set(set_id, org=None).members
            if isinstance(m.payload, dict)}


def _root_pub() -> str | None:
    from tools.dashboard import identity_routes

    member = identity_routes._personal_member()
    root = (member.payload if member is not None else {}).get("root_pub")
    return root if isinstance(root, str) and root else None


def _registry_url() -> str | None:
    """Where the personal area is registered; None when it never was."""
    from tools.dashboard import network_routes

    member = network_routes._first_member(network_routes.NETWORK_BINDING_SET_ID, None)
    return member.payload.get("registry_url") if member is not None else None


# ── this computer's own certificate ──


def record(cert_wire: str) -> None:
    """Record a certificate of this computer for the person's others."""
    from tools.graph import settings_ops
    from tools.graph.schemas import fleet_connection as schema
    from tools.network import machine_boot

    machine_id = machine_boot.machine_id(org="machine")
    if machine_id is None:
        return          # not in the fleet yet; record_own() does it later
    settings_ops.append_once(
        schema.CONNECTION_CERT_SET_ID, schema.REVISION, json.loads(cert_wire)["child_pub"],
        {"machine_id": machine_id, "cert": cert_wire}, org=None, state="raw")


def record_or_log(cert_wire: str) -> None:
    """:func:`record`, never in the way of the connection itself."""
    try:
        record(cert_wire)
    except Exception:
        logger.warning("this computer's connection certificate was not recorded; "
                       "the next look tries again", exc_info=True)


def record_own() -> None:
    """The certificate this computer connects with now, if it isn't recorded."""
    from tools.dashboard.link_serving_supervisor import machine_serve_cert_row
    from tools.network.fleet_runtime import personal_org_uuid

    root = _root_pub()
    row = machine_serve_cert_row(personal_org_uuid(root)) if root else None
    if row and row.get("cert"):
        record_or_log(row["cert"])


# ── the others' ──


def connections(machine_id: str, now: float | None = None) -> dict:
    """What a removal of *machine_id* has to sign: the recorded keys whose
    certificate still runs and that are not ended yet, and the *org* (the
    personal area) they are for."""
    from tools.graph.schemas import fleet_connection as schema
    from tools.network.fleet_runtime import personal_org_uuid

    now, root = time.time() if now is None else now, _root_pub()
    if root is None:
        return {"org": None, "keys": []}
    ended = _rows(schema.ENDED_CONNECTION_SET_ID)
    return {"org": personal_org_uuid(root), "keys": sorted(
        key for key, row in _rows(schema.CONNECTION_CERT_SET_ID).items()
        if row.get("machine_id") == machine_id and key not in ended
        and json.loads(row["cert"])["not_after"] > now)}


def store_ended(machine_id: str, items: object) -> int:
    """Store the signed ends of *machine_id*'s keys; how many were good. The
    schema checks each against the personal root. A key recorded for another
    computer is refused: it would cut that one off."""
    from tools.graph import settings_ops
    from tools.graph.schemas import fleet_connection as schema

    certs, stored = _rows(schema.CONNECTION_CERT_SET_ID), 0
    for item in items if isinstance(items, list) else ():
        try:
            key = json.loads(item["cert"])["child_pub"]
            if certs.get(key, {}).get("machine_id") != machine_id:
                raise ValueError("no recorded certificate of that computer")
            settings_ops.append_once(
                schema.ENDED_CONNECTION_SET_ID, schema.REVISION, key,
                {"machine_id": machine_id, "record": item["record"], "cert": item["cert"]},
                org=None, state="raw")
            stored += 1
        except Exception as exc:
            logger.warning("a signed end of a connection was not stored: %s", exc)
    return stored


async def tell_server() -> bool:
    """Send every end the server hasn't taken from this process. True when
    none is left."""
    from tools.dashboard import network_routes
    from tools.graph.schemas import fleet_connection as schema

    rows = await asyncio.to_thread(_rows, schema.ENDED_CONNECTION_SET_ID)
    waiting = {key: row for key, row in rows.items() if key not in _accepted}
    if not waiting:
        return True
    url = await asyncio.to_thread(_registry_url)
    if not url:
        return True
    try:
        async with network_routes._registry_client(url) as client:
            for key, row in sorted(waiting.items()):
                reply = await client.post("/v1/revocations", json={
                    "org": json.loads(row["cert"])["org"], "record": row["record"],
                    "revoked_cert": row["cert"]})
                if reply.status_code == 201 and reply.json().get("revoked_key_id") == key:
                    _accepted.add(key)
                elif json.loads(row["record"])["revoked_at"] < time.time() - CERT_LIFE_S:
                    _accepted.add(key)      # refused, and nothing of it can run any more
                else:
                    logger.warning("the network didn't end a removed computer's connection (%s): %s",
                                   reply.status_code, reply.text[:200])
    except Exception as exc:
        logger.info("a removed computer's connection is not ended yet: %s", type(exc).__name__)
    return all(key in _accepted for key in rows)


def _connected(machine_pub: str) -> bool | None:
    """Whether the server names the computer among the connected ones, asked
    at most every 30 seconds. While that can't be read, False when the last
    reading was without it, else None."""
    global _slots
    from tools.dashboard import link_serving_supervisor

    if _slots is None or time.monotonic() - _slots[0] > RETRY_S:
        try:
            reply = link_serving_supervisor.control("personal", "fleet-org-slots", {}, timeout=5.0)
            named = {slot["machine"] for slot in reply["slots"]} if reply.get("ok") else None
        except Exception:
            named = None
        _slots = (time.monotonic(), named)
    if _slots[1] is None:
        return False if machine_pub in _gone else None
    if machine_pub in _slots[1]:
        _gone.discard(machine_pub)
        return True
    _gone.add(machine_pub)
    return False


def _served_organizations() -> list[str]:
    """The organizations whose addresses the person's computers answer: their
    certificates are the organizations' and end by themselves."""
    from tools.dashboard import fleet_enrollment_routes

    try:
        return sorted(target["scope"] for target in fleet_enrollment_routes.serving_org_targets())
    except Exception:
        logger.warning("the organizations served here could not be read", exc_info=True)
        return ["your organizations"]


def state(now: float | None = None) -> list[dict]:
    """Every computer removed in the last 30 days and how far the network's
    part is: ``ended``; ``retrying`` (signed, not taken yet, ``next_try`` in
    seconds); ``unsigned`` (a key is recorded that no removal ended: it
    needs the person); ``connected`` (all ended, and the server names it
    all the same); ``unknown`` (nothing recorded that says what it connects
    with, or the server's list can't be read). ``until``: when its last possible certificate has run out.
    ``organizations``: it may answer their addresses until then in any case.
    ``untold``: the organizations that don't know yet that it is out
    (ended_in_organizations.py)."""
    from tools.dashboard import ended_in_organizations, session_presence
    from tools.graph.schemas import fleet_connection as schema
    from tools.network import fleet_roster

    now = time.time() if now is None else now
    root = _root_pub()
    if root is None:
        return []
    on_network = _registry_url() is not None        # else there is nothing to end at the server
    entries = fleet_roster.load_entries(org=None)
    active = {e.machine_id for e in fleet_roster.resolve(entries, anchor_root_pub=root).values()}
    removed: dict[str, fleet_roster.RosterEntry] = {}
    for entry in entries:
        if entry.kind == fleet_roster.EntryKind.KICK and entry.machine_id not in active \
                and entry.issued_at > removed.get(entry.machine_id, entry).issued_at - 1:
            removed[entry.machine_id] = entry
    certs, ended = _rows(schema.CONNECTION_CERT_SET_ID), _rows(schema.ENDED_CONNECTION_SET_ID)
    names, orgs, out = session_presence._machine_names(), _served_organizations() if removed else [], []
    untold = {machine_id: ended_in_organizations.untold(machine_id) for machine_id, entry in removed.items()
              if entry.issued_at / 1000 + CERT_LIFE_S > now}
    for machine_id, entry in removed.items():
        until = entry.issued_at / 1000 + CERT_LIFE_S
        if until <= now:
            continue
        own = {key for key, row in certs.items() if row.get("machine_id") == machine_id
               and json.loads(row["cert"])["not_after"] > entry.issued_at / 1000}
        if not on_network:
            if not untold[machine_id]:
                continue
            word = ENDED
        elif not own:
            word = UNKNOWN
        elif own - set(ended):
            word = UNSIGNED
        elif own - _accepted:
            word = RETRYING
        else:
            word = {True: CONNECTED, False: ENDED, None: UNKNOWN}[_connected(entry.machine_pub)]
        out.append({"machine_id": machine_id, "name": names.get(machine_id) or machine_id[:8],
                    "state": word, "removed_at": entry.issued_at / 1000, "until": until, "organizations": orgs if on_network else [], "untold": untold[machine_id],
                    "next_try": max(0, round(_next_try - time.monotonic())) if word == RETRYING else None})
    return sorted(out, key=lambda row: -row["removed_at"])


def look_now() -> None:
    """A removal was stored: don't wait for the next look."""
    if _wake is not None:
        _wake.set()


async def run() -> None:
    """The dashboard worker's loop (started at activation, one per machine)."""
    global _next_try, _wake
    _wake = asyncio.Event()
    while True:
        done = True
        try:
            await asyncio.to_thread(record_own)
            done = await tell_server()
        except Exception:
            logger.exception("removed computers: a look failed; trying again")
            done = False
        wait = LOOK_S if done else RETRY_S
        _next_try = time.monotonic() + wait
        _wake.clear()
        try:
            await asyncio.wait_for(_wake.wait(), wait)
        except asyncio.TimeoutError:
            pass
