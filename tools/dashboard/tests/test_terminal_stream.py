"""The terminal over plain HTTP (terminal_stream): an event stream out, input
posts in, the same two routes for a session here and on another machine
(operator, 2026-10-04), read-only for an organization member.

The parity simulator runs both ends; a real pseudo-terminal runs ``cat`` in
place of ``tmux attach``, so typed bytes come back as output exactly as a
terminal echoes them.
"""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

from tools.dashboard import remote_api, terminal_stream
from tools.dashboard.tests.parity_sim import SESSION, ParitySim


@pytest.fixture
def sim(test_app, monkeypatch):
    sim = ParitySim(test_app, monkeypatch).install()
    argvs = []

    def fake_argv(tmux_name, read_only):
        argvs.append((tmux_name, read_only))
        return ["cat"]

    monkeypatch.setattr(terminal_stream, "attach_argv", fake_argv)
    sim.argvs = argvs
    yield sim
    for att in list(terminal_stream.ATTACHMENTS.values()):
        terminal_stream.close(att)


async def _read_until(stream, needle: bytes) -> bytes:
    seen = b""
    while needle not in seen:
        got = await stream.event()
        assert got is not None, f"stream ended before {needle!r}; saw {seen!r}"
        name, data = got
        if name == "data":
            seen += base64.b64decode(data)
    return seen


#: How a viewer names the session: the bare name here; on another machine
#: either the explicit target or the name@machine address the viewer uses.
FORMS = {"local": ("local", "{n}", "{m}"), "remote": ("remote", "{n}", "{m}"),
         "address": ("remote", "{s}", "")}


async def _session(sim, form: str):
    where, who, target = FORMS[form]
    stream = await sim.open_stream(
        f"/api/terminal/{who}/stream?rows=24&cols=80&{target}", where)
    assert stream.status == 200
    name, data = await stream.event()
    assert name == "attached"
    info = json.loads(data)
    sent = await sim.call("POST", f"/api/terminal/{who}/input?{target}", where,
                          body={"id": info["id"], "data": f"hello from {form}\n"})
    assert sent.status == 200, sent
    echoed = await _read_until(stream, f"hello from {form}".encode())
    return stream, info, echoed


@pytest.mark.parametrize("where", ["local", "remote", "address"])
def test_typing_comes_back_through_the_stream(sim, where):
    async def go():
        calls_before = len(sim.calls)
        stream, info, echoed = await _session(sim, where)
        assert info["read_only"] is False
        assert f"hello from {where}".encode() in echoed
        if where != "local":
            crossed = [c for c in sim.calls[calls_before:] if c[3].startswith("/api/terminal/")]
            assert {c[2] for c in crossed} == {"GET", "POST"}, "both legs went to SJC"
        assert info["id"] in terminal_stream.ATTACHMENTS
        await stream.close()
        for _ in range(50):
            if info["id"] not in terminal_stream.ATTACHMENTS:
                break
            await asyncio.sleep(0.02)
        assert info["id"] not in terminal_stream.ATTACHMENTS, "closing the stream detaches"

    asyncio.run(go())
    assert sim.argvs == [(SESSION, False)]


def test_resize_and_unknown_attachment(sim):
    async def go():
        stream, info, _ = await _session(sim, "remote")
        resized = await sim.call("POST", "/api/terminal/{n}/input?{m}", "remote",
                                 body={"id": info["id"], "rows": 50, "cols": 132})
        assert resized.status == 200
        wrong = await sim.call("POST", "/api/terminal/{n}/input?{m}", "remote",
                               body={"id": "0" * 32, "data": "x"})
        assert wrong.status == 404
        await stream.close()

    asyncio.run(go())


def test_a_missing_session_is_404(sim):
    async def go():
        got = await sim.call("GET", "/api/terminal/{n}/stream?{m}", "remote",
                             name="auto-no-such-session")
        assert got.status == 404

    asyncio.run(go())


def test_an_organization_members_terminal_is_read_only(sim):
    """Decision graph://7b5284be-483: tmux attach -r, and input refused."""
    async def go():
        att = terminal_stream.open_attachment(SESSION, 24, 80, read_only=True, argv=["cat"])
        refused = await sim.call("POST", "/api/terminal/{n}/input", "local",
                                 body={"id": att.id, "data": "rm -rf /\n"})
        assert refused.status == 403
        assert (await sim.call("POST", "/api/terminal/{n}/input", "local",
                               body={"id": att.id, "rows": 30, "cols": 90})).status == 200
        terminal_stream.close(att)

    asyncio.run(go())


def test_read_only_follows_the_caller():
    from tools.dashboard import server

    org = remote_api.RemoteCaller(remote_api.ORG, machine_pub="m", persona="p", org="anchore")
    fleet = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="m")

    class R:
        def __init__(self, caller):
            self.scope = {remote_api.SCOPE_KEY: caller} if caller else {}

    assert server._terminal_read_only(R(org)) is True
    assert server._terminal_read_only(R(fleet)) is False
    assert server._terminal_read_only(R(None)) is False


def test_the_attach_command_is_read_only_for_read_only(monkeypatch):
    from tools.dashboard import tmux_route

    monkeypatch.setattr(tmux_route, "argv", lambda target, *args: ["tmux", *args])
    assert terminal_stream.attach_argv("auto-x", True) == [
        "tmux", "attach-session", "-t", "=auto-x", "-r"]
    assert terminal_stream.attach_argv("auto-x", False) == [
        "tmux", "attach-session", "-t", "=auto-x"]


def test_a_terminal_needs_operator_authority_here(monkeypatch):
    """Never an agent's bearer: a tmux client can reach a host shell. A remote
    caller was authorized before forwarding and is not asked again."""
    from starlette.responses import JSONResponse

    from tools.dashboard import api_auth, server

    asked = []

    def refuse(request):
        asked.append(request)
        return JSONResponse({"error": "global operator authority required"}, status_code=403)

    monkeypatch.setattr(api_auth, "require_global_api_authority", refuse)

    class R:
        def __init__(self, caller=None):
            self.scope = {remote_api.SCOPE_KEY: caller} if caller else {}

    assert server._terminal_refused(R()).status_code == 403
    fleet = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="m")
    assert server._terminal_refused(R(fleet)) is None
    assert len(asked) == 1


def test_only_the_owner_may_upload_into_an_org_session(monkeypatch):
    """Review of 0003 (auto-0925-123637): another member of the runner's org
    must not drop files into a session they did not launch."""
    from starlette.requests import Request

    from tools.dashboard import server, session_presence
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setattr(dashboard_db, "get_session",
                        lambda name: {"tmux_name": name, "owner_persona": "owner-pub"})
    monkeypatch.setattr(session_presence, "session_org", lambda row: "anchore")
    rule = remote_api.rule_of(server.api_session_upload)
    assert rule.session_field

    def caller(persona):
        return remote_api.RemoteCaller(remote_api.ORG, machine_pub="m", persona=persona,
                                       org="anchore")

    request = Request({"type": "http", "method": "POST", "headers": [],
                       "path": "/api/session/auto-x/upload",
                       "path_params": {"tmux_name": "auto-x"}})
    refused = asyncio.run(remote_api.enforce(rule, request, caller("someone-else")))
    assert refused is not None and refused.status_code == 403
    assert json.loads(refused.body)["refusal"] == remote_api.NOT_OWNER
    assert asyncio.run(remote_api.enforce(rule, request, caller("owner-pub"))) is None


def test_numbered_input_is_typed_once_and_in_order():
    """Several posts in flight arrive in any order and may be retried; each
    batch is typed exactly once, in order."""
    import os
    import time

    async def go():
        att = terminal_stream.open_attachment(SESSION, 24, 80, read_only=False,
                                              argv=["sh", "-c", "stty -echo; cat"])
        time.sleep(0.2)
        try:
            assert await terminal_stream.write_numbered(att, 1, b"B") == "held"
            assert await terminal_stream.write_numbered(att, 0, b"A") == "typed"
            assert await terminal_stream.write_numbered(att, 0, b"A") == "duplicate"
            assert await terminal_stream.write_numbered(att, 1, b"B") == "duplicate"
            assert await terminal_stream.write_numbered(att, 2, b"C\n") == "typed"
            out, deadline = b"", time.time() + 5
            while b"ABC" not in out and time.time() < deadline:
                try:
                    out += os.read(att.master_fd, 4096)
                except BlockingIOError:
                    await asyncio.sleep(0.02)
            assert b"ABC" in out and out.count(b"A") == 1, out
            with pytest.raises(ValueError):
                await terminal_stream.write_numbered(att, 3 + terminal_stream.MAX_EARLY + 1, b"x")
        finally:
            terminal_stream.close(att)

    asyncio.run(go())


def test_a_held_batch_whose_write_fails_is_kept_and_retried(monkeypatch):
    """Review of 0007: batch 1 held, batch 0 typed, the write of batch 1
    raises -- batch 0 still answers "typed", batch 1 stays held, and the next
    call types it."""
    real_write = terminal_stream.write
    fail = {"B": True}

    async def flaky(att, data, **kw):
        if data == b"B" and fail["B"]:
            fail["B"] = False
            raise OSError("pty full")
        return await real_write(att, data, **kw)

    monkeypatch.setattr(terminal_stream, "write", flaky)

    async def go():
        att = terminal_stream.open_attachment(SESSION, 24, 80, read_only=False,
                                              argv=["sh", "-c", "stty -echo; cat"])
        try:
            assert await terminal_stream.write_numbered(att, 1, b"B") == "held"
            assert await terminal_stream.write_numbered(att, 0, b"A") == "typed"
            assert att.next_seq == 1 and 1 in att.early, "B kept after its failed write"
            assert await terminal_stream.write_numbered(att, 1, b"B") == "duplicate"
            assert att.next_seq == 2 and not att.early, "the retry typed it"
        finally:
            terminal_stream.close(att)

    asyncio.run(go())
