"""The lease and commit host (graph://0fba493b-78d v8, components 2 and 3),
with the writer's copy, the folder service, the head row and approvals
faked so each rule is exercised on its own."""
from __future__ import annotations

import asyncio
import contextlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

import tools.graph.schemas  # noqa: F401 — registers every set
from tools.dashboard import shared_folder_host
from tools.dashboard.shared_folder_host import COMMIT_APPROVAL_BYTES, FolderLeaseError, LeaseHost
from tools.graph.schemas.registry import validate_payload
from tools.graph.schemas.shared_folder import SHARED_FOLDER_HEAD_SET_ID
from tools.network.shared_folders.arrival import Arrival
from tools.network.shared_folders.lease import LEASE_TTL_S, LeaseStore
from tools.network.shared_folders.snapshot_job import SnapshotResult
from tools.network.shared_folders.state import LocalState
from tools.network.shared_folders.writer import copy_paths

ORG, FID, SESSION = "autonomy", "librarian-db", "auto-1"
HERE, THERE = "a" * 64, "b" * 64
PERSONA = "c" * 64
M1, M2, M3 = "1" * 64, "2" * 64, "3" * 64
MOUNT = {"container_path": "/shared/librarian", "kind": "dir", "mode": "ro",
         "shared_folder": FID}


class Rows:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    def read_key(self, set_id, key, *, org, peers):
        row = self.rows.get(key)
        return dict(row) if row else None

    def upsert(self, set_id, revision, key, payload, *, org):
        validate_payload(set_id, revision, payload)
        self.rows[key] = {"id": f"id-{key}", "payload": dict(payload)}

    def remove(self, setting_id, *, org):
        self.rows = {k: v for k, v in self.rows.items() if v["id"] != setting_id}


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


class FakeCopies:
    """The writer's copy: directories only, and a snapshot of a set size."""

    def __init__(self, root: Path, log: list):
        self.root, self.log = root, log
        self.delta_bytes = 1_000
        self.manifest = M2
        self.unchanged = False
        self.candidate_base = "same"    # "same": the placed base; else this manifest

    def paths(self, org, folder_id, session):
        return copy_paths(org, folder_id, session, root=self.root)

    def sessions(self, org, folder_id):
        writers = self.root / org / folder_id / "writers"
        return sorted(p.name for p in writers.iterdir()) if writers.exists() else []

    def create(self, org, folder_id, session):
        self.log.append(("create", session))
        self.paths(org, folder_id, session).upper.mkdir(parents=True)

    def destroy(self, org, folder_id, session):
        if self.paths(org, folder_id, session).writer.exists():
            self.log.append(("destroy", session))
        shutil.rmtree(self.paths(org, folder_id, session).writer, ignore_errors=True)

    def freeze(self, *a):
        self.log.append(("freeze",))

    def thaw(self, *a):
        self.log.append(("thaw",))


class FakeCandidates:
    """The hand-off and the host's rebuild, sized by the copies' settings."""

    CANDIDATE_NAME = "candidate.delta"

    class CandidateRefused(Exception):
        def __init__(self, code, message=""):
            super().__init__(message)
            self.code = code

    def __init__(self, copies, log):
        self.copies, self.log, self.refuse, self.refuse_at = copies, log, None, None
        self._base = None


    def place_base(self, commit_dir, indexes, base, generation):
        self.log.append(("place_base", base, generation))
        self._base = base               # the candidate is built on the placed base

    def clear(self, commit_dir):
        self.log.append(("clear",))

    def take(self, commit_dir, dest):
        self.log.append(("take",))
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"candidate")
        return dest

    def stage(self, current, staging_root):
        self.log.append(("stage",))
        return Path(staging_root)

    def inspect(self, taken, indexes):
        self.log.append(("inspect",))
        if self.refuse_at == "inspect":
            raise self.CandidateRefused(self.refuse, "refused")
        c = self.copies
        changed = [] if c.unchanged else ["graph.db"]
        return SimpleNamespace(base=c.candidate_base if c.candidate_base != "same" else self._base,
                               head=c.manifest, size=c.delta_bytes, sha256="d" * 64,
                               changed=changed, deleted=[], folder_bytes=4_000)

    def process(self, taken, staging, *, current, indexes, out, expect):
        self.log.append(("process", current))
        if self.refuse_at == "process":
            raise self.CandidateRefused(self.refuse, "refused")
        Path(out).write_bytes(b"delta")
        return SnapshotResult(expect.head, str(out), expect.sha256, expect.size, 5_000,
                              list(expect.changed), [])


class FakeService:
    def __init__(self, heads: dict, log: list):
        self.heads, self.log = heads, log
        self.local: LocalState | None = None

    @contextlib.asynccontextmanager
    async def at_head(self, org, folder_id, *, timeout):
        head = self.heads.get(folder_id)
        local = self.local
        if head is not None:
            local = LocalState(head["generation"], head["manifest_sha256"], 0)
        yield local, head

    def adopt_commit_delta(self, org, folder_id, parent, head, obj):
        self.log.append(("adopt", parent, head))


@dataclass
class Record:
    approval_id: str
    payload: dict


class FakeApprovals:
    def __init__(self):
        self.created, self.canceled, self.outcome = [], [], None

    def create_from_principal(self, kind, principal, body):
        self.created.append((kind, principal, body))
        return Record(f"ap-{len(self.created)}", {})

    def status(self, approval_id):
        resolution = Record(approval_id, {"outcome": self.outcome}) if self.outcome else None
        return type("S", (), {"resolution": resolution})()

    def cancel_from_principal(self, approval_id, principal):
        self.canceled.append(approval_id)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(shared_folder_host, "APPROVAL_POLL_S", 0.01)
    rows, clock, log, heads = Rows(), Clock(), [], {}
    approvals = FakeApprovals()
    copies = FakeCopies(tmp_path, log)
    candidates = FakeCandidates(copies, log)
    service = FakeService(heads, log)
    live = {SESSION, "auto-2"}
    no_copy: set = set()

    def write_head(org, folder_id, payload):
        validate_payload(SHARED_FOLDER_HEAD_SET_ID, 1, payload)
        log.append(("head", payload["generation"], payload["manifest_sha256"]))
        heads[folder_id] = payload

    host = LeaseHost(
        copies=copies, folder_service=lambda: service,
        lease_store=lambda org: LeaseStore(org, read_key=rows.read_key, upsert=rows.upsert,
                                           remove=rows.remove, clock=clock),
        machine=lambda: HERE, persona=lambda org: PERSONA, alive=lambda s: s in live,
        workspace_of=lambda s: "autonomy-developer",
        declared_mount=lambda org, f, ws: MOUNT if f == FID else None,
        has_copy=lambda org, f: f not in no_copy,
        read_head=lambda org, f: heads.get(f), write_head=write_head,
        approvals=lambda: approvals, candidates=candidates, root=tmp_path, clock=clock,
        settle_s=0,
    )
    return type("Env", (), dict(host=host, rows=rows, clock=clock, log=log, heads=heads,
                                copies=copies, approvals=approvals, live=live, service=service,
                                no_copy=no_copy, candidates=candidates))


async def _prepare(env, *a, **kw):
    await env.host.begin(ORG, FID, SESSION)
    return await env.host.prepare(ORG, FID, SESSION, *a[3:], **kw)


async def _held(env, session=SESSION):
    body = await env.host.acquire(ORG, FID, session, wait_s=1)
    assert body["state"] == "held", body
    return body


# ── lease ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_acquire_writes_the_lease_for_the_session_and_mounts_its_copy(env):
    body = await _held(env)
    lease = env.rows.rows[FID]["payload"]
    assert lease == {"session": SESSION, "machine": HERE, "persona": PERSONA,
                     "expires": int(env.clock.now) + LEASE_TTL_S}
    assert body["working_path"] == "/shared/librarian-work"
    assert body["read_path"] == "/shared/librarian"
    assert ("create", SESSION) in env.log


@pytest.mark.asyncio
@pytest.mark.parametrize("session,folder,code", [
    ("auto-dead", FID, "session_not_live"),
    (SESSION, "other-folder", "folder_not_declared"),
])
async def test_acquire_refuses_a_dead_session_or_an_undeclared_folder(env, session, folder, code):
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, folder, session, wait_s=0)
    assert refused.value.code == code and FID not in env.rows.rows


@pytest.mark.asyncio
async def test_no_lease_is_requested_on_a_machine_without_a_copy(env):
    env.no_copy.add(FID)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, SESSION, wait_s=0)
    assert refused.value.code == "no_local_copy" and refused.value.status == 409
    assert FID not in env.rows.rows and env.log == []        # nothing written


def test_a_copy_is_a_generation_applied_here_or_the_empty_folder_before_any_commit(tmp_path, monkeypatch):
    from tools.network.shared_folders.state import FolderDir, LocalState
    heads: dict = {}
    monkeypatch.setattr(shared_folder_host, "_read_head", lambda org, f: heads.get(f))
    assert not shared_folder_host._has_copy(ORG, FID, root=tmp_path)     # disabled: nothing here
    fdir = FolderDir(tmp_path / ORG / FID)
    fdir.current.mkdir(parents=True)
    assert shared_folder_host._has_copy(ORG, FID, root=tmp_path)         # no commit yet
    heads[FID] = {"generation": 1, "manifest_sha256": M1}
    assert not shared_folder_host._has_copy(ORG, FID, root=tmp_path)     # a head, not applied here
    fdir.write_state(LocalState(1, M1, 0))
    assert shared_folder_host._has_copy(ORG, FID, root=tmp_path)


@pytest.mark.asyncio
async def test_a_session_holds_at_most_one_lease(env):
    other = "other-folder"
    env.host.declared_mount = lambda org, f, ws: MOUNT
    await _held(env)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, other, SESSION, wait_s=0)
    assert refused.value.code == "holds_another_lease"
    assert refused.value.detail == {"held_folder": FID, "held_org": ORG}
    assert other not in env.rows.rows                      # nothing written
    # Asking again for the folder it holds is not a second lease.
    assert (await env.host.acquire(ORG, FID, SESSION, wait_s=0))["state"] == "held"
    # Once released, it may take another.
    await env.host.release(ORG, FID, SESSION)
    assert (await env.host.acquire(ORG, other, SESSION, wait_s=1))["state"] == "held"


@pytest.mark.asyncio
async def test_a_second_session_is_refused_while_the_first_holds(env):
    await _held(env)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, "auto-2", wait_s=0)
    assert refused.value.code == "held" and refused.value.detail["holder"]["session"] == SESSION


@pytest.mark.asyncio
async def test_a_claim_another_machine_won_during_the_sync_round_backs_off(env):
    env.host.settle_s = 0.05
    task = asyncio.create_task(env.host.acquire(ORG, FID, SESSION, wait_s=1))
    await asyncio.sleep(0.01)
    env.rows.rows[FID]["payload"].update(session="auto-9", machine=THERE)  # newer claim wins
    body = await task
    assert body["state"] == "lost" and body["reason"] == "claim_lost"
    assert ("create", SESSION) not in env.log
    assert env.rows.rows[FID]["payload"]["machine"] == THERE   # theirs is left alone


@pytest.mark.asyncio
async def test_renewal_rewrites_expires_once_a_minute_while_the_session_lives(env):
    await _held(env)
    env.clock.now += 60
    env.host.renew_all()
    assert env.rows.rows[FID]["payload"]["expires"] == int(env.clock.now) + LEASE_TTL_S


@pytest.mark.asyncio
async def test_a_dead_session_is_not_renewed_and_its_copy_is_discarded(env):
    await _held(env)
    expires = env.rows.rows[FID]["payload"]["expires"]
    env.live.discard(SESSION)
    env.host.renew_all()
    assert env.rows.rows[FID]["payload"]["expires"] == expires    # left to expire
    assert ("destroy", SESSION) in env.log
    assert env.host.status(ORG, FID, SESSION)["state"] == "lost"


@pytest.mark.asyncio
async def test_a_value_naming_someone_else_discards_the_copy(env):
    await _held(env)
    env.rows.rows[FID]["payload"].update(session="auto-9", machine=THERE)
    env.host.check_folders({FID})
    assert ("destroy", SESSION) in env.log
    assert env.host.status(ORG, FID, SESSION)["reason"] == "lease_lost"
    assert env.rows.rows[FID]["payload"]["machine"] == THERE


@pytest.mark.asyncio
async def test_release_refuses_uncommitted_changes_unless_told_to_discard(env):
    await _held(env)
    upper = env.copies.paths(ORG, FID, SESSION).upper
    (upper / "graph.db").write_text("edited")
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.release(ORG, FID, SESSION)
    assert refused.value.code == "uncommitted_changes"
    body = await env.host.release(ORG, FID, SESSION, discard_uncommitted=True)
    assert body["state"] == "released" and FID not in env.rows.rows
    assert ("destroy", SESSION) in env.log


@pytest.mark.asyncio
async def test_release_with_nothing_changed_needs_no_confirmation(env):
    await _held(env)
    assert (await env.host.release(ORG, FID, SESSION))["state"] == "released"


@pytest.mark.asyncio
async def test_holdings_survive_a_restart_when_the_lease_still_names_them(env, tmp_path):
    await _held(env)
    fresh = LeaseHost(
        copies=env.copies, folder_service=lambda: env.service,
        lease_store=env.host.lease_store, machine=lambda: HERE, persona=lambda o: PERSONA,
        alive=lambda s: True, workspace_of=lambda s: "w",
        declared_mount=lambda o, f, w: MOUNT, read_head=lambda o, f: env.heads.get(f),
        write_head=lambda *a: None, approvals=lambda: env.approvals, root=tmp_path,
        clock=env.clock)
    fresh.adopt_existing([ORG])
    assert fresh.status(ORG, FID, SESSION)["state"] == "held"
    # A copy whose lease ended while the dashboard was down is destroyed.
    del env.rows.rows[FID]
    again = LeaseHost(copies=env.copies, lease_store=env.host.lease_store, machine=lambda: HERE,
                      root=tmp_path, clock=env.clock)
    again.adopt_existing([ORG])
    assert again.holding(ORG, FID, SESSION) is None and not env.copies.sessions(ORG, FID)


# ── commit ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_prepare_shows_the_cost_and_confirm_writes_the_head_and_keeps_the_lease(env):
    await _held(env)
    prepared = await _prepare(env, ORG, FID, SESSION)
    assert prepared["state"] == "prepared" and prepared["commit_bytes"] == 1_000
    assert prepared["approval_required"] is False
    # Frozen for the session's build, thawed when it hands over, inspected:
    # nothing is applied until it is confirmed.
    assert env.log.index(("freeze",)) < env.log.index(("thaw",)) \
        < env.log.index(("take",)) < env.log.index(("inspect",))
    assert ("stage",) not in env.log and ("process", None) not in env.log
    assert ("place_base", None, 0) in env.log                     # at grant
    done = await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"])
    assert done["state"] == "committed" and done["generation"] == 1
    assert env.log.index(("stage",)) < env.log.index(("process", None)) \
        < env.log.index(("adopt", None, M2))
    # The delta is handed to the folder service before the head names it.
    assert env.log.index(("adopt", None, M2)) < env.log.index(("head", 1, M2))
    assert env.heads[FID]["delta_bytes"] == 1_000 and env.heads[FID]["folder_bytes"] == 5_000
    assert env.host.status(ORG, FID, SESSION)["state"] == "held"
    assert FID in env.rows.rows
    # Its own head arrival does not look like another machine's commit.
    env.host.check_folders({FID})
    assert env.host.status(ORG, FID, SESSION)["state"] == "held"
    # The next commit is made against the new generation.
    env.copies.manifest = M3
    second = await _prepare(env, ORG, FID, SESSION)
    assert ("place_base", M2, 1) in env.log                       # the next base, after keep
    assert (await env.host.confirm(ORG, FID, SESSION, second["commit_id"]))["generation"] == 2
    assert ("process", M2) in env.log


@pytest.mark.asyncio
async def test_commit_and_release_frees_the_lease_and_destroys_the_copy(env):
    await _held(env)
    prepared = await _prepare(env, ORG, FID, SESSION, release=True)
    await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"])
    assert FID not in env.rows.rows and ("destroy", SESSION) in env.log
    assert env.host.status(ORG, FID, SESSION)["state"] == "released"


@pytest.mark.asyncio
async def test_nothing_to_commit(env):
    await _held(env)
    env.copies.unchanged = True
    assert (await _prepare(env, ORG, FID, SESSION))["state"] == "no_changes"


@pytest.mark.asyncio
async def test_a_commit_is_refused_once_the_base_is_not_the_head(env):
    await _held(env)
    env.heads[FID] = {"generation": 4, "manifest_sha256": M3, "committed_at": 0,
                      "delta_sha256": "e" * 64, "delta_bytes": 1, "folder_bytes": 1}
    with pytest.raises(FolderLeaseError) as refused:
        await _prepare(env, ORG, FID, SESSION)
    assert refused.value.code == "head_changed" and refused.value.detail["head_generation"] == 4
    assert ("destroy", SESSION) in env.log and FID not in env.rows.rows


@pytest.mark.asyncio
async def test_a_head_arriving_from_another_machine_discards_the_copy(env):
    await _held(env)
    env.heads[FID] = {"generation": 1, "manifest_sha256": M3, "committed_at": 0,
                      "delta_sha256": "e" * 64, "delta_bytes": 1, "folder_bytes": 1}
    env.host.check_folders({FID})
    assert env.host.status(ORG, FID, SESSION)["reason"] == "head_changed"


@pytest.mark.asyncio
async def test_commits_without_the_lease_are_refused(env):
    with pytest.raises(FolderLeaseError) as refused:
        await _prepare(env, ORG, FID, SESSION)
    assert refused.value.code == "not_holder"


@pytest.mark.asyncio
async def test_exactly_the_limit_needs_no_approval(env):
    await _held(env)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES
    prepared = await _prepare(env, ORG, FID, SESSION)
    done = await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"])
    assert done["state"] == "committed" and env.approvals.created == []


@pytest.mark.asyncio
async def test_one_byte_over_the_limit_waits_for_the_operator(env):
    await _held(env)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    prepared = await _prepare(env, ORG, FID, SESSION)
    assert prepared["approval_required"] is True
    waiting = await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"],
                                     principal="the-session", wait_s=0.05)
    assert waiting["state"] == "awaiting_approval" and waiting["approval_id"] == "ap-1"
    kind, principal, body = env.approvals.created[0]
    assert kind == "shared_folder_commit" and principal == "the-session"
    assert body == {"commit_id": prepared["commit_id"], "folder": FID, "org_slug": ORG}
    assert FID not in env.heads
    env.approvals.outcome = "granted"
    done = await env.host.commit_status(ORG, FID, SESSION, prepared["commit_id"], wait_s=1)
    assert done["state"] == "committed" and env.heads[FID]["generation"] == 1


@pytest.mark.asyncio
async def test_a_declined_commit_is_dropped_and_the_head_stays(env):
    await _held(env)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    prepared = await _prepare(env, ORG, FID, SESSION)
    await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"], principal="p", wait_s=0)
    env.approvals.outcome = "declined"
    done = await env.host.commit_status(ORG, FID, SESSION, prepared["commit_id"], wait_s=1)
    assert done["state"] == "dropped" and done["reason"] == "approval_declined"
    assert FID not in env.heads and env.host.status(ORG, FID, SESSION)["state"] == "held"


@pytest.mark.asyncio
async def test_losing_the_lease_while_waiting_cancels_the_approval(env):
    await _held(env)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    prepared = await _prepare(env, ORG, FID, SESSION)
    await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"], principal="p", wait_s=0)
    env.rows.rows[FID]["payload"].update(session="auto-9", machine=THERE)
    env.host.renew_all()
    assert env.approvals.canceled == ["ap-1"]
    assert ("destroy", SESSION) in env.log
    env.approvals.outcome = "granted"           # a grant arriving late commits nothing
    await asyncio.sleep(0.05)
    assert FID not in env.heads


@pytest.mark.asyncio
async def test_on_arrival_reaches_the_host_from_the_sync_thread(env):
    env.host._loop = asyncio.get_running_loop()
    await _held(env)
    env.rows.rows[FID]["payload"].update(session="auto-9", machine=THERE)
    await asyncio.to_thread(env.host.on_arrival,
                            Arrival(frozenset(), frozenset(), False, "sync", False, frozenset({FID})))
    await asyncio.sleep(0.01)
    assert env.host.status(ORG, FID, SESSION)["state"] == "lost"


# ── the one pipeline (v19 component 3) ──────────────────────────────────


@pytest.mark.asyncio
async def test_prepare_needs_begin_first(env):
    await _held(env)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.prepare(ORG, FID, SESSION)
    assert refused.value.code == "not_begun"


@pytest.mark.asyncio
async def test_begin_freezes_and_says_where_the_session_builds(env):
    await _held(env)
    body = await env.host.begin(ORG, FID, SESSION)
    assert body["state"] == "frozen"
    assert body["working_path"] == "/shared/librarian-work"
    assert body["commit_dir"] == "/shared/librarian-commit"
    assert ("freeze",) in env.log


@pytest.mark.asyncio
async def test_a_refused_candidate_is_reported_with_its_code_and_nothing_is_prepared(env):
    await _held(env)
    env.candidates.refuse, env.candidates.refuse_at = "bad_candidate", "inspect"
    with pytest.raises(FolderLeaseError) as refused:
        await _prepare(env, ORG, FID, SESSION)
    assert refused.value.code == "bad_candidate" and refused.value.status == 422
    assert env.host.status(ORG, FID, SESSION).get("commit") is None
    assert ("thaw",) in env.log                     # the copy is writable again


@pytest.mark.asyncio
async def test_an_abandoned_build_thaws_by_itself(env, monkeypatch):
    monkeypatch.setattr(shared_folder_host, "FREEZE_S", 0.01)
    await _held(env)
    await env.host.begin(ORG, FID, SESSION)
    await asyncio.sleep(0.05)
    assert ("thaw",) in env.log
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.prepare(ORG, FID, SESSION)
    assert refused.value.code == "not_begun"


@pytest.mark.asyncio
async def test_the_commit_directory_is_cleared_when_the_copy_goes(env):
    await _held(env)
    await env.host.release(ORG, FID, SESSION)
    assert ("clear",) in env.log


@pytest.mark.asyncio
async def test_a_candidate_on_another_base_is_refused_at_hand_over(env):
    await _held(env)
    env.copies.candidate_base = M3
    with pytest.raises(FolderLeaseError) as refused:
        await _prepare(env, ORG, FID, SESSION)
    assert refused.value.code == "not_on_current_version"
    assert ("stage",) not in env.log


@pytest.mark.asyncio
async def test_over_the_limit_nothing_is_processed_until_approved(env):
    await _held(env)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    prepared = await _prepare(env, ORG, FID, SESSION)
    assert prepared["commit_bytes"] == COMMIT_APPROVAL_BYTES + 1     # the candidate's size
    await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"], principal="p", wait_s=0.05)
    assert ("stage",) not in env.log and ("process", None) not in env.log
    env.approvals.outcome = "granted"
    done = await env.host.commit_status(ORG, FID, SESSION, prepared["commit_id"], wait_s=1)
    assert done["state"] == "committed"
    assert ("process", None) in env.log


@pytest.mark.asyncio
async def test_a_host_delta_that_does_not_match_the_candidate_refuses_the_commit(env):
    await _held(env)
    env.candidates.refuse, env.candidates.refuse_at = "candidate_mismatch", "process"
    prepared = await _prepare(env, ORG, FID, SESSION)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"])
    assert refused.value.code == "candidate_mismatch"
    assert FID not in env.heads
    status = env.host.status(ORG, FID, SESSION)
    assert status["state"] == "held" and "commit" not in status


# ── a job as the holder (graph://5c028ad6-074 §6.3-6.4; auto-8e3k6) ────────

JOB = "job-autonomy-developer-refresh-20261126T040000Z"
RUN_KEY = "autonomy-developer:refresh:20261126T040000Z"


def _as_job_host(env, *, state="running", container_up=True, folders=(FID,),
                 workspace="autonomy-developer"):
    """The env's host with a job run and its definition: the run row found
    by payload.holder, the definition naming the workspace and its
    pre-approvals; the mount declared only for that workspace."""
    run = {"definition": "autonomy-developer:refresh", "holder": JOB, "container": "c-refresh",
           "state": state, "notes": []}
    definition = {"workspace": workspace, "argv": ["python3", "refresh.py"],
                  "pre_approvals": [{"type": "shared_folder_commit", "folders": list(folders)}]}
    notes = []
    env.host.job_run = lambda org, holder: (RUN_KEY, run) if holder == JOB else None
    env.host.job_definition = lambda org, key: definition if key == run["definition"] else None
    env.host.container_running = lambda name: container_up and name == "c-refresh"
    env.host.job_note = lambda org, holder, note: notes.append((org, holder, note))
    env.host.declared_mount = lambda org, f, ws: MOUNT if (f, ws) == (FID, "autonomy-developer") \
        else None
    env.notes, env.definition = notes, definition
    return env


@pytest.mark.asyncio
async def test_a_live_job_holds_the_lease(env):
    _as_job_host(env)
    body = await env.host.acquire(ORG, FID, JOB, wait_s=1)
    assert body["state"] == "held" and env.rows.rows[FID]["payload"]["session"] == JOB


@pytest.mark.asyncio
@pytest.mark.parametrize("kw", [{"state": "succeeded"}, {"state": "failed"},
                                {"container_up": False}])
async def test_a_job_whose_run_ended_or_whose_container_stopped_is_not_live(env, kw):
    _as_job_host(env, **kw)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, JOB, wait_s=0)
    assert refused.value.code == "session_not_live" and FID not in env.rows.rows


@pytest.mark.asyncio
async def test_a_job_with_no_run_row_is_not_live(env):
    _as_job_host(env)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, "job-autonomy-developer-other-20261126T000000Z",
                               wait_s=0)
    assert refused.value.code == "session_not_live"


@pytest.mark.asyncio
async def test_a_jobs_workspace_is_its_definitions(env):
    _as_job_host(env, workspace="some-other-workspace")
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, JOB, wait_s=0)
    assert refused.value.code == "folder_not_declared"


@pytest.mark.asyncio
async def test_the_jobs_pre_approval_commits_over_the_gate_without_approval(env):
    _as_job_host(env)
    await env.host.acquire(ORG, FID, JOB, wait_s=1)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    await env.host.begin(ORG, FID, JOB)
    prepared = await env.host.prepare(ORG, FID, JOB)
    done = await env.host.confirm(ORG, FID, JOB, prepared["commit_id"], principal="the-job")
    assert done["state"] == "committed" and env.approvals.created == []
    assert env.heads[FID]["generation"] == 1
    assert env.notes == [(ORG, JOB, f"pre-approved commit {FID} {COMMIT_APPROVAL_BYTES + 1}")]


@pytest.mark.asyncio
async def test_a_session_over_the_gate_still_waits_even_with_a_job_pre_approval(env):
    _as_job_host(env)
    await _held(env)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    prepared = await _prepare(env, ORG, FID, SESSION)
    waiting = await env.host.confirm(ORG, FID, SESSION, prepared["commit_id"],
                                     principal="the-session", wait_s=0.05)
    assert waiting["state"] == "awaiting_approval" and len(env.approvals.created) == 1
    assert env.notes == [] and FID not in env.heads


@pytest.mark.asyncio
async def test_a_job_whose_definition_does_not_name_the_folder_waits_for_approval(env):
    _as_job_host(env, folders=("some-other-folder",))
    await env.host.acquire(ORG, FID, JOB, wait_s=1)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    await env.host.begin(ORG, FID, JOB)
    prepared = await env.host.prepare(ORG, FID, JOB)
    waiting = await env.host.confirm(ORG, FID, JOB, prepared["commit_id"], principal="the-job",
                                     wait_s=0.05)
    assert waiting["state"] == "awaiting_approval" and env.notes == []


@pytest.mark.asyncio
async def test_a_job_under_the_gate_commits_as_any_holder_does_with_no_note(env):
    _as_job_host(env)
    await env.host.acquire(ORG, FID, JOB, wait_s=1)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES
    await env.host.begin(ORG, FID, JOB)
    prepared = await env.host.prepare(ORG, FID, JOB)
    done = await env.host.confirm(ORG, FID, JOB, prepared["commit_id"])
    assert done["state"] == "committed" and env.notes == []


def test_the_default_job_lookups_are_the_job_settings_helpers(monkeypatch):
    """Through tools/dashboard/jobs (E6.1): the run by payload.holder, the
    definition only when persona-signed, the note appended to the run."""
    from tools.dashboard import jobs

    calls = []
    monkeypatch.setattr(jobs, "run_for_holder",
                        lambda holder, org: calls.append(("run", holder, org)) or ("k", {}))
    monkeypatch.setattr(jobs, "append_note",
                        lambda holder, note, org: calls.append(("note", holder, note, org)) or True)

    def refused(key, org):
        raise jobs.JobRefused("not persona-signed")

    monkeypatch.setattr(jobs, "signed_definition", refused)
    assert shared_folder_host._job_run(ORG, JOB) == ("k", {})
    assert shared_folder_host._job_definition(ORG, "autonomy-developer:refresh") is None
    shared_folder_host._job_note(ORG, JOB, "pre-approved commit f 1")
    assert calls == [("run", JOB, ORG), ("note", JOB, "pre-approved commit f 1", ORG)]


@pytest.mark.asyncio
async def test_a_job_whose_container_stopped_gets_no_pre_approval(env):
    """Between the container stopping and the next renewal dropping the
    lease, the holder is no longer a live job: the commit waits."""
    _as_job_host(env)
    await env.host.acquire(ORG, FID, JOB, wait_s=1)
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    await env.host.begin(ORG, FID, JOB)
    prepared = await env.host.prepare(ORG, FID, JOB)
    env.host.container_running = lambda name: False          # the row still says running
    waiting = await env.host.confirm(ORG, FID, JOB, prepared["commit_id"], principal="the-job",
                                     wait_s=0.05)
    assert waiting["state"] == "awaiting_approval" and env.notes == []


@pytest.mark.asyncio
async def test_a_job_whose_definition_is_not_the_operators_signed_one_waits(env):
    """jobs.signed_definition refuses a definition not signed by this
    dashboard's operator (E6.1's security fix); the lookup gives none, and
    the commit takes the approval path."""
    _as_job_host(env)
    await env.host.acquire(ORG, FID, JOB, wait_s=1)
    env.host.job_definition = lambda org, key: None
    env.copies.delta_bytes = COMMIT_APPROVAL_BYTES + 1
    await env.host.begin(ORG, FID, JOB)
    prepared = await env.host.prepare(ORG, FID, JOB)
    waiting = await env.host.confirm(ORG, FID, JOB, prepared["commit_id"], principal="the-job",
                                     wait_s=0.05)
    assert waiting["state"] == "awaiting_approval" and env.notes == []
