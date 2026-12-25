"""Deliver a CrossTalk message on behalf of a non-session participant.

A ChatGPT chat has no tmux pane and no session token; it is identified by the
minted handle on its ``mcp_sessions`` row (``ChatGPT-<datetime>``). The dashboard
— never the relay — performs delivery and stamps the source from that handle, so
attribution does not depend on which process or token launched the relay. That is
the fix for the wrong-source defect: the deliverer sets the source, and the
deliverer is the dashboard, which knows the true sender.

A message to a live tmux target is pasted and recorded ``delivered=1``; a message
to any non-live target (another chat's handle, an offline participant) is stored
``delivered=0`` for its owner to collect later. Both are one row in
``crosstalk_messages`` — the single store.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time

from tools.dashboard.dao import auth_db
from tools.dashboard.tmux_send import tmux_send
from tools.dashboard import tmux_route

logger = logging.getLogger(__name__)


#: The block's closing tag as a reader may take it: any case, blanks inside.
_CLOSES_CROSSTALK = re.compile(r"<\s*/\s*crosstalk\b", re.IGNORECASE)
CLOSES_BLOCK = "message must not contain </crosstalk>"


def closes_block(text: str) -> bool:
    """Whether *text* holds the closing tag of the block it is delivered in,
    unseen characters inside the tag included. Every way that puts somebody's
    text into a CrossTalk block asks this first."""
    return bool(_CLOSES_CROSSTALK.search("".join(ch for ch in text if ch.isprintable() or ch.isspace())))


def _tmux_session_exists(name: str) -> bool:
    """Whether text can be delivered into *name*: a pane here, or a microvm
    session whose host takes it through the forwarded send (auto-q92rg)."""
    return tmux_route.deliverable(name)


class NotKept(RuntimeError):
    """The message waits for its reader in our store, and the store refused it."""

    def __init__(self) -> None:
        super().__init__("The message was not sent: it couldn't be stored. Send it again.")


async def note_delivered(*row) -> None:
    """The log's line for a message that is with its reader already
    (:func:`auth_db.insert_message`'s arguments). If it can't be written, our
    own log says so. The sender is not told that the message failed: it didn't,
    and they would send it twice."""
    try:
        await asyncio.to_thread(auth_db.insert_message, *row)
    except Exception:  # noqa: BLE001 — the message is there
        logger.exception("crosstalk from %s to %s was delivered, but is missing in the message log",
                         row[0], row[2])


async def keep_for_reader(sender: str, label: str, target: str, message: str) -> None:
    """Store a message that its reader fetches. This row is the message, so a
    failure is one: :class:`NotKept`."""
    try:
        await asyncio.to_thread(
            auth_db.insert_message, sender, label, target, None, None, message, time.time(), 0)
    except sqlite3.Error as exc:
        logger.exception("crosstalk from %s to %s couldn't be stored", sender, target)
        raise NotKept from exc


def render_envelope(*, from_id: str, label: str, message: str,
                    source_id: str = "", turn: int | None = None,
                    harness: str = "chatgpt", model: str = "") -> str:
    """The CrossTalk block a target pane sees. `from_id` is the authoritative
    source — for a chat it is the minted handle, set by the dashboard, not the
    relay."""
    turn_str = str(turn) if turn is not None else ""
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return (f'<crosstalk from="{from_id}"\n'
            f'           label="{label}"\n'
            f'           source="{source_id}" turn="{turn_str}"\n'
            f'           harness="{harness}" model="{model}"\n'
            f'           timestamp="{ts}">\n'
            f'{message}\n</crosstalk>')


async def deliver_from_chat(handle: str, to: str, message: str) -> dict:
    """Deliver `message` to `to`, sourced from the chat `handle`.

    Live tmux target → paste the envelope (source stamped = handle) and record
    delivered=1. Non-live target → store delivered=0 (queued) for collection. The
    source is always `handle`, never the relay's launching identity.
    """
    # A session here is named without a machine; an address with one is never looked for here.
    gone = live = "@" not in to and _tmux_session_exists(to)
    if live:
        await tmux_send(to, render_envelope(from_id=handle, label=handle, message=message))
    elif "@" in to:
        # A session on another machine (``name@machine``): the operator's own
        # fleet machine, else a co-member's (auto-qrmlg.9). The far machine
        # renders the envelope from what its handshake proved.
        from tools.dashboard import member_message_client

        name, _, machine = to.rpartition("@")
        reply = await member_message_client.remote_crosstalk(
            name, machine, message, from_session=handle, from_label=handle)
        gone = bool(reply.get("ok"))            # a chat over there fetches it from there
        live = gone and not member_message_client.is_queued(reply)
    if gone:
        await note_delivered(handle, handle, to, None, None, message, time.time(), 1 if live else 0)
    else:
        await keep_for_reader(handle, handle, to, message)
    return {"delivered": live, "queued": not live}
