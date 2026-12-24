"""A microvm session's runtime routes run on its host; its record routes are
answered here (graph://11b8d0f1-4b0 §10.1, contract S; auto-bf82q, D1).

The session record carries ``backend`` and ``host_machine_pub``. Which route
goes to the host and which is answered here is checked row by row on the
parity board's microVM column (test_session_parity, auto-6r4x0). This file
keeps the record's own tests and the behaviour the board does not cover,
against the simulator's REAL host service (parity_sim.install_host): an
upload's bytes stream to the host, another machine's call is sent on, a
member's terminal is read-only, and an unreadable record is refused.
"""

from __future__ import annotations

import asyncio
import functools
import json

import pytest

from tools.dashboard import remote_api, session_presence
from tools.dashboard import tmux_route
from tools.dashboard.dao import dashboard_db
from tools.dashboard.tests import remote_loopback

HOME_PUB = "a0" * 32
HOST_PUB = "f3" * 32            # SJC-3's host service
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


# ── the routes, against the simulated host (parity_sim.install_host) ───────


@pytest.fixture
def vm(test_app, monkeypatch, tmp_path):
    """The seeded session recorded as a microvm on the simulator's host
    service (its real routes and guest agent); the browser is the signed-in
    operator."""
    import importlib

    from tools.dashboard import session_upload_settings
    from tools.dashboard.tests.parity_sim import ParitySim, install_host

    try:
        importlib.reload(session_upload_settings)
    except TypeError:
        pass
    sim = ParitySim(test_app, monkeypatch).install()
    host = install_host(sim, monkeypatch, tmp_path)
    sim.vm(True)
    try:
        yield host
    finally:
        host.close()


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
    [(method, path, _query, size)] = vm.calls
    assert (method, path) == ("POST", f"/api/session/{VM}/upload")
    assert size == len(raw)
    assert json.loads(out)["files"][0]["size"] == len(payload)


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
    assert json.loads(body).get("ok") is True, body
    assert [(c[0], c[1]) for c in vm.calls] == [("POST", f"/api/session/{VM}/interrupt")]


def _member(test_app, *, owns=True):
    """An organization member's call reaching this machine (org hello); the
    session was started for them, unless it is not theirs."""
    from tools.dashboard import session_presence

    org = session_presence.session_org(dashboard_db.get_session(VM))
    assert org, "the seeded session belongs to an organization"
    if owns:
        dashboard_db.set_launch_provenance(VM, launched_by="persona:x", home_machine="ca" * 32,
                                           launch_op_id="op", owner_persona="pe" * 32)
    return remote_api.RemoteCaller(remote_api.ORG, machine_pub="ca" * 32,
                                   persona="pe" * 32, org=org)


async def _dispatch(test_app, caller, method, path, query="", body=None, read=True):
    raw = json.dumps(body).encode() if body is not None else None
    reply = await remote_api.dispatch(
        test_app, {"method": method, "path": path, "query": query,
                   "headers": {"content-type": "application/json"} if body is not None else {}},
        caller, remote_loopback._chunks(raw))
    record, pieces = await remote_loopback.as_relayed(reply)
    out = bytearray()
    if pieces is not None:
        if not read:                       # a stream: the record is enough
            await pieces.cancel()
            return record, b""
        async for piece, _end in pieces:
            out += piece
    return record, bytes(out)


@sync
async def test_a_members_terminal_is_forwarded_read_only(vm, test_app):
    """Note v16 §10.1: only this machine knows the caller is a member."""
    record, _out = await _dispatch(test_app, _member(test_app), "GET",
                                   f"/api/terminal/{VM}/stream", query="rows=40&cols=120",
                                   read=False)
    assert record["ok"], record
    [(method, path, query, _size)] = vm.calls
    assert (method, path) == ("GET", f"/api/terminal/{VM}/stream")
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
async def test_a_terminal_of_another_persons_session_is_not_opened(vm, test_app):
    for method, path, body in (("GET", "stream", None), ("POST", "input", {"rows": 40, "cols": 120})):
        record, _out = await _dispatch(test_app, _member(test_app, owns=False), method, f"/api/terminal/{VM}/{path}", body=body)
        assert record["result"]["status"] in (403, 404), record
    assert vm.calls == []


@sync
async def test_the_operators_terminal_is_forwarded_writable(vm, test_app):
    from tools.dashboard.tests.parity_sim import Stream

    stream = await Stream.open(test_app, f"/api/terminal/{VM}/stream?rows=40")
    try:
        assert stream.status == 200
    finally:
        await stream.close()
    [(_method, _path, query, _size)] = vm.calls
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


@sync
async def test_a_vm_sessions_merge_runs_here_through_its_host(vm, test_app, monkeypatch):
    """auto-smc8m: the merge of a VM session is this dashboard's (the guest's
    commits imported into the managed clone, then the existing merge), not a
    forward of /merge to the host, which serves none."""
    from tools.dashboard import microvm_worktrees, server

    merged = []

    async def merge(session, repo, host):
        merged.append((session, repo, host))
        return {"commit": "c" * 40, "message": "m"}

    async def delivered(**kw):
        return None

    monkeypatch.setattr(microvm_worktrees, "merge", merge)
    monkeypatch.setattr(server, "_deliver_merge_notification_and_timeline", delivered)
    _monitor(monkeypatch, ff=True)
    status, _headers, out = await remote_loopback.http(
        test_app, "POST", f"/api/worktrees/{VM}/autonomy/merge", body={})
    assert status == 200, out[:300]
    assert json.loads(out) == {"ok": True, "commit": "c" * 40, "message": "m"}
    assert merged == [(VM, "autonomy", HOST_PUB)] and vm.calls == []


def _monitor(monkeypatch, *, ff: bool, dirty: bool = False):
    """The worktree monitor holding the VM session's row (ff-eligible or not),
    as the merge's eligibility check reads it."""
    from types import SimpleNamespace

    from tools.dashboard import server
    from tools.dashboard.tests.test_worktrees import _row

    row = _row(session=VM, ff=ff, dirty=dirty, live=True)
    refreshed = []

    async def refresh_one(session, repo):
        refreshed.append((session, repo))
        return [row]

    async def cached(session, repo):
        return row if (session, repo) == (row.session_name, row.repo_name) else None

    monkeypatch.setattr(server, "worktree_monitor", SimpleNamespace(
        get_all=lambda: [row], refresh_one=refresh_one, row=cached, ready=True,
        invalidate_repo=lambda repo, reason: 0, get_source_control=lambda s, r: None))
    return refreshed


@sync
async def test_a_vm_sessions_merge_is_refused_when_its_row_is_not_eligible(vm, test_app, monkeypatch):
    """Security review of auto-smc8m: a VM session's merge passes the
    container merge's eligibility check (re-read once when it says no), so a
    dirty, stale or rebase-required clone is never merged."""
    from tools.dashboard import microvm_worktrees

    merged = []

    async def merge(session, repo, host):
        merged.append(session)
        return {"commit": "c" * 40, "message": "m"}

    monkeypatch.setattr(microvm_worktrees, "merge", merge)
    refreshed = _monitor(monkeypatch, ff=False, dirty=True)
    status, _headers, out = await remote_loopback.http(
        test_app, "POST", f"/api/worktrees/{VM}/autonomy/merge", body={})
    assert status == 409 and json.loads(out)["error"] == "worktree is not ff-eligible", out[:300]
    assert refreshed == [(VM, "autonomy")] and merged == [] and vm.calls == []


@pytest.fixture
def vm_push(vm, monkeypatch, tmp_path):
    """push-signed for the VM session, end to end through the route: its
    guest's clone (a real repository) answers the host's bundle route, the
    managed clone is real, and origin is a local bare repository standing in
    for GitHub. Nothing is stubbed between the route and push_signed."""
    import subprocess
    from types import SimpleNamespace

    from agents.capabilities.github import service as gh_service
    from tools.dashboard import microvm_worktrees, push_signed, worktree_monitor
    from tools.graph import commit_policy

    env = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "T",
           "GIT_COMMITTER_EMAIL": "t@example.test", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_NOSYSTEM": "1", "PATH": "/usr/bin:/bin:/usr/local/bin"}

    def git(cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                              check=True, env=env).stdout.strip()

    seed, remote, clone, guest = (tmp_path / n for n in ("seed", "remote.git", "github.com/acme/app.git", "guest"))
    git(tmp_path, "init", "-q", "-b", "main", str(seed))
    git(seed, "commit", "-q", "--allow-empty", "-m", "base")
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(clone))
    git(clone, "remote", "set-url", "origin", "https://github.com/acme/app.git")
    git(tmp_path, "clone", "-q", str(remote), str(guest))
    git(guest, "checkout", "-q", "-b", f"session/{VM}")

    async def host_call(session, host, method, path, *, body=None, headers=None):
        assert (session, host, method) == (VM, HOST_PUB, "GET") and path.endswith("/bundle")
        p = subprocess.run(["git", "-C", str(guest), "bundle", "create", "-",
                            f"origin/main..session/{VM}"], capture_output=True, env=env)
        return (200, p.stdout) if p.returncode == 0 else (409, b'{"ahead": 0, "refusal": "nothing-ahead"}')

    monkeypatch.setattr(microvm_worktrees, "_host_call", host_call)
    monkeypatch.setattr(microvm_worktrees, "_clone_for", lambda session, repo: clone)
    monkeypatch.setattr(push_signed, "remote_url", lambda slug: str(remote))
    monkeypatch.setattr(gh_service, "github_token_for_owner", lambda owner, *, org: "tok")
    monkeypatch.setattr(worktree_monitor, "org_for_session", lambda session: "acme-org")
    monkeypatch.setattr(commit_policy, "resolve_commit_policy", lambda **kw: SimpleNamespace(payload={
        "profile": "test", "push_requirement": "required", "signature_requirement": "none",
        "ref_update_permissions": "direct_target_allowed"}))

    def commit(msg):
        git(guest, "commit", "-q", "--allow-empty", "-m", msg)
        return git(guest, "rev-parse", "HEAD")

    def remote_head():
        p = subprocess.run(["git", "-C", str(remote), "rev-parse", "--verify", "--quiet",
                            f"refs/heads/session/{VM}"], capture_output=True, text=True)
        return p.stdout.strip() or None

    async def push(branch=f"session/{VM}"):
        status, _h, out = await remote_loopback.http(
            test_app_ref[0], "POST", f"/api/worktrees/{VM}/autonomy/push-signed",
            body={"branch": branch})
        return status, json.loads(out)

    test_app_ref = []
    return SimpleNamespace(commit=commit, remote_head=remote_head, push=push, clone=clone,
                           git=git, app=test_app_ref)


@sync
async def test_a_vm_push_with_nothing_imported_is_refused(vm_push, test_app):
    """auto-elc3o validator: no bundle (nothing ahead in the guest) refuses the
    push with that reason; a stale earlier import is never pushed instead."""
    vm_push.app.append(test_app)
    vm_push.git(vm_push.clone, "update-ref", f"refs/heads/session/{VM}", "HEAD")   # stale ref
    status, body = await vm_push.push()
    assert status == 409 and body["refused"] and "nothing to push" in body["reasons"][0]
    assert vm_push.remote_head() is None


@sync
async def test_a_vm_push_pushes_the_guests_current_head_over_a_stale_import(vm_push, test_app):
    """auto-elc3o validator: with an earlier import in the managed clone and a
    newer commit in the guest, the route imports again and pushes exactly the
    guest's new head; another branch name is refused."""
    vm_push.app.append(test_app)
    first = vm_push.commit("first")
    status, body = await vm_push.push()
    assert (status, body["remote_sha_after"], vm_push.remote_head()) == (200, first, first)
    newer = vm_push.commit("second")
    assert vm_push.git(vm_push.clone, "rev-parse", f"session/{VM}") == first     # stale here
    status, body = await vm_push.push()
    assert (status, body["remote_sha_after"], vm_push.remote_head()) == (200, newer, newer)
    status, body = await vm_push.push("feature/other")
    assert status == 409 and "session branch" in body["reasons"][0]


@sync
async def test_a_vm_sessions_invalidate_hook_is_handled_here_not_forwarded(vm, test_app, monkeypatch):
    """The commit-msg and invalidation hooks E2.1 installs in a VM call
    /invalidate through the relay: this dashboard handles it itself (the
    host serves no such route), queueing the row's refresh, which reads a VM
    session's row through its host (worktree_monitor.refresh_local_one)."""
    from types import SimpleNamespace

    from tools.dashboard import server

    queued = []
    monitor = SimpleNamespace(
        get_all=lambda: [SimpleNamespace(session_name=VM, repo_name="autonomy")],
        invalidate=lambda session, repo, *, reason: queued.append((session, repo, reason)))
    monkeypatch.setattr(server, "worktree_monitor", monitor)
    monkeypatch.setattr(server, "authenticate_session_request", lambda request: ((VM, None), None))
    status, _headers, out = await remote_loopback.http(
        test_app, "POST", f"/api/worktrees/{VM}/autonomy/invalidate", body={"reason": "post_commit"})
    assert status == 202, out[:300]
    assert vm.calls == []
    assert queued == [(VM, "autonomy", "post_commit")]


@sync
async def test_a_vm_push_starts_ci_tracking_and_a_refused_one_does_not(vm_push, test_app, monkeypatch):
    """The same as a container session's push (api_worktree_push_signed)."""
    from tools.dashboard import server

    tracked = []
    monkeypatch.setattr(server, "_start_review_tracking",
                        lambda session, repo, *, reason: tracked.append((session, repo, reason)))
    vm_push.app.append(test_app)
    status, _body = await vm_push.push()          # nothing ahead in the guest
    assert status == 409 and tracked == []
    vm_push.commit("first")
    status, _body = await vm_push.push()
    assert status == 200 and tracked == [(VM, "autonomy", "push")]


@sync
async def test_a_session_cannot_refresh_another_sessions_vm_row(monkeypatch):
    from types import SimpleNamespace

    from tools.dashboard import api_auth, server

    refreshed = _monitor(monkeypatch, ff=True)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda _request: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-other", org="autonomy"))
    response = await server._vm_worktree_refresh(
        SimpleNamespace(path_params={"session": VM, "repo": "autonomy"}), HOST_PUB)
    assert response.status_code == 403 and refreshed == []
