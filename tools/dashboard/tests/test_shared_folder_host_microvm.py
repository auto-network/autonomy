"""The lease host for a session in a microVM on a host (bead auto-kp5u3;
graph://f7dc2e42-622 part B; graph://e76eed17-f80 §8.3-8.4).

The dashboard keeps the authority: who may hold, the lease row, the approval
over 100,000,000 bytes, the head row. The session's host does the rest, and
is a fake here that answers the eight control calls. A container session's
path is covered, unchanged, by test_shared_folder_host.py.
"""

from __future__ import annotations

import asyncio

import pytest

from tools.dashboard import shared_folder_host
from tools.dashboard.shared_folder_host import COMMIT_APPROVAL_BYTES, FolderLeaseError, LeaseHost
from tools.dashboard.shared_folder_remote import HostRefused, reply
from tools.dashboard.tests.test_shared_folder_host import (
    FID, HERE, MOUNT, ORG, PERSONA, Clock, FakeApprovals, Record, Rows,
)
from tools.graph.schemas.registry import validate_payload
from tools.graph.schemas.shared_folder import SHARED_FOLDER_HEAD_SET_ID
from tools.network.shared_folders.lease import LeaseStore

VM = "auto-vm-1"
HOST = "h" * 64
M0, M1 = "a" * 64, "b" * 64
DELTA = "d" * 64


class FakeHost:
    """The session's host: its copy's manifest, and the eight calls."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.manifest: str | None = M0          # what the host's copy is at
        self.has_copy = True
        self.reachable = True
        self.candidate_bytes = 1_000
        self.next_manifest = M1
        self.refuse: dict[str, HostRefused] = {}
        self.dirty = False
        self.process_result: dict | None = None

    async def call(self, host, session, org, folder_id, verb, body=None):
        assert (host, org, folder_id) == (HOST, ORG, FID)
        self.calls.append((verb, dict(body or {})))
        if not self.reachable:
            raise HostRefused("host_unreachable", "no answer", 503)
        if verb in self.refuse:
            raise self.refuse[verb]
        if verb == "copy":
            return {"has_copy": self.has_copy, "manifest": self.manifest}
        if verb == "grant":
            if body["head"] != self.manifest:
                raise HostRefused("not_at_manifest", "the host's copy is not at that head")
            return {"base": self.manifest, "working_path": "/shared/librarian-work"}
        if verb == "begin":
            return {"commit_dir": "/run/folder-w/commit"}
        if verb == "prepare":
            return {"commit_id": "c-1", "base": self.manifest, "manifest": self.next_manifest,
                    "candidate_sha256": DELTA, "candidate_bytes": self.candidate_bytes,
                    "changed": ["a.txt"], "deleted": []}
        if verb == "process" and getattr(self, "drop_once", False):
            self.drop_once = False                     # the connection dropped mid-call
            raise HostRefused("host_unreachable", "the session's host did not answer", 503)
        if verb == "process" and getattr(self, "processing", 0) > 0:
            self.processing -= 1                       # the host's task not done yet
            await asyncio.sleep(0.05)
            return {"state": "processing"}
        if verb == "process":
            return self.process_result or {
                "manifest_sha256": self.next_manifest, "delta_sha256": DELTA,
                "delta_bytes": self.candidate_bytes, "folder_bytes": 5_000}
        if verb == "release":
            if self.dirty and not body.get("discard_uncommitted"):
                raise HostRefused("uncommitted_changes", "the copy has uncommitted changes")
            return {}
        return {}

    def verbs(self) -> list[str]:
        return [verb for verb, _body in self.calls]


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(shared_folder_host, "APPROVAL_POLL_S", 0.01)
    rows, clock, heads, approvals, fake = Rows(), Clock(), {}, FakeApprovals(), FakeHost()
    live_vms = {VM}
    state = {"write_head_fails": False}
    heads[FID] = {"generation": 3, "manifest_sha256": M0, "committed_at": 1, "delta_sha256": DELTA,
                  "delta_bytes": 1, "folder_bytes": 1}

    def write_head(org, folder_id, payload):
        if state["write_head_fails"]:
            raise RuntimeError("settings_unsigned")
        validate_payload(SHARED_FOLDER_HEAD_SET_ID, 1, payload)
        heads[folder_id] = payload

    def make() -> LeaseHost:
        return LeaseHost(
            lease_store=lambda org: LeaseStore(org, read_key=rows.read_key, upsert=rows.upsert,
                                               remove=rows.remove, clock=clock),
            machine=lambda: HERE, persona=lambda org: PERSONA,
            alive=lambda s: False,              # no session of this test runs here
            workspace_of=lambda s: "autonomy-developer",
            declared_mount=lambda org, f, ws: MOUNT if f == FID else None,
            has_copy=lambda org, f: False,      # and this dashboard keeps no copy
            read_head=lambda org, f: heads.get(f), write_head=write_head,
            approvals=lambda: approvals, root=tmp_path, clock=clock, settle_s=0,
            sync_wait_s=0.2, host_retry_s=0.01,
            runtime_host=lambda s: HOST if s.startswith("auto-vm") else None,
            vm_live=lambda s: s in live_vms, host_calls=fake,
            lease_rows=lambda org: [(k, v["payload"]) for k, v in rows.rows.items()],
        )

    return type("Env", (), dict(host=make(), make=make, rows=rows, clock=clock, heads=heads,
                                approvals=approvals, fake=fake, live_vms=live_vms, state=state))


async def _held(env):
    body = await env.host.acquire(ORG, FID, VM, wait_s=1)
    assert body["state"] == "held", body
    return body


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_live_vm_session_is_granted_and_the_row_names_the_dashboard(env):
    body = await _held(env)
    lease = env.rows.rows[FID]["payload"]
    assert (lease["session"], lease["machine"], lease["persona"]) == (VM, HERE, PERSONA)
    assert body["working_path"] == "/shared/librarian-work" and body["base_generation"] == 3
    assert env.fake.verbs() == ["copy", "grant"]
    assert env.fake.calls[1] == ("grant", {"head": M0})
    assert env.host.holding(ORG, FID, VM).host == HOST


@pytest.mark.asyncio
async def test_a_vm_that_is_not_live_is_refused_and_nothing_is_written(env):
    env.live_vms.clear()
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, VM, wait_s=1)
    assert refused.value.code == "session_not_live"
    assert env.rows.rows == {} and env.fake.calls == []


@pytest.mark.asyncio
async def test_no_lease_is_requested_when_the_host_has_no_copy(env):
    env.fake.has_copy = False
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, VM, wait_s=1)
    assert refused.value.code == "no_local_copy" and env.rows.rows == {}


@pytest.mark.asyncio
async def test_a_host_behind_the_head_is_asked_again_until_it_catches_up(env):
    env.fake.manifest = None                    # the host's copy is not at the head yet

    async def catch_up():
        await asyncio.sleep(0.05)
        env.fake.manifest = M0

    task = asyncio.create_task(catch_up())
    await _held(env)
    await task
    assert env.fake.verbs().count("grant") > 1


@pytest.mark.asyncio
async def test_a_host_that_never_reaches_the_head_fails_head_not_reached(env):
    env.fake.manifest = None
    body = await env.host.acquire(ORG, FID, VM, wait_s=2)
    assert (body["state"], body["reason"]) == ("lost", "head_not_reached")
    assert FID not in env.rows.rows             # the claim was released
    await _settle()
    assert env.fake.verbs()[-1] == "release"    # and the host told to discard


@pytest.mark.asyncio
async def test_commit_under_the_limit_writes_the_head_from_the_hosts_result(env):
    await _held(env)
    begun = await env.host.begin(ORG, FID, VM)
    assert begun["commit_dir"] == "/run/folder-w/commit"
    prepared = await env.host.prepare(ORG, FID, VM)
    assert (prepared["commit_id"], prepared["commit_bytes"], prepared["changed_files"]) == ("c-1", 1_000, 1)
    assert prepared["approval_required"] is False
    done = await env.host.confirm(ORG, FID, VM, "c-1")
    assert (done["state"], done["generation"]) == ("committed", 4)
    head = env.heads[FID]
    assert (head["generation"], head["manifest_sha256"], head["delta_sha256"],
            head["delta_bytes"], head["folder_bytes"]) == (4, M1, DELTA, 1_000, 5_000)
    assert env.fake.verbs() == ["copy", "grant", "begin", "prepare", "process", "published"]
    assert env.fake.calls[-1] == ("published", {"commit_id": "c-1", "generation": 4, "release": False})
    holding = env.host.holding(ORG, FID, VM)
    assert (holding.state, holding.base, holding.base_generation) == ("held", M1, 4)
    # The dashboard's own head arrival is not taken for another commit.
    env.host.check_folders({FID})
    assert holding.state == "held"


@pytest.mark.asyncio
async def test_over_the_limit_the_approval_comes_after_prepare_and_before_process(env):
    env.fake.candidate_bytes = COMMIT_APPROVAL_BYTES + 1
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    prepared = await env.host.prepare(ORG, FID, VM)
    assert prepared["approval_required"] is True
    waiting = await env.host.confirm(ORG, FID, VM, "c-1", wait_s=0.05)
    assert waiting["state"] == "awaiting_approval" and waiting["approval_id"]
    assert "process" not in env.fake.verbs() and env.heads[FID]["generation"] == 3
    env.approvals.outcome = "granted"
    done = await env.host.commit_status(ORG, FID, VM, "c-1", wait_s=2)
    assert done["state"] == "committed" and env.heads[FID]["generation"] == 4
    assert env.fake.verbs()[-2:] == ["process", "published"]


@pytest.mark.asyncio
async def test_a_declined_approval_has_the_host_abandon_and_writes_no_head(env):
    env.fake.candidate_bytes = COMMIT_APPROVAL_BYTES + 1
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    await env.host.prepare(ORG, FID, VM)
    await env.host.confirm(ORG, FID, VM, "c-1", wait_s=0.05)
    env.approvals.outcome = "declined"
    done = await env.host.commit_status(ORG, FID, VM, "c-1", wait_s=2)
    await _settle()
    assert done["state"] == "dropped" and env.heads[FID]["generation"] == 3
    assert "process" not in env.fake.verbs()
    assert env.fake.calls[-1] == ("abandon", {"commit_id": "c-1"})


@pytest.mark.asyncio
async def test_a_process_refusal_writes_no_head_row(env):
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    await env.host.prepare(ORG, FID, VM)
    env.fake.refuse["process"] = HostRefused("candidate_mismatch", "the deltas differ", 422)
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.confirm(ORG, FID, VM, "c-1")
    await _settle()
    assert refused.value.code == "candidate_mismatch"
    assert env.heads[FID]["generation"] == 3 and "published" not in env.fake.verbs()
    assert env.host.holding(ORG, FID, VM).state == "held"      # the lease is kept


@pytest.mark.asyncio
async def test_a_result_that_is_not_the_prepared_candidate_is_refused(env):
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    await env.host.prepare(ORG, FID, VM)
    env.fake.process_result = {"manifest_sha256": M1, "delta_sha256": DELTA,
                               "delta_bytes": 999_999, "folder_bytes": 5_000}
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.confirm(ORG, FID, VM, "c-1")
    await _settle()
    assert refused.value.code == "candidate_mismatch" and env.heads[FID]["generation"] == 3
    assert env.fake.calls[-1] == ("abandon", {"commit_id": "c-1"})


@pytest.mark.asyncio
async def test_a_head_row_that_cannot_be_written_leads_to_abandon(env):
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    await env.host.prepare(ORG, FID, VM)
    env.state["write_head_fails"] = True
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.confirm(ORG, FID, VM, "c-1")
    await _settle()
    assert refused.value.code == "head_not_written"
    assert env.fake.verbs()[-2:] == ["process", "abandon"] and "published" not in env.fake.verbs()
    holding = env.host.holding(ORG, FID, VM)
    assert (holding.state, holding.base, holding.base_generation) == ("held", M0, 3)


@pytest.mark.asyncio
async def test_commit_and_release_releases_the_lease_and_the_hosts_copy(env):
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    await env.host.prepare(ORG, FID, VM, release=True)
    done = await env.host.confirm(ORG, FID, VM, "c-1")
    assert done["state"] == "committed"
    assert env.fake.verbs()[-2:] == ["published", "release"]
    assert env.fake.calls[-2][1]["release"] is True
    assert FID not in env.rows.rows
    assert env.host.status(ORG, FID, VM)["state"] == "released"


@pytest.mark.asyncio
async def test_release_asks_the_host_about_uncommitted_changes(env):
    await _held(env)
    env.fake.dirty = True
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.release(ORG, FID, VM)
    assert refused.value.code == "uncommitted_changes" and FID in env.rows.rows
    assert (await env.host.release(ORG, FID, VM, discard_uncommitted=True))["state"] == "released"
    assert FID not in env.rows.rows
    assert env.fake.calls[-1] == ("release", {"discard_uncommitted": True})


@pytest.mark.asyncio
async def test_a_vm_that_stops_is_not_renewed_and_the_host_is_told(env):
    await _held(env)
    before = env.rows.rows[FID]["payload"]["expires"]
    env.clock.now += 60
    env.host.renew_all()
    assert env.rows.rows[FID]["payload"]["expires"] == before + 60
    env.live_vms.clear()
    env.host.renew_all()
    await _settle()
    holding = env.host.holding(ORG, FID, VM)
    assert (holding.state, holding.reason) == ("lost", "session_ended")
    assert FID in env.rows.rows                 # not released: the value expires
    assert env.fake.calls[-1] == ("release", {"discard_uncommitted": True})


@pytest.mark.asyncio
async def test_after_a_restart_and_on_reconnect_grant_is_called_again_for_each_held_lease(env):
    await _held(env)
    restarted = env.make()                      # the dashboard restarts; the row still names it
    adopted = restarted.adopt_remote([ORG])
    assert [(h.session, h.host, h.state, h.base) for h in adopted] == [(VM, HOST, "held", M0)]
    restarted._loop = asyncio.get_running_loop()
    env.fake.calls.clear()
    restarted.on_host_connected(HOST)
    await asyncio.sleep(0.05)
    assert env.fake.calls == [("grant", {"head": M0})]
    assert restarted.holding(ORG, FID, VM).state == "held"
    # A host that cannot be asked keeps the lease; the next connection repeats the grant.
    env.fake.reachable = False
    restarted.on_host_connected(HOST)
    await asyncio.sleep(0.05)
    assert restarted.holding(ORG, FID, VM).state == "held" and FID in env.rows.rows
    env.fake.reachable = True
    env.fake.calls.clear()
    restarted.on_host_connected(HOST)
    await asyncio.sleep(0.05)
    assert env.fake.verbs() == ["grant"]
    # Another host's connection concerns none of these.
    env.fake.calls.clear()
    restarted.on_host_connected("z" * 64)
    await asyncio.sleep(0.02)
    assert env.fake.calls == []


def test_a_host_reply_is_its_body_or_a_named_refusal():
    assert reply(200, {"has_copy": True}) == {"has_copy": True}
    for status, data, record, code in (
        (None, None, {"refusal": "unreachable"}, "host_unreachable"),
        (409, {"error": "not_at_manifest", "detail": "behind"}, None, "not_at_manifest"),
        (500, None, None, "host_status_500"),
        (200, [1], None, "host_reply_malformed"),
    ):
        with pytest.raises(HostRefused) as refused:
            reply(status, data, record)
        assert refused.value.code == code


# ── review of 4474507f1 (merge coordinator, 2026-11-25) ─────────────────

def test_adoption_at_start_survives_a_row_it_cannot_read(env):
    """Start-up adoption runs before the lease host starts: one unreadable
    lease row or head must not leave the machine with no lease host."""
    env.rows.rows[FID] = {"id": "id-1", "payload": {
        "session": VM, "machine": HERE, "persona": PERSONA, "expires": int(env.clock.now) + 600}}
    host = env.make()
    host.read_head = lambda org, f: (_ for _ in ()).throw(RuntimeError("store unreadable"))
    assert host.adopt_remote([ORG]) == []
    broken = env.make()
    broken.lease_store = lambda org: (_ for _ in ()).throw(RuntimeError("store unreadable"))
    assert broken.adopt_remote([ORG]) == []


@pytest.mark.asyncio
async def test_an_unreadable_placement_is_the_container_path_as_before(env):
    """Before this change an acquire never read placement. A placement that
    cannot be read is treated as a session this machine runs: the local
    liveness check decides, and a session not running here is refused."""
    def unreadable(session):
        raise RuntimeError("dashboard.db busy")
    env.host.runtime_host = unreadable
    with pytest.raises(FolderLeaseError) as refused:
        await env.host.acquire(ORG, FID, VM, wait_s=1)
    assert refused.value.code == "session_not_live"      # not placement_unknown
    assert env.fake.calls == [] and env.rows.rows == {}


@pytest.mark.asyncio
async def test_a_repeated_grant_keeps_the_lease_whatever_the_host_refuses(env):
    """A grant repeated after a restart or reconnect must not discard the
    session's uncommitted work because the host was slow or erred."""
    await _held(env)
    for refusal in (HostRefused("host_status_500", "boom", 500),
                    HostRefused("not_at_manifest", "still fetching")):
        env.fake.refuse["grant"] = refusal
        env.host._loop = asyncio.get_running_loop()
        env.host.on_host_connected(HOST)
        await asyncio.sleep(0.4)
        holding = env.host.holding(ORG, FID, VM)
        assert holding.state == "held" and FID in env.rows.rows, refusal.code
        assert "release" not in env.fake.verbs()


@pytest.mark.asyncio
async def test_a_repeated_grant_whose_copy_is_on_another_base_ends_the_holding(env):
    """After a restart the base is taken as the current head. The host says
    which version its writer's copy was made from; if that is not the head,
    another commit became the head meanwhile and this copy cannot commit."""
    await _held(env)
    restarted = env.make()
    restarted.adopt_remote([ORG])
    restarted._loop = asyncio.get_running_loop()
    real = env.fake.call

    async def stale(host, session, org, folder_id, verb, body=None):
        if verb == "grant":
            env.fake.calls.append((verb, dict(body or {})))
            return {"base": "9" * 64, "working_path": "/shared/librarian-work"}
        return await real(host, session, org, folder_id, verb, body)

    env.fake.call = stale
    restarted.on_host_connected(HOST)
    await asyncio.sleep(0.05)
    holding = restarted.holding(ORG, FID, VM)
    assert (holding.state, holding.reason) == ("lost", "head_changed")


@pytest.mark.asyncio
async def test_adoption_never_replaces_a_holding_an_acquire_made_meanwhile(env):
    """Start-up reads the lease rows in a thread and takes them up on the
    loop. An acquire that got there first keeps its holding and its grant."""
    await _held(env)
    mine = env.host.holding(ORG, FID, VM)
    found = env.host.remote_leases([ORG])           # as the start-up thread reads them
    assert [h.address for h in found] == [mine.address]
    assert env.host._holdings[mine.address] is mine  # reading touched nothing
    assert env.host.adopt(found) == []
    assert env.host.holding(ORG, FID, VM) is mine


# ── what a microVM session's read-only view shows (auto-rwlxn) ──────────

@pytest.mark.asyncio
@pytest.mark.parametrize("folders,expected", [
    # the VM started on the current generation
    ({FID: {"generation": 3, "manifest_sha256": M0}},
     {"current_generation": 3, "mounted_generation": 3, "restart_required": False}),
    # a newer generation is available than the one attached at start
    ({FID: {"generation": 2, "manifest_sha256": M1}},
     {"current_generation": 3, "mounted_generation": 2, "restart_required": True}),
    # the host attached the folder empty (it held no version at start): generation 0
    ({}, {"current_generation": 3, "mounted_generation": 0, "restart_required": True}),
])
async def test_status_tells_a_vm_session_when_a_newer_generation_is_available(
        env, monkeypatch, folders, expected):
    async def vm_reply(host, session):
        assert (host, session) == (HOST, VM)
        return {"vm_state": "RUNNING", "folders": folders}
    monkeypatch.setattr(shared_folder_host, "_vm_reply", vm_reply)
    assert await env.host.view(ORG, FID, VM) == expected


@pytest.mark.asyncio
async def test_a_container_session_gets_no_view_fields(env, monkeypatch):
    async def vm_reply(host, session):
        raise AssertionError("a container session's host is never asked")
    monkeypatch.setattr(shared_folder_host, "_vm_reply", vm_reply)
    assert await env.host.view(ORG, FID, "auto-1") == {}


def test_the_status_command_says_when_a_restart_is_required(capsys):
    from tools.graph import folder_cmd
    folder_cmd._print_lease({"folder": FID, "state": "none", "current_generation": 5,
                             "mounted_generation": 4, "restart_required": True})
    # After the restart the view is current: nothing is reported.
    folder_cmd._print_lease({"folder": FID, "state": "none", "current_generation": 5,
                             "mounted_generation": 5, "restart_required": False})
    # A container session's reply has no view fields.
    folder_cmd._print_lease({"folder": FID, "state": "none"})
    assert capsys.readouterr().out.splitlines() == [
        f"{FID}: none",
        "  restart required: generation 5 is available; this session sees generation 4 until it restarts",
        f"{FID}: none",
        f"{FID}: none",
    ]



@pytest.mark.asyncio
async def test_a_long_processing_answers_publishing_and_the_status_reaches_committed(env):
    """auto-cfbfg (SJC-4 2026-11-30 20:23-20:25: the host processed 1001
    files for minutes; the session's confirm, held open, timed out at 120 s):
    a microVM session's commit publishes as a task; confirm answers
    publishing within its wait, the host is asked process again until done,
    and the status reaches committed with the head row written."""
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    await env.host.prepare(ORG, FID, VM, release=False)
    env.fake.processing = 4
    waiting = await env.host.confirm(ORG, FID, VM, "c-1", wait_s=0.05)
    assert waiting["state"] == "publishing"
    done = await env.host.commit_status(ORG, FID, VM, "c-1", wait_s=5)
    assert (done["state"], done["generation"]) == ("committed", 4) and env.heads[FID]["generation"] == 4
    verbs = env.fake.verbs()
    assert verbs.count("prepare") == 1 and verbs.count("process") == 5   # four answered processing
    assert verbs[-1] == "published"



@pytest.mark.asyncio
async def test_an_unanswered_process_is_asked_again_not_dropped(env, monkeypatch):
    """SJC-4 2026-11-30 20:30:56: the dashboard's connection to the host
    dropped mid-process and the commit was dropped while the host went on
    processing it. Asking again joins the host's task, so the commit lands."""
    import tools.dashboard.shared_folder_host as sfh
    monkeypatch.setattr(sfh, "PROCESS_RETRY_S", 0.01)
    await _held(env)
    await env.host.begin(ORG, FID, VM)
    await env.host.prepare(ORG, FID, VM, release=False)
    env.fake.drop_once, env.fake.processing = True, 1
    await env.host.confirm(ORG, FID, VM, "c-1", wait_s=0.05)
    done = await env.host.commit_status(ORG, FID, VM, "c-1", wait_s=5)
    assert done["state"] == "committed"
    verbs = env.fake.verbs()
    assert "abandon" not in verbs and verbs.count("process") == 3 and verbs[-1] == "published"
