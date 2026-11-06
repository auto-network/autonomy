"""C1's host side (auto-is2mz): the host service's create, kill and vm
routes, reached as the remote API's api op from the member's dashboard, with
the launch grant checked on create and on every later request (P3), create
idempotent by operation id and grant (P9), and typed refusals (P7). The VM
layer is a fake of the skeleton's Lifecycle."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time

import pytest

from tools.dashboard import microvm_launch, remote_api
from tools.fleet.hostsvc import session_api
from tools.fleet.hostsvc.vmlife import HostError
from tools.network import session_grant
from tools.network.idkit import KeyPair, Subject, issue_cert

ORG = "genesis-" + "ab" * 28
HOST = "a3" * 32
HOME = "b0" * 32
SIZE = {"vcpu": 16, "mem_mib": 16384}
DISK = {"session_gib": 16, "session_disk_id": "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a01",
        "scratch_gib": 64}
SESSION = "auto-1106-230000"
BUNDLE = b"launch-bundle-tar"


class FakeLife:
    """The skeleton's Lifecycle as the routes use it."""

    def __init__(self):
        self.vms: dict[str, dict] = {}
        self.starts: list[dict] = []
        self.fail: HostError | None = None

    def start(self, **kw):
        self.starts.append(kw)
        if self.fail is not None:
            raise self.fail
        if kw["session"] in self.vms:
            return {**self.vms[kw["session"]], "already_running": True}
        rec = {"session": kw["session"], "vmid": f"fcs-{len(self.vms)}", "golden": kw["golden"]}
        self.vms[kw["session"]] = rec
        return rec

    def stop(self, session):
        if session not in self.vms:
            raise HostError("no-such-session", session)
        self.vms.pop(session)
        return {"session": session, "stopped": True, "kept": f"disk/{DISK['session_disk_id']}"}

    def status(self):
        return [{**v, "running": True} for v in self.vms.values()]


@pytest.fixture
def keys():
    persona, serving = KeyPair.generate(), KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(persona, serving.public_hex, scope=("fleet:sync",), org=ORG,
                      subject=Subject("persona", persona.public_hex),
                      not_before=now - 60, not_after=now + 7 * 86_400)
    return serving, cert


@pytest.fixture
def svc(tmp_path):
    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST, state_dir=str(tmp_path))
    return service, life, session_api.make_app(service)


def _grant(keys, **kw):
    serving, cert = keys
    fields = {"session": SESSION, "host_machine_pub": HOST, "workspace": "autonomy-developer",
              "image": "autonomy/autonomy-developer", "size": SIZE, "disk": DISK, **kw}
    return session_grant.build(serving, cert, **fields)


def _launch(grant, op="0f" * 16, bundle=BUNDLE, **kw):
    return {"session": grant["session"], "project": "autonomy-developer", "harness": "claude",
            "operation_id": op, "size": SIZE, "grant": grant,
            "bundle_sha256": hashlib.sha256(bundle).hexdigest(), **kw}


def _call(app, method, path, *, caller=HOME, launch=None, bundle=BUNDLE):
    """The request as the member's dashboard sends it (launch_on_host's own
    multipart body), dispatched as the api op from *caller*."""
    headers, body = {}, None
    if launch is not None:
        content_type, pieces = microvm_launch.multipart(launch, bundle)
        headers = {"content-type": content_type}
        body = pieces()
    payload = {"method": method, "path": path, "query": "", "headers": headers}

    async def run():
        reply = await remote_api.dispatch(app, payload, remote_api.RemoteCaller(
            remote_api.FLEET, machine_pub=caller), body)
        if isinstance(reply, dict):
            return reply
        messages = [m async for m in reply]
        record = json.loads(messages[0])
        return record["result"]["status"], json.loads(b"".join(messages[1:]))

    return asyncio.run(run())


def _create(app, launch, **kw):
    return _call(app, "POST", "/api/session/create", launch=launch, **kw)


def test_a_valid_grant_starts_the_vm_and_its_state_is_reported(keys, svc):
    service, life, app = svc
    status, body = _create(app, _launch(_grant(keys)))
    assert (status, body["session"], body["vm_state"]) == (202, SESSION, "BOOTING")
    (start,) = life.starts
    assert start == {"session": SESSION, "golden": "autonomy-developer", "vcpu": 16,
                     "mem_mib": 16384, "session_gib": 16,
                     "session_disk_id": DISK["session_disk_id"], "scratch_gib": 64}
    # The bundle is kept for the guest, byte for byte.
    with open(service.session(SESSION)["bundle"], "rb") as f:
        assert f.read() == BUNDLE
    assert _call(app, "GET", f"/api/session/{SESSION}/vm") == (
        200, {"vm_state": "BOOTING", "reason": None, "boot_id": None, "setup": None})


def test_a_repeated_operation_returns_the_same_vm(keys, svc):
    _service, life, app = svc
    launch = _launch(_grant(keys))
    first = _create(app, launch)
    assert _create(app, launch) == first
    assert len(life.starts) == 1   # answered from the operation record
    # Another operation id under the same grant: the VM that grant started.
    status, body = _create(app, {**launch, "operation_id": "1f" * 16})
    assert (status, body["vmid"], body["already_running"]) == (202, first[1]["vmid"], True)
    assert len(life.vms) == 1


@pytest.mark.parametrize("change,code", [
    (lambda g: g.update(session="auto-victim"), session_grant.GRANT_INVALID),   # forged
    (lambda g: g.update(sig="00" * 64), session_grant.GRANT_INVALID),
])
def test_a_forged_grant_is_refused(keys, svc, change, code):
    _service, life, app = svc
    grant = _grant(keys)
    change(grant)
    status, body = _create(app, _launch(grant))
    assert (status, body["refusal"]) == (403, code)
    assert life.starts == []


def test_a_grant_for_another_host_is_refused(keys, svc):
    _service, life, app = svc
    status, body = _create(app, _launch(_grant(keys, host_machine_pub="a4" * 32)))
    assert (status, body["refusal"]) == (403, session_grant.GRANT_INVALID)
    assert life.starts == []


def test_an_expired_grant_is_refused(keys, svc, monkeypatch):
    service, life, app = svc
    grant = _grant(keys)
    monkeypatch.setattr(service, "clock", lambda: grant["not_after"] + 1)
    status, body = _create(app, _launch(grant))
    assert (status, body["refusal"]) == (403, session_grant.GRANT_EXPIRED)
    assert life.starts == []


def test_a_bundle_that_is_not_the_one_named_is_refused(keys, svc):
    _service, life, app = svc
    status, body = _create(app, _launch(_grant(keys)), bundle=b"other")
    assert (status, body["refusal"]) == (400, session_api.BUNDLE_MISMATCH)
    assert life.starts == []


def test_a_start_refusal_is_typed_and_leaves_no_session(keys, svc):
    service, life, app = svc
    life.fail = HostError("image-unavailable", "data/fc/golden/autonomy-developer@base")
    status, body = _create(app, _launch(_grant(keys)))
    assert (status, body["refusal"]) == (409, "image-unavailable")
    assert service.session(SESSION) is None
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[1]["refusal"] == session_api.NO_SUCH_SESSION


def test_kill_stops_the_vm_keeping_the_session_disk(keys, svc):
    service, life, app = svc
    _create(app, _launch(_grant(keys)))
    status, body = _call(app, "POST", f"/api/terminal/{SESSION}/kill")
    assert (status, body["vm_state"], body["kept"]) == (200, "STOPPED", f"disk/{DISK['session_disk_id']}")
    assert life.vms == {} and service.session(SESSION) is None
    # Every later request to the session finds no grant (P3).
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 404


def test_every_later_request_is_checked_against_the_sessions_grant(keys, svc):
    service, _life, app = svc
    _create(app, _launch(_grant(keys)))
    # Another machine of the fleet is not the dashboard that created it.
    status, body = _call(app, "GET", f"/api/session/{SESSION}/vm", caller="c0" * 32)
    assert (status, body["refusal"]) == (403, session_api.NOT_OWNER)
    status, body = _call(app, "POST", f"/api/terminal/{SESSION}/kill", caller="c0" * 32)
    assert (status, body["refusal"]) == (403, session_api.NOT_OWNER)
    # A stored grant that no longer verifies refuses every request.
    record = service.session(SESSION)
    record["grant"]["workspace"] = "tampered"
    service._write_json(service._path("session", f"{SESSION}.json"), record)
    status, body = _call(app, "GET", f"/api/session/{SESSION}/vm")
    assert (status, body["refusal"]) == (403, session_grant.GRANT_INVALID)


def test_a_session_with_no_grant_here_is_refused(svc):
    _service, _life, app = svc
    assert _call(app, "GET", "/api/session/auto-nope/vm")[1]["refusal"] == session_api.NO_SUCH_SESSION


def test_an_expired_grant_still_serves_a_running_session(keys, svc, monkeypatch):
    service, _life, app = svc
    grant = _grant(keys)
    _create(app, _launch(grant))
    monkeypatch.setattr(session_grant.time, "time", lambda: grant["not_after"] + 3600)
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[0] == 200


def test_a_member_caller_cannot_reach_the_routes(keys, svc):
    _service, _life, app = svc
    payload = {"method": "GET", "path": f"/api/session/{SESSION}/vm", "query": "", "headers": {}}
    reply = asyncio.run(remote_api.dispatch(app, payload, remote_api.RemoteCaller(
        remote_api.ORG, machine_pub=HOME, persona="c1" * 32, org="autonomy")))
    assert reply["refusal"] == remote_api.SCOPE_REFUSED


def test_a_create_that_is_not_multipart_is_refused(svc):
    _service, _life, app = svc
    payload = {"method": "POST", "path": "/api/session/create", "query": "",
               "headers": {"content-type": "application/json"}}

    async def run():
        reply = await remote_api.dispatch(app, payload, remote_api.RemoteCaller(
            remote_api.FLEET, machine_pub=HOME), None)
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))

    status, body = asyncio.run(run())
    assert (status, body["refusal"]) == (400, session_api.BAD_REQUEST)


@pytest.mark.parametrize("image,golden", [
    ("autonomy/autonomy-developer", "autonomy-developer"),
    ("registry.example/org/dev:1.2", "dev"), ("dev@sha256:ab", "dev"), ("", None)])
def test_the_grant_image_maps_to_a_golden_disk(image, golden):
    assert session_api.golden_for_image(image) == golden
