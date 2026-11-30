"""The lease and commit host for this machine's sessions
(graph://0fba493b-78d v8, components 2 and 3).

A session asks; the host does the work, because the files are on the host,
the commit delta must be served by the machine's one sync point, and the
approval cannot be enforced inside a session the agent controls.

**Lease.** On a live session's request the host claims the lease Setting
for it (``{session, machine, persona, expires}``), waits one sync round and
reads it back; if another machine's claim won, it backs off. It then waits
until this machine's copy is at the head, takes the writer's copy (a
hard-linked lower under the folder service's lock, and an overlay on the
session's working directory), and renews once a minute while the session
lives. A dead session is not renewed and its lease expires. Whenever the
value stops naming the holder, or a head arrives that is not the holder's
base, the host discards the writer's copy: uncommitted changes are gone.

**Commit** (v21 component 3, one pipeline). A stage inside a held lease. At
the grant the host places the base version's manifest and indexes in the
session's commit directory. *Begin* freezes the copy; inside the session,
desync builds a candidate delta against that base and leaves it in the
commit directory. *Prepare* thaws the copy, takes the candidate and checks
it without applying anything: the lease is held, its base is the current
head, and its size is the commit's impact, which the agent sees. *Confirm*
asks the operator first when that is over :data:`COMMIT_APPROVAL_BYTES`.
Only then does the host apply the candidate onto a hard-linked copy of the
current version in fresh staging (every chunk and file verified), recompute
the manifest and re-chop; the commit proceeds only if the host's delta is
the candidate (same manifest, same bytes). It hands that delta to the folder
service and writes the head row. The holder keeps the lease (its base
becomes the new manifest) or releases it. The host never reads the overlay.

State kept here is per process: holdings are rebuilt at start from this
machine's lease rows and the writers' copies on disk; a prepared commit is
not, and is prepared again after a restart.

**A microVM session** (graph://f7dc2e42-622 part B) runs on a host, and the
folder's copy, the writer's copy and the commit pipeline are on that host.
The same steps run in two places: this lease host keeps the authority (who
may hold, the lease row, the approval, the head row) and calls the session's
host for the rest (:mod:`shared_folder_remote`). ``Holding.host`` names the
host; None is a container session, whose path is unchanged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tools.graph.schemas.shared_folder import SHARED_FOLDER_HEAD_REVISION, SHARED_FOLDER_HEAD_SET_ID
from tools.network.shared_folders import arrival as arrival_mod
from tools.network.shared_folders import candidate as candidate_mod
from tools.network.shared_folders import paths as folder_paths
from tools.network.shared_folders import state as folder_state
from tools.network.shared_folders.lease import (
    CLAIM_WAIT_S,
    RENEW_INTERVAL_S,
    Lease,
    LeaseHeld,
    LeaseStore,
)
from tools.network.shared_folders.writer import WriterCopies, WriterCopyError
from tools.dashboard.shared_folder_remote import NOT_AT_MANIFEST, HostCalls, HostRefused

logger = logging.getLogger(__name__)

#: A commit whose delta is larger than this needs the operator's approval
#: (v8 requirement 3). A constant in code, not a setting.
COMMIT_APPROVAL_BYTES = 100_000_000
#: How long acquire waits for this machine's copy to reach the head.
SYNC_WAIT_S = 600
#: A prepared commit not confirmed within this is dropped.
PREPARED_TTL_S = 3600
#: How often a commit waiting for approval looks at the decision.
APPROVAL_POLL_S = 2.0
#: A copy frozen for a candidate build thaws by itself after this.
FREEZE_S = 600
#: How long a microVM session's commit may take to process on its host.
PROCESS_DEADLINE_S = 30 * 60
#: The pause before asking the host again after an unanswered process call.
PROCESS_RETRY_S = 2.0

STATUS_TOPIC = "shared-folder.lease"


class FolderLeaseError(Exception):
    """A refusal the session sees: ``code`` and an HTTP ``status``."""

    def __init__(self, code: str, message: str, status: int = 409, **detail: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail

    def body(self) -> dict:
        return {"ok": False, "error": self.code, "message": self.message, **self.detail}


@dataclass
class Prepared:
    commit_id: str
    base: str | None
    manifest: str
    delta_path: Path | None            # None when the session's host holds the delta
    delta_sha256: str
    delta_bytes: int
    folder_bytes: int
    changed: list
    deleted: list
    release: bool
    created: float
    state: str = "prepared"            # prepared | awaiting_approval | publishing | committed | dropped
    approval_id: str | None = None
    #: The requesting session's principal: the approval is the session's
    #: request, so it is canceled under the same principal.
    principal: Any = None
    generation: int | None = None
    reason: str | None = None
    #: The session's candidate (host-owned copy) and what inspecting it
    #: found; it is applied only after approval (v21 steps 4-6).
    candidate: Path | None = None
    info: Any = None

    def public(self) -> dict:
        body = {
            "commit_id": self.commit_id, "state": self.state,
            "commit_bytes": self.delta_bytes, "folder_bytes": self.folder_bytes,
            "changed_files": len(self.changed), "deleted_files": len(self.deleted),
            "files": self.changed[:20], "release": self.release,
            "approval_required": self.delta_bytes > COMMIT_APPROVAL_BYTES,
            "limit_bytes": COMMIT_APPROVAL_BYTES,
        }
        if self.approval_id:
            body["approval_id"] = self.approval_id
        if self.generation is not None:
            body["generation"] = self.generation
        if self.reason:
            body["reason"] = self.reason
        return body


@dataclass
class Holding:
    org: str
    folder_id: str
    session: str
    state: str = "claiming"            # claiming | syncing | held | lost | released
    base: str | None = None
    base_generation: int = 0
    reason: str | None = None
    commit: Prepared | None = None
    task: asyncio.Task | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    publishing: bool = False
    #: The mount row declaring the folder: where the session sees its paths.
    mount: dict | None = None
    #: Frozen for a candidate build (begin), until prepare or FREEZE_S.
    frozen: bool = False
    thaw_task: asyncio.Task | None = None
    #: The machine_pub of the host that runs the session's microVM; None for
    #: a container session on this machine.
    host: str | None = None
    #: Where the session writes, as its host reported at the grant.
    host_working_path: str | None = None

    @property
    def address(self) -> tuple[str, str, str]:
        return self.org, self.folder_id, self.session


# ── defaults wired to the dashboard ─────────────────────────────────────


def _tmux_alive(session: str) -> bool:
    import subprocess
    from tools.dashboard import tmux_route
    return subprocess.run(tmux_route.argv(session, "has-session", "-t", session),
                          capture_output=True).returncode == 0


# ── a job as a lease holder (graph://5c028ad6-074 §6.3-6.4; auto-8e3k6) ────

#: A job run's holder (tools/graph/schemas/job.holder_for:
#: job-<workspace>-<name>-<started_at>), never a session's (auto-…, host-…).
JOB_PREFIX = "job-"
PRE_APPROVAL_COMMIT = "shared_folder_commit"


def is_job(holder: str) -> bool:
    return holder.startswith(JOB_PREFIX)


def _job_run(org: str, holder: str) -> tuple[str, dict] | None:
    """``(run key, payload)`` of *org*'s run whose payload.holder is *holder*."""
    from tools.dashboard import jobs
    return jobs.run_for_holder(holder, org)


def _job_definition(org: str, key: str) -> dict | None:
    """Job definition *key* of *org*, only when its row verifies as the
    operator's persona-signed (jobs.signed_definition); else None."""
    from tools.dashboard import jobs
    try:
        return jobs.signed_definition(key, org)
    except jobs.JobRefused as exc:
        logger.warning("shared folders: job definition %s/%s not honoured: %s", org, key, exc)
        return None


def _container_running(container: str) -> bool:
    import subprocess
    r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", str(container)],
                       capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == "true"


def _job_note(org: str, holder: str, note: str) -> None:
    from tools.dashboard import jobs
    jobs.append_note(holder, note, org)


def _runtime_host(session: str) -> str | None:
    """The host that runs *session*'s microVM, or None for a session this
    machine runs (tmux_route.runtime_host)."""
    from tools.dashboard import tmux_route
    return tmux_route.runtime_host(session)


def _vm_live(session: str) -> bool:
    """Whether *session*'s microVM is up, by this dashboard's own record of
    it (microvm_lifecycle keeps the row from the host's events and answers)."""
    from tools.dashboard.dao import dashboard_db
    row = dashboard_db.get_session(session)
    return bool(row) and row.get("state") == "ACTIVE"


async def _vm_reply(host: str, session: str) -> dict | None:
    """The host's ``GET /api/session/{s}/vm`` answer for *session*, or None
    when the host did not give one."""
    from tools.dashboard import remote_api
    status, data, _record = await remote_api.call_json(
        await remote_api.host_target(host, session), "GET", f"/api/session/{session}/vm")
    return data if status == 200 and isinstance(data, dict) else None


def _lease_rows(org: str) -> list[tuple[str, dict]]:
    """``(folder_id, payload)`` of every lease row of *org* held here."""
    from tools.graph import ops
    from tools.network.shared_folders.lease import LEASE_SET_ID
    members = ops.read_set(LEASE_SET_ID, org=org, peers=[])
    return [(str(m.key), dict(getattr(m, "payload", None) or {}))
            for m in getattr(members, "members", []) or []]


def _machine_pub() -> str:
    from tools.dashboard import remote_api
    return remote_api._local_pub() or ""


def _org_persona(org: str) -> str | None:
    from tools.dashboard.live_state import _genesis_for
    from tools.graph import org_ops
    genesis = _genesis_for(org)
    return org_ops.persona_pub_for_org(genesis) if genesis else None


def _session_workspace(session: str) -> str | None:
    from tools.dashboard.dao import dashboard_db
    row = dashboard_db.get_conn().execute(
        "SELECT project FROM tmux_sessions WHERE tmux_name = ?", (session,)).fetchone()
    return row[0] if row else None


def _declared_mount(org: str, folder_id: str, workspace: str | None) -> dict | None:
    """The mount row by which *workspace* declares *folder_id*, or None."""
    if not workspace:
        return None
    from tools.graph import ops
    from tools.graph.schemas.mount import MOUNT_SCHEMA_REVISION_5, SET_ID
    # The current revision: a row written at it is not readable at an older
    # one, and rev-4 rows upconvert (890ab1fbf left this reader at 4, so a
    # mount saved at 5 declared nothing and its folder could not be leased).
    members = ops.read_set(SET_ID, org=org, peers=[], target_revision=MOUNT_SCHEMA_REVISION_5)
    for member in getattr(members, "members", []) or []:
        key = str(getattr(member, "key", ""))
        payload = getattr(member, "payload", None)
        if key.split(":", 1)[0] == workspace and isinstance(payload, dict) \
                and payload.get("shared_folder") == folder_id:
            return payload
    return None


def _read_head(org: str, folder_id: str) -> dict | None:
    from tools.graph import ops
    row = ops.read_set_key(SHARED_FOLDER_HEAD_SET_ID, folder_id, org=org, peers=[])
    payload = (row or {}).get("payload")
    return payload if isinstance(payload, dict) else None


def _write_head(org: str, folder_id: str, payload: dict) -> None:
    from tools.graph import ops
    ops.upsert_by_key(SHARED_FOLDER_HEAD_SET_ID, SHARED_FOLDER_HEAD_REVISION, folder_id,
                      payload, org=org)


def _has_copy(org: str, folder_id: str, *, root: Path | None = None) -> bool:
    """Whether this machine has a copy of the folder: a generation applied
    here, or, for a folder nothing has been committed to yet, its (empty)
    machine copy directory."""
    fdir = folder_state.FolderDir(folder_paths.folder_root(org, folder_id, root=root))
    if fdir.read_state() is not None:
        return True
    return _read_head(org, folder_id) is None and fdir.current.is_dir()


def _folder_service():
    from tools.network.shared_folders.service import dashboard_service
    return dashboard_service()


# ── the host ────────────────────────────────────────────────────────────


class LeaseHost:
    """One per machine. Every collaborator is injectable for tests."""

    def __init__(self, *,
                 copies: WriterCopies | None = None,
                 folder_service: Callable[[], Any] = _folder_service,
                 lease_store: Callable[[str], LeaseStore] | None = None,
                 machine: Callable[[], str] = _machine_pub,
                 persona: Callable[[str], str | None] = _org_persona,
                 alive: Callable[[str], bool] = _tmux_alive,
                 workspace_of: Callable[[str], str | None] = _session_workspace,
                 declared_mount: Callable[[str, str, str | None], dict | None] = _declared_mount,
                 has_copy: Callable[[str, str], bool] | None = None,
                 read_head: Callable[[str, str], dict | None] = _read_head,
                 write_head: Callable[[str, str, dict], None] = _write_head,
                 approvals: Callable[[], Any] | None = None,
                 candidates: Any = candidate_mod,
                 publish: Callable[[str, dict], object] | None = None,
                 root: Path | None = None,
                 clock: Callable[[], float] = time.time,
                 settle_s: float = CLAIM_WAIT_S,
                 sync_wait_s: float = SYNC_WAIT_S,
                 runtime_host: Callable[[str], str | None] = _runtime_host,
                 vm_live: Callable[[str], bool] = _vm_live,
                 host_calls: Any = None,
                 lease_rows: Callable[[str], list] = _lease_rows,
                 host_retry_s: float = 5.0,
                 job_run: Callable[[str, str], tuple[str, dict] | None] = _job_run,
                 job_definition: Callable[[str, str], dict | None] = _job_definition,
                 container_running: Callable[[str], bool] = _container_running,
                 job_note: Callable[[str, str, str], None] = _job_note):
        self.copies = copies or WriterCopies(root=root)
        self.folder_service = folder_service
        self.lease_store = lease_store or (lambda org: LeaseStore(org, clock=clock))
        self.machine = machine
        self.persona = persona
        self.alive = alive
        self.workspace_of = workspace_of
        self.declared_mount = declared_mount
        self.has_copy = has_copy or (lambda org, folder_id: _has_copy(org, folder_id, root=root))
        self.read_head = read_head
        self.write_head = write_head
        self.approvals = approvals or _approvals
        self.candidates = candidates
        self.publish = publish
        self.root = root
        self.clock = clock
        self.settle_s = settle_s
        self.sync_wait_s = sync_wait_s
        self.runtime_host = runtime_host
        self.vm_live = vm_live
        self.host_calls = host_calls or HostCalls()
        self.lease_rows = lease_rows
        self.host_retry_s = host_retry_s
        self.job_run = job_run
        self.job_definition = job_definition
        self.container_running = container_running
        self.job_note = job_note
        self._background: set[asyncio.Task] = set()
        self._holdings: dict[tuple[str, str, str], Holding] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._renewer: asyncio.Task | None = None
        self._unobserve: Callable[[], None] | None = None

    # ── lifecycle ───────────────────────────────────────────────────────

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._unobserve = arrival_mod.observe(self.on_arrival)
        self._renewer = asyncio.create_task(self._renew_loop(), name="shared-folder-lease-renew")

    async def stop(self) -> None:
        if self._unobserve:
            self._unobserve()
        for task in [self._renewer, *(h.task for h in self._holdings.values())]:
            if task is not None:
                task.cancel()

    def adopt_existing(self, orgs: list[str]) -> None:
        """At start: every writer's copy on disk whose lease row still names
        its session on this machine is a holding again; any other copy is
        left over from an ended lease and is destroyed."""
        machine = self.machine()
        for org in orgs:
            org_root = (self.root or folder_paths.store_root()) / org
            try:
                folder_ids = sorted(p.name for p in org_root.iterdir() if p.is_dir())
            except FileNotFoundError:
                continue
            for folder_id in folder_ids:
                lease = self.lease_store(org).holder(folder_id)
                for session in self.copies.sessions(org, folder_id):
                    base = self._read_base(org, folder_id, session)
                    if lease is not None and lease.names(session, machine) and base is not None:
                        holding = Holding(
                            org, folder_id, session, state="held",
                            base=base.get("manifest"),
                            base_generation=int(base.get("generation", 0)),
                            mount=self._mount_quietly(org, folder_id, session))
                        self._holdings[holding.address] = holding
                    else:
                        self._destroy_quietly(org, folder_id, session)

    def remote_leases(self, orgs: list[str]) -> list[Holding]:
        """Every lease row that names this machine and a session running in
        a microVM on a host, as a holding to :meth:`adopt`. Reads only, and
        touches no state of this host: safe to run in a worker thread."""
        machine, found = self.machine(), []
        for org in orgs:
            try:
                rows = self.lease_rows(org)
            except Exception:
                logger.warning("shared folders: lease rows of %s unreadable", org, exc_info=True)
                continue
            for folder_id, payload in rows:
                # One row that cannot be read is skipped and named: this runs
                # at start, and must never keep the lease host from serving.
                try:
                    holding = self._adopt_remote_row(org, folder_id, payload, machine)
                except Exception:
                    logger.warning("shared folders: lease row %s/%s not adopted", org, folder_id,
                                   exc_info=True)
                    continue
                if holding is not None:
                    found.append(holding)
        return found

    def adopt(self, found: list[Holding]) -> list[Holding]:
        """On this host's loop: take up each of *found* that this host does
        not already hold (an acquire that arrived meanwhile keeps its own
        holding and grant). The host holds the writer's copy;
        :meth:`on_host_connected` has it granted again."""
        adopted = []
        for holding in found:
            if holding.address not in self._holdings:
                self._holdings[holding.address] = holding
                adopted.append(holding)
        return adopted

    def adopt_remote(self, orgs: list[str]) -> list[Holding]:
        """:meth:`remote_leases` then :meth:`adopt`, for a caller already on
        this host's loop (or before it starts)."""
        return self.adopt(self.remote_leases(orgs))

    def _adopt_remote_row(self, org: str, folder_id: str, payload: dict,
                          machine: str) -> Holding | None:
        session = str(payload.get("session") or "")
        if payload.get("machine") != machine or not session:
            return None
        host = self.runtime_host(session)
        if host is None:
            return None                 # a container session: adopt_existing's
        if self.lease_store(org).holder(folder_id) is None:
            return None
        head = self.read_head(org, folder_id)
        # The base is taken as the current head: while the lease stands no
        # other commit can have become the head. The repeated grant checks it
        # against what the host's copy was made from (_grant_remote).
        return Holding(
            org, folder_id, session, state="held", host=host,
            base=head["manifest_sha256"] if head else None,
            base_generation=int(head["generation"]) if head else 0,
            mount=self._mount_quietly(org, folder_id, session))

    def on_host_connected(self, host: str) -> None:
        """Thread-safe. This dashboard's connection to *host* is up (again):
        have it grant again every lease held for a session it runs, so a
        host that restarted has the writer's copy back."""
        if self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._regrant_host, host)

    def _regrant_host(self, host: str) -> None:
        for holding in list(self._holdings.values()):
            if holding.host == host and holding.state == "held" and not holding.publishing \
                    and (holding.task is None or holding.task.done()):
                holding.task = self._spawn(self._grant_remote(holding, claimed=True))

    def _spawn(self, coro) -> asyncio.Task | None:
        """Run *coro* on this host's loop without waiting for it."""
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return None
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    async def _session_host(self, session: str) -> str | None:
        """The host that runs *session*'s microVM, read off the event loop.
        A placement that cannot be read is treated as a session this machine
        runs, as before placement was consulted: the local liveness check
        then decides, and a session that does not run here is refused."""
        try:
            return await asyncio.to_thread(self.runtime_host, session)
        except Exception:
            logger.warning("shared folders: where %s runs could not be read; treating it as "
                           "a session of this machine", session, exc_info=True)
            return None

    def _live_job(self, org: str, holder: str) -> tuple[str, dict] | None:
        """The run of job *holder* while it is live: its run row running and
        its container running (§6.3); else None."""
        run = self.job_run(org, holder)
        if run is None or run[1].get("state") != "running" or not run[1].get("container"):
            return None
        return run if self.container_running(run[1]["container"]) else None

    def _alive(self, org: str, session: str, host: str | None) -> bool:
        """A container session is live while its process runs here; a
        microVM session while this dashboard's record says its VM is up; a
        job while its run row is running and its container runs (§6.3)."""
        if is_job(session):
            return self._live_job(org, session) is not None
        return self.vm_live(session) if host is not None else self.alive(session)

    def _workspace(self, org: str, session: str) -> str | None:
        """The workspace *session* runs: a job's is its definition's (§6.3)."""
        if is_job(session):
            run = self.job_run(org, session)
            definition = self.job_definition(org, run[1].get("definition") or "") if run else None
            return (definition or {}).get("workspace")
        return self.workspace_of(session)

    def _pre_approved(self, holding: "Holding") -> tuple[str, dict] | None:
        """The live job run whose operator-signed definition pre-approves a
        commit to this folder above the gate (§6.4), or None for any other
        holder."""
        if not is_job(holding.session):
            return None
        run = self._live_job(holding.org, holding.session)
        if run is None:
            return None
        definition = self.job_definition(holding.org, run[1]["definition"]) or {}
        for grant in definition.get("pre_approvals") or []:
            if grant["type"] == PRE_APPROVAL_COMMIT and holding.folder_id in grant["folders"]:
                return run
        return None

    async def _host(self, holding: Holding, verb: str, body: dict | None = None) -> dict:
        """One call to the session's host; its refusal as this host's."""
        try:
            return await self.host_calls.call(holding.host, holding.session, holding.org,
                                              holding.folder_id, verb, body)
        except HostRefused as exc:
            raise FolderLeaseError(exc.code, str(exc), exc.status) from None

    async def _host_quietly(self, holding: Holding, verb: str, body: dict | None = None) -> None:
        try:
            await self.host_calls.call(holding.host, holding.session, holding.org,
                                       holding.folder_id, verb, body)
        except Exception as exc:
            logger.warning("shared folder %s/%s %s: the host's %s failed: %s",
                           holding.org, holding.folder_id, holding.session, verb, exc)

    def _mount_quietly(self, org: str, folder_id: str, session: str) -> dict | None:
        try:
            return self.declared_mount(org, folder_id, self._workspace(org, session))
        except Exception:
            return None

    # ── reading state ───────────────────────────────────────────────────

    def holding(self, org: str, folder_id: str, session: str) -> Holding | None:
        return self._holdings.get((org, folder_id, session))

    def status(self, org: str, folder_id: str, session: str) -> dict:
        holding = self.holding(org, folder_id, session)
        lease = self.lease_store(org).holder(folder_id)
        body: dict = {"ok": True, "folder": folder_id,
                      "state": holding.state if holding else "none"}
        if lease is not None:
            body["holder"] = {"session": lease.session, "machine": lease.machine,
                              "persona": lease.persona,
                              "expires_in_s": max(0, int(lease.expires - self.clock()))}
        if holding is not None:
            if holding.state == "held":
                body["base_generation"] = holding.base_generation
            if holding.reason:
                body["reason"] = holding.reason
            if holding.commit is not None and holding.commit.state != "dropped":
                body["commit"] = holding.commit.public()
        return body

    async def view(self, org: str, folder_id: str, session: str) -> dict:
        """For a microVM session only (auto-rwlxn; operator 2026-11-25: "the
        graph folder status command should report that a restart to see newer
        files is required. If it detects you're in a micro VM firecracker
        environment and a new generation is available."): the generation its
        read-only view shows, the current one, and whether a newer one is
        available. A microVM's view is the version attached when its VM
        started or resumed and does not change while it runs; a container
        session's view updates live, and gets ``{}``.

        The mounted generation is the host's ``folders`` entry in its VM
        answer. A folder the host attached empty has no entry: generation 0,
        as everywhere a folder with no version is."""
        holding = self.holding(org, folder_id, session)
        host = holding.host if holding is not None else await self._session_host(session)
        if host is None:
            return {}
        head = self.read_head(org, folder_id)
        current = int(head["generation"]) if head else 0
        vm = await _vm_reply(host, session)
        mounted = int(vm["folders"].get(folder_id, {}).get("generation", 0))
        return {"current_generation": current, "mounted_generation": mounted,
                "restart_required": current > mounted}

    async def wait(self, holding: Holding, seconds: float) -> None:
        if seconds <= 0:
            return
        holding.changed.clear()
        try:
            await asyncio.wait_for(holding.changed.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def wait_while(self, holding: Holding, states: tuple, seconds: float) -> None:
        """Wait while *holding* is in one of *states*, at most *seconds*."""
        deadline = time.monotonic() + seconds
        while holding.state in states:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            await self.wait(holding, left)

    def _changed(self, holding: Holding) -> None:
        holding.changed.set()
        if self.publish is not None:
            try:
                self.publish(STATUS_TOPIC, {"org": holding.org, "folder": holding.folder_id,
                                            "session": holding.session, "state": holding.state})
            except Exception:
                logger.debug("lease status publish failed", exc_info=True)

    # ── acquire ─────────────────────────────────────────────────────────

    async def acquire(self, org: str, folder_id: str, session: str, *,
                      wait_s: float = 60) -> dict:
        """Free → Held for *session*, then its writer's copy. Returns the
        status after at most *wait_s* seconds; the work continues if it is
        not done by then (claiming waits one sync round, syncing waits for
        the head)."""
        holding = self.holding(org, folder_id, session)
        if holding is None or holding.state in ("lost", "released"):
            host = await self._session_host(session)
            mount = self._check_may_hold(org, folder_id, session, host)
            if host is not None:
                await self._check_host_copy(host, org, folder_id, session)
            persona = self.persona(org)
            if not persona:
                raise FolderLeaseError("no_persona", f"this machine has no persona in {org}", 409)
            store = self.lease_store(org)
            try:
                store.claim(folder_id, session=session, machine=self.machine(), persona=persona)
            except LeaseHeld as held:
                raise FolderLeaseError("held", f"the lease is held by {held.holder.session}",
                                       409, holder=self._holder_body(held.holder)) from None
            holding = Holding(org, folder_id, session, mount=mount, host=host)
            self._holdings[holding.address] = holding
            holding.task = asyncio.create_task(
                self._grant_remote(holding) if host is not None else self._grant(holding),
                name=f"shared-folder-grant-{folder_id}-{session}")
        await self.wait_while(holding, ("claiming", "syncing"), wait_s)
        return self.granted_body(holding)

    def _check_may_hold(self, org: str, folder_id: str, session: str,
                        host: str | None = None) -> dict:
        if not self._alive(org, session, host):
            raise FolderLeaseError("session_not_live", f"{session} is not running here", 409)
        other = self._other_lease(org, folder_id, session)
        if other is not None:
            # v16: a session holds at most one active lease at a time.
            raise FolderLeaseError(
                "holds_another_lease",
                f"{session} already holds the lease on {other.folder_id}; release it first",
                409, held_folder=other.folder_id, held_org=other.org)
        mount = self.declared_mount(org, folder_id, self._workspace(org, session))
        if mount is None:
            raise FolderLeaseError("folder_not_declared",
                                   f"this session's workspace does not declare {folder_id}", 403)
        if host is None and not self.has_copy(org, folder_id):
            # v13: no lease is requested where the folder is not kept; nothing
            # is written. (A microVM session's copy is its host's:
            # _check_host_copy.)
            raise FolderLeaseError(
                "no_local_copy",
                f"this machine has no copy of {folder_id}, so no lease can be requested here",
                409)
        return mount

    async def _check_host_copy(self, host: str, org: str, folder_id: str, session: str) -> None:
        """v13 for a microVM session: the copy is its host's, so the host is
        asked. Nothing is written when it has none."""
        try:
            answer = await self.host_calls.call(host, session, org, folder_id, "copy")
        except HostRefused as exc:
            raise FolderLeaseError(exc.code, str(exc), exc.status) from None
        if not answer.get("has_copy"):
            raise FolderLeaseError(
                "no_local_copy",
                f"the session's host has no copy of {folder_id}, so no lease can be requested",
                409)

    def _other_lease(self, org: str, folder_id: str, session: str) -> Holding | None:
        """An active holding of *session* on any other folder. Only this
        host writes its sessions' leases, so its holdings are all of them."""
        for holding in list(self._holdings.values()):
            if holding.session == session and (holding.org, holding.folder_id) != (org, folder_id) \
                    and holding.state in ("claiming", "syncing", "held"):
                return holding
        return None

    def granted_body(self, holding: Holding) -> dict:
        body = self.status(holding.org, holding.folder_id, holding.session)
        mount = holding.mount or {}
        if holding.state == "held" and mount.get("container_path"):
            body["working_path"] = holding.host_working_path \
                or folder_paths.working_container_path(mount["container_path"])
            body["read_path"] = mount["container_path"]
        return body

    @staticmethod
    def _holder_body(lease: Lease) -> dict:
        return {"session": lease.session, "machine": lease.machine, "persona": lease.persona}

    async def _grant(self, holding: Holding) -> None:
        org, folder_id, session = holding.address
        try:
            await asyncio.sleep(self.settle_s)
            lease = self.lease_store(org).read(folder_id)
            if lease is None or not lease.names(session, self.machine()):
                return self._lose(holding, "claim_lost", destroy=False)
            holding.state = "syncing"
            self._changed(holding)
            service = self.folder_service()
            if service is None:
                return self._lose(holding, "folder_service_unavailable")
            async with service.at_head(org, folder_id, timeout=self.sync_wait_s) as (local, head):
                await asyncio.to_thread(self.copies.create, org, folder_id, session)
                holding.base = local.manifest_sha256 if local else None
                holding.base_generation = int(head["generation"]) if head else 0
            self._write_base(holding)
            await asyncio.to_thread(self._place_base, holding)
            holding.state = "held"
            self._changed(holding)
        except TimeoutError:
            self._lose(holding, "head_not_reached")
        except WriterCopyError as exc:
            logger.warning("writer's copy for %s/%s %s failed: %s", org, folder_id, session, exc)
            self._lose(holding, "working_copy_failed", detail=str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("lease grant %s/%s %s failed", org, folder_id, session, exc_info=True)
            self._lose(holding, "grant_failed", detail=str(exc))

    async def _grant_remote(self, holding: Holding, *, claimed: bool = False) -> None:
        """:meth:`_grant` for a microVM session: the lease row is this
        dashboard's; the writer's copy at the head is the host's. The host
        refuses ``not_at_manifest`` until its own copy is at the head named
        here, and is asked again inside ``sync_wait_s``. *claimed*: the lease
        already stands (a grant repeated after a restart or a reconnect)."""
        org, folder_id, session = holding.address
        try:
            if not claimed:
                await asyncio.sleep(self.settle_s)
                lease = self.lease_store(org).read(folder_id)
                if lease is None or not lease.names(session, self.machine()):
                    return self._lose(holding, "claim_lost", destroy=False)
                holding.state = "syncing"
                self._changed(holding)
            deadline = time.monotonic() + self.sync_wait_s
            while True:
                head = self.read_head(org, folder_id)
                manifest = head["manifest_sha256"] if head else None
                try:
                    answer = await self.host_calls.call(
                        holding.host, session, org, folder_id, "grant", {"head": manifest})
                    break
                except HostRefused as exc:
                    retry = exc.code == NOT_AT_MANIFEST and time.monotonic() < deadline
                    if claimed and not retry:
                        # A repeated grant the host refused or could not be
                        # asked for: the lease stands and the session's
                        # uncommitted work with it; the next connection
                        # repeats the grant.
                        logger.warning("shared folder %s/%s %s: the repeated grant was not "
                                       "given (%s); the lease is kept", org, folder_id, session,
                                       exc.code)
                        return
                    if exc.code != NOT_AT_MANIFEST:
                        return self._lose(holding, exc.code, detail=str(exc))
                    if not retry:
                        return self._lose(holding, "head_not_reached")
                    await asyncio.sleep(self.host_retry_s)
            if holding.state not in ("syncing", "held"):
                return                      # lost or released while the host worked
            if "base" in answer and answer["base"] != manifest:
                # The host's writer's copy was made from another version than
                # the head: another commit became the head, so this copy
                # cannot commit (v8 "Concurrent commits" case 2).
                return self._lose(holding, "head_changed")
            holding.base = manifest
            holding.base_generation = int(head["generation"]) if head else 0
            holding.host_working_path = answer.get("working_path") or holding.host_working_path
            holding.state = "held"
            self._changed(holding)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("lease grant %s/%s %s on its host failed", org, folder_id, session,
                           exc_info=True)
            self._lose(holding, "grant_failed", detail=str(exc))

    # ── losing and releasing ────────────────────────────────────────────

    def _lose(self, holding: Holding, reason: str, *, destroy: bool = True,
              release: bool = True, detail: str = "") -> None:
        """End *holding*: its uncommitted changes are discarded."""
        org, folder_id, session = holding.address
        if destroy:
            self._destroy(holding)
        if release:
            try:
                self.lease_store(org).release(folder_id, session=session, machine=self.machine())
            except Exception:
                logger.warning("releasing %s/%s failed", org, folder_id, exc_info=True)
        self._drop_commit(holding, reason)
        self._unfreeze(holding)
        holding.state = "lost"
        holding.reason = f"{reason}: {detail}" if detail else reason
        self._changed(holding)

    def _destroy(self, holding: Holding) -> None:
        """Discard the writer's copy: here, or on the session's host."""
        if holding.host is not None:
            self._spawn(self._host_quietly(holding, "release", {"discard_uncommitted": True}))
        else:
            self._destroy_quietly(*holding.address)

    def _destroy_quietly(self, org: str, folder_id: str, session: str) -> None:
        try:
            self.candidates.clear(self._commit_dir(org, folder_id, session))
        except Exception:
            logger.warning("clearing the commit directory %s/%s %s failed",
                           org, folder_id, session, exc_info=True)
        try:
            self.copies.destroy(org, folder_id, session)
        except Exception:
            logger.warning("destroying the writer's copy %s/%s %s failed",
                           org, folder_id, session, exc_info=True)

    async def release(self, org: str, folder_id: str, session: str, *,
                      discard_uncommitted: bool = False) -> dict:
        holding = self.holding(org, folder_id, session)
        if holding is None or holding.state in ("lost", "released"):
            self.lease_store(org).release(folder_id, session=session, machine=self.machine())
            return {"ok": True, "state": "released"}
        if holding.publishing:
            raise FolderLeaseError("commit_in_progress", "a commit is being published", 409)
        if holding.host is not None:
            # The host answers the uncommitted-changes check (its guest
            # agent sees the copy) and destroys the copy in the same call.
            try:
                await self.host_calls.call(holding.host, session, org, folder_id, "release",
                                           {"discard_uncommitted": bool(discard_uncommitted)})
            except HostRefused as exc:
                if exc.code == "uncommitted_changes":
                    raise FolderLeaseError(
                        "uncommitted_changes",
                        "the working copy has uncommitted changes; commit, or release with "
                        "discard_uncommitted to throw them away", 409) from None
                # The lease is released all the same: a host that cannot be
                # asked keeps the copy attached until the VM stops.
                logger.warning("shared folder %s/%s %s: the host's release failed: %s",
                               org, folder_id, session, exc)
        else:
            if holding.state == "held" and not discard_uncommitted and self._dirty(holding):
                raise FolderLeaseError(
                    "uncommitted_changes",
                    "the working copy has uncommitted changes; commit, or release with "
                    "discard_uncommitted to throw them away", 409)
            await asyncio.to_thread(self._destroy_quietly, org, folder_id, session)
        self.lease_store(org).release(folder_id, session=session, machine=self.machine())
        self._drop_commit(holding, "released")
        self._unfreeze(holding)
        if holding.task is not None and not holding.task.done():
            holding.task.cancel()
        holding.state = "released"
        self._changed(holding)
        return {"ok": True, "state": "released"}

    # ── renewal and arrivals ────────────────────────────────────────────

    async def _renew_loop(self) -> None:
        while True:
            await asyncio.sleep(RENEW_INTERVAL_S)
            try:
                await asyncio.to_thread(self.renew_all)
            except Exception:
                logger.warning("shared-folder lease renewal pass failed", exc_info=True)

    def renew_all(self) -> None:
        """Renew every live holder's lease; end the holdings whose session
        died (not renewed: the value expires) or whose value no longer names
        them (another claim won)."""
        machine = self.machine()
        for holding in list(self._holdings.values()):
            if holding.state not in ("claiming", "syncing", "held"):
                continue
            org, folder_id, session = holding.address
            if not self._alive(holding.org, session, holding.host):
                self._lose_threadsafe(holding, "session_ended", release=False)
                continue
            if self.lease_store(org).renew(folder_id, session=session, machine=machine) is None:
                self._lose_threadsafe(holding, "lease_lost", release=False)

    def _lose_threadsafe(self, holding: Holding, reason: str, **kw: Any) -> None:
        if self._loop is not None and self._loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not self._loop:
                self._loop.call_soon_threadsafe(lambda: self._lose(holding, reason, **kw))
                return
        self._lose(holding, reason, **kw)

    def on_arrival(self, arrival: "arrival_mod.Arrival") -> None:
        """Thread-safe. A lease row or head row for a held folder arrived."""
        if self._loop is None:
            return
        self._loop.call_soon_threadsafe(self.check_folders,
                                        set(arrival.leases) | set(arrival.heads), arrival.gap)

    def check_folders(self, folder_ids: set[str], everything: bool = False) -> None:
        machine = self.machine()
        for holding in list(self._holdings.values()):
            if holding.state not in ("syncing", "held") or holding.publishing:
                continue
            if not everything and holding.folder_id not in folder_ids:
                continue
            org, folder_id, session = holding.address
            lease = self.lease_store(org).read(folder_id)
            if lease is None or not lease.names(session, machine):
                self._lose(holding, "lease_lost", release=False)
                continue
            if holding.state == "held":
                head = self.read_head(org, folder_id)
                if (head["manifest_sha256"] if head else None) != holding.base:
                    # Another machine committed: this base is no longer the
                    # head, so this holder cannot commit (v8 "Concurrent
                    # commits" case 2).
                    self._lose(holding, "head_changed")

    # ── commit ──────────────────────────────────────────────────────────

    def _held(self, org: str, folder_id: str, session: str) -> Holding:
        holding = self.holding(org, folder_id, session)
        if holding is None or holding.state != "held":
            raise FolderLeaseError("not_holder", "this session does not hold the lease", 409)
        lease = self.lease_store(org).holder(folder_id)
        if lease is None or not lease.names(session, self.machine()):
            self._lose(holding, "lease_lost", release=False)
            raise FolderLeaseError("lease_lost", "the lease no longer names this session; "
                                   "uncommitted changes were discarded", 409)
        return holding

    def _check_base(self, holding: Holding) -> dict | None:
        head = self.read_head(holding.org, holding.folder_id)
        if (head["manifest_sha256"] if head else None) != holding.base:
            self._lose(holding, "head_changed")
            raise FolderLeaseError(
                "head_changed", "another commit became the head; this copy's changes were "
                "discarded; acquire again", 409,
                head_generation=int(head["generation"]) if head else 0)
        return head

    def _commit_dir(self, org: str, folder_id: str, session: str) -> Path:
        return folder_paths.session_commit_path(org, folder_id, session, root=self.root)

    def _place_base(self, holding: Holding) -> None:
        """The base version's manifest and indexes, for the session's build."""
        fdir = folder_state.FolderDir(folder_paths.folder_root(holding.org, holding.folder_id,
                                                               root=self.root))
        commit_dir = self._commit_dir(*holding.address)
        commit_dir.mkdir(parents=True, exist_ok=True)
        self.candidates.place_base(commit_dir, fdir.indexes(), holding.base,
                                   holding.base_generation)

    async def begin(self, org: str, folder_id: str, session: str) -> dict:
        """Freeze the copy for the session's candidate build; say where it is."""
        holding = self._held(org, folder_id, session)
        if holding.publishing or (holding.commit is not None
                                  and holding.commit.state == "awaiting_approval"):
            raise FolderLeaseError("commit_in_progress", "a commit is waiting or publishing", 409)
        self._check_base(holding)
        self._drop_commit(holding, "replaced")
        if holding.host is not None:
            # The host freezes the writer's copy and thaws it itself (at
            # prepare, or after its own freeze limit).
            answer = await self._host(holding, "begin")
            holding.frozen = True
            container = (holding.mount or {}).get("container_path") or ""
            return {"ok": True, "state": "frozen", "base_generation": holding.base_generation,
                    "working_path": holding.host_working_path
                    or (folder_paths.working_container_path(container) if container else None),
                    "commit_dir": answer.get("commit_dir")
                    or (folder_paths.commit_container_path(container) if container else None),
                    "expires_in_s": FREEZE_S}
        (self._commit_dir(*holding.address) / self.candidates.CANDIDATE_NAME).unlink(missing_ok=True)
        if not holding.frozen:
            await asyncio.to_thread(self.copies.freeze, org, folder_id, session)
            holding.frozen = True
            holding.thaw_task = asyncio.create_task(self._thaw_later(holding))
        container = (holding.mount or {}).get("container_path") or ""
        return {"ok": True, "state": "frozen", "base_generation": holding.base_generation,
                "working_path": folder_paths.working_container_path(container) if container else None,
                "commit_dir": folder_paths.commit_container_path(container) if container else None,
                "expires_in_s": FREEZE_S}

    async def _thaw_later(self, holding: Holding) -> None:
        await asyncio.sleep(FREEZE_S)
        holding.thaw_task = None
        await self._thaw(holding)

    @staticmethod
    def _unfreeze(holding: Holding) -> None:
        """Forget a freeze whose copy is being destroyed anyway."""
        holding.frozen = False
        if holding.thaw_task is not None:
            holding.thaw_task.cancel()
            holding.thaw_task = None

    async def _thaw(self, holding: Holding) -> None:
        if not holding.frozen:
            return
        holding.frozen = False
        if holding.thaw_task is not None and holding.thaw_task is not asyncio.current_task():
            holding.thaw_task.cancel()
        holding.thaw_task = None
        try:
            await asyncio.to_thread(self.copies.thaw, *holding.address)
        except WriterCopyError:
            logger.warning("thawing the writer's copy %s failed", holding.address, exc_info=True)

    async def prepare(self, org: str, folder_id: str, session: str, *,
                      release: bool = False) -> dict:
        """Take the session's candidate and check it, applying nothing
        (v21 step 4): the lease is held, its base is the current head, and
        its size is the commit's impact."""
        holding = self._held(org, folder_id, session)
        if not holding.frozen:
            raise FolderLeaseError("not_begun", "begin the commit first; graph folder commit "
                                   "builds the candidate in the session", 409)
        if holding.host is not None:
            return await self._prepare_remote(holding, release)
        await self._thaw(holding)
        self._check_base(holding)
        commit_id = "c-" + secrets.token_hex(8)
        fdir = folder_state.FolderDir(folder_paths.folder_root(org, folder_id, root=self.root))
        work = fdir.root / "commits"
        taken, out = work / f"{commit_id}.candidate", work / f"{commit_id}.delta"
        try:
            await asyncio.to_thread(self.candidates.take, self._commit_dir(*holding.address), taken)
            info = await asyncio.to_thread(self.candidates.inspect, taken, fdir.indexes())
            if info.base != holding.base:
                raise self.candidates.CandidateRefused(
                    "not_on_current_version", "the candidate was not built on the current version")
        except self.candidates.CandidateRefused as exc:
            taken.unlink(missing_ok=True)
            raise FolderLeaseError(exc.code, str(exc), 422) from None
        if not info.changed and not info.deleted:
            taken.unlink(missing_ok=True)
            return {"ok": True, "state": "no_changes"}
        holding.commit = Prepared(
            commit_id, holding.base, info.head, out, info.sha256, info.size, info.folder_bytes,
            list(info.changed), list(info.deleted), release, self.clock(),
            candidate=taken, info=info)
        self._changed(holding)
        return {"ok": True, **holding.commit.public()}

    async def _prepare_remote(self, holding: Holding, release: bool) -> dict:
        """:meth:`prepare` for a microVM session: the host thaws the copy,
        takes the candidate from the guest and inspects it; what it found is
        the commit's impact."""
        holding.frozen = False
        self._check_base(holding)
        answer = await self._host(holding, "prepare", {"release": bool(release)})
        if answer.get("no_changes"):
            return {"ok": True, "state": "no_changes"}
        try:
            commit = Prepared(
                str(answer["commit_id"]), holding.base, str(answer["manifest"]), None,
                str(answer["candidate_sha256"]), int(answer["candidate_bytes"]),
                int(answer.get("folder_bytes") or 0),
                list(answer.get("changed") or []), list(answer.get("deleted") or []),
                release, self.clock())
            base = answer["base"]
        except (KeyError, TypeError, ValueError) as exc:
            raise FolderLeaseError("host_reply_malformed",
                                   f"the host's prepare reply lacks {exc}", 502) from None
        if base != holding.base:
            self._spawn(self._host_quietly(holding, "abandon", {"commit_id": commit.commit_id}))
            raise FolderLeaseError("not_on_current_version",
                                   "the candidate was not built on the current version", 422)
        holding.commit = commit
        self._changed(holding)
        return {"ok": True, **commit.public()}

    async def _publish_remote(self, holding: Holding, commit: Prepared, head: dict | None) -> None:
        """:meth:`_publish` for a microVM session. The host applies,
        verifies, re-cuts and, on a match, adopts the delta; this dashboard
        writes the head row from what the host reports and tells the host it
        is published. A head row that cannot be written has the host abandon
        the delta it adopted."""
        org, folder_id, session = holding.address
        holding.publishing = True
        try:
            try:
                # The host processes as a task and answers {state: processing}
                # until it is done; each call waits ~20 s there, under the
                # forward bound a long process outlasted (auto-cfbfg).
                deadline = time.monotonic() + PROCESS_DEADLINE_S
                result = {"state": "processing"}
                while result.get("state") == "processing":
                    if time.monotonic() > deadline:
                        raise FolderLeaseError("process_timeout",
                                               "the host did not finish processing the commit", 504)
                    try:
                        result = await self._host(holding, "process", {"commit_id": commit.commit_id})
                    except FolderLeaseError as exc:
                        if exc.code != "host_unreachable":
                            raise
                        # Asking again joins the same task on the host, so a
                        # connection that dropped mid-call costs a retry, not
                        # the commit (SJC-4 2026-11-30 20:30:56: the commit was
                        # dropped while the host went on processing it).
                        logger.warning("shared folder %s/%s %s: process of %s not answered (%s); "
                                       "asking again", org, folder_id, session, commit.commit_id, exc)
                        await asyncio.sleep(PROCESS_RETRY_S)
                try:
                    manifest, delta_sha256 = str(result["manifest_sha256"]), str(result["delta_sha256"])
                    delta_bytes, folder_bytes = int(result["delta_bytes"]), int(result["folder_bytes"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise FolderLeaseError("host_reply_malformed",
                                           f"the host's process reply lacks {exc}", 502) from None
                if (manifest, delta_sha256, delta_bytes) != (
                        commit.manifest, commit.delta_sha256, commit.delta_bytes):
                    # The commit proceeds only if the host's delta is the
                    # candidate that was shown and approved (v21 step 6).
                    raise FolderLeaseError("candidate_mismatch",
                                           "the host's delta is not the prepared candidate", 422)
            except FolderLeaseError as exc:
                self._drop_commit(holding, exc.code)
                self._changed(holding)
                raise
            generation = (int(head["generation"]) if head else 0) + 1
            before = (holding.base, holding.base_generation)
            # The base moves before the head row is written, so this
            # machine's own head arrival is not taken for another commit.
            holding.base, holding.base_generation = manifest, generation
            try:
                self.write_head(org, folder_id, {
                    "generation": generation,
                    "manifest_sha256": manifest,
                    "committed_at": int(self.clock()),
                    "delta_sha256": delta_sha256,
                    "delta_bytes": delta_bytes,
                    "folder_bytes": folder_bytes,
                })
            except Exception as exc:
                logger.warning("shared folder %s/%s: the head row was not written",
                               org, folder_id, exc_info=True)
                holding.base, holding.base_generation = before
                self._drop_commit(holding, "head_not_written")      # the host abandons
                self._changed(holding)
                raise FolderLeaseError("head_not_written",
                                       f"the head row could not be written: {exc}", 500) from None
            commit.folder_bytes = folder_bytes
            commit.state, commit.generation = "committed", generation
            # The head row stands whatever the host answers here.
            await self._host_quietly(holding, "published", {
                "commit_id": commit.commit_id, "generation": generation,
                "release": bool(commit.release)})
        finally:
            holding.publishing = False
        if commit.release:
            await self._host_quietly(holding, "release", {"discard_uncommitted": True})
            self.lease_store(org).release(folder_id, session=session, machine=self.machine())
            holding.state = "released"
        self._changed(holding)

    async def _rebuild(self, holding: Holding, commit: Prepared) -> None:
        """v21 step 6, after approval or under the limit: apply the candidate
        onto the host's own copy in fresh staging, verify, recompute and
        re-chop; proceed only if the host's delta is the candidate."""
        org, folder_id, _session = holding.address
        service = self.folder_service()
        if service is None:
            raise FolderLeaseError("folder_service_unavailable", "the folder service is not running", 503)
        fdir = folder_state.FolderDir(folder_paths.folder_root(org, folder_id, root=self.root))
        try:
            async with service.at_head(org, folder_id, timeout=60) as (_local, _head):
                self._check_base(holding)
                staging = await asyncio.to_thread(self.candidates.stage, fdir.current,
                                                  fdir.root / "commit-staging")
            result = await asyncio.to_thread(
                self.candidates.process, commit.candidate, staging, current=commit.base,
                indexes=fdir.indexes(), out=commit.delta_path, expect=commit.info)
        except self.candidates.CandidateRefused as exc:
            raise FolderLeaseError(exc.code, str(exc), 422) from None
        except TimeoutError:
            raise FolderLeaseError("head_not_reached", "this machine is not at the head", 409) from None
        finally:
            commit.candidate.unlink(missing_ok=True)
        commit.folder_bytes = result.folder_bytes

    def _commit(self, org: str, folder_id: str, session: str, commit_id: str) -> tuple[Holding, Prepared]:
        holding = self._held(org, folder_id, session)
        commit = holding.commit
        if commit is None or commit.commit_id != commit_id or commit.state == "dropped":
            raise FolderLeaseError("unknown_commit", "no such prepared commit; prepare again", 404)
        if commit.state == "prepared" and self.clock() - commit.created > PREPARED_TTL_S:
            self._drop_commit(holding, "expired")
            raise FolderLeaseError("prepared_expired", "the prepared commit expired; prepare again", 410)
        return holding, commit

    async def confirm(self, org: str, folder_id: str, session: str, commit_id: str, *,
                      principal: Any = None, wait_s: float = 60) -> dict:
        holding, commit = self._commit(org, folder_id, session, commit_id)
        if commit.state == "committed":
            return {"ok": True, **commit.public()}
        if commit.delta_bytes > COMMIT_APPROVAL_BYTES and commit.state == "prepared":
            run = self._pre_approved(holding)
            if run is not None:
                # The job's operator-signed definition pre-approves this
                # folder; recorded on its run row once published (§6.4).
                await self._publish(holding, commit)
                self.job_note(holding.org, holding.session,
                              f"pre-approved commit {folder_id} {commit.delta_bytes}")
                return {"ok": True, **commit.public()}
        if commit.delta_bytes > COMMIT_APPROVAL_BYTES:
            if commit.state == "prepared":
                commit.principal = principal
                commit.approval_id = self._request_approval(principal, holding, commit_id)
                commit.state = "awaiting_approval"
                holding.task = asyncio.create_task(self._await_approval(holding, commit),
                                                   name=f"shared-folder-approval-{commit_id}")
                self._changed(holding)
            await self._wait_commit(holding, commit, wait_s)
            return {"ok": True, **commit.public()}
        if holding.host is not None:
            # A microVM session's commit is processed on its host, for as long
            # as its files take (auto-cfbfg): it publishes as a task, and this
            # answers within *wait_s* with the state, publishing until done;
            # the session asks the status again as it does for an approval.
            if commit.state == "prepared" and not holding.publishing:
                commit.state = "publishing"
                commit.publish_error = None
                holding.task = asyncio.create_task(self._publish_in_background(holding, commit),
                                                   name=f"shared-folder-publish-{commit_id}")
                self._changed(holding)
            await self._wait_commit(holding, commit, wait_s)
            if commit.state == "dropped" and getattr(commit, "publish_error", None) is not None:
                raise commit.publish_error          # refused while the caller waited, as before
            return {"ok": True, **commit.public()}
        await self._publish(holding, commit)
        return {"ok": True, **commit.public()}

    async def _publish_in_background(self, holding: Holding, commit: Prepared) -> None:
        try:
            await self._publish(holding, commit)
        except FolderLeaseError as exc:
            # _publish dropped the commit with its reason (its status says so).
            commit.publish_error = exc
            logger.warning("shared folder %s/%s %s: commit %s not published: %s",
                           holding.org, holding.folder_id, holding.session, commit.commit_id, exc)
            if commit.state == "publishing":
                self._drop_commit(holding, exc.code)
        except Exception:
            logger.exception("shared folder %s/%s %s: publishing commit %s failed",
                             holding.org, holding.folder_id, holding.session, commit.commit_id)
            if commit.state == "publishing":
                self._drop_commit(holding, "publish_failed")
        finally:
            self._changed(holding)

    async def commit_status(self, org: str, folder_id: str, session: str, commit_id: str, *,
                            wait_s: float = 0) -> dict:
        holding = self.holding(org, folder_id, session)
        commit = holding.commit if holding else None
        if commit is None or commit.commit_id != commit_id:
            raise FolderLeaseError("unknown_commit", "no such commit", 404)
        await self._wait_commit(holding, commit, wait_s)
        return {"ok": True, **commit.public()}

    async def _wait_commit(self, holding: Holding, commit: Prepared, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while commit.state in ("awaiting_approval", "publishing") and time.monotonic() < deadline:
            await self.wait(holding, min(1.0, deadline - time.monotonic()))

    async def cancel(self, org: str, folder_id: str, session: str, commit_id: str) -> dict:
        holding, commit = self._commit(org, folder_id, session, commit_id)
        if holding.publishing:
            raise FolderLeaseError("commit_in_progress", "the commit is being published", 409)
        self._drop_commit(holding, "canceled")
        return {"ok": True, "state": "dropped", "reason": "canceled"}

    def _request_approval(self, principal: Any, holding: Holding, commit_id: str) -> str:
        from tools.dashboard.shared_folder_commit_central import KIND
        record = self.approvals().create_from_principal(
            KIND, principal, {"commit_id": commit_id, "folder": holding.folder_id,
                              "org_slug": holding.org})
        return record.approval_id

    async def _await_approval(self, holding: Holding, commit: Prepared) -> None:
        runtime = self.approvals()
        while commit.state == "awaiting_approval":
            try:
                status = runtime.status(commit.approval_id)
            except Exception:
                logger.warning("reading approval %s failed", commit.approval_id, exc_info=True)
                await asyncio.sleep(APPROVAL_POLL_S)
                continue
            if status.resolution is not None:
                outcome = status.resolution.payload.get("outcome")
                if outcome == "granted" and commit.state == "awaiting_approval":
                    try:
                        await self._publish(holding, commit)
                    except FolderLeaseError as exc:
                        commit.reason = exc.code
                        self._changed(holding)
                else:
                    self._drop_commit(holding, f"approval_{outcome or 'ended'}", cancel=False)
                return
            await asyncio.sleep(APPROVAL_POLL_S)

    async def _publish(self, holding: Holding, commit: Prepared) -> None:
        """Steps 6-7: check the lease and the base, rebuild and match, hand
        the host's delta to the folder service, write the head row; keep or
        release the lease."""
        org, folder_id, session = holding.address
        self._held(org, folder_id, session)
        head = self._check_base(holding)
        if holding.host is not None:
            return await self._publish_remote(holding, commit, head)
        service = self.folder_service()
        if service is None:
            raise FolderLeaseError("folder_service_unavailable", "the folder service is not running", 503)
        holding.publishing = True
        try:
            try:
                await self._rebuild(holding, commit)
            except FolderLeaseError as exc:
                self._drop_commit(holding, exc.code)
                self._changed(holding)
                raise
            generation = (int(head["generation"]) if head else 0) + 1
            await asyncio.to_thread(service.adopt_commit_delta, org, folder_id, commit.base,
                                    commit.manifest, commit.delta_path)
            # The base moves before the head row is written, so this
            # machine's own head arrival is not taken for another commit.
            holding.base, holding.base_generation = commit.manifest, generation
            self.write_head(org, folder_id, {
                "generation": generation,
                "manifest_sha256": commit.manifest,
                "committed_at": int(self.clock()),
                "delta_sha256": commit.delta_sha256,
                "delta_bytes": commit.delta_bytes,
                "folder_bytes": commit.folder_bytes,
            })
            commit.state, commit.generation = "committed", generation
            commit.delta_path.unlink(missing_ok=True)
            self._write_base(holding)
            if not commit.release:
                await asyncio.to_thread(self._place_base, holding)
        finally:
            holding.publishing = False
        if commit.release:
            await asyncio.to_thread(self._destroy_quietly, org, folder_id, session)
            self.lease_store(org).release(folder_id, session=session, machine=self.machine())
            holding.state = "released"
        self._changed(holding)

    def _drop_commit(self, holding: Holding, reason: str, *, cancel: bool = True) -> None:
        commit = holding.commit
        if commit is None or commit.state in ("committed", "dropped"):
            return
        if cancel and commit.state == "awaiting_approval" and commit.approval_id:
            try:
                self.approvals().cancel_from_principal(commit.approval_id, commit.principal)
            except Exception:
                logger.debug("canceling approval %s failed", commit.approval_id, exc_info=True)
        commit.state, commit.reason = "dropped", reason
        if holding.host is not None:
            # The candidate, the staging and any adopted delta are the host's.
            self._spawn(self._host_quietly(holding, "abandon", {"commit_id": commit.commit_id}))
        if commit.delta_path is not None:
            commit.delta_path.unlink(missing_ok=True)
        if commit.candidate is not None:
            commit.candidate.unlink(missing_ok=True)

    # ── the writer's base, beside its copy ──────────────────────────────

    def _base_file(self, org: str, folder_id: str, session: str) -> Path:
        return self.copies.paths(org, folder_id, session).writer / "base.json"

    def _write_base(self, holding: Holding) -> None:
        """The copy's base manifest and the upper's listing at that base:
        a fact about bytes on this machine, kept beside them (as the folder
        service keeps ``state.json``), never replicated."""
        path = self._base_file(*holding.address)
        upper = self.copies.paths(*holding.address).upper
        body = {"manifest": holding.base, "generation": holding.base_generation,
                "upper": _listing(upper)}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(body))
        os.replace(tmp, path)

    def _read_base(self, org: str, folder_id: str, session: str) -> dict | None:
        try:
            return json.loads(self._base_file(org, folder_id, session).read_text())
        except (OSError, ValueError):
            return None

    def _dirty(self, holding: Holding) -> bool:
        """Whether the upper changed since the copy's base was recorded."""
        base = self._read_base(*holding.address)
        upper = self.copies.paths(*holding.address).upper
        return base is None or base.get("upper") != _listing(upper)


def _listing(upper: Path) -> list:
    """``[path, size, mtime_ns]`` of every entry in an overlay upper."""
    out = []
    for dirpath, dirnames, filenames in os.walk(upper):
        for name in sorted(dirnames + filenames):
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            out.append([os.path.relpath(full, upper), st.st_size, st.st_mtime_ns])
    return sorted(out)


def _approvals():
    from tools.dashboard.attention_routes import approval_runtime
    return approval_runtime().approvals


_host: LeaseHost | None = None


def install(host: LeaseHost | None) -> None:
    global _host
    _host = host


def host() -> LeaseHost | None:
    return _host
