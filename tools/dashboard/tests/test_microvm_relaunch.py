"""Resume, retry and restart of a microVM session (auto-0f369; graph://c3bb7668-cbf
task 1): each is a new VM on the SAME host, on the session's kept disk, at the
machine type the member chose, under a fresh grant whose resume_of is the
previous grant, entered through the lifecycle FSM from a terminal state; never a
local container. Each is admitted by its route as the session lifecycle
worker's job, as a container's is, and the job runs through the real handlers,
microvm_placement, microvm_launch.launch_on_host, its record and the transition
authority; only the host call (remote_api.call), the bundle build and the
sign-in and serving-key lookups are stand-ins."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import threading
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import microvm_launch, remote_api, server, session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY
from tools.network import session_grant
from tools.network.idkit import KeyPair, Subject, issue_cert

NAME = "auto-test-designer"     # seeded by conftest.test_db (project "autonomy")
HOME_PUB = "a0" * 32
HOST_PUB = "f3" * 32
HOST_PERSONA = "d3" * 32
ORG = "genesis-" + "ab" * 28
UUID = "11111111-2222-3333-4444-555555555555"
DISK = "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a01"
SIZE = {"vcpu": 16, "mem_mib": 16384}      # a machine type (session_grant)


@pytest.fixture
def queued(monkeypatch):
    jobs = []
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue",
                        lambda job: jobs.append(job) or True)
    return jobs


@pytest.fixture
def host(monkeypatch):
    """The session's host as the dashboard reaches it: each call recorded,
    answered from *replies*."""
    from agents import session_launcher, workspace_settings
    from tools.dashboard import org_sync_channels
    from tools.dashboard.tests.test_microvm_launch import _parts, _Reply

    persona, serving = KeyPair.generate(), KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(persona, serving.public_hex, scope=("fleet:sync",), org=ORG,
                      subject=Subject("persona", persona.public_hex),
                      not_before=now - 60, not_after=now + 86_400)
    monkeypatch.setattr(org_sync_channels, "provider", lambda: lambda: {
        "autonomy": SimpleNamespace(machine_key=serving, persona_cert=cert)})
    proj = SimpleNamespace(mounts={}, id="autonomy", graph_project="autonomy", harness="claude",
                           image="autonomy/autonomy-developer", capabilities=())
    monkeypatch.setattr(workspace_settings, "get_workspace",
                        lambda name: proj if name == "autonomy" else (_ for _ in ()).throw(KeyError(name)))
    monkeypatch.setattr(session_launcher, "choose_launch_signins",
                        lambda harness, account=None, account_org=None: (None, [], {}))
    monkeypatch.setattr(session_launcher, "secret_file_refusals", lambda caps, where: [])
    monkeypatch.setattr(microvm_launch, "_where", lambda pub, org=None, launched_by="local": {
        "machine": "Home", "machine_pub": HOME_PUB, "home_machine": "Home",
        "home_machine_pub": HOME_PUB, "launched_by": "local", "remote": False,
        "placement": "a Firecracker microVM on the host SJC-3"})
    monkeypatch.setattr(microvm_launch, "host_name", lambda pub, org=None: "SJC-3")
    built = []

    def build_bundle(proj_, launch, choice, where, host_folders=None, resume=False):
        built.append({**launch, "_resume_bundle": resume})
        data = b"bundle-for-" + launch["session"].encode()
        return io.BytesIO(data), hashlib.sha256(data).hexdigest(), SimpleNamespace(
            credential_env=[], vault_payloads={}, env=[])

    monkeypatch.setattr(microvm_launch, "build_bundle", build_bundle)
    replies, calls = [], []

    async def call(target, method, path, *, body=None, headers=None, **kw):
        if path == "/api/events":
            # The host's event stream, which the dashboard opens for its live
            # VM sessions: not part of these exchanges, and never connected
            # here (no reconcile runs under the test).
            return {"refusal": "test-no-event-stream"}, None
        launch_doc = None
        if body is not None and headers and "multipart" in headers.get("content-type", ""):
            raw = b"".join([piece async for piece in body])
            launch_doc, _bundle = _parts(headers["content-type"], raw)
        calls.append({"target": target, "method": method, "path": path, "body": launch_doc,
                      "state": dashboard_db.get_session(NAME)["state"]})
        reply = replies.pop(0)
        status, data, record = reply(path, launch_doc) if callable(reply) else reply
        if status is None:
            return record, None
        return ({"v": 1, "ok": True, "result": {"status": status, "headers": {}}},
                _Reply(json.dumps(data).encode()))

    monkeypatch.setattr(remote_api, "call", call)
    return SimpleNamespace(replies=replies, calls=calls, built=built, serving=serving)


def _vm(monkeypatch, tmp_path, state: str, *, recorded=True):
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    from tools import data_paths

    monkeypatch.setattr(data_paths, "local_session_path", lambda path: path)
    sessions = tmp_path / "agent-runs" / f"{NAME}-20261120-030000" / "sessions"
    sessions.mkdir(parents=True)
    jsonl = sessions / f"{UUID}.jsonl"
    jsonl.write_text("{}\n")
    dashboard_db.get_conn().execute(
        "UPDATE tmux_sessions SET session_uuid = ?, jsonl_path = ? WHERE tmux_name = ?",
        (UUID, str(jsonl), NAME))
    dashboard_db.get_conn().commit()
    dashboard_db.set_session_placement(
        NAME, backend="microvm", host="SJC-3", host_machine_pub=HOST_PUB, grant_id="g-1",
        host_persona_pub=HOST_PERSONA, **({"session_disk_id": DISK, "size": SIZE}
                                          if recorded else {}))
    if state == "FAILED":
        STATE_AUTHORITY.transition(NAME, "FAILED", cause="t", failed_phase="waiting_ready",
                                   reason="boom")
    elif state == "ENDED":
        STATE_AUTHORITY.transition(NAME, "ENDED", cause="t")
    return str(jsonl)


ACCEPTED = (202, {"session": NAME, "vm_state": "ALLOCATED"}, {"ok": True})


@pytest.fixture(autouse=True)
def dashboard_loop(monkeypatch):
    """The dashboard's event loop, where a job's host calls run
    (tmux_send.run_on_loop), on its own thread as in the dashboard."""
    from tools.dashboard import tmux_send

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(tmux_send, "_loop", loop)
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


def _run(queued):
    """The worker runs the admitted jobs, one session lane in order, through
    the handlers it registered."""
    jobs = list(queued)
    queued.clear()
    for job in jobs:
        assert job.config["kind"] == "microvm"
        server._SESSION_LIFECYCLE_WORKER._handle_job(job)
    return jobs


def _reason():
    return json.loads(dashboard_db.get_session(NAME)["lifecycle_detail"])["reason"]


def _assert_resumed_on_the_kept_disk(host):
    (create,) = [c for c in host.calls if c["path"] == "/api/session/create"]
    grant = session_grant.verify(create["body"]["grant"], host_machine_pub=HOST_PUB,
                                 check_expiry=True)
    assert grant["resume_of"] == "g-1"                       # the previous grant
    assert grant["disk"]["session_disk_id"] == DISK          # the kept disk
    assert grant["size"] == SIZE                             # the member's machine type
    # Pinned to its disk's host, so it is admitted by the named (fits now)
    # rule there, not the auto rule's window (SJC-3, 2026-11-30).
    assert create["body"].get("named") is True
    assert create["target"] == ("org", {"org": "autonomy", "persona_pub": HOST_PERSONA,
                                        "machine_pub": HOST_PUB})    # the same host
    # Entered through the FSM, from the terminal state.
    assert create["state"] == "LAUNCHING"
    assert host.built[-1]["resume_uuid"] == UUID             # the harness's own transcript
    assert host.built[-1]["_resume_bundle"] is True          # no repository shipped (auto-73rgq)
    placement = dashboard_db.get_session_placement(NAME)
    assert (placement["grant_id"], placement["session_disk_id"], placement["microvm_size"]) \
        == (grant["grant_id"], DISK, SIZE)


@pytest.mark.parametrize("state, call, action", [
    ("FAILED", lambda c, jsonl: c.post(f"/api/session/{NAME}/retry"), "retry"),
    ("ENDED", lambda c, jsonl: c.post(f"/api/session/{NAME}/resume", json={}), "start"),
    ("ENDED", lambda c, jsonl: c.post(
        "/api/session/resume", json={"session_uuid": UUID, "file_path": jsonl}), "start"),
])
def test_resume_and_retry_relaunch_on_the_same_host_and_kept_disk(
        test_client, queued, host, monkeypatch, tmp_path, state, call, action):
    jsonl = _vm(monkeypatch, tmp_path, state)
    host.replies.append(ACCEPTED)
    resp = call(test_client, jsonl)
    assert resp.status_code == 202, resp.text[:300]
    assert host.calls == []                                  # admitted, not yet run
    assert [j.action for j in _run(queued)] == [action]      # the worker's job, as a container's
    _assert_resumed_on_the_kept_disk(host)


def test_restart_stops_the_vm_then_resumes_it_on_its_kept_disk(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "ACTIVE")

    def kill(path, _doc):
        assert path == f"/api/terminal/{NAME}/kill"
        # The host stopped the VM: its vm.state STOPPED ends the row.
        STATE_AUTHORITY.transition(NAME, "ENDED", cause="microvm:vm-stopped")
        return 200, {"status": "killed", "id": NAME}, {"ok": True}

    host.replies.extend([kill, ACCEPTED])
    resp = test_client.post(f"/api/session/{NAME}/restart")
    assert resp.status_code == 202 and resp.json()["status"] == "restarting"
    assert [j.action for j in _run(queued)] == ["restart"]
    # The kill first, then the create on the kept disk.
    assert [c["path"] for c in host.calls] == [f"/api/terminal/{NAME}/kill",
                                               "/api/session/create"]
    _assert_resumed_on_the_kept_disk(host)


@pytest.mark.parametrize("kept, asked", [({}, (None, None)), ({"account_id": "a1"}, ("a1", None))])
def test_a_resumed_vm_starts_with_the_account_that_is_kept(
        test_client, queued, host, monkeypatch, tmp_path, kept, asked):
    from agents import session_launcher
    from tools.dashboard import refused_signin

    _vm(monkeypatch, tmp_path, "ENDED")
    seen = []
    monkeypatch.setattr(refused_signin, "kept", lambda row: kept)
    monkeypatch.setattr(session_launcher, "choose_launch_signins",
                        lambda harness, account=None, org=None: seen.append((account, org)) or (None, [], {}))
    host.replies.append(ACCEPTED)
    assert test_client.post(f"/api/session/{NAME}/resume", json={}).status_code == 202
    _run(queued)
    assert seen == [asked]


def test_a_resumed_vm_is_on_record_with_the_account_it_starts_with(
        test_client, queued, host, monkeypatch, tmp_path):
    """Its card, and the calls the ledger charges, follow the account chosen
    at each start, from the moment of that choice."""
    from agents import session_launcher

    _vm(monkeypatch, tmp_path, "ENDED")
    dashboard_db.note_session_account(NAME, "a1", since=1_000.0)
    monkeypatch.setattr(session_launcher, "choose_launch_signins", lambda harness, account=None, org=None: (
        "a2", [], {"account_id": "a2", "method": "headroom", "at": "2026-11-20T03:00:00+00:00"}))
    host.replies.append(ACCEPTED)
    assert test_client.post(f"/api/session/{NAME}/resume", json={}).status_code == 202
    _run(queued)
    assert dashboard_db.get_session(NAME)["harness_token"] == "a2"
    assert [tuple(r) for r in dashboard_db.get_conn().execute(
        "SELECT since, account FROM session_accounts WHERE tmux_name = ? ORDER BY since", (NAME,))] \
        == [(1_000.0, "a1"), (1_795_143_600.0, "a2")]


def test_two_queued_restarts_stop_and_relaunch_one_vm(
        test_client, queued, host, monkeypatch, tmp_path):
    """Both requests find the row ACTIVE and are admitted for its VM; the
    second job finds that VM replaced by the first's relaunch and does
    nothing: it never kills the replacement by the reused name."""
    _vm(monkeypatch, tmp_path, "ACTIVE")

    def kill(path, _doc):
        STATE_AUTHORITY.transition(NAME, "ENDED", cause="microvm:vm-stopped")
        return 200, {"status": "killed", "id": NAME}, {"ok": True}

    host.replies.extend([kill, ACCEPTED])
    for _ in range(2):
        assert test_client.post(f"/api/session/{NAME}/restart").status_code == 202
    assert [j.config["grant_id"] for j in queued] == ["g-1", "g-1"]
    _run(queued)
    assert [c["path"] for c in host.calls] == [f"/api/terminal/{NAME}/kill",
                                               "/api/session/create"]
    _assert_resumed_on_the_kept_disk(host)
    assert dashboard_db.get_session(NAME)["state"] == "LAUNCHING"


def test_a_restart_whose_vm_does_not_stop_fails_as_a_containers_teardown(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "ACTIVE")
    host.replies.append((409, {"error": "no such VM"}, {}))
    assert test_client.post(f"/api/session/{NAME}/restart").status_code == 202
    _run(queued)
    assert [c["path"] for c in host.calls] == [f"/api/terminal/{NAME}/kill"]
    assert dashboard_db.get_session(NAME)["state"] == "FAILED"
    assert "did not reach the ended state" in _reason() and "no such VM" in _reason()


def test_a_refused_resume_leaves_the_previous_grant_for_the_next_retry(
        test_client, queued, host, monkeypatch, tmp_path):
    """The host puts the session's STOPPED record back, under the previous
    grant, when a resume does not start: the record names that grant again,
    so the next retry's resume_of is accepted."""
    _vm(monkeypatch, tmp_path, "ENDED")
    held = {"grant": "g-1"}                              # the host's STOPPED record
    refuse_once = [True]

    def host_side(path, doc):
        grant = doc["grant"]
        if grant["resume_of"] != held["grant"]:
            return 409, {"refusal": "not-resumable", "error": "not that grant"}, {}
        if refuse_once:
            refuse_once.pop()
            return 409, {"refusal": "host-at-capacity", "error": "full"}, {}
        held["grant"] = grant["grant_id"]
        return ACCEPTED

    host.replies.extend([host_side, host_side])
    assert test_client.post(f"/api/session/{NAME}/resume", json={}).status_code == 202
    _run(queued)
    assert "host-at-capacity" in _reason()
    assert dashboard_db.get_session_placement(NAME)["grant_id"] == "g-1"
    second = test_client.post(f"/api/session/{NAME}/retry")
    assert second.status_code == 202, second.text[:300]
    _run(queued)
    creates = [c for c in host.calls if c["path"] == "/api/session/create"]
    assert [c["body"]["grant"]["resume_of"] for c in creates] == ["g-1", "g-1"]
    assert dashboard_db.get_session_placement(NAME)["grant_id"] == held["grant"]
    assert dashboard_db.get_session(NAME)["state"] == "LAUNCHING"


def test_a_relaunched_session_gets_its_start_job_again_and_reaches_active(
        test_client, queued, host, monkeypatch, tmp_path):
    """The start job (screen poll, then ACTIVE) runs for each launch of the
    name: one already enqueued for the first launch does not suppress the
    relaunch's."""
    from tools.dashboard import microvm_lifecycle

    _vm(monkeypatch, tmp_path, "ENDED")
    monkeypatch.setattr(microvm_lifecycle, "_started", {NAME})     # the first launch's
    jobs = []

    def start_job(name, config):                         # stands in for the worker's job
        jobs.append(name)
        STATE_AUTHORITY.transition(name, "ACTIVE", cause="start-job")
        return True

    monkeypatch.setattr(microvm_lifecycle, "_start_hook", start_job)
    host.replies.append(ACCEPTED)
    assert test_client.post(f"/api/session/{NAME}/resume", json={}).status_code == 202
    _run(queued)
    microvm_lifecycle.apply_event(HOST_PUB, "harness.started", {"s": NAME})
    assert jobs == [NAME]
    assert dashboard_db.get_session(NAME)["state"] == "ACTIVE"


def test_two_admitted_relaunches_reach_the_host_once_and_the_loser_changes_nothing(
        test_client, queued, host, monkeypatch, tmp_path):
    """Both requests find the row ENDED and are admitted; the job's first act
    is the FSM's conditional transition into LAUNCHING (only from ENDED or
    FAILED), so the second job loses it and touches nothing."""
    _vm(monkeypatch, tmp_path, "ENDED")
    host.replies.append(ACCEPTED)
    for _ in range(2):
        assert test_client.post(f"/api/session/{NAME}/resume", json={}).status_code == 202
    assert len(_run(queued)) == 2
    creates = [c for c in host.calls if c["path"] == "/api/session/create"]
    assert len(creates) == 1                             # exactly one reached the host
    winner = creates[0]["body"]["grant"]["grant_id"]
    assert dashboard_db.get_session_placement(NAME)["grant_id"] == winner
    assert dashboard_db.get_session(NAME)["state"] == "LAUNCHING"


def test_a_lost_session_disk_is_the_hosts_refusal_on_the_card(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "ENDED")
    host.replies.append((409, {"refusal": "session-disk-lost", "error": "not on this host"}, {}))
    assert test_client.post(f"/api/session/{NAME}/resume", json={}).status_code == 202
    _run(queued)
    assert dashboard_db.get_session(NAME)["state"] == "FAILED"
    assert "session-disk-lost" in _reason()


def test_an_unreachable_host_is_host_unreachable_on_the_card(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "FAILED")
    host.replies.append((None, None, {"refusal": "connector-refused-request", "at": "local"}))
    assert test_client.post(f"/api/session/{NAME}/retry").status_code == 202
    _run(queued)
    assert dashboard_db.get_session(NAME)["state"] == "FAILED"
    assert "host-unreachable" in _reason() and "could not be reached" in _reason()


def test_a_live_vm_session_is_not_resumed(test_client, queued, host, monkeypatch, tmp_path):
    """Entry into a launch only from a terminal state: refused at admission."""
    _vm(monkeypatch, tmp_path, "ACTIVE")
    resp = test_client.post(f"/api/session/{NAME}/resume", json={})
    assert resp.status_code == 409 and "not ended or failed" in resp.json()["error"]
    assert queued == [] and host.calls == []
    assert dashboard_db.get_session(NAME)["state"] == "ACTIVE"
