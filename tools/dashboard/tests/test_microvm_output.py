"""Output, uploads and share for a microvm session, Home's side (design §2
rows 9 and 22, §10.1; auto-hcddq). The host's routes have Home's own shapes:
GET /api/session/{s}/output/{path} (raw bytes; 413 too-large) and POST
/api/session/{s}/upload (Home's upload reply, in-guest path).

* graph share and the uploads record pull the file from the host into the
  run directory here, so the tile outlives the VM; the output route serves
  that copy, and forwards anything else to the host.
* A file Home delivers (an /api/upload naming the session, a screenshot) is
  pushed into the guest's .uploads through the host's upload route, and the
  agent reads the in-guest path the host answers.
"""

from __future__ import annotations

import asyncio
import functools
import json

import pytest

from tools.dashboard import remote_api, server, session_presence
from tools.dashboard import session_control_client as scc
from tools.dashboard.dao import dashboard_db
from tools.dashboard.tests import remote_loopback

HOME_PUB = "a0" * 32
HOST_PUB = "f3" * 32


#: The host as its organization's fold lists it (auto-yhsbs.7): every call
#: to it is in the organization's scope.
ORG_HOST = {"org": "autonomy", "persona_pub": "d3" * 32, "machine_pub": HOST_PUB}


@pytest.fixture(autouse=True)
def _org_host(monkeypatch):
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(fleet_machines, "org_hosts",
                        lambda orgs=None: [{**ORG_HOST, "machine_id": "e3" * 32}])
VM = "auto-test-designer"       # seeded by conftest.test_db


def sync(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


async def _raw(status: int, content: bytes, media_type="application/octet-stream"):
    from starlette.responses import Response

    reply = remote_api._StreamedResponse(
        Response(content=content, status_code=status, media_type=media_type),
        {"type": "http"}, None)
    refused = await reply.start()
    return await remote_loopback.as_relayed(refused if refused is not None else reply)


class Host:
    """The host service's output and upload routes, as the transport reaches them."""

    def __init__(self, monkeypatch):
        self.files: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []
        self.uploads: list[bytes] = []
        self.too_large: set[str] = set()
        # The host is reached in its organization (auto-yhsbs.7): the
        # member-message transport, at its organization target.
        from tools.dashboard import member_message_client as mmc

        monkeypatch.setattr(mmc, "request_streamed", self._request)

    async def _request(self, machine, op, body=None, *, timeout=15.0, request_body=None):
        assert (machine, op) == (ORG_HOST, "api")
        method, path = body["method"], body["path"]
        self.calls.append((method, path))
        prefix = f"/api/session/{VM}/output/"
        if method == "GET" and path.startswith(prefix):
            rel = path[len(prefix):]
            if rel in self.too_large:
                return await remote_loopback.streamed_json(
                    413, {"error": "over 64 MiB", "refusal": "too-large", "size": 70 << 20})
            if rel not in self.files:
                return await remote_loopback.streamed_json(404, {"error": "file not found"})
            return await _raw(200, self.files[rel])
        if method == "POST" and path == f"/api/session/{VM}/upload":
            raw = bytearray()
            if isinstance(request_body, (bytes, bytearray)):
                raw += request_body
            elif request_body is not None:
                async for chunk in request_body:
                    raw += chunk
            self.uploads.append(bytes(raw))
            guest = "/workspace/output/.uploads/screenshot.png"
            return await remote_loopback.streamed_json(200, {
                "ok": True, "files": [{"path": guest, "host_path": guest,
                                       "filename": "screenshot.png",
                                       "rel_path": ".uploads/screenshot.png",
                                       "mime": "image/png", "size": 4}],
                "path": guest, "host_path": guest, "filename": "screenshot.png"})
        raise AssertionError((method, path))


@pytest.fixture
def vm(test_app, monkeypatch, tmp_path):
    from tools.dashboard import api_auth

    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    real = api_auth.principal_from_request
    operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                     subject="operator")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda r: (
        operator if real(r).kind is api_auth.ApiPrincipalKind.COMPATIBILITY else real(r)))
    monkeypatch.setattr(server, "authenticate_session_request",
                        lambda request: ((VM, "autonomy"), None))
    run_dir = server.AGENT_RUNS_DIR / f"{VM}-20261120-035000"
    run_dir.mkdir(parents=True, exist_ok=True)
    dashboard_db.set_session_placement(VM, backend="microvm", host="SJC-3",
                                       host_machine_pub=HOST_PUB, grant_id="grant-1",
        host_persona_pub=ORG_HOST["persona_pub"])
    host = Host(monkeypatch)
    host.run_dir = run_dir
    return host


def _http(app, method, path, body=None):
    return remote_loopback.http(app, method, path, body=body)


@sync
async def test_a_shared_file_is_pulled_into_the_run_directory_here(vm, test_app):
    vm.files["shot.png"] = b"\x89PNG-bytes"
    status, _h, out = await _http(test_app, "POST", "/api/session/share", {
        "rel_path": "shot.png", "filename": "shot.png", "mime": "image/png", "size": 10})
    assert status == 201, out[:300]
    assert (vm.run_dir / "shot.png").read_bytes() == b"\x89PNG-bytes"
    # The tile is served from that copy, with no call to the host.
    vm.calls.clear()
    status, _h, out = await _http(test_app, "GET", f"/api/session/{VM}/output/shot.png")
    assert status == 200 and out == b"\x89PNG-bytes"
    assert vm.calls == []
    assert not list(vm.run_dir.glob(".*.part"))


@sync
async def test_a_share_the_host_refuses_records_no_tile(vm, test_app, monkeypatch):
    added = []
    monkeypatch.setattr(server.graph_ops, "add_setting", lambda *a, **k: added.append(a))
    vm.too_large.add("huge.bin")
    status, _h, out = await _http(test_app, "POST", "/api/session/share", {
        "rel_path": "huge.bin", "filename": "huge.bin", "mime": "", "size": 1})
    assert status == 413 and json.loads(out)["refusal"] == "too-large"
    status, _h, out = await _http(test_app, "POST", "/api/session/share", {
        "rel_path": "gone.txt", "filename": "gone.txt", "mime": "", "size": 1})
    assert status == 404
    assert added == [] and not (vm.run_dir / "huge.bin").exists()


@sync
async def test_another_output_file_is_read_from_the_host_on_demand(vm, test_app):
    vm.files["decision.json"] = b'{"status":"done"}'
    status, _h, out = await _http(test_app, "GET", f"/api/session/{VM}/output/decision.json")
    assert status == 200 and out == b'{"status":"done"}'
    assert vm.calls == [("GET", f"/api/session/{VM}/output/decision.json")]
    assert not (vm.run_dir / "decision.json").exists()       # read, not kept


@sync
async def test_an_upload_tile_is_recorded_from_the_guest_s_file(vm, test_app):
    vm.files[".uploads/notes.txt"] = b"hello"
    status, _h, out = await _http(test_app, "POST", f"/api/session/{VM}/uploads", {
        "uploads": [{"filename": "notes.txt", "rel_path": ".uploads/notes.txt",
                     "mime": "text/plain", "size": 5}]})
    assert status == 201, out[:300]
    assert (vm.run_dir / ".uploads" / "notes.txt").read_bytes() == b"hello"
    status, _h, out = await _http(test_app, "POST", f"/api/session/{VM}/uploads", {
        "uploads": [{"filename": "x", "rel_path": ".uploads/missing.txt", "size": 1}]})
    assert status == 404 and json.loads(out)["missing"] == [".uploads/missing.txt"]


@sync
async def test_a_delivered_file_is_pushed_into_the_guest_s_uploads(vm, tmp_path):
    src = tmp_path / "screenshot.png"
    src.write_bytes(b"\x89PNG")
    path = await server._deliver_file(VM, str(src), "/tmp/screenshot.png", data=src.read_bytes())
    assert path == "/workspace/output/.uploads/screenshot.png"
    (body,) = vm.uploads
    assert b'name="file"; filename="screenshot.png"' in body and b"\x89PNG" in body


@sync
async def test_a_container_session_still_gets_docker_cp(test_app, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(server, "_deliver_file_to_session",
                        lambda name, path, dest=None, **_kw: calls.append((name, path, dest)) or "/tmp/x")
    src = tmp_path / "x"
    src.write_bytes(b"x")
    assert await server._deliver_file(VM, str(src), data=b"") == "/tmp/x"
    assert calls == [(VM, str(src), None)]
