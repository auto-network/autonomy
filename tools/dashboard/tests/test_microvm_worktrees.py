"""microvm_worktrees: what the security review of auto-smc8m/auto-elc3o
requires of a VM session's worktree operations here, against real git
repositories (the host's routes and the guest are tested in
tools/fleet/hostsvc/tests/test_runtime_api.py)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import microvm_worktrees as mw

SESSION = "auto-vm-sec"


def _g(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@x",
                           *args], capture_output=True, text=True, check=True).stdout.strip()


def _repo(path: Path) -> Path:
    _g(path.parent, "init", "-q", "-b", "master", str(path))
    (path / "f.txt").write_text("v0\n")
    _g(path, "add", "f.txt")
    _g(path, "commit", "-q", "-m", "base")
    return path


def _workspace(monkeypatch, tmp_path, *, writable: bool):
    """The session's workspace: one repository whose managed clone is real."""
    from agents import workspace_manager as wm
    from agents import workspace_settings
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    clone = _repo(tmp_path / "clone")
    url = "https://github.com/acme/app.git"
    _g(clone, "remote", "add", "origin", url)
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"project": "ws"})
    monkeypatch.setattr(session_presence, "session_org", lambda row: "acme")
    monkeypatch.setattr(workspace_settings, "get_workspace", lambda name, org=None: SimpleNamespace(
        repos=[SimpleNamespace(url=url, writable=writable)]))
    monkeypatch.setattr(wm, "managed_clone_path", lambda u: clone)
    return clone


def test_a_read_only_repository_is_never_merged_synced_pushed_or_written_by_gh(monkeypatch, tmp_path):
    _workspace(monkeypatch, tmp_path, writable=False)
    with pytest.raises(mw.VmWorktreeError) as refused:
        mw._clone_for(SESSION, "app")
    assert refused.value.status == 404 and "read-only" in str(refused.value)
    assert mw._gh_repo_slugs(SESSION) == {}


@pytest.mark.parametrize("branch, ok", [("session/auto-vm-sec", True), ("--upload-pack=x", False),
                                        ("-x", False), ("bad..name", False), ("a b", False)])
def test_the_guests_branch_reaches_gh_only_as_a_branch_name(monkeypatch, branch, ok):
    """The branch gh_broker appends to a command line is the guest's word: a
    branch name (git check-ref-format --branch, no leading '-') or a refusal."""
    monkeypatch.setattr(mw, "_gh_repo_slugs", lambda s: {
        "app": {"slug": "acme/app", "worktree": None, "branch": None}})

    async def host_call(session, host, method, path, **kw):
        return 200, json.dumps({"branch": branch}).encode()

    monkeypatch.setattr(mw, "_host_call", host_call)
    if ok:
        assert asyncio.run(mw.gh_repos(SESSION, "app", "h"))["app"]["branch"] == branch
    else:
        with pytest.raises(mw.VmWorktreeError):
            asyncio.run(mw.gh_repos(SESSION, "app", "h"))


def test_an_unreadable_guest_branch_refuses_gh(monkeypatch):
    monkeypatch.setattr(mw, "_gh_repo_slugs", lambda s: {
        "app": {"slug": "acme/app", "worktree": None, "branch": None}})

    async def host_call(session, host, method, path, **kw):
        return 503, b'{"refusal": "guest-unreachable"}'

    monkeypatch.setattr(mw, "_host_call", host_call)
    with pytest.raises(mw.VmWorktreeError) as refused:
        asyncio.run(mw.gh_repos(SESSION, "app", "h"))
    assert refused.value.status == 503


def test_a_host_answer_is_bounded_in_size_and_time(monkeypatch):
    from tools.dashboard import remote_api
    from tools.fleet.hostsvc import runtime_api

    monkeypatch.setattr(runtime_api, "OUTPUT_MAX_BYTES", 10)
    seen = {}

    class Pieces:
        cancelled = False

        def __aiter__(self):
            async def gen():
                for _ in range(5):
                    yield b"0123456", False
            return gen()

        async def cancel(self):
            Pieces.cancelled = True

    async def call(target, method, path, *, body=None, headers=None, timeout=None, **kw):
        seen["timeout"] = timeout
        return {"ok": True, "result": {"status": 200}}, Pieces()

    async def host_target(host, session):
        return ("org", {})

    monkeypatch.setattr(remote_api, "call", call)
    monkeypatch.setattr(remote_api, "host_target", host_target)
    with pytest.raises(mw.VmWorktreeError) as refused:
        asyncio.run(mw._host_call(SESSION, "h", "GET", "/x"))
    assert "more than 10 bytes" in str(refused.value) and Pieces.cancelled
    assert seen["timeout"] == mw.TRANSFER_TIMEOUT_S


def test_only_the_session_branch_of_a_guests_bundle_reaches_the_clone(monkeypatch, tmp_path):
    """The bundle is fetched into a scratch repository (the clone its
    alternate); only refs/heads/session/<name>, a commit there, reaches the
    managed clone: another ref the guest put in its bundle, and the objects
    only it holds, do not."""
    clone = _repo(tmp_path / "clone")
    guest = tmp_path / "guest"
    _g(tmp_path, "clone", "-q", str(clone), str(guest))
    _g(guest, "checkout", "-q", "-b", f"session/{SESSION}")
    (guest / "work.txt").write_text("work\n")
    _g(guest, "add", "work.txt")
    _g(guest, "commit", "-q", "-m", "session work")
    head = _g(guest, "rev-parse", "HEAD")
    _g(guest, "checkout", "-q", "-b", "evil", "master")
    (guest / "evil.txt").write_text("evil\n")
    _g(guest, "add", "evil.txt")
    _g(guest, "commit", "-q", "-m", "not the session's")
    evil = _g(guest, "rev-parse", "HEAD")
    bundle = tmp_path / "b.bundle"
    _g(guest, "bundle", "create", str(bundle), f"session/{SESSION}", "evil", "^master")
    monkeypatch.setattr(mw, "_clone_for", lambda s, r: clone)

    async def host_call(session, host, method, path, **kw):
        return 200, bundle.read_bytes()

    monkeypatch.setattr(mw, "_host_call", host_call)
    assert asyncio.run(mw.import_session_branch(SESSION, "app", "h")) == (clone, head)
    assert _g(clone, "rev-parse", f"refs/heads/session/{SESSION}") == head
    assert _g(clone, "for-each-ref", "--format=%(refname)") .split() == [
        "refs/heads/master", f"refs/heads/session/{SESSION}"]
    assert subprocess.run(["git", "-C", str(clone), "cat-file", "-e", evil],
                          capture_output=True).returncode != 0


@pytest.mark.parametrize("status, body", [
    (409, b'{"error": "git bundle failed", "refusal": "git-failed"}'),   # an old host's mapping
    (502, b'{"error": "git bundle failed", "refusal": "git-failed"}'),
    (409, b'{"error": "boom", "refusal": "internal"}'),
    (504, b'{"error": "guest-timeout", "refusal": "guest-timeout"}'),
    (409, b"not json")])
def test_a_failed_commit_export_is_an_error_not_nothing_ahead(monkeypatch, tmp_path, status, body):
    """Security review of auto-gpenb (A): a guest's failed git bundle reached
    the dashboard as a 409 and read as "nothing ahead", so a reclaim archived
    no branch and discarded the disk. Only the guest's own nothing-ahead is
    none."""
    monkeypatch.setattr(mw, "_clone_for", lambda s, r: tmp_path)

    async def host_call(session, host, method, path, **kw):
        return status, body

    monkeypatch.setattr(mw, "_host_call", host_call)
    with pytest.raises(mw.VmWorktreeError):
        asyncio.run(mw.import_session_branch(SESSION, "app", "h"))

    async def nothing(session, host, method, path, **kw):
        return 409, b'{"error": "no commits", "ahead": 0, "refusal": "nothing-ahead"}'

    monkeypatch.setattr(mw, "_host_call", nothing)
    assert asyncio.run(mw.import_session_branch(SESSION, "app", "h")) is None

def test_the_guests_base_must_be_an_ancestor_of_the_target(tmp_path):
    """sync-base checks the guest's account of its base: an ancestor of the
    target in the managed clone, else refused; never a whole-history bundle."""
    clone = _repo(tmp_path / "clone")
    base = _g(clone, "rev-parse", "master")
    (clone / "f.txt").write_text("v1\n")
    _g(clone, "commit", "-q", "-am", "newer")
    assert mw._base_bundle(clone, "master", base)            # the newer commit
    assert mw._base_bundle(clone, "master", _g(clone, "rev-parse", "master")) is None
    other = tmp_path / "other"
    _g(tmp_path, "init", "-q", "-b", "master", str(other))
    (other / "x.txt").write_text("unrelated\n")
    _g(other, "add", "x.txt")
    _g(other, "commit", "-q", "-m", "an unrelated root")
    _g(clone, "fetch", "-q", str(other), "master:refs/heads/unrelated")
    unrelated = _g(clone, "rev-parse", "unrelated")
    for have in (unrelated, "0" * 40, None):
        with pytest.raises(mw.VmWorktreeError):
            mw._base_bundle(clone, "master", have)


def test_a_vm_rows_host_call_never_runs_under_the_monitors_lock(monkeypatch):
    from tools.dashboard import worktree_monitor as wm_module

    held = []

    async def host_rows(session_filter=None):
        held.append(monitor._lock.locked())
        return []

    monkeypatch.setattr(mw, "host_rows", host_rows)
    monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: [])
    monitor = wm_module.WorktreeMonitor()
    asyncio.run(monitor.refresh())
    asyncio.run(monitor.refresh_one("auto-x", "autonomy"))
    asyncio.run(monitor.refresh_local_one("auto-x", "autonomy"))
    assert held == [False, False, False]



def test_a_hosts_clone_list_is_bounded_in_size_and_time(monkeypatch):
    """Validator on auto-smc8m: the list read is bounded as every other host
    answer is (OUTPUT_MAX_BYTES, TRANSFER_TIMEOUT_S); a host past it raises
    for itself."""
    from tools.dashboard import fleet_machines, remote_api
    from tools.fleet.hostsvc import runtime_api

    monkeypatch.setattr(runtime_api, "OUTPUT_MAX_BYTES", 10)
    monkeypatch.setattr(mw, "_hosts", lambda session_filter=None: {("f3" * 32, "o"): [SESSION]})
    monkeypatch.setattr(fleet_machines, "host_target", lambda org, host: ("org", host))
    seen = {}

    class Pieces:
        def __aiter__(self):
            async def gen():
                for _ in range(5):
                    yield b"[0,0,0,0]", False
            return gen()

        async def cancel(self):
            seen["cancelled"] = True

    async def call(target, method, path, *, body=None, headers=None, timeout=None, **kw):
        seen["timeout"], seen["path"] = timeout, path
        return {"ok": True, "result": {"status": 200}}, Pieces()

    monkeypatch.setattr(remote_api, "call", call)
    ((host, _org, result),) = asyncio.run(mw.host_rows())
    assert isinstance(result, mw.VmWorktreeError) and "more than 10 bytes" in str(result)
    assert (seen["path"], seen["timeout"], seen["cancelled"]) == (
        "/api/worktrees", mw.TRANSFER_TIMEOUT_S, True)


def test_a_host_answer_that_stalls_after_its_first_record_gives_up_at_the_deadline(monkeypatch):
    """Validator on auto-smc8m: the call's timeout bounds only its first
    record; the whole read (the call and every piece) has one deadline."""
    import time

    from tools.dashboard import remote_api

    monkeypatch.setattr(mw, "TRANSFER_TIMEOUT_S", 0.3)
    cancelled = []

    class Pieces:
        def __aiter__(self):
            async def gen():
                yield b"first piece", False
                await asyncio.sleep(3600)              # the host stalls
            return gen()

        async def cancel(self):
            cancelled.append(True)

    async def call(target, method, path, **kw):
        return {"ok": True, "result": {"status": 200}}, Pieces()

    monkeypatch.setattr(remote_api, "call", call)
    start = time.monotonic()
    with pytest.raises(mw.VmWorktreeError) as refused:
        asyncio.run(mw._read(("org", {}), "GET", "/x", what="h"))
    assert refused.value.status == 504 and time.monotonic() - start < 2
    assert cancelled == [True]
