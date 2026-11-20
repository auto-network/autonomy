"""C2 and C3's host halves: the host service's runtime session routes,
answered by the REAL guest agent (lane 3's fc-guest-agent) over its
Unix-socket stand-in for vsock, reached as the remote API's api op from the
member's dashboard. Needs tmux."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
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
    BUNDLE, HOME, HOST, SESSION, FakeLife, FakeMeasures, _grant, _launch, capacity_for, keys,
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
           "secrets": dirs["secrets"]}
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


def _caller(pub=HOME):
    return remote_api.RemoteCaller(remote_api.FLEET, machine_pub=pub)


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


def test_a_setup_that_fails_never_starts_the_harness(keys, guest, tmp_path):
    """§5.2: the harness starts only after setup.exited code 0; a non-zero
    exit is FAILED at setup_running with the log tail (§7), on /vm too."""
    output = Path(guest["transcripts"]).parent / "output"
    launch_json = {"v": 1, "working_dir": str(output),
                   "setup": {"argv": ["sh", "-c", "echo apt-get broke; exit 3"], "env": {}},
                   "harness": {"argv": ["sh", "-c", "echo SHOULD-NOT-RUN; exec sh"], "env": {}}}
    tar = _bundle_tar({".autonomy/launch.json": json.dumps(launch_json).encode()})
    app = session_api.build(FakeLife(), host_machine_pub=HOST, measures=FakeMeasures(),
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
    deadline = time.time() + 15
    while (vm := _call(app, "GET", f"/api/session/{SESSION}/vm")[1])["vm_state"] != "FAILED":
        assert vm["vm_state"] != "RUNNING", "the harness started after a failed setup"
        assert time.time() < deadline, vm
        time.sleep(0.1)
    assert vm["reason"].startswith("setup_running: setup-failed: setup exited 3")
    assert "apt-get broke" in vm["reason"]
    assert (vm["setup"]["exit_code"], "apt-get broke" in vm["setup"]["log_tail"]) == (3, True)
    time.sleep(0.6)
    status, body = _call(app, "GET", f"/api/session/{SESSION}/screen")
    assert (status, body["refusal"]) == (409, "harness-not-running")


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
