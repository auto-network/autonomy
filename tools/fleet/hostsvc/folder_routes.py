"""The host's shared-folder routes for its microVM sessions (bead auto-z766l;
design graph://e76eed17-f80 §8.3, §8.4 C1-C8, §8.5; graph://f7dc2e42-622 §B,
§C).

For a container session one process, the dashboard's lease host
(tools/dashboard/shared_folder_host.py), runs every step of a lease and a
commit. For a VM session the folder's copy and the commit pipeline are on the
session's host, and the authority (the lease row, the approval, the head row)
is on the session's dashboard (§B). These routes are the host's steps, called
by the session's dashboard over the existing ``api`` op, on
``/api/session/{session}/folder/{genesis}/{folder_id}/{verb}`` (the contract
agreed with the dashboard half, auto-kp5u3). They carry names, hashes and
sizes only: the candidate moves guest -> host over vsock, deltas by the
existing transfer.

* ``GET copy`` -> ``{has_copy, manifest}``.
* ``POST grant {head}`` -> ``{base, working_path}``: refused
  ``not_at_manifest`` unless this host's copy is at *head* (the dashboard
  retries); the writer's copy is cloned from that version's snapshot (a
  folder with no version: its empty volume's, :data:`folder_writer.NO_VERSION`)
  and the base placed. Idempotent: an existing writer's copy is answered with
  the base it was made from (restart recovery is dashboard-driven, §8.5).
* ``POST begin {}`` -> ``{commit_dir}``: the base checked against the head
  row, the copy frozen; this host thaws it after ``FREEZE_S``.
* ``POST prepare {release}`` -> ``{commit_id, base, manifest,
  candidate_sha256, candidate_bytes, folder_bytes, changed, deleted}`` or
  ``{no_changes: true}``: thawed, the candidate taken (``files.get``, no cap)
  and inspected; nothing applied.
* ``POST process {commit_id}`` -> ``{manifest_sha256, delta_sha256,
  delta_bytes, folder_bytes}``: staged, applied, verified, re-chopped and
  compared; on a match the delta is adopted (the folder service serves it)
  and the writer's base moves to the new manifest.
* ``POST published {commit_id, generation, release}`` -> ``{}``: the head row
  is written; the copy released, or the new base placed.
* ``POST abandon {commit_id}`` -> ``{}``: the candidate and the delta,
  adopted or not, are deleted. Idempotent. No timer deletes an adopted delta
  (T8): only this, or the folder service's ``_retain`` at a different head.
* ``POST release {discard_uncommitted}`` -> ``{}``: refused
  ``uncommitted_changes`` when the copy is dirty and the discard is not
  asked; the writer's copy destroyed (a guest that does not unmount keeps it
  attached until its VM stops, T3).

A refusal is a non-200 ``{"error": <code>, "detail": <text>}``. State here
is per process: a holding is found again by its clone at the next grant; a
prepared commit is not, and is prepared again (T7).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import remote_api
from tools.dashboard.shared_folder_host import FREEZE_S, Prepared, _has_copy
from tools.fleet.hostsvc.folder_writer import NO_VERSION, FirecrackerWriterCopies, commit_path
from tools.network.shared_folders import candidate as candidate_mod
from tools.network.shared_folders import paths as folder_paths
from tools.network.shared_folders import state as folder_state
from tools.network.shared_folders.writer import WriterCopyError

logger = logging.getLogger(__name__)
#: How long one process() call waits for its commit's processing (below the
#: dashboard's ~30 s forward bound), and how many finished results are kept.
PROCESS_WAIT_S = 20.0
#: How long a begin waits for the head row of a version this host just
#: published, and how often it looks (auto-cfbfg).
HEAD_ARRIVAL_S = 20.0
HEAD_POLL_S = 0.5
PROCESSED_KEPT = 64

#: How long process waits for this host's copy to be at the head (the
#: container's _rebuild timeout).
REBUILD_HEAD_WAIT_S = 60


class FolderRefused(Exception):
    def __init__(self, code: str, detail: str, status: int = 409):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.status = code, detail, status


@dataclass
class Holding:
    base: str | None
    frozen: bool = False
    thaw_task: asyncio.Task | None = None
    commit: Prepared | None = None
    #: The manifest this host published as the copy's base, until the head
    #: row naming it arrives here (fleet sync): a begin waits for it.
    published: str | None = None


class HostFolders:
    """The host's half of each lease and commit of its VM sessions. Bound to
    the host's fleet runtime (its folder service, volumes and folders root)
    once that runs (:meth:`bind`)."""

    def __init__(self, life=None, guests=None, *, writers=None, folder_service=None,
                 volumes=None, root: Path | None = None, clock=time.time):
        self.life, self.guests = life, guests
        self.writers = writers
        self.folder_service = folder_service or (lambda: None)
        self.volumes = volumes
        self.root = root
        self.clock = clock
        self._holdings: dict[tuple[str, str, str], Holding] = {}
        # Commits being processed (their tasks) and processed (their results
        # or refusals, a few kept): process() is asked again until done.
        self._processing: dict[str, asyncio.Task] = {}
        self._processed: dict[str, object] = {}

    def bind(self, runtime) -> None:
        """The host's fleet runtime (fleet_runtime.HostFleetRuntime)."""
        self.folder_service = lambda: runtime.folders
        self.volumes = runtime.volumes
        self.root = runtime.folders_root
        if self.writers is None:
            self.writers = FirecrackerWriterCopies(self.life, self.guests, runtime.volumes)

    # ---- helpers ---------------------------------------------------------------
    def _fdir(self, org: str, folder_id: str) -> folder_state.FolderDir:
        return folder_state.FolderDir(folder_paths.folder_root(org, folder_id, root=self.root))

    def _service(self):
        service = self.folder_service()
        if service is None:
            raise FolderRefused("folder_service_unavailable", "the folder service is not running", 503)
        return service

    def _held(self, session: str, org: str, folder_id: str) -> Holding:
        holding = self._holdings.get((session, org, folder_id))
        if holding is None:
            # The holdings live in memory, and the host service restarts on
            # every update while its VMs (and their writers' copies) keep
            # running: a copy that exists is adopted with the base its clone
            # records, as a grant adopts one (SJC-3, 2026-11-29: a lease held
            # across two restarts answered not_holder to every commit).
            try:
                exists, base = self.writers.base(org, folder_id, session)
            except Exception:
                exists, base = False, None
            if exists:
                holding = self._holdings.setdefault((session, org, folder_id), Holding(base))
                self._after_restart(session, org, folder_id)
        if holding is None:
            raise FolderRefused("not_holder", "this session holds no writer's copy of the folder here")
        return holding

    def _after_restart(self, session: str, org: str, folder_id: str) -> None:
        """A holding adopted after a restart lost whatever commit was in
        flight (auto-zpbpr): its copy may still be frozen by a begin whose
        thaw timer died with the old service, so it is thawed (harmless when
        it was not frozen), and that commit's candidate and staging are
        removed (the lease makes this session the folder's only writer, so
        they can only be the lost commit's). The session's command then
        starts the commit again."""
        try:
            self.writers.thaw(org, folder_id, session)
        except Exception:
            logger.warning("shared folder %s/%s: thawing %s's copy after a restart failed",
                           org[:12], folder_id, session, exc_info=True)
        root = self._fdir(org, folder_id).root
        for leftover in (root / "commits").glob("*.candidate"):
            leftover.unlink(missing_ok=True)
        shutil.rmtree(root / "commit-staging", ignore_errors=True)

    def _check_base(self, holding: Holding, org: str, folder_id: str) -> None:
        head = self._service().read_head(org, folder_id)
        if (head["manifest_sha256"] if head else None) != holding.base:
            raise FolderRefused("head_changed", "the folder's head is not this copy's base")

    async def _await_published_head(self, holding: Holding, org: str, folder_id: str) -> None:
        """When this host just published the copy's base, wait up to
        HEAD_ARRIVAL_S for the head row naming it to reach this host (fleet
        sync, 1-20 s on SJC-4): a commit begun meanwhile was refused
        head_changed though nothing else had changed (auto-cfbfg). A head
        that another commit moved is refused at once, as before."""
        if holding.published is None or holding.published != holding.base:
            return
        deadline = self.clock() + HEAD_ARRIVAL_S
        while True:
            head = await asyncio.to_thread(self._service().read_head, org, folder_id)
            if (head["manifest_sha256"] if head else None) == holding.base:
                holding.published = None
                return
            if self.clock() >= deadline:
                return                      # _check_base refuses it
            await asyncio.sleep(HEAD_POLL_S)

    def _commit(self, holding: Holding, commit_id) -> Prepared:
        commit = holding.commit
        if commit is None or commit.commit_id != commit_id or commit.state == "dropped":
            raise FolderRefused("unknown_commit", "no such prepared commit; prepare again", 404)
        return commit

    # ---- the verbs ---------------------------------------------------------------
    def copy(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        local = self._fdir(org, folder_id).read_state()
        return {"has_copy": _has_copy(org, folder_id, root=self.root),
                "manifest": local.manifest_sha256 if local else None}

    async def grant(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        head = body.get("head")
        service = self._service()
        exists, base = await asyncio.to_thread(self.writers.base, org, folder_id, session)
        if exists:
            if (session, org, folder_id) not in self._holdings:
                # The copy outlived the service that granted it (an update's
                # restart; the dashboard grants again): recover as _held does.
                await asyncio.to_thread(self._after_restart, session, org, folder_id)
            working = await asyncio.to_thread(self.writers.create, org, folder_id, session,
                                              None, base, 0)
            # A grant answers only with the base placed (C1): an earlier
            # grant may have made the copy and failed to place it.
            head_row = service.read_head(org, folder_id)
            await asyncio.to_thread(self.writers.place_base, org, folder_id, session,
                                    self._fdir(org, folder_id).indexes(), base,
                                    int(head_row["generation"]) if head_row else 0)
        else:
            try:
                async with service.at_head(org, folder_id, timeout=0) as (local, head_row):
                    base = local.manifest_sha256 if local else None
                    if base != head:
                        raise TimeoutError
                    snapshot = await asyncio.to_thread(self.volumes.snapshot, org, folder_id,
                                                       base or NO_VERSION)
                    generation = int(head_row["generation"]) if head_row else 0
                    folder_bytes = int(head_row.get("folder_bytes", 0)) if head_row else 0
            except TimeoutError:
                raise FolderRefused("not_at_manifest", f"this host's copy is not at {head}") from None
            working = await asyncio.to_thread(self.writers.create, org, folder_id, session,
                                              snapshot, base, folder_bytes)
            await asyncio.to_thread(self.writers.place_base, org, folder_id, session,
                                    self._fdir(org, folder_id).indexes(), base, generation)
            self._holdings[(session, org, folder_id)] = Holding(base)
        holding = self._holdings.setdefault((session, org, folder_id), Holding(base))
        return {"base": holding.base, "working_path": working}

    async def begin(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        holding = self._held(session, org, folder_id)
        if holding.commit is not None and holding.commit.state == "processing":
            raise FolderRefused("commit_in_progress", "a commit is being processed")
        await self._await_published_head(holding, org, folder_id)
        self._check_base(holding, org, folder_id)
        self._drop(holding, org, folder_id)
        if not holding.frozen:
            await asyncio.to_thread(self.writers.freeze, org, folder_id, session)
            holding.frozen = True
            holding.thaw_task = asyncio.create_task(self._thaw_later(holding, session, org, folder_id))
        working = await asyncio.to_thread(self.writers.working_path, org, folder_id, session)
        return {"commit_dir": commit_path(working)}

    async def _thaw_later(self, holding: Holding, session: str, org: str, folder_id: str) -> None:
        await asyncio.sleep(FREEZE_S)
        holding.thaw_task = None
        await self._thaw(holding, session, org, folder_id)

    async def _thaw(self, holding: Holding, session: str, org: str, folder_id: str) -> None:
        if not holding.frozen:
            return
        holding.frozen = False
        if holding.thaw_task is not None and holding.thaw_task is not asyncio.current_task():
            holding.thaw_task.cancel()
        holding.thaw_task = None
        await asyncio.to_thread(self.writers.thaw, org, folder_id, session)

    async def prepare(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        holding = self._held(session, org, folder_id)
        if not holding.frozen:
            raise FolderRefused("not_begun", "begin the commit first")
        await self._thaw(holding, session, org, folder_id)
        self._check_base(holding, org, folder_id)
        fdir = self._fdir(org, folder_id)
        commit_id = "c-" + secrets.token_hex(8)
        taken = fdir.root / "commits" / f"{commit_id}.candidate"
        try:
            await asyncio.to_thread(self.writers.take, org, folder_id, session, taken)
            info = await asyncio.to_thread(candidate_mod.inspect, taken, fdir.indexes())
            if info.base != holding.base:
                raise candidate_mod.CandidateRefused(
                    "not_on_current_version", "the candidate was not built on the current version")
        except candidate_mod.CandidateRefused as exc:
            taken.unlink(missing_ok=True)
            raise FolderRefused(exc.code, str(exc), 422) from None
        if not info.changed and not info.deleted:
            taken.unlink(missing_ok=True)
            return {"no_changes": True}
        holding.commit = Prepared(
            commit_id, holding.base, info.head, fdir.root / "commits" / f"{commit_id}.delta",
            info.sha256, info.size, info.folder_bytes, list(info.changed), list(info.deleted),
            bool(body.get("release")), self.clock(), candidate=taken, info=info)
        return {"commit_id": commit_id, "base": holding.base, "manifest": info.head,
                "candidate_sha256": info.sha256, "candidate_bytes": info.size,
                "folder_bytes": info.folder_bytes, "changed": list(info.changed),
                "deleted": list(info.deleted)}

    async def process(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        """Process the prepared commit (stage, rebuild, adopt, set the base)
        as a task, waiting up to PROCESS_WAIT_S for it: its result, or
        ``{state: processing}`` to be asked again. Processing grows with the
        candidate's files and outlasted the dashboard's ~30 s forward bound
        for ~300 files, so the commit was abandoned (auto-cfbfg). Asking again
        joins the same task; a finished commit's result or refusal is kept
        for the asking."""
        commit_id = body.get("commit_id")
        done = self._processed.get(commit_id)
        if done is not None:
            return self._answer(done)
        task = self._processing.get(commit_id)
        if task is None:
            holding = self._held(session, org, folder_id)
            commit = self._commit(holding, commit_id)
            if commit.state != "prepared":
                raise FolderRefused("commit_in_progress", f"the commit is {commit.state}")
            self._service()
            # In flight from here (every other verb on the commit is refused
            # commit_in_progress): stage -> process -> adopt -> set_base -> the
            # holding's base. A failure after adoption undoes what was completed
            # (the moved base, the adopted delta), as abandon would; any failure
            # drops the commit.
            commit.state = "processing"
            task = asyncio.create_task(self._process_commit(holding, commit, session, org, folder_id))
            self._processing[commit_id] = task
            task.add_done_callback(lambda t, c=commit_id: self._settle(c, t))
        finished, _ = await asyncio.wait({task}, timeout=PROCESS_WAIT_S)
        if not finished:
            return {"state": "processing"}
        return self._answer(self._processed[commit_id])

    def _settle(self, commit_id: str, task: asyncio.Task) -> None:
        self._processing.pop(commit_id, None)
        if task.cancelled():
            self._processed[commit_id] = FolderRefused("commit_dropped", "the processing was cancelled")
        else:
            exc = task.exception()
            self._processed[commit_id] = exc if exc is not None else task.result()
        while len(self._processed) > PROCESSED_KEPT:
            self._processed.pop(next(iter(self._processed)))

    @staticmethod
    def _answer(done):
        if isinstance(done, BaseException):
            raise done
        return done

    async def _process_commit(self, holding: Holding, commit, session: str, org: str,
                              folder_id: str) -> dict:
        service = self._service()
        fdir = self._fdir(org, folder_id)
        adopted = based = False
        try:
            try:
                async with service.at_head(org, folder_id, timeout=REBUILD_HEAD_WAIT_S) as (_l, _h):
                    self._check_base(holding, org, folder_id)
                    staging = await asyncio.to_thread(candidate_mod.stage, fdir.current,
                                                      fdir.root / "commit-staging")
                result = await asyncio.to_thread(
                    candidate_mod.process, commit.candidate, staging, current=commit.base,
                    indexes=fdir.indexes(), out=commit.delta_path, expect=commit.info)
            except candidate_mod.CandidateRefused as exc:
                raise FolderRefused(exc.code, str(exc), 422) from None
            except TimeoutError:
                raise FolderRefused("head_not_reached", "this host is not at the head") from None
            await asyncio.to_thread(service.adopt_commit_delta, org, folder_id, commit.base,
                                    commit.manifest, commit.delta_path)
            adopted = True
            # The writer's base moves before the head row is written (C7), so
            # this host's own head arrival is not taken for another commit.
            await asyncio.to_thread(self.writers.set_base, org, folder_id, session, commit.manifest)
            based = True
            holding.base = commit.manifest
            holding.published = commit.manifest
            commit.state, commit.folder_bytes = "processed", result.folder_bytes
            return {"manifest_sha256": result.manifest_sha256, "delta_sha256": result.delta_sha256,
                    "delta_bytes": result.delta_bytes, "folder_bytes": result.folder_bytes}
        except BaseException:
            try:
                if based:
                    holding.base = commit.base
                    await asyncio.to_thread(self.writers.set_base, org, folder_id, session,
                                            commit.base)
                if adopted:
                    fdir.delta(commit.base, commit.manifest).unlink(missing_ok=True)
            finally:
                self._drop(holding, org, folder_id)
            raise
        finally:
            commit.candidate.unlink(missing_ok=True)
            commit.delta_path.unlink(missing_ok=True)

    async def published(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        holding = self._held(session, org, folder_id)
        commit = self._commit(holding, body.get("commit_id"))
        if commit.state not in ("processed", "committed"):
            raise FolderRefused("not_processed", f"the commit is {commit.state}")
        commit.state, commit.generation = "committed", int(body["generation"])
        if body.get("release"):
            await self._release(holding, session, org, folder_id)
        else:
            await asyncio.to_thread(self.writers.place_base, org, folder_id, session,
                                    self._fdir(org, folder_id).indexes(), holding.base,
                                    commit.generation)
            # What the commit carried is no longer "uncommitted": a release
            # after it is refused only for changes made since.
            await asyncio.to_thread(self.writers.mark, org, folder_id, session)
        return {}

    async def abandon(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        holding = self._holdings.get((session, org, folder_id))
        commit = holding.commit if holding is not None else None
        if commit is not None and commit.commit_id == body.get("commit_id"):
            if commit.state == "processing":
                task = self._processing.get(commit.commit_id)
                if task is None:
                    raise FolderRefused("commit_in_progress", "the commit is being processed; ask again")
                # The dashboard gave the commit up while this host processed it
                # (SJC-4 2026-11-30 20:30-20:35: the task finished anyway and
                # moved the copy's base to a version never published, so every
                # later commit was refused head_changed). The task is cancelled;
                # its rollback restores the base and drops what it adopted.
                task.cancel()
                await asyncio.wait({task}, timeout=PROCESS_WAIT_S)
                return {}
            if commit.state == "processed":
                # Its head row was not written: as if it never happened (C7),
                # the copy's base is again the one it had before process.
                holding.base = commit.base
                await asyncio.to_thread(self.writers.set_base, org, folder_id, session, commit.base)
            self._drop(holding, org, folder_id, adopted=True)
        return {}

    async def release(self, session: str, org: str, folder_id: str, body: dict) -> dict:
        holding = self._holdings.get((session, org, folder_id))
        exists, _base = await asyncio.to_thread(self.writers.base, org, folder_id, session)
        if exists and not body.get("discard_uncommitted") \
                and await asyncio.to_thread(self.writers.dirty, org, folder_id, session):
            raise FolderRefused("uncommitted_changes",
                                "the working copy has uncommitted changes; commit, or release "
                                "with discard_uncommitted to throw them away")
        await self._release(holding, session, org, folder_id)
        return {}

    async def _release(self, holding: Holding | None, session: str, org: str, folder_id: str) -> None:
        # Checked here, with no await before the drop: a process may have
        # begun while release awaited the copy's state.
        if holding is not None and holding.commit is not None and holding.commit.state == "processing":
            raise FolderRefused("commit_in_progress", "a commit is being processed; ask again")
        if holding is not None:
            self._drop(holding, org, folder_id)
            if holding.thaw_task is not None:
                holding.thaw_task.cancel()
        self._holdings.pop((session, org, folder_id), None)
        if not await asyncio.to_thread(self.writers.destroy, org, folder_id, session):
            logger.warning("hostsvc: %s's writer's copy of %s/%s stays attached until its VM "
                           "stops: the guest did not unmount it (T3)", session, org, folder_id)

    def _drop(self, holding: Holding, org: str, folder_id: str, *, adopted: bool = False) -> None:
        """The commit's candidate and working delta go. The adopted delta
        goes only with *adopted*, which abandon alone passes (C7, T8): the
        head row may have been written with only a lost ``published`` call
        to say so, and this host may be its only holder; otherwise the folder
        service's own _retain removes it once a different head is applied."""
        commit = holding.commit
        if commit is None or commit.state in ("committed", "dropped"):
            return
        if commit.state == "processed" and adopted:
            self._fdir(org, folder_id).delta(commit.base, commit.manifest).unlink(missing_ok=True)
        commit.state = "dropped"
        commit.delta_path.unlink(missing_ok=True)
        if commit.candidate is not None:
            commit.candidate.unlink(missing_ok=True)


VERBS = {"copy": "GET", "grant": "POST", "begin": "POST", "prepare": "POST", "process": "POST",
         "published": "POST", "abandon": "POST", "release": "POST"}


def routes(service, folders: HostFolders, callers: tuple, wrong_org: str) -> list:
    """The eight routes, ``@remote(*callers)`` and authorized as the other
    session routes are (``service.authorize``: the caller is the dashboard
    the session's grant names), for a folder of the session's organization."""

    @remote_api.remote(*callers, self_authorizing=True, session_field="session")
    async def handle(request: Request):
        name, org = request.path_params["session"], request.path_params["genesis"]
        folder_id, verb = request.path_params["folder_id"], request.path_params["verb"]
        if VERBS.get(verb) != request.method:
            return JSONResponse({"error": "no_such_verb", "detail": f"{request.method} {verb}"},
                                status_code=404)
        record, refused = await asyncio.to_thread(service.authorize, name,
                                                  request.scope.get(remote_api.SCOPE_KEY))
        if refused is not None:
            return refused
        # graph://d8214670-eb6 Q10: "Accepted only in the organization's
        # scope, from the host the grant names": a folder of another
        # organization than the session's grant is refused.
        if record["grant"].get("org") != org:
            return JSONResponse({"error": wrong_org,
                                 "detail": "the folder is not of the session's organization"},
                                status_code=403)
        body = {}
        if request.method == "POST":
            try:
                body = json.loads(await request.body() or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return JSONResponse({"error": "bad_request", "detail": "the body is a JSON object"},
                                    status_code=400)
        try:
            folder_paths.folder_root(org, folder_id, root=Path("/"))   # names checked
            op = getattr(folders, verb)
            result = op(name, org, folder_id, body)
            if asyncio.iscoroutine(result):
                result = await result
            return JSONResponse(result)
        except FolderRefused as exc:
            return JSONResponse({"error": exc.code, "detail": exc.detail}, status_code=exc.status)
        except WriterCopyError as exc:
            return JSONResponse({"error": "working_copy_failed", "detail": str(exc)}, status_code=500)
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "detail": str(exc)}, status_code=400)
        except Exception as exc:
            # Named, logged with its traceback, and answered as the host's
            # reason: an unexpected failure reached the session as a bare 500
            # with nothing logged (auto-cfbfg: a 1.5 GB prepare, SJC-4
            # 2026-11-30 09:07Z).
            logger.exception("shared folder %s %s/%s %s failed", verb, org[:12], folder_id, name)
            return JSONResponse({"error": "host_error", "detail": f"{type(exc).__name__}: {exc}"[:500]},
                                status_code=500)

    return [Route("/api/session/{session}/folder/{genesis}/{folder_id}/{verb}", handle,
                  methods=["GET", "POST"])]
