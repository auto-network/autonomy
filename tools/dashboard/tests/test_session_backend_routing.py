"""A microvm session's runtime routes run on its host; its record routes are
answered here (graph://11b8d0f1-4b0 §10.1, contract S; auto-bf82q, D1).

The session record carries ``backend`` and ``host_machine_pub``. A route
marked ``runtime`` in ``@remote`` goes to that host, with no target named by
the caller; every other session route is answered from the record here. The
host is played by a recording transport: what reaches it, and that nothing
else does, is the point.
"""

from __future__ import annotations

import asyncio
import functools
import json

import pytest

from tools.dashboard import remote_api, session_control_client as scc, session_presence
from tools.dashboard import tmux_route
from tools.dashboard.dao import dashboard_db
from tools.dashboard.tests import remote_loopback

HOME_PUB = "a0" * 32
HOST_PUB = "f3" * 32            # SJC-3's host service
#: The host's organization target, as fleet_machines.org_hosts names it.
ORG_HOST = {"org": "autonomy", "persona_pub": "d3" * 32, "machine_pub": HOST_PUB}
VM = "auto-test-designer"       # seeded by conftest.test_db, with a transcript
PROJECT = "autonomy"
GRANT = "grant-0001"


def sync(fn):
    """Run an async test body on its own loop, as the parity board does."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


# ── the record ─────────────────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path, monkeypatch):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    yield
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


def _row(name: str) -> None:
    dashboard_db.insert_session(tmux_name=name, session_type="container",
                                project=PROJECT, harness="claude")


def test_a_row_without_a_backend_reads_as_a_container(db):
    _row("auto-c")
    assert dashboard_db.get_session_placement("auto-c") == {
        "backend": "container", "host": None, "host_machine_pub": None, "grant_id": None,
        "host_persona_pub": None, "session_disk_id": None, "microvm_size": None}
    assert dashboard_db.get_session_placement("auto-absent") is None
    assert tmux_route.runtime_host("auto-c") is None


def test_the_record_carries_backend_host_and_grant(db):
    _row("auto-v")
    dashboard_db.set_session_placement("auto-v", backend="microvm", host="SJC-3",
                                       host_machine_pub=HOST_PUB, grant_id=GRANT,
                                       host_persona_pub="c1" * 32, session_disk_id="disk-v",
                                       size={"vcpu": 2, "mem_mib": 4096})
    assert dashboard_db.get_session_placement("auto-v") == {
        "backend": "microvm", "host": "SJC-3", "host_machine_pub": HOST_PUB,
        "grant_id": GRANT, "host_persona_pub": "c1" * 32, "session_disk_id": "disk-v",
        "microvm_size": {"vcpu": 2, "mem_mib": 4096}}
    got = dashboard_db.get_session_by_grant(GRANT)
    assert got["tmux_name"] == "auto-v" and got["backend"] == "microvm"
    assert got["host_machine_pub"] == HOST_PUB and got["project"] == PROJECT
    assert set(got) == {"tmux_name", "state", "backend", "host_machine_pub",
                        "host_persona_pub", "grant_id", "project"}
    assert got["host_persona_pub"] == "c1" * 32       # who may relay its calls (yhsbs.5)
    assert dashboard_db.get_session_by_grant("grant-other") is None
    assert dashboard_db.get_session_by_grant("") is None
    assert tmux_route.runtime_host("auto-v") == HOST_PUB
    assert tmux_route.runtime_host("auto-v:0.0") == HOST_PUB


def test_a_bad_placement_is_refused(db):
    _row("auto-x")
    with pytest.raises(ValueError):
        dashboard_db.set_session_placement("auto-x", backend="vm")
    with pytest.raises(ValueError):
        dashboard_db.set_session_placement("auto-x", backend="microvm")


def test_a_microvm_this_machine_hosts_is_not_forwarded(db):
    _row("auto-own")
    dashboard_db.set_session_placement("auto-own", backend="microvm",
                                       host_machine_pub=HOME_PUB, grant_id="g")
    assert tmux_route.runtime_host("auto-own") is None


def test_a_rule_marked_runtime_names_its_session():
    with pytest.raises(ValueError):
        remote_api.remote("fleet", runtime=True)


# ── the routes ─────────────────────────────────────────────────────────────

#: Contract S, forwarded (runtime) routes, one request each. ``{s}`` is the
#: bare session name: the caller names no machine.
FORWARDED = [
    ("send", "POST", "/api/session/send",
     {"tmux_session": "{s}", "message": "hi", "client_id": "c-1"}),
    ("send (project path)", "POST", "/api/session/{p}/{s}/send",
     {"tmux_session": "{s}", "message": "hi"}),
    ("interrupt", "POST", "/api/session/{s}/interrupt", {}),
    ("background", "POST", "/api/session/{s}/background", {}),
    ("terminal input", "POST", "/api/terminal/{s}/input", {"data": "x"}),
    ("terminal stream", "GET", "/api/terminal/{s}/stream", None),
    ("kill", "POST", "/api/terminal/{s}/kill", {}),
    ("output", "GET", "/api/session/{s}/output/share.txt", None),
    ("resources refresh (m2)", "POST", "/api/resources/{s}/refresh", {}),
    # restart and resume are refused here for a VM session until milestone
    # 2, never forwarded (auto-2uxol.6, test_microvm_relaunch_refused).
    ("worktree changes (m3)", "GET", "/api/worktrees/{s}/autonomy/changes", None),
    ("worktree merge (m3)", "POST", "/api/worktrees/{s}/autonomy/merge", {}),
    ("worktree cleanup (m3)", "POST", "/api/worktrees/{s}/cleanup", {}),
]

#: Every session-scoped @remote endpoint, by the group §10.1 puts it in.
#: A new one must be added here, deliberately, to one of the two.
RUNTIME_ENDPOINTS = {
    "api_session_send", "api_session_interrupt", "api_session_background",
    "api_terminal_stream", "api_terminal_input", "api_terminal_kill",
    "api_session_output", "api_session_upload",
    "api_resources_refresh", "api_session_restart", "api_session_resume_named",
    "api_worktree_refresh", "api_worktree_invalidate", "api_worktree_commit",
    "api_worktree_bundle", "api_worktree_changes", "api_worktree_integrated_diff",
    "api_worktree_commit_merge", "api_worktree_merge", "api_worktree_push_signed",
    "api_worktree_fetch_origin", "api_worktree_gh", "api_worktree_cherry_pick",
    "api_worktree_watch_set", "api_worktree_sync_base", "api_worktree_cleanup",
    "api_worktree_discard",
}
RECORD_ENDPOINTS = {
    "api_session_tail", "api_session_get", "api_session_uploads",
    "api_session_uploads_record", "api_session_label", "api_session_topics",
    "api_session_role", "api_session_nag", "api_session_nag_delete",
    "api_session_turn_corrections_list", "api_session_turn_correction_accept",
    "api_session_turn_correction_dismiss", "api_session_request_identity_refresh",
}


class Host:
    """The host service, as the transport reaches it: records each call and
    answers with what it was asked."""

    def __init__(self, monkeypatch):
        from tools.dashboard import fleet_machines
        from tools.dashboard import member_message_client as mmc

        self.calls: list[tuple] = []
        # The host as its organization's fold lists it: every runtime call
        # to it is a member-message call at that target, and a personal-
        # fleet call fails the test (auto-yhsbs.7).
        monkeypatch.setattr(fleet_machines, "org_hosts",
                            lambda orgs=None: [{**ORG_HOST, "machine_id": "e3" * 32}])
        monkeypatch.setattr(mmc, "request_streamed", self._request)
        monkeypatch.setattr(scc, "request_streamed", self._no_fleet)

    async def _no_fleet(self, machine, op, body=None, **_kw):
        raise AssertionError(f"a fleet call for a microvm session: {(body or {}).get('path')}")

    async def _request(self, target, op, body=None, *, timeout=15.0, request_body=None):
        assert op == "api" and target == ORG_HOST, (op, target)
        machine = target["machine_pub"]
        size = 0
        if isinstance(request_body, (bytes, bytearray)):
            size = len(request_body)
        elif request_body is not None:
            async for chunk in request_body:
                size += len(chunk)
        self.calls.append((machine, body["method"], body["path"], body.get("query", ""),
                           body.get("acting_org"), size))
        return await remote_loopback.streamed_json(
            200, {"answered_by": "host", "path": body["path"]})


@pytest.fixture
def vm(test_app, monkeypatch):
    """The seeded session, recorded as a microvm on SJC-3; the browser is
    the signed-in operator."""
    from tools.dashboard import api_auth

    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    real = api_auth.principal_from_request
    operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                     subject="operator")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda r: (
        operator if real(r).kind is api_auth.ApiPrincipalKind.COMPATIBILITY else real(r)))
    dashboard_db.set_session_placement(VM, backend="microvm", host="SJC-3",
                                       host_machine_pub=HOST_PUB, grant_id=GRANT)
    # The share rows' schema, registered for this test (as the parity board
    # does): each test's registry isolation drops it again.
    import importlib

    from tools.dashboard import session_upload_settings
    try:
        importlib.reload(session_upload_settings)
    except TypeError:
        pass
    return Host(monkeypatch)


def _fill(template: str, body):
    path = template.replace("{s}", VM).replace("{p}", PROJECT)
    if isinstance(body, dict):
        body = {k: (v.replace("{s}", VM) if isinstance(v, str) else v)
                for k, v in body.items()}
    return path, body


@pytest.mark.parametrize("feature,method,template,body", FORWARDED,
                         ids=[r[0] for r in FORWARDED])
@sync
async def test_a_runtime_route_runs_on_the_sessions_host(vm, test_app, feature, method,
                                                        template, body):
    path, body = _fill(template, body)
    status, headers, out = await remote_loopback.http(test_app, method, path, body=body)
    assert status == 200, out[:300]
    assert b'"answered_by": "host"' in out or b'"answered_by":"host"' in out
    assert len(vm.calls) == 1
    machine, sent_method, sent_path, _query, acting_org, _size = vm.calls[0]
    # A send goes as the one send route the host serves (its runtime_forward
    # keeps the client_id here first); the project path is the same handler.
    expected = "/api/session/send" if feature.startswith("send") else path.split("?")[0]
    assert (machine, sent_method, sent_path) == (HOST_PUB, method, expected)
    assert acting_org is None


@sync
async def test_an_upload_streams_its_bytes_to_the_host(vm, test_app):
    from tools.dashboard.tests.parity_sim import _raw_http

    boundary = "b0undary"
    payload = bytes(range(256)) * 2048         # 512 KiB: more than one record
    raw = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
           f"filename=\"shot.png\"\r\nContent-Type: application/octet-stream\r\n\r\n"
           ).encode() + payload + f"\r\n--{boundary}--\r\n".encode()
    status, _h, out = await _raw_http(
        test_app, "POST", f"/api/session/{VM}/upload", raw,
        {"content-type": f"multipart/form-data; boundary={boundary}"})
    assert status == 200, out[:300]
    [(machine, method, path, _q, _org, size)] = vm.calls
    assert (machine, method, path) == (HOST_PUB, "POST", f"/api/session/{VM}/upload")
    assert size == len(raw)


@sync
async def test_another_machine_reaching_the_session_here_is_sent_on(vm, test_app):
    """SJC-2's viewer addresses the session as name@Home: Home holds the
    record and enforces the rules, then the call goes on to the host."""
    caller = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="ca" * 32)
    reply = await remote_api.dispatch(
        test_app, {"method": "POST", "path": f"/api/session/{VM}/interrupt",
                   "query": "", "headers": {"content-type": "application/json"}},
        caller, None)
    record, pieces = await remote_loopback.as_relayed(reply)
    assert record["ok"], record
    body = bytearray()
    async for piece, _end in pieces:
        body += piece
    assert b"host" in body
    assert [(c[0], c[2]) for c in vm.calls] == [(HOST_PUB, f"/api/session/{VM}/interrupt")]


def _member(test_app):
    """An organization member's call reaching this machine (org hello)."""
    from tools.dashboard import session_presence

    org = session_presence.session_org(dashboard_db.get_session(VM))
    assert org, "the seeded session belongs to an organization"
    return remote_api.RemoteCaller(remote_api.ORG, machine_pub="ca" * 32,
                                   persona="pe" * 32, org=org)


async def _dispatch(test_app, caller, method, path, query="", body=None):
    raw = json.dumps(body).encode() if body is not None else None
    reply = await remote_api.dispatch(
        test_app, {"method": method, "path": path, "query": query,
                   "headers": {"content-type": "application/json"} if body is not None else {}},
        caller, remote_loopback._chunks(raw))
    record, pieces = await remote_loopback.as_relayed(reply)
    out = bytearray()
    if pieces is not None:
        async for piece, _end in pieces:
            out += piece
    return record, bytes(out)


@sync
async def test_a_members_terminal_is_forwarded_read_only(vm, test_app):
    """Note v16 §10.1: only this machine knows the caller is a member."""
    record, _out = await _dispatch(test_app, _member(test_app), "GET",
                                   f"/api/terminal/{VM}/stream", query="rows=40&cols=120")
    assert record["ok"], record
    [(machine, method, path, query, _org, _size)] = vm.calls
    assert (machine, method, path) == (HOST_PUB, "GET", f"/api/terminal/{VM}/stream")
    from urllib.parse import parse_qs
    assert parse_qs(query) == {"rows": ["40"], "cols": ["120"], "read_only": ["1"]}


@sync
async def test_a_members_terminal_input_is_refused_here(vm, test_app):
    record, out = await _dispatch(test_app, _member(test_app), "POST",
                                  f"/api/terminal/{VM}/input", body={"data": "rm -rf ~\r"})
    assert record["ok"] and record["result"]["status"] == 403, record
    assert b"read-only" in out
    assert vm.calls == []


@sync
async def test_the_operators_terminal_is_forwarded_writable(vm, test_app):
    status, _h, _out = await remote_loopback.http(test_app, "GET",
                                                  f"/api/terminal/{VM}/stream?rows=40")
    assert status == 200
    [(_m, _method, _path, query, _org, _size)] = vm.calls
    assert "read_only" not in query


@sync
async def test_an_unreadable_placement_is_refused_not_run_here(vm, test_app, monkeypatch):
    """§7: a microvm session's runtime call never runs on this machine by
    accident when its record cannot be read."""
    def broken(name):
        raise OSError("database is locked")

    monkeypatch.setattr(dashboard_db, "get_session_placement", broken)
    status, _h, out = await remote_loopback.http(
        test_app, "POST", f"/api/session/{VM}/interrupt", body={})
    assert status == 503 and json.loads(out)["refusal"] == "placement-unknown"
    assert vm.calls == []


def test_every_session_route_is_classified(test_app):
    """Each session-scoped @remote endpoint is forwarded or kept, as §10.1
    lists it; a new one fails here until it is put in a group."""
    from starlette.routing import Mount

    def walk(routes):
        for route in routes:
            inner = getattr(route, "routes", None)
            if isinstance(route, Mount) and inner is not None:
                yield from walk(inner)
            elif getattr(route, "endpoint", None) is not None:
                yield route.endpoint

    from tools.dashboard import server

    # The app's endpoints are wrapped (route_policy), which keeps the rule
    # but not the name: a rule is matched to its handler by identity.
    named = {id(remote_api.rule_of(getattr(server, n))): n
             for n in RUNTIME_ENDPOINTS | RECORD_ENDPOINTS}
    seen = {}
    for endpoint in walk(test_app.router.routes):
        rule = remote_api.rule_of(endpoint)
        if rule is not None and rule.session_field:
            seen[named.get(id(rule), f"unclassified {endpoint!r}")] = rule.runtime
    runtime = {name for name, flag in seen.items() if flag}
    record = {name for name, flag in seen.items() if not flag}
    assert runtime == RUNTIME_ENDPOINTS
    assert record == RECORD_ENDPOINTS
