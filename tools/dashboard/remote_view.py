"""Read a session on another fleet machine through this machine's viewer
(graph://7eb29bc8-31a §6.2, §9.6, bead auto-fd68i).

The viewer addresses a remote session as ``<name>@<machine>`` end to end:
its page and its tail requests, which run api_session_tail on that machine
through the remote API (remote_api, graph://9642ab99-bae T5a). New entries arrive as ``session:messages``
over the machine's standing subscription (remote_sessions), not from here.
"""

from __future__ import annotations

import asyncio
import json
import logging

logger = logging.getLogger(__name__)



#: Refusals that mean the MACHINE cannot be reached right now (as opposed to
#: a session it does not have): the viewer renders them as "unreachable".
#: One entry per failure path (tools/network/session_control.py codes).
UNREACHABLE_REFUSALS = frozenset({
    "destination-slot-absent", "slot-lookup-failed",
    "handshake-timeout", "reply-timeout", "reply-lost",
    "peer-closed-in-handshake",
    "personal-connector-unavailable", "connector-call-failed",
    "connector-refused-request", "session-control-failed",
    "own-tunnel-down",
})
#: Refusals that mean ONE request ran out of time: the machine may answer
#: the next. The viewer says so, keeps what it shows and retries; it never
#: reads a slow answer as a machine that is gone.
TIMEOUT_REFUSALS = frozenset({
    "handshake-timeout", "reply-timeout", "remote-dispatch-timeout",
})
#: Refusals that mean the machine answered but remote sessions are not
#: ENABLED between the two: a relay or connector without the capability, a
#: runtime whose delegation lacks session:control, or a handshake check that
#: refused. Every handshake code (``own-*`` / ``peer-*``, from
#: fleet_sync_channel.FleetHandshakeRefused) counts, named by
#: ``refusal_state``; this set is the rest.
NOT_ENABLED_REFUSALS = frozenset({
    "session-control-not-negotiated", "session-control-unarmed",
    "session-control-not-granted", "peer-closed-at-open",
    "peer-not-in-roster", "unknown-machine", "peer-refused",
})


def refusal_state(refusal: str | None, detail: str | None = None) -> str | None:
    """``timeout``, ``unreachable``, ``not_enabled``, or None (a refusal
    about the request or the session, not the machine)."""
    if not refusal:
        return None
    if refusal in TIMEOUT_REFUSALS or (
            # This machine's own control call to its connector timed out
            # (session_control_client.request names the exception).
            refusal == "connector-call-failed"
            and str(detail or "").startswith("TimeoutError")):
        return "timeout"
    if refusal in UNREACHABLE_REFUSALS:
        return "unreachable"
    if refusal in NOT_ENABLED_REFUSALS or refusal.startswith(("own-", "peer-")):
        return "not_enabled"
    return None


def unreachable_since(machine: str) -> int | None:
    """Unix seconds of the last successful pull from *machine* (a name or
    machine_pub), or None when it was never reached."""
    from tools.dashboard import session_control_client, session_presence

    pub = session_control_client.resolve_machine(machine)
    if pub is None:
        return None
    return session_presence._peer_last_success_s().get(pub)


def rewrite_identity(data: dict, address: str) -> dict:
    """Make a far machine's tail response name the session by its Home
    address, so the viewer's store, SSE routing and attachment URLs
    (which go back through ``<name>@<machine>``) all agree."""
    for key in ("session_id", "tmux_session", "tmux_name"):
        if key in data:
            data[key] = address
    for entry in data.get("entries") or []:
        if isinstance(entry, dict) and entry.get("type") == "viewer_attachment":
            entry["session"] = address
    data["machine_address"] = address
    return data


async def read_tail(record: dict, pieces) -> dict:
    """The far machine's tail, from its api_session_tail reply through the
    remote API (remote_api.call): ``{ok: true, tail}``, or a refusal record
    naming why there is none."""
    if not record.get("ok") or pieces is None:
        if pieces is not None:
            await pieces.cancel()
        return record if not record.get("ok") else {
            "v": 1, "ok": False, "refusal": "remote-reply-not-streamed", "at": "peer"}
    raw = bytearray()
    async for piece, _end in pieces:
        raw += piece
    status = int((record.get("result") or {}).get("status") or 502)
    if status == 404:
        return {"v": 1, "ok": False, "refusal": "no-such-session", "at": "peer"}
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if status != 200 or not isinstance(data, dict):
        detail = (data or {}).get("error") if isinstance(data, dict) else raw[:300].decode(
            "utf-8", "replace")
        return {"v": 1, "ok": False, "refusal": "tail-failed", "detail": detail, "at": "peer"}
    return {"v": 1, "ok": True, "tail": data}
