"""C2 and C3's host halves: the host service's runtime session routes,
answered by the REAL guest agent (lane 3's fc-guest-agent) over its
Unix-socket stand-in for vsock, reached as the remote API's api op from the
member's dashboard. Needs tmux."""

from __future__ import annotations

import asyncio
import base64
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
    BUNDLE, HOME, HOST, SESSION, FakeLife, _grant, _launch, keys,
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
    env = {**os.environ,
           "FC_GUEST_VSOCK_DIR": str(vsock),
           "FC_TMUX_SOCKET": str(tmp_path / "tmux" / "tmux.sock"),
           "FC_OUTPUT_DIR": str(dirs["output"]), "FC_TRANSCRIPT_ROOT": str(dirs["transcripts"]),
           "FC_SECRETS_DIR": str(dirs["secrets"]),
           "FC_WRITABLE_ROOTS": ":".join(str(d) for d in dirs.values()),
           "FC_RELAY_BIND": "127.0.0.1", "FC_RELAY_PORT": str(_free_port()),
           "FC_HEARTBEAT_S": "0.3", "FC_BUNDLE_ROOT": str(dirs["root"])}
    proc = subprocess.Popen([sys.executable, str(AGENT)], env=env)
    deadline = time.time() + 10
    while not (vsock / "ready").exists():
        assert proc.poll() is None, "agent exited at start"
        assert time.time() < deadline, "agent did not become ready"
        time.sleep(0.02)
    yield {"vsock": str(vsock), "transcripts": dirs["transcripts"]}
    proc.terminate()
    proc.wait(5)
    subprocess.run(["tmux", "-S", str(tmp_path / "tmux" / "tmux.sock"), "kill-server"],
                   capture_output=True)


@pytest.fixture
def host(keys, guest, tmp_path):
    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"))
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
