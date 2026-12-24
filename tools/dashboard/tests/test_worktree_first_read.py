"""A dashboard that has just started answers before it has read every worktree
(auto-4c4yy): what it hasn't read is said to be unread, never empty."""
from __future__ import annotations

import asyncio
import json
import subprocess
import threading

import pytest

from agents import workspace_manager as wm
from tools.dashboard import microvm_worktrees, server
from tools.dashboard import worktree_monitor as wtm


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                           "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Two sessions' real worktrees, each with one unlanded commit, and a first
    scan of everything that is held until ``go`` is set."""
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    origin, clone, trees = tmp_path / "origin", tmp_path / "clone", tmp_path / "trees"
    origin.mkdir()
    git(origin, "init", "-qb", "master")
    (origin / "a").write_text("1")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "one")
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    for name in ("auto-1", "auto-2"):
        tree = trees / name / f"thing-{name}"
        tree.parent.mkdir(parents=True)
        git(clone, "worktree", "add", "-q", "-b", f"session/{name}", str(tree))
        (tree / name).write_text("x")
        git(tree, "add", ".")
        git(tree, "commit", "-qm", f"work of {name}")

    class World:
        go, scans = threading.Event(), []

        @staticmethod
        def tree(name):
            return trees / name / f"thing-{name}"

    real = wm.scan_all_worktrees

    def scan(*, session_filter=None, repo_filter=None, **kw):
        World.scans.append("all" if session_filter is None else "one")
        rows = real(worktrees_dir=trees, live_session_names=["auto-1", "auto-2"],
                    session_filter=session_filter, repo_filter=repo_filter)
        if session_filter is None:
            World.go.wait(20)       # what it saw is old by the time it is done
        return rows

    async def no_vms(session_filter=None):
        return []

    wm.invalidate_row_cache()
    monkeypatch.setattr(wtm, "scan_all_worktrees", scan)
    monkeypatch.setattr(wtm, "WORKTREES_DIR", trees)
    monkeypatch.setattr(server, "WORKTREES_DIR", trees)
    monkeypatch.setattr(wtm, "_install_invalidation_hooks", lambda *a: True)
    monkeypatch.setattr(wtm, "_read_bindings_batch", lambda rows: {})
    monkeypatch.setattr(microvm_worktrees, "host_rows", no_vms)
    monitor = wtm.WorktreeMonitor(interval_seconds=60)
    monkeypatch.setattr(server, "worktree_monitor", monitor)
    monkeypatch.setattr(server, "_worktree_state_json",
                        lambda row: {"session_name": row.session_name, "unread": row.unread})
    World.monitor = monitor
    yield World
    World.go.set()


def run(world, body):
    async def main():
        await world.monitor.start(wait_seconds=0)
        try:
            return await asyncio.wait_for(body(), 15)
        finally:
            world.go.set()
            await world.monitor.stop()

    return asyncio.run(main())


async def finished(world):
    world.go.set()
    while not world.monitor.ready:
        await asyncio.sleep(0.01)


def test_start_returns_while_the_first_read_runs_and_says_so(world):
    published = []

    async def callback(sequence, rows):
        published.append(len(rows))

    world.monitor.set_snapshot_callback(callback)

    async def body():
        assert not world.monitor.ready
        assert server._reading_headers() == {"X-Worktrees": "reading"}
        assert server._count_worktrees() == {"with_commits": None, "with_changes": None}
        await world.monitor.row("auto-1", "thing")
        assert published == [], "a part of the list is never published as the list"
        await finished(world)
        assert server._reading_headers() == {}
        assert server._count_worktrees() == {"with_commits": 2, "with_changes": 0}

    run(world, body)
    assert published[-1] == 2


def test_no_start_of_the_dashboard_waits_for_the_first_read():
    """SEEN: a hand-over took two minutes on a computer with many worktrees, and
    for as long pages got the new scripts and the old server's answers."""
    import ast
    import inspect

    from tools.dashboard import server

    starts = [node for node in ast.walk(ast.parse(inspect.getsource(server)))
              if isinstance(node, ast.Call) and ast.unparse(node.func) == "worktree_monitor.start"]
    waits = [[ast.unparse(k.value) for k in node.keywords if k.arg == "wait_seconds"] for node in starts]
    assert sorted(waits) == [[], ["0"]]                                                  # the bare one is the mock's


def test_a_start_waits_as_long_as_it_is_told(world):
    async def main():
        await asyncio.wait_for(world.monitor.start(wait_seconds=0.1), 5)
        still = world.monitor.ready
        await world.monitor.stop()
        world.go.set()
        await world.monitor.start(wait_seconds=30)
        done = world.monitor.ready
        await world.monitor.stop()
        return still, done

    assert asyncio.run(main()) == (False, True)


def test_one_that_exists_is_read_on_the_spot_and_one_that_does_not_is_not_found(world):
    async def body():
        row, refusal = await server._merge_gate("auto-1", "thing")
        assert row.commits_ahead == 1 and refusal is None
        row, refusal = await server._merge_gate("auto-9", "thing")
        assert row is None and refusal.status_code == 404
        assert not world.monitor.ready

    run(world, body)


def test_two_askers_wait_for_one_read(world):
    async def body():
        await asyncio.gather(*(world.monitor.row("auto-1", "thing") for _ in range(5)))
        assert world.scans.count("one") == 1

    run(world, body)


def test_a_row_read_meanwhile_keeps_its_newer_value(world):
    async def body():
        while "all" not in world.scans:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.5)            # the scan has seen one commit each
        (world.tree("auto-1") / "more").write_text("x")
        git(world.tree("auto-1"), "add", ".")
        git(world.tree("auto-1"), "commit", "-qm", "second")
        assert (await world.monitor.row("auto-1", "thing")).commits_ahead == 2
        await finished(world)
        return {r.session_name: r.commits_ahead for r in world.monitor.get_all()}

    assert run(world, body) == {"auto-1": 2, "auto-2": 1}


def test_a_refresh_of_everything_joins_the_first_read(world):
    async def body():
        again = asyncio.create_task(world.monitor.refresh())
        await asyncio.sleep(0.2)
        await finished(world)
        assert len(await again) == 2 and world.scans.count("all") == 1

    run(world, body)


def test_the_first_read_is_tried_again_until_it_works(world, monkeypatch):
    world.monitor._interval_seconds = 0.05
    scan, failed = wtm.scan_all_worktrees, []

    def once(**kw):
        if not failed:
            failed.append(1)
            raise OSError("disk")
        return scan(**kw)

    monkeypatch.setattr(wtm, "scan_all_worktrees", once)

    async def body():
        await finished(world)
        assert failed and len(world.monitor.get_all()) == 2

    run(world, body)


class _Hook:
    def __init__(self, name):
        self.path_params, self.name = {"session": name, "repo": "thing"}, name

    async def json(self):
        return {"reason": "post_commit"}


def test_the_git_hook_is_heard_during_the_first_read(world, monkeypatch):
    monkeypatch.setattr(server, "authenticate_session_request", lambda request: ((request.name, None), None))
    monkeypatch.setattr(server, "org_for_session", lambda name: "autonomy")

    async def body():
        assert (await server._worktree_invalidate(_Hook("auto-1"))).status_code == 202
        assert (await server._worktree_invalidate(_Hook("auto-9"))).status_code == 404
        assert "one" not in world.scans, "answered without git: the hook waits a quarter of a second"

    run(world, body)


def test_a_session_sees_its_own_worktree_at_once(world, monkeypatch):
    from tools.dashboard import api_auth

    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-2", org="autonomy")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: principal)
    monkeypatch.setattr(server, "_filter_worktree_payload_by_org", lambda payload, org: payload)

    async def body():
        response = await server.api_worktrees.__wrapped__(None)
        assert response.headers["x-worktrees"] == "reading"
        assert [r["session_name"] for r in json.loads(response.body)] == ["auto-2"]

    run(world, body)


@pytest.mark.parametrize("silent,why", [("cherry", "git cherry gave no answer in 60 s"),
                                        ("rev-list", "git rev-list gave no answer in 30 s"),
                                        ("merge-base", "git merge-base gave no answer in 15 s"),
                                        ("log", "git did not say what 1 of its 1 commits are")])
def test_what_git_does_not_answer_is_unread_never_empty(world, monkeypatch, silent, why):
    real = wm._git_output
    world.go.set()
    known = {r.session_name: r for r in wtm.scan_all_worktrees()}
    assert known["auto-1"].unread == "" and known["auto-1"].ff_eligible
    git(world.tree("auto-1"), "commit", "-q", "--amend", "-m", "work, said better")     # not the saved row

    def git_output(args, cwd, **kw):
        if args[0] == silent and "auto-1" in str(cwd):
            return 124, "", "timeout"
        return real(args, cwd, **kw)

    monkeypatch.setattr(wm, "_git_output", git_output)

    async def body():
        await finished(world)
        rows = {r.session_name: r for r in world.monitor.get_all()}
        assert rows["auto-2"].unread == "" and rows["auto-2"].ff_eligible, "one bad worktree stops no other"
        assert why in rows["auto-1"].unread and not rows["auto-1"].ff_eligible
        assert rows["auto-1"].commits_ahead == 1, "the last known, not none"
        _row, refusal = await server._merge_gate("auto-1", "thing")
        assert refusal.status_code == 409 and b"could not be read" in refusal.body and b"already on" not in refusal.body
        monkeypatch.setattr(wm, "_git_output", real)
        assert (await world.monitor.refresh_one("auto-1", "thing"))[-1].unread == "", "looked at again, not remembered"

    run(world, body)
    with pytest.raises(wm.WorkspaceError, match="gave no answer|did not say") if silent != "log" else _nothing():
        monkeypatch.setattr(wm, "_git_output", git_output)
        wm._worktree_commits_ahead(world.tree("auto-1"), base_ref="master") if silent != "rev-list" else \
            wm._worktree_commit_shas(world.tree("auto-1"), base_ref="master")


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_repository_git_refuses_is_unread_not_without_a_base(world, monkeypatch):
    """git says 128 for "not a repository", for one it won't trust and for a
    broken one; read as "there is no master", that was "no commits"."""
    real = wm._git_output
    world.go.set()

    def git_output(args, cwd, **kw):
        if args[0] == "rev-parse" and "--verify" in args and "auto-1" in str(cwd):
            return 128, "", "fatal: detected dubious ownership in repository"
        return real(args, cwd, **kw)

    monkeypatch.setattr(wm, "_git_output", git_output)
    rows = {r.session_name: r for r in wtm.scan_all_worktrees()}
    assert "dubious ownership" in rows["auto-1"].unread and not rows["auto-1"].ff_eligible
    assert rows["auto-2"].unread == "" and rows["auto-2"].ff_eligible


def test_a_ref_that_is_only_missing_is_not_a_failure(world):
    world.go.set()
    git(world.tree("auto-1"), "update-ref", "-d", "refs/heads/master")
    git(world.tree("auto-1"), "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
    assert wm._worktree_merge_base_ref(world.tree("auto-1")) is None


def test_the_refresh_button_says_too_when_not_all_is_read(world, monkeypatch):
    from types import SimpleNamespace

    async def nothing(rows):
        return None

    monkeypatch.setattr(world.monitor, "discover_prs", nothing)
    monkeypatch.setattr(world.monitor, "refresh_bound_rows", nothing)
    monkeypatch.setattr(server, "_worktree_org_session_filter", lambda org: (lambda name: name == "auto-1"))
    monkeypatch.setattr(server, "_org_filter_param", lambda request: "autonomy")
    monkeypatch.setattr(server, "_filter_worktree_payload_by_org", lambda payload, org: payload)

    async def body():
        response = await server.api_worktrees_refresh(SimpleNamespace(query_params={}))
        assert response.headers["x-worktrees"] == "reading"

    run(world, body)


def test_a_vm_host_that_is_silent_leaves_its_rows_marked_not_gone(monkeypatch):
    row = microvm_worktrees._row({"session": "vm-1", "repo": "x", "pending": 2, "branch": "b"})
    failure = microvm_worktrees.VmWorktreeError("timed out")
    failure.sessions = ["vm-1"]

    async def host_rows(session_filter=None):
        return [("ab" * 32, "autonomy", failure)]

    monkeypatch.setattr(microvm_worktrees, "host_rows", host_rows)
    (kept,) = asyncio.run(wtm._vm_rows(None, [row]))
    assert kept.commits_ahead == 2 and kept.unread and not kept.ff_eligible
    failed = microvm_worktrees._row({"session": "vm-1", "repo": "x", "error": "status timed out"})
    assert failed.unread == "status timed out" and failed.is_dirty and not failed.ff_eligible


def test_a_row_asks_git_cherry_once(world, monkeypatch):
    """It compares the content of every commit a branch has: about 90 % of a
    slow row's time, and it was asked twice."""
    asked, real = [], wm._git_output

    def git_output(args, cwd, **kw):
        asked.append(args[0])
        return real(args, cwd, **kw)

    monkeypatch.setattr(wm, "_git_output", git_output)
    world.go.set()
    rows = wtm.scan_all_worktrees()
    assert [(r.commits_ahead, r.ff_eligible) for r in rows] == [(1, True)] * 2
    assert asked.count("cherry") == len(rows)
