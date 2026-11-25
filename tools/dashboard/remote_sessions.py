"""Live session events between the operator's fleet machines.

A machine's live events about the sessions it runs reach the operator's
other machines as ONE streamed remote-API call to its ``GET /api/events``
(graph://9642ab99-bae T5b), on the one peer connection to that machine:

* HOST side (:func:`project`, :func:`peer_events`): ``/api/events`` called by
  a fleet machine streams the events of this machine's own bus about the
  sessions it runs itself -- never a ``name@machine`` session a caller
  republished here, which would travel back where it came from -- on the
  topics a viewer shows (:data:`TOPICS`). The stream opens with the bus's
  cached registry, so a caller has the rows at once.
* CALLER side (:class:`RemoteEvents`): holds that stream to a machine exactly
  while the synced presence shows a live session of the operator there
  (connection lifecycle rule 6), reconnecting with backoff when it is lost.
  Each event is rewritten to ``name@machine_pub`` -- the machine's key, never
  its display name -- and republished on this machine's bus: registry rows
  as ``session:remote-rows``, worktree rows as ``session:remote-worktrees``,
  every other topic as itself. Which sessions
  exist is the presence Settings' to say (``GET /api/sessions/presence``);
  nothing here keeps a list of them.

A personal fleet has one persona -- the operator's root -- so a host serves
every session it runs to a fleet caller.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

from tools.dashboard import worktree_summary
from tools.dashboard.keyed_supervisor import KeyedTasks, reconnecting

logger = logging.getLogger(__name__)

#: The topics a viewer or card shows, and so the ones that cross.
TOPICS = ("session:registry", "session:messages", "session:ended",
          "session:turn_corrections", "session-contributions", "approval:pending",
          "approval:decided", "setting.changed", "resources", "worktrees")
#: The Settings set whose rows are a session's share and attachment tiles.
#: Its changes cross so a tile appears remotely. A row's key is a generated
#: uuid (the schema enforces it) and the change event names only the key, so
#: the host looks the row up and the event crosses carrying its session.
SHARE_SET_ID = "dashboard.session.upload"
REMOTE_ROWS_TOPIC = "session:remote-rows"
#: Per-session CPU/RAM/disk from another machine: {machine_pub, sessions:
#: {name@machine_pub: sample}}. Its own topic, because a ``resources`` event
#: is one machine's whole map and replaces what a card holds for it.
REMOTE_RESOURCES_TOPIC = "session:remote-resources"
#: Other machines' worktree rows, {machines: {machine_pub: rows}}, each row's
#: ``session_name`` addressed. Its own topic, because a ``worktrees`` event is
#: this machine's whole list, and every machine's rows ride in each event so
#: the bus's one cached event never hides another machine's.
REMOTE_WORKTREES_TOPIC = "session:remote-worktrees"
#: {machine_pub: connected}: whether each machine's event stream is live.
REMOTE_MACHINES_TOPIC = "session:remote-machines"
#: How often the caller re-reads presence to decide which streams to hold.
PRESENCE_POLL_S = 5.0


# ── host side ────────────────────────────────────────────────────────────────


def _remote(name) -> bool:
    """Whether *name* addresses a session another machine runs
    (``name@machine``): a caller republished it on this bus, and serving it
    would send it back where it came from -- each pass adding another
    ``@machine``, without end."""
    return not isinstance(name, str) or "@" in name


def _session_name(topic: str, data: dict):
    """The tmux name an event is about. A ``session:ended`` card's ``id`` is
    its graph source id (session_monitor.terminal_session_payload); the
    session it ends is ``tmux_session``. A share row's key starts with it."""
    if topic in ("session:messages", "session:turn_corrections", "session-contributions"):
        return data.get("session_id")
    if topic in ("approval:pending", "approval:decided"):
        return data.get("session")
    if topic == "setting.changed":
        # The session the host found for the share row (peer_events).
        return data.get("session") if data.get("set_id") == SHARE_SET_ID else None
    return data.get("tmux_session") or data.get("id")


def _share_session(key) -> str | None:
    """The session a share row of this machine belongs to: its payload's
    ``target_session``; None when there is no such row."""
    if not isinstance(key, str) or not key:
        return None
    from tools.graph import settings_ops

    try:
        members = settings_ops.read_set(SHARE_SET_ID, org="machine", peers=[],
                                        key_equals=key).members
    except Exception:
        logger.debug("remote sessions: share row %s unreadable", key, exc_info=True)
        return None
    payload = members[0].payload if members else None
    name = payload.get("target_session") if isinstance(payload, dict) else None
    return name if isinstance(name, str) and name else None


def project(topic: str, data):
    """What crosses for one event, or None to drop it: only events on
    :data:`TOPICS` about this machine's own sessions."""
    if topic not in TOPICS:
        return None
    if topic == "session:registry":
        if not isinstance(data, list):
            return None
        rows = [row for row in data
                if isinstance(row, dict) and not _remote(row.get("session_id"))]
        return rows if rows or not data else None
    if topic == "worktrees":
        # This machine's whole list, so an empty one crosses too: it clears.
        if not isinstance(data, list):
            return None
        return [row for row in data
                if isinstance(row, dict) and not _remote(row.get("session_name"))]
    if not isinstance(data, dict):
        return None
    if topic == "resources":
        # {tmux name: sample}: this machine's own sessions only.
        return {name: sample for name, sample in data.items() if not _remote(name)}
    return None if _remote(_session_name(topic, data)) else data


async def peer_events(queue, *, unsubscribe):
    """The SSE messages of ``/api/events`` for a fleet machine: this bus's
    events (from *queue*) as :func:`project` lets them cross, the cached
    registry first."""
    try:
        while True:
            topic, data, _seq = await queue.get()
            if (topic == "setting.changed" and isinstance(data, dict)
                    and data.get("set_id") == SHARE_SET_ID):
                data = {**data, "session": await asyncio.to_thread(
                    _share_session, data.get("key"))}
            payload = project(topic, data)
            if payload is not None:
                yield {"event": topic, "data": json.dumps(payload)}
    finally:
        unsubscribe(queue)


# ── caller side ──────────────────────────────────────────────────────────────


def _address(name: str, machine_pub: str) -> str:
    return f"{name}@{machine_pub}"


def addressed(topic: str, data, pub: str, machine: dict):
    """``(topic, data)`` to republish here for an event machine *pub* sent,
    its session named ``name@pub``; None when it names no session."""
    from tools.dashboard import remote_view

    if topic == "session:registry":
        if not isinstance(data, list):
            return None
        rows = []
        for row in data:
            if not isinstance(row, dict) or not row.get("session_id"):
                continue
            address = _address(row["session_id"], pub)
            rows.append({**row, **machine, "session_id": address,
                         **{k: address for k in ("tmux_session", "tmux_name")
                            if row.get(k) == row["session_id"]}})
        return REMOTE_ROWS_TOPIC, {"rows": rows}
    if topic == "worktrees":
        if not isinstance(data, list):
            return None
        # The summary every bus consumer reads, whatever a peer on older
        # code sends (worktree_summary): no commit lists or paths cross on.
        return REMOTE_WORKTREES_TOPIC, {"machine_pub": pub, "rows": [
            {**row, "session_name": _address(row["session_name"], pub)}
            for row in worktree_summary.summarize_rows(data)
            if row.get("session_name")]}
    if not isinstance(data, dict):
        return None
    if topic == "resources":
        return REMOTE_RESOURCES_TOPIC, {
            "machine_pub": pub,
            "sessions": {_address(name, pub): sample for name, sample in data.items()}}
    name = _session_name(topic, data)
    if not name:
        return None
    address = _address(name, pub)
    if topic == "session:messages":
        return topic, remote_view.rewrite_identity(data, address)
    if topic in ("session:turn_corrections", "session-contributions"):
        return topic, {**data, "session_id": address}
    if topic in ("approval:pending", "approval:decided"):
        return topic, {**data, "session": address}
    if topic == "setting.changed":
        return topic, {**data, "session": address}
    # session:ended: keyed by the tmux name, as presence and the forwarded
    # rows are; the card's own id keeps its shape around the address.
    out = {**data, **machine, "tmux_session": address}
    if isinstance(data.get("id"), str) and data["id"].endswith(name):
        out["id"] = data["id"][:-len(name)] + address
    return topic, out


def fold_latest(latest: dict, pub: str, topic: str, data, *, now: float) -> None:
    """Fold one republished event of machine *pub* into *latest*: per
    ``name@pub``, the newest activity, context tokens, last activity, graph
    source and topics its events carried. A registry is the machine's whole
    list and replaces what *latest* held for it; a message batch updates its
    one session; an ending drops it. Events only, so a status read needs no
    Settings write per turn and no walk of the bus's buffer."""
    suffix = f"@{pub}"
    if topic == REMOTE_ROWS_TOPIC:
        for address in [a for a in latest if a.endswith(suffix)]:
            del latest[address]
        for row in data.get("rows") or ():
            latest[row["session_id"]] = {
                "activity": row.get("attention") or row.get("activity_state"),
                "context_tokens": row.get("context_tokens"),
                "last_activity": row.get("last_activity"),
                "graph_source_id": row.get("graph_source_id"),
                "topics": row.get("topics"),
            }
    elif topic == "session:messages":
        entry = latest.setdefault(data.get("session_id"), {})
        if data.get("activity_state"):
            entry["activity"] = data["activity_state"]
        if data.get("context_tokens") is not None:
            entry["context_tokens"] = data["context_tokens"]
        if data.get("entries"):
            entry["last_activity"] = now
    elif topic == "session:ended":
        latest.pop(data.get("tmux_session"), None)


def forget_machine(latest: dict, pub: str) -> None:
    """Drop machine *pub*'s sessions from *latest*: its stream is gone, and a
    value nothing keeps fresh must not read as live."""
    suffix = f"@{pub}"
    for address in [a for a in latest if a.endswith(suffix)]:
        del latest[address]


class _Sse:
    """Server-sent event messages out of a byte stream, as they complete."""

    def __init__(self):
        self._buf = ""

    def feed(self, chunk: bytes):
        self._buf += chunk.decode("utf-8", "replace").replace("\r\n", "\n")
        while "\n\n" in self._buf:
            block, self._buf = self._buf.split("\n\n", 1)
            event, data = "message", []
            for line in block.split("\n"):
                if line.startswith(":"):
                    continue                    # a comment (keep-alive ping)
                field, _, value = line.partition(":")
                value = value[1:] if value.startswith(" ") else value
                if field == "event":
                    event = value
                elif field == "data":
                    data.append(value)
            if data:
                yield event, "\n".join(data)


class RemoteEvents:
    """This machine's streams of the operator's other machines' live events.

    One stream per machine, held exactly while presence shows a live session
    of the operator there (rule 6) and reopened with backoff when lost; its
    events are republished on *bus* addressed to the machine
    (:func:`addressed`)."""

    def __init__(self, bus, *, interval: float = PRESENCE_POLL_S):
        self._bus = bus
        self._interval = interval
        #: One stream task per wanted machine (keyed_supervisor).
        self._keyed = KeyedTasks(self.wanted, lambda pub, _value: self._hold(pub),
                                 interval=interval, on_drop=self._dropped,
                                 what="remote sessions")
        self._live: set[str] = set()
        #: When each machine's stream was lost (epoch), while it stays down:
        #: a VM session there is shown "<host> unreachable since t", never
        #: live (design §7; auto-2uxol.7).
        self._lost_at: dict[str, float] = {}
        #: ``on_live_change(machine_pub, live)``, called when a stream comes
        #: up or goes down (the dashboard re-sends its session registry).
        self.on_live_change = None
        self._names: dict[str, str] = {}
        #: The microvm hosts among the wanted machines, each with one live
        #: session on it, whose organization the host is called in (wanted()).
        self._hosts: dict[str, str] = {}
        #: The latest session rows each machine sent. Every remote-rows
        #: broadcast carries ALL of them: the bus keeps only a topic's last
        #: event for a page that opens later, and one machine's rows must not
        #: hide another's (SJC's cards came up half-empty on a fresh page).
        self._rows: dict[str, list] = {}
        #: The latest worktree rows each machine sent, for the same reason.
        self._worktrees: dict[str, list] = {}
        #: name@machine_pub -> the newest activity and tokens its events
        #: carried, for graph sessions --status (fold_latest).
        self._latest: dict[str, dict] = {}

    @property
    def _streams(self) -> dict[str, asyncio.Task]:
        return self._keyed.tasks

    def connected(self, machine_pub: str | None) -> bool:
        return machine_pub in self._live

    def unreachable_since(self, machine_pub: str | None) -> float | None:
        """When *machine_pub*'s stream was lost, while it is down; None when
        it is up or was never up here."""
        return None if machine_pub in self._live else self._lost_at.get(machine_pub)

    def all_rows(self) -> list:
        """Every machine's latest session rows, as one list.

        A machine's rows are the whole ``session:registry`` it last sent, and
        that event fires when sessions change, not when a session works, so a
        row's ``last_activity`` is as old as the last such event (live:
        2026-10-29, a session working this minute read 27 h). Message events
        keep :attr:`_latest` current, so each row is lifted to the newest
        ``last_activity`` the held streams carried for it. The stored snapshot
        itself is left as it arrived."""
        rows = []
        for held in self._rows.values():
            for row in held:
                seen = (self._latest.get(row.get("session_id")) or {}).get("last_activity")
                if isinstance(seen, (int, float)) and seen > (row.get("last_activity") or 0):
                    row = {**row, "last_activity": seen}
                rows.append(row)
        return rows

    def latest(self) -> dict[str, dict]:
        """``name@machine_pub`` -> the newest live detail the held streams
        carried for it (:func:`fold_latest`)."""
        return {address: dict(entry) for address, entry in self._latest.items()}

    def start(self) -> None:
        self._keyed.start()

    async def stop(self) -> None:
        await self._keyed.stop()

    def wanted(self) -> set[str]:
        """The machines presence shows a live session of the operator on,
        other than this one, and the host of every live microvm session
        whose record is here: its events are that session's liveness
        (microvm_lifecycle)."""
        from tools.dashboard import fleet_machines, session_presence
        from tools.dashboard.dao import dashboard_db

        local, roster, names, _last = fleet_machines._context()
        self._names = {pub: fleet_machines._label(pub, roster, names) for pub in roster}
        here = local.machine_pub if local else None
        hosts = {pub for pub in dashboard_db.live_microvm_hosts() if pub != here}
        # A host is reached in its organization by its serving key there, a
        # presence machine over the personal fleet (auto-yhsbs.7). A serving
        # key is a host's in one organization: any live session on it names
        # that organization.
        self._hosts = {pub: (dashboard_db.live_microvm_sessions(pub) or [""])[0] for pub in hosts}
        return hosts | {row["machine_pub"] for row in session_presence.read_presence()
                        if not row.get("local") and row.get("machine_pub") not in (None, here)}

    async def once(self) -> set[str]:
        """Hold a stream to every wanted machine and none other."""
        return await self._keyed.once()

    def _dropped(self, pub: str) -> None:
        self._worktrees.pop(pub, None)
        self._set_live(pub, False)
        forget_machine(self._latest, pub)

    def _set_live(self, pub: str, live: bool) -> None:
        if (pub in self._live) == live:
            return
        if live:
            self._live.add(pub)
            self._lost_at.pop(pub, None)
        else:
            self._live.discard(pub)
            self._lost_at[pub] = time.time()
        self._bus.broadcast_sync(REMOTE_MACHINES_TOPIC,
                                 {p: p in self._live for p in {*self._streams, pub}})
        if self.on_live_change is not None:
            try:
                self.on_live_change(pub, live)
            except Exception:
                logger.warning("remote sessions: live-change hook failed for %s", pub[:12],
                               exc_info=True)

    async def _hold(self, pub: str) -> None:
        """Stream machine *pub*'s events until cancelled, reopening with
        backoff whenever the stream ends or is refused."""
        await reconnecting(lambda: self._attempt(pub))

    async def _attempt(self, pub: str) -> bool:
        """One stream of *pub*'s events; True when it was open."""
        from tools.dashboard import remote_api

        target = (await remote_api.host_target(pub, self._hosts[pub]) if pub in self._hosts
                  else (remote_api.FLEET, pub))
        record, pieces = await remote_api.call(
            target, "GET", "/api/events",
            headers={"accept": "text/event-stream"})
        if not (record.get("ok") and pieces is not None):
            logger.info("remote sessions: no event stream from %s: %s %s",
                        self._names.get(pub, pub[:12]), record.get("refusal"),
                        record.get("detail", ""))
            return False
        try:
            await self._stream(pub, pieces)
            why = "ended"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # The peer connection was lost under it (lifecycle rule 7).
            why = f"lost: {getattr(exc, 'refusal', None) or type(exc).__name__}"
        finally:
            await pieces.cancel()
            self._worktrees.pop(pub, None)
            self._set_live(pub, False)
            forget_machine(self._latest, pub)
        logger.info("remote sessions: the event stream from %s %s",
                    self._names.get(pub, pub[:12]), why)
        return True

    async def _stream(self, pub: str, pieces) -> None:
        from tools.dashboard import microvm_lifecycle

        self._set_live(pub, True)
        # Whatever a microvm host reported while its stream was down.
        asyncio.get_running_loop().create_task(microvm_lifecycle.on_connected(pub))
        # Shared-folder leases held for that host's microVM sessions are
        # granted again there (a host that restarted lost the writers' copies).
        try:
            from tools.dashboard import shared_folder_host
            lease_host = shared_folder_host.host()
            if lease_host is not None:
                lease_host.on_host_connected(pub)
        except Exception:
            logger.warning("shared-folder re-grant on %s failed to start", pub[:12], exc_info=True)
        machine = {"machine": self._names.get(pub, pub[:12]), "machine_pub": pub,
                   "machine_reachable": True}
        sse = _Sse()
        async for chunk, _end in pieces:
            for topic, raw in sse.feed(chunk):
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                if topic in microvm_lifecycle.TOPICS:
                    # A session whose record is HERE: its lifecycle, never a
                    # name@host row on the bus.
                    try:
                        await microvm_lifecycle.on_event(pub, topic, data)
                    except Exception:
                        logger.warning("remote sessions: %s from %s not applied",
                                       topic, pub[:12], exc_info=True)
                    continue
                out = addressed(topic, data, pub, machine)
                if out is None:
                    continue
                fold_latest(self._latest, pub, out[0], out[1], now=time.time())
                if out[0] == REMOTE_ROWS_TOPIC:
                    self._rows[pub] = out[1]["rows"]
                    out = (REMOTE_ROWS_TOPIC, {"rows": self.all_rows()})
                elif out[0] == REMOTE_WORKTREES_TOPIC:
                    if self._worktrees.get(pub) == out[1]["rows"]:
                        continue                # this machine's rows did not change
                    self._worktrees[pub] = out[1]["rows"]
                    out = (REMOTE_WORKTREES_TOPIC, {"machines": dict(self._worktrees)})
                await self._bus.broadcast(out[0], out[1], dedup=False)
