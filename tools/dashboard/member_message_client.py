"""Dashboard half of member-message/1 (graph://bace7454-c77, auto-qrmlg.9).

The pair, its org hello and the one request/reply live in the ORGANIZATION
connector (tools/network/member_message.py); this module is what the
dashboard does with them over the local stream it holds to that connector
(tools/dashboard/connector_link.py), one connector per organization:

* :func:`request_streamed` sends the remote API's ``api`` op to a
  co-member's machine, addressed by the organization roster row
  (organization, persona, serving machine); remote_api.call is its caller.
* :func:`answer` executes a request a co-member sent here, through
  :data:`OPS`, as the organization connector hands it over. The handler
  receives WHAT THE ORG HELLO PROVED (organization genesis, persona,
  serving machine) beside the body, and decides on that, never on a field
  of the body.
* :func:`remote_crosstalk` is the one seam both CrossTalk senders use for a
  ``name@machine`` target: the operator's own fleet machine first
  (session-control/1), else the co-member's machine (this path).

Confidentiality is the pair's: the org hello derives fresh channel keys and
every record inside is opaque to the relay. The body is not sealed to the
member's persona key on top of that: the receiving dashboard pastes the
text into a terminal in the clear, so a persona seal that the same process
must open first protects nothing the channel does not. Recorded on
auto-qrmlg.9; decision 1 of the design note is answered "neither" by it.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Awaitable, Callable

# The one peer session's records, codes and request (graph://9642ab99-bae
# T3); the codes are re-exported for this module's callers.
from tools.dashboard.session_control_client import (  # noqa: F401
    CONNECTOR_CALL_FAILED,
    CONNECTOR_REFUSED,
    NO_SUCH_SESSION,
    OP_FAILED,
    UNKNOWN_OP,
    ok,
    peer_request_streamed,
    refusal,
)

logger = logging.getLogger(__name__)

_HEX64 = re.compile(r"[0-9a-f]{64}")
#: Largest text a member send may paste.
MAX_SEND_BYTES = 256 * 1024

UNKNOWN_TARGET = "unknown-target"                   # no co-member roster row names that session on that machine
NO_CHANNEL = "no-crosstalk-channel"                 # a chat there has no live grant for this very session


# ── organizations and targets ──────────────────────────────────────────────


def genesis_of(slug: str) -> str | None:
    """The ledger genesis id of the organization *slug* holds, or None."""
    from tools.dashboard import org_sync_channels

    try:
        return org_sync_channels._genesis_id(slug)
    except Exception:
        return None


def slug_of(genesis: str) -> str | None:
    """The slug of the organization whose genesis is *genesis*, among the
    organizations this process holds a channel for."""
    from tools.dashboard import session_presence

    for sink in session_presence.org_sinks():
        if genesis_of(sink.org) == genesis:
            return sink.org
    return None


def resolve_target(name: str, machine: str, *, rows: list[dict] | None = None) -> dict | None:
    """The organization roster row for session *name* on *machine*, or None.

    *machine* is the machine label the roster shows (``name@machine``), a
    full machine_pub, or a unique machine_pub prefix (>= 8 hex). Exactly one
    row must match; a name two co-members both run on the same machine
    label cannot happen (the row key is machine_pub:tmux_name).
    """
    from tools.dashboard import session_presence

    rows = session_presence.org_status_rows() if rows is None else rows
    wanted = (name or "").strip()
    where = (machine or "").strip()
    if not wanted or not where:
        return None
    hits = []
    for row in rows:
        row_name, _, row_machine = str(row.get("tmux_name") or "").rpartition("@")
        if row_name != wanted:
            continue
        machine_pub = str(row.get("machine_pub") or "")
        if where == row_machine or where == machine_pub or (
                len(where) >= 8 and re.fullmatch(r"[0-9a-f]+", where) and machine_pub.startswith(where)):
            hits.append(row)
    if len(hits) != 1:
        return None
    row = hits[0]
    if not (_HEX64.fullmatch(str(row.get("persona_pub") or ""))
            and _HEX64.fullmatch(str(row.get("machine_pub") or ""))):
        return None
    return {"org": str(row["org"]), "persona_pub": str(row["persona_pub"]),
            "machine_pub": str(row["machine_pub"]), "tmux_name": wanted,
            "machine": str(row.get("machine") or row["machine_pub"][:12]),
            "reachable": bool(row.get("reachable"))}


# ── outbound ────────────────────────────────────────────────────────────────


async def request_streamed(target: dict, op: str, body: dict | None = None, *,
                           timeout: float = 15.0, request_body=None):
    """Like :func:`request`, for an op whose reply may stream (``api``):
    ``(record, rest)`` (session_control_client.peer_request_streamed)."""
    genesis = await asyncio.to_thread(genesis_of, target["org"])
    if genesis is None:
        return refusal(UNKNOWN_TARGET, f"no ledger for organization {target['org']!r}",
                       at="local"), None
    return await peer_request_streamed(target["org"], {
        "genesis": genesis, "persona_pub": target["persona_pub"],
        "machine_pub": target["machine_pub"], "op": op, "body": body or {},
        "timeout": timeout}, timeout=timeout + 10.0, request_body=request_body)


async def remote_crosstalk(name: str, machine: str, text: str, *,
                           from_session: str, from_label: str) -> dict:
    """Deliver a CrossTalk *text* to session *name* on another machine: the
    operator's own fleet machine when *machine* is one, else a co-member's
    machine. Either way the far machine's ``/api/crosstalk/send`` runs
    through the remote API (graph://9642ab99-bae T5a) and builds the envelope
    from who the handshake proved. A reply record, its result with
    ``queued`` when a chat there has to fetch it; a machine neither path knows
    is UNKNOWN_TARGET."""
    from tools.dashboard import remote_api, session_control_client

    machine_pub = await asyncio.to_thread(session_control_client.resolve_machine, machine)
    if machine_pub is not None:
        target = (remote_api.FLEET, machine_pub)
    else:
        member = await asyncio.to_thread(resolve_target, name, machine)
        if member is None:
            return refusal(UNKNOWN_TARGET,
                           f"{name}@{machine} is not a session of this fleet or of a co-member",
                           at="local")
        target = (remote_api.ORG, member)
    status, data, record = await remote_api.call_json(target, "POST", "/api/crosstalk/send", {
        "target": name, "message": text,
        "from_session": from_session, "from_label": from_label})
    if status is None:
        return record
    data = data if isinstance(data, dict) else {}
    if status == 200 and (data.get("delivered") or data.get("queued")):
        return ok(data)
    return refusal(str(data.get("refusal") or "crosstalk-failed"),
                   str(data.get("error") or status), at="peer")


# ── inbound ─────────────────────────────────────────────────────────────────

#: op name -> async handler(body, proved) -> reply record, where *proved*
#: is ``{"org": <genesis>, "persona_pub", "peer_machine_pub"}`` from the
#: org hello.
OpHandler = Callable[[dict, dict], Awaitable[dict]]
OPS: dict[str, OpHandler] = {}


def register_op(name: str, handler: OpHandler) -> None:
    """Register an inbound op. AUTHORIZATION RULE: decide on *proved* (the
    organization, persona and machine the org hello proved), never on a
    field of the body; and record the persona in the op's audit trail."""
    OPS[name] = handler


async def dispatch(op: str, body: dict, proved: dict, request_body=None) -> dict:
    handler = OPS.get(op)
    if handler is None:
        return refusal(UNKNOWN_OP, f"{op!r} is not a member-message op here")
    try:
        if request_body is not None:
            return await handler(body, proved, request_body=request_body)
        return await handler(body, proved)
    except Exception as exc:
        logger.warning("member-message op %s failed", op, exc_info=True)
        return refusal(OP_FAILED, f"{type(exc).__name__}: {exc}")


def member_label(org: str, persona_pub: str) -> str:
    """The display name the member chose for the organization, else the
    persona's first 12 hex."""
    from tools.dashboard import member_directory

    try:
        for row in member_directory.rows(org):
            if row.get("persona_pub") == persona_pub and row.get("display_name"):
                return attribute(row["display_name"], 80) or persona_pub[:12]
    except Exception:
        pass
    return persona_pub[:12]


def is_queued(reply: dict) -> bool:
    """Whether what was accepted waits for a chat to fetch it."""
    return bool(reply.get("ok") and (reply.get("result") or {}).get("queued"))


def attribute(value: object, limit: int = 200) -> str:
    """One envelope attribute value: control characters and newlines
    removed, quotes replaced, length capped. Every value that reaches an
    attribute passes through here, the member's own display name included
    (a chosen name must not break out of the attribute)."""
    text = "".join(ch for ch in str(value or "") if ch.isprintable())
    return text.replace('"', "'").strip()[:limit]


def render_member_envelope(*, claimed_session: str, label: str, org: str,
                           member: str, machine: str, text: str) -> str:
    """The CrossTalk block a member's message pastes as. ``from`` is the
    claimed sending session ADDRESSED AT THE MEMBER AND MACHINE THE ORG HELLO
    PROVED; the claim itself is shaped, never trusted for anything else."""
    from tools.graph.schemas.personal_session_presence import is_tmux_name

    claimed = claimed_session if is_tmux_name(claimed_session) else "unknown"
    label = attribute(label or claimed)
    member, org, machine = attribute(member, 80), attribute(org, 80), attribute(machine, 80)
    iso_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f'<crosstalk from="{claimed}@{member}"\n'
        f'           label="{label}"\n'
        f'           org="{org}" member="{member}" machine="{machine}"\n'
        f'           timestamp="{iso_now}">\n'
        f'{text}\n'
        f'</crosstalk>'
    )


async def answer(item: dict, request_body=None) -> dict:
    """Execute one request a co-member sent here, on WHAT THE ORG HELLO
    PROVED (organization genesis, persona, serving machine), never on a
    field of the body."""
    proved = {"org": str(item.get("org") or ""),
              "persona_pub": str(item.get("persona_pub") or ""),
              "peer_machine_pub": str(item.get("peer_machine_pub") or "")}
    return await dispatch(str(item.get("op")), item.get("body") or {}, proved, request_body)


def install(ops: dict[str, OpHandler]) -> None:
    """Register the server-owned *ops* and answer the organization
    connectors' requests with them (worker activation)."""
    for name, handler in ops.items():
        register_op(name, handler)
    from tools.dashboard import connector_link

    connector_link.register("member-message", answer)
