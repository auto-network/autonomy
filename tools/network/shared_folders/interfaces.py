"""The folder service's seam to the transfer layer (graph://0fba493b-78d v6,
component 5), and its adapter over ``tools.network.fleet_transfer``.

Snapshot and delta are ``tools.network.folderkit``, called directly.
Transfer -- RaptorQ objects between an organization's machines on the
fleet-sync channel, and the small request/reply that asks holders for "the
head, given my manifest" -- is ``tools.network.fleet_transfer`` (session
auto-1105-142824). :class:`FleetTransferAdapter` speaks it; the service
talks only to the :class:`Transfer` shape below, so tests can run several
machines in one process.

Requester side: ``ask_holders`` -> ``fetch`` (and ``offer`` when no holder
has this machine's index). Holder side: the service's ``answer`` returns a
:class:`HolderAnswer` naming a file; the adapter seeds it (a catch-up delta
with ``on_idle``, so it is deleted once no one pulls it) and hands the path
back to the transfer layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol


class TransferUnavailable(RuntimeError):
    """The transfer layer cannot run here now (fleet sync not armed, or
    this machine does not sync the organization)."""


@dataclass(frozen=True)
class DeltaRequest:
    """"Head ``to_manifest`` of the folder, given ``from_manifest``"."""

    org: str                       # the org's scope slug
    folder_id: str
    to_manifest: str
    from_manifest: str | None
    #: Set when the asker has offered its own manifest bundle because a
    #: holder lacked it: the holder fetches it by this name.
    from_bundle_object: str | None = None
    #: Not a request but the puller's report, after applying, that it has
    #: generation ``to_manifest`` now (v15): a holder at that generation
    #: records that another machine has it. Nothing is built or sent back.
    applied: bool = False


@dataclass(frozen=True)
class DeltaReply:
    """One machine's answer, as the asker sees it. ``kind`` is ``object``
    (with the object's name, the sha256 of its bytes, and size),
    ``need_manifest``, ``not_holder``, or ``ack`` (to an ``applied``
    report). ``reason`` is the transfer layer's, e.g. ``unreachable``."""

    machine: str
    kind: str
    object_id: str | None = None
    size: int = 0
    reason: str | None = None


@dataclass(frozen=True)
class HolderAnswer:
    """What this machine answers. For ``object``: the file to serve, and
    whether it is a catch-up delta (kept only while it is pulled: *on_idle*
    is called with its name 60 s after the last request for it)."""

    kind: str                      # object | need_manifest | not_holder | ack
    path: Path | None = None
    catch_up: bool = False
    on_idle: Callable[[str], Any] | None = None


@dataclass
class Progress:
    received_bytes: int
    total_bytes: int
    peers: int = 0
    rate: float | None = None       # bytes/s, when the transfer layer measures it
    eta: float | None = None        # seconds


Answer = Callable[[DeltaRequest, str], Awaitable[HolderAnswer]]


class Transfer(Protocol):
    def install(self, answer: Answer | None) -> None:
        """Answer other machines' requests with *answer* (None: stop)."""

    async def ask_holders(self, request: DeltaRequest, *,
                          progress: Callable[["Progress"], None] | None = None,
                          machines: list[str] | None = None) -> list[DeltaReply]:
        """Ask every reachable machine of the org, or only *machines*. Over
        the relay a catch-up is fetched inside the ask: *progress* sees it."""

    async def offer(self, path: Path, *, org: str) -> str:
        """Make a file of this machine's pullable; its name."""

    async def fetch(self, name: str, dest: Path, *, org: str,
                    on_progress: Callable[[Progress], None]) -> list[str]:
        """Pull *name* from every machine of *org* holding it into *dest*,
        verified; this machine then holds it until :meth:`unseed`. Returns
        the machines it was pulled from."""

    def unseed(self, name: str) -> None:
        ...


#: A catch-up delta is deleted this long after the last request for it
#: (operator decision, design note v9: a timeout only, no done message).
CATCH_UP_IDLE_S = 60.0

#: A holder's reason that means "send me your index" (fleet_transfer note).
NO_BASE = "no-base"
NOT_HOLDER = "not-holder"
#: The holder's reply to an ``applied`` report (it rides the reason: an
#: answer is a path to serve or a refusal, and a report needs neither).
ACK = "ack"


def parse_query(slug: str, query: dict) -> DeltaRequest | None:
    """Another machine's request, or None when it is not one. Every name in
    it becomes part of a file path on this machine, so each must be exactly
    what it claims: a folder id, and sha256 names in lowercase hex."""
    from tools.graph.schemas.shared_folder import valid_folder_id
    from tools.network.folderkit import is_sha

    folder, head = query.get("folder"), query.get("head")
    base, bundle = query.get("base") or None, query.get("base_bundle") or None
    if not (isinstance(folder, str) and valid_folder_id(folder) and is_sha(head)):
        return None
    if not (base is None or is_sha(base)) or not (bundle is None or is_sha(bundle)):
        return None
    return DeltaRequest(slug, folder, head, base, bundle, query.get("applied") is True)


class FleetTransferAdapter:
    """:class:`Transfer` over ``tools.network.fleet_transfer``."""

    def __init__(self, ft: Any = None):
        if ft is None:
            from tools.network import fleet_transfer as ft
        self.ft = ft

    # ── holder side ─────────────────────────────────────────────────────

    def install(self, answer: Answer | None) -> None:
        if answer is None:
            self.ft.set_answer(None)
            return
        ft = self.ft

        async def on_ask(genesis: str, query: dict, peer_machine_pub: str) -> str:
            slug = self._slug(genesis)
            if slug is None or not isinstance(query, dict):
                raise ft.Unavailable(NOT_HOLDER)
            request = parse_query(slug, query)
            if request is None:
                raise ft.Unavailable("bad-query")
            result = await answer(request, peer_machine_pub)
            if result.kind == "ack":
                raise ft.Unavailable(ACK)
            if result.kind != "object" or result.path is None:
                raise ft.Unavailable(NO_BASE if result.kind == "need_manifest" else NOT_HOLDER)
            if result.catch_up:
                # Seeded here so it can be cleaned up once no one pulls it;
                # the transfer layer does not hash it again.
                await ft.transfer.seed(str(result.path), org=genesis, on_idle=result.on_idle,
                                       idle_after=CATCH_UP_IDLE_S)
            return str(result.path)

        ft.set_answer(on_ask)

    def _slug(self, genesis: str) -> str | None:
        try:
            channels = self.ft._scheduler()._org_channels()
        except Exception:
            return None
        for slug, channel in channels.items():
            if getattr(channel, "org", None) == genesis:
                return slug
        return None

    # ── requester side ──────────────────────────────────────────────────

    async def ask_holders(self, request: DeltaRequest, *,
                          progress: Callable[[Progress], None] | None = None,
                          machines: list[str] | None = None) -> list[DeltaReply]:
        query = {"folder": request.folder_id, "head": request.to_manifest,
                 "base": request.from_manifest}
        if request.from_bundle_object:
            query["base_bundle"] = request.from_bundle_object
        if request.applied:
            query["applied"] = True
        kwargs: dict = {}
        if progress is not None:
            kwargs["progress"] = self._progress(progress)
        if machines is not None:
            kwargs["machines"] = list(machines)
        try:
            replies = await self.ft.ask_holders(query, org=request.org, **kwargs)
        except self.ft.TransferUnavailable as exc:
            raise TransferUnavailable(str(exc)) from exc
        out = []
        for machine, reply in sorted((replies or {}).items()):
            if isinstance(reply, dict) and reply.get("object"):
                out.append(DeltaReply(machine, "object", str(reply["object"]),
                                      int(reply.get("size") or 0)))
                continue
            reason = str((reply or {}).get("error") or "") if isinstance(reply, dict) else ""
            kind = ("need_manifest" if reason == NO_BASE
                    else "ack" if reason == ACK else "not_holder")
            out.append(DeltaReply(machine, kind, reason=reason or None))
        return out

    async def offer(self, path: Path, *, org: str) -> str:
        try:
            return await self.ft.offer(str(path), org=org)
        except self.ft.TransferUnavailable as exc:
            raise TransferUnavailable(str(exc)) from exc

    @staticmethod
    def _progress(on_progress: Callable[[Progress], None]):
        def progress(p) -> None:
            on_progress(Progress(int(p.done), int(p.total), int(p.peers),
                                 float(p.rate), p.eta))
        return progress

    async def fetch(self, name: str, dest: Path, *, org: str,
                    on_progress: Callable[[Progress], None]) -> list[str]:
        try:
            report = await self.ft.fetch(name, str(dest), org=org,
                                         progress=self._progress(on_progress))
        except self.ft.TransferUnavailable as exc:
            raise TransferUnavailable(str(exc)) from exc
        return list(getattr(report, "pulled_from", None) or [])

    def unseed(self, name: str) -> None:
        self.ft.unseed(name)
