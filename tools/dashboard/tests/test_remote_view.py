"""Watching a remote session in Home's viewer (graph://7eb29bc8-31a §9.6,
bead auto-fd68i, graph://9642ab99-bae T5a): the tail of ``<name>@<machine>``
runs the same route on the far machine through the remote API with the
viewer's query, and comes back addressed to the Home address, with what only
Home knows (the machine's display name, whether it answered, whether new
entries arrive over its subscription)."""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.responses import JSONResponse

from starlette.applications import Starlette
from starlette.routing import Route

from tools.dashboard import api_auth, remote_api, remote_view, server
from tools.dashboard import session_control_client as scc
from tools.dashboard import session_presence
from tools.dashboard.tests import remote_loopback as loop

PEER = "a1" * 32
ADDRESS = "auto-9@sjc-2"


def test_rewrite_identity_names_the_home_address():
    data = {"session_id": "auto-9", "tmux_session": "auto-9", "tmux_name": "auto-9",
            "entries": [{"type": "viewer_attachment", "session": "auto-9"},
                        {"type": "assistant"}]}
    out = remote_view.rewrite_identity(data, ADDRESS)
    assert out["session_id"] == out["tmux_session"] == out["tmux_name"] == ADDRESS
    assert out["entries"][0]["session"] == ADDRESS
    assert "session" not in out["entries"][1]


# ── Home: the viewer's tail, through the remote API ─────────────────────────


@pytest.fixture
def far(monkeypatch):
    """The far machine PEER answering the tail route; returns what it saw."""
    seen = {}

    @remote_api.remote("fleet", "org", session_field="session_id")
    async def tail(request):
        seen.setdefault("calls", []).append(
            (dict(request.path_params), dict(request.query_params)))
        if request.path_params["session_id"] != "auto-9":
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(seen.get("reply") or {
            "session_id": "auto-9", "entries": [], "chain": ["s1"], "offset": 42})

    class Subscriptions:
        def connected(self, machine_pub):
            return machine_pub == PEER

    from tools.dashboard import fleet_machines

    app = Starlette(routes=[Route("/api/session/{project}/{session_id}/tail", tail)])
    monkeypatch.setattr(scc, "resolve_machine",
                        lambda name, **_: PEER if name in ("sjc-2", PEER) else None)
    monkeypatch.setattr(session_presence, "local_machine", lambda: None)
    monkeypatch.setattr(fleet_machines, "label_for", lambda pub: "sjc-2")
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda r: None)
    monkeypatch.setattr(server, "_remote_subscriptions", Subscriptions())
    loop.install(monkeypatch, app)
    return seen


def _tail(path):
    status, _headers, raw = asyncio.run(loop.http(server.app, "GET", path))
    return status, json.loads(raw)


def test_the_viewers_tail_runs_there_with_its_query_and_is_rewritten(far):
    status, body = _tail(f"/api/session/p/{ADDRESS}/tail?tail_entries=100")
    assert status == 200
    assert far["calls"] == [({"project": "p", "session_id": "auto-9"},
                             {"tail_entries": "100"})]
    # Opened by display name, named by key -- as forwarded events name it
    # (auto-37b1t).
    assert body["session_id"] == body["machine_address"] == f"auto-9@{PEER}"
    assert (body["machine"], body["machine_pub"]) == ("sjc-2", PEER)   # display, key
    assert body["live_updates"] is True     # new entries arrive over the subscription
    assert (body["chain"], body["offset"]) == (["s1"], 42)


def test_a_large_tail_arrives_whole(far):
    far["reply"] = {"session_id": "auto-9", "entries": [{"x": "y" * 600_000}]}
    status, body = _tail(f"/api/session/p/{ADDRESS}/tail?tail_entries=100")
    assert status == 200 and len(body["entries"][0]["x"]) == 600_000


def test_a_missing_remote_session_is_404(far):
    status, body = _tail("/api/session/p/auto-8@sjc-2/tail")
    assert (status, body["refusal"]) == (404, scc.NO_SUCH_SESSION)


def test_an_unreachable_machine_reads_as_unreachable_not_as_an_error(far, monkeypatch):
    loop.refusing(monkeypatch, {"v": 1, "ok": False, "refusal": "destination-slot-absent",
                                "at": "local"})
    monkeypatch.setattr(remote_view, "unreachable_since", lambda machine: 123.0)
    status, body = _tail(f"/api/session/p/{ADDRESS}/tail")
    assert status == 200 and body["machine_reachable"] is False
    assert body["machine_unreachable"] == {"machine": "sjc-2", "since": 123.0}


def test_a_timeout_keeps_the_view_and_says_so(far, monkeypatch):
    loop.refusing(monkeypatch, {"v": 1, "ok": False, "refusal": "reply-timeout", "at": "local"})
    status, body = _tail(f"/api/session/p/{ADDRESS}/tail")
    assert status == 200 and body["machine_timed_out"]["reason"] == "reply-timeout"
    assert "is_live" not in body


def test_a_machine_without_remote_sessions_enabled_says_so_in_the_viewer(far, monkeypatch):
    loop.refusing(monkeypatch, {"v": 1, "ok": False, "refusal": "session-control-not-granted",
                                "detail": "scope", "at": "peer"})
    status, body = _tail(f"/api/session/p/{ADDRESS}/tail")
    assert status == 200 and body["machine_not_enabled"] == {
        "machine": "sjc-2", "reason": "session-control-not-granted",
        "detail": "scope", "at": "peer"}
    assert "machine_unreachable" not in body


def test_the_viewers_tail_needs_global_authority(far, monkeypatch):
    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda r: JSONResponse({}, status_code=403))
    status, _body = _tail(f"/api/session/p/{ADDRESS}/tail")
    assert status == 403 and "calls" not in far


# ── Home: the viewer's page ─────────────────────────────────────────────────


class _Req:
    def __init__(self, path_params, query=None):
        self.path_params = path_params
        self.query_params = query or {}


def test_the_viewer_page_redirects_a_remote_address_to_its_project(monkeypatch):
    from tools.dashboard import session_presence

    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setattr(scc, "resolve_machine", lambda name: PEER)
    monkeypatch.setattr(session_presence, "read_presence", lambda: [{
        "tmux_name": "auto-9", "machine_pub": PEER, "project": "autonomy-developer-opus",
        "machine": "sjc-2", "local": False}])
    response = asyncio.run(server.page_session_view_by_name(_Req({"session_id": ADDRESS})))
    assert response.status_code == 302
    assert response.headers["location"] == f"/session/autonomy-developer-opus/auto-9@{PEER}"


def test_the_viewer_page_turns_a_display_name_address_into_the_key(monkeypatch):
    """/session/<project>/<name>@<display name> would store the viewer under
    a key no forwarded event reaches (auto-37b1t)."""
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setattr(server, "_load_template", lambda name: "<html></html>")
    monkeypatch.setattr(scc, "resolve_machine",
                        lambda name: PEER if name in ("sjc-2", PEER) else None)
    typed = asyncio.run(server.page_session_view(_Req({"project": "p", "session_id": ADDRESS})))
    assert typed.status_code == 302
    assert typed.headers["location"] == f"/session/p/auto-9@{PEER}"
    keyed = asyncio.run(server.page_session_view(
        _Req({"project": "p", "session_id": f"auto-9@{PEER}"})))
    assert keyed.status_code == 200
    unknown = asyncio.run(server.page_session_view(
        _Req({"project": "p", "session_id": "auto-9@nowhere"})))
    assert unknown.status_code == 200
    local = asyncio.run(server.page_session_view(_Req({"project": "p", "session_id": "auto-9"})))
    assert local.status_code == 200


# ── a bare name that lives on another machine (CrossTalk sender links) ─────


def _presence(monkeypatch, rows, live=()):
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setattr(server, "_load_template", lambda name: "<html></html>")
    monkeypatch.setattr(session_presence, "read_presence", lambda: rows)
    monkeypatch.setattr(server.dashboard_db, "is_session_live", lambda name: name in live)


def _row(name, machine_pub, *, local=False, project="autonomy-developer"):
    return {"tmux_name": name, "machine_pub": machine_pub, "project": project,
            "machine": "sjc", "local": local}


def test_a_bare_name_live_on_one_other_machine_redirects_there(monkeypatch):
    """A CrossTalk envelope names a same-machine peer by its bare name; opened
    on Home, /session/<name> must reach it at <name>@<machine>."""
    _presence(monkeypatch, [_row("host-1003-184330", PEER)])
    by_name = asyncio.run(server.page_session_view_by_name(
        _Req({"session_id": "host-1003-184330"})))
    assert by_name.status_code == 302
    assert by_name.headers["location"] == f"/session/autonomy-developer/host-1003-184330@{PEER}"
    with_project = asyncio.run(server.page_session_view(
        _Req({"project": "autonomy-developer", "session_id": "auto-1026-155016"},
             {"tmux": "auto-1026-155016"})))
    assert with_project.status_code == 200  # no presence row for it: left alone
    _presence(monkeypatch, [_row("auto-1026-155016", PEER)])
    with_project = asyncio.run(server.page_session_view(
        _Req({"project": "autonomy-developer", "session_id": "auto-1026-155016"},
             {"tmux": "auto-1026-155016"})))
    assert with_project.status_code == 302
    assert with_project.headers["location"] == (
        f"/session/autonomy-developer/auto-1026-155016@{PEER}?tmux=auto-1026-155016%40{PEER}")


def test_a_local_or_ambiguous_bare_name_is_not_redirected(monkeypatch):
    other = "b2" * 32
    for rows, live in (
        ([_row("auto-9", PEER)], {"auto-9"}),                          # live here
        ([_row("auto-9", PEER), _row("auto-9", "c3" * 32, local=True)], ()),  # here too
        ([_row("auto-9", PEER), _row("auto-9", other)], ()),           # two machines
        ([_row("auto-9", PEER, project="")], ()),                      # no project known
    ):
        _presence(monkeypatch, rows, live)
        response = asyncio.run(server.page_session_view(
            _Req({"project": "p", "session_id": "auto-9"})))
        assert response.status_code == 200, (rows, live)


def test_an_ended_remote_address_falls_back_to_the_name(monkeypatch):
    """/session/<name>@<machine> for a session no longer live there still
    opens it from the replicated graph, as the bare name does (2026-11-27)."""
    from tools.graph import ops as graph_ops

    _presence(monkeypatch, [])
    monkeypatch.setattr(scc, "resolve_machine", lambda name: PEER)
    monkeypatch.setattr(server.dashboard_db, "get_session", lambda name: None)
    seen = []

    def get_session(name, org=None):
        seen.append(name)
        return {"metadata": {"project": "autonomy-developer"}} if name == "auto-old" else None

    monkeypatch.setattr(graph_ops, "get_session", get_session)
    response = asyncio.run(server.page_session_view_by_name(
        _Req({"session_id": "auto-old@sjc-2"})))
    assert response.status_code == 302
    assert response.headers["location"] == "/session/autonomy-developer/auto-old"
    assert seen == ["auto-old"]


class _OutputReq(_Req):
    def __init__(self, path_params, query=""):
        super().__init__(path_params)
        self.url = type("U", (), {"query": query})()


def test_a_bare_output_link_for_a_session_elsewhere_redirects_there(monkeypatch):
    """/api/session/<name>/output/<path> opened on Home for a session live
    only on SJC reaches SJC's file, as /session/<name> does (2026-11-27)."""
    handler = server.api_session_output.__wrapped__
    monkeypatch.setattr(server, "_session_hidden_cross_org", lambda request, row: False)
    monkeypatch.setattr(server.dashboard_db, "get_session", lambda name: None)
    monkeypatch.setattr(server, "_resolve_session_output", lambda name, rel: None)
    _presence(monkeypatch, [_row("auto-9", PEER)])
    response = asyncio.run(handler(_OutputReq(
        {"tmux_name": "auto-9", "path": "plan/My report.md"}, "v=1")))
    assert response.status_code == 302
    assert response.headers["location"] == (
        f"/api/session/auto-9@{PEER}/output/plan/My%20report.md?v=1")
    # Live here, or nowhere else: the plain 404 stands.
    for rows in ([_row("auto-9", PEER, local=True)], []):
        _presence(monkeypatch, rows)
        response = asyncio.run(handler(_OutputReq({"tmux_name": "auto-9", "path": "a.md"})))
        assert response.status_code == 404
