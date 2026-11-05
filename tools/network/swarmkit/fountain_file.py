"""File-backed fountain transfer — seed from a path, fetch into a path.

``FountainStore.add_object`` holds an object as bytes, and serving it
materialises the encoded stream prefix on top (measured ~20x the object
on a seeder, ~5x on a fetcher), so whole objects stop being practical
past a few hundred MB. A file is therefore moved as fixed-size
**segments**, each an ordinary fountain artifact; a small **file
manifest** names them::

    {"v": 1, "kind": "fountain-file", "algo": "sha256", "size": N,
     "segment_size": S, "symbol_size": T, "object": <sha256 of file>,
     "segments": [<artifact id>, ...]}

The file id is the SHA-256 of that canonical JSON. Everything is a pure
function of the file's bytes and the two sizes, so holders of identical
files announce the same file id and the same segment ids without
coordinating, and the existing multi-seeder fetch applies per segment.

Memory is bounded by segments in flight, never the file: a holder loads
a segment from disk the first time it is asked for and keeps at most
``max_live`` (LRU, then discarded); a fetcher decodes a window of
segments at once and writes each at its offset. The whole file is
hashed against the manifest before it is renamed into place.

Wire ops added beside the fountain ones (same handler seam)::

    {"v":1, "op":"fountain.file", "file": <64 hex>}
    {"v":1, "op":"fountain.file", "object": <sha256 of the file>}
        → {"v":1, "ok":true, "manifest": {...}} | {"ok":false, ...}
    {"v":1, "op":"fountain.provide", "query": {...}}
        → {"v":1, "ok":true, "file": <64 hex>, "size": N}
        | {"v":1, "ok":false, "error": "unavailable"}

``fountain.provide`` is an opaque request for an object a holder may be
able to build (the folder service's "head minus manifest <hash>"): the
holder's ``provide(query)`` callback returns a file path or None; a
path is registered and its file id returned.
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
from .store import manifest_id

FILE_VERSION = 1
DEFAULT_SEGMENT_SIZE = 8 << 20      # K = 1024 at 8 KiB symbols
DEFAULT_WINDOW = 4                  # segments in flight per fetch
DEFAULT_MAX_LIVE = 8                # segments a holder keeps decoded
READ_CHUNK = 1 << 20
FILE_OPS = ("fountain.file", "fountain.provide")


class FileFetchError(Exception):
    """A file could not be delivered and verified."""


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


def file_id(manifest: dict) -> str:
    return manifest_id(manifest)


def segment_span(manifest: dict, index: int) -> Tuple[int, int]:
    """(offset, length) of segment *index*."""
    offset = index * manifest["segment_size"]
    return offset, min(manifest["segment_size"], manifest["size"] - offset)


# ── holder side ─────────────────────────────────────────────────────────


class FileRegistry:
    """Files this node can serve, loaded into a store one segment at a time.

    ``register_file`` reads and hashes the file once (run it in a thread
    for large files); it keeps no bytes. ``ensure`` loads a requested
    segment from disk into the store and evicts the least recently
    used beyond ``max_live`` with ``FountainStore.discard``.
    """

    def __init__(self, store: FountainStore, *, max_live: int = DEFAULT_MAX_LIVE):
        self.store = store
        self.max_live = max_live
        self._files: Dict[str, Tuple[str, dict]] = {}
        self._by_object: Dict[str, str] = {}       # file sha256 -> file id
        self._segments: Dict[str, Tuple[str, dict, int]] = {}
        self._live: "OrderedDict[str, None]" = OrderedDict()
        self.loads = 0

    def register_file(self, path: str, *, segment_size: int = DEFAULT_SEGMENT_SIZE,
                      symbol_size: int = DEFAULT_SYMBOL_SIZE,
                      manifest: Optional[dict] = None) -> str:
        """Seed *path*; returns its file id. Pass *manifest* to skip rehashing
        a file this node just fetched and verified."""
        manifest = manifest or build_file_manifest(
            path, segment_size=segment_size, symbol_size=symbol_size)
        fid = file_id(manifest)
        self._files[fid] = (path, manifest)
        self._by_object[manifest["object"]] = fid
        for index, aid in enumerate(manifest["segments"]):
            self._segments.setdefault(aid, (path, manifest, index))
        return fid

    def forget(self, fid: str) -> None:
        _, manifest = self._files.pop(fid, (None, None))
        if manifest is None:
            return
        if self._by_object.get(manifest["object"]) == fid:
            del self._by_object[manifest["object"]]
        for aid in manifest["segments"]:
            if self._segments.get(aid, (None, manifest))[1] is manifest:
                self._segments.pop(aid, None)
                self._live.pop(aid, None)
                self.store.discard(aid)

    def manifest(self, fid: str) -> Optional[dict]:
        entry = self._files.get(fid)
        return entry[1] if entry else None

    def by_object(self, sha256: str) -> Optional[str]:
        return self._by_object.get(sha256)

    def path(self, fid: str) -> Optional[str]:
        entry = self._files.get(fid)
        return entry[0] if entry else None

    def ensure(self, aid: str) -> bool:
        """Make segment *aid* servable; False if it is not ours."""
        if aid in self._live:
            self._live.move_to_end(aid)
            return True
        entry = self._segments.get(aid)
        if entry is None:
            return self.store.manifest(aid) is not None
        path, manifest, index = entry
        offset, length = segment_span(manifest, index)
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(length)
        if self.store.add_object(data, manifest["symbol_size"]) != aid:
            raise FountainError(f"{path} changed under segment {index}")
        self.loads += 1
        self._live[aid] = None
        while len(self._live) > self.max_live:
            old, _ = self._live.popitem(last=False)
            self.store.discard(old)
        return True


def file_handler(registry: FileRegistry, *,
                 provide: Optional[Callable[[dict], Awaitable[Optional[str]]]] = None,
                 metrics: Optional[FountainMetrics] = None, fallback=None):
    """``fountain_handler`` plus the file ops, loading segments on demand."""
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
            fid = request.get("file")
            if fid is None and _valid_artifact(request.get("object")):
                fid = registry.by_object(request["object"])
            manifest = registry.manifest(fid)
            if manifest is None:
                return _err("unknown-file")
            return canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION, "ok": True,
                                   "manifest": manifest})
        query = request.get("query")
        if provide is None or not isinstance(query, dict):
            return _err("unavailable")
        path = await provide(query)
        if path is None:
            return _err("unavailable")
        fid = await asyncio.to_thread(registry.register_file, path)
        return canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION, "ok": True,
                               "file": fid,
                               "size": registry.manifest(fid)["size"]})

    handler.metrics = inner.metrics
    return handler


# ── fetcher side ────────────────────────────────────────────────────────


@dataclass
class FileProgress:
    """Delivered so far; ``sources`` maps peer -> {"bytes", "path"}."""

    file_id: str
    total: int
    done: int = 0
    segments: int = 0
    segments_done: int = 0
    sources: Dict[str, dict] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)


@dataclass
class FileReport:
    file_id: str
    path: str
    size: int
    duration: float
    segments: int
    symbols_from: Counter = field(default_factory=Counter)
    duplicates: int = 0
    polluters: List[str] = field(default_factory=list)
    peer_errors: Dict[str, str] = field(default_factory=dict)


class _Kept:
    """A link ``fountain_fetch`` may close per segment; really closed once."""

    def __init__(self, link):
        self.link = link
        self.path = getattr(link, "path", None)

    async def request(self, payload: bytes) -> bytes:
        return await self.link.request(payload)

    async def close(self) -> None:
        return None


async def request_file(links, query: dict) -> Dict[str, object]:
    """Ask each holder to provide an object for *query*.

    Returns ``{peer: file_id | None}`` — None is "I don't have that".
    """
    body = canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION,
                           "op": "fountain.provide", "query": query})

    async def one(name, link):
        try:
            reply = json.loads(await link.request(body))
        except Exception:
            return name, None
        ok = isinstance(reply, dict) and reply.get("ok") is True
        return name, reply.get("file") if ok else None

    return dict(await asyncio.gather(*(one(n, l) for n, l in links)))


async def resolve_object(links, sha256: str) -> Dict[str, Optional[str]]:
    """Ask holders which file id they serve for content hash *sha256*.

    Returns ``{peer: file_id | None}``. A manifest is accepted only if
    its whole-file hash is *sha256*; holders built with the same
    segment and symbol sizes return the same id, and the fetch then
    pulls from all of them.
    """
    body = canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION,
                           "op": "fountain.file", "object": sha256})

    async def one(name, link):
        try:
            manifest = check_file_manifest(
                json.loads(await link.request(body)).get("manifest"))
        except Exception:
            return name, None
        return name, file_id(manifest) if manifest["object"] == sha256 else None

    return dict(await asyncio.gather(*(one(n, l) for n, l in links)))


async def _file_manifest(fid: str, links) -> dict:
    body = canonical_json({"v": FOUNTAIN_PROTOCOL_VERSION,
                           "op": "fountain.file", "file": fid})
    errors = {}
    for name, link in links:
        try:
            reply = json.loads(await link.request(body))
            manifest = check_file_manifest(reply.get("manifest"))
            if file_id(manifest) != fid:
                raise FountainError("file manifest does not match id")
            return manifest
        except Exception as exc:
            errors[name] = repr(exc)
    raise FileFetchError(f"no holder supplied a valid manifest: {errors}")


async def fetch_file(
    fid: str,
    dest: str,
    dial: Callable[[], Awaitable[List[tuple]]],
    *,
    window: int = DEFAULT_WINDOW,
    progress: Optional[Callable[[FileProgress], None]] = None,
    symbol_batch: int = 64,
    idle_refresh: float = DEFAULT_IDLE_REFRESH,
    segment_timeout: Optional[float] = 600.0,
    retries: int = 2,
) -> FileReport:
    """Pull file *fid* from every holder *dial* reaches into *dest*.

    *dial* returns ``[(peer, link), ...]`` (e.g. ``dial_links`` over the
    holders' roster rows; a link's ``path`` attribute — direct /
    peer-relay / floor — is reported per source). Each of *window*
    workers dials its own links once and fetches segments with the
    existing ``fountain_fetch``, so a window of segments is in flight
    per holder. Bytes go to ``dest + ".part"`` at their offsets; the
    whole file is verified against the manifest hash before the rename.
    Nothing is held in memory beyond the segments in flight.
    """
    started = time.monotonic()
    first = await dial()
    if not first:
        raise FileFetchError("no holder reachable")
    try:
        manifest = await _file_manifest(fid, first)
    except BaseException:
        for _, link in first:
            with contextlib.suppress(Exception):
                await link.close()
        raise
    count = len(manifest["segments"])
    state = FileProgress(fid, manifest["size"], segments=count)
    report = FileReport(fid, dest, manifest["size"], 0.0, count)
    part = dest + ".part"
    with open(part, "wb") as fh:
        fh.truncate(manifest["size"])
    queue: "asyncio.Queue[int]" = asyncio.Queue()
    for index in range(count):
        queue.put_nowait(index)
    pools: List[List[tuple]] = []

    async def worker(links) -> None:
        kept = [(name, _Kept(link)) for name, link in links]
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
                store = FountainStore()
                for attempt in range(retries + 1):
                    try:
                        seg = await fountain_fetch(
                            store, aid, kept, symbol_batch=symbol_batch,
                            idle_refresh=idle_refresh, timeout=segment_timeout,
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
                store.discard(aid)
                report.symbols_from.update(seg.symbols_from)
                report.duplicates += sum(seg.duplicates.values())
                report.polluters.extend(seg.polluters)
                report.peer_errors.update(seg.peer_errors)
                state.done += length
                state.segments_done += 1
                for name, n in seg.symbols_from.items():
                    src = state.sources.setdefault(name, {
                        "bytes": 0,
                        "path": next((l.path for p, l in kept if p == name), None),
                    })
                    src["bytes"] += n * manifest["symbol_size"]
                if progress is not None:
                    progress(state)
        finally:
            os.close(fd)

    try:
        workers = [worker(first)] + [
            _dialed_worker(dial, worker) for _ in range(max(0, min(window, count) - 1))
        ]
        await asyncio.gather(*workers)
        digest = await asyncio.to_thread(_sha256_file, part)
        if digest != manifest["object"]:
            raise FileFetchError("assembled file failed hash verification")
        os.replace(part, dest)
    except BaseException:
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
    "FileRegistry",
    "FileReport",
    "build_file_manifest",
    "check_file_manifest",
    "fetch_file",
    "file_handler",
    "file_id",
    "request_file",
    "resolve_object",
]
