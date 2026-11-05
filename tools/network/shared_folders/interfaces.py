"""What the folder service calls in the transfer layer, which it does not
own (graph://0fba493b-78d v6, component 5).

Snapshot and delta are ``tools.network.folderkit``, called directly.
**Transfer** -- RaptorQ objects between org machines, and the small
request/reply that asks holders for "head minus my manifest" -- belongs to
the RaptorQ transfer session. This Protocol is the calls the service makes;
the real implementation replaces :class:`UnavailableTransfer` when it lands,
and the names may change to theirs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Protocol


@dataclass(frozen=True)
class DeltaRequest:
    """"Generation ``to_manifest`` of folder, minus ``from_manifest``"."""

    org: str
    folder_id: str
    to_manifest: str
    from_manifest: str | None
    #: Set when the asker has offered its own manifest bundle (a holder
    #: answered ``need_manifest``): the holder fetches it from the asker.
    from_bundle_object: str | None = None


@dataclass(frozen=True)
class DeltaReply:
    """One holder's answer. ``kind`` is ``object`` (with the delta object's
    id and size and the target manifest's object id), ``need_manifest`` or
    ``not_holder``."""

    machine: str
    kind: str
    object_id: str | None = None
    size: int = 0
    manifest_object_id: str | None = None


@dataclass
class SourceProgress:
    machine: str
    path: str          # direct | lan | relay
    received_bytes: int = 0


@dataclass
class Progress:
    received_bytes: int
    total_bytes: int
    sources: list[SourceProgress] = field(default_factory=list)


class Transfer(Protocol):
    async def ask_holders(self, request: DeltaRequest) -> list[DeltaReply]:
        """Send *request* to every online machine of the org; their replies."""

    async def offer(self, path: Path) -> str:
        """Seed a local file (a manifest a holder lacks); its object id."""

    async def fetch(self, object_id: str, holders: list[str], out: Path,
                    on_progress: Callable[[Progress], None]) -> None:
        """Fetch *object_id* from every one of *holders* at once into *out*,
        verified against its hash."""

    def seed(self, path: Path, *, on_idle: Callable[[], None] | None = None) -> str:
        """Serve a local file to the org; its object id. *on_idle* is called
        once no machine is pulling it any more: a catch-up delta is kept
        only while it is being pulled (v6 "Delta objects and indexes")."""

    def unseed(self, object_id: str) -> None:
        ...


#: The request handler the transfer layer calls when another machine asks
#: this one for a delta.
DeltaHandler = Callable[[DeltaRequest, str], Awaitable[DeltaReply]]


class TransferUnavailable(RuntimeError):
    """The transfer layer has not landed on this machine yet."""


class UnavailableTransfer:
    """Until the RaptorQ transfer session's file-backed objects land: every
    call fails, so a kept folder reports ``failed: transfer_unavailable``
    rather than pretending to sync."""

    async def ask_holders(self, request):
        raise TransferUnavailable("transfer layer not built yet")

    async def offer(self, path):
        raise TransferUnavailable("transfer layer not built yet")

    async def fetch(self, object_id, holders, out, on_progress):
        raise TransferUnavailable("transfer layer not built yet")

    def seed(self, path, *, on_idle=None):
        raise TransferUnavailable("transfer layer not built yet")

    def unseed(self, object_id):
        return None
