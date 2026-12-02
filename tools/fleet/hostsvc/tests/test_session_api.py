"""C1's host side (auto-is2mz): the host service's create, kill and vm
routes, reached as the remote API's api op from the member's dashboard, with
the launch grant checked on create and on every later request (P3), create
idempotent by operation id and grant (P9), and typed refusals (P7). The VM
layer is a fake of the skeleton's Lifecycle."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import microvm_launch, remote_api
from tools.fleet.hostsvc import session_api
from tools.fleet.hostsvc import guest_link
from tools.fleet.hostsvc.vmlife import HostError
from tools.network import session_grant
from tools.network.idkit import KeyPair, Subject, issue_cert

ORG = "genesis-" + "ab" * 28
HOST = "a3" * 32
#: The member's dashboard: its organization persona and the serving key it
#: certifies, the key the org channel's hello proves (auto-yhsbs.6).
PERSONA_KEY = KeyPair.from_private_hex("11" * 32)
SERVING_KEY = KeyPair.from_private_hex("22" * 32)
PERSONA = PERSONA_KEY.public_hex
HOME = SERVING_KEY.public_hex


def _caller(pub=HOME, persona=PERSONA, org=ORG):
    """A member's dashboard as the org channel's hello proved it."""
    return remote_api.RemoteCaller(remote_api.ORG, machine_pub=pub, persona=persona, org=org)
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
        #: Sessions whose VM process has died (their unit not active).
        self.down: set[str] = set()
        self.stops: list[str] = []
        self.ended: set[str] = set()      # VMs whose Firecracker has exited
        self.incomplete_stops = 0         # stops that leave disks behind (stop-incomplete)
        self.log: list[str] = []

    def start(self, **kw):
        self.starts.append(kw)
        if self.fail is not None:
            raise self.fail
        if kw["session"] in self.vms:
            return {**self.vms[kw["session"]], "already_running": True}
        rec = {"session": kw["session"], "vmid": f"fcs-{len(self.vms)}", "golden": kw["golden"]}
        self.vms[kw["session"]] = rec
        return rec

    def running(self, session):
        return session in self.vms and session not in self.ended and session not in self.down

    def stop(self, session):
        self.stops.append(session)
        self.down.discard(session)
        self.log.append("stop")
        if self.incomplete_stops and session in self.vms:
            self.incomplete_stops -= 1
            raise HostError("stop-incomplete", "dataset data/fc/session/run/fcs-0")
        if session not in self.vms:
            raise HostError("no-such-session", session)
        self.vms.pop(session)
        return {"session": session, "stopped": True, "kept": f"disk/{DISK['session_disk_id']}"}

    def status(self):
        return [{**v, "running": v["session"] not in self.down} for v in self.vms.values()]

    def run(self, argv, check=True):
        """vmlife's host command runner: no dataset here (zfs answers 1),
        so a golden is named by its image alone."""
        import subprocess

        return subprocess.CompletedProcess(argv, 1, "", "dataset does not exist")

    def folder_image(self, org, folder_id):
        """vmlife's folder_image: no image of any folder held here."""
        return None

    def exit_detail(self, session):
        return "exit status 137 (signal); console: Kernel panic"


class FakeMeasures:
    """capacity.Measures with set figures: a roomy host unless changed."""

    def __init__(self, mem=64 * 1024, load=4.0, threads=32, pool_free=50.0):
        self.mem, self.load, self.threads_, self.pool_free = mem, load, threads, pool_free
        self.vm_mem: dict = {}

    def mem_available_mib(self):
        return self.mem

    def load_15m(self):
        return self.load

    def threads(self):
        return self.threads_

    def pool_free_pct(self):
        return self.pool_free

    def pool_bytes(self):
        size = 2000 * 1024 ** 3
        return size, int(size * self.pool_free / 100)

    def vm_memory_mib(self, vmid):
        value = self.vm_mem.get(vmid)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise OSError(f"no cgroup for {vmid}")
        return value


def capacity_for(tmp, measures=None):
    from tools.fleet.hostsvc import capacity

    return capacity.Capacity(measures or FakeMeasures(), state_dir=str(tmp / "capacity"))


@pytest.fixture
def keys():
    persona, serving = PERSONA_KEY, SERVING_KEY
    now = int(time.time())
    cert = issue_cert(persona, serving.public_hex, scope=("fleet:sync",), org=ORG,
                      subject=Subject("persona", persona.public_hex),
                      not_before=now - 60, not_after=now + 7 * 86_400)
    return serving, cert


@pytest.fixture
def svc(tmp_path):
    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST, state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path))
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


def _call(app, method, path, *, caller=HOME, launch=None, bundle=BUNDLE, json_body=None):
    """The request as the member's dashboard sends it (launch_on_host's own
    multipart body, or a JSON body), dispatched as the api op from *caller*."""
    headers, body = {}, None
    if launch is not None:
        content_type, pieces = microvm_launch.multipart(launch, bundle)
        headers = {"content-type": content_type}
        body = pieces()
    if json_body is not None:
        headers = {"content-type": "application/json"}

        async def one():
            yield json.dumps(json_body).encode()

        body = one()
    payload = {"method": method, "path": path, "query": "", "headers": headers}

    async def run():
        reply = await remote_api.dispatch(app, payload, _caller(caller), body)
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
                     "session_disk_id": DISK["session_disk_id"], "scratch_gib": 64,
                     "folders": None, "platform": None, "resume": False}
    # The bundle is kept for the guest, byte for byte.
    with open(service.session(SESSION)["bundle"], "rb") as f:
        assert f.read() == BUNDLE
    assert _call(app, "GET", f"/api/session/{SESSION}/vm") == (
        200, {"vm_state": "BOOTING", "reason": None, "boot_id": None, "guest_pub": None,
              "setup": None, "archive_ready": False, "responsive": True, "since": None,
              "folders": {}})


# The organization by its genesis id, the grant's (microvm_launch.folder_plan).
FOLDERS = [{"org": ORG, "folder_id": "f-docs", "path": "/shared/docs",
            "working_path": "/home/autonomy/shared/docs"}]


def test_vm_reports_the_version_each_folder_image_was_attached_with(keys, svc):
    """auto-rwlxn: GET /vm carries, per folder, the generation and manifest
    of the image its drive was attached with at start (vmlife's record); a
    placeholder drive (no image held) carries none."""
    _service, life, app = svc
    assert _create(app, {**_launch(_grant(keys)), "folders": FOLDERS})[0] == 202
    life.vms[SESSION]["folders"] = [
        {**FOLDERS[0], "drive_id": "folder0", "image": True, "dataset": "img",
         "generation": 4, "manifest_sha256": "ab" * 32},
        {"org": ORG, "folder_id": "f-empty", "drive_id": "folder1", "image": False,
         "dataset": "placeholder"}]
    status, body = _call(app, "GET", f"/api/session/{SESSION}/vm")
    assert status == 200
    assert body["folders"] == {"f-docs": {"generation": 4, "manifest_sha256": "ab" * 32}}


def test_the_create_carries_the_folder_mount_plan_to_the_vm(keys, svc):
    _service, life, app = svc
    status, _body = _create(app, {**_launch(_grant(keys)), "folders": FOLDERS})
    assert status == 202
    (start,) = life.starts
    assert start["folders"] == FOLDERS


def test_a_repeated_operation_returns_the_same_vm(keys, svc):
    _service, life, app = svc
    launch = _launch(_grant(keys))
    first = _create(app, launch)
    assert "repeated" not in first[1]
    # The dashboard's own create marks a repeat "repeated" (server.py).
    assert _create(app, launch) == (first[0], {**first[1], "repeated": True})
    assert len(life.starts) == 1   # answered from the operation record
    # Another operation id under the same grant: the VM that grant started.
    status, body = _create(app, {**launch, "operation_id": "1f" * 16})
    assert (status, body["vmid"], body["repeated"]) == (202, first[1]["vmid"], True)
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


def test_a_dashboard_clock_ahead_within_the_tolerated_skew_is_accepted_and_beyond_it_refused(
        keys, svc, monkeypatch, caplog):
    """auto-9dgsv (the demo, 2026-11-20 18:40Z: 'grant-expired: the grant is
    outside its validity window' from SJC-3 on Home's create, Home's
    not_before ahead of the host's clock). A grant whose not_before is up to
    clock.MAX_CLOCK_SKEW ahead of this host's time starts; beyond it, the
    refusal names the window and this host's time, and is logged."""
    from tools.network.clock import MAX_CLOCK_SKEW

    service, life, app = svc
    grant = _grant(keys)
    monkeypatch.setattr(service, "clock", lambda: grant["not_before"] - 10)
    status, _body = _create(app, _launch(grant))
    assert status == 202 and len(life.starts) == 1

    # A persona certificate from an earlier sign-on (backdated an hour), so the
    # chain is valid at the host's time and the grant's own window decides.
    persona, serving = PERSONA_KEY, SERVING_KEY
    now = int(time.time())
    older = issue_cert(persona, serving.public_hex, scope=("fleet:sync",), org=ORG,
                       subject=Subject("persona", persona.public_hex),
                       not_before=now - 3600, not_after=now + 7 * 86_400)
    late = _grant((serving, older))
    host_now = late["not_before"] - MAX_CLOCK_SKEW - 10
    monkeypatch.setattr(service, "clock", lambda: host_now)
    status, body = _create(app, _launch(late, op="5a" * 16))
    assert (status, body["refusal"]) == (403, session_grant.GRANT_EXPIRED)
    assert f"not_before {late['not_before']}" in body["error"]
    assert f"this host's time {host_now}" in body["error"]
    assert any("hostsvc create refused" in r.getMessage() for r in caplog.records)
    assert len(life.starts) == 1


def test_every_grant_refusal_is_logged_once_with_its_code_and_reason(keys, svc, monkeypatch,
                                                                    caplog):
    """auto-1r48d (lane 1's A4.6 witness preparation, 2026-11-20: a grant
    refused as invalid left only the 403 line on the host). Each refusal,
    at create and on a later request, is one WARNING naming its code and
    reason, never the grant's signature or certificate chain; an accepted
    grant logs no refusal."""
    service, _life, app = svc

    seen = []

    def refusals():
        seen.extend(r.getMessage() for r in caplog.records)
        found = [r for r in caplog.records if "refused" in r.getMessage()]
        caplog.clear()
        return found

    caplog.set_level("WARNING", logger=session_api.logger.name)
    secrets = []

    def refused(grant):
        secrets.append(grant["sig"])
        secrets.extend(cert.get("signature") or cert["sig"] for cert in grant["cert_chain"])
        return grant

    # Accepted: no refusal.
    good = refused(_grant(keys))
    assert _create(app, _launch(good))[0] == 202
    assert refusals() == []

    # grant-invalid: another host's grant.
    other = refused(_grant(keys, session="auto-other", host_machine_pub="a4" * 32))
    status, body = _create(app, _launch(other, op="1a" * 16))
    assert (status, body["refusal"]) == (403, session_grant.GRANT_INVALID)
    [record] = refusals()
    assert record.levelname == "WARNING"
    assert f"hostsvc create refused: {session_grant.GRANT_INVALID}: {body['error']}" \
        in record.getMessage()

    # grant-expired.
    late = refused(_grant(keys, session="auto-late"))
    monkeypatch.setattr(service, "clock", lambda: late["not_after"] + 1)
    status, body = _create(app, _launch(late, op="2a" * 16))
    assert (status, body["refusal"]) == (403, session_grant.GRANT_EXPIRED)
    [record] = refusals()
    assert record.levelname == "WARNING"
    assert f"hostsvc create refused: {session_grant.GRANT_EXPIRED}: {body['error']}" \
        in record.getMessage()

    # A later request whose stored grant no longer verifies; an accepted one logs none.
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[0] == 200
    assert refusals() == []
    stored = service.session(SESSION)
    stored["grant"]["workspace"] = "tampered"
    service._write_json(service._path("session", f"{SESSION}.json"), stored)
    status, body = _call(app, "GET", f"/api/session/{SESSION}/vm")
    assert (status, body["refusal"]) == (403, session_grant.GRANT_INVALID)
    [record] = refusals()
    assert record.levelname == "WARNING"
    assert f"hostsvc {SESSION} refused: {session_grant.GRANT_INVALID}: {body['error']}" \
        in record.getMessage()

    assert len(seen) == 3 and len(secrets) == 6
    assert not any(secret in message for secret in secrets for message in seen)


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
    assert _service.session(SESSION) is None      # its allocation went with it


def test_a_start_refusal_is_typed_and_leaves_no_session(keys, svc):
    service, life, app = svc
    life.fail = HostError("image-unavailable", "data/fc/golden/autonomy-developer@base")
    status, body = _create(app, _launch(_grant(keys)))
    assert (status, body["refusal"]) == (409, "image-unavailable")
    assert service.session(SESSION) is None
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[1]["refusal"] == session_api.NO_SUCH_SESSION


class FakeGuests:
    """GuestLinks as kill uses it: the guest answers shutdown (and its VM
    ends) unless told otherwise."""

    def __init__(self, life, answers=True, vm_ends=True, answer_after=None):
        self.life, self.answers, self.vm_ends = life, answers, vm_ends
        self.answer_after = answer_after      # (seconds, advance) the answer takes on the fake clock

    def request(self, session, op, body, timeout=10):
        self.life.log.append(f"{op} grace_s={body.get('grace_s')}")
        if self.answer_after:
            seconds, advance = self.answer_after
            advance(seconds)
        if not self.answers:
            raise guest_link.GuestRefused(guest_link.GUEST_TIMEOUT, f"{op} not answered")
        if self.vm_ends:
            self.life.ended.add(session)
        return {"synced": True}


@pytest.fixture
def timed(tmp_path):
    """A SessionService on a fake clock that sleeps advance."""
    life, now = FakeLife(), [1000.0]
    service = session_api.SessionService(
        life, host_machine_pub=HOST, state_dir=str(tmp_path), capacity=capacity_for(tmp_path),
        clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    life.vms[SESSION] = {"session": SESSION, "vmid": "fcs-0", "golden": "g"}
    return service, life, now


def test_kill_asks_the_guest_to_shut_down_before_the_teardown(timed):
    service, life, now = timed
    status, body = service.kill(SESSION, guests=FakeGuests(life))
    assert status == 200 and body["vm_state"] == "STOPPED"
    assert life.log == [f"shutdown grace_s={session_api.SHUTDOWN_GRACE_S}", "stop"]
    assert now[0] == 1000.0                       # the VM had ended: no wait


def test_kill_forces_the_stop_when_the_guest_does_not_answer(timed):
    service, life, now = timed
    status, _ = service.kill(SESSION, guests=FakeGuests(life, answers=False))
    assert status == 200 and life.log[-1] == "stop" and now[0] == 1000.0


def test_kill_forces_the_stop_when_the_vm_outlives_the_grace_period(timed):
    service, life, now = timed
    status, _ = service.kill(SESSION, guests=FakeGuests(life, vm_ends=False))
    assert status == 200 and life.log[-1] == "stop"
    assert now[0] - 1000.0 >= session_api.SHUTDOWN_GRACE_S


def test_one_deadline_covers_the_guest_answer_and_the_vm_exit(timed):
    service, life, now = timed
    slow = FakeGuests(life, vm_ends=False,
                      answer_after=(8.0, lambda sec: now.__setitem__(0, now[0] + sec)))
    status, _ = service.kill(SESSION, guests=slow)
    assert status == 200 and life.log[-1] == "stop"
    # The forced stop comes SHUTDOWN_GRACE_S after the request, not 8 s plus a fresh period.
    assert session_api.SHUTDOWN_GRACE_S <= now[0] - 1000.0 < session_api.SHUTDOWN_GRACE_S + 1


def test_an_incomplete_stop_is_not_stopped_and_the_next_kill_finishes_it(timed):
    service, life, _ = timed
    life.ended.add(SESSION)
    life.incomplete_stops = 1
    status, body = service.kill(SESSION)
    assert status == 500 and body["refusal"] == "stop-incomplete"
    status, body = service.kill(SESSION)
    assert status == 200 and body["vm_state"] == "STOPPED" and SESSION not in life.vms


def test_kill_of_a_vm_that_is_not_running_does_not_ask_the_guest(timed):
    service, life, _ = timed
    life.ended.add(SESSION)
    service.kill(SESSION, guests=FakeGuests(life))
    assert life.log == ["stop"]


def test_one_unreadable_session_record_affects_only_its_session(keys, svc, tmp_path):
    service, life, app = svc
    good, other = _grant(keys), _grant(keys, session="auto-1106-230001",
                                       disk={**DISK, "session_disk_id": "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a02"})
    assert _create(app, _launch(good))[0] == 202
    assert _create(app, _launch(other, op="1f" * 16))[0] == 202
    with open(tmp_path / "session" / "auto-1106-230001.json", "w") as f:
        f.write("{not json")
    # The host service still starts: its reopen serves the readable session only.
    class Guests:
        def __init__(self):
            self.watched = []

        def watch(self, name):
            self.watched.append(name)

    class Relay:
        def __init__(self):
            self.opened = []

        async def open(self, name):
            self.opened.append(name)

    app.state.service, app.state.guests, app.state.relay = service, Guests(), Relay()
    assert asyncio.run(session_api.reopen_sessions(app)) == [SESSION]
    status, body = _call(app, "POST", "/api/terminal/auto-1106-230001/kill")
    assert status == 500 and body["refusal"] == session_api.RECORD_UNREADABLE
    assert "auto-1106-230001.json" in body["error"]
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 200


def test_an_unreadable_operation_record_refuses_the_repeat(keys, svc, tmp_path):
    service, life, app = svc
    launch = _launch(_grant(keys))
    assert _create(app, launch)[0] == 202
    (op_file,) = (tmp_path / "ops").iterdir()
    op_file.write_text("{torn")
    status, body = _create(app, launch)                     # the same operation again
    assert status == 500 and body["refusal"] == session_api.RECORD_UNREADABLE
    assert op_file.name in body["error"]
    assert len(life.starts) == 1                            # never run a second time


def test_an_event_for_an_unreadable_record_is_logged_not_lost_silently(keys, svc, tmp_path, caplog):
    from tools.fleet.hostsvc import events as host_events
    service, _, app = svc
    assert _create(app, _launch(_grant(keys)))[0] == 202
    (tmp_path / "session" / f"{SESSION}.json").write_text("{torn")
    with caplog.at_level("ERROR"):
        host_events.EventHub(service).publish(SESSION, "vm.state", {"state": "ACTIVE"})
    assert any(f"{SESSION}.json" in r.getMessage() and "not sent" in r.getMessage() for r in caplog.records)


def test_a_create_over_an_unreadable_session_record_is_refused_naming_the_file(keys, svc, tmp_path):
    service, life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202
    (tmp_path / "session" / f"{SESSION}.json").write_text("{torn")
    status, body = _create(app, _launch(grant, op="1e" * 16))      # a new operation: begin reads the record
    assert status == 500 and body["refusal"] == session_api.RECORD_UNREADABLE
    assert f"{SESSION}.json" in body["error"]
    assert len(life.starts) == 1


def test_supervision_skips_only_the_session_whose_record_is_unreadable(keys, svc, tmp_path):
    from tools.fleet.hostsvc import supervise
    service, life, app = svc
    other = "auto-1106-230001"                                     # sorted after SESSION
    assert _create(app, _launch(_grant(keys)))[0] == 202
    assert _create(app, _launch(_grant(keys, session=other, disk={**DISK, "session_disk_id":
                                "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a02"}), op="1f" * 16))[0] == 202
    (tmp_path / "session" / f"{SESSION}.json").write_text("{torn")
    life.down.add(other)                                           # the other VM's process died
    published = []

    class Hub:
        def vm_state(self, session, state, **kw):
            published.append((session, state))

    class Links:
        def peek(self, session):
            return None

        def forget(self, session):
            pass

        def silent_since(self, session):
            return None

    supervise.Supervisor(service, Links(), Hub()).tick()          # the torn record first
    assert published == [(other, "FAILED")]


def test_concurrent_record_writes_leave_a_parseable_file(svc):
    import threading
    service, _, _ = svc
    errors = []

    def writer(n):
        try:
            for i in range(40):
                service.save_session(SESSION, {"n": n, "i": i, "pad": "x" * 4096})
        except Exception as exc:      # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and "pad" in service.session(SESSION)


def test_kill_stops_the_vm_keeping_the_session_disk_and_the_record(keys, svc):
    service, life, app = svc
    _create(app, _launch(_grant(keys)))
    first = _call(app, "POST", f"/api/terminal/{SESSION}/kill")
    status, body = first
    # The dashboard's own kill's shape when it has stopped a session.
    assert (status, body["status"], body["id"]) == (200, "killed", SESSION)
    assert (body["vm_state"], body["kept"]) == ("STOPPED", f"disk/{DISK['session_disk_id']}")
    assert life.vms == {}
    # The record stays, STOPPED (the session disk is kept for resume), and a
    # repeated kill returns the same answer: kill is idempotent.
    assert service.session(SESSION)["stopped"] == body
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill") == first
    vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
    assert (vm["vm_state"], vm["reason"]) == ("STOPPED", "stopped")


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


def test_an_organization_caller_acts_only_in_its_grants_organization(keys, svc):
    """auto-yhsbs.3: the host's routes take the org caller (the member's
    dashboard over the organization's member channel); a session route admits
    it only in the organization the session's grant names."""
    _service, _life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202

    def as_org(org):
        payload = {"method": "GET", "path": f"/api/session/{SESSION}/vm", "query": "",
                   "headers": {}}

        async def run():
            reply = await remote_api.dispatch(app, payload, _caller(org=org))
            if isinstance(reply, dict):
                return reply
            messages = [m async for m in reply]
            return (json.loads(messages[0])["result"]["status"],
                    json.loads(b"".join(messages[1:])))

        return asyncio.run(run())

    status, body = as_org("genesis-" + "cd" * 28)
    assert (status, body["refusal"]) == (403, session_api.WRONG_ORG)
    status, body = as_org(grant["org"])
    assert status == 200 and body["vm_state"] == "BOOTING"


def test_a_create_that_is_not_multipart_is_refused(svc):
    _service, _life, app = svc
    payload = {"method": "POST", "path": "/api/session/create", "query": "",
               "headers": {"content-type": "application/json"}}

    async def run():
        reply = await remote_api.dispatch(app, payload, _caller(), None)
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))

    status, body = asyncio.run(run())
    assert (status, body["refusal"]) == (400, session_api.BAD_REQUEST)


@pytest.mark.parametrize("image,golden", [
    ("autonomy/autonomy-developer", "autonomy-developer"),
    ("registry.example/org/dev:1.2", "dev"), ("dev@sha256:ab", "dev"), ("", None)])
def test_the_grant_image_maps_to_a_golden_disk(image, golden):
    assert session_api.golden_for_image(image) == golden


def test_a_cached_answer_needs_the_grant_to_verify_first(keys, svc):
    """The operation record is keyed by (grant_id, operation id), and the
    grant is verified before any cached answer is returned."""
    _service, life, app = svc
    grant = _grant(keys)
    launch = _launch(grant)
    assert _create(app, launch)[0] == 202
    forged = json.loads(json.dumps(grant))
    forged["sig"] = "00" * 64
    status, body = _create(app, {**launch, "grant": forged})
    assert (status, body["refusal"]) == (403, session_grant.GRANT_INVALID)
    # The same operation id under another grant is a new operation.
    other = _grant(keys, session="auto-1106-230001",
                   disk={**DISK, "session_disk_id": "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a02"})
    status, body = _create(app, _launch(other))
    assert (status, body["session"]) == (202, "auto-1106-230001")
    assert len(life.starts) == 2


def test_create_takes_a_grant_only_from_the_dashboard_it_names(keys, svc):
    _service, life, app = svc
    status, body = _create(app, _launch(_grant(keys)), caller="c0" * 32)
    assert (status, body["refusal"]) == (403, session_api.NOT_OWNER)
    assert life.starts == []


def _feed_all(content_type, raw, step):
    body = session_api.CreateBody(content_type)
    got = bytearray()
    for at in range(0, len(raw), step):
        body.feed(raw[at:at + step])
        if body.launch is not None and body.sink is None:
            body.sink = got.extend
            body.feed(b"")
    return body, bytes(got)


@pytest.mark.parametrize("step", [1, 7, 4096, 10 ** 7])
def test_the_create_body_streams_the_bundle_in_any_chunking(step):
    # A tar whose bytes contain delimiter-like runs must come through whole.
    tar = (b"--autonomy-launch-x\r\n" * 50) + bytes(range(256)) * 40 + b"\r\n--"
    doc = {"operation_id": "0f" * 16, "grant": {"session": SESSION}}
    content_type, pieces = microvm_launch.multipart(doc, tar, boundary="autonomy-launch-x9")

    async def collect():
        return b"".join([p async for p in pieces()])

    raw = asyncio.run(collect())
    body, got = _feed_all(content_type, raw, step)
    assert body.finished and body.launch == doc and got == tar
    assert body.sha.hexdigest() == hashlib.sha256(tar).hexdigest()


def test_a_create_body_out_of_order_or_unfinished_is_refused():
    boundary = "b1"
    ct = f"multipart/form-data; boundary={boundary}"
    bundle_first = (b"--b1\r\nContent-Disposition: form-data; name=\"bundle\"\r\n\r\nx"
                    b"\r\n--b1--\r\n")
    with pytest.raises(ValueError):
        session_api.CreateBody(ct).feed(bundle_first)
    body = session_api.CreateBody(ct)
    body.feed(b'--b1\r\nContent-Disposition: form-data; name="launch"\r\n\r\n{}')
    assert not body.finished and body.launch is None
    with pytest.raises(ValueError):
        session_api.CreateBody("application/json")


# ---- review items of 2026-11-20 (auto-is2mz) --------------------------------

def _pieces_paused(launch, bundle=BUNDLE):
    """The create's multipart body in two halves: the launch part (and the
    bundle part's headers), then the bundle's bytes and the end."""
    content_type, pieces = microvm_launch.multipart(launch, bundle)

    async def collect():
        return b"".join([p async for p in pieces()])

    raw = asyncio.run(collect())
    # After the bundle part's headers: the launch part is then complete.
    cut = raw.index(b"\r\n\r\n", raw.index(b'name="bundle"')) + 4
    return content_type, raw[:cut], raw[cut:]


def test_the_session_is_allocated_from_the_grant_before_the_bundle_arrives(keys, svc):
    """I9 (§5.1, §10.1): a reconcile during the upload finds the session
    ALLOCATED, not no-such-session; an upload that never completes leaves
    nothing behind."""
    service, life, app = svc
    content_type, first, rest = _pieces_paused(_launch(_grant(keys)))
    payload = {"method": "POST", "path": "/api/session/create", "query": "",
               "headers": {"content-type": content_type}}
    caller = _caller()

    async def vm():
        reply = await remote_api.dispatch(app, {"method": "GET", "query": "", "headers": {},
                                                "path": f"/api/session/{SESSION}/vm"}, caller)
        messages = [m async for m in reply]
        return (json.loads(messages[0])["result"]["status"],
                json.loads(b"".join(messages[1:])))

    async def run(complete):
        seen = {}

        async def body():
            yield first
            for _ in range(200):
                if service.session(SESSION) is not None:
                    break
                await asyncio.sleep(0.01)
            seen["during"] = await vm()
            if complete:
                yield rest

        reply = await remote_api.dispatch(app, payload, caller, body())
        messages = [m async for m in reply]
        return seen, json.loads(messages[0])["result"]["status"]

    seen, status = asyncio.run(run(False))
    assert seen["during"] == (200, {"vm_state": "ALLOCATED", "reason": None, "boot_id": None,
                                    "guest_pub": None, "setup": None, "archive_ready": False,
                                    "responsive": True, "since": None, "folders": {},
                                    "received_bytes": 0})        # auto-d5d6g: what has arrived
    assert status == 400 and life.starts == []
    assert service.session(SESSION) is None
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[0] == 404
    seen, status = asyncio.run(run(True))
    assert seen["during"][1]["vm_state"] == "ALLOCATED" and status == 202
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[1]["vm_state"] == "BOOTING"


def test_admission_runs_on_a_create_after_a_kill(keys, tmp_path):
    """L8 (§10.2): a create under the same grant after a kill is a new VM,
    admitted by the capacity rule like any other."""
    measures = FakeMeasures()
    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                         state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path, measures))
    app = session_api.make_app(service)
    launch = _launch(_grant(keys))
    assert _create(app, launch)[0] == 202
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 200
    measures.mem = 1024                          # no room now
    status, body = _create(app, {**launch, "operation_id": "2f" * 16})
    assert (status, body["refusal"]) == (409, "host-at-capacity")
    # The capacity refusal carries the measured values once (contract H).
    assert "measured" not in (body.get("measured") or {})


def test_a_killed_sessions_record_does_not_hold_its_name_against_a_new_grant(keys, svc):
    """L8: the kept record is for resume (milestone 2); a new grant for the
    name creates a new session."""
    service, life, app = svc
    assert _create(app, _launch(_grant(keys)))[0] == 202
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 200
    again = _grant(keys)
    status, body = _create(app, _launch(again, op="3f" * 16))
    assert (status, body["session"]) == (202, SESSION)
    assert service.session(SESSION)["grant"]["grant_id"] == again["grant_id"]
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[1]["vm_state"] == "BOOTING"


def test_a_name_the_grant_accepts_is_one_the_host_can_kill(keys, svc):
    """The host's session-name rule is the grant's (session_grant.SESSION_RE):
    a name one accepts the other does not refuse."""
    service, life, app = svc
    name = "Auto_1106.230000-x"
    assert session_grant.SESSION_RE.match(name)
    grant = _grant(keys, session=name)
    assert _create(app, _launch(grant))[0] == 202
    status, body = _call(app, "POST", f"/api/terminal/{name}/kill")
    assert (status, body["status"]) == (200, "killed") and life.vms == {}


def test_a_repeated_create_opens_the_watch_the_first_handler_never_reached(keys, tmp_path):
    """L9 (P9): the first create's handler died after the VM started (its
    reply lost) and before it watched the guest; the retry, answered from
    the operation record, watches it."""
    class Guests:
        def __init__(self):
            self.watched = []

        def watch(self, name):
            self.watched.append(name)

    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                         state_dir=str(tmp_path), capacity=capacity_for(tmp_path))
    guests = Guests()
    app = session_api.make_app(service)
    app_watched = session_api.make_app(service, guests)
    launch = _launch(_grant(keys))
    assert _create(app, launch)[0] == 202            # no guests: nothing watched
    assert guests.watched == []
    status, body = _create(app_watched, launch)
    assert (status, body["repeated"]) == (202, True)
    assert guests.watched == [SESSION]


def test_a_running_session_outlives_its_persona_certificate(svc, monkeypatch):
    """S4 (§3.4): the certificate's dates stop a start, not a running VM:
    kill and /vm still answer after the certificate lapses."""
    service, life, app = svc
    persona, serving = PERSONA_KEY, SERVING_KEY   # the caller's own
    now = int(time.time())
    cert = issue_cert(persona, serving.public_hex, scope=("fleet:sync",), org=ORG,
                      subject=Subject("persona", persona.public_hex),
                      not_before=now - 60, not_after=now + 600)
    grant = _grant((serving, cert))
    assert _create(app, _launch(grant))[0] == 202
    later = now + 30 * 86_400
    monkeypatch.setattr(session_grant.time, "time", lambda: later)
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[0] == 200
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[1]["status"] == "killed"
    # A start under it is refused.
    monkeypatch.setattr(service, "clock", lambda: later)
    status, body = _create(app, _launch(_grant((serving, cert)), op="4f" * 16))
    assert status == 403 and body["refusal"] in (session_grant.GRANT_INVALID,
                                                 session_grant.GRANT_EXPIRED)


def test_status_names_the_calling_organizations_key(tmp_path):
    """Trace item 2 on 686718476: an organization's caller is answered with
    the host's serving key in that organization, never another's."""
    keys_by_org = {"aa" * 32: "a1" * 32, "bb" * 32: "b1" * 32}
    service = session_api.SessionService(
        FakeLife(), host_machine_pub=lambda: set(keys_by_org.values()),
        host_key_for=keys_by_org.get, state_dir=str(tmp_path), capacity=capacity_for(tmp_path))
    assert service.status(org="aa" * 32)["machine_pub"] == "a1" * 32
    assert service.status(org="bb" * 32)["machine_pub"] == "b1" * 32
    assert service.status(org="cc" * 32)["machine_pub"] is None



# ---- the organization's member, only (auto-yhsbs.5/.6) --------------------

def _chain(persona_hex, serving_hex):
    """A persona and the serving key it certifies, as a dashboard holds them."""
    persona, serving = KeyPair.from_private_hex(persona_hex), KeyPair.from_private_hex(serving_hex)
    now = int(time.time())
    cert = issue_cert(persona, serving.public_hex, scope=("fleet:sync",), org=ORG,
                      subject=Subject("persona", persona.public_hex),
                      not_before=now - 60, not_after=now + 86_400)
    return persona, (serving, cert)


def _service(tmp_path):
    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST, state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path))
    return life, session_api.make_app(service)


def test_no_host_route_accepts_a_fleet_caller(tmp_path):
    """The cutover: every route the host service serves takes the
    organization caller and no other kind -- no personal-fleet path, not
    even the operator's own machine (auto-yhsbs.5)."""
    from tools.fleet.hostsvc.guest_link import UnixDirConnector

    app = session_api.build(FakeLife(), host_machine_pub=HOST,
                            connector=UnixDirConnector({}), state_dir=str(tmp_path),
                            measures=FakeMeasures())
    rules = {route.path: remote_api.rule_of(getattr(route, "endpoint", None))
             for route in app.routes}
    declared = {path: rule.kinds for path, rule in rules.items() if rule is not None}
    # The session routes and the runtime routes, all of them declared.
    assert {"/api/session/create", "/api/session/{session}/vm", "/api/events",
            "/api/machine/status", "/api/machine/resources"} <= set(declared)
    assert {path: kinds for path, kinds in declared.items() if kinds != (remote_api.ORG,)} == {}
    assert [path for path, rule in rules.items() if rule is None
            and path.startswith("/api/")] == []

    # The same request: the organization's member is answered, a fleet
    # caller is refused by the kind check before any route runs.
    assert _call(app, "GET", "/api/machine/status")[0] == 200

    async def as_fleet():
        return await remote_api.dispatch(app, {
            "method": "GET", "path": "/api/machine/status", "query": "", "headers": {}},
            remote_api.RemoteCaller(remote_api.FLEET, machine_pub=HOME), None)

    assert asyncio.run(as_fleet())["refusal"] == remote_api.SCOPE_REFUSED


def test_a_grant_of_another_persona_than_the_callers_is_refused(keys, tmp_path):
    """The grant's persona is the caller's own, the one the org hello
    proved: a member's dashboard cannot start a session under another
    member's grant, nor act on one (auto-yhsbs.6)."""
    # Another member's persona certifying the very serving key the hello
    # proved, so the grant names this dashboard: only the persona check can
    # refuse.
    other, other_keys = _chain("33" * 32, "22" * 32)
    assert other_keys[0].public_hex == HOME
    life, app = _service(tmp_path)
    status, body = _create(app, _launch(_grant(other_keys)))
    assert (status, body["refusal"]) == (403, session_grant.GRANT_INVALID)
    assert "not the caller's" in body["error"] and life.starts == []
    # Our member's own session: the other persona, even from our dashboard's
    # key, is not its caller.
    assert _create(app, _launch(_grant(keys)))[0] == 202
    status, body = asyncio.run(_dispatch_as(app, "GET", f"/api/session/{SESSION}/vm",
                                            _caller(persona=other.public_hex)))
    assert (status, body["refusal"]) == (403, session_grant.GRANT_INVALID)
    assert "not the caller's" in body["error"]


def _dispatch_as(app, method, path, caller):
    async def run():
        reply = await remote_api.dispatch(app, {"method": method, "path": path, "query": "",
                                                "headers": {}}, caller, None)
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))

    return run()


def test_membership_is_not_checked_again_after_the_hello(keys, tmp_path):
    """Membership is decided at the caller's org hello and only there
    (operator ruling, 2026-11-23): the host takes the caller's own grant
    without consulting any member list, and a member removed after its hello
    keeps its running session's requests (R-NOSTOP)."""
    life, app = _service(tmp_path)
    assert _create(app, _launch(_grant(keys)))[0] == 202
    assert life.starts
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[0] == 200
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 200


# ── two requests of one operation, and a kill, while the bundle arrives (auto-q3p11) ──


def _gated(launch, gate, bundle=BUNDLE):
    """The create's body as the dashboard streams it, held after the launch
    part until *gate* opens: the bundle is still arriving."""
    content_type, pieces = microvm_launch.multipart(launch, bundle)

    async def body():
        first = True
        async for piece in pieces():
            yield piece
            if first:
                first = False
                await gate.wait()

    return content_type, body()


async def _send(app, content_type, body, path="/api/session/create", method="POST"):
    payload = {"method": method, "path": path, "query": "",
               "headers": {"content-type": content_type} if content_type else {}}
    reply = await remote_api.dispatch(app, payload, _caller(HOME), body)
    if isinstance(reply, dict):
        return reply
    messages = [m async for m in reply]
    return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))


async def _in_flight(service):
    """Until the first create was accepted (its session allocated) and is
    waiting for its bundle."""
    deadline = time.monotonic() + 5
    while (service.session(SESSION) or {}).get("phase") != "allocated":
        assert time.monotonic() < deadline, "the first create never began"
        await asyncio.sleep(0.01)


def test_a_second_upload_of_an_operation_in_flight_is_refused_and_the_first_is_kept_whole(
        keys, svc):
    """auto-q3p11 (relaunch #2, SJC-3): Home sent the same operation again
    while its bundle was still arriving; both requests wrote one
    <session>.<operation>.part and the guest got an interleaved bundle. Now
    each request writes its own file, and a second full create of an
    operation in flight is refused operation-in-flight, its body unread."""
    service, life, app = svc
    launch = _launch(_grant(keys))

    async def scenario():
        gate = asyncio.Event()
        first = asyncio.ensure_future(_send(app, *_gated(launch, gate)))
        await _in_flight(service)
        content_type, pieces = microvm_launch.multipart(launch, BUNDLE)
        second = await _send(app, content_type, pieces())
        gate.set()
        return await first, second

    (status, body), (second_status, second_body) = asyncio.run(scenario())
    assert (second_status, second_body["refusal"]) == (409, session_api.OPERATION_IN_FLIGHT)
    assert status == 202 and len(life.starts) == 1
    with open(service.session(SESSION)["bundle"], "rb") as f:
        assert f.read() == BUNDLE


def test_a_repeat_by_operation_waits_on_the_upload_in_flight_and_an_unknown_one_is_refused(
        keys, svc):
    """The bodiless repeat (auto-rmwim): for an operation in flight it is
    that upload's answer; for one this host never had, 409
    operation-unknown, with nothing allocated."""
    service, life, app = svc
    grant = _grant(keys)
    launch = _launch(grant)

    unknown = _create(app, {**_launch(grant, op="9e" * 16), "repeat": True}, bundle=None)
    assert (unknown[0], unknown[1]["refusal"]) == (409, session_api.OPERATION_UNKNOWN)
    assert service.session(SESSION) is None and life.starts == []

    async def scenario():
        gate = asyncio.Event()
        first = asyncio.ensure_future(_send(app, *_gated(launch, gate)))
        await _in_flight(service)
        content_type, pieces = microvm_launch.multipart({**launch, "repeat": True}, None)
        repeat = asyncio.ensure_future(_send(app, content_type, pieces()))
        gate.set()
        return await first, await repeat

    (status, body), (repeat_status, repeat_body) = asyncio.run(scenario())
    assert status == 202 and repeat_status == 202 and repeat_body["repeated"] is True
    assert repeat_body["session"] == body["session"] and len(life.starts) == 1


def test_a_kill_while_the_bundle_arrives_aborts_the_upload_and_no_vm_is_built(keys, svc):
    """auto-q3p11 (relaunch #2, SJC-4, 19:13:29Z): the kill did not stop the
    upload; 6 min later finish() built a VM for the killed session and
    overwrote its STOPPED record. Now the kill aborts the upload, finish
    refuses a stopped session, and the record stays stopped."""
    service, life, app = svc
    launch = _launch(_grant(keys))

    async def scenario():
        gate = asyncio.Event()
        first = asyncio.ensure_future(_send(app, *_gated(launch, gate)))
        await _in_flight(service)
        killed = await _send(app, None, None, path=f"/api/terminal/{SESSION}/kill")
        gate.set()
        return await first, killed

    (status, body), (kill_status, _kill) = asyncio.run(scenario())
    assert kill_status == 200
    assert (status, body["refusal"]) == (409, session_api.SESSION_STOPPED)
    assert life.starts == []
    assert service.session(SESSION)["stopped"]["vm_state"] == "STOPPED"


# ---- GET /api/machine/resources (auto-pxp8v) ----------------------------------

OTHER_ORG = "genesis-" + "cd" * 28


class ResLife(FakeLife):
    """VMs with disks, a fake cgroup tree and a fake zfs."""

    def __init__(self, tmp):
        super().__init__()
        self.cgroup_parent = str(tmp / "cg")
        self.used: dict[str, int] = {}
        self.zfs_calls: list[list] = []

    def add(self, session, vmid, usage_usec, running=True):
        self.vms[session] = {"session": session, "vmid": vmid,
                             "disks": {"root": f"data/fc/session/run/{vmid}/root",
                                       "session": f"data/fc/session/disk/{session}",
                                       "scratch": f"data/fc/session/run/{vmid}/scratch"}}
        if not running:
            self.down.add(session)
        cg = __import__("pathlib").Path(self.cgroup_parent) / vmid
        cg.mkdir(parents=True, exist_ok=True)
        (cg / "cpu.stat").write_text(f"usage_usec {usage_usec}\nuser_usec 1\nsystem_usec 2\n")

    def run(self, argv, check=True):
        import subprocess

        assert argv[:6] == ["zfs", "get", "-Hp", "-o", "name,value", "used"], argv
        self.zfs_calls.append(argv)
        out = "".join(f"{ds}\t{self.used[ds]}\n" for ds in argv[6:])
        return subprocess.CompletedProcess(argv, 0, out, "")


class HeartbeatGuests:
    def __init__(self, heartbeats):
        self.heartbeats = heartbeats

    def peek(self, name):
        if name not in self.heartbeats:
            return None
        return type("Control", (), {"events": {"heartbeat": self.heartbeats[name]}})()


@pytest.fixture
def res(tmp_path):
    life = ResLife(tmp_path)
    now = [1_000_000.0]
    service = session_api.SessionService(life, host_machine_pub=HOST, state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path), clock=lambda: now[0])
    for name, vmid, org, usec, running in (("auto-a", "fcs-0", ORG, 1_500_000, True),
                                           ("auto-b", "fcs-1", ORG, 7, True),
                                           ("auto-c", "fcs-2", OTHER_ORG, 9, True),
                                           ("auto-d", "fcs-3", ORG, 11, False)):
        life.add(name, vmid, usec, running)
        service.save_session(name, {"grant": {"org": org}, "created_at": now[0] - 60})
        for i, ds in enumerate(life.vms[name]["disks"].values()):
            life.used[ds] = (i + 1) * 1000 + int(vmid[-1])
    return service, life, now


def test_resources_reports_each_running_vm_of_the_callers_organization(res):
    service, life, now = res
    out = service.resources(ORG, {"auto-a": {"boot_id": "x", "mem_used_bytes": 123456789}}.get)
    assert out["sampled_at"] == now[0]
    assert set(out["vms"]) == {"auto-a", "auto-b"}          # not another org's, not a stopped VM
    a = out["vms"]["auto-a"]
    assert a == {"vmid": "fcs-0", "cpu_ns": 1_500_000 * 1000, "mem_bytes": 123456789,
                 "disk": {"components": {"run_dir": 2000, "nested_docker": 3000, "container_fs": 1000},
                          "total": 6000},
                 "disk_sampled_at": now[0]}
    assert out["vms"]["auto-b"]["mem_bytes"] is None        # no heartbeat yet
    assert set(service.resources(OTHER_ORG)["vms"]) == {"auto-c"}


def test_disk_is_read_on_the_fast_disk_clocks(res):
    service, life, now = res
    service.resources(ORG)
    assert len(life.zfs_calls) == 2                          # one zfs get per VM
    now[0] += 59
    first = service.resources(ORG)["vms"]["auto-a"]["disk_sampled_at"]
    assert len(life.zfs_calls) == 2 and first == now[0] - 59   # young: kept for 60 s
    now[0] += 1
    service.resources(ORG)
    assert len(life.zfs_calls) == 4
    # Older than 30 minutes: every 300 s.
    for name in ("auto-a", "auto-b"):
        service.save_session(name, {"grant": {"org": ORG}, "created_at": now[0] - 31 * 60})
    now[0] += 299
    service.resources(ORG)
    assert len(life.zfs_calls) == 4
    now[0] += 1
    service.resources(ORG)
    assert len(life.zfs_calls) == 6


def test_the_route_answers_the_callers_organization_with_the_guests_heartbeat(res):
    service, life, _now = res
    app = session_api.make_app(service, guests=HeartbeatGuests({"auto-a": {"mem_used_bytes": 42}}))
    status, body = _call(app, "GET", "/api/machine/resources")
    assert status == 200 and set(body["vms"]) == {"auto-a", "auto-b"}
    assert body["vms"]["auto-a"]["mem_bytes"] == 42 and body["vms"]["auto-b"]["mem_bytes"] is None

    async def as_other_org():
        reply = await remote_api.dispatch(app, {
            "method": "GET", "path": "/api/machine/resources", "query": "", "headers": {}},
            _caller(org=OTHER_ORG), None)
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))

    status, body = asyncio.run(as_other_org())
    assert status == 200 and set(body["vms"]) == {"auto-c"}


# ---- resume (auto-5khgz; graph://c3bb7668-cbf task 2; design §6.5) -------------

def _stopped(keys, svc):
    """A session created and killed: its STOPPED record and the first grant."""
    service, life, app = svc
    first = _grant(keys)
    assert _create(app, _launch(first))[0] == 202
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 200
    assert service.session(SESSION)["stopped"]
    return first


def test_a_resume_of_the_sessions_own_stopped_record_starts_it_on_its_kept_disk(keys, svc):
    service, life, app = svc
    first = _stopped(keys, svc)
    resume = _grant(keys, resume_of=first["grant_id"])
    status, body = _create(app, _launch(resume, op="1a" * 16))
    assert (status, body["session"]) == (202, SESSION)
    assert life.starts[-1]["resume"] is True
    assert life.starts[-1]["session_disk_id"] == DISK["session_disk_id"]
    record = service.session(SESSION)
    assert record["grant"]["grant_id"] == resume["grant_id"] and not record.get("stopped")
    assert "resumes" not in record                       # nothing of the old record kept
    assert life.starts[0]["resume"] is False             # a fresh create is no resume


@pytest.mark.parametrize("change", ["another_grant", "another_disk", "live"])
def test_a_resume_that_is_not_the_sessions_own_stopped_record_is_refused(keys, svc, change):
    service, life, app = svc
    first = _grant(keys)
    assert _create(app, _launch(first))[0] == 202
    if change != "live":
        assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 200
    kw = {"resume_of": first["grant_id"]}
    if change == "another_grant":
        kw["resume_of"] = "f" * 32
    if change == "another_disk":                         # §6.5: a disk belongs to its session
        kw["disk"] = {**DISK, "session_disk_id": "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0aff"}
    status, body = _create(app, _launch(_grant(keys, **kw), op="1b" * 16))
    assert (status, body["refusal"]) == (409, session_api.NOT_RESUMABLE)
    assert len(life.starts) == 1


def test_another_dashboards_resume_of_a_stopped_session_is_refused(keys, svc):
    """§6.5, a disk belongs to its session: a resume_of grant is checked
    against the prior record as every request to a session is (authorize),
    so another member's dashboard, with a grant of its own naming the same
    grant id and disk, cannot resume it."""
    service, life, app = svc
    first = _stopped(keys, svc)
    stopped = service.session(SESSION)
    other_persona, other_keys = _chain("44" * 32, "55" * 32)
    other = _grant(other_keys, resume_of=first["grant_id"])
    launch = _launch(other, op="1f" * 16)
    caller = _caller(pub=other_keys[0].public_hex, persona=other_persona.public_hex)

    async def go():
        content_type, pieces = microvm_launch.multipart(launch, BUNDLE)
        reply = await remote_api.dispatch(app, {"method": "POST", "path": "/api/session/create",
                                                "query": "", "headers": {"content-type": content_type}},
                                          caller, pieces())
        if isinstance(reply, dict):
            return reply
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))

    status, body = asyncio.run(go())
    assert status == 403 and body["refusal"] in (session_grant.GRANT_INVALID, session_api.NOT_OWNER)
    assert len(life.starts) == 1 and service.session(SESSION) == stopped


def test_a_resume_whose_disk_is_lost_is_refused_and_keeps_the_stopped_record(keys, svc):
    """§6.5: deleting a disk is the dashboard's act; a failed resume never
    takes the session's link to its kept disk away."""
    service, life, app = svc
    first = _stopped(keys, svc)
    stopped = service.session(SESSION)
    life.fail = HostError(session_api.SESSION_DISK_LOST, "not on this host")
    status, body = _create(app, _launch(_grant(keys, resume_of=first["grant_id"]), op="1c" * 16))
    assert (status, body["refusal"]) == (409, session_api.SESSION_DISK_LOST)
    assert service.session(SESSION) == stopped           # the STOPPED record is back
    life.fail = None                                     # asked again: it can resume
    assert _create(app, _launch(_grant(keys, resume_of=first["grant_id"]), op="1d" * 16))[0] == 202


def test_an_abandoned_resume_puts_the_stopped_record_back(keys, svc):
    service, life, app = svc
    first = _stopped(keys, svc)
    stopped = service.session(SESSION)
    launch = _launch(_grant(keys, resume_of=first["grant_id"]), op="1e" * 16)
    assert service.begin(launch, tsa_caller()) is None   # allocated, the bundle not yet in
    assert service.session(SESSION)["phase"] == "allocated"
    service.upload_done(launch)
    service.abandon(launch)                              # the upload never arrived whole
    assert service.session(SESSION) == stopped


def tsa_caller():
    return _caller()

# ---- grant revocation (auto-vpom7; graph://11b8d0f1-4b0 §10.2, §6.5) --------


def _second(keys, svc, session="auto-0101-000002"):
    """Another session of this dashboard, on its own disk."""
    disk = {**DISK, "session_disk_id": "d2" + DISK["session_disk_id"][2:]}
    grant = _grant(keys, session=session, disk=disk)
    assert _create(svc[2], _launch(grant, op="1e" * 16))[0] == 202
    return grant


def test_revoking_a_grant_stops_its_vm_keeps_its_disk_and_marks_it_revoked(keys, svc):
    service, life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202
    other = _second(keys, svc)
    status, body = _call(app, "POST", "/api/host/grants/revoke",
                         json_body={"grant_ids": [grant["grant_id"]], "reason": "member left"})
    assert (status, body) == (200, {})
    assert life.stops == [SESSION]                              # the other keeps running
    vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
    assert (vm["vm_state"], vm["reason"]) == ("STOPPED", session_api.GRANT_REVOKED)
    assert service.is_revoked(grant)
    assert not service.is_revoked(other)
    assert _call(app, "GET", f"/api/session/{other['session']}/vm")[1]["vm_state"] != "STOPPED"


def test_revoking_by_persona_stops_every_session_of_that_persona_this_dashboard_holds(keys, svc):
    service, life, app = svc
    assert _create(app, _launch(_grant(keys)))[0] == 202
    other = _second(keys, svc)
    status, body = _call(app, "POST", "/api/host/grants/revoke",
                         json_body={"persona_pub": other["persona_pub"], "reason": "removed"})
    assert (status, body) == (200, {})
    assert sorted(life.stops) == sorted([SESSION, other["session"]])


def test_a_dashboard_revokes_only_the_grants_it_issued(keys, svc):
    """§6.5: a dashboard revokes its own grants. Another dashboard naming
    this one's grant revokes nothing: nothing is stopped or kept revoked."""
    service, life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202
    status, body = _call(app, "POST", "/api/host/grants/revoke", caller="c0" * 32,
                         json_body={"grant_ids": [grant["grant_id"]], "reason": "x"})
    assert (status, body) == (200, {})
    assert life.stops == [] and not service.is_revoked(grant)


def test_a_revoke_body_is_a_json_object(keys, svc):
    _service, _life, app = svc
    for bad in (["not", "an", "object"], "nor-this"):
        status, body = _call(app, "POST", "/api/host/grants/revoke", json_body=bad)
        assert (status, body["refusal"]) == (400, session_api.REVOKE_MALFORMED), bad


def test_a_revoked_grant_never_starts_a_vm_again_even_after_a_restart(keys, svc, tmp_path):
    """The revoked grants are this host's own state, kept across a restart of
    the service (graph://11b8d0f1-4b0 §10.2, plan E7: Class 0, never synced):
    a create naming one of them is refused 403 grant-revoked."""
    service, life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202
    assert _call(app, "POST", "/api/host/grants/revoke",
                 json_body={"grant_ids": [grant["grant_id"]], "reason": "x"})[0] == 200
    restarted = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                           state_dir=service.state_dir,
                                           capacity=capacity_for(tmp_path / "again"))
    app2 = session_api.make_app(restarted)
    status, body = _create(app2, _launch(grant, op="2d" * 16))
    assert (status, body["refusal"]) == (403, session_api.GRANT_REVOKED)


def test_a_revoked_session_whose_stop_failed_is_stopped_when_the_service_restarts(keys, svc, tmp_path):
    """The proven gap (security review): revoke records the revocation, then
    stops; a stop that fails (or a service that dies first) left the VM
    running, and a restarted service reopened its relay and guest watch.
    Now every session under a revoked grant is stopped, through kill, when
    the service starts, before anything is reopened."""
    service, life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202
    real_stop = life.stop

    def refused(session):
        raise HostError("stop-failed", "the jail would not go")

    life.stop = refused
    assert _call(app, "POST", "/api/host/grants/revoke",
                 json_body={"grant_ids": [grant["grant_id"]], "reason": "x"})[0] == 200
    assert service.is_revoked(grant) and not service.session(SESSION).get("stopped")
    life.stop = real_stop
    restarted = session_api.SessionService(life, host_machine_pub=HOST,
                                           state_dir=service.state_dir,
                                           capacity=capacity_for(tmp_path / "again"))
    opened = []

    class Relay:
        async def open(self, name):
            opened.append(name)

        def close_soon(self, name):
            pass

    class Guests:
        def watch(self, name):
            opened.append(name)

        def forget(self, name):
            pass

        def request(self, name, op, body, timeout=None):
            raise OSError("no guest answers here")       # the forced stop follows

    app2 = SimpleNamespace(state=SimpleNamespace(service=restarted, guests=Guests(), relay=Relay()))
    assert asyncio.run(session_api.reopen_sessions(app2)) == []
    assert opened == [] and life.stops == [SESSION]
    vm = restarted.vm(SESSION)
    assert (vm["vm_state"], vm["reason"]) == ("STOPPED", session_api.GRANT_REVOKED)


def test_a_resume_of_a_revoked_grant_is_refused(keys, svc):
    """auto-vpom7 with auto-5khgz: a resume names the grant it resumes
    (resume_of), a use of that grant, so a revoked one is refused 403
    grant-revoked and nothing starts."""
    service, life, app = svc
    first = _grant(keys)
    assert _create(app, _launch(first))[0] == 202
    assert _call(app, "POST", "/api/host/grants/revoke",
                 json_body={"grant_ids": [first["grant_id"]], "reason": "x"}) == (200, {})
    assert service.session(SESSION)["stopped"]
    starts = len(life.starts)
    status, body = _create(app, _launch(_grant(keys, resume_of=first["grant_id"]), op="4d" * 16))
    assert (status, body["refusal"]) == (403, session_api.GRANT_REVOKED)
    assert len(life.starts) == starts


def test_another_dashboards_revocation_under_the_same_grant_id_never_revives_this_one(keys, svc):
    """Security re-review 1: grant ids are chosen by their dashboard, so a
    revocation is keyed by its issuer with the grant id. Another dashboard
    revoking its own grant that reuses this one's id adds its own entry; this
    dashboard's revocation stays in force."""
    service, _life, _app = svc
    mine = _grant(keys)
    other_persona, other_serving = KeyPair.generate(), KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(other_persona, other_serving.public_hex, scope=("fleet:sync",), org=ORG,
                      subject=Subject("persona", other_persona.public_hex),
                      not_before=now - 60, not_after=now + 3600)
    theirs = session_grant.build(other_serving, cert, session="auto-0101-000004",
                                 host_machine_pub=HOST, workspace="autonomy-developer",
                                 image="autonomy/autonomy-developer", size=SIZE, disk=DISK,
                                 grant_id=mine["grant_id"])
    service._revoke_grants([mine], "mine")
    service._revoke_grants([theirs], "theirs")
    assert service.is_revoked(mine) and service.is_revoked(theirs)


def test_a_store_write_cut_off_midway_leaves_the_revocations_readable(keys, svc, monkeypatch, tmp_path):
    """Security re-review 2: the store is written beside itself and renamed
    into place, so a write that fails midway leaves the previous store whole
    and a restarted service can still read it."""
    service, _life, _app = svc
    first = _grant(keys)
    service._revoke_grants([first], "x")

    def cut_off(obj, fh, **kw):
        fh.write('{"half')
        raise OSError("the disk filled")

    monkeypatch.setattr(session_api.json, "dump", cut_off)
    with pytest.raises(OSError):
        service._revoke_grants([_grant(keys, session="auto-0101-000005")], "y")
    monkeypatch.undo()
    restarted = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                           state_dir=service.state_dir,
                                           capacity=capacity_for(tmp_path / "again"))
    assert restarted.is_revoked(first)


def test_a_revoked_session_whose_stop_fails_again_is_not_reopened(keys, svc, tmp_path):
    """Security re-review 3: when the stop at restart fails too, the revoked
    session's relay and guest watch are still not reopened."""
    service, life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202

    def refused(session):
        raise HostError("stop-failed", "the jail would not go")

    life.stop = refused
    assert _call(app, "POST", "/api/host/grants/revoke",
                 json_body={"grant_ids": [grant["grant_id"]], "reason": "x"}) == (200, {})
    opened = []

    class Relay:
        async def open(self, name):
            opened.append(name)

        def close_soon(self, name):
            pass

    class Guests:
        def watch(self, name):
            opened.append(name)

        def forget(self, name):
            pass

        def request(self, name, op, body, timeout=None):
            raise OSError("no guest answers here")

    app2 = SimpleNamespace(state=SimpleNamespace(service=service, guests=Guests(), relay=Relay()))
    assert asyncio.run(session_api.reopen_sessions(app2)) == [] and opened == []


@pytest.mark.parametrize("grant_ids", [7, "a-string", ["ok", 3]])
def test_grant_ids_must_be_a_list_of_strings(keys, svc, grant_ids):
    """Security re-review 4: a number gave a 500 and a string was split into
    characters; the bead's acceptance is 400 revoke-malformed."""
    _service, life, app = svc
    status, body = _call(app, "POST", "/api/host/grants/revoke",
                         json_body={"grant_ids": grant_ids, "reason": "x"})
    assert (status, body["refusal"]) == (400, session_api.REVOKE_MALFORMED)
    assert life.stops == []


def test_revoking_an_unused_grant_id_refuses_a_later_create_with_it(keys, svc):
    """Coordinator ruling on auto-vpom7 (b): a named grant id with no session
    here yet is kept revoked under the caller's issuer key, so creating with
    it is refused 403 grant-revoked."""
    service, life, app = svc
    grant = _grant(keys)
    status, body = _call(app, "POST", "/api/host/grants/revoke",
                         json_body={"grant_ids": [grant["grant_id"]], "reason": "x"})
    assert (status, body) == (200, {})
    assert service.is_revoked(grant)
    status, body = _create(app, _launch(grant))
    assert (status, body["refusal"]) == (403, session_api.GRANT_REVOKED)
    assert life.starts == []


def test_another_dashboard_cannot_block_an_unused_grant(keys, svc):
    """Keyed by issuer: another caller naming this dashboard's unused grant id
    blocks nothing of this dashboard's."""
    service, _life, app = svc
    grant = _grant(keys)
    assert _call(app, "POST", "/api/host/grants/revoke", caller="c0" * 32,
                 json_body={"grant_ids": [grant["grant_id"]], "reason": "x"})[0] == 200
    assert not service.is_revoked(grant)
    assert _create(app, _launch(grant))[0] == 202


@pytest.mark.parametrize("body", [{"reason": "x"},
                                  {"grant_ids": ["g"], "persona_pub": PERSONA, "reason": "x"},
                                  {"persona_pub": 7, "reason": "x"},
                                  {"grant_ids": ["g"]},
                                  {"persona_pub": PERSONA, "reason": ["not", "a", "string"]}])
def test_a_revoke_is_contract_h_or_malformed(keys, svc, body):
    """Contract H (graph://11b8d0f1-4b0 §10.2): "{grant_ids} or {persona_pub},
    reason". Neither selector or both, a persona_pub that is not a string, or
    no string reason: 400 revoke-malformed, nothing revoked or stopped."""
    service, life, app = svc
    status, out = _call(app, "POST", "/api/host/grants/revoke", json_body=body)
    assert (status, out["refusal"]) == (400, session_api.REVOKE_MALFORMED)
    assert life.stops == [] and not service._revoked_grants()


def test_a_repeated_revoke_keeps_the_first_record(keys, svc):
    """A grant is revoked once: revoking it again leaves its first record, the
    first reason included."""
    service, _life, app = svc
    grant = _grant(keys)
    assert _create(app, _launch(grant))[0] == 202
    for reason in ("first", "second"):
        assert _call(app, "POST", "/api/host/grants/revoke",
                     json_body={"grant_ids": [grant["grant_id"]], "reason": reason}) == (200, {})
    (record,) = service._revoked_grants().values()
    assert record["reason"] == "first"


def test_status_names_the_organizations_folder_versions_the_host_holds(tmp_path, monkeypatch):
    """auto-ge2s4 (graph://5c028ad6-074 §6.7): an organization's caller
    learns which of its folders' current versions the host holds an image
    of, by version; the fleet caller gets no folders."""
    org = "aa" * 32
    life = FakeLife()
    images = {"f-mirror": {"dataset": "data/fc/folders/x", "generation": 4,
                           "manifest_sha256": "c" * 64}}
    life.folder_image = lambda o, folder_id: images.get(folder_id) if o == org else None
    monkeypatch.setattr(session_api, "_org_folders",
                        lambda o: {(o, "f-mirror"), (o, "f-no-image")})
    service = session_api.SessionService(life, host_machine_pub=HOST, host_key_for={org: HOST}.get,
                                         state_dir=str(tmp_path), capacity=capacity_for(tmp_path))
    assert service.status(org=org)["folders"] == {
        "f-mirror": {"generation": 4, "manifest_sha256": "c" * 64}}
    assert "folders" not in service.status()


def test_a_create_naming_another_organizations_folder_is_refused(keys, svc):
    """Security review (auto-xdfmq): every launch.folders entry must be of
    the grant's organization, or another organization's folder image would
    be attached and mounted in this session; refused before any VM, as the
    folder routes refuse another organization's folder."""
    service, life, app = svc
    folder = "0123456789abcdef0123456789abcdef"
    plan = {"folder_id": folder, "path": "/workspace/docs", "working_path": "/workspace/docs-work"}
    status, body = _create(app, _launch(_grant(keys), folders=[{**plan, "org": OTHER_ORG}]))
    assert (status, body["refusal"]) == (403, session_api.WRONG_ORG)
    assert life.starts == []
    status, _body = _create(app, _launch(_grant(keys), op="1b" * 16,
                                         folders=[{**plan, "org": ORG}]))
    assert status == 202 and life.starts[-1]["folders"] == [{**plan, "org": ORG}]


class DiskLife(FakeLife):
    """FakeLife whose stop keeps the session disk where vmlife keeps it, and
    whose zfs knows that disk until it is destroyed."""

    def __init__(self):
        super().__init__()
        self.disks = {}
        self.zfs = []

    def stop(self, session):
        out = super().stop(session)
        kept = f"data/fc/session/disk/{DISK['session_disk_id']}"
        self.disks[kept] = 5 * 1024 ** 3
        return {**out, "kept": kept}

    def run(self, argv, check=True):
        import subprocess

        if argv[:2] == ["zfs", "get"] and argv[-1] in self.disks:
            return subprocess.CompletedProcess(argv, 0, f"{self.disks[argv[-1]]}\n", "")
        if argv[:2] == ["zfs", "destroy"] and argv[-1] in self.disks:
            self.zfs.append(argv)
            self.disks.pop(argv[-1])
            return subprocess.CompletedProcess(argv, 0, "", "")
        return super().run(argv, check)


@pytest.fixture
def disks(tmp_path):
    life = DiskLife()
    service = session_api.SessionService(life, host_machine_pub=HOST, state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path))
    return service, life, session_api.make_app(service)


def test_a_member_discards_their_own_stopped_sessions_disk_and_record(keys, disks):
    """auto-gpenb: reclaim destroys a stopped session's kept disk; it can
    never resume after."""
    service, life, app = disks
    _create(app, _launch(_grant(keys)))
    status, body = _call(app, "POST", f"/api/session/{SESSION}/discard")
    assert status == 409 and body["refusal"] == session_api.SESSION_NOT_STOPPED   # still running
    _call(app, "POST", f"/api/terminal/{SESSION}/kill")
    kept = f"data/fc/session/disk/{DISK['session_disk_id']}"
    status, body = _call(app, "POST", f"/api/session/{SESSION}/discard")
    assert (status, body) == (200, {"discarded": SESSION, "disk": kept, "freed": 5 * 1024 ** 3})
    assert life.zfs == [["zfs", "destroy", "-r", kept]] and service.session(SESSION) is None


def test_another_members_discard_is_refused_and_the_disk_stays(keys, disks, caplog):
    service, life, app = disks
    _create(app, _launch(_grant(keys)))
    _call(app, "POST", f"/api/terminal/{SESSION}/kill")

    async def other():
        reply = await remote_api.dispatch(app, {
            "method": "POST", "path": f"/api/session/{SESSION}/discard", "query": "", "headers": {}},
            _caller(persona="c8" * 32), None)
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"]

    assert asyncio.run(other()) == 403
    assert life.zfs == [] and service.session(SESSION)["stopped"]["kept"] in life.disks
    assert [r for r in caplog.records if f"{SESSION} refused" in r.getMessage()]


def test_the_reclaim_preview_lists_the_callers_stopped_disks_and_shared_items_for_the_owner(
        keys, disks):
    """auto-gpenb: a member sees their own stopped sessions' disks with
    their worktree status at the stop; the shared items beyond safe are the
    host owner's to reclaim (who added the host to the organization)."""
    from tools.fleet.hostsvc import collect

    service, life, app = disks
    _create(app, _launch(_grant(keys)))
    _call(app, "POST", f"/api/terminal/{SESSION}/kill")
    ran = []

    class Collectors:
        def plan(self, tiers, org=None):
            return [{"rule": "unused_node_images", "tier": "standard", "kind": "node_images",
                     "target": "data/fc/golden/node-docker-c1", "bytes": 9, "why": "x",
                     "action": ("zfs-r", "data/fc/golden/node-docker-c1")}]

        def run(self, tiers, *, trigger, org=None):
            ran.append((tuple(tiers), trigger, org))
            runs.append({"trigger": trigger, "org": org, "at": 1.0,
                         "freed": {"unused_node_images": 9}})
            return runs[-1]

        def status(self):
            return {"runs": list(runs)}

    runs = []

    service.collectors = Collectors()
    service.host_owner = lambda org: PERSONA if org == ORG else None
    status, plan = _call(app, "GET", "/api/machine/reclaim")
    assert status == 200 and plan["owner"] is True and plan["tier"] == "standard"
    assert plan["shared"] == [{"rule": "unused_node_images", "tier": "standard",
                               "kind": "node_images", "target": "data/fc/golden/node-docker-c1",
                               "bytes": 9, "why": "x"}]
    [row] = plan["sessions"]
    assert (row["session"], row["bytes"]) == (SESSION, 5 * 1024 ** 3)
    status, body = _call(app, "POST", "/api/machine/reclaim", json_body={"tier": "standard"})
    assert (status, body) == (202, {"started": True, "tiers": list(collect.TIERS[:2])})
    deadline = time.time() + 5
    while _call(app, "GET", "/api/machine/reclaim")[1]["reclaim"]["running"]:
        assert time.time() < deadline
        time.sleep(0.05)
    assert ran == [(collect.TIERS[:2], "reclaim", ORG)]
    assert _call(app, "GET", "/api/machine/reclaim")[1]["reclaim"]["last"]["freed"] == {
        "unused_node_images": 9}
    service.host_owner = lambda org: "c8" * 32               # someone else added the host
    status, body = _call(app, "POST", "/api/machine/reclaim", json_body={"tier": "aggressive"})
    assert (status, body["refusal"]) == (403, session_api.NOT_HOST_OWNER) and len(ran) == 1
    assert _call(app, "GET", "/api/machine/reclaim")[1]["owner"] is False


def test_the_usage_report_carries_the_collector_runs_the_organization_may_see(tmp_path):
    """auto-c6byu: the host's own runs and the caller's organization's
    reclaims, as totals per rule; another organization's reclaim is not
    shown."""
    from types import SimpleNamespace

    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST, state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path))
    service._usage = SimpleNamespace(report=lambda org: {"sessions": []})
    runs = [{"at": 1.0, "trigger": "schedule", "tiers": ["safe"], "org": None,
             "freed": {"expired_builders": 9}, "items": [{"target": "x"}]},
            {"at": 2.0, "trigger": "reclaim", "tiers": ["safe", "standard"], "org": ORG,
             "freed": {"unused_node_images": 7}},
            {"at": 3.0, "trigger": "reclaim", "tiers": ["safe", "standard"], "org": "other",
             "freed": {"unused_workspace_images": 5}}]
    service.collectors = SimpleNamespace(status=lambda: {"runs": runs})
    assert service.usage(ORG)["collections"] == [
        {"at": 1.0, "finished_at": None, "trigger": "schedule", "tiers": ["safe"],
         "freed": {"expired_builders": 9}},
        {"at": 2.0, "finished_at": None, "trigger": "reclaim", "tiers": ["safe", "standard"],
         "freed": {"unused_node_images": 7}}]


def test_vm_reports_the_bundle_bytes_received_while_it_arrives(keys, svc):
    """auto-d5d6g: the uploading dashboard shows what the host has received,
    from /vm while the session is ALLOCATED."""
    service, life, app = svc
    launch = _launch(_grant(keys))
    assert service.begin(launch, _caller()) is None                 # accepted; the bundle may come
    path = service.bundle_upload(launch)
    with open(path, "wb") as f:
        f.write(b"x" * 12345)
    vm = service.vm(SESSION)
    assert (vm["vm_state"], vm["received_bytes"]) == ("ALLOCATED", 12345)
