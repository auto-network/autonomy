"""C2 and C3's host halves: the host service's runtime session routes,
answered by the REAL guest agent (lane 3's fc-guest-agent) over its
Unix-socket stand-in for vsock, reached as the remote API's api op from the
member's dashboard. Needs tmux."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

from tools.dashboard import microvm_launch, remote_api
from tools.fleet.hostsvc import guest_link, session_api
from tools.fleet.hostsvc.tests.test_session_api import (  # noqa: F401 - fixture
    BUNDLE, HOME, HOST, _caller, SESSION, FakeLife, FakeMeasures, _grant, _launch, capacity_for, keys,
)

REPO = Path(__file__).resolve().parents[4]
AGENT = REPO / "tools/fleet/firecracker/guest/fc-guest-agent"

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def guest(tmp_path):
    """The real guest agent, its vsock ports as Unix sockets in a directory."""
    vsock = tmp_path / "vsock"
    vsock.mkdir()
    dirs = {name: tmp_path / name for name in ("output", "transcripts", "secrets", "root")}
    for d in dirs.values():
        d.mkdir()
    relay_port = _free_port()
    env = {**os.environ,
           "FC_GUEST_VSOCK_DIR": str(vsock),
           "FC_TMUX_SOCKET": str(tmp_path / "tmux" / "tmux.sock"),
           "FC_OUTPUT_DIR": str(dirs["output"]), "FC_TRANSCRIPT_ROOT": str(dirs["transcripts"]),
           "FC_SECRETS_DIR": str(dirs["secrets"]),
           "FC_WRITABLE_ROOTS": ":".join(str(d) for d in dirs.values()),
           "FC_RELAY_BIND": "127.0.0.1", "FC_RELAY_PORT": str(relay_port),
           "FC_IDKIT_DIR": str(REPO / "tools/network/idkit"),
           "FC_HEARTBEAT_S": "0.3", "FC_BUNDLE_ROOT": str(dirs["root"])}
    proc = subprocess.Popen([sys.executable, str(AGENT)], env=env)
    deadline = time.time() + 10
    while not (vsock / "ready").exists():
        assert proc.poll() is None, "agent exited at start"
        assert time.time() < deadline, "agent did not become ready"
        time.sleep(0.02)
    yield {"vsock": str(vsock), "transcripts": dirs["transcripts"], "relay_port": relay_port,
           "secrets": dirs["secrets"], "proc": proc}
    os.kill(proc.pid, signal.SIGCONT)        # a test may have stopped it
    proc.terminate()
    proc.wait(5)
    subprocess.run(["tmux", "-S", str(tmp_path / "tmux" / "tmux.sock"), "kill-server"],
                   capture_output=True)


@pytest.fixture
def host(keys, guest, tmp_path):
    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}))
    app = session_api.make_app(service, links)
    status, body = _call(app, "POST", "/api/session/create", launch=_launch(_grant(keys)))
    assert status == 202, body
    yield app, links, guest
    for ctl in list(links.controls.values()):
        ctl.sock.close()


def _payload(method, path, query="", headers=None):
    return {"method": method, "path": path, "query": query, "headers": headers or {}}




def _call(app, method, path, *, json_body=None, launch=None, query="", caller=HOME):
    headers, body = {}, None
    if launch is not None:
        content_type, pieces = microvm_launch.multipart(launch, BUNDLE)
        headers, body = {"content-type": content_type}, pieces()
    elif json_body is not None:
        headers = {"content-type": "application/json"}
        raw = json.dumps(json_body).encode()

        async def one():
            yield raw
        body = one()

    async def run():
        reply = await remote_api.dispatch(app, _payload(method, path, query, headers),
                                          _caller(caller), body)
        if isinstance(reply, dict):
            return reply
        messages = [m async for m in reply]
        record = json.loads(messages[0])
        return record["result"]["status"], json.loads(b"".join(messages[1:]))

    return asyncio.run(run())


def _start_harness(links):
    links.request(SESSION, "harness.start", {"argv": ["sh"], "env": {"PS1": "$ "}})


def _screen(app):
    status, body = _call(app, "GET", f"/api/session/{SESSION}/screen")
    assert status == 200, body
    return body


def _wait_screen(app, pred, timeout=10):
    deadline = time.time() + timeout
    while True:
        text = _screen(app)["text"]
        if pred(text):
            return text
        assert time.time() < deadline, f"screen never matched:\n{text}"
        time.sleep(0.1)


def test_send_types_the_message_and_a_retried_client_id_is_not_typed_again(host):
    app, links, _guest = host
    _start_harness(links)
    send = {"tmux_session": SESSION, "message": "echo sent-$((40+2))", "client_id": "c-1"}
    status, body = _call(app, "POST", "/api/session/send", json_body=send)
    assert (status, body["ok"], body["client_id"]) == (200, True, "c-1")
    _wait_screen(app, lambda t: "sent-42" in t)
    status, body = _call(app, "POST", "/api/session/send", json_body=send)
    assert (status, body["status"]) == (200, "duplicate")
    time.sleep(1.2)
    assert _screen(app)["text"].count("sent-42") == 1
    # A send with no client_id gets its own send_id each call: both typed.
    for _ in range(2):
        _call(app, "POST", "/api/session/send",
              json_body={"tmux_session": SESSION, "message": "echo free-$((1+1))"})
    _wait_screen(app, lambda t: t.count("free-2") == 2)


def test_keys_screen_interrupt_and_background(host):
    app, links, _guest = host
    _start_harness(links)
    status, body = _call(app, "POST", f"/api/session/{SESSION}/keys",
                         json_body={"keys": ["echo key-$((3*3))", "Enter"]})
    assert (status, body["ok"]) == (200, True)
    _wait_screen(app, lambda t: "key-9" in t)
    screen = _screen(app)
    assert (screen["rows"], screen["cols"]) == (40, 120) and screen["captured_at"] > 0
    for route in ("interrupt", "background"):
        assert _call(app, "POST", f"/api/session/{SESSION}/{route}")[0] == 200
    assert _call(app, "POST", f"/api/session/{SESSION}/keys", json_body={"keys": []})[0] == 400


def test_the_terminal_streams_output_and_takes_numbered_input_once(host):
    app, links, _guest = host
    _start_harness(links)

    async def run():
        reply = await remote_api.dispatch(app, _payload(
            "GET", f"/api/terminal/{SESSION}/stream", "rows=30&cols=100"), _caller(), None)
        pieces = reply.__aiter__()
        record = json.loads(await anext(pieces))
        assert record["result"]["status"] == 200
        buffer, seen = b"", ""
        attached = None
        deadline = time.time() + 15

        async def post(body):
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, lambda: _call(
                app, "POST", f"/api/terminal/{SESSION}/input", json_body=body))

        typed = False
        while time.time() < deadline:
            buffer += await asyncio.wait_for(anext(pieces), 10)
            while b"\n\n" in buffer:
                event, buffer = buffer.split(b"\n\n", 1)
                lines = dict(line.split(": ", 1) for line in event.decode().splitlines()
                             if ": " in line)
                if lines.get("event") == "attached":
                    attached = json.loads(lines["data"])["id"]
                elif lines.get("event") == "data":
                    seen += base64.b64decode(lines["data"]).decode(errors="replace")
            if attached and not typed:
                typed = True
                # Batch 1 before batch 0: held, then both typed in order.
                assert (await post({"id": attached, "seq": 1, "data": "echo term-$((5+5))\r"}))[1][
                    "input"] == "held"
                assert (await post({"id": attached, "seq": 0, "data": "\x15"}))[1] == {
                    "ok": True, "input": "typed", "next_seq": 2}
                assert (await post({"id": attached, "seq": 1, "data": "x"}))[1]["input"] == "duplicate"
                assert (await post({"id": attached, "rows": 24, "cols": 80}))[0] == 200
            if "term-10" in seen:
                break
        await reply._stop()
        return attached, seen

    attached, seen = asyncio.run(run())
    assert attached and "term-10" in seen
    # The attachment ends with its stream.
    status, body = _call(app, "POST", f"/api/terminal/{SESSION}/input",
                         json_body={"id": attached, "data": "x"})
    assert (status, body["refusal"]) == (404, "no-such-attachment")


def test_the_transcript_follows_from_the_offsets_the_caller_names(host):
    app, _links, guest = host
    log = guest["transcripts"] / "proj" / "s.jsonl"
    log.parent.mkdir()
    log.write_bytes(b'{"a":1}\n')

    async def follow(start, until):
        query = urlencode({"from": json.dumps(start)})
        reply = await remote_api.dispatch(app, _payload(
            "GET", f"/api/session/{SESSION}/transcript", query), _caller(), None)
        pieces = reply.__aiter__()
        assert json.loads(await anext(pieces))["result"]["status"] == 200
        buffer, records = b"", []
        while not until(records):
            buffer += await asyncio.wait_for(anext(pieces), 10)
            while b"\n\n" in buffer:
                event, buffer = buffer.split(b"\n\n", 1)
                if event.startswith(b"data: "):
                    records.append(json.loads(event[6:]))
            if records and len(records) == 1 and log.stat().st_size == 8:
                with log.open("ab") as f:
                    f.write(b'{"b":2}\n')
        await reply._stop()
        return records

    got = asyncio.run(follow({}, lambda r: sum(len(base64.b64decode(x["data_b64"])) for x in r) >= 16))
    assert got[0] == {"file": "proj/s.jsonl", "offset": 0,
                      "data_b64": base64.b64encode(b'{"a":1}\n').decode()}
    assert b"".join(base64.b64decode(r["data_b64"]) for r in got) == b'{"a":1}\n{"b":2}\n'
    # Resuming from an offset sends only what lies past it.
    again = asyncio.run(follow({"proj/s.jsonl": 8}, lambda r: bool(r)))
    assert again[0]["offset"] == 8 and base64.b64decode(again[0]["data_b64"]) == b'{"b":2}\n'


def test_a_harness_that_is_not_running_is_a_typed_refusal(host):
    app, _links, _guest = host
    status, body = _call(app, "GET", f"/api/session/{SESSION}/screen")
    assert (status, body["refusal"]) == (409, "harness-not-running")


def test_an_unreachable_guest_is_a_typed_refusal(host):
    app, links, _guest = host
    links.connector.dirs[SESSION] = "/nonexistent"
    links.forget(SESSION)
    status, body = _call(app, "GET", f"/api/session/{SESSION}/screen")
    assert (status, body["refusal"]) == (503, guest_link.GUEST_UNREACHABLE)


def test_the_runtime_routes_check_the_sessions_grant_and_caller(host):
    app, _links, _guest = host
    for method, path, body in (
            ("GET", f"/api/session/{SESSION}/screen", None),
            ("POST", "/api/session/send", {"tmux_session": SESSION, "message": "x"}),
            ("POST", f"/api/session/{SESSION}/keys", {"keys": ["x"]}),
            ("GET", f"/api/session/{SESSION}/transcript", None),
            ("GET", f"/api/terminal/{SESSION}/stream", None)):
        status, reply = _call(app, method, path, json_body=body, caller="c0" * 32)
        assert (status, reply["refusal"]) == (403, session_api.NOT_OWNER), path
    status, reply = _call(app, "GET", "/api/session/auto-other/screen")
    assert (status, reply["refusal"]) == (404, session_api.NO_SUCH_SESSION)


def test_the_event_stream_and_vm_follow_the_vm_from_boot_to_stop(keys, guest, tmp_path):
    """GET /api/events (v8 §10.1) and /vm (§5.1) from the real guest's
    hello and harness events: BOOTING, GUEST_READY, RUNNING, harness.exited,
    STOPPED; another machine's stream sees none of it."""
    from tools.fleet.hostsvc import events as host_events

    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    hub = host_events.EventHub(service)
    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                                  on_event=hub.guest_event)
    app = session_api.make_app(service, links, hub)

    async def subscribe(pub):
        reply = await remote_api.dispatch(app, _payload("GET", "/api/events"), _caller(pub), None)
        pieces = reply.__aiter__()
        assert json.loads(await anext(pieces))["result"]["status"] == 200
        return reply, pieces

    async def next_event(pieces, state):
        while True:
            while b"\n\n" in state["buf"]:
                block, state["buf"] = state["buf"].split(b"\n\n", 1)
                lines = dict(line.split(": ", 1) for line in block.decode().splitlines()
                             if ": " in line and not line.startswith(":"))
                if "event" in lines:
                    return lines["event"], json.loads(lines["data"])
            state["buf"] += await asyncio.wait_for(anext(pieces), 10)

    async def run():
        loop = asyncio.get_running_loop()

        def blocking(fn):
            return loop.run_in_executor(None, fn)

        mine, mine_pieces = await subscribe(HOME)
        theirs, theirs_pieces = await subscribe("c0" * 32)
        st = {"buf": b""}
        status, body = await blocking(lambda: _call(app, "POST", "/api/session/create",
                                                    launch=_launch(_grant(keys))))
        assert status == 202
        seen = [await next_event(mine_pieces, st) for _ in range(3)]
        assert seen[0] == ("vm.state", {"s": SESSION, "state": "BOOTING", "reason": None,
                                        "boot_id": None})
        assert seen[1][0] == "guest.ready" and seen[1][1]["guest_pub"]
        boot_id = seen[1][1]["boot_id"]
        assert seen[2] == ("vm.state", {"s": SESSION, "state": "GUEST_READY", "reason": None,
                                        "boot_id": boot_id})
        vm = (await blocking(lambda: _call(app, "GET", f"/api/session/{SESSION}/vm")))[1]
        assert (vm["vm_state"], vm["boot_id"]) == ("GUEST_READY", boot_id)
        # Contract S: /vm carries the key Home seals to (I2).
        assert vm["guest_pub"] == seen[1][1]["guest_pub"]

        await blocking(lambda: links.request(SESSION, "harness.start",
                                             {"argv": ["sh", "-c", "sleep 1; exit 3"], "env": {}}))
        assert await next_event(mine_pieces, st) == ("harness.started", {"s": SESSION})
        assert (await next_event(mine_pieces, st))[1]["state"] == "RUNNING"
        vm = (await blocking(lambda: _call(app, "GET", f"/api/session/{SESSION}/vm")))[1]
        assert vm["vm_state"] == "RUNNING"
        assert await next_event(mine_pieces, st) == ("harness.exited", {"s": SESSION, "code": 3})
        vm = (await blocking(lambda: _call(app, "GET", f"/api/session/{SESSION}/vm")))[1]
        assert (vm["vm_state"], vm["reason"]) == ("GUEST_READY", "harness exited with 3")

        status, _ = await blocking(lambda: _call(app, "POST", f"/api/terminal/{SESSION}/kill"))
        assert status == 200
        assert await next_event(mine_pieces, st) == ("vm.state", {
            "s": SESSION, "state": "STOPPED", "reason": "stopped", "boot_id": None})
        # Another machine's stream received nothing but its own keepalive.
        with pytest.raises(asyncio.TimeoutError):
            await next_event(theirs_pieces, {"buf": b""})
        await mine._stop()
        await theirs._stop()

    asyncio.run(run())


def _bundle_tar(files: dict[str, bytes]) -> bytes:
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_the_host_drives_the_start_sequence_on_the_guests_hello(keys, guest, tmp_path):
    """v13 §10.3: on the hello the host puts the bundle, has it applied, runs
    launch.json's setup and starts its harness, with no request from Home;
    the guest's events report it; a reconnect to the same boot does not
    start it again."""
    output = Path(guest["transcripts"]).parent / "output"
    root = Path(guest["transcripts"]).parent / "root"
    launch_json = {"v": 1, "working_dir": str(output),
                   "setup": {"argv": ["sh", "-c", "echo setup-ran > \"$OUT/setup-mark\""],
                             "env": {"OUT": str(output)}},
                   "harness": {"argv": ["sh", "-c", 'echo "harness-$((6*7)) in $(pwd)"; exec sh'],
                               "env": {"GRAPH_API": "http://127.0.0.1:8080"}}}
    tar = _bundle_tar({".autonomy/launch.json": json.dumps(launch_json).encode(),
                       "home/agent/.claude/CLAUDE.md": b"# primer\n"})
    app = session_api.build(FakeLife(), host_machine_pub=HOST, measures=FakeMeasures(),
                            connector=guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                            state_dir=str(tmp_path / "state"),
                            guest_bundle=str(output / ".uploads" / "launch-bundle.tar"))
    service, links = app.state.service, app.state.guests
    launch = {**_launch(_grant(keys)), "bundle_sha256": hashlib.sha256(tar).hexdigest()}
    content_type, pieces = microvm_launch.multipart(launch, tar)

    async def create():
        reply = await remote_api.dispatch(app, _payload(
            "POST", "/api/session/create", headers={"content-type": content_type}),
            _caller(), pieces())
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"]

    assert asyncio.run(create()) == 202
    deadline = time.time() + 15
    while _call(app, "GET", f"/api/session/{SESSION}/vm")[1].get("vm_state") != "RUNNING":
        assert time.time() < deadline, "the harness never started"
        time.sleep(0.1)
    # The bundle landed where its paths say, and the setup ran.
    assert (root / "home/agent/.claude/CLAUDE.md").read_bytes() == b"# primer\n"
    while not (output / "setup-mark").exists():
        assert time.time() < deadline, "setup never ran"
        time.sleep(0.1)
    _wait_screen(app, lambda t: f"harness-42 in {output}" in t)
    ctl = links.peek(SESSION)
    assert ctl.events["setup.exited"]["code"] == 0
    boot_id = ctl.events["hello"]["boot_id"]
    assert service.session(SESSION)["started_boot_id"] == boot_id
    # The same boot again (a reconnect): nothing is started twice.
    seq_events = dict(ctl.order)
    from tools.fleet.hostsvc import start_sequence
    start_sequence.StartSequence(service, links).run(SESSION, boot_id)
    assert ctl.order.get("harness.started") == seq_events.get("harness.started")


def test_a_stored_bundle_that_is_not_the_one_named_is_never_handed_to_the_guest(
        keys, guest, tmp_path):
    """auto-q3p11 (relaunch #2, SJC-3): the guest refused the bundle,
    'bundle-hash-mismatch', after the host had copied an interleaved file to
    it. The host now checks the stored file against the create's sha256
    before files.put: the step fails, bundle-corrupt-on-host, and nothing is
    put to the guest."""
    from tools.fleet.hostsvc import start_sequence

    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    published = []

    class Hub:
        def vm_state(self, session, state, **kw):
            published.append((session, state, kw))

    put = []

    class Links:
        def stream(self, session, op, body):
            put.append(op)
            raise AssertionError("files.put must not be reached")

        def request(self, session, op, body, **kw):
            put.append(op)
            return {}

    tar = _bundle_tar({".autonomy/launch.json": json.dumps({"v": 1}).encode()})
    app = session_api.make_app(service, guest_link.GuestLinks(
        guest_link.UnixDirConnector({SESSION: guest["vsock"]})))
    launch = {**_launch(_grant(keys)), "bundle_sha256": hashlib.sha256(tar).hexdigest()}
    content_type, pieces = microvm_launch.multipart(launch, tar)

    async def create():
        reply = await remote_api.dispatch(app, _payload(
            "POST", "/api/session/create", headers={"content-type": content_type}),
            _caller(), pieces())
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"]

    assert asyncio.run(create()) == 202
    stored = service.session(SESSION)["bundle"]
    with open(stored, "r+b") as f:                 # differs from what was named, in the
        f.seek(len(tar) - 64)                      # tar's end padding: it still parses
        f.write(b"interleaved")
    start_sequence.StartSequence(service, Links(), Hub()).run(SESSION, "boot-1")
    assert put == []
    ((session, state, kw),) = published
    assert (session, state) == (SESSION, "FAILED") and kw["boot_id"] == "boot-1"
    vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
    assert start_sequence.BUNDLE_CORRUPT in vm["reason"]


def test_a_failed_start_step_is_reported_as_failed(keys, guest, tmp_path):
    from tools.fleet.hostsvc import events as host_events
    from tools.fleet.hostsvc import start_sequence

    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    published = []

    class Hub:
        def vm_state(self, session, state, **kw):
            published.append((session, state, kw))

    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}))
    app = session_api.make_app(service, links)
    assert _call(app, "POST", "/api/session/create", launch=_launch(_grant(keys)))[0] == 202
    # BUNDLE is not a tar: launch.json cannot be read, so nothing is started.
    start_sequence.StartSequence(service, links, Hub()).run(SESSION, "boot-1")
    ((session, state, kw),) = published
    assert (session, state) == (SESSION, "FAILED") and kw["boot_id"] == "boot-1"
    assert "started_boot_id" not in service.session(SESSION)
    # Persisted: /vm reports it to a dashboard that reconnects (§10.1).
    vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
    assert vm["vm_state"] == "FAILED" and vm["reason"].startswith("preparing: ")
    assert host_events  # imported for the real hub's contract above


def _built(keys, guest, tmp_path, launch_json, life=None):
    """The whole host service (session_api.build) over the real guest, and
    a create carrying *launch_json*; the app once the create is answered."""
    output = Path(guest["transcripts"]).parent / "output"
    tar = _bundle_tar({".autonomy/launch.json": json.dumps(launch_json).encode()})
    app = session_api.build(life or FakeLife(), host_machine_pub=HOST, measures=FakeMeasures(),
                            connector=guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                            state_dir=str(tmp_path / "state"),
                            guest_bundle=str(output / ".uploads" / "launch-bundle.tar"))
    launch = {**_launch(_grant(keys)), "bundle_sha256": hashlib.sha256(tar).hexdigest()}
    content_type, pieces = microvm_launch.multipart(launch, tar)

    async def create():
        reply = await remote_api.dispatch(app, _payload(
            "POST", "/api/session/create", headers={"content-type": content_type}),
            _caller(), pieces())
        return json.loads([m async for m in reply][0])["result"]["status"]

    assert asyncio.run(create()) == 202
    return app


def _wait_vm(app, pred, timeout=15):
    deadline = time.time() + timeout
    while True:
        vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
        if pred(vm):
            return vm
        assert time.time() < deadline, vm
        time.sleep(0.1)


def test_an_archive_boot_applies_its_bundle_and_starts_no_harness(keys, guest, tmp_path):
    """auto-gpenb: a stopped session booted only so a reclaim can export its
    commits and output: no setup, no harness, ready once its bundle is
    applied."""
    output = Path(guest["transcripts"]).parent / "output"
    absent = str(Path(guest["transcripts"]).parent / "root" / "never-cloned")
    app = _built(keys, guest, tmp_path, {
        "v": 1, "archive": True, "working_dir": str(output),
        "repos": [{"path": "repos/autonomy.bundle", "ref": "refs/heads/master",
                   "base_commit": "0" * 40, "mount": absent, "session_branch": None}],
        "setup": {"argv": ["sh", "-c", "echo setup-ran > setup-ran"], "env": {}},
        "harness": {"argv": ["sh", "-c", "echo harness-up; exec sh"], "env": {}}})
    vm = _wait_vm(app, lambda v: v["archive_ready"])
    # The clone its kept disk never held is recorded absent (auto-gpenb B).
    record = json.loads((tmp_path / "state" / "session" / f"{SESSION}.json").read_text())
    assert record["archive_absent"] == [absent]
    assert vm["vm_state"] == "GUEST_READY" and vm["setup"] is None
    time.sleep(0.5)
    assert not (output / "setup-ran").exists()
    assert _call(app, "GET", f"/api/session/{SESSION}/vm")[1]["vm_state"] == "GUEST_READY"

def test_the_harness_starts_with_setup_and_a_failed_setup_leaves_it_running(
        keys, guest, tmp_path):
    """I16 (§10.3, §5.2, R-BGSTART): setup.run and harness.start are sent
    together, the harness not waiting for setup; a setup that exits
    non-zero is reported (setup.exited, /vm setup) and the session stays
    up, as a container's does (§7)."""
    output = Path(guest["transcripts"]).parent / "output"
    app = _built(keys, guest, tmp_path, {
        "v": 1, "working_dir": str(output),
        "setup": {"argv": ["sh", "-c", "sleep 2; echo apt-get broke; exit 3"], "env": {}},
        "harness": {"argv": ["sh", "-c", "echo harness-up; exec sh"], "env": {}}})
    vm = _wait_vm(app, lambda v: v["vm_state"] == "RUNNING")
    assert vm["setup"] is None                    # running before setup has exited
    _wait_screen(app, lambda t: "harness-up" in t)
    vm = _wait_vm(app, lambda v: v["setup"] is not None)
    assert (vm["vm_state"], vm["setup"]["exit_code"]) == ("RUNNING", 3)
    assert "apt-get broke" in vm["setup"]["log_tail"]
    assert "failed" not in app.state.service.session(SESSION)


def test_the_host_stops_the_vm_when_its_harness_exits(keys, guest, tmp_path, monkeypatch):
    """L2 (§5.2): a container is removed when its harness exits; the host
    service stops the VM, and /vm and vm.state report it STOPPED. With no
    transcript stream open it waits DRAIN_NO_STREAM_S first (L5)."""
    from tools.fleet.hostsvc import supervise

    monkeypatch.setattr(supervise, "DRAIN_NO_STREAM_S", 1.0)
    life = FakeLife()
    app = _built(keys, guest, tmp_path, {
        "v": 1, "harness": {"argv": ["sh", "-c", "sleep 1; exit 4"], "env": {}}}, life=life)
    published = []
    hub = app.state.hub
    real = hub.vm_state
    hub.vm_state = lambda s, state, **kw: (published.append((state, kw.get("reason"))),
                                           real(s, state, **kw))
    vm = _wait_vm(app, lambda v: v["vm_state"] == "STOPPED")
    assert vm["reason"] == "harness exited with 4"
    assert life.stops == [SESSION] and life.vms == {}
    # Said right after it can be read, so on a busy machine a moment later.
    deadline = time.time() + 15
    while ("STOPPED", "harness exited with 4") not in published:
        assert time.time() < deadline, published
        time.sleep(0.05)
    assert app.state.service.session(SESSION)["stopped"]["status"] == "killed"


def test_the_stop_after_a_harness_exit_waits_for_the_transcript_to_drain(
        keys, guest, tmp_path):
    """L5 (auto-aqp3g ruling): the harness writes its last transcript bytes
    and exits; the VM stops only after the open transcript stream has
    carried them and gone quiet, so the follower's copy is whole."""
    from tools.fleet.hostsvc import supervise

    transcripts = Path(guest["transcripts"])
    (transcripts / "proj").mkdir()
    life = FakeLife()
    app = _built(keys, guest, tmp_path, {
        "v": 1, "harness": {"argv": ["sh", "-c", f"sleep 1; i=0; while [ $i -lt 20 ]; do "
                                     f"echo line-$i >> {transcripts}/proj/s.jsonl; "
                                     f"i=$((i+1)); sleep 0.05; done; exit 0"], "env": {}}},
        life=life)
    stopped_at = []
    real_stop = life.stop
    life.stop = lambda s: (stopped_at.append(time.monotonic()), real_stop(s))[1]
    last_record = []

    async def follow():
        reply = await remote_api.dispatch(app, _payload(
            "GET", f"/api/session/{SESSION}/transcript", urlencode({"from": "{}"})),
            _caller(), None)
        pieces = reply.__aiter__()
        assert json.loads(await anext(pieces))["result"]["status"] == 200
        got, buffer = b"", b""
        stopped_while_short = False
        while True:
            try:
                buffer += await asyncio.wait_for(anext(pieces), 15)
            except (StopAsyncIteration, asyncio.TimeoutError):
                break
            while b"\n\n" in buffer:
                event, buffer = buffer.split(b"\n\n", 1)
                if event.startswith(b"data: "):
                    got += base64.b64decode(json.loads(event[6:])["data_b64"])
                    last_record[:] = [time.monotonic()]
            if life.stops and got.count(b"\n") < 20:
                stopped_while_short = True
            if life.stops:
                break
        await reply._stop()
        return got, stopped_while_short

    got, stopped_while_short = asyncio.run(follow())
    assert not stopped_while_short
    assert got == b"".join(f"line-{i}\n".encode() for i in range(20))
    assert got == (transcripts / "proj" / "s.jsonl").read_bytes()
    deadline = time.time() + 10
    while not life.stops:
        assert time.time() < deadline
        time.sleep(0.1)
    # The stop came once the stream had been quiet DRAIN_QUIET_S, not at
    # the exit.
    assert stopped_at[0] - last_record[0] >= supervise.DRAIN_QUIET_S - 0.3


def test_a_restarted_host_service_recovers_the_sessions_state_from_the_guest(
        keys, guest, tmp_path):
    """L6 (§10.3, P10): after a host-service restart the guest replays its
    latest setup.exited and harness.started after the hello; /vm reports
    RUNNING with the setup's exit, and nothing is started again."""
    output = Path(guest["transcripts"]).parent / "output"
    life = FakeLife()
    app = _built(keys, guest, tmp_path, {
        "v": 1, "working_dir": str(output),
        "setup": {"argv": ["sh", "-c", "echo ran >> \"$OUT/setup-runs\""],
                  "env": {"OUT": str(output)}},
        "harness": {"argv": ["sh"], "env": {}}}, life=life)
    _wait_vm(app, lambda v: v["vm_state"] == "RUNNING" and v["setup"] is not None)
    started = app.state.service.session(SESSION)["started_boot_id"]
    app.state.guests.forget(SESSION)               # the old host service goes
    again = session_api.build(life, host_machine_pub=HOST, measures=FakeMeasures(),
                              connector=guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                              state_dir=str(tmp_path / "state"))
    assert asyncio.run(session_api.reopen_sessions(again)) == [SESSION]
    vm = _wait_vm(again, lambda v: v["vm_state"] == "RUNNING")
    assert (vm["boot_id"], vm["setup"]["exit_code"]) == (started, 0)
    time.sleep(0.5)
    assert (output / "setup-runs").read_text() == "ran\n"
    assert again.state.guests.peek(SESSION).events["harness.started"]
    assert "failed" not in again.state.service.session(SESSION)


def test_a_sequence_interrupted_after_setup_resumes_with_the_harness_only(
        keys, guest, tmp_path):
    """L6: a host service that stopped after sending setup.run (its marks
    say so) sends only harness.start when the same boot says hello."""
    from tools.fleet.hostsvc import start_sequence

    output = Path(guest["transcripts"]).parent / "output"
    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}))
    tar = _bundle_tar({".autonomy/launch.json": json.dumps({
        "v": 1, "setup": {"argv": ["sh", "-c", f"echo ran >> {output}/setup-runs"], "env": {}},
        "harness": {"argv": ["sh"], "env": {}}}).encode()})
    app = session_api.make_app(service, links)
    launch = {**_launch(_grant(keys)), "bundle_sha256": hashlib.sha256(tar).hexdigest()}
    content_type, pieces = microvm_launch.multipart(launch, tar)

    async def create():
        reply = await remote_api.dispatch(app, _payload(
            "POST", "/api/session/create", headers={"content-type": content_type}),
            _caller(), pieces())
        return json.loads([m async for m in reply][0])["result"]["status"]

    assert asyncio.run(create()) == 202
    boot_id = links.control(SESSION).events["hello"]["boot_id"]
    record = service.session(SESSION)
    service.save_session(SESSION, {**record, "applied_boot_id": boot_id,
                                   "setup_boot_id": boot_id})
    start_sequence.StartSequence(service, links,
                                 guest_bundle=str(output / ".uploads/b.tar")).run(SESSION, boot_id)
    assert service.session(SESSION)["started_boot_id"] == boot_id
    assert "harness.started" in links.peek(SESSION).events
    assert not (output / "setup-runs").exists()          # setup was not sent again
    assert not (output / ".uploads/b.tar").exists()      # nor the bundle


def test_a_silent_guest_delays_only_its_own_session(keys, guest, tmp_path, monkeypatch):
    """S1 (§6.4, P6): a guest that accepts its control connection and never
    says hello is given up on in bounded time, and holds nothing another
    session needs."""
    monkeypatch.setattr(guest_link, "HELLO_TIMEOUT_S", 2.0)
    silent = tmp_path / "silent"
    silent.mkdir()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(silent / "5000.sock"))
    server.listen(4)
    links = guest_link.GuestLinks(guest_link.UnixDirConnector(
        {SESSION: guest["vsock"], "auto-silent": str(silent)}))
    outcome = {}

    def wait_silent():
        t0 = time.monotonic()
        try:
            links.control("auto-silent")
        except guest_link.GuestRefused as exc:
            outcome["silent"] = (exc.code, time.monotonic() - t0)

    import threading
    waiting = threading.Thread(target=wait_silent, daemon=True)
    waiting.start()
    time.sleep(0.2)
    t0 = time.monotonic()
    assert links.control(SESSION).events["hello"]["boot_id"]
    assert time.monotonic() - t0 < 1.0               # not behind the silent one
    waiting.join(10)
    assert "silent" in outcome, "the wait for a silent guest's hello is unbounded"
    code, took = outcome["silent"]
    assert code == guest_link.GUEST_UNREACHABLE and 1.5 < took < 5
    server.close()


def test_missed_heartbeats_and_a_dead_vm_are_reported(keys, guest, tmp_path):
    """L7 (§10.3, §7): three missed heartbeats publish the guest
    unresponsive (vm.state with the reason, /vm too) and refuse its calls
    guest-unreachable; heartbeats again clear it. A VM process that dies is
    FAILED with vm-exited, its exit status and console tail."""
    from tools.fleet.hostsvc import supervise

    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                                  heartbeat_s=0.3)
    published, liveness = [], []

    class Hub:
        def vm_state(self, session, state, **kw):
            published.append((state, kw.get("reason")))
            if "responsive" in kw:
                liveness.append((state, kw["responsive"], kw["since"]))

    supervisor = supervise.Supervisor(service, links, Hub())
    app = session_api.make_app(service, links)
    assert _call(app, "POST", "/api/session/create", launch=_launch(_grant(keys)))[0] == 202
    links.control(SESSION)
    supervisor.tick()
    assert published == []
    os.kill(guest["proc"].pid, signal.SIGSTOP)
    time.sleep(1.4)
    supervisor.tick()
    ((state, reason),) = published
    assert state == "GUEST_READY" and reason.startswith("guest-unresponsive: no heartbeat since ")
    # auto-2uxol.7: the state stays, with responsive false since the last
    # heartbeat (epoch seconds); /vm carries the same.
    ((l_state, responsive, since),) = liveness
    assert (l_state, responsive) == ("GUEST_READY", False) and 0 < time.time() - since < 5
    vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
    assert (vm["reason"], vm["responsive"], vm["vm_state"]) == (reason, False, "GUEST_READY")
    assert abs(vm["since"] - since) < 0.5
    status, body = _call(app, "GET", f"/api/session/{SESSION}/screen")
    assert (status, body["refusal"]) == (503, guest_link.GUEST_UNREACHABLE)
    supervisor.tick()
    assert len(published) == 1                        # once, not every tick
    os.kill(guest["proc"].pid, signal.SIGCONT)
    deadline = time.time() + 5
    while links.silent_since(SESSION) is not None:
        assert time.time() < deadline
        time.sleep(0.05)
    supervisor.tick()
    assert published[-1] == ("GUEST_READY", None)
    assert liveness[-1] == ("GUEST_READY", True, None)
    vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
    assert (vm["responsive"], vm["since"]) == (True, None)
    life.down.add(SESSION)
    supervisor.tick()
    state, reason = published[-1]
    assert state == "FAILED" and reason.startswith("vm-exited: exit status 137")
    vm = _call(app, "GET", f"/api/session/{SESSION}/vm")[1]
    assert vm["vm_state"] == "FAILED" and "vm-exited: exit status 137" in vm["reason"]
    supervisor.tick()
    assert published[-1][0] == "FAILED" and len(published) == 3


def test_the_session_starts_in_a_working_checkout_of_its_repository(keys, guest, tmp_path):
    """E1 (auto-s99lk, §10.3): Home's repository bundle (microvm_launch_repo,
    as Home writes it) is cloned by the start sequence's bundle.apply onto
    the session's mount, and the harness starts there. The repository is
    read-only, detached at the base: a writable one is bound from the
    session disk, which needs root (auto-9wc9v; the guest agent's root tests
    and the SJC-3 cycles cover it)."""
    import io
    import subprocess
    import tarfile

    from tools.dashboard import microvm_launch_repo

    def git(cwd, *args):
        return subprocess.run(["git", "-c", f"safe.directory={cwd}", *args], cwd=cwd,
                              check=True, capture_output=True, text=True).stdout.strip()

    clone = tmp_path / "managed"
    clone.mkdir()
    git(clone, "init", "-q", "-b", "master")
    git(clone, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q",
        "--allow-empty", "-m", "base")
    root = Path(guest["transcripts"]).parent / "root"
    output = Path(guest["transcripts"]).parent / "output"
    mount = root / "workspace" / "repo"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        entry = microvm_launch_repo.bundle_repo(clone, tar, "repos/autonomy.bundle")
        entry.update(mount=str(mount), writable=False, session_branch=None)
        doc = json.dumps({"v": 1, "working_dir": str(mount), "repos": [entry], "harness": {
            "argv": ["sh", "-c", 'echo "on-$(git -c safe.directory=$PWD rev-parse '
                     '--abbrev-ref HEAD)"; exec sh'], "env": {}}}).encode()
        info = tarfile.TarInfo(".autonomy/launch.json")
        info.size = len(doc)
        tar.addfile(info, io.BytesIO(doc))
    data = buf.getvalue()
    app = session_api.build(FakeLife(), host_machine_pub=HOST, measures=FakeMeasures(),
                            connector=guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                            state_dir=str(tmp_path / "state"),
                            guest_bundle=str(output / ".uploads" / "launch-bundle.tar"))
    launch = {**_launch(_grant(keys)), "bundle_sha256": hashlib.sha256(data).hexdigest()}
    content_type, pieces = microvm_launch.multipart(launch, data)

    async def create():
        reply = await remote_api.dispatch(app, _payload(
            "POST", "/api/session/create", headers={"content-type": content_type}),
            _caller(), pieces())
        return json.loads([m async for m in reply][0])["result"]["status"]

    assert asyncio.run(create()) == 202
    _wait_vm(app, lambda v: v["vm_state"] == "RUNNING")
    _wait_screen(app, lambda t: "on-HEAD" in t)               # detached at the base
    assert git(mount, "rev-parse", "HEAD") == entry["base_commit"]


def test_a_read_only_attach_is_read_only_as_today(host):
    """An organization member's terminal is tmux attach -r (terminal_stream);
    the dashboard forwards that mode, and the attachment takes no input."""
    app, links, _guest = host
    _start_harness(links)

    async def run():
        reply = await remote_api.dispatch(app, _payload(
            "GET", f"/api/terminal/{SESSION}/stream", "rows=24&cols=80&read_only=1"),
            _caller(), None)
        pieces = reply.__aiter__()
        assert json.loads(await anext(pieces))["result"]["status"] == 200
        buffer = b""
        while b"event: attached" not in buffer:
            buffer += await asyncio.wait_for(anext(pieces), 10)
        block = buffer[buffer.index(b"event: attached"):].split(b"\n\n", 1)[0].decode()
        attached = json.loads(block.split("data: ", 1)[1])
        loop = asyncio.get_running_loop()
        typed = await loop.run_in_executor(None, lambda: _call(
            app, "POST", f"/api/terminal/{SESSION}/input",
            json_body={"id": attached["id"], "seq": 0, "data": "echo nope\r"}))
        resized = await loop.run_in_executor(None, lambda: _call(
            app, "POST", f"/api/terminal/{SESSION}/input",
            json_body={"id": attached["id"], "rows": 30, "cols": 90}))
        await reply._stop()
        return attached, typed, resized

    attached, typed, resized = asyncio.run(run())
    assert attached["read_only"] is True
    assert typed[0] == 403 and resized[0] == 200


# ---- POST /api/session/{s}/secrets (auto-2uxol.1; §10.1, §10.3, P4) ------------

def _guest_pub(links):
    return links.control(SESSION).events["hello"]["guest_pub"]


def _secrets(app, records, caller=HOME):
    return _call(app, "POST", f"/api/session/{SESSION}/secrets",
                 json_body={"records": records}, caller=caller)


@pytest.mark.skipif(os.geteuid() != 0, reason="the guest mounts its ramfs: needs root")
def test_a_sealed_record_lands_in_the_guests_ramfs_and_a_destroy_removes_it(host, caplog):
    """Home's own sealing (microvm_secrets.seal_records) through the host's
    route to the real guest agent: the file opens in /run/secrets with the
    uid and mode named; destroy removes it; no body reaches a log."""
    import logging

    from tools.dashboard import microvm_secrets

    caplog.set_level(logging.DEBUG)
    app, links, guest = host
    secret = b'{"claudeAiOauth": "token-xyzzy"}'
    records = microvm_secrets.seal_records(_guest_pub(links),
                                           {"claude-credentials.json": secret},
                                           uid=1234, mode=0o640)
    status, body = _secrets(app, records)
    assert (status, body) == (200, {"ok": True, "written": ["claude-credentials.json"]})
    path = guest["secrets"] / "claude-credentials.json"
    st = path.stat()
    assert path.read_bytes() == secret
    assert (st.st_uid, st.st_mode & 0o777) == (1234, 0o640)
    status, body = _secrets(app, [{"name": "claude-credentials.json", "destroy": True}])
    assert (status, body["written"]) == (200, ["claude-credentials.json"])
    assert not path.exists()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert records[0]["sealed_b64"] not in logged and "xyzzy" not in logged


def test_a_record_sealed_to_another_key_is_refused_guest_key_changed(host, caplog):
    import logging

    from tools.dashboard import microvm_secrets
    from tools.network.idkit import sealing

    caplog.set_level(logging.DEBUG)
    app, _links, guest = host
    _priv, other_pub = sealing.derive_encapsulation_keypair(os.urandom(32),
                                                           microvm_secrets.PURPOSE)
    records = microvm_secrets.seal_records(other_pub, {"k": b"x"}, uid=1000)
    status, body = _secrets(app, records)
    assert (status, body["refusal"]) == (409, microvm_secrets.GUEST_KEY_CHANGED)
    assert not (guest["secrets"] / "k").exists()
    assert records[0]["sealed_b64"] not in "\n".join(r.getMessage() for r in caplog.records)


def test_secrets_are_refused_to_a_caller_that_did_not_create_the_session(host):
    from tools.dashboard import microvm_secrets

    app, links, guest = host
    records = microvm_secrets.seal_records(_guest_pub(links), {"k": b"x"}, uid=1000)
    status, body = _secrets(app, records, caller="c0" * 32)
    assert (status, body["refusal"]) == (403, session_api.NOT_OWNER)
    assert not (guest["secrets"] / "k").exists()
    status, body = _call(app, "POST", "/api/session/auto-other/secrets",
                         json_body={"records": records})
    assert (status, body["refusal"]) == (404, session_api.NO_SUCH_SESSION)


def test_an_empty_records_list_is_a_no_op(host):
    app, _links, _guest = host
    assert _secrets(app, []) == (200, {"ok": True, "written": []})


@pytest.mark.parametrize("payload", [{}, {"records": [{"sealed_b64": "x"}]},
                                     {"records": "x"}])
def test_a_malformed_secrets_body_is_bad_request(host, payload):
    app, _links, _guest = host
    status, body = _call(app, "POST", f"/api/session/{SESSION}/secrets", json_body=payload)
    assert (status, body["refusal"]) == (400, "bad-request")


# ---- output and upload (auto-hcddq; §10.1, shapes agreed with Home) ----------

@pytest.fixture
def files_host(keys, guest, tmp_path):
    """The session app with the guest's output directory where the guest
    agent keeps it in this test."""
    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}))
    app = session_api.make_app(service, links, guest_output=str(tmp_path / "output"))
    assert _call(app, "POST", "/api/session/create", launch=_launch(_grant(keys)))[0] == 202
    yield app, tmp_path / "output"
    for ctl in list(links.controls.values()):
        ctl.sock.close()


def _raw(app, method, path, *, headers=None, body=None, caller=HOME, query=""):
    """(status, headers, bytes) of a route, as the dashboard's call reads it."""
    async def run():
        async def one():
            yield body

        reply = await remote_api.dispatch(app, _payload(method, path, query, headers or {}),
                                          _caller(caller), one() if body is not None else None)
        if isinstance(reply, dict):
            return None, reply, b""
        messages = [m async for m in reply]
        result = json.loads(messages[0])["result"]
        return result["status"], result.get("headers") or {}, b"".join(messages[1:])

    return asyncio.run(run())


def test_the_whole_output_comes_as_one_tar_for_its_owner_only(files_host):
    """auto-gpenb: a reclaim's archive reads a stopped session's output
    (booted only for it) as one tar; another dashboard reads nothing."""
    import io
    import tarfile

    app, output = files_host
    (output / "run").mkdir()
    (output / "run" / "RESULTS.md").write_text("# done\n")
    data = os.urandom(300_000)
    (output / "shot.png").write_bytes(data)
    from tools.fleet.hostsvc import runtime_api

    status, headers, body = _raw(app, "GET", f"/api/session/{SESSION}/output.tar")
    assert status == 200
    tail = body[-runtime_api.ARCHIVE_TRAILER_LEN:]
    body = body[:-runtime_api.ARCHIVE_TRAILER_LEN]
    assert runtime_api.parse_archive_trailer(tail) == (len(body), hashlib.sha256(body).hexdigest())
    with tarfile.open(fileobj=io.BytesIO(body)) as tar:
        assert tar.extractfile("run/RESULTS.md").read() == b"# done\n"
        assert tar.extractfile("shot.png").read() == data
    status, _h, body = _raw(app, "GET", f"/api/session/{SESSION}/output.tar", caller="c0" * 32)
    assert (status, json.loads(body)["refusal"]) == (403, session_api.NOT_OWNER)

@pytest.mark.parametrize("end", [
    None,                                                  # the guest's stream closed
    {"error": "OSError: disk read failed"},                # the guest's tar failed
    {"end": True},                                         # an end that counts nothing
    {"end": True, "size": 1200, "sha256": "0" * 64}])      # an end that does not match
def test_an_output_archive_not_proven_whole_has_no_end(files_host, monkeypatch, end):
    """Security review of auto-gpenb (C): a stream that ended short passed for
    the archive. Only a guest end matching what arrived earns the trailer."""
    from tools.fleet.hostsvc import runtime_api

    app, _output = files_host
    records = [{"data_b64": base64.b64encode(b"x" * 600).decode()}] * 2 + [end]

    class Stream:
        result = {}

        def recv(self, timeout=None):
            return records.pop(0)

        def close(self):
            pass

    monkeypatch.setattr(guest_link.GuestLinks, "stream", lambda self, *a, **kw: Stream())
    status, _h, body = _raw(app, "GET", f"/api/session/{SESSION}/output.tar")
    assert status == 200 and body == b"x" * 1200          # no trailer
    good = [{"data_b64": base64.b64encode(b"x" * 600).decode()}] * 2 + [
        {"end": True, "size": 1200, "sha256": hashlib.sha256(b"x" * 1200).hexdigest()}]
    records[:] = good
    status, _h, body = _raw(app, "GET", f"/api/session/{SESSION}/output.tar")
    assert runtime_api.parse_archive_trailer(body[-runtime_api.ARCHIVE_TRAILER_LEN:]) == (
        1200, hashlib.sha256(b"x" * 1200).hexdigest())

def test_a_shared_file_opens_from_the_guests_output(files_host):
    app, output = files_host
    (output / "shots").mkdir()
    data = os.urandom(300_000)                      # several files.get chunks
    (output / "shots" / "a.png").write_bytes(data)
    status, headers, body = _raw(app, "GET", f"/api/session/{SESSION}/output/shots/a.png")
    assert (status, body) == (200, data)
    assert {k.lower(): v for k, v in headers.items()}.get("content-type") == "image/png"
    status, _h, body = _raw(app, "GET", f"/api/session/{SESSION}/output/shots/none.png")
    assert (status, json.loads(body)) == (404, {"error": "file not found"})
    status, _h, body = _raw(app, "GET", f"/api/session/{SESSION}/output/../secrets/x")
    assert status == 400
    status, _h, body = _raw(app, "GET", f"/api/session/{SESSION}/output/shots/a.png",
                            caller="c0" * 32)
    assert (status, json.loads(body)["refusal"]) == (403, session_api.NOT_OWNER)


def test_a_file_over_64_mib_is_refused_too_large(files_host):
    from tools.fleet.hostsvc import runtime_api

    app, output = files_host
    big = output / "big.bin"
    with big.open("wb") as f:
        f.truncate(runtime_api.OUTPUT_MAX_BYTES + 1)
    status, _h, body = _raw(app, "GET", f"/api/session/{SESSION}/output/big.bin")
    reply = json.loads(body)
    assert (status, reply["refusal"], reply["size"]) == (
        413, "too-large", runtime_api.OUTPUT_MAX_BYTES + 1)


def _multipart(files: list[tuple[str, bytes]], boundary="b0undary-x"):
    out = b""
    for name, data in files:
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                f"filename=\"{name}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
                ).encode() + data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return {"content-type": f"multipart/form-data; boundary={boundary}"}, out


def test_an_upload_lands_in_the_guests_uploads_with_the_dashboards_answer(files_host):
    app, output = files_host
    headers, body = _multipart([("my shot.png", b"\x89PNG one"), ("notes.txt", b"two")])
    status, _h, reply = _raw(app, "POST", f"/api/session/{SESSION}/upload",
                             headers=headers, body=body)
    reply = json.loads(reply)
    assert status == 200 and reply["ok"] is True
    first, second = reply["files"]
    assert first == {"path": f"{output}/.uploads/my_shot.png",
                     "host_path": f"{output}/.uploads/my_shot.png", "filename": "my_shot.png",
                     "rel_path": ".uploads/my_shot.png", "mime": "image/png", "size": 8}
    assert (reply["path"], reply["filename"]) == (first["path"], "my_shot.png")
    assert (output / ".uploads" / "my_shot.png").read_bytes() == b"\x89PNG one"
    assert (output / ".uploads" / "notes.txt").read_bytes() == b"two"
    # The same name again gets _1, as the dashboard's upload does; the share
    # route serves it at its rel_path.
    headers, body = _multipart([("my shot.png", b"again")])
    reply = json.loads(_raw(app, "POST", f"/api/session/{SESSION}/upload",
                            headers=headers, body=body)[2])
    assert reply["files"][0]["rel_path"] == ".uploads/my_shot_1.png"
    assert _raw(app, "GET", f"/api/session/{SESSION}/output/.uploads/my_shot_1.png")[2] == b"again"


def test_an_upload_with_no_file_or_not_multipart_is_refused(files_host, tmp_path):
    app, _output = files_host
    status, _h, body = _raw(app, "POST", f"/api/session/{SESSION}/upload",
                            headers={"content-type": "application/json"}, body=b"{}")
    assert (status, json.loads(body)) == (400, {"error": "invalid multipart form"})
    headers, body = _multipart([])
    status, _h, body = _raw(app, "POST", f"/api/session/{SESSION}/upload",
                            headers=headers, body=body)
    assert (status, json.loads(body)) == (400, {"error": "file field is required"})
    assert list((tmp_path / "state" / "upload-spool").iterdir()) == []


# ---- worktrees (E2.2; graph://aaecb7c9-ab2 task 2) -------------------------------

def _g(cwd, *args):
    return subprocess.run(["git", "-c", f"safe.directory={cwd}", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo_host(keys, guest, tmp_path):
    """A session whose launch bundle names its repository: the clone
    bundle.apply leaves at its mount (origin's master its base, the session
    branch checked out), under the guest's writable roots."""
    source = tmp_path / "managed"
    source.mkdir()
    _g(source, "init", "-q", "-b", "master")
    _g(source, "config", "user.email", "t@example.com")
    _g(source, "config", "user.name", "t")
    for i in range(2):
        (source / "file.txt").write_text(f"v{i}\n")
        _g(source, "add", "file.txt")
        _g(source, "commit", "-q", "-m", f"commit {i}")
    mount = tmp_path / "root" / "repo"
    subprocess.run(["git", "clone", "-q", str(source), str(mount)], check=True, capture_output=True)
    _g(mount, "checkout", "-q", "-b", f"session/{SESSION}")
    _g(mount, "config", "user.email", "s@example.com")
    _g(mount, "config", "user.name", "s")
    entry = {"path": "repos/autonomy.bundle", "ref": "refs/heads/master",
             "base_commit": _g(source, "rev-parse", "master"), "mount": str(mount),
             "writable": True, "session_branch": f"session/{SESSION}"}
    # A read-only repository beside it, as microvm_launch_repo writes one: a
    # mount, detached, no session branch.
    readonly = tmp_path / "root" / "platform"
    subprocess.run(["git", "clone", "-q", str(source), str(readonly)], check=True,
                   capture_output=True)
    _g(readonly, "checkout", "-q", "--detach")
    platform = {"path": "repos/platform.bundle", "ref": "refs/heads/master",
                "base_commit": entry["base_commit"], "mount": str(readonly),
                "writable": False, "session_branch": None}
    tar = _bundle_tar({".autonomy/launch.json": json.dumps(
        {"v": 1, "repos": [entry, platform]}).encode()})
    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}))
    app = session_api.make_app(service, links, guest_output=str(tmp_path / "output"))
    launch = {**_launch(_grant(keys)), "bundle_sha256": hashlib.sha256(tar).hexdigest()}
    content_type, pieces = microvm_launch.multipart(launch, tar)

    async def create():
        reply = await remote_api.dispatch(app, _payload(
            "POST", "/api/session/create", headers={"content-type": content_type}),
            _caller(), pieces())
        return json.loads([m async for m in reply][0])["result"]["status"]

    assert asyncio.run(create()) == 202
    yield app, source, mount
    for ctl in list(links.controls.values()):
        ctl.sock.close()


def _commit(mount, name="work.txt", subject="session work"):
    (mount / name).write_text("committed\n")
    _g(mount, "add", name)
    _g(mount, "commit", "-q", "-m", subject)


WT = f"/api/worktrees/{SESSION}/autonomy"


def test_the_vm_sessions_commit_comes_back_as_a_bundle_that_fetches_cleanly(repo_host, tmp_path):
    app, source, mount = repo_host
    status, _h, body = _raw(app, "GET", f"{WT}/bundle")
    assert status == 409 and json.loads(body) == {
        "error": f"no commits of session/{SESSION} ahead of refs/remotes/origin/master", "ahead": 0,
        "refusal": "nothing-ahead"}
    _commit(mount)
    status, headers, data = _raw(app, "GET", f"{WT}/bundle")
    assert status == 200 and len(data) > 0
    assert {k.lower(): v for k, v in headers.items()}.get("content-type") == "application/octet-stream"
    bundle = tmp_path / "s.bundle"
    bundle.write_bytes(data)
    scratch = tmp_path / "scratch"
    subprocess.run(["git", "clone", "-q", str(source), str(scratch)], check=True, capture_output=True)
    _g(scratch, "fetch", "-q", str(bundle), f"session/{SESSION}:refs/heads/review")
    assert _g(scratch, "rev-parse", "review") == _g(mount, "rev-parse", "HEAD")


def test_a_bundle_with_a_tree_carries_the_tree_no_ref_reaches_yet(repo_host, tmp_path):
    """auto-5xjcf: the tree of a commit awaiting its signature (written, no
    commit yet) comes in the bundle with ?tree=, so the dashboard diffs the
    objects themselves; the guest's temporary ref is gone afterwards."""
    app, source, mount = repo_host
    (mount / "file.txt").write_text("pending\n")
    _g(mount, "add", "file.txt")
    tree = _g(mount, "write-tree")
    status, _h, data = _raw(app, "GET", f"{WT}/bundle", query=f"tree={tree}")
    assert status == 200, data
    bundle = tmp_path / "t.bundle"
    bundle.write_bytes(data)
    scratch = tmp_path / "scratch"
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(scratch)], check=True,
                   capture_output=True)
    _g(scratch, "fetch", "-q", str(bundle), "+refs/*:refs/fetched/*")
    assert _g(scratch, "cat-file", "-t", tree) == "tree"
    assert _g(mount, "for-each-ref", "refs/autonomy") == ""
    status, _h, body = _raw(app, "GET", f"{WT}/bundle", query="tree=" + "0" * 40)
    assert status != 200 and _g(mount, "for-each-ref", "refs/autonomy") == ""


def test_status_and_diff_answer_for_the_vm_sessions_clone(repo_host):
    app, source, mount = repo_host
    _commit(mount)
    (mount / "file.txt").write_text("edited\n")
    status, body = _call(app, "GET", f"{WT}/status")
    assert status == 200 and body == {
        "branch": f"session/{SESSION}", "head": _g(mount, "rev-parse", "HEAD"),
        "base_head": _g(source, "rev-parse", "master"), "behind": 0, "ahead": 1,
        "pending": 1, "net_empty": False, "dirty": True, "dirty_files": 1}
    status, body = _call(app, "GET", f"{WT}/diff")
    assert status == 200
    assert body["files"] == [{"status": "M", "path": "file.txt", "additions": 1,
                              "deletions": 1, "is_dir": False}]
    assert "-v1" in body["patch"] and "+edited" in body["patch"]


def test_sync_base_applies_a_bundle_of_newer_master_commits_in_the_guest(repo_host, tmp_path):
    app, source, mount = repo_host
    old = _g(source, "rev-parse", "master")
    (source / "file.txt").write_text("v2\n")
    _g(source, "commit", "-q", "-am", "newer master")
    newer = tmp_path / "newer.bundle"
    _g(source, "bundle", "create", str(newer), f"{old}..master")
    status, _h, body = _raw(app, "POST", f"{WT}/sync-base",
                            headers={"content-type": "application/octet-stream"},
                            body=newer.read_bytes())
    assert status == 200, body
    assert json.loads(body) == {"ok": True, "into": "refs/remotes/origin/master",
                                "head": _g(source, "rev-parse", "master")}
    assert _g(mount, "rev-parse", "refs/remotes/origin/master") == _g(source, "rev-parse", "master")
    assert _call(app, "GET", f"{WT}/status")[1]["behind"] == 1


def test_an_unknown_repository_or_another_dashboard_is_refused(repo_host):
    app, _source, _mount = repo_host
    status, body = _call(app, "GET", f"/api/worktrees/{SESSION}/other/status")
    assert status == 404 and "no writable repository" in body["error"]
    status, body = _call(app, "GET", f"{WT}/status", caller="b7" * 32)
    assert status == 403


def test_a_failed_commit_export_is_not_nothing_ahead(repo_host, monkeypatch):
    """Security review of auto-gpenb (A): a guest's failed git bundle was a
    409, the answer for nothing ahead."""
    app, _source, _mount = repo_host

    def failing(self, session, op, body, timeout=None):
        raise guest_link.GuestRefused("git-failed", "fatal: bad object")

    monkeypatch.setattr(guest_link.GuestLinks, "stream", failing)
    status, body = _call(app, "GET", f"{WT}/bundle")
    assert (status, body["refusal"]) == (502, "git-failed")


def test_an_archive_boots_absent_clone_is_listed_absent_not_failed(repo_host, tmp_path):
    """auto-gpenb (B): only a clone the archive boot's apply confirmed absent
    is "nothing to archive"; the list says so instead of asking the guest."""
    app, _source, mount = repo_host
    path = tmp_path / "state" / "session" / f"{SESSION}.json"
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "archive_absent": [str(mount)]}))
    status, rows = _call(app, "GET", "/api/worktrees")
    assert status == 200 and [(r["repo"], r.get("absent"), r.get("error")) for r in rows] == [
        ("autonomy", True, None)]

def test_locate_tree_names_the_vm_sessions_repository_and_the_trees_change(repo_host):
    """The commit-sign planner's worktree_for_tree and diff for a VM session
    (design §3.2.3): the tree git wrote before calling the signing shim is
    in the session's clone, so the host names its repository and its change."""
    app, _source, mount = repo_host
    parent = _g(mount, "rev-parse", "HEAD")
    (mount / "file.txt").write_text("signed change\n")
    _g(mount, "add", "file.txt")
    tree = _g(mount, "write-tree")
    status, body = _call(app, "POST", f"/api/worktrees/{SESSION}/locate-tree",
                         json_body={"tree": tree, "parent": parent})
    assert status == 200, body
    assert (body["repo"], body["tree"]) == ("autonomy", tree)
    assert body["files"] == [{"status": "M", "path": "file.txt", "additions": 1,
                              "deletions": 1}]
    assert "+signed change" in body["patch"]
    status, body = _call(app, "POST", f"/api/worktrees/{SESSION}/locate-tree",
                         json_body={"tree": "0" * 40, "parent": parent})
    assert status == 404 and body["repo"] is None
    status, _body = _call(app, "POST", f"/api/worktrees/{SESSION}/locate-tree",
                          json_body={"tree": tree}, caller="b7" * 32)
    assert status == 403


# ── the git routes' bounds (Home's security review of auto-zh47m) ──────────────

class _GuestStream:
    """A guest stream that answers *records* (bytes become data records) and
    records the deadline each wait was given."""

    def __init__(self, result, records, waits):
        self.result, self.records, self.waits = result, list(records), waits

    def recv(self, timeout=None):
        self.waits.append(timeout)
        if not self.records:
            return {"end": True}
        rec = self.records.pop(0)
        if isinstance(rec, Exception):
            raise rec
        return {"data_b64": base64.b64encode(rec).decode()}

    def close(self):
        pass


@pytest.fixture
def guest_says(monkeypatch):
    """Replace the guest's stream answers: ``guest_says(result, records)``;
    returns the list of waits (the open's, then each record's)."""
    waits = []

    def install(result, records):
        def stream(self, session, op, body, timeout=None):
            waits.append(timeout)
            return _GuestStream(result, records, waits)

        monkeypatch.setattr(guest_link.GuestLinks, "stream", stream)
        return waits

    return install


def test_a_guest_answer_over_the_output_limit_is_refused_not_held(repo_host, guest_says,
                                                                  monkeypatch):
    from tools.fleet.hostsvc import runtime_api

    app, _source, mount = repo_host
    monkeypatch.setattr(runtime_api, "OUTPUT_MAX_BYTES", 1000)
    guest_says({"size": 0}, [b"x" * 600, b"x" * 600, b"x" * 600])
    status, body = _call(app, "GET", f"{WT}/diff")
    assert status == 413 and body["refusal"] == "too-large"
    guest_says({"size": 0}, [b"x" * 600, b"x" * 600])
    status, body = _call(app, "POST", f"/api/worktrees/{SESSION}/locate-tree",
                         json_body={"tree": "0" * 40})
    assert status == 413 and body["refusal"] == "too-large"


def test_every_guest_stream_wait_has_a_deadline(repo_host, guest_says):
    from tools.fleet.hostsvc.folder_writer import STREAM_RECORD_TIMEOUT_S

    app, _source, _mount = repo_host
    for method, path, kw in (("GET", f"{WT}/diff", {}),
                             ("POST", f"/api/worktrees/{SESSION}/locate-tree",
                              {"json_body": {"tree": "0" * 40}}),
                             ("GET", f"{WT}/bundle", {})):
        waits = guest_says({"size": 2}, [b"{}"])
        _raw(app, method, path, **({"headers": {"content-type": "application/json"},
                                    "body": json.dumps(kw["json_body"]).encode()}
                                   if kw else {}))
        assert waits and all(w is not None and 0 < w <= STREAM_RECORD_TIMEOUT_S for w in waits), \
            (path, waits)


def test_the_bundle_is_capped_and_never_longer_than_it_declares(repo_host, guest_says,
                                                                monkeypatch):
    from tools.fleet.hostsvc import runtime_api

    app, _source, _mount = repo_host
    monkeypatch.setattr(runtime_api, "OUTPUT_MAX_BYTES", 1000)
    guest_says({"size": 5000}, [b"x" * 5000])
    status, _h, body = _raw(app, "GET", f"{WT}/bundle")
    assert status == 413 and json.loads(body)["refusal"] == "too-large"
    guest_says({"size": 10}, [b"x" * 10, b"y" * 500])          # more than it declared
    status, _h, body = _raw(app, "GET", f"{WT}/bundle")
    assert len(body) <= 10, len(body)


def test_a_sync_base_body_over_the_limit_is_refused(repo_host, monkeypatch):
    from tools.fleet.hostsvc import runtime_api

    app, _source, _mount = repo_host
    monkeypatch.setattr(runtime_api, "OUTPUT_MAX_BYTES", 1000)
    status, _h, body = _raw(app, "POST", f"{WT}/sync-base",
                            headers={"content-type": "application/octet-stream"},
                            body=b"x" * 5000)
    assert status == 413 and json.loads(body)["refusal"] == "too-large"


class _PutStream:
    """files.put's guest side: takes every record, then answers ok; records
    the deadline each send and the answer's wait were given."""

    def __init__(self, waits):
        self.waits, self.result = waits, {}

    def send(self, rec, timeout=None):
        self.waits.append(("send", timeout))

    def recv(self, timeout=None):
        self.waits.append(("recv", timeout))
        return {"ok": True, "result": {"size": 0}}

    def close(self):
        pass


def test_sync_base_uploads_the_bundle_to_the_guest_within_deadlines(repo_host, monkeypatch,
                                                                    tmp_path):
    """sync-base's files.put to the guest: its open, every send and the
    final answer each wait at most the per-record deadline (auto-z766l)."""
    from tools.fleet.hostsvc.folder_writer import STREAM_RECORD_TIMEOUT_S

    app, _source, _mount = repo_host
    waits = []

    def stream(self, session, op, body, timeout=None):
        assert op == "files.put"
        waits.append(("open", timeout))
        return _PutStream(waits)

    monkeypatch.setattr(guest_link.GuestLinks, "stream", stream)
    _raw(app, "POST", f"{WT}/sync-base", headers={"content-type": "application/octet-stream"},
         body=os.urandom(200_000))                  # several PUT_CHUNK records
    kinds = [k for k, _ in waits]
    assert kinds[0] == "open" and kinds[-1] == "recv" and kinds.count("send") >= 3, kinds
    assert all(w is not None and 0 < w <= STREAM_RECORD_TIMEOUT_S for _, w in waits), waits


def test_locate_tree_names_the_hosts_repository_whatever_the_guest_says(repo_host, guest_says):
    """The repository is the host's, from launch.json: a guest answer
    carrying its own 'repo' never replaces it (the commit-sign approval's
    title and expected-repo check read it)."""
    app, _source, mount = repo_host
    guest_says({"size": 0}, [json.dumps({"path": str(mount), "tree": "a" * 40, "files": [],
                                         "patch": "", "repo": "someone-elses"}).encode()])
    status, body = _call(app, "POST", f"/api/worktrees/{SESSION}/locate-tree",
                         json_body={"tree": "a" * 40})
    assert status == 200 and body["repo"] == "autonomy", body


def test_locate_tree_refuses_a_body_that_is_not_a_json_object(repo_host):
    app, _source, _mount = repo_host
    for raw in (b"not json", b"[1]"):
        status, _h, body = _raw(app, "POST", f"/api/worktrees/{SESSION}/locate-tree",
                                headers={"content-type": "application/json"}, body=raw)
        assert status == 400, (raw, body)


def test_a_guest_record_that_is_not_base64_is_a_typed_refusal(repo_host, monkeypatch):
    app, _source, _mount = repo_host

    class Bad(_GuestStream):
        def recv(self, timeout=None):
            self.waits.append(timeout)
            if self.records:
                self.records.pop()
                return {"data_b64": "%%% not base64 %%%"}
            return {"end": True}

    monkeypatch.setattr(guest_link.GuestLinks, "stream",
                        lambda self, s, op, body, timeout=None: Bad({}, [b"x"], []))
    status, body = _call(app, "GET", f"{WT}/diff")
    assert status == 502 and body["refusal"] == "guest-bad-reply"


def test_one_call_lists_the_status_of_every_session_clone_the_caller_holds(repo_host):
    """E2.3: GET /api/worktrees answers each writable clone of the caller's
    sessions with its guest's worktree.status, so a dashboard asks each host
    once; another dashboard's call lists none of them."""
    app, source, mount = repo_host
    _commit(mount)
    status, body = _call(app, "GET", "/api/worktrees")
    assert status == 200 and body == [{
        "session": SESSION, "repo": "autonomy", "base": "refs/remotes/origin/master",
        "mount": str(mount), "branch": f"session/{SESSION}", "head": _g(mount, "rev-parse", "HEAD"),
        "base_head": _g(source, "rev-parse", "master"), "behind": 0, "ahead": 1,
        "pending": 1, "net_empty": False, "dirty": False, "dirty_files": 0}]
    status, body = _call(app, "GET", "/api/worktrees", caller="b7" * 32)
    assert (status, body) == (200, [])



def test_a_worktrees_poll_skips_another_members_sessions_without_logging(repo_host, caplog,
                                                                         monkeypatch):
    """auto-kiet7: the list asks about every session and skips the ones
    another member's grant names in silence; a request naming one of them
    still logs its refusal."""
    app, _source, _mount = repo_host
    member = _caller
    monkeypatch.setattr(sys.modules[__name__], "_caller",
                        lambda pub: member(pub, persona="c8" * 32))
    caplog.set_level(logging.WARNING)
    status, body = _call(app, "GET", "/api/worktrees")
    assert (status, body) == (200, [])
    assert not [r for r in caplog.records if "refused" in r.getMessage()]
    status, _body = _call(app, "GET", f"{WT}/status")
    assert status == 403
    assert [r for r in caplog.records if f"{SESSION} refused" in r.getMessage()]

# ---- the dashboard's side, through these routes (E2.3, auto-smc8m) -----------

@pytest.fixture
def through_host(repo_host, monkeypatch):
    """microvm_worktrees with its host calls dispatched into this host app,
    and the session's managed clone the test's source repository."""
    from tools.dashboard import microvm_worktrees

    app, source, mount = repo_host
    calls = []

    async def host_call(session, host, method, path, *, body=None, headers=None):
        calls.append((method, path))

        async def one():
            yield body

        reply = await remote_api.dispatch(app, _payload(method, path, "", headers or {}),
                                          _caller(HOME), one() if body is not None else None)
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"], b"".join(messages[1:])

    monkeypatch.setattr(microvm_worktrees, "_host_call", host_call)
    monkeypatch.setattr(microvm_worktrees, "_clone_for", lambda session, repo: source)
    return microvm_worktrees, app, source, mount, calls


def test_sync_base_sends_the_guest_the_managed_clones_newer_base(through_host, monkeypatch):
    """sync-base for a VM session: the managed clone is refreshed as for a
    container (sync_managed_clone_base), then the commits the guest's base
    lacks go through the host's sync-base; with none missing nothing is sent."""
    from agents import workspace_manager

    mw, _app, source, mount, calls = through_host
    synced = []
    monkeypatch.setattr(workspace_manager, "sync_managed_clone_base",
                        lambda clone, repo, **kw: synced.append((clone, repo)) or "master")
    (source / "file.txt").write_text("v2\n")
    _g(source, "commit", "-q", "-am", "newer master")
    asyncio.run(mw.sync_base(SESSION, "autonomy", HOST))
    assert synced == [(source, "autonomy")]
    assert _g(mount, "rev-parse", "refs/remotes/origin/master") == _g(source, "rev-parse", "master")
    assert ("POST", f"{WT}/sync-base") in calls
    calls.clear()
    asyncio.run(mw.sync_base(SESSION, "autonomy", HOST))
    assert calls == [("GET", f"{WT}/status")]


def test_fetch_origin_delivers_every_origin_branch_and_the_guest_prunes_the_rest(
        through_host, monkeypatch):
    """auto-8yrrt: a VM session's fetch-origin sends the guest every
    refs/remotes/origin/* of the refreshed managed clone, through the host's
    sync-base and the real guest agent's git.apply_bundle: a new branch, one
    whose commits the guest already holds (a bundle omits it; the refs map
    names it), the base; a guest branch GitHub no longer has is pruned, and
    nothing of the transfer stays behind."""
    from agents import workspace_manager

    mw, _app, source, mount, calls = through_host
    monkeypatch.setattr(workspace_manager, "sync_managed_clone_base",
                        lambda clone, repo, **kw: "master")
    first = _g(source, "rev-parse", "master~1")
    _g(source, "checkout", "-q", "-b", "feature")
    (source / "feature.txt").write_text("feature\n")
    _g(source, "add", "feature.txt")
    _g(source, "commit", "-q", "-m", "feature work")
    feature = _g(source, "rev-parse", "HEAD")
    _g(source, "checkout", "-q", "master")
    master = _g(source, "rev-parse", "master")
    for name, sha in (("master", master), ("feature", feature), ("old", first)):
        _g(source, "update-ref", f"refs/remotes/origin/{name}", sha)
    _g(mount, "update-ref", "refs/remotes/origin/gone", master)
    result = asyncio.run(mw.fetch_origin(SESSION, "autonomy", HOST))
    assert result == {"branches": 3, "pruned": 1}
    refs = dict(line.split(" ")[::-1] for line in _g(
        mount, "for-each-ref", "--format=%(objectname) %(refname)",
        "refs/remotes/origin/", "refs/autonomy/").splitlines())
    refs.pop("refs/remotes/origin/HEAD", None)
    assert refs == {"refs/remotes/origin/master": master, "refs/remotes/origin/feature": feature,
                    "refs/remotes/origin/old": first}
    assert _g(mount, "cat-file", "-t", feature) == "commit"
    assert ("POST", f"{WT}/sync-base") in calls


def test_merge_imports_the_guests_commits_as_the_session_branch_then_merges(through_host, monkeypatch):
    """merge for a VM session: the host's bundle of the guest's commits is
    imported into the managed clone as session/<name>, and the existing merge
    runs on that branch; nothing ahead is no merge."""
    from agents import workspace_manager

    mw, _app, source, mount, _calls = through_host
    assert asyncio.run(mw.merge(SESSION, "autonomy", HOST)) is None
    merged = []
    monkeypatch.setattr(workspace_manager, "merge_branch_from_clone",
                        lambda clone, repo, branch: merged.append((clone, repo, branch))
                        or {"commit": _g(clone, "rev-parse", branch)})
    _commit(mount)
    result = asyncio.run(mw.merge(SESSION, "autonomy", HOST))
    branch = f"session/{SESSION}"
    assert merged == [(source, "autonomy", branch)]
    assert result == {"commit": _g(mount, "rev-parse", "HEAD")}
    assert _g(source, "rev-parse", f"refs/heads/{branch}") == _g(mount, "rev-parse", "HEAD")


@pytest.fixture
def vm_rows(through_host, monkeypatch):
    """The real row code (microvm_worktrees.host_rows) on this host's list, the
    merge target being the source repository's master."""
    from tools.dashboard import fleet_machines

    mw, app, source, mount, _calls = through_host
    lists = []

    async def read(target, method, path, *, what, body=None, headers=None):
        lists.append((target, method, path))
        status, data = await asyncio.to_thread(_call, app, method, path)
        return status, json.dumps(data).encode()

    monkeypatch.setattr(mw, "_read", read)
    monkeypatch.setattr(fleet_machines, "host_target", lambda org, host: ("org", host))
    monkeypatch.setattr(mw, "_hosts", lambda session_filter=None: {(HOST, "autonomy"): [SESSION]})
    monkeypatch.setattr(mw, "_target", lambda clone: ("master", _g(clone, "rev-parse", "master")))

    def one():
        (row,) = [r for _h, _o, rows in asyncio.run(mw.host_rows()) for r in rows]
        return row

    return one, mw, source, mount, lists


def _move_master(source, subject):
    (source / "file.txt").write_text(subject + "\n")
    _g(source, "commit", "-q", "-am", subject)


def test_a_detached_vm_checkout_is_never_fast_forward_eligible(vm_rows):
    """As the container scan: fast-forward needs a named branch."""
    row_of, _mw, _source, mount, _lists = vm_rows
    _commit(mount)
    _g(mount, "checkout", "-q", "--detach")
    row = row_of()
    assert (row.branch, row.commits_ahead, row.ff_eligible) == (None, 1, False)


def test_vm_commits_that_cancel_out_are_net_empty_and_nothing_to_merge(vm_rows):
    """As the container scan: commits that cancel out leave nothing pending."""
    row_of, _mw, _source, mount, _lists = vm_rows
    _commit(mount)
    _g(mount, "revert", "--no-edit", "HEAD")
    row = row_of()
    assert (row.net_empty, row.commits_ahead, row.ff_eligible, row.rebase_required) == (
        True, 0, False, False)


def test_a_stale_divergent_vm_row_does_not_ask_for_a_rebase(vm_rows, tmp_path):
    """As the container scan: a rebase is required only when the base is
    current; while it is stale the row says so and nothing else."""
    row_of, _mw, source, mount, _lists = vm_rows
    _commit(mount)
    old = _g(source, "rev-parse", "master")
    _move_master(source, "v2")
    newer = tmp_path / "newer.bundle"
    _g(source, "bundle", "create", str(newer), f"{old}..master")
    _g(mount, "fetch", "-q", str(newer), "refs/heads/master:refs/remotes/origin/master")
    row = row_of()                      # divergent, base current: rebase
    assert (row.clone_stale, row.rebase_required, row.ff_eligible) == (False, True, False)
    _move_master(source, "v3")
    row = row_of()                      # divergent and stale: stale only
    assert (row.clone_stale, row.rebase_required, row.ff_eligible) == (True, False, False)


def test_a_vm_row_with_no_local_target_never_asks_for_a_rebase(vm_rows, tmp_path, monkeypatch):
    """As _worktree_rebase_required: a clone whose target has no local head
    (no host-side target) never requires a rebase through the dashboard."""
    row_of, mw, source, mount, _lists = vm_rows
    _commit(mount)
    old = _g(source, "rev-parse", "master")
    _move_master(source, "v2")
    newer = tmp_path / "newer.bundle"
    _g(source, "bundle", "create", str(newer), f"{old}..master")
    _g(mount, "fetch", "-q", str(newer), "refs/heads/master:refs/remotes/origin/master")
    monkeypatch.setattr(mw, "_target", lambda clone: (None, None))
    row = row_of()                      # divergent from its base, no local target
    assert (row.commits_ahead, row.clone_stale, row.rebase_required) == (1, False, False)


def test_the_worktrees_list_shows_a_vm_sessions_clone_from_one_host_call(through_host, monkeypatch):
    """The Worktrees row of a VM session's clone, from its host's list: ahead
    and fast-forward eligible while its base is the merge target's head;
    stale, and not eligible, once the target moves past it."""
    from tools.dashboard import fleet_machines

    mw, app, source, mount, _calls = through_host
    lists = []

    async def read(target, method, path, *, what, body=None, headers=None):
        lists.append((target, method, path))
        status, data = await asyncio.to_thread(_call, app, method, path)
        return status, json.dumps(data).encode()

    monkeypatch.setattr(mw, "_read", read)
    monkeypatch.setattr(fleet_machines, "host_target", lambda org, host: ("org", host))
    monkeypatch.setattr(mw, "_hosts", lambda session_filter=None: {(HOST, "autonomy"): [SESSION]})
    monkeypatch.setattr(mw, "_target", lambda clone: ("master", _g(clone, "rev-parse", "master")))
    _commit(mount)
    (row,) = [r for _h, _o, rows in asyncio.run(mw.host_rows()) for r in rows]
    assert lists == [(("org", HOST), "GET", "/api/worktrees")]
    assert (row.session_name, row.repo_name, row.branch, row.target_branch) == (
        SESSION, "autonomy", f"session/{SESSION}", "master")
    assert (row.worktree_path, row.managed_clone) == (mount, source)
    assert (row.commits_ahead, row.ff_eligible, row.clone_stale, row.rebase_required) == (
        1, True, False, False)
    (source / "file.txt").write_text("v2\n")
    _g(source, "commit", "-q", "-am", "the target moves")
    (row,) = [r for _h, _o, rows in asyncio.run(mw.host_rows()) for r in rows]
    assert (row.clone_stale, row.ff_eligible) == (True, False)


def test_gh_repos_names_the_branch_checked_out_in_the_guest(through_host, monkeypatch):
    """E2.4: the gh broker's repositories for a VM session carry the branch
    its guest has checked out, read through the host's status."""
    mw, _app, _source, mount, calls = through_host
    monkeypatch.setattr(mw, "_gh_repo_slugs", lambda session: {
        "autonomy": {"slug": "acme/autonomy", "worktree": None, "branch": None},
        "other": {"slug": "acme/other", "worktree": None, "branch": None}})
    _g(mount, "checkout", "-q", "-b", "feature/x")
    repos = asyncio.run(mw.gh_repos(SESSION, "autonomy", HOST))
    assert repos == {"autonomy": {"slug": "acme/autonomy", "worktree": None, "branch": "feature/x"},
                     "other": {"slug": "acme/other", "worktree": None, "branch": None}}
    assert calls == [("GET", f"{WT}/status")]



def test_a_read_only_repository_has_no_worktree_routes(repo_host):
    """Security review of auto-smc8m: a read-only repository (no session
    branch) has no bundle, status, diff or sync-base, as a container's has no
    worktree: nothing can be merged or pushed from it."""
    app, _source, _mount = repo_host
    ro = f"/api/worktrees/{SESSION}/platform"
    for method, suffix in (("GET", "bundle"), ("GET", "status"), ("GET", "diff")):
        status, _h, body = _raw(app, method, f"{ro}/{suffix}")
        assert status == 404 and b"no writable repository" in body, (suffix, body)
    status, _h, body = _raw(app, "POST", f"{ro}/sync-base",
                            headers={"content-type": "application/octet-stream"}, body=b"x")
    assert status == 404 and b"no writable repository" in body
    status, listed = _call(app, "GET", "/api/worktrees")
    assert [i["repo"] for i in listed] == ["autonomy"]


def test_a_vm_sessions_changes_are_its_guests_uncommitted_changes(through_host):
    """auto-9s1jd: the changes route for a VM session answers the guest's
    uncommitted changes through the host's diff route, in its shape."""
    mw, _app, _source, mount, calls = through_host
    (mount / "file.txt").write_text("edited\n")
    status, body = asyncio.run(mw.changes(SESSION, "autonomy", HOST))
    assert status == 200
    assert body["files"] == [{"status": "M", "path": "file.txt", "additions": 1,
                              "deletions": 1, "is_dir": False}]
    assert "+edited" in body["patch"]
    assert calls == [("GET", f"{WT}/diff")]


def test_a_vm_sessions_pr_diff_is_the_containers_diff_of_its_imported_commits(through_host):
    """auto-9s1jd: pr-diff imports the guest's commits and runs the
    container's integrated diff on them; nothing ahead is an empty diff."""
    mw, _app, source, mount, _calls = through_host
    detail = asyncio.run(mw.integrated_diff(SESSION, "autonomy", HOST))
    assert (detail.files, detail.patch) == ([], "")
    _commit(mount, name="work.txt", subject="session work")
    detail = asyncio.run(mw.integrated_diff(SESSION, "autonomy", HOST))
    assert [(f.status, f.path, f.additions) for f in detail.files] == [("A", "work.txt", 1)]
    assert "+committed" in detail.patch
    head = _g(mount, "rev-parse", "HEAD")
    scoped = asyncio.run(mw.integrated_diff(SESSION, "autonomy", HOST,
                                            base_sha=_g(source, "rev-parse", "master"),
                                            head_sha=head))
    assert [f.path for f in scoped.files] == ["work.txt"] and not getattr(scoped, "stale", False)
    assert not _g(source, "worktree", "list").count("vm-pr-diff-")    # the temporary worktree went

def test_the_folders_are_mounted_before_the_bundle_is_applied_once_per_boot(tmp_path):
    """auto-xdfmq (graph://e76eed17-f80 §8.2, S2): the VM's read-only folder
    drives (vmlife's list, each at the path the create's plan named) are
    mounted before bundle.apply, so a repository cloned from a mirror share
    finds it, and before the harness; a reconnect to the same boot does not
    mount them again. A placeholder drive (no image held yet) is not
    mounted; a VM with no folders mounts nothing."""
    from types import SimpleNamespace

    from tools.fleet.hostsvc import start_sequence

    launch_json = {"v": 1, "harness": {"argv": ["sh"]}}
    bundle = tmp_path / "bundle.tar"
    bundle.write_bytes(_bundle_tar({".autonomy/launch.json": json.dumps(launch_json).encode()}))
    sha = hashlib.sha256(bundle.read_bytes()).hexdigest()
    ops = []

    class Stream:
        def send(self, rec):
            pass

        def recv(self):
            return {"ok": True}

        def close(self):
            pass

    class Guests:
        def request(self, session, op, body, timeout=None):
            ops.append((op, body))

        def stream(self, session, op, body):
            ops.append((op, None))
            return Stream()

        def peek(self, session):
            return None

    from tools.fleet.hostsvc import vmlife

    # vmlife._folder_drives' own device names: bare (guest_device), from drive 3.
    drives = [{"device": vmlife.guest_device(3), "path": "/workspace/docs", "org": "g",
               "folder_id": "f1", "working_path": "/workspace/docs-work", "image": True},
              {"device": vmlife.guest_device(4), "path": "/workspace/mirror", "org": "g",
               "folder_id": "f2", "working_path": "/workspace/mirror-work", "image": False}]
    assert drives[0]["device"] == "vdd"
    records = {SESSION: {"bundle": str(bundle), "bundle_sha256": sha}}
    # The launch asked for the platform: vmlife's platform drive.
    vm = {"session": SESSION, "folders": drives,
          "platform": {"device": "vdx", "path": "/workspace/repo"}}

    class Service:
        life = SimpleNamespace(status=lambda: [vm, {"session": "other", "folders": []}])

        def session(self, name):
            return records.get(name)

        def save_session(self, name, record):
            records[name] = record

    seq = start_sequence.StartSequence(Service(), Guests())
    seq.run(SESSION, "boot-1")
    names = [op for op, _ in ops]
    assert names[:3] == ["folders.mount", "files.put", "bundle.apply"], names
    # vde is a placeholder (the host held no image yet): attached, not mounted.
    assert ops[0][1] == {"folders": [{"device": "/dev/vdx", "path": "/workspace/repo"},
                                     {"device": "/dev/vdd", "path": "/workspace/docs"}]}
    assert names.index("folders.mount") < names.index("harness.start")
    ops.clear()
    records[SESSION].pop("started_boot_id")
    seq.run(SESSION, "boot-1")                     # the same boot again
    assert "folders.mount" not in [op for op, _ in ops]
    assert seq._folder_mounts("other") == []
    drives[0]["image"] = False                     # only placeholders: nothing to mount
    vm.pop("platform")
    ops.clear()
    records[SESSION] = {"bundle": str(bundle), "bundle_sha256": sha}
    seq.run(SESSION, "boot-2")
    assert "folders.mount" not in [op for op, _ in ops] and "bundle.apply" in [op for op, _ in ops]


def test_a_harness_exit_of_a_replaced_vm_does_not_stop_its_successor(monkeypatch):
    """auto-b3fke (SJC-3 2026-11-30 08:50-08:51Z): a restart killed the old
    VM, whose guest reported harness.exited; while the supervisor waited for
    the transcript to drain, the restart started the new VM under the same
    name and a new grant, and the supervisor then stopped the new VM. The
    exit is the VM its grant names: a successor under another grant runs on."""
    from types import SimpleNamespace

    from tools.fleet.hostsvc import session_api as sa, supervise

    records = iter([{"grant": {"grant_id": "g-1"}},                 # at the exit
                    {"grant": {"grant_id": "g-2"}, "phase": "started"}])   # after the drain
    service = SimpleNamespace(session=lambda name: next(records))
    stops = []
    monkeypatch.setattr(sa, "stop_session", lambda *a, **kw: stops.append(a) or (200, {}))
    sup = supervise.Supervisor(service, SimpleNamespace(), None)
    monkeypatch.setattr(sup, "drain", lambda session: "quiet")
    sup.harness_exited(SESSION, None)
    assert stops == []
    # The same grant after the drain: its own VM, stopped as before.
    records = iter([{"grant": {"grant_id": "g-3"}}, {"grant": {"grant_id": "g-3"}}])
    service.session = lambda name: next(records)
    sup.harness_exited(SESSION, 4)
    assert len(stops) == 1


def test_a_harness_exit_a_kill_caused_leaves_the_stop_to_the_kill(monkeypatch):
    """SJC-4 2026-11-30 22:59: a kill asked the guest to shut down, the
    harness exited, and the supervisor stopped the VM again while the kill
    was still recording its stop; its record overwrote the kill's (losing
    the worktree status, naming the harness exit as the reason). While a kill
    is stopping the session, its harness exit is the kill's."""
    from types import SimpleNamespace

    from tools.fleet.hostsvc import session_api as sa, supervise

    stops = []
    monkeypatch.setattr(sa, "stop_session", lambda *a, **kw: stops.append(a) or (200, {}))
    for records in ([{"grant": {"grant_id": "g"}, "stopping": "stopped"}],
                    [{"grant": {"grant_id": "g"}}, {"grant": {"grant_id": "g"}, "stopping": "stopped"}]):
        it = iter(records)
        sup = supervise.Supervisor(SimpleNamespace(session=lambda name: next(it)), SimpleNamespace(), None)
        monkeypatch.setattr(sup, "drain", lambda session: "quiet")
        sup.harness_exited(SESSION, None)
    assert stops == []

def test_a_kill_keeps_each_clones_worktree_status_in_the_stopped_record(repo_host, tmp_path):
    """auto-gpenb: a reclaim's preview shows a stopped disk's unlanded
    commits and uncommitted changes without booting it, from what the guest
    said just before its shutdown."""
    app, _source, mount = repo_host
    _commit(mount)
    (mount / "loose.txt").write_text("not committed\n")
    status, body = _call(app, "POST", f"/api/terminal/{SESSION}/kill")
    assert status == 200 and body["status"] == "killed"
    record = json.loads((tmp_path / "state" / "session" / f"{SESSION}.json").read_text())
    [row] = record["stopped"]["worktrees"]                  # the read-only clone is not one
    assert (row["repo"], row["ahead"], row["dirty"], row["dirty_files"]) == ("autonomy", 1, True, 1)

def test_a_vm_gone_while_its_kill_stops_it_is_not_a_failure(keys, guest, tmp_path):
    """auto-b3fke follow-up (SJC-3 2026-11-30 19:47): a restart's kill forced
    the stop of an unresponsive guest; the supervisor's tick saw the VM gone
    before the kill recorded the stop and published FAILED vm-exited, and the
    restart never relaunched. While a kill stops the VM the session is
    stopping, and its exit is the kill's, not a failure."""
    from tools.fleet.hostsvc import supervise

    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"),
                                         capacity=capacity_for(tmp_path))
    links = guest_link.GuestLinks(guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                                  heartbeat_s=0.3)
    published = []

    class Hub:
        def vm_state(self, session, state, **kw):
            published.append((state, kw.get("reason")))

    supervisor = supervise.Supervisor(service, links, Hub())
    app = session_api.make_app(service, links)
    assert _call(app, "POST", "/api/session/create", launch=_launch(_grant(keys)))[0] == 202
    real_stop = life.stop

    def stop_while_the_supervisor_ticks(name):
        life.down.add(name)                    # the forced stop: the process is gone…
        supervisor.tick()                      # …and the supervisor looks before the record says so
        return real_stop(name)

    life.stop = stop_while_the_supervisor_ticks
    status, answer = service.kill(SESSION, reason="restart")
    assert status == 200 and answer["status"] == "killed"
    assert published == []                                    # no FAILED
    record = service.session(SESSION)
    assert record["stopped"]["status"] == "killed" and "failed" not in record
    assert "stopping" not in record
