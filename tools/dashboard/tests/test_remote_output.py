"""Remote output files (graph://7eb29bc8-31a §9.2, graph://9642ab99-bae T5a):
``GET /api/session/<name>@<machine>/output/<path>`` runs the SAME route on
that machine through the remote API, so the file is resolved there with the
route's own containment and arrives here streamed, as it is read. Both ends
are the real dashboard app; only the transport between them is in process
(remote_loopback)."""

from __future__ import annotations

import asyncio
import os

import pytest

from tools.dashboard import api_auth, server
from tools.dashboard import session_control_client as scc
from tools.dashboard import session_presence
from tools.dashboard.tests import remote_loopback as loop

PEER = "a1" * 32
BIG = os.urandom(2 * 1024 * 1024 + 7)


@pytest.fixture
def runs(tmp_path, monkeypatch):
    runs = tmp_path / "agent-runs"
    run = runs / "auto-1-20260928-100000"
    run.mkdir(parents=True)
    (run / "proof.txt").write_text("proof")
    (run / "big.bin").write_bytes(BIG)
    monkeypatch.setattr(server, "AGENT_RUNS_DIR", runs)
    monkeypatch.setattr(server, "HOST_UPLOADS_DIR", tmp_path / "host-uploads")
    monkeypatch.setattr(session_presence, "local_machine", lambda: None)
    monkeypatch.setattr(scc, "resolve_machine",
                        lambda name, **_: PEER if name in ("sjc-2", PEER) else None)
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    calls = []
    loop.install(monkeypatch, server.app, calls=calls)
    return calls


def _get(path):
    return asyncio.run(loop.http(server.app, "GET", path))


def test_a_remote_file_arrives_streamed_from_the_same_route(runs):
    status, _headers, body = _get("/api/session/auto-1@sjc-2/output/proof.txt")
    assert (status, body) == (200, b"proof")
    assert runs == [("fleet", PEER, "GET", "/api/session/auto-1/output/proof.txt")]


def test_a_large_remote_file_arrives_intact(runs):
    status, _headers, body = _get("/api/session/auto-1@sjc-2/output/big.bin")
    assert status == 200 and body == BIG


@pytest.mark.parametrize("path,status", [
    ("/api/session/auto-1@sjc-2/output/missing.txt", 404),
    ("/api/session/auto-9@sjc-2/output/proof.txt", 404),
])
def test_the_far_routes_own_refusals_come_back(runs, path, status):
    assert _get(path)[0] == status


def test_a_remote_file_needs_authority_before_anything_is_sent(runs, monkeypatch):
    from starlette.responses import JSONResponse

    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({}, status_code=403))
    assert _get("/api/session/auto-1@sjc-2/output/proof.txt")[0] == 403
    assert runs == []
