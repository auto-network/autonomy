"""The per-machine folder service (graph://0fba493b-78d v6, "Synchronization
and the folder service", "Delta objects and indexes").

It keeps every shared folder of every organization this machine syncs at its
head -- all of them, in the background, unless one is disabled here
(:mod:`.keep`, v12) -- and serves other machines. It does not chunk, compare, encode, verify or
discover peers: folderkit does the first four, the transfer layer
(``tools.network.fleet_transfer``, through :mod:`.interfaces`) the rest.

One pass over one folder:

1. Read the head row. If its manifest differs from this machine's, follow
   it -- by manifest hash, never by the higher generation number: when two
   machines committed apart, the sync loop settles on the newest row and
   everyone follows that one (v6 "Concurrent commits").
2. If this machine already holds the delta from its manifest to the head
   (the commit's host), apply that. Otherwise ask holders for the head given
   this machine's manifest: a holder whose commit delta starts there answers
   with it, by the name the head row gives (``delta_sha256``); others build a
   catch-up delta. If no holder has this machine's manifest, offer it
   (folderkit bundle) and ask again.
3. Fetch the object from every machine holding it. The commit delta is
   fetched straight into ``deltas/``: this machine then holds and serves it
   until the next commit. A catch-up goes to staging and is released after.
4. ``folderkit.apply`` with ``work_dir=staging/`` (same filesystem as
   ``current/``): unpack, extract against this machine's own files, rename
   each changed file into ``current/``, unlink removed ones.
5. Drop every delta that does not lead to the new head; trim old manifests
   to 16× the current one.

desync refusing a seed (folderkit ``LocalDamage``) restarts the pass as a
pull of the whole folder.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from tools.graph.schemas.machine_shared_folder_suspension import (
    REASONS,
    SCHEMA_REVISION as SUSPENSION_REVISION,
    SET_ID as SUSPENSION_SET_ID,
)
from tools.graph.schemas.shared_folder import SHARED_FOLDER_HEAD_SET_ID

from . import arrival as arrival_mod
from . import keep as keep_mod
from . import state as st
from .interfaces import (
    DeltaReply,
    DeltaRequest,
    HolderAnswer,
    Progress,
    TransferUnavailable,
)
from .paths import folder_root

logger = logging.getLogger(__name__)

#: How often the kept set is recomputed from the folder rows.
SWEEP_S = 600
#: How often every kept folder's head row is compared with this machine's
#: copy (design graph://0fba493b-78d requirement 6: the background loop,
#: about every 10 seconds). The arrival event is only the fast path: a head
#: row applied by another process on this machine (a relay pull runs in the
#: serving connector) raises no event here, and before this check such a
#: folder waited for the 600 s sweep (SJC-4, 2026-11-22: 11 of 19 members
#: took 363-596 s to start a 7 MB pull). One keyed read per folder.
HEAD_CHECK_S = 10
#: Folders applied at once on one machine.
APPLY_CONCURRENCY = 2
#: Retry after a failure: 30 s doubling to 10 minutes.
BACKOFF_MIN_S, BACKOFF_MAX_S = 30.0, 600.0
#: Live transfer progress is published at most this often per folder.
PROGRESS_INTERVAL_S = 1.0

#: After the first failure this many retries are made; one more failure
#: suspends the folder on this machine until a manual Resume (operator
#: decision, graph://0fba493b-78d v10).
MAX_RETRIES = 10

STATUS_TOPIC = "shared-folder.changed"

#: Catch-up deltas (and whole-folder objects) live under this prefix in
#: ``deltas/``: kept only while being pulled. The commit delta has none.
CATCH_UP_PREFIX = "catchup-"


@dataclass
class _Transfer:
    to_generation: int
    started: float
    received_bytes: int = 0
    total_bytes: int = 0
    peers: int = 0
    rate: float | None = None
    eta: float | None = None
    published_at: float = 0.0

    def as_local(self, now: float) -> dict:
        rate = self.rate
        if rate is None:
            rate = self.received_bytes / max(now - self.started, 1e-6)
        eta = self.eta
        if eta is None and rate > 0:
            eta = max(self.total_bytes - self.received_bytes, 0) / rate
        return {
            "to_generation": self.to_generation,
            "received_bytes": self.received_bytes,
            "total_bytes": self.total_bytes,
            "rate_bytes_per_s": int(rate),
            "seconds_left": int(eta) if eta is not None else None,
            "peers": self.peers,
        }


@dataclass
class _Folder:
    org: str
    folder_id: str
    dir: st.FolderDir
    kept: bool = True
    state: str = "behind"
    head_generation: int | None = None
    reason: str | None = None
    detail: str | None = None
    transfer: _Transfer | None = None
    since: float = 0.0
    failures: int = 0
    retry_at: float = 0.0
    dirty: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class MachineSuspensions:
    """Suspended folders, in this machine's own store
    (``autonomy.machine.shared-folder-suspension``), so a restart does not
    resume them. Without a machine store (a test, a node not yet set up)
    they are kept in memory and say so in the log."""

    def __init__(self):
        self._memory: dict[tuple[str, str], dict] = {}

    def read(self, org: str, folder_id: str) -> dict | None:
        try:
            from tools.graph import ops
            row = ops.read_set_key(SUSPENSION_SET_ID, f"{org}:{folder_id}",
                                   org="machine", peers=[])
            payload = (row or {}).get("payload")
            return payload if isinstance(payload, dict) else None
        except Exception:
            return self._memory.get((org, folder_id))

    def write(self, org: str, folder_id: str, payload: dict) -> None:
        self._memory[(org, folder_id)] = payload
        try:
            from tools.graph import ops
            ops.upsert_by_key(SUSPENSION_SET_ID, SUSPENSION_REVISION,
                              f"{org}:{folder_id}", payload, org="machine")
        except Exception:
            logger.warning("shared folder %s/%s: suspension kept in memory only",
                           org, folder_id, exc_info=True)

    def clear(self, org: str, folder_id: str) -> None:
        self._memory.pop((org, folder_id), None)
        try:
            from tools.graph import ops, settings_ops
            row = ops.read_set_key(SUSPENSION_SET_ID, f"{org}:{folder_id}",
                                   org="machine", peers=[])
            if row and row.get("id"):
                settings_ops.remove_setting(row["id"], org="machine")
        except Exception:
            logger.warning("shared folder %s/%s: clearing the stored suspension failed",
                           org, folder_id, exc_info=True)


class FolderService:
    """One per machine. ``read_head(org, folder_id) -> dict | None`` reads
    the head row's payload; ``publish(topic, data)`` reaches open pages;
    ``kept()`` returns every ``(org, folder_id)`` this machine syncs
    (:func:`.keep.org_folders`); ``disabled`` is this machine's disabled
    folders (:class:`.keep.MachineDisabledFolders`)."""

    def __init__(
        self,
        *,
        transfer: Any,
        read_head: Callable[[str, str], dict | None] | None = None,
        kept: Callable[[], dict] | None = None,
        root: Path | None = None,
        publish: Callable[[str, dict], object] | None = None,
        machine: str = "",
        clock: Callable[[], float] = time.time,
        suspensions: Any = None,
        disabled: Any = None,
    ):
        self.transfer = transfer
        self.read_head = read_head or _read_head_row
        self.kept = kept or keep_mod.org_folders
        self.root = root
        self.publish = publish
        self.machine = machine
        self.clock = clock
        self.suspensions = suspensions if suspensions is not None else MachineSuspensions()
        self.disabled = disabled if disabled is not None else keep_mod.MachineDisabledFolders()
        self._folders: dict[tuple[str, str], _Folder] = {}
        self._queue: set[tuple[str, str]] = set()
        self._kept_dirty = True
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._unobserve: Callable[[], None] | None = None
        self._apply_slots = asyncio.Semaphore(APPLY_CONCURRENCY)
        self._builds: dict[tuple[str, str, str | None, str], asyncio.Future] = {}
        #: Names (sha256) of the delta files this machine holds, when known.
        self._names: dict[Path, str] = {}

    # ── lifecycle ───────────────────────────────────────────────────────

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._unobserve = arrival_mod.observe(self.on_arrival)
        self.transfer.install(self.answer)
        self._task = asyncio.create_task(self._run(), name="shared-folder-service")

    async def stop(self) -> None:
        if self._unobserve:
            self._unobserve()
        try:
            self.transfer.install(None)
        except Exception:
            logger.debug("shared folders: uninstalling the answer failed", exc_info=True)
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def on_arrival(self, arrival: "arrival_mod.Arrival") -> None:
        """Thread-safe: the sync worker calls this from its own thread."""
        loop = self._loop
        if loop is None:
            return
        loop.call_soon_threadsafe(self._enqueue, arrival)

    def _enqueue(self, arrival) -> None:
        logger.info("shared folder arrival: folders=%s gap=%s kept_changed=%s",
                    sorted(getattr(arrival, "folder_ids", ()) or ()),
                    getattr(arrival, "gap", None), getattr(arrival, "kept_changed", None))
        if arrival.kept_changed or arrival.gap:
            self._kept_dirty = True
        elif arrival.folder_ids - {fid for _org, fid in self._folders}:
            # A head (or folder) row for a folder this service does not know
            # yet: its definition row reached the store without waking us
            # (e.g. applied by the serving connector). Refresh the kept set
            # now rather than at the next sweep (P0 run 12: ~3 min).
            self._kept_dirty = True
        for address, folder in self._folders.items():
            if arrival.gap or address[1] in arrival.folder_ids:
                self._queue.add(address)
                folder.retry_at = 0.0          # new information: retry now
        if self._wake is not None:
            self._wake.set()

    async def _run(self) -> None:
        last_sweep = last_check = 0.0
        while True:
            now = self.clock()
            if now - last_sweep >= SWEEP_S:
                self._kept_dirty = True
                last_sweep = now
            if now - last_check >= HEAD_CHECK_S:
                self._queue.update(self._head_check_due(now))
                last_check = now
            try:
                await self.run_once()
            except Exception:
                logger.warning("shared-folder pass failed", exc_info=True)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._next_wait())
            except asyncio.TimeoutError:
                pass

    def _head_check_due(self, now: float) -> set:
        """The folders whose head row is compared now: every kept folder
        except one waiting out a failure, whose retry timer alone decides
        its next attempt (so the check never shortens the backoff)."""
        return {address for address, f in self._folders.items()
                if f.kept and not (f.state == "failed" and f.retry_at > now)}

    def _next_wait(self) -> float:
        now = self.clock()
        pending = [f.retry_at - now for f in self._folders.values()
                   if f.kept and f.state == "failed" and f.retry_at > now]
        return max(1.0, min([HEAD_CHECK_S, *pending]))

    async def run_once(self) -> None:
        """Refresh the kept set if it may have changed, then sync every
        queued or retry-due folder (at most two applying at once)."""
        if self._kept_dirty:
            self._kept_dirty = False
            self._refresh_kept()
        now = self.clock()
        due = {a for a, f in self._folders.items()
               if f.kept and f.state == "failed" and f.retry_at and f.retry_at <= now}
        batch, self._queue = (self._queue | due), set()
        await asyncio.gather(*(self.sync(*address) for address in sorted(batch)))

    def _refresh_kept(self) -> None:
        """Every folder of every organization this machine syncs is kept,
        except the ones disabled here (v12). A folder whose row is gone is
        forgotten."""
        try:
            folders = set(self.kept())
        except Exception:
            logger.warning("shared folders: folder rows unreadable", exc_info=True)
            return
        for address in [a for a in self._folders if a not in folders]:
            if not self._folders[address].lock.locked():
                del self._folders[address]
        for address in sorted(folders):
            known = address in self._folders
            folder = self._folder(*address)
            if self.disabled.is_disabled(*address):
                folder.kept = False
                if folder.state != "disabled":
                    self._set(folder, "disabled")
                continue
            folder.kept = True
            if folder.state == "disabled":
                self._set(folder, "behind")
            if not known:
                self._drop_stale_catch_ups(folder)
            self._queue.add(address)

    async def drop_org(self, org: str) -> None:
        """Stop syncing and serving every folder of organization *org* here,
        as its organization removed this machine (the host's close-out,
        auto-od8ch; *kept* must already omit it): each folder is no longer
        kept, a pass in flight finishes, and it is forgotten. Its copy is
        the caller's to destroy."""
        for address in [a for a in self._folders if a[0] == org]:
            folder = self._folders[address]
            folder.kept = False
            self._queue.discard(address)
            async with folder.lock:
                self._folders.pop(address, None)

    def _drop_stale_catch_ups(self, folder: _Folder) -> None:
        """Catch-up deltas left by an earlier process lost their idle watch:
        nobody is pulling them now, so release them."""
        for path in sorted(folder.dir.deltas.glob(CATCH_UP_PREFIX + "*")) \
                if folder.dir.deltas.is_dir() else ():
            self._drop(path)

    def _folder(self, org: str, folder_id: str) -> _Folder:
        address = (org, folder_id)
        folder = self._folders.get(address)
        if folder is None:
            folder = _Folder(org, folder_id, st.FolderDir(folder_root(org, folder_id, root=self.root)))
            self._folders[address] = folder
            suspended = self.suspensions.read(org, folder_id)
            if suspended:
                folder.state = "suspended"
                folder.reason = suspended.get("reason")
                folder.detail = suspended.get("detail")
                folder.failures = int(suspended.get("failures") or 0)
        return folder

    # ── one folder ──────────────────────────────────────────────────────

    @contextlib.asynccontextmanager
    async def at_head(self, org: str, folder_id: str, *, timeout: float):
        """Hold the folder's lock with this machine's copy at the head row's
        manifest, yielding ``(local_state, head)``: the lease host takes a
        writer's hard-linked lower here, so no apply is mid-rename. Raises
        :class:`TimeoutError` when the copy has not reached the head in
        *timeout* seconds (the head is still being pulled, or cannot be)."""
        folder = self._folder(org, folder_id)
        deadline = self.clock() + timeout
        while True:
            await self.sync(org, folder_id)
            async with folder.lock:
                head = self.read_head(org, folder_id)
                local = folder.dir.read_state()
                if head is None or (local is not None
                                    and local.manifest_sha256 == head["manifest_sha256"]):
                    yield local, head
                    return
            if self.clock() >= deadline:
                raise TimeoutError(f"{org}/{folder_id} has not reached the head here")
            await asyncio.sleep(1.0)

    async def sync(self, org: str, folder_id: str) -> None:
        folder = self._folder(org, folder_id)
        if not folder.kept or folder.state in ("suspended", "disabled"):
            return                             # only resume() / enable() restart these
        if folder.lock.locked():
            folder.dirty = True                # run again after this pass
            return
        async with folder.lock:
            while True:
                folder.dirty = False
                await self._sync_locked(folder)
                if not folder.dirty:
                    return

    async def _sync_locked(self, folder: _Folder) -> None:
        try:
            head = self.read_head(folder.org, folder.folder_id)
        except Exception as exc:
            return self._fail(folder, "head_unreadable", str(exc))
        local = folder.dir.read_state()
        if head is None:
            folder.head_generation = None
            return self._set(folder, "current")
        from tools.network import folderkit
        if not folderkit.is_sha(head.get("manifest_sha256")):
            return self._fail(folder, "head_unreadable", "the head row names no manifest hash")
        folder.head_generation = int(head["generation"])
        if local is not None and local.manifest_sha256 == head["manifest_sha256"]:
            if local.generation != folder.head_generation:
                # Same contents under another number (a lost concurrent
                # commit re-committed identically): show the head's number.
                folder.dir.write_state(st.LocalState(
                    folder.head_generation, local.manifest_sha256, local.applied_at,
                    local.synced_elsewhere))
            return self._set(folder, "current")
        self._set(folder, "behind")
        async with self._apply_slots:
            await self._update(folder, head, local)

    async def _update(self, folder: _Folder, head: dict, local: st.LocalState | None,
                      *, join: bool = False) -> None:
        from tools.network import folderkit

        to_sha = head["manifest_sha256"]
        from_sha = None if (join or local is None) else local.manifest_sha256
        folder.transfer = _Transfer(int(head["generation"]), self.clock())
        self._set(folder, "syncing")
        staging = folder.dir.fresh_staging()
        held = folder.dir.delta(from_sha, to_sha)
        catch_up_name = None
        pulled_from: list[str] = []
        own_commit = False
        try:
            if held.exists():
                obj = held                     # held already: this machine's commit
                own_commit = True
            else:
                pulled = await self._pull(folder, head, from_sha, staging, held)
                if pulled is None:
                    return
                obj, name, pulled_from = pulled
                if obj != held:
                    catch_up_name = name
            current = folder.dir.current
            current.mkdir(parents=True, exist_ok=True)
            work = staging / "apply"
            work.mkdir()
            await asyncio.to_thread(
                folderkit.apply, obj, current, from_sha, folder.dir.indexes(), work_dir=work,
                expect_head=to_sha)
            if join:
                await asyncio.to_thread(st.remove_unindexed, folder.dir, to_sha)
        except folderkit.LocalDamage as exc:
            if join:
                return self._fail(folder, "apply_failed", str(exc))
            logger.warning("shared folder %s/%s: local damage (%s); pulling the whole folder",
                           folder.org, folder.folder_id, exc)
            folder.dir.clear_state()
            return await self._update(folder, head, None, join=True)
        except TransferUnavailable as exc:
            return self._fail(folder, "transfer_unavailable", str(exc))
        except OSError as exc:
            reason = "disk_full" if getattr(exc, "errno", None) == 28 else "apply_failed"
            return self._fail(folder, reason, str(exc))
        except folderkit.DesyncError as exc:
            return self._fail(folder, "snapshot_tool_failed", str(exc)[-400:])
        except folderkit.FolderError as exc:
            return self._fail(folder, "apply_failed", str(exc))
        finally:
            if catch_up_name is not None:
                self._unseed(catch_up_name)    # a catch-up is not kept after use
            shutil.rmtree(folder.dir.staging, ignore_errors=True)
        # Another machine has this generation if it came from one; this
        # machine's own commit waits for a puller's report (v15).
        folder.dir.write_state(st.LocalState(int(head["generation"]), to_sha,
                                             int(self.clock()), synced_elsewhere=not own_commit))
        await asyncio.to_thread(self._retain, folder, to_sha)
        folder.transfer = None
        folder.failures = 0
        self._set(folder, "current")
        if pulled_from:
            await self._report_applied(folder, to_sha, pulled_from)

    async def _report_applied(self, folder: _Folder, manifest: str,
                              machines: list[str]) -> None:
        """Tell the machines this generation was pulled from that this one
        has it now: one small message to each of them and no one else, so a
        holder whose only copy it was knows it no longer is (v15). Nothing
        after this machine's own commit. Best effort: an unreported
        generation only makes a disable warning say "may be the only copy"."""
        try:
            await self.transfer.ask_holders(DeltaRequest(
                folder.org, folder.folder_id, manifest, None, applied=True),
                machines=sorted(set(machines)))
        except Exception:
            logger.info("shared folder %s/%s: 'applied' not reported",
                        folder.org, folder.folder_id, exc_info=True)

    async def _pull(self, folder: _Folder, head: dict, from_sha: str | None,
                    staging: Path, held: Path) -> tuple[Path, str] | None:
        """Ask holders for the head given this machine's manifest and fetch
        the answer: ``(file, name, pulled_from)``, or None after reporting
        why not. Over the relay a catch-up is fetched inside the ask, so the
        ask reports progress too."""
        request = DeltaRequest(folder.org, folder.folder_id, head["manifest_sha256"], from_sha)
        progress = lambda p: self._progress(folder, p)  # noqa: E731
        replies = await self.transfer.ask_holders(request, progress=progress)
        if from_sha is not None and not _objects(replies) and any(
                r.kind == "need_manifest" for r in replies):
            # No holder has this machine's index: provide it.
            bundle = folder.dir.indexes().bundle(from_sha, staging / "manifest.bundle")
            offered = await self.transfer.offer(Path(bundle.path), org=folder.org)
            request = DeltaRequest(folder.org, folder.folder_id, head["manifest_sha256"],
                                   from_sha, offered)
            try:
                replies = await self.transfer.ask_holders(request, progress=progress)
            finally:
                self._unseed(offered)
        objects = _objects(replies)
        if not objects:
            reason = "holder_refused" if any(r.kind != "not_holder" for r in replies) \
                else "no_holders"
            self._fail(folder, reason, f"{len(replies)} machine(s) answered")
            return None
        name, holders = objects
        folder.transfer.total_bytes = max(r.size for r in replies if r.object_id == name)
        folder.transfer.peers = len(holders)
        # The commit delta (named by the head row) is fetched into deltas/:
        # this machine then holds and serves it until the next commit.
        commit = name == head.get("delta_sha256")
        out = held if commit else staging / "delta.obj"
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            pulled_from = await self.transfer.fetch(name, out, org=folder.org,
                                                    on_progress=progress)
        except TransferUnavailable:
            raise
        except Exception as exc:
            self._fail(folder, "transfer_failed", str(exc))
            return None
        if commit:
            self._names[out] = name
        return out, name, list(pulled_from or holders)

    def _retain(self, folder: _Folder, current_sha: str) -> None:
        """After reaching *current_sha*: drop every delta that does not lead
        here (the previous commit delta, and catch-ups for an old head this
        machine can no longer serve), and trim old manifests."""
        try:
            for path in st.deltas_not_to(folder.dir, current_sha):
                self._drop(path)
            st.retain_manifests(folder.dir, current_sha)
        except Exception:
            logger.warning("shared folder %s/%s: retention failed",
                           folder.org, folder.folder_id, exc_info=True)

    def _drop(self, path: Path) -> None:
        """Stop holding a delta file and delete it."""
        name = self._names.pop(path, None)
        if name is None and path.is_file():
            try:
                name = st.sha256_file(path)
            except OSError:
                name = None
        if name is not None:
            self._unseed(name)
        path.unlink(missing_ok=True)

    def _unseed(self, name: str) -> None:
        try:
            self.transfer.unseed(name)
        except Exception:
            logger.debug("unseed %s failed", name, exc_info=True)

    # ── serving other machines ──────────────────────────────────────────

    async def answer(self, request: DeltaRequest, asker: str) -> HolderAnswer:
        """Answer another org machine's "head, given my manifest". The
        transfer layer authenticates *asker* as a machine of
        ``request.org`` before calling this."""
        from tools.network import folderkit

        folder = self._folders.get((request.org, request.folder_id))
        fdir = folder.dir if folder else st.FolderDir(
            folder_root(request.org, request.folder_id, root=self.root))
        local = fdir.read_state()
        disabled = folder is not None and folder.state == "disabled"
        if request.applied:
            # A puller has this generation now: so does another machine.
            if local is not None and not disabled and not local.synced_elsewhere \
                    and local.manifest_sha256 == request.to_manifest:
                fdir.write_state(st.LocalState(local.generation, local.manifest_sha256,
                                               local.applied_at, synced_elsewhere=True))
                if folder is not None:
                    self._emit(folder)
            return HolderAnswer("ack")
        busy = folder is not None and folder.state == "syncing"
        if local is None or busy or disabled or local.manifest_sha256 != request.to_manifest:
            return HolderAnswer("not_holder")
        commit = fdir.delta(request.from_manifest, request.to_manifest)
        if commit.exists():
            return HolderAnswer("object", commit)
        indexes = fdir.indexes()
        if request.from_manifest and not indexes.has_index(request.from_manifest):
            if not request.from_bundle_object:
                return HolderAnswer("need_manifest")
            if not await self._import_offered(fdir, request):
                return HolderAnswer("need_manifest")
        if request.from_manifest:
            st.touch_manifest(fdir, request.from_manifest)
        try:
            path = await self._built_catch_up(fdir, request)
        except folderkit.LocalDamage:
            # This machine's copy is damaged: not a holder; it re-pulls.
            fdir.clear_state()
            self._queue.add((request.org, request.folder_id))
            if self._wake:
                self._wake.set()
            return HolderAnswer("not_holder")
        return HolderAnswer("object", path, catch_up=True,
                            on_idle=lambda name, p=path: self._catch_up_idle(p, name))

    def _catch_up_idle(self, path: Path, name: str) -> None:
        """No machine pulls this catch-up delta any more: release it."""
        self._names[path] = name
        self._drop(path)

    async def _import_offered(self, fdir: st.FolderDir, request: DeltaRequest) -> bool:
        from tools.network import folderkit

        if not folderkit.is_sha(request.from_manifest):
            return False
        bundle = fdir.root / "incoming" / f"{request.from_manifest}.bundle"
        bundle.parent.mkdir(parents=True, exist_ok=True)
        try:
            await self.transfer.fetch(request.from_bundle_object, bundle, org=request.org,
                                      on_progress=lambda _p: None)
            imported = await asyncio.to_thread(fdir.indexes().import_bundle, bundle)
        except Exception:
            logger.info("shared folder %s/%s: offered index not imported",
                        request.org, request.folder_id, exc_info=True)
            return False
        finally:
            self._unseed(request.from_bundle_object)
            bundle.unlink(missing_ok=True)
        return imported == request.from_manifest

    async def _built_catch_up(self, fdir: st.FolderDir, request: DeltaRequest) -> Path:
        """A catch-up delta for (from, to) -- or the whole folder when from
        is None -- built once however many ask: two machines behind at the
        same generation get the same bytes and join one transfer."""
        from tools.network import folderkit

        path = fdir.deltas / (CATCH_UP_PREFIX + fdir.delta(
            request.from_manifest, request.to_manifest).name)
        if path.exists():
            return path
        key = (request.org, request.folder_id, request.from_manifest, request.to_manifest)
        pending = self._builds.get(key)
        if pending is not None:
            return await asyncio.shield(pending)
        future = asyncio.get_running_loop().create_future()
        self._builds[key] = future
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".building")
            await asyncio.to_thread(
                folderkit.build_delta, fdir.current, request.to_manifest,
                request.from_manifest, fdir.indexes(), tmp)
            os.replace(tmp, path)
            future.set_result(path)
            return path
        except BaseException as exc:
            future.set_exception(exc)
            future.exception()                 # retrieved: no "never retrieved" noise
            raise
        finally:
            self._builds.pop(key, None)

    def adopt_commit_delta(self, org: str, folder_id: str, parent_sha: str | None,
                           head_sha: str, obj: Path) -> Path:
        """The host that ran a commit hands over its delta (v6 "Commit"):
        this machine applies it with no network and serves it, by the name
        the head row gives, until the next commit."""
        fdir = self._folder(org, folder_id).dir
        target = fdir.delta(parent_sha, head_sha)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".adopting")
        shutil.copyfile(obj, tmp)
        os.replace(tmp, target)
        return target

    # ── status (the Shared mounts screen's ``local``) ───────────────────

    def local_status(self, org: str) -> dict[str, dict]:
        """``{folder_id: local}`` for every folder of *org* this machine
        knows, in the screen's shape: ``{state, generation, synced_elsewhere,
        head_generation?, reason?, detail?, failures?, transfer?}``. ``state`` is one of
        current, behind, syncing, failed, suspended, disabled."""
        now = self.clock()
        return {folder_id: self._local(folder, now)
                for (folder_org, folder_id), folder in sorted(self._folders.items())
                if folder_org == org}

    def _local(self, folder: _Folder, now: float) -> dict:
        local = folder.dir.read_state()
        body: dict = {"state": folder.state,
                      "generation": local.generation if local else 0,
                      # The disable confirmation warns when false (v15).
                      "synced_elsewhere": bool(local and local.synced_elsewhere)}
        if folder.head_generation is not None:
            body["head_generation"] = folder.head_generation
        if folder.state in ("failed", "suspended"):
            body["reason"] = folder.reason
            if folder.detail:
                body["detail"] = folder.detail
            body["failures"] = folder.failures
        if folder.state == "syncing" and folder.transfer is not None:
            body["transfer"] = folder.transfer.as_local(now)
        return body

    def _set(self, folder: _Folder, state: str) -> None:
        changed = folder.state != state
        folder.state = state
        if state not in ("failed", "suspended"):
            folder.reason = folder.detail = None
        if state != "syncing":
            folder.transfer = None
        if changed:
            folder.since = self.clock()
            self._emit(folder)

    def _fail(self, folder: _Folder, reason: str, detail: str = "") -> None:
        """A failed attempt: retry after 30 s, doubling to 10 minutes; after
        the first failure and 10 retries, suspend (only resume() restarts)."""
        assert reason in REASONS, reason
        folder.failures += 1
        folder.reason, folder.detail = reason, ((detail or "")[:2000] or None)
        folder.transfer = None
        previous = folder.state
        if folder.failures > MAX_RETRIES:
            folder.state = "suspended"
            folder.retry_at = 0.0
            self.suspensions.write(folder.org, folder.folder_id, {
                "reason": reason, **({"detail": folder.detail} if folder.detail else {}),
                "failures": folder.failures, "suspended_at": int(self.clock())})
            logger.warning("shared folder %s/%s suspended after %d failed attempts: %s %s",
                           folder.org, folder.folder_id, folder.failures, reason, detail)
        else:
            folder.state = "failed"
            folder.retry_at = self.clock() + min(
                BACKOFF_MAX_S, BACKOFF_MIN_S * 2 ** (folder.failures - 1))
            logger.info("shared folder %s/%s failed (%d): %s %s", folder.org,
                        folder.folder_id, folder.failures, reason, detail)
        if folder.state != previous:
            folder.since = self.clock()
        self._emit(folder)

    def resume(self, org: str, folder_id: str) -> dict:
        """The manual Resume (Shared mounts screen, ``graph folder resume``):
        clear a suspension, reset the failure count and try now. Returns
        ``{"local": ..., "resumed": bool}``; resuming a folder that is not
        suspended changes nothing and says so."""
        folder = self._folder(org, folder_id)
        resumed = folder.state == "suspended"
        if resumed:
            self.suspensions.clear(org, folder_id)
            folder.failures = 0
            folder.retry_at = 0.0
            self._set(folder, "behind")
            self._queue.add((org, folder_id))
            if self._wake is not None:
                self._wake.set()
        return {"local": self._local(folder, self.clock()), "resumed": resumed}

    async def disable(self, org: str, folder_id: str) -> dict:
        """The per-machine toggle, off (v12; the screen confirms first): stop
        syncing the folder, stop serving it, and delete this machine's copy
        -- ``current/`` itself included, since an existing copy directory is
        what the lease's acquire reads as "has a copy" -- its indexes and its
        deltas. Sessions' working directories (``work/``) and writers'
        lowers are left to their owners. Returns ``{local, changed}``."""
        folder = self._folder(org, folder_id)
        changed = folder.state != "disabled"
        self.disabled.disable(org, folder_id, now=int(self.clock()))
        folder.kept = False
        async with folder.lock:                # let a pass in flight finish
            self.suspensions.clear(org, folder_id)
            folder.failures = 0
            await asyncio.to_thread(self._delete_copy, folder)
            folder.head_generation = None
            self._set(folder, "disabled")
        return {"local": self._local(folder, self.clock()), "changed": changed}

    async def enable(self, org: str, folder_id: str) -> dict:
        """The per-machine toggle, on: pull the whole folder again. Returns
        ``{local, changed}``."""
        folder = self._folder(org, folder_id)
        changed = folder.state == "disabled" or self.disabled.is_disabled(org, folder_id)
        if changed:
            self.disabled.enable(org, folder_id)
            folder.kept = True
            folder.failures = 0
            folder.retry_at = 0.0
            self._set(folder, "behind")
            self._queue.add((org, folder_id))
            if self._wake is not None:
                self._wake.set()
        return {"local": self._local(folder, self.clock()), "changed": changed}

    def _delete_copy(self, folder: _Folder) -> None:
        fdir = folder.dir
        for path in sorted(fdir.deltas.iterdir()) if fdir.deltas.is_dir() else ():
            self._drop(path)                   # unseed, then delete
        # Unlinking only: a running writer's hard-link lower keeps its files.
        for sub in (fdir.current, fdir.index_root, fdir.deltas, fdir.staging,
                    fdir.root / "incoming"):
            shutil.rmtree(sub, ignore_errors=True)
        fdir.clear_state()

    def _progress(self, folder: _Folder, progress: Progress) -> None:
        transfer = folder.transfer
        if transfer is None:
            return
        # Numbers only move forward within one transfer.
        transfer.received_bytes = max(transfer.received_bytes, int(progress.received_bytes))
        transfer.total_bytes = max(transfer.total_bytes, int(progress.total_bytes))
        if progress.peers:
            transfer.peers = int(progress.peers)
        if progress.rate is not None:
            transfer.rate = float(progress.rate)
        if progress.eta is not None:
            transfer.eta = float(progress.eta)
        now = self.clock()
        if now - transfer.published_at >= PROGRESS_INTERVAL_S:
            transfer.published_at = now
            self._emit(folder)

    def _emit(self, folder: _Folder) -> None:
        if self.publish is None:
            return
        try:
            self.publish(STATUS_TOPIC, {
                "org": folder.org,
                "folder": {"id": folder.folder_id, "local": self._local(folder, self.clock())},
            })
        except Exception:
            logger.warning("shared-folder status publish failed", exc_info=True)


# ── this machine's instance ──────────────────────────────────────────────
#
# One FolderService per dashboard process, started at activation beside the
# fleet-sync scheduler; readers in the same process -- the Shared mounts
# screen's API -- reach it here.

_dashboard_service: FolderService | None = None


def install_dashboard_service(service: FolderService | None) -> None:
    """Set (or, with None, clear) this process's folder service."""
    global _dashboard_service
    _dashboard_service = service


def dashboard_service() -> FolderService | None:
    """This machine's folder service, or None when it is not running here."""
    return _dashboard_service


def machine_local_status(org: str) -> dict[str, dict] | None:
    """``{folder_id: local}`` for *org* on this machine (see
    :meth:`FolderService.local_status`), or None when no folder service runs
    in this process -- the caller says so rather than showing a state
    nothing here measured."""
    service = _dashboard_service
    return None if service is None else service.local_status(org)


async def start_dashboard_service(*, publish: Callable[[str, dict], object] | None = None
                                  ) -> FolderService:
    """Start this machine's folder service over the fleet transfer (the
    dashboard calls it at activation, after the fleet-sync scheduler)."""
    from .interfaces import FleetTransferAdapter

    if _dashboard_service is not None:
        return _dashboard_service
    machine = ""
    try:
        from tools.network import machine_boot
        machine = machine_boot.machine_id() or ""
    except Exception:
        logger.debug("shared folders: no fleet machine id yet", exc_info=True)
    service = FolderService(transfer=FleetTransferAdapter(), publish=publish, machine=machine)
    service.start()
    install_dashboard_service(service)
    return service


async def stop_dashboard_service() -> None:
    service = _dashboard_service
    install_dashboard_service(None)
    if service is not None:
        await service.stop()


def _objects(replies: Iterable[DeltaReply]) -> tuple[str, list[str]] | None:
    """The object name most holders answered with, and those holders.
    Deterministic packing means every holder answers with the same name; a
    minority name (a holder on a different desync build) is left out."""
    replies = [r for r in replies if r.kind == "object" and r.object_id]
    if not replies:
        return None
    name, _count = Counter(r.object_id for r in replies).most_common(1)[0]
    return name, sorted({r.machine for r in replies if r.object_id == name})


def _read_head_row(org: str, folder_id: str) -> dict | None:
    from tools.graph import ops
    row = ops.read_set_key(SHARED_FOLDER_HEAD_SET_ID, folder_id, org=org, peers=[])
    payload = (row or {}).get("payload")
    return payload if isinstance(payload, dict) else None


__all__ = [
    "CATCH_UP_PREFIX", "FolderService", "MAX_RETRIES", "MachineSuspensions",
    "REASONS", "STATUS_TOPIC",
    "dashboard_service", "install_dashboard_service", "machine_local_status",
    "start_dashboard_service", "stop_dashboard_service",
]
