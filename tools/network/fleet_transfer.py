"""Shared-folder objects over the fleet-sync channel (RaptorQ, swarmkit).

Design of record graph://0fba493b-78d v5 §5: a delta object is a file on
disk named by the sha256 of its bytes; every machine that holds it serves
it, a puller fetches from all of them at once, and a puller that finishes
becomes a holder. This module puts ``swarmkit.fountain_file`` on the
channel fleet sync already authenticates — no new listener, no new
handshake, no new discovery.

**Serving.** ``FleetSyncScheduler._handle`` hands every ``fountain.*`` op
to :func:`serve`. One machine-wide :class:`FileRegistry` backs it, its
records under ``<data root>/transfer/objects`` so the process that owns
the inbound listener (the connector, by default) serves what the
dashboard's folder service seeded. Access follows the admission:

- a machine of the operator's own fleet (personal roster) may fetch any
  object this machine holds — the operator's machines sync every org they
  belong to over the personal path (``_org_peer_candidates`` excludes them
  from org rounds);
- a co-member's machine (org hello) may fetch only objects seeded for
  that organization.

**Asking.** ``fountain.ask`` carries the folder service's "head, given my
manifest". The process with an answer callback (:func:`set_answer`, the
dashboard's folder service) answers it; a process without one (the
connector) forwards it to the dashboard over the local stream, capability
``fountain-ask``.

**Dialing.** :func:`holder_links` opens this organization's machines with
``fleet_sync_scheduler.open_peer_channel``, the function fleet sync's own
pulls use: personal-roster machines with the personal authenticator,
co-member machines with the org's, over their direct addresses (LAN,
tailnet, public). A link's ``path`` is ``lan`` for a private address and
``direct`` otherwise.

**Relay fallback** (design v14). Direct first; only when no direct holder
answers, :func:`ask_holders` and :func:`fetch` take the same decision:
machines one at a time through ``FleetSyncScheduler._relay_fallback``
(its hold, peer controller and operation id) with a ``job`` body. The
dashboard's delegate sends the connector ``fleet-relay-fetch``, which runs
the existing delegated relay job with body ``fetch-object``
(:func:`relay_object_job`): ask the holder and/or fetch the object over
that operation's one relay channel (window 1). The first machine that
answers with an object wins. Direct and relay never mix in one transfer.

Records name machine-local files and are never replicated.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from tools.network.idkit import canonical_json
from tools.network.swarmkit.fetch import ChannelLink
from tools.network.swarmkit.fountain import FountainStore
from tools.network.swarmkit.fountain_file import (
    DEFAULT_WINDOW,
    FileProgress,
    FileRegistry,
    FileReport,
    NoHolderError,
    Unavailable,
    ask as _ask,
    fetch_object,
    transfer_handler,
)
from tools.network.swarmkit.fountain_protocol import FOUNTAIN_PROTOCOL_VERSION
from tools.network.swarmkit.protocol import _err, _valid_artifact

logger = logging.getLogger(__name__)

ASK_CAPABILITY = "fountain-ask"
ASK_TIMEOUT_S = 600.0        # an answer may build a delta from a large folder
DIAL_TIMEOUT_S = 3.0
IDLE_AFTER_S = 60.0          # on_idle: no request for this long. Operator decision
                             # (design v9): catch-up deltas go 60 s after the last
                             # request; a timeout only, no "done" message.
IDLE_CHECK_S = 5.0

#: async answer(org_genesis, query, peer_machine_pub) -> path; raise Unavailable
Answer = Callable[[str, dict, str], Awaitable[str]]


class TransferUnavailable(RuntimeError):
    """Fleet sync is not armed in this process, or the org is unknown."""


def _default_root() -> str:
    from tools.data_paths import DATA_ROOT
    return str(DATA_ROOT / "transfer" / "objects")


class FleetTransfer:
    """This process's transfer state: one registry, one store, one handler."""

    def __init__(self, root: Optional[str] = None):
        self._root = root
        self._registry: Optional[FileRegistry] = None
        self._handler = None
        self._answer: Optional[Answer] = None
        self._idle: Dict[str, asyncio.Task] = {}

    @property
    def registry(self) -> FileRegistry:
        if self._registry is None:
            self._registry = FileRegistry(FountainStore(),
                                          root=self._root or _default_root())
            self._handler = transfer_handler(self._registry)
        return self._registry

    @property
    def handler(self):
        self.registry
        return self._handler

    # ── serving ──────────────────────────────────────────────────────

    def _allowed(self, name: Optional[str], admitted_org: Optional[str]) -> bool:
        if name is None:
            return False
        if admitted_org is None:          # the operator's own fleet
            return True
        attrs = self.registry.attrs(name) or {}
        return attrs.get("org") == admitted_org

    async def serve(self, message: bytes, *, peer_pub: str,
                    admitted_org: Optional[str]) -> bytes:
        """Answer one ``fountain.*`` request from *peer_pub*."""
        try:
            request = json.loads(message)
        except (ValueError, UnicodeDecodeError):
            return _err("bad-request")
        if not isinstance(request, dict):
            return _err("bad-request")
        op = request.get("op")
        registry = self.registry
        if op in ("fountain.manifest", "fountain.symbols"):
            artifact = request.get("artifact")
            if not _valid_artifact(artifact):
                return _err("bad-artifact")
            owner = registry.segment_owner(artifact)
            if not self._allowed(owner, admitted_org):
                return _err("unknown-artifact")
            registry.note_served(owner)
            return await self.handler("fleet", message)
        if op == "fountain.file":
            name = request.get("object")
            if not _valid_artifact(name) or not self._allowed(
                    name if registry.manifest(name) else None, admitted_org):
                return _err("unknown-object")
            registry.note_served(name)
            return await self.handler("fleet", message)
        if op == "fountain.ask":
            if request.get("v") != FOUNTAIN_PROTOCOL_VERSION:
                return _err("bad-version")
            query = request.get("query")
            if not isinstance(query, dict):
                return _err("bad-query")
            return canonical_json(await self._ask_here(
                query, peer_pub=peer_pub, admitted_org=admitted_org))
        return _err("bad-request")

    async def _ask_here(self, query: dict, *, peer_pub: str,
                        admitted_org: Optional[str]) -> dict:
        org = admitted_org or query.get("org")
        if not isinstance(org, str) or not org:
            return {"v": 1, "ok": False, "error": "no-org"}
        if self._answer is not None:
            return await answer_locally(self, org, query, peer_pub)
        reply = await _forward_to_dashboard(org, query, peer_pub)
        if reply.get("ok") is True:
            self.registry.refresh(force=True)
        return reply

    # ── folder-service side ──────────────────────────────────────────

    def set_answer(self, answer: Optional[Answer], *, link: bool = True) -> None:
        """Install the folder service's answer callback in this process.

        With *link*, also answer the connector's forwarded asks (the
        dashboard's end of the local stream).
        """
        self._answer = answer
        if answer is not None and link:
            from tools.dashboard import connector_link

            async def forwarded(request: dict) -> dict:
                return await answer_locally(
                    self, str(request.get("org") or ""),
                    request.get("query") or {},
                    str(request.get("peer_machine_pub") or ""))

            connector_link.register(ASK_CAPABILITY, forwarded)

    async def seed(self, path: str, *, org: str, manifest: Optional[dict] = None,
                   on_idle: Optional[Callable[[str], Any]] = None,
                   idle_after: float = IDLE_AFTER_S) -> str:
        """Hold *path* for organization *org* (genesis id); returns its name.

        Hashes the file once, off the event loop. *on_idle(name)* runs
        once no machine has requested the object for *idle_after*
        seconds (counted from the seed when nobody ever asks), whichever
        process served it; the object stays held — unseed it there.
        """
        name = await asyncio.to_thread(
            self.registry.seed, path, manifest=manifest, attrs={"org": org})
        if on_idle is not None:
            self._watch_idle(name, on_idle, idle_after)
        return name

    def _watch_idle(self, name: str, on_idle, idle_after: float) -> None:
        import time as _time

        old = self._idle.pop(name, None)
        if old is not None:
            old.cancel()
        seeded = _time.time()

        async def watch() -> None:
            registry = self.registry
            while registry.holds(name):
                last = max(seeded, registry.last_served(name) or 0.0)
                wait = last + idle_after - _time.time()
                if wait <= 0:
                    self._idle.pop(name, None)
                    result = on_idle(name)
                    if asyncio.iscoroutine(result):
                        await result
                    return
                await asyncio.sleep(min(wait, IDLE_CHECK_S) + 0.01)
            self._idle.pop(name, None)

        self._idle[name] = asyncio.get_running_loop().create_task(watch())

    def unseed(self, name: str) -> None:
        task = self._idle.pop(name, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        self.registry.unseed(name)


async def answer_locally(transfer: FleetTransfer, org: str, query: dict,
                         peer_pub: str) -> dict:
    """Run the answer callback and seed what it names."""
    if transfer._answer is None:
        return {"v": 1, "ok": False, "error": "unavailable"}
    try:
        path = await transfer._answer(org, query, peer_pub)
    except Unavailable as exc:
        return {"v": 1, "ok": False, "error": str(exc)[:200] or "unavailable"}
    except Exception:
        logger.warning("fountain.ask answer failed", exc_info=True)
        return {"v": 1, "ok": False, "error": "answer-failed"}
    registry = transfer.registry
    name = await asyncio.to_thread(registry.seed, path, attrs={"org": org})
    return {"v": 1, "ok": True, "object": name,
            "size": registry.manifest(name)["size"]}


async def _forward_to_dashboard(org: str, query: dict, peer_pub: str) -> dict:
    """The connector's end: hand the ask to the dashboard's folder service."""
    try:
        from tools.network.session_control import dashboard
    except Exception:
        return {"v": 1, "ok": False, "error": "unavailable"}
    reply = await dashboard.call(ASK_CAPABILITY, {
        "org": org, "query": query, "peer_machine_pub": peer_pub,
    }, ASK_TIMEOUT_S)
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        return {"v": 1, "ok": False, "error": "unavailable"}
    if not _valid_artifact(reply.get("object")) or not isinstance(reply.get("size"), int):
        return {"v": 1, "ok": False, "error": "unavailable"}
    return {"v": 1, "ok": True, "object": reply["object"], "size": reply["size"]}


#: This process's transfer.
transfer = FleetTransfer()


async def serve(message: bytes, *, peer_pub: str,
                admitted_org: Optional[str]) -> bytes:
    """The scheduler's entry point for ``fountain.*`` ops."""
    return await transfer.serve(message, peer_pub=peer_pub,
                                admitted_org=admitted_org)


# ── dialing ─────────────────────────────────────────────────────────────


def path_kind(address: str) -> str:
    """``lan`` for a private address, ``direct`` for tailnet/public/named."""
    from tools.network.fleet_direct_config import path_class

    return "lan" if path_class(address) in ("private", "loopback") else "direct"


#: What :func:`_scheduler` reads when no scheduler is passed: an object
#: whose ``scheduler`` attribute is this process's fleet-sync scheduler.
#: None means the dashboard's service; the host service installs its own
#: (tools/fleet/hostsvc/fleet_runtime.py, graph://e76eed17-f80 §8.1.1).
_holder = None


def install_holder(holder) -> None:
    """Read this process's scheduler from *holder* (None: the dashboard's)."""
    global _holder
    _holder = holder


def _scheduler(scheduler=None):
    if scheduler is not None:
        return scheduler
    holder = _holder
    if holder is None:
        from tools.network.fleet_sync_scheduler import dashboard_fleet_sync_service

        holder = dashboard_fleet_sync_service
    current = holder.scheduler
    if current is None:
        raise TransferUnavailable("fleet sync is not armed in this process")
    return current


def org_genesis(org: str, scheduler=None) -> str:
    """An org scope slug's genesis id (what admissions and records carry)."""
    channel = _scheduler(scheduler)._org_channels().get(org)
    if channel is None:
        raise TransferUnavailable(f"this machine does not sync organization {org!r}")
    return channel.org


def holder_candidates(org: str, scheduler=None) -> List[Tuple[str, Any, Tuple[str, ...]]]:
    """``[(machine_pub, authenticator, addresses)]`` for *org*'s machines
    with a direct address: the personal roster's (the operator's own) and
    the org's co-members."""
    return [(m, auth, found) for m, auth, found, _ in _machines(org, scheduler)
            if found]


def _machines(org: str, scheduler=None) -> List[Tuple[str, Any, Tuple[str, ...], Any]]:
    """Every machine of *org* this one knows, direct address or not:
    ``(machine_pub, authenticator, addresses, org_channel)`` — org_channel
    None for the operator's own machines (personal path)."""
    from tools.network.fleet_roster import resolve

    scheduler = _scheduler(scheduler)
    me = scheduler.authenticator.machine_pub
    out: Dict[str, Tuple[str, Any, Tuple[str, ...], Any]] = {}
    try:
        if scheduler.config.personal_root_pub is None:
            active, addresses = {}, {}      # an org-only scheduler: no personal fleet
        else:
            active = resolve(scheduler._roster_snapshot,
                             anchor_root_pub=scheduler.config.personal_root_pub)
            addresses = scheduler.config.peer_addresses()
    except Exception:
        logger.warning("fleet transfer: personal peers unreadable", exc_info=True)
        active, addresses = {}, {}
    for machine in sorted(active):
        if machine != me:
            out[machine] = (machine, scheduler.authenticator,
                            tuple(addresses.get(machine) or ()), None)
    channel = scheduler._org_channels().get(org)
    if channel is not None:
        try:
            peers = scheduler._org_peer_candidates({org: channel}).get(org, {})
        except Exception:
            logger.warning("fleet transfer: org peers unreadable", exc_info=True)
            peers = {}
        slots = getattr(scheduler, "_org_relay_locators", {}).get(org, {})
        for machine in sorted(set(peers) | set(slots)):
            if machine != me and machine not in out:
                out[machine] = (machine, channel, tuple(peers.get(machine) or ()),
                                channel)
        # The organization's hosts hold its shared folders too, and after a
        # microVM session's commit the new delta is on its host first. They
        # are asked as holders here and nowhere else: organization sync
        # still never pulls from a host (scheduler._co_member).
        hosts = getattr(scheduler, "_org_host_locators", {}).get(org, {})
        for machine in sorted(hosts):
            if machine != me and machine not in out:
                out[machine] = (machine, channel, (), channel)
    return list(out.values())


_last_good: Dict[str, str] = {}


async def holder_links(org: str, *, scheduler=None,
                       timeout: float = DIAL_TIMEOUT_S,
                       machines: Optional[Sequence[str]] = None) -> List[tuple]:
    """``[(machine_pub, link)]`` to every machine of *org* reachable directly.

    Each is opened with ``fleet_sync_scheduler.open_peer_channel``, the
    one function fleet sync's own pulls open a peer with. Every candidate
    (or only those in *machines*) is dialed; whether it holds an object is
    the object request's question, not this one's.
    """
    wanted = set(machines) if machines is not None else None
    from tools.network.fleet_sync_scheduler import open_peer_channel

    async def one(machine, auth, addresses):
        ordered = list(addresses)
        good = _last_good.get(machine)
        if good in ordered:
            ordered.remove(good)
            ordered.insert(0, good)
        org_channel = auth if auth is not _scheduler(scheduler).authenticator else None
        opened = await open_peer_channel(
            machine, ordered, authenticator=auth, timeout=timeout,
            org_channel=org_channel,
        )
        if opened.channel is None:
            return None
        _last_good[machine] = opened.address
        return machine, ChannelLink(opened.channel, path_kind(opened.address))

    dialed = await asyncio.gather(*(
        one(machine, auth, addresses)
        for machine, auth, addresses in holder_candidates(org, scheduler)
        if wanted is None or machine in wanted
    ), return_exceptions=True)
    return [pair for pair in dialed if isinstance(pair, tuple)]


# ── relay: one holder, one operation, one channel ───────────────────────


def _incoming_dir() -> str:
    root = transfer.registry.root or _default_root()
    path = os.path.join(os.path.dirname(root.rstrip(os.sep)), "incoming")
    os.makedirs(path, exist_ok=True)
    return path


async def relay_object_job(scheduler, connector, peer_machine_pub: str, *,
                           org_channel, relay_slot, operation_id: str,
                           args: dict, job: dict) -> None:
    """The connector's "fetch object" body of a delegated relay job.

    Opens this operation's one relay channel with ``open_peer_channel``,
    asks the holder (``args["query"]``, the folder service's "head, given
    my manifest") when there is a query, and fetches the object it names
    (or ``args["object"]``) over the SAME channel into ``args["dest"]``
    (default: this machine's incoming directory). One channel per
    operation is the relay's arbitration, so the fetch window is 1. The
    result is seeded in this machine's shared records; the dashboard
    reads ``job["progress"]`` and ``job["result"]`` through
    ``relay_pull_status``.
    """
    from tools.network.fleet_sync_scheduler import open_peer_channel

    opened = await open_peer_channel(
        peer_machine_pub, (),
        authenticator=org_channel if org_channel is not None else scheduler.authenticator,
        timeout=scheduler.config.connect_timeout,
        org_channel=org_channel, relay_slot=relay_slot,
        relay_connector=connector, relay_operation_id=operation_id,
    )
    link = ChannelLink(opened.channel, "relay")
    try:
        name = args.get("object")
        if args.get("query") is not None:
            reply = (await _ask([(peer_machine_pub, link)], dict(args["query"])))[
                peer_machine_pub]
            if "object" not in reply:
                job["result"] = {"error": reply.get("error", "unavailable")}
                return
            name = reply["object"]
        if not _valid_artifact(name):
            job["result"] = {"error": "no-object"}
            return
        registry = transfer.registry
        if registry.holds(name):
            job["result"] = {"object": name, "size": registry.manifest(name)["size"],
                             "path": registry.path(name)}
            return
        dest = args.get("dest") or os.path.join(_incoming_dir(), name)
        used = []

        async def dial():
            if used:
                return []
            used.append(True)
            return [(peer_machine_pub, link)]

        def note(p: FileProgress) -> None:
            job["progress"] = {"object": name, "done": p.done, "total": p.total,
                               "segments_done": p.segments_done,
                               "segments": p.segments}

        report = await fetch_object(
            name, dest, dial, registry=registry,
            attrs={"org": args.get("org"), "pulled_from": [peer_machine_pub]},
            window=1, progress=note,
        )
        job["result"] = {"object": name, "size": report.size, "path": dest}
    finally:
        with contextlib.suppress(Exception):
            await link.close()


async def _via_relay(org: str, scheduler, job: dict, on_progress=None,
                     machines: Optional[Sequence[str]] = None):
    """Try *org*'s machines one at a time through fleet sync's relay
    fallback (hold, peer controller, operation id); stop at the first whose
    job result names an object. Returns ``(winner, tried)``: the winning
    ``(machine, result)`` or None, and every machine's result in order."""
    scheduler = _scheduler(scheduler)
    tried: List[Tuple[str, dict]] = []
    wanted = set(machines) if machines is not None else None
    for machine, _auth, _addresses, org_channel in _machines(org, scheduler):
        if wanted is not None and machine not in wanted:
            continue
        outcome = await scheduler._relay_fallback(
            machine, org, None, org_channel=org_channel,
            job=job, on_progress=on_progress,
        )
        result = outcome.get("result") if isinstance(outcome, Mapping) else None
        if not isinstance(result, Mapping):
            continue                      # no relay path to this machine now
        tried.append((machine, dict(result)))
        if _valid_artifact(result.get("object")):
            return (machine, dict(result)), tried
    return None, tried


# ── the calls the folder service makes ──────────────────────────────────


async def seed(path: str, *, org: str, scheduler=None,
               manifest: Optional[dict] = None,
               on_idle: Optional[Callable[[str], Any]] = None,
               idle_after: float = IDLE_AFTER_S) -> str:
    """Hold the file at *path* for org scope *org*; returns its name (the
    sha256 of its bytes). *on_idle(name)* runs once no machine has pulled
    it for *idle_after* seconds."""
    return await transfer.seed(path, org=org_genesis(org, scheduler),
                               manifest=manifest, on_idle=on_idle,
                               idle_after=idle_after)


async def offer(path: str, *, org: str, scheduler=None,
                on_idle: Optional[Callable[[str], Any]] = None,
                idle_after: float = IDLE_AFTER_S) -> str:
    """Make a file of this machine's available for holders to pull — the
    lagging machine providing its own index when no holder has it
    (design v5, "Delta objects and indexes"). The same as :func:`seed`:
    holders fetch it by the returned name with :func:`fetch`, which
    dials every machine of the org, this one included."""
    return await seed(path, org=org, scheduler=scheduler,
                      on_idle=on_idle, idle_after=idle_after)


def unseed(name: str) -> None:
    transfer.unseed(name)


def set_answer(answer: Optional[Answer]) -> None:
    """The folder service's "head, given my manifest" handler."""
    transfer.set_answer(answer)


async def ask_holders(query: dict, *, org: str, scheduler=None,
                      progress: Optional[Callable[[FileProgress], None]] = None,
                      machines: Optional[Sequence[str]] = None,
                      ) -> Dict[str, dict]:
    """Send *query* to every machine of *org* reachable directly — or only
    to *machines* (e.g. the ones a fetch pulled from, ``FileReport.pulled_from``).

    ``{machine_pub: {"object", "size"} | {"error": reason}}``.

    Direct first; when no direct holder answers with an object, the relay
    (design v14 "Relay fallback": ask_holders and fetch, identical
    decision): machines are asked one at a time over the relay and the
    first that answers wins. A relay answer is fetched on that same
    operation's channel at once — the relay grants one channel per
    operation — so its reply carries ``"path": "relay"`` and the object
    is already held here; :func:`fetch` then only moves it into place.
    *progress* sees that relay fetch.
    """
    genesis = org_genesis(org, scheduler)
    query = dict(query, org=genesis)
    links = await holder_links(org, scheduler=scheduler, machines=machines)
    try:
        replies = await _ask(links, query)
    finally:
        for _, link in links:
            with contextlib.suppress(Exception):
                await link.close()
    if any("object" in reply for reply in replies.values()):
        return replies
    _, tried = await _via_relay(org, scheduler, {"org": genesis, "query": query},
                                _relay_progress(progress), machines=machines)
    for machine, result in tried:
        if _valid_artifact(result.get("object")):
            replies[machine] = {"object": result["object"], "size": result["size"],
                                "path": "relay"}
        else:
            replies[machine] = {"error": result.get("error") or "unavailable",
                                "path": "relay"}
    return replies


def _relay_progress(progress):
    if progress is None:
        return None
    state: Dict[str, FileProgress] = {}

    def on_status(p: dict) -> None:
        name = p.get("object") or ""
        current = state.get(name)
        if current is None:
            current = state[name] = FileProgress(name, int(p.get("total") or 0))
        current.done = max(current.done, int(p.get("done") or 0))
        current.segments = int(p.get("segments") or 0)
        current.segments_done = int(p.get("segments_done") or 0)
        current.sources = {"relay": {"bytes": current.done, "path": "relay"}}
        progress(current)

    return on_status


async def fetch(name: str, dest: str, *, org: str, scheduler=None,
                progress: Optional[Callable[[FileProgress], None]] = None,
                window: int = DEFAULT_WINDOW) -> FileReport:
    """Pull object *name* from every machine of *org* holding it into *dest*.

    This machine serves what it has while pulling and holds the result.
    Direct first, from every direct holder at once; only when no direct
    holder has it, the relay, one holder at a time (never both in one
    transfer). An object a relay ask already fetched is moved into place.
    """
    import time as _time

    genesis = org_genesis(org, scheduler)
    registry = transfer.registry
    started = _time.monotonic()
    held = registry.path(name) if registry.holds(name) else None
    if held is not None and os.path.dirname(held) == _incoming_dir():
        import shutil

        manifest = registry.manifest(name)
        sources = list((registry.attrs(name) or {}).get("pulled_from") or ())
        registry.unseed(name)
        shutil.move(held, dest)          # a rename unless dest is another device
        registry.seed(dest, manifest=manifest, attrs={"org": genesis})
        report = FileReport(name, dest, manifest["size"], 0.0,
                            len(manifest["segments"]))
        for machine in sources:
            report.symbols_from[machine] = len(manifest["segments"])
        return report
    try:
        return await fetch_object(
            name, dest, lambda: holder_links(org, scheduler=scheduler),
            registry=registry, attrs={"org": genesis},
            window=window, progress=progress,
        )
    except NoHolderError as direct_error:
        winner, _ = await _via_relay(
            org, scheduler, {"org": genesis, "object": name, "dest": dest},
            _relay_progress(progress))
        if winner is None:
            raise direct_error
        registry.refresh(force=True)
        manifest = registry.manifest(name) or {}
        report = FileReport(name, dest, winner[1]["size"],
                            _time.monotonic() - started,
                            len(manifest.get("segments") or ()))
        report.symbols_from[winner[0]] = len(manifest.get("segments") or ()) or 1
        return report


__all__ = [
    "ASK_CAPABILITY",
    "FleetTransfer",
    "TransferUnavailable",
    "Unavailable",
    "ask_holders",
    "fetch",
    "holder_candidates",
    "holder_links",
    "offer",
    "path_kind",
    "relay_object_job",
    "seed",
    "serve",
    "set_answer",
    "transfer",
    "unseed",
]
