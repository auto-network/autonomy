"""The reclaim action for a host (auto-gpenb; design
/api/session/auto-1106-230404/output/gpenb-design.md).

A member reclaims space on an organization host in one of two tiers beyond
the safe one (which the host collects on its own): ``standard`` or
``aggressive``. The preview (:func:`preview`) is the host's own
``GET /api/machine/reclaim``: the shared items the tier takes, whether this
member may take them (the host's owner in the organization), and this
member's stopped sessions holding a disk there, each with its worktree status
at the stop (unlanded commits, uncommitted changes).

A run (:func:`start`) is a job, in memory while it runs (its result is the
host's records): for each of those stopped sessions, the archive when asked
(:func:`archive`), then the host's discard of its disk; then the shared items
when the member is the host's owner. A session whose archive fails keeps its
disk. The host enforces who may discard what (its persona check per disk);
this module only asks.

The archive boots the stopped disk with nothing but the guest agent (an
archive launch: no harness), imports each writable clone's commits ahead of
its base into the managed clone as ``session/<name>``, extracts the output
directory and the transcripts into the session's run folder, and stops the VM.
The host never mounts a guest disk.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import tarfile
import tempfile
import time
from urllib.parse import quote

logger = logging.getLogger(__name__)

TIERS = ("standard", "aggressive")
#: How long an archive boot may take to be ready to export.
ARCHIVE_READY_S = 300.0
ARCHIVE_POLL_S = 2.0
#: A host's output archive is read in pieces, each within this.
ARCHIVE_TIMEOUT_S = 1800.0
#: How long a host's shared reclaim may run, and how often it is asked.
SHARED_WAIT_S = 3600.0
SHARED_POLL_S = 10.0
#: The jobs this dashboard ran since it started, newest last.
JOBS: dict[str, dict] = {}
JOBS_KEPT = 20


class ReclaimError(Exception):
    pass


async def preview(org: str, machine_pub: str, tier: str) -> tuple[int, dict]:
    """``(status, body)``: the host's reclaim plan for *tier*, asked in
    organization *org* (a slug); 404 when its fold does not list the host."""
    from tools.dashboard import fleet_machines, remote_api

    if tier not in TIERS:
        return 400, {"error": f"tier is one of {', '.join(TIERS)}"}
    target = await asyncio.to_thread(fleet_machines.host_target, org, machine_pub)
    if target[0] != remote_api.ORG:
        return 404, {"error": "no such host in this organization"}
    status, data, record = await remote_api.call_json(
        target, "GET", "/api/machine/reclaim", query=f"tier={tier}", timeout=60.0)
    if status is None:
        return 502, {"error": f"the host did not answer: {record.get('refusal') or 'no reply'}"}
    return status, data if isinstance(data, dict) else {"error": f"the host answered {status}"}


def start(org: str, machine_pub: str, tier: str, *, archive: bool = True) -> dict:
    """Start a reclaim job on the running loop; its record (``GET`` it by id
    with :func:`job`)."""
    job_id = secrets.token_hex(8)
    record = {"id": job_id, "org": org, "host": machine_pub, "tier": tier, "archive": archive,
              "state": "running", "started_at": time.time(), "sessions": [], "shared": None,
              "error": None}
    JOBS[job_id] = record
    while len(JOBS) > JOBS_KEPT:
        JOBS.pop(next(iter(JOBS)))
    asyncio.get_running_loop().create_task(_run(record))
    return record


def job(job_id: str) -> dict | None:
    return JOBS.get(job_id)


async def _run(record: dict) -> None:
    from tools.dashboard import fleet_machines, remote_api

    try:
        status, plan = await preview(record["org"], record["host"], record["tier"])
        if status != 200:
            raise ReclaimError(plan.get("error") or f"the preview answered {status}")
        target = await asyncio.to_thread(fleet_machines.host_target, record["org"], record["host"])
        for row in plan.get("sessions") or []:
            name = row["session"]
            entry = {"session": name, "bytes": row.get("bytes"), "state": "archiving"
                     if record["archive"] else "discarding"}
            record["sessions"].append(entry)
            try:
                if record["archive"]:
                    entry["archived"] = await archive(name, record["host"])
                    entry["state"] = "discarding"
                status, data, rec = await remote_api.call_json(
                    target, "POST", f"/api/session/{quote(name, safe='')}/discard", {},
                    timeout=120.0)
                if status != 200:
                    raise ReclaimError((data or {}).get("error") or rec.get("refusal")
                                       or f"discard answered {status}")
                entry.update(state="reclaimed", freed=data.get("freed"))
            except Exception as exc:          # one session's failure keeps its disk
                logger.warning("microvm reclaim %s: %s", name, exc, exc_info=True)
                entry.update(state="kept", error=f"{type(exc).__name__}: {exc}")
        if plan.get("owner") and plan.get("shared"):
            record["shared"] = await _shared(record, target)
        record["state"] = "done"
    except Exception as exc:
        logger.warning("microvm reclaim on %s failed", record["host"][:12], exc_info=True)
        record.update(state="failed", error=f"{type(exc).__name__}: {exc}")
    record["finished_at"] = time.time()


async def _shared(record: dict, target) -> dict:
    """Ask the host to collect the shared items of the tier (it answers 202
    and collects in the background), then wait for its record."""
    from tools.dashboard import remote_api

    started = time.time()
    status, data, rec = await remote_api.call_json(
        target, "POST", "/api/machine/reclaim", {"tier": record["tier"]}, timeout=60.0)
    if status != 202:
        return {"error": (data or {}).get("error") or rec.get("refusal") or f"answered {status}"}
    deadline = time.monotonic() + SHARED_WAIT_S
    while time.monotonic() < deadline:
        await asyncio.sleep(SHARED_POLL_S)
        status, plan = await preview(record["org"], record["host"], record["tier"])
        state = (plan or {}).get("reclaim") or {} if status == 200 else {}
        last = state.get("last") or {}
        if status == 200 and not state.get("running") and last.get("at", 0) >= started - 5:
            return last
    return {"error": f"the host's reclaim had not finished in {int(SHARED_WAIT_S)} s"}


async def archive(name: str, host_machine_pub: str) -> dict:
    """Boot stopped session *name* only to export it, import its commits
    into the managed clone, extract its output and transcripts into its run
    folder, and stop it again: ``{branches: {repo: head}, files, bytes}``.
    Raises ReclaimError; the session's disk is then kept."""
    from agents import workspace_settings
    from tools.dashboard import microvm_launch, microvm_worktrees
    from tools.dashboard.dao import dashboard_db

    row = await asyncio.to_thread(dashboard_db.get_session, name) or {}
    if row.get("state") not in ("ENDED", "FAILED"):
        raise ReclaimError(f"{name} is {row.get('state') or 'unknown'} here, not ended")
    placement = await asyncio.to_thread(dashboard_db.get_session_placement, name)
    if not placement or placement.get("host_machine_pub") != host_machine_pub:
        raise ReclaimError(f"{name} was not placed on this host by this dashboard")
    proj = await asyncio.to_thread(workspace_settings.get_workspace, row.get("project") or "")
    host = {"org": proj.graph_project, "persona_pub": placement["host_persona_pub"],
            "machine_pub": host_machine_pub}
    launch = {"session": name, "project": proj.id, "harness": row.get("harness"),
              "model": row.get("model"), "operation_id": secrets.token_hex(16),
              "resume_uuid": row.get("session_uuid") or None, "named": True, "archive": True}
    status, data, rec = await microvm_launch.launch_on_host(
        None, launch, host, placement["microvm_size"],
        resume={"resume_of": placement["grant_id"], "session_disk_id": placement["session_disk_id"]})
    microvm_launch.discard_launch_secrets(name)
    if status is None or not 200 <= status < 300:
        raise ReclaimError(f"the archive boot was refused: "
                           f"{(data or {}).get('error') or rec.get('refusal') or status}")
    try:
        await _wait_ready(name, host_machine_pub)
        branches = {}
        for repo in await _repos(name, host_machine_pub):
            imported = await microvm_worktrees.import_session_branch(name, repo, host_machine_pub)
            if imported is not None:
                branches[repo] = imported[1]
        files, size = await _output(name, host_machine_pub)
    finally:
        status, _raw = await microvm_worktrees._host_call(
            name, host_machine_pub, "POST", f"/api/terminal/{quote(name, safe='')}/kill")
        if status != 200:
            logger.warning("microvm reclaim %s: the archive boot's stop answered %s", name, status)
    return {"branches": branches, "files": files, "bytes": size}


async def _wait_ready(name: str, host: str) -> None:
    from tools.dashboard import microvm_worktrees

    deadline = time.monotonic() + ARCHIVE_READY_S
    while True:
        status, raw = await microvm_worktrees._host_call(
            name, host, "GET", f"/api/session/{quote(name, safe='')}/vm")
        vm = json.loads(raw) if status == 200 else {}
        if vm.get("archive_ready"):
            return
        if vm.get("vm_state") == "FAILED":
            raise ReclaimError(f"the archive boot failed: {vm.get('reason')}")
        if time.monotonic() > deadline:
            raise ReclaimError(f"the archive boot was not ready in {int(ARCHIVE_READY_S)} s "
                               f"({vm.get('vm_state')})")
        await asyncio.sleep(ARCHIVE_POLL_S)


async def _repos(name: str, host: str) -> list[str]:
    """The session's writable clones its kept disk holds, as its host lists
    them. Raises ReclaimError for a clone whose status failed."""
    from tools.dashboard import microvm_worktrees

    status, raw = await microvm_worktrees._host_call(name, host, "GET", "/api/worktrees")
    if status != 200:
        raise ReclaimError(f"the host did not list the session's clones: {status}")
    rows = [r for r in json.loads(raw)
            if isinstance(r, dict) and r.get("session") == name and r.get("repo")]
    # Only a clone the guest confirmed absent (its kept disk never held it)
    # has nothing to archive; any other error keeps the disk (security
    # review, auto-gpenb: a status that timed out is not an absent clone).
    failed = [f"{r['repo']}: {r['error']}" for r in rows if r.get("error") and not r.get("absent")]
    if failed:
        raise ReclaimError(f"a clone's status could not be read: {'; '.join(failed)}")
    return sorted({r["repo"] for r in rows if not r.get("absent")})


async def _output(name: str, host: str) -> tuple[int, int]:
    """Read the session's output and transcripts as one tar into its run
    folder: ``(files, bytes)``. Nothing is extracted until the archive's end
    proves it whole (size and sha256); one cut short raises."""
    from tools.dashboard import microvm_launch, remote_api

    target = await remote_api.host_target(host, name)
    record, pieces = await remote_api.call(target, "GET",
                                           f"/api/session/{quote(name, safe='')}/output.tar",
                                           timeout=ARCHIVE_TIMEOUT_S)
    if not record.get("ok") or pieces is None:
        raise ReclaimError(f"the output archive was refused: {record.get('refusal')}")
    if (record.get("result") or {}).get("status") != 200:
        await pieces.cancel()
        raise ReclaimError(f"the output archive answered {(record.get('result') or {}).get('status')}")
    run_dir = await asyncio.to_thread(microvm_launch._run_dir, name)
    with tempfile.TemporaryFile(dir=run_dir.parent) as spool:
        size = 0
        async for piece, _end in pieces:
            spool.write(piece)
            size += len(piece)

        skipped: list[str] = []

        def safe(member, path):
            # tarfile's data filter: nothing outside the run folder, no
            # device; a member it refuses (a link pointing outside, as a
            # symlink into the checkout would) is left out, not the archive.
            try:
                return tarfile.data_filter(member, path)
            except tarfile.FilterError:
                skipped.append(member.name)
                return None

        def verify() -> int:
            """The tar's size, once the trailer proves it whole: the guest's
            size and sha256 over every byte, as the host checked them. A
            stream cut short anywhere has no trailer (security review)."""
            import hashlib

            from tools.fleet.hostsvc.runtime_api import ARCHIVE_TRAILER_LEN, parse_archive_trailer

            if size < ARCHIVE_TRAILER_LEN:
                raise ReclaimError(f"the output archive ended short ({size} bytes, no end)")
            spool.seek(size - ARCHIVE_TRAILER_LEN)
            trailer = parse_archive_trailer(spool.read(ARCHIVE_TRAILER_LEN))
            if trailer is None:
                raise ReclaimError(f"the output archive ended short ({size} bytes, no end)")
            tar_size, sha256 = trailer
            if tar_size != size - ARCHIVE_TRAILER_LEN:
                raise ReclaimError(f"the output archive is {size - ARCHIVE_TRAILER_LEN} bytes, "
                                   f"its end says {tar_size}")
            spool.seek(0)
            digest, left = hashlib.sha256(), tar_size
            while left:
                chunk = spool.read(min(left, 1 << 20))
                if not chunk:
                    break
                digest.update(chunk)
                left -= len(chunk)
            if digest.hexdigest() != sha256:
                raise ReclaimError("the output archive's sha256 does not match its end")
            spool.truncate(tar_size)
            return tar_size

        def extract() -> int:
            spool.seek(0)
            with tarfile.open(fileobj=spool) as tar:
                members = tar.getmembers()
                tar.extractall(run_dir, members=members, filter=safe)
            return sum(1 for m in members if m.isreg())

        size = await asyncio.to_thread(verify)
        try:
            files = await asyncio.to_thread(extract)
        except (tarfile.TarError, OSError) as exc:
            raise ReclaimError(f"the output archive did not read whole ({size} bytes): {exc}") from None
    if skipped:
        logger.info("microvm reclaim %s: left out of the archive: %s", name, ", ".join(skipped[:20]))
    return files, size
