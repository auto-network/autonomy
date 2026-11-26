"""Resume, retry and restart of a microVM session (auto-0f369; graph://c3bb7668-cbf
task 1): each is a new VM on the SAME host, on the session's kept disk, at the
machine type the member chose, under a fresh grant whose resume_of is the
previous grant, entered through the lifecycle FSM from a terminal state; never a
local container. Driven through the real routes, microvm_placement.relaunch,
microvm_launch.launch_on_host, its record and the transition authority; only
the host call (remote_api.call), the bundle build and the sign-in and serving-key
lookups are stand-ins. A container row behaves as before."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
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
    proj = SimpleNamespace(id="autonomy", graph_project="autonomy", harness="claude",
                           image="autonomy/autonomy-developer", capabilities=())
    monkeypatch.setattr(workspace_settings, "get_workspace",
                        lambda name: proj if name == "autonomy" else (_ for _ in ()).throw(KeyError(name)))
    monkeypatch.setattr(session_launcher, "choose_launch_signins",
                        lambda harness, account=None, account_org=None: (None, [], {}))
    monkeypatch.setattr(session_launcher, "secret_file_refusals", lambda caps, where: [])
    monkeypatch.setattr(microvm_launch, "_where", lambda pub: {
        "machine": "SJC-3", "machine_pub": pub, "home_machine": "Home",
        "home_machine_pub": HOME_PUB, "launched_by": "local", "remote": True})
    built = []

    def build_bundle(proj_, launch, choice, where):
        built.append(dict(launch))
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
        status, data, record = replies.pop(0)(path) if callable(replies[0]) else replies.pop(0)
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


def _assert_resumed_on_the_kept_disk(host, resp):
    assert resp.status_code == 202, resp.text[:300]
    (create,) = [c for c in host.calls if c["path"] == "/api/session/create"]
    grant = session_grant.verify(create["body"]["grant"], host_machine_pub=HOST_PUB,
                                 check_expiry=True)
    assert grant["resume_of"] == "g-1"                       # the previous grant
    assert grant["disk"]["session_disk_id"] == DISK          # the kept disk
    assert grant["size"] == SIZE                             # the member's machine type
    assert create["target"] == ("org", {"org": "autonomy", "persona_pub": HOST_PERSONA,
                                        "machine_pub": HOST_PUB})    # the same host
    # Entered through the FSM (register_pending), from the terminal state.
    assert create["state"] == "LAUNCHING"
    assert host.built[-1]["resume_uuid"] == UUID             # the harness's own transcript
    placement = dashboard_db.get_session_placement(NAME)
    assert (placement["grant_id"], placement["session_disk_id"], placement["microvm_size"]) \
        == (grant["grant_id"], DISK, SIZE)


@pytest.mark.parametrize("state, call", [
    ("FAILED", lambda c, jsonl: c.post(f"/api/session/{NAME}/retry")),
    ("ENDED", lambda c, jsonl: c.post(f"/api/session/{NAME}/resume", json={})),
    ("ENDED", lambda c, jsonl: c.post(
        "/api/session/resume", json={"session_uuid": UUID, "file_path": jsonl})),
])
def test_resume_and_retry_relaunch_on_the_same_host_and_kept_disk(
        test_client, queued, host, monkeypatch, tmp_path, state, call):
    jsonl = _vm(monkeypatch, tmp_path, state)
    host.replies.append(ACCEPTED)
    _assert_resumed_on_the_kept_disk(host, call(test_client, jsonl))
    assert queued == []                                      # never a local container's job


def test_restart_stops_the_vm_then_resumes_it_on_its_kept_disk(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "ACTIVE")

    def kill(path):
        assert path == f"/api/terminal/{NAME}/kill"
        # The host stopped the VM: its vm.state STOPPED ends the row.
        STATE_AUTHORITY.transition(NAME, "ENDED", cause="microvm:vm-stopped")
        return 200, {"status": "killed", "id": NAME}, {"ok": True}

    host.replies.extend([kill, ACCEPTED])
    resp = test_client.post(f"/api/session/{NAME}/restart")
    assert resp.status_code == 202 and resp.json()["status"] == "restarting"
    steps = (f"/api/terminal/{NAME}/kill", "/api/session/create")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and \
            [c["path"] for c in host.calls if c["path"] in steps] != list(steps):
        time.sleep(0.05)
    # The kill first, then the create on the kept disk (the event stream the
    # launch opens is the host's usual one).
    assert [c["path"] for c in host.calls if c["path"] in steps] == list(steps)
    _assert_resumed_on_the_kept_disk(host, SimpleNamespace(status_code=202, text=""))
    assert queued == []


def test_a_lost_session_disk_is_the_hosts_refusal_on_the_card(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "ENDED")
    host.replies.append((409, {"refusal": "session-disk-lost", "error": "not on this host"}, {}))
    resp = test_client.post(f"/api/session/{NAME}/resume", json={})
    assert resp.status_code == 409 and resp.json()["refusal"] == "session-disk-lost"
    row = dashboard_db.get_session(NAME)
    assert row["state"] == "FAILED"
    assert "session-disk-lost" in json.loads(row["lifecycle_detail"])["reason"]


def test_an_unreachable_host_is_host_unreachable_on_the_card(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "FAILED")
    host.replies.append((None, None, {"refusal": "connector-refused-request", "at": "local"}))
    resp = test_client.post(f"/api/session/{NAME}/retry")
    assert resp.status_code == 503 and resp.json()["refusal"] == "host-unreachable"
    row = dashboard_db.get_session(NAME)
    assert row["state"] == "FAILED"
    assert "could not be reached" in json.loads(row["lifecycle_detail"])["reason"]


def test_a_vm_row_without_its_disk_and_machine_type_is_not_resumable(
        test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "ENDED", recorded=False)
    resp = test_client.post(f"/api/session/{NAME}/resume", json={})
    assert resp.status_code == 409 and resp.json()["refusal"] == "not-resumable"
    assert host.calls == [] and dashboard_db.get_session(NAME)["state"] == "ENDED"


def test_a_live_vm_session_is_not_resumed(test_client, queued, host, monkeypatch, tmp_path):
    _vm(monkeypatch, tmp_path, "ACTIVE")
    resp = test_client.post(f"/api/session/{NAME}/resume", json={})
    assert resp.status_code == 409 and host.calls == []
    assert dashboard_db.get_session(NAME)["state"] == "ACTIVE"


def test_a_container_row_still_retries(test_client, queued, monkeypatch):
    STATE_AUTHORITY.transition(NAME, "FAILED", cause="t", failed_phase="waiting_ready",
                               reason="boom")
    resp = test_client.post(f"/api/session/{NAME}/retry")
    assert resp.status_code == 202, resp.text[:300]
    assert [j.action for j in queued] == ["retry"]


def test_a_container_row_still_restarts(test_client, queued):
    resp = test_client.post(f"/api/session/{NAME}/restart")
    assert resp.status_code == 202, resp.text[:300]
    assert [j.action for j in queued] == ["restart"]
