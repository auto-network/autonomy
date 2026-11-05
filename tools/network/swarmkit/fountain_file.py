"""File-backed fountain transfer — seed from a path, fetch into a path.

``FountainStore.add_object`` holds an object as bytes, and serving it
materialises the encoded stream prefix on top (measured ~20x the object
on a seeder, ~5x on a fetcher), so whole objects stop being practical
past a few hundred MB. A file is therefore moved as fixed-size
**segments**, each an ordinary fountain artifact, under a small **file
manifest**::

    {"v": 1, "kind": "fountain-file", "algo": "sha256", "size": N,
     "segment_size": S, "symbol_size": T, "object": <sha256 of file>,
     "segments": [<artifact id>, ...]}

An object is **named by the sha256 of its bytes** (design of record
graph://0fba493b-78d v5 §5): every machine wanting the same delta asks
for the same name. The manifest is a pure function of the bytes and the
two constant sizes, so holders of identical files build identical
manifests and identical segment ids without coordinating, and the
multi-seeder fetch applies per segment.

Memory is bounded by segments in flight, never the file: a holder loads
a segment from disk the first time it is asked for and keeps at most
``max_live`` (LRU, then discarded); a puller decodes a window of
segments at once and writes each at its offset. A puller given a
registry serves while it pulls — stored symbols of segments in flight
(partial holder) and finished segments from its part file — and seeds
the finished file (complete holder). The whole file is hashed against
the manifest before it is renamed into place.

Wire ops beside the fountain ones (same handler seam)::

    {"v":1, "op":"fountain.file", "object": <sha256>}
        → {"v":1, "ok":true, "manifest": {...}} | {"ok":false, ...}
    {"v":1, "op":"fountain.ask", "query": {...}}
        → {"v":1, "ok":true, "object": <sha256>, "size": N}
        | {"v":1, "ok":false, "error": <reason>}

``fountain.ask`` is an opaque request a holder answers by building or
finding an object — the folder service's "head, given my manifest".
The holder's ``answer(query)`` returns a file path, or raises
:class:`Unavailable` with a reason the asker can act on (e.g. "I lack
the index for your manifest", so the asker provides it).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from tools.network.idkit import canonical_json

from .fountain import (
    DEFAULT_SYMBOL_SIZE,
    FountainError,
    FountainStore,
    build_fountain_manifest,
    fountain_id,
)
from .fountain_fetch import DEFAULT_IDLE_REFRESH, fountain_fetch
from .fountain_protocol import (
    FOUNTAIN_PROTOCOL_VERSION,
    FountainMetrics,
    fountain_handler,
)
from .protocol import _err, _valid_artifact

FILE_VERSION = 1
DEFAULT_SEGMENT_SIZE = 8 << 20      # K = 1024 at 8 KiB symbols
DEFAULT_WINDOW = 4                  # segments in flight per fetch
DEFAULT_MAX_LIVE = 8                # segments a holder keeps decoded
READ_CHUNK = 1 << 20
FILE_OPS = ("fountain.file", "fountain.ask")
MAX_REASON = 200


class FileFetchError(Exception):
    """An object could not be delivered and verified."""


class NoHolderError(FileFetchError):
    """No holder could be reached, or none of those reached has the object:
    the one failure a caller may answer by trying another path."""


class Unavailable(Exception):
    """Raised by an ``answer`` callback: this holder cannot provide it.

    The message is the reason sent back (kept short; e.g. ``no-base``).
    """


# ── manifest ────────────────────────────────────────────────────────────


def build_file_manifest(path: str, *, segment_size: int = DEFAULT_SEGMENT_SIZE,
                        symbol_size: int = DEFAULT_SYMBOL_SIZE) -> dict:
    """Stream *path* once: whole-file hash plus one artifact id per segment."""
    if segment_size <= 0:
        raise FountainError("segment_size must be positive")
    whole = hashlib.sha256()
    segments: List[str] = []
    size = 0
    with open(path, "rb") as fh:
        while True:
            data = fh.read(segment_size)
            if not data:
                break
            whole.update(data)
            size += len(data)
            segments.append(fountain_id(build_fountain_manifest(data, symbol_size)))
    if not size:
        raise FountainError("empty files have no manifest")
    return {
        "v": FILE_VERSION, "kind": "fountain-file", "algo": "sha256",
        "size": size, "segment_size": segment_size,
        "symbol_size": symbol_size, "object": whole.hexdigest(),
        "segments": segments,
    }


def check_file_manifest(manifest: object) -> dict:
    if not isinstance(manifest, dict) or set(manifest) != {
        "v", "kind", "algo", "size", "segment_size", "symbol_size",
        "object", "segments",
    }:
        raise FountainError("file manifest has wrong fields")
    if (manifest["v"] != FILE_VERSION or manifest["kind"] != "fountain-file"
            or manifest["algo"] != "sha256"):
        raise FountainError("unsupported file manifest")
    size, seg = manifest["size"], manifest["segment_size"]
    if not all(isinstance(x, int) and not isinstance(x, bool) and x > 0
               for x in (size, seg, manifest["symbol_size"])):
        raise FountainError("file manifest sizes must be positive integers")
    segments = manifest["segments"]
    if (not isinstance(segments, list)
            or len(segments) != (size + seg - 1) // seg
            or not all(_valid_artifact(s) for s in segments)
            or not _valid_artifact(manifest["object"])):
        raise FountainError("file manifest segments malformed")
    return manifest


def segment_span(manifest: dict, index: int) -> Tuple[int, int]:
    """(offset, length) of segment *index*."""
    offset = index * manifest["segment_size"]
    return offset, min(manifest["segment_size"], manifest["size"] - offset)


# ── holder side ─────────────────────────────────────────────────────────


class FileRegistry:
    """Objects this machine can serve, by sha256, from files on disk.

    ``seed`` reads and hashes a file once (run it in a thread for large
    files) and keeps no bytes. ``ensure`` loads a requested segment from
    disk into the store and evicts the least recently used beyond
    ``max_live`` with ``FountainStore.discard``.

    With *root*, every seeded object (and every object being pulled,
    with the segments finished so far) is also a small JSON record in
    that directory, so another process on the same machine — the one
    that owns the inbound listener — serves what this one seeded. The
    records name machine-local files and never leave the machine.
    """

    RESCAN_S = 0.5

    def __init__(self, store: FountainStore, *, max_live: int = DEFAULT_MAX_LIVE,
                 root: Optional[str] = None):
        self.store = store
        self.max_live = max_live
        self.root = root
        if root:
            os.makedirs(root, exist_ok=True)
        # sha256 -> (path, manifest, attrs, done) ; done None = complete
        self._objects: Dict[str, Tuple[str, dict, dict, Optional[set]]] = {}
        self._segments: Dict[str, Tuple[str, dict, int]] = {}
        self._owner: Dict[str, str] = {}   # every segment of every object -> name
        self._live: "OrderedDict[str, None]" = OrderedDict()
        self._scanned = 0.0
        self._served: Dict[str, float] = {}
        self.loads = 0

    # ── records ──────────────────────────────────────────────────────

    def _record_path(self, name: str) -> str:
        return os.path.join(self.root, f"{name}.json")

    def _write(self, name: str) -> None:
        if not self.root:
            return
        path, manifest, attrs, done = self._objects[name]
        try:
            st = os.stat(path)
            stat = [st.st_size, st.st_mtime_ns]
        except OSError:
            stat = None
        record = {"v": 1, "path": path, "stat": stat, "manifest": manifest,
                  "attrs": attrs, "done": sorted(done) if done is not None else None}
        tmp = f"{self._record_path(name)}.{os.getpid()}.tmp"
        with open(tmp, "w") as fh:
            json.dump(record, fh)
        os.replace(tmp, self._record_path(name))

    def _erase(self, name: str) -> None:
        self._served.pop(name, None)
        if self.root:
            for path in (self._record_path(name),
                         os.path.join(self.root, f"{name}.served")):
                with contextlib.suppress(OSError):
                    os.unlink(path)

    def _index(self, name: str) -> None:
        path, manifest, _, done = self._objects[name]
        for index, aid in enumerate(manifest["segments"]):
            self._owner[aid] = name
            if done is None or index in done:
                self._segments[aid] = (path, manifest, index)

    def refresh(self, force: bool = False) -> None:
        """Rebuild from the records on disk (another process's seeds)."""
        if not self.root:
            return
        now = time.monotonic()
        if not force and now - self._scanned < self.RESCAN_S:
            return
        self._scanned = now
        objects = {}
        for entry in os.scandir(self.root):
            if not entry.name.endswith(".json"):
                continue
            try:
                with open(entry.path) as fh:
                    record = json.load(fh)
                manifest = check_file_manifest(record["manifest"])
                path = record["path"]
                if record.get("stat") is not None:
                    st = os.stat(path)
                    if [st.st_size, st.st_mtime_ns] != record["stat"] and \
                            record.get("done") is None:
                        continue                      # file changed: not ours
                elif not os.path.exists(path):
                    continue
            except (OSError, ValueError, KeyError, TypeError, FountainError):
                continue
            done = record.get("done")
            objects[manifest["object"]] = (
                path, manifest, record.get("attrs") or {},
                set(done) if done is not None else None)
        self._objects = objects
        self._segments = {}
        self._owner = {}
        for name in objects:
            self._index(name)
        for aid in [a for a in self._live if a not in self._segments]:
            self._live.pop(aid, None)
            self.store.discard(aid)

    def _get(self, name: str):
        entry = self._objects.get(name)
        if entry is None and self.root:
            self.refresh()
            entry = self._objects.get(name)
        return entry

    # ── public ───────────────────────────────────────────────────────

    def seed(self, path: str, *, manifest: Optional[dict] = None,
             attrs: Optional[dict] = None,
             segment_size: int = DEFAULT_SEGMENT_SIZE,
             symbol_size: int = DEFAULT_SYMBOL_SIZE) -> str:
        """Serve the file at *path*; returns its name (sha256 of its bytes).

        Pass *manifest* to skip rehashing a file just fetched and verified;
        a file another process on this machine already seeded unchanged
        is not rehashed either. *attrs* (JSON) is kept with the record for
        the caller (e.g. the organization the object belongs to). The file
        must not change while seeded: a changed segment fails its hash on
        load and is not served.
        """
        if manifest is None and self.root:
            manifest = self._known_manifest(path)
        manifest = manifest or build_file_manifest(
            path, segment_size=segment_size, symbol_size=symbol_size)
        name = manifest["object"]
        self.unseed(name)
        self._objects[name] = (path, manifest, dict(attrs or {}), None)
        self._index(name)
        self._write(name)
        return name

    def _known_manifest(self, path: str) -> Optional[dict]:
        self.refresh(force=True)
        try:
            st = os.stat(path)
        except OSError:
            return None
        for p, manifest, _, done in self._objects.values():
            if p == path and done is None and manifest["size"] == st.st_size:
                with contextlib.suppress(OSError, ValueError):
                    with open(self._record_path(manifest["object"])) as fh:
                        if json.load(fh).get("stat") == [st.st_size, st.st_mtime_ns]:
                            return manifest
        return None

    def unseed(self, name: str) -> None:
        entry = self._objects.pop(name, None)
        self._erase(name)
        if entry is None:
            return
        manifest = entry[1]
        for aid in manifest["segments"]:
            if self._owner.get(aid) == name:
                self._owner.pop(aid, None)
            if self._segments.get(aid, (None, None))[1] is manifest:
                self._segments.pop(aid, None)
                self._live.pop(aid, None)
                self.store.discard(aid)

    def holds(self, name: str) -> bool:
        entry = self._get(name)
        return entry is not None and entry[3] is None

    def manifest(self, name: str) -> Optional[dict]:
        entry = self._get(name)
        return entry[1] if entry else None

    def path(self, name: str) -> Optional[str]:
        entry = self._get(name)
        return entry[0] if entry else None

    def attrs(self, name: str) -> Optional[dict]:
        entry = self._get(name)
        return entry[2] if entry else None

    def names(self) -> List[str]:
        self.refresh()
        return sorted(self._objects)

    def ensure(self, aid: str) -> bool:
        """Make segment *aid* servable; False if this machine has none of it."""
        if aid in self._live:
            self._live.move_to_end(aid)
            return True
        entry = self._segments.get(aid)
        if entry is None and self.root:
            self.refresh()
            entry = self._segments.get(aid)
        if entry is None:
            return self.store.manifest(aid) is not None   # in flight: partial
        path, manifest, index = entry
        if not self.store.is_complete(aid):
            offset, length = segment_span(manifest, index)
            try:
                with open(path, "rb") as fh:
                    fh.seek(offset)
                    data = fh.read(length)
            except OSError:
                return False
            if fountain_id(build_fountain_manifest(
                    data, manifest["symbol_size"])) != aid:
                return False                              # file changed under us
            self.store.discard(aid)
            self.store.add_object(data, manifest["symbol_size"])
            self.loads += 1
        self._touch(aid)
        return True

    SERVED_MARK_S = 2.0

    def note_served(self, name: str) -> None:
        """Record that a peer is pulling *name* now (rate-limited; with a
        root, as a marker file so the seeding process sees it too)."""
        now = time.time()
        if now - self._served.get(name, 0.0) < self.SERVED_MARK_S:
            return
        self._served[name] = now
        if self.root:
            mark = os.path.join(self.root, f"{name}.served")
            with contextlib.suppress(OSError):
                with open(mark, "a"):
                    pass
                os.utime(mark, (now, now))

    def last_served(self, name: str) -> Optional[float]:
        """Wall time of the newest request for *name*, in any process."""
        seen = self._served.get(name)
        if self.root:
            with contextlib.suppress(OSError):
                mtime = os.stat(os.path.join(self.root, f"{name}.served")).st_mtime
                seen = max(seen or 0.0, mtime)
        return seen

    def segment_owner(self, aid: str) -> Optional[str]:
        """The object a segment belongs to, finished or still being pulled
        (for access checks), or None."""
        name = self._owner.get(aid)
        if name is None and self.root:
            self.refresh()
            name = self._owner.get(aid)
        return name

    # puller-side bookkeeping ------------------------------------------

    def _touch(self, aid: str) -> None:
        self._live[aid] = None
        self._live.move_to_end(aid)
        while len(self._live) > self.max_live:
            old, _ = self._live.popitem(last=False)
            self.store.discard(old)

    def _adopt_partial(self, part: str, manifest: dict, attrs: dict) -> None:
        """Answer ``fountain.file`` for an object still being pulled."""
        name = manifest["object"]
        self._objects[name] = (part, manifest, dict(attrs), set())
        for aid in manifest["segments"]:
            self._owner[aid] = name
        self._write(name)

    def _adopt_segment(self, part: str, manifest: dict, index: int) -> None:
        name = manifest["object"]
        entry = self._objects.get(name)
        if entry is not None and entry[0] == part and entry[3] is not None:
            entry[3].add(index)
            self._write(name)
        aid = manifest["segments"][index]
        self._segments[aid] = (part, manifest, index)
        self._touch(aid)

    def _drop_partial(self, part: str, manifest: dict) -> None:
        name = manifest["object"]
        entry = self._objects.get(name)
        if entry is not None and entry[0] == part:
            self._objects.pop(name, None)
            self._erase(name)
            for aid in manifest["segments"]:
                self._owner.pop(aid, None)
        for aid in manifest["segments"]:
            if self._segments.get(aid, (None,))[0] == part:
                self._segments.pop(aid, None)
                self._live.pop(aid, None)
                self.store.discard(aid)


def transfer_handler(registry: FileRegistry, *,
                     answer: Optional[Callable[[dict], Awaitable[str]]] = None,
                     metrics: Optional[FountainMetrics] = None, fallback=None):
    """``fountain_handler`` plus the file ops, loading segments on demand.

    Anything that is not a fountain or file op goes to *fallback*.
    """
    inner = fountain_handler(registry.store, metrics=metrics, fallback=fallback)

    async def handler(token: str, message: bytes) -> bytes:
        request = None
        if message[:1] == b"{":
            with contextlib.suppress(ValueError, UnicodeDecodeError):
                request = json.loads(message)
        op = request.get("op") if isinstance(request, dict) else None
        if op in ("fountain.manifest", "fountain.symbols"):
            artifact = request.get("artifact")
            if _valid_artifact(artifact):
                registry.ensure(artifact)
            return await inner(token, message)
        if op not in FILE_OPS:
            return await inner(token, message)
        if request.get("v") != FOUNTAIN_PROTOCOL_VERSION:
            return _err("bad-version")
        if op == "fountain.file":
            name = request.get("object")
            manifest = registry.manifest(name) if _valid_artifact(name) else None
            if manifest is None:
                return _err("unknown-object")
            return canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION, "ok": True,
                                   "manifest": manifest})
        query = request.get("query")
        if answer is None or not isinstance(query, dict):
            return _err("unavailable")
        try:
            path = await answer(query)
        except Unavailable as exc:
            return _err(str(exc)[:MAX_REASON] or "unavailable")
        name = await asyncio.to_thread(registry.seed, path)
        return canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION, "ok": True,
                               "object": name,
                               "size": registry.manifest(name)["size"]})

    handler.metrics = inner.metrics
    return handler


# ── puller side ─────────────────────────────────────────────────────────


@dataclass
class FileProgress:
    """Delivered so far. ``sources`` maps peer -> {"bytes", "path"}, path
    being the dial rung (``direct`` / ``peer-relay`` / ``floor``)."""

    object: str
    total: int
    done: int = 0
    segments: int = 0
    segments_done: int = 0
    sources: Dict[str, dict] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)

    @property
    def rate(self) -> float:
        """Bytes per second since the fetch started."""
        return self.done / max(time.monotonic() - self.started, 1e-6)

    @property
    def eta(self) -> Optional[float]:
        rate = self.rate
        return (self.total - self.done) / rate if rate > 0 else None

    @property
    def peers(self) -> int:
        return sum(1 for s in self.sources.values() if s["bytes"])


@dataclass
class FileReport:
    object: str
    path: str
    size: int
    duration: float
    segments: int
    symbols_from: Counter = field(default_factory=Counter)
    duplicates: int = 0
    polluters: List[str] = field(default_factory=list)
    peer_errors: Dict[str, str] = field(default_factory=dict)

    @property
    def pulled_from(self) -> List[str]:
        """The peers that contributed symbols to this object, sorted."""
        return sorted(p for p, n in self.symbols_from.items() if n > 0)


class _Kept:
    """A link ``fountain_fetch`` may close per segment; really closed once."""

    def __init__(self, link):
        self.link = link
        self.path = getattr(link, "path", None)

    async def request(self, payload: bytes) -> bytes:
        return await self.link.request(payload)

    async def close(self) -> None:
        return None


async def ask(links, query: dict) -> Dict[str, dict]:
    """Send *query* to every holder; ``{peer: reply}``.

    A reply is ``{"object": <sha256>, "size": N}`` or ``{"error": reason}``
    (``unavailable`` when the holder has no answer or could not be asked).
    """
    body = canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION,
                           "op": "fountain.ask", "query": query})

    async def one(name, link):
        try:
            reply = json.loads(await link.request(body))
        except Exception:
            return name, {"error": "unreachable"}
        if (isinstance(reply, dict) and reply.get("ok") is True
                and _valid_artifact(reply.get("object"))
                and isinstance(reply.get("size"), int)):
            return name, {"object": reply["object"], "size": reply["size"]}
        error = reply.get("error") if isinstance(reply, dict) else None
        return name, {"error": str(error or "unavailable")[:MAX_REASON]}

    return dict(await asyncio.gather(*(one(n, l) for n, l in links)))


async def _manifest_for(name: str, links) -> dict:
    """First holder manifest that commits to *name* wins."""
    body = canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION,
                           "op": "fountain.file", "object": name})
    errors = {}
    for peer, link in links:
        try:
            manifest = check_file_manifest(
                json.loads(await link.request(body)).get("manifest"))
            if manifest["object"] != name:
                raise FountainError("manifest names a different object")
            return manifest
        except Exception as exc:
            errors[peer] = repr(exc)
    raise NoHolderError(f"no holder has {name}: {errors}")


async def fetch_object(
    name: str,
    dest: str,
    dial: Callable[[], Awaitable[List[tuple]]],
    *,
    registry: Optional[FileRegistry] = None,
    attrs: Optional[dict] = None,
    window: int = DEFAULT_WINDOW,
    progress: Optional[Callable[[FileProgress], None]] = None,
    symbol_batch: int = 64,
    idle_refresh: float = DEFAULT_IDLE_REFRESH,
    segment_timeout: Optional[float] = 600.0,
    retries: int = 2,
) -> FileReport:
    """Pull object *name* (sha256 of its bytes) from every holder into *dest*.

    *dial* returns ``[(peer, link), ...]`` — the holders' channels; a
    link's ``path`` attribute (direct / peer-relay / floor) is reported
    per source. Each of *window* workers dials once and fetches segments
    with ``fountain_fetch`` over its links, so a window of segments is in
    flight per holder. Bytes go to ``dest + ".part"`` at their offsets;
    the whole file is verified against *name* before the rename.

    With *registry* (this machine's), the pull serves while it runs —
    stored symbols of segments in flight and finished segments from the
    part file — and the verified file is seeded at *dest* with *attrs*.
    """
    started = time.monotonic()
    if registry is not None and registry.holds(name):
        raise FileFetchError(f"{name} is already held at {registry.path(name)}")
    first = await dial()
    if not first:
        raise NoHolderError("no holder reachable")
    try:
        manifest = await _manifest_for(name, first)
    except BaseException:
        for _, link in first:
            with contextlib.suppress(Exception):
                await link.close()
        raise
    count = len(manifest["segments"])
    state = FileProgress(name, manifest["size"], segments=count)
    report = FileReport(name, dest, manifest["size"], 0.0, count)
    part = dest + ".part"
    with open(part, "wb") as fh:
        fh.truncate(manifest["size"])
    store = registry.store if registry is not None else FountainStore()
    if registry is not None:
        registry._adopt_partial(part, manifest, attrs or {})
    queue: "asyncio.Queue[int]" = asyncio.Queue()
    for index in range(count):
        queue.put_nowait(index)
    pools: List[List[tuple]] = []

    async def worker(links) -> None:
        kept = [(peer, _Kept(link)) for peer, link in links]
        pools.append(links)
        fd = os.open(part, os.O_WRONLY)
        try:
            while True:
                try:
                    index = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                aid = manifest["segments"][index]
                offset, length = segment_span(manifest, index)
                for attempt in range(retries + 1):
                    try:
                        seg = await fountain_fetch(
                            store, aid, kept, symbol_batch=symbol_batch,
                            idle_refresh=idle_refresh, timeout=segment_timeout,
                            assign_stripes=True,
                        )
                        break
                    except Exception as exc:
                        if attempt == retries:
                            raise FileFetchError(
                                f"segment {index} failed: {exc!r}") from exc
                data = store.object(aid)
                if data is None or len(data) != length:
                    raise FileFetchError(f"segment {index} has wrong length")
                os.pwrite(fd, data, offset)
                del data
                if registry is not None:
                    registry._adopt_segment(part, manifest, index)
                else:
                    store.discard(aid)
                report.symbols_from.update(seg.symbols_from)
                report.duplicates += sum(seg.duplicates.values())
                report.polluters.extend(seg.polluters)
                report.peer_errors.update(seg.peer_errors)
                state.done += length
                state.segments_done += 1
                for peer, n in seg.symbols_from.items():
                    src = state.sources.setdefault(peer, {
                        "bytes": 0,
                        "path": next((l.path for p, l in kept if p == peer), None),
                    })
                    src["bytes"] += n * manifest["symbol_size"]
                if progress is not None:
                    progress(state)
        finally:
            os.close(fd)

    try:
        workers = [worker(first)] + [
            _dialed_worker(dial, worker)
            for _ in range(max(0, min(window, count) - 1))
        ]
        await asyncio.gather(*workers)
        digest = await asyncio.to_thread(_sha256_file, part)
        if digest != name:
            raise FileFetchError("assembled file failed hash verification")
        os.replace(part, dest)
        if registry is not None:
            # Same event-loop step as the rename: segments repoint to dest
            # before any request can read the vanished part path.
            registry._drop_partial(part, manifest)
            registry.seed(dest, manifest=manifest, attrs=attrs)
    except BaseException:
        if registry is not None:
            registry._drop_partial(part, manifest)
        with contextlib.suppress(OSError):
            os.unlink(part)
        raise
    finally:
        for links in pools + [first]:
            for _, link in links:
                with contextlib.suppress(Exception):
                    await link.close()
    report.duration = time.monotonic() - started
    return report


async def _dialed_worker(dial, worker) -> None:
    links = await dial()
    if links:
        await worker(links)


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(READ_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "DEFAULT_SEGMENT_SIZE",
    "DEFAULT_WINDOW",
    "FileFetchError",
    "FileProgress",
    "NoHolderError",
    "FileRegistry",
    "FileReport",
    "Unavailable",
    "ask",
    "build_file_manifest",
    "check_file_manifest",
    "fetch_object",
    "transfer_handler",
]
