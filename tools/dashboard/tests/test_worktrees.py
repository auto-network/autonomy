"""HTTP and wiring tests for the Worktrees dashboard page."""

import asyncio
import json
import logging
import time
from dataclasses import replace
from pathlib import Path

import os

import pytest


@pytest.fixture(autouse=True)
def _seed_hermetic_org_dbs():
    """The hermetic conftest points AUTONOMY_ORGS_DIR at an empty per-worker
    tree and forbids the real-data fallback, but worktree_monitor resolves
    source-control state through the org's graph DB — with no autonomy.db
    it raises RealDataFallbackRefused and every monitor test fails. Create
    the org DBs the monitor reads, in the hermetic tree, so the tests
    exercise routing instead of the missing-store guard.
    """
    from tools.graph.db import GraphDB
    orgs = os.environ.get("AUTONOMY_ORGS_DIR")
    if not orgs:
        yield
        return
    from pathlib import Path as _P
    root = _P(orgs)
    root.mkdir(parents=True, exist_ok=True)
    for slug, kind in (("personal", "personal"), ("autonomy", "shared")):
        db = root / f"{slug}.db"
        if not db.exists():
            GraphDB.create_org_db(slug, type_=kind, path=db).close()
    GraphDB.close_all_pooled()
    yield
    GraphDB.close_all_pooled()

@pytest.fixture(autouse=True)
def _sessions_act_for_autonomy(monkeypatch):
    """These tests model sessions of an autonomy workspace and seed their
    rows in autonomy. The monitor stores a row's watch, bindings and review
    cache in the session's org (worktree_monitor._store_org, auto-2v6ay.2),
    and these test sessions have no session row to resolve, so say so here.
    test_store_org_* below covers the resolution itself."""
    from tools.dashboard import worktree_monitor
    monkeypatch.setattr(worktree_monitor, "_store_org", lambda session: "autonomy")


def test_store_org_is_the_sessions_org_else_personal(monkeypatch):
    from tools.dashboard import worktree_monitor
    real = worktree_monitor.__dict__["_store_org"].__wrapped__ \
        if hasattr(worktree_monitor.__dict__["_store_org"], "__wrapped__") else None
    del real
    import importlib
    fresh = importlib.reload(worktree_monitor)
    monkeypatch.setattr(fresh, "org_for_session", lambda s: "boatlore" if s == "auto-b" else None)
    assert fresh._store_org("auto-b") == "boatlore"
    assert fresh._store_org("auto-none") == "personal"
    monkeypatch.setattr(fresh, "org_for_session", lambda s: "unknown")
    assert fresh._store_org("auto-x") == "personal"


from agents.workspace_manager import (
    CleanupResult,
    GitFileChange,
    RebaseRequiredError,
    WorktreeCommit,
    WorktreeState,
    WorkspaceError,
)


JS_DIR = Path(__file__).resolve().parents[1] / "static" / "js"
TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"


_INCLUDE_RE = __import__("re").compile(r'{%-?\s*include\s+"([^"]+)"\s*-?%}')


def _rendered_template(*parts: str) -> str:
    """A template with its {% include %}s expanded: the markup a page
    actually carries. The commit review panels live in one partial
    (partials/worktree-review-panels.html) that both the Worktrees page and
    the review layer include, so a raw read of either file would miss them."""
    text = TEMPLATE_DIR.joinpath(*parts).read_text()
    return _INCLUDE_RE.sub(lambda m: _rendered_template(*m.group(1).split("/")), text)


class _FakeMonitor:
    def __init__(self, rows):
        self.rows = rows
        self.refresh_count = 0
        self.last_force = None

    ready = True

    def get_all(self):
        return list(self.rows)

    async def row(self, session_name, repo_name):
        return next((r for r in self.get_all() if (r.session_name, r.repo_name) == (session_name, repo_name)), None)

    async def refresh(self, *, force_capabilities: bool = False, session_filter=None):
        self.refresh_count += 1
        self.last_force = force_capabilities
        self.last_session_filter = session_filter
        if session_filter is not None:
            return [row for row in self.rows if session_filter(row.session_name)]
        return list(self.rows)

    async def refresh_one(self, session_name, repo_name):
        # The merge endpoint re-reads via refresh_one before refusing a
        # not-ff row; the fake's cache doesn't change, so a re-read returns
        # the same rows (the not-ff state is confirmed, not cleared).
        self.refresh_count += 1
        return list(self.rows)

    async def refresh_local_one(self, session_name, repo_name):
        self.refresh_count += 1
        return list(self.rows)

    async def discover_prs(self, rows):
        self.discover_calls = getattr(self, "discover_calls", [])
        self.discover_calls.append([r.session_name for r in rows])

    async def refresh_bound_rows(self, rows):
        self.bound_calls = getattr(self, "bound_calls", [])
        self.bound_calls.append([r.session_name for r in rows])

    def get_rendered_json(self, org: str = ""):
        # Force the per-request fallback render so these tests exercise the
        # faked rows, not whatever the real singleton's lifespan sweep left
        # in its pre-encoded cache (auto-yq27f).
        return None

    async def refresh_rendered_cache(self):
        return None

    def invalidate(self, session_name, repo_name, *, reason="semantic"):
        self.invalidations = getattr(self, "invalidations", [])
        self.invalidations.append((session_name, repo_name, reason))
        return True

    def invalidate_repo(self, repo_name, *, reason):
        self.repo_invalidations = getattr(self, "repo_invalidations", [])
        self.repo_invalidations.append((repo_name, reason))
        return sum(1 for row in self.rows if row.repo_name == repo_name)


def test_authenticated_invalidation_is_state_free_and_session_bound(monkeypatch):
    from tools.dashboard import server

    monitor = _FakeMonitor([_row(session="auto-own", repo="autonomy")])
    monkeypatch.setattr(server, "worktree_monitor", monitor)
    monkeypatch.setattr(
        server, "authenticate_session_request",
        lambda request: (("auto-own", None), None),
    )

    class _Request:
        headers = {}
        path_params = {"session": "auto-own", "repo": "autonomy"}

        async def json(self):
            return {"reason": "post_commit", "ignored_state": {"dirty": False}}

    response = asyncio.run(server.api_worktree_invalidate(_Request()))
    assert response.status_code == 202
    assert json.loads(response.body)["queued"] is True
    assert monitor.invalidations == [("auto-own", "autonomy", "post_commit")]

    _Request.path_params = {"session": "auto-other", "repo": "autonomy"}
    response = asyncio.run(server.api_worktree_invalidate(_Request()))
    assert response.status_code == 403

    _Request.path_params = {"session": "auto-own", "repo": "missing"}
    response = asyncio.run(server.api_worktree_invalidate(_Request()))
    assert response.status_code == 404

    _Request.path_params = {"session": "auto-own", "repo": "autonomy"}
    monkeypatch.setattr(
        server, "authenticate_session_request",
        lambda request: (("auto-own", "other-org"), None),
    )
    monkeypatch.setattr(server, "org_for_session", lambda session: "autonomy")
    response = asyncio.run(server.api_worktree_invalidate(_Request()))
    assert response.status_code == 403


def _row(
    session="auto-test",
    repo="autonomy",
    *,
    ahead=1,
    dirty=False,
    ff=True,
    clone_stale=False,
    rebase_required=False,
    live=False,
    commits=None,
    dirty_files=None,
    cherry_pick_eligible=False,
    cherry_pick_commit=None,
    target_branch="master",
):
    if commits is None and ahead:
        commits = [_commit()]
    return WorktreeState(
        session_name=session,
        repo_name=repo,
        worktree_path=Path("/tmp/worktrees") / session / repo,
        managed_clone=Path("/tmp/repos/autonomy.git"),
        branch=f"session/{session}",
        commits_ahead=ahead,
        is_dirty=dirty,
        ff_eligible=ff,
        clone_stale=clone_stale,
        rebase_required=rebase_required,
        session_live=live,
        cherry_pick_eligible=cherry_pick_eligible,
        cherry_pick_commit=cherry_pick_commit,
        target_branch=target_branch,
        commits=commits or [],
        dirty_files=dirty_files or [],
    )


def _commit(sha="abcdef1234567890", subject="Add worktree dashboard"):
    return WorktreeCommit(
        sha=sha,
        short_sha=sha[:7],
        subject=subject,
        author="agent",
        date="2026-04-23 02:00",
        body="Commit body",
        files=[
            GitFileChange(
                status="M",
                path="tools/dashboard/static/js/pages/worktrees.js",
                additions=12,
                deletions=3,
            ),
        ],
        patch="diff --git a/file b/file",
    )


def _install_fake_monitor(monkeypatch, rows):
    from tools.dashboard import server

    fake = _FakeMonitor(rows)
    monkeypatch.setattr(server.worktree_monitor, "get_all", fake.get_all)
    monkeypatch.setattr(server.worktree_monitor, "refresh", fake.refresh)
    # The merge endpoint re-reads via refresh_one before refusing a not-ff
    # row; without patching it the real monitor's live git sweep runs and
    # returns nothing in tests, 404-ing what should be a 409.
    monkeypatch.setattr(server.worktree_monitor, "refresh_one", fake.refresh_one)
    monkeypatch.setattr(
        server.worktree_monitor, "refresh_local_one", fake.refresh_local_one,
    )
    monkeypatch.setattr(server.worktree_monitor, "invalidate", fake.invalidate)
    monkeypatch.setattr(
        server.worktree_monitor, "invalidate_repo", fake.invalidate_repo,
    )
    monkeypatch.setattr(server.worktree_monitor, "discover_prs", fake.discover_prs)
    monkeypatch.setattr(server.worktree_monitor, "refresh_bound_rows", fake.refresh_bound_rows)
    # Force the /api/worktrees fallback render so the faked ``get_all`` rows
    # are what the handler serializes, not the singleton's pre-encoded cache.
    monkeypatch.setattr(server.worktree_monitor, "get_rendered_json", fake.get_rendered_json)
    monkeypatch.setattr(server.worktree_monitor, "refresh_rendered_cache", fake.refresh_rendered_cache)
    return server, fake


class TestWorktreeAPI:
    def test_count_worktrees_counts_all_dirty_rows_for_changes_badge(self, monkeypatch):
        from tools.dashboard import server

        rows = [
            _row(session="auto-commit", ahead=1, dirty=True),
            _row(session="auto-dirty", ahead=0, dirty=True, commits=[]),
            _row(session="auto-clean", ahead=0, dirty=False, commits=[]),
        ]
        monkeypatch.setattr(server.worktree_monitor, "get_all", lambda: list(rows))

        assert server._count_worktrees() == {"with_commits": 1, "with_changes": 2}

    def test_get_worktrees_serializes_cached_rows(self, test_client, monkeypatch):
        _server, _fake = _install_fake_monitor(monkeypatch, [_row()])

        resp = test_client.get("/api/worktrees")

        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        row = data[0]
        assert row["session_name"] == "auto-test"
        assert row["session_title"] == ""
        # ``session_project`` lets the review screen link the session
        # badge back to the page-mode session viewer for live rows.
        # Empty when no tmux_sessions row matches (the case here).
        assert row["session_project"] == ""
        assert row["repo_name"] == "autonomy"
        assert row["worktree_path"] == "/tmp/worktrees/auto-test/autonomy"
        assert row["managed_clone"] == "/tmp/repos/autonomy.git"
        assert row["branch"] == "session/auto-test"
        assert row["target_branch"] in {"main", "master"}
        assert row["commits_ahead"] == 1
        assert row["is_dirty"] is False
        assert row["ff_eligible"] is True
        assert row["clone_stale"] is False
        assert row["rebase_required"] is False
        assert row["session_live"] is False
        assert row["dirty_files"] == []
        assert row["commits"] == [{
            "sha": "abcdef1234567890",
            "short_sha": "abcdef1",
            "subject": "Add worktree dashboard",
            "author": "agent",
            "date": "2026-04-23 02:00",
            "body": "Commit body",
            "files": [{
                "status": "M",
                "path": "tools/dashboard/static/js/pages/worktrees.js",
                "additions": 12,
                "deletions": 3,
                "is_dir": False,
            }],
            "stats": {
                "files": 1,
                "additions": 12,
                "deletions": 3,
            },
        }]

    def test_get_worktrees_previews_dirty_files_and_reports_true_count(
        self, test_client, monkeypatch
    ):
        # The list payload ships at most 3 dirty entries as a preview plus an
        # explicit dirty_count carrying the true total, so the UI can render
        # "+N more" without every path travelling over the wire. Directory
        # entries (collapsed untracked dirs) are flagged with is_dir.
        dirty = [
            GitFileChange(status="??", path="node_modules/", is_dir=True),
            GitFileChange(status="??", path="build/", is_dir=True),
            GitFileChange(status="M", path="a.txt"),
            GitFileChange(status="M", path="b.txt"),
            GitFileChange(status="M", path="c.txt"),
        ]
        _server, _fake = _install_fake_monitor(
            monkeypatch, [_row(dirty=True, dirty_files=dirty)]
        )

        resp = test_client.get("/api/worktrees")

        assert resp.status_code == 200
        row = resp.json()[0]
        assert row["dirty_count"] == 5
        assert len(row["dirty_files"]) == 3
        assert row["dirty_files"][0] == {
            "status": "??",
            "path": "node_modules/",
            "additions": 0,
            "deletions": 0,
            "is_dir": True,
        }
        assert [f["path"] for f in row["dirty_files"]] == [
            "node_modules/", "build/", "a.txt",
        ]

    def test_post_worktrees_refresh_forces_live_rescan(self, test_client, monkeypatch):
        _server, fake = _install_fake_monitor(monkeypatch, [_row()])

        resp = test_client.post("/api/worktrees/refresh")

        assert resp.status_code == 200
        assert len(resp.json()) == 1
        assert fake.refresh_count == 1
        # Top-level refresh is local-git only — must NOT pass force_capabilities=True.
        # The per-row endpoint below is the operator's force-GET path.
        assert fake.last_force is False
        # No ``?org=`` → unscoped sweep.
        assert fake.last_session_filter is None

    @staticmethod
    def _org_meta_by_session(monkeypatch, org_by_session):
        """Route each session to a fixed org identity for filter tests."""
        from tools.dashboard import server

        def fake_meta(tmux_name):
            slug = org_by_session.get(tmux_name, "unknown")
            return {
                "title": "",
                "project": "",
                "harness": None,
                "model": None,
                "org": {
                    "slug": slug,
                    "name": slug.title(),
                    "byline": "",
                    "color": "#123456",
                    "favicon": None,
                    "initial": slug[:1].upper(),
                    "resolved": slug != "unknown",
                },
            }

        monkeypatch.setattr(server, "_session_meta_for_tmux", fake_meta)

    def test_get_worktrees_org_param_filters_rows(self, test_client, monkeypatch):
        """``GET /api/worktrees?org=<slug>`` returns only that org's rows —
        the worktrees page is scoped to one organization at a time."""
        rows = [
            _row(session="auto-a", repo="autonomy"),
            _row(session="auto-b", repo="widgets_ng"),
        ]
        _install_fake_monitor(monkeypatch, rows)
        self._org_meta_by_session(monkeypatch, {"auto-a": "autonomy", "auto-b": "anchore"})

        resp = test_client.get("/api/worktrees?org=anchore")

        assert resp.status_code == 200
        data = resp.json()
        assert [r["session_name"] for r in data] == ["auto-b"]
        assert data[0]["org"]["slug"] == "anchore"

    def test_worktrees_orgs_endpoint_aggregates_counts(self, test_client, monkeypatch):
        """``GET /api/worktrees/orgs`` backs the org dropdown: one entry
        per org with worktree / commit / dirty counts, biggest first."""
        rows = [
            _row(session="auto-a", repo="autonomy", ahead=2,
                 commits=[_commit(), _commit(sha="feedface00000000")]),
            _row(session="auto-a2", repo="autonomy", ahead=0, commits=[], dirty=True),
            _row(session="auto-b", repo="widgets_ng"),
        ]
        _install_fake_monitor(monkeypatch, rows)
        self._org_meta_by_session(monkeypatch, {
            "auto-a": "autonomy", "auto-a2": "autonomy", "auto-b": "anchore",
        })

        resp = test_client.get("/api/worktrees/orgs")

        assert resp.status_code == 200
        data = resp.json()
        assert [o["slug"] for o in data] == ["autonomy", "anchore"]
        autonomy = data[0]
        assert autonomy["worktrees"] == 2
        assert autonomy["commits"] == 2
        assert autonomy["dirty"] == 1
        assert autonomy["color"] == "#123456"
        anchore = data[1]
        assert anchore["worktrees"] == 1
        assert anchore["commits"] == 1
        assert anchore["dirty"] == 0

    def test_post_worktrees_refresh_runs_scoped_discovery(self, test_client, monkeypatch):
        """The refresh endpoint runs repo-level PR discovery over exactly
        the org-scoped rows (auto-jwbgb) — after the git sweep, before the
        payload is built."""
        from tools.dashboard import server

        rows = [
            _row(session="auto-a", repo="autonomy"),
            _row(session="auto-b", repo="widgets_ng"),
        ]
        _server, fake = _install_fake_monitor(monkeypatch, rows)
        self._org_meta_by_session(monkeypatch, {"auto-a": "autonomy", "auto-b": "anchore"})
        monkeypatch.setattr(
            server, "_worktree_org_session_filter",
            lambda org: (lambda name: {"auto-a": "autonomy", "auto-b": "anchore"}.get(name) == org),
        )

        resp = test_client.post("/api/worktrees/refresh?org=anchore")
        assert resp.status_code == 200
        assert fake.discover_calls == [["auto-b"]]
        assert fake.bound_calls == [["auto-b"]]

        resp = test_client.post("/api/worktrees/refresh")
        assert resp.status_code == 200
        assert fake.discover_calls[-1] == ["auto-a", "auto-b"]

    def test_post_worktrees_refresh_org_param_scopes_sweep(self, test_client, monkeypatch):
        """``POST /api/worktrees/refresh?org=<slug>`` passes a session
        filter to the monitor (only that org's worktrees are rescanned)
        and returns only that org's rows."""
        from tools.dashboard import server

        rows = [
            _row(session="auto-a", repo="autonomy"),
            _row(session="auto-b", repo="widgets_ng"),
        ]
        _server, fake = _install_fake_monitor(monkeypatch, rows)
        self._org_meta_by_session(monkeypatch, {"auto-a": "autonomy", "auto-b": "anchore"})
        monkeypatch.setattr(
            server, "_worktree_org_session_filter",
            lambda org: (lambda name: {"auto-a": "autonomy", "auto-b": "anchore"}.get(name) == org),
        )

        resp = test_client.post("/api/worktrees/refresh?org=autonomy")

        assert resp.status_code == 200
        data = resp.json()
        assert [r["session_name"] for r in data] == ["auto-a"]
        assert fake.refresh_count == 1
        assert fake.last_session_filter is not None
        assert fake.last_session_filter("auto-a") is True
        assert fake.last_session_filter("auto-b") is False

    def test_per_row_refresh_endpoint_force_fetches_one_row(
        self, test_client, monkeypatch,
    ):
        """``POST /api/worktrees/{session}/{repo}/refresh`` is the
        operator-explicit force-GET path: scoped to one row, bypasses
        TTL + poll budget, but stays per-row so a click on Refresh
        inside the overlay doesn't fan out gh calls for every live
        row."""
        from tools.dashboard import server

        rows = [_row(session="auto-x", live=True)]
        captured = {"calls": []}

        async def fake_refresh_one(session, repo):
            captured["calls"].append((session, repo))
            return list(rows)

        monkeypatch.setattr(server.worktree_monitor, "get_all", lambda: list(rows))
        monkeypatch.setattr(
            server.worktree_monitor, "refresh_one", fake_refresh_one,
        )

        resp = test_client.post("/api/worktrees/auto-x/autonomy/refresh")

        assert resp.status_code == 200
        body = resp.json()
        assert body["session_name"] == "auto-x"
        assert body["repo_name"] == "autonomy"
        # refresh_one was called with the right (session, repo).
        assert captured["calls"] == [("auto-x", "autonomy")]

    def test_per_row_refresh_returns_404_when_row_missing(
        self, test_client, monkeypatch,
    ):
        from tools.dashboard import server

        async def fake_refresh_one(session, repo):
            return []  # no matching row in the scan

        monkeypatch.setattr(
            server.worktree_monitor, "refresh_one", fake_refresh_one,
        )

        resp = test_client.post("/api/worktrees/missing/autonomy/refresh")

        assert resp.status_code == 404
        assert resp.json()["error"] == "worktree not found"

    def test_per_row_refresh_returns_200_for_dead_session(
        self, test_client, monkeypatch,
    ):
        """A dead-session row is still a real worktree — return 200 with
        the row JSON (session_live=False). The capability fetch was
        skipped (no container to docker exec into) but the local-git
        rescan and cached source_control are still served. Per
        graph://d9764756-c49: dead-session re-resolution belongs to a
        future ``host_proxy`` capability path, not to per-row refresh.
        """
        from tools.dashboard import server

        dead_row = _row(session="auto-dead", live=False)

        async def fake_refresh_one(session, repo):
            return [dead_row]

        monkeypatch.setattr(
            server.worktree_monitor, "refresh_one", fake_refresh_one,
        )

        resp = test_client.post("/api/worktrees/auto-dead/autonomy/refresh")

        assert resp.status_code == 200
        body = resp.json()
        assert body["session_name"] == "auto-dead"
        assert body["session_live"] is False

    def test_sync_base_endpoint_refreshes_and_returns_updated_state(self, test_client, monkeypatch):
        server, fake = _install_fake_monitor(monkeypatch, [_row(clone_stale=False)])
        called = {}

        def fake_sync(session_name, repo_name, *, org=None):
            called["args"] = (session_name, repo_name)
            return {"target_branch": "master", "managed_clone": "/tmp/repos/autonomy.git"}

        monkeypatch.setattr(server, "sync_session_worktree_base", fake_sync)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/sync-base")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert resp.json()["state"]["clone_stale"] is False
        assert called["args"] == ("auto-test", "autonomy")
        assert fake.refresh_count == 1

    def test_merge_endpoint_fast_forwards_and_invalidates_repo(self, test_client, monkeypatch):
        server, fake = _install_fake_monitor(monkeypatch, [_row()])
        called = {}

        def fake_merge(session_name, repo_name):
            called["args"] = (session_name, repo_name)
            return {"commit": "abc1234", "message": "merged", "target_repo": "/repo"}

        monkeypatch.setattr(server, "merge_session_worktree", fake_merge)
        resp = test_client.post("/api/worktrees/auto-test/autonomy/merge")

        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "commit": "abc1234", "message": "merged"}
        assert called["args"] == ("auto-test", "autonomy")
        assert fake.repo_invalidations == [("autonomy", "merge")]
        assert fake.refresh_count == 0

    def test_merge_endpoint_writes_worktree_merge_timeline_row(
        self, test_client, monkeypatch,
    ):
        """Bead auto-ecmss: a successful ff-merge writes a kind='worktree-merge'
        row via record_worktree_merge_run with reason='ff'."""
        server, _fake = _install_fake_monitor(monkeypatch, [_row()])

        def fake_merge(_session_name, _repo_name):
            return {
                "commit": "abc1234",
                "message": "merged",
                "target_repo": "/repo",
                "target_branch": "master",
            }

        monkeypatch.setattr(server, "merge_session_worktree", fake_merge)
        captured = {}

        def fake_record(**kwargs):
            captured.update(kwargs)
            return f"wt-{kwargs['commit_hash'][:12]}"

        monkeypatch.setattr(server, "record_worktree_merge_run", fake_record)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/merge")

        assert resp.status_code == 200
        assert captured["reason"] == "ff"
        assert captured["commit_hash"] == "abc1234"
        assert captured["commit_message"] == "merged"
        assert captured["container_name"] == "auto-test"
        assert captured["branch"] == "session/auto-test"
        assert captured["branch_base"] == "master"
        assert captured["target_repo"] == "/repo"

    def test_merge_endpoint_swallows_timeline_writer_failure(
        self, test_client, monkeypatch,
    ):
        """A writer hiccup must not break the merge response (best-effort)."""
        server, _fake = _install_fake_monitor(monkeypatch, [_row()])

        def fake_merge(_session_name, _repo_name):
            return {
                "commit": "abc1234",
                "message": "merged",
                "target_repo": "/repo",
                "target_branch": "master",
            }

        def boom(**_kwargs):
            raise RuntimeError("dispatch.db full")

        monkeypatch.setattr(server, "merge_session_worktree", fake_merge)
        monkeypatch.setattr(server, "record_worktree_merge_run", boom)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/merge")

        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "commit": "abc1234", "message": "merged"}

    def test_merge_endpoint_returns_409_when_cached_row_not_ff_eligible(self, test_client, monkeypatch):
        # Not ff-eligible AND has commits to merge — a genuinely diverged
        # branch. (ahead=0 + clean would be "nothing to merge", which the
        # endpoint deliberately answers 200, not 409.)
        server, _fake = _install_fake_monitor(
            monkeypatch,
            [_row(ahead=1, dirty=False, ff=False)],
        )
        called = {"merge": False}

        def fake_merge(_session_name, _repo_name):
            called["merge"] = True
            raise AssertionError("merge helper should not be called")

        monkeypatch.setattr(server, "merge_session_worktree", fake_merge)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/merge")

        assert resp.status_code == 409
        assert resp.json()["error"] == "worktree is not ff-eligible"
        assert called["merge"] is False

    def test_merge_endpoint_returns_404_for_missing_worktree(self, test_client, monkeypatch):
        _server, _fake = _install_fake_monitor(monkeypatch, [])

        resp = test_client.post("/api/worktrees/missing/autonomy/merge")

        assert resp.status_code == 404
        assert resp.json()["error"] == "worktree not found"

    def test_merge_endpoint_surfaces_workspace_errors_as_conflicts(self, test_client, monkeypatch):
        server, _fake = _install_fake_monitor(monkeypatch, [_row()])

        def fake_merge(_session_name, _repo_name):
            raise WorkspaceError("ff-only failed")

        monkeypatch.setattr(server, "merge_session_worktree", fake_merge)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/merge")

        assert resp.status_code == 409
        assert resp.json()["error"] == "ff-only failed"

    def test_commit_detail_endpoint_returns_patch(self, test_client, monkeypatch):
        server, _fake = _install_fake_monitor(monkeypatch, [_row()])

        def fake_detail(session_name, repo_name, sha):
            assert (session_name, repo_name, sha) == ("auto-test", "autonomy", "abcdef1")
            return _commit()

        monkeypatch.setattr(server, "get_session_worktree_commit_detail", fake_detail)

        resp = test_client.get("/api/worktrees/auto-test/autonomy/commits/abcdef1")

        assert resp.status_code == 200
        data = resp.json()
        assert data["sha"] == "abcdef1234567890"
        assert data["patch"] == "diff --git a/file b/file"

    def test_changes_detail_endpoint_returns_patch(self, test_client, monkeypatch):
        server, _fake = _install_fake_monitor(
            monkeypatch,
            [_row(dirty=True, dirty_files=[GitFileChange(status="M", path="dirty.txt")])],
        )

        def fake_detail(session_name, repo_name):
            assert (session_name, repo_name) == ("auto-test", "autonomy")
            return server.WorktreeDirtyDetail(
                files=[GitFileChange(status="M", path="dirty.txt", additions=4, deletions=1)],
                patch="diff --git a/dirty.txt b/dirty.txt",
            )

        monkeypatch.setattr(server, "get_session_worktree_dirty_detail", fake_detail)

        resp = test_client.get("/api/worktrees/auto-test/autonomy/changes")

        assert resp.status_code == 200
        assert resp.json() == {
            "files": [{
                "status": "M",
                "path": "dirty.txt",
                "additions": 4,
                "deletions": 1,
                "is_dir": False,
            }],
            "patch": "diff --git a/dirty.txt b/dirty.txt",
        }

    def test_pr_diff_endpoint_returns_integrated_patch(self, test_client, monkeypatch):
        """``GET /api/worktrees/{session}/{repo}/pr-diff`` returns the
        ``merge-base..HEAD`` integrated diff in the same shape as
        ``/changes``. Powers the auto-r098a PR-mode review overlay."""
        server, _fake = _install_fake_monitor(monkeypatch, [_row(live=True)])

        def fake_detail(session_name, repo_name, *, base_sha=None, head_sha=None):
            assert (session_name, repo_name) == ("auto-test", "autonomy")
            return server.WorktreeDirtyDetail(
                files=[
                    GitFileChange(status="M", path="a.txt", additions=8, deletions=2),
                    GitFileChange(status="A", path="b.txt", additions=3, deletions=0),
                ],
                patch="diff --git a/a.txt b/a.txt\ndiff --git a/b.txt b/b.txt",
            )

        monkeypatch.setattr(server, "get_session_worktree_integrated_diff", fake_detail)

        resp = test_client.get("/api/worktrees/auto-test/autonomy/pr-diff")

        assert resp.status_code == 200
        body = resp.json()
        assert body["patch"].startswith("diff --git a/a.txt")
        assert body["files"] == [
            {"status": "M", "path": "a.txt", "additions": 8, "deletions": 2, "is_dir": False},
            {"status": "A", "path": "b.txt", "additions": 3, "deletions": 0, "is_dir": False},
        ]

    def test_pr_diff_endpoint_surfaces_workspace_error_as_404(self, test_client, monkeypatch):
        from tools.dashboard import server

        def fake_detail(*_args, **_kwargs):
            raise WorkspaceError("could not resolve base ref")

        monkeypatch.setattr(server, "get_session_worktree_integrated_diff", fake_detail)

        resp = test_client.get("/api/worktrees/missing/autonomy/pr-diff")

        assert resp.status_code == 404
        assert "could not resolve base ref" in resp.json()["error"]

    def test_commit_merge_endpoint_merges_selected_sha_and_invalidates_repo(self, test_client, monkeypatch):
        server, fake = _install_fake_monitor(monkeypatch, [_row()])
        called = {}

        def fake_merge(session_name, repo_name, sha):
            called["args"] = (session_name, repo_name, sha)
            return {"commit": "abcdef1234567890", "message": "Add worktree dashboard"}

        monkeypatch.setattr(server, "merge_session_worktree_commit", fake_merge)
        resp = test_client.post("/api/worktrees/auto-test/autonomy/commits/abcdef1/merge")

        assert resp.status_code == 200
        assert resp.json() == {
            "ok": True,
            "commit": "abcdef1234567890",
            "message": "Add worktree dashboard",
        }
        assert called["args"] == ("auto-test", "autonomy", "abcdef1")
        assert fake.repo_invalidations == [("autonomy", "commit-merge")]
        assert fake.refresh_count == 0

    def test_commit_merge_endpoint_writes_worktree_merge_timeline_row(
        self, test_client, monkeypatch,
    ):
        """Bead auto-ecmss: commit-merge writes a row with reason='commit-merge'."""
        server, _fake = _install_fake_monitor(monkeypatch, [_row()])

        def fake_merge(_session_name, _repo_name, _sha):
            return {
                "commit": "abcdef1234567890",
                "message": "Add worktree dashboard",
                "target_repo": "/repo",
                "target_branch": "master",
            }

        monkeypatch.setattr(server, "merge_session_worktree_commit", fake_merge)
        captured = {}

        def fake_record(**kwargs):
            captured.update(kwargs)
            return f"wt-{kwargs['commit_hash'][:12]}"

        monkeypatch.setattr(server, "record_worktree_merge_run", fake_record)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/commits/abcdef1/merge")

        assert resp.status_code == 200
        assert captured["reason"] == "commit-merge"
        assert captured["commit_hash"] == "abcdef1234567890"
        assert captured["commit_message"] == "Add worktree dashboard"
        assert captured["container_name"] == "auto-test"
        # No row lookup on this endpoint, so branch falls back to the
        # session/* convention.
        assert captured["branch"] == "session/auto-test"
        assert captured["branch_base"] == "master"

    def test_commit_merge_endpoint_swallows_timeline_writer_failure(
        self, test_client, monkeypatch,
    ):
        server, _fake = _install_fake_monitor(monkeypatch, [_row()])

        def fake_merge(_session_name, _repo_name, _sha):
            return {
                "commit": "abcdef1234567890",
                "message": "ok",
                "target_repo": "/repo",
                "target_branch": "master",
            }

        def boom(**_kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(server, "merge_session_worktree_commit", fake_merge)
        monkeypatch.setattr(server, "record_worktree_merge_run", boom)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/commits/abcdef1/merge")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_cherry_pick_endpoint_writes_worktree_merge_timeline_row(
        self, test_client, monkeypatch,
    ):
        """Bead auto-ecmss: cherry-pick writes a row with reason='cherry-pick'."""
        server, _fake = _install_fake_monitor(
            monkeypatch,
            [_row(cherry_pick_eligible=True, cherry_pick_commit="abcdef1234567890")],
        )

        def fake_cherry_pick(_session_name, _repo_name):
            return {
                "commit": "fedcba9876543210",
                "source_commit": "abcdef1234567890",
                "message": "Trim header padding",
                "target_repo": "/repo",
                "target_branch": "master",
            }

        monkeypatch.setattr(server, "cherry_pick_session_worktree", fake_cherry_pick)

        async def fake_signal(*_args, **_kwargs):
            return None

        monkeypatch.setattr(
            server, "_signal_session_merge_celebration", fake_signal,
        )

        captured = {}

        def fake_record(**kwargs):
            captured.update(kwargs)
            return f"wt-{kwargs['commit_hash'][:12]}"

        monkeypatch.setattr(server, "record_worktree_merge_run", fake_record)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/cherry-pick")

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["commit"] == "fedcba9876543210"
        assert captured["reason"] == "cherry-pick"
        assert captured["commit_hash"] == "fedcba9876543210"
        assert captured["commit_message"] == "Trim header padding"
        assert captured["container_name"] == "auto-test"
        assert captured["branch"] == "session/auto-test"
        assert captured["branch_base"] == "master"

    def test_cherry_pick_endpoint_notifies_inline_and_invalidates_repo(
        self, monkeypatch,
    ):
        server, fake = _install_fake_monitor(
            monkeypatch,
            [_row(cherry_pick_eligible=True, cherry_pick_commit="abcdef1234567890")],
        )

        def fake_cherry_pick(_session_name, _repo_name):
            return {
                "commit": "fedcba9876543210",
                "source_commit": "abcdef1234567890",
                "message": "Trim header padding",
                "target_repo": "/repo",
                "target_branch": "master",
            }

        signal_calls = []

        async def fake_signal(**kwargs):
            signal_calls.append(kwargs)

        captured = {}

        def fake_record(**kwargs):
            captured.update(kwargs)
            return f"wt-{kwargs['commit_hash'][:12]}"

        class _Request:
            path_params = {"session": "auto-test", "repo": "autonomy"}

        monkeypatch.setattr(server, "cherry_pick_session_worktree", fake_cherry_pick)
        monkeypatch.setattr(server, "_signal_session_merge_celebration", fake_signal)
        monkeypatch.setattr(server, "record_worktree_merge_run", fake_record)
        resp = asyncio.run(server.api_worktree_cherry_pick(_Request()))

        assert resp.status_code == 200
        assert json.loads(resp.body)["ok"] is True
        # Notification + timeline are delivered INLINE, before the response
        # returns — so a merge that hot-reloads the server can't kill them
        # (the f6bf4e0d race). This is the fix.
        assert signal_calls[0]["kind"] == "cherry-pick"
        assert captured["reason"] == "cherry-pick"
        assert captured["commit_hash"] == "fedcba9876543210"
        assert resp.background is None
        assert fake.repo_invalidations == [("autonomy", "cherry-pick")]
        assert fake.refresh_count == 0

    def test_dashboard_ui_crosstalk_await_delivery_uses_blocking_sender(
        self, monkeypatch,
    ):
        """With await_delivery=True the paste is awaited (tmux_send_awaited) so
        the caller can guarantee the keystrokes landed before a hot-reload;
        the default stays fire-and-forget (tmux_send)."""
        from tools.dashboard import server

        monkeypatch.setattr(server, "_tmux_session_exists", lambda name: True)
        awaited, fire = [], []

        async def fake_awaited(target, message):
            awaited.append(target)

        async def fake_fire(target, message):
            fire.append(target)

        monkeypatch.setattr(server, "tmux_send_awaited", fake_awaited)
        monkeypatch.setattr(server, "tmux_send", fake_fire)
        monkeypatch.setattr(server.auth_db, "insert_message", lambda *a, **k: None)

        asyncio.run(server._send_dashboard_ui_crosstalk("sessX", "hi", await_delivery=True))
        assert awaited == ["sessX"] and fire == []

        asyncio.run(server._send_dashboard_ui_crosstalk("sessY", "hi"))
        assert fire == ["sessY"]

    def test_merge_celebration_logs_when_target_tmux_absent(
        self, monkeypatch, caplog,
    ):
        """A missing target tmux must LOG (not silently swallow) — the silent
        drop was the invisible failure the operator could not diagnose."""
        from tools.dashboard import server

        monkeypatch.setattr(server, "_tmux_session_exists", lambda name: False)
        with caplog.at_level(logging.WARNING):
            asyncio.run(server._signal_session_merge_celebration(
                target_session="ghost-session",
                repo_name="autonomy",
                commit_sha="abc1234",
                commit_message="msg",
                kind="ff",
            ))
        assert any(
            "ghost-session" in r.getMessage() and "not delivered" in r.getMessage()
            for r in caplog.records
        )

    def test_cherry_pick_endpoint_swallows_timeline_writer_failure(
        self, test_client, monkeypatch,
    ):
        server, _fake = _install_fake_monitor(
            monkeypatch,
            [_row(cherry_pick_eligible=True, cherry_pick_commit="abcdef1234567890")],
        )

        def fake_cherry_pick(_session_name, _repo_name):
            return {
                "commit": "fedcba9876543210",
                "source_commit": "abcdef1234567890",
                "message": "Trim header padding",
                "target_repo": "/repo",
                "target_branch": "master",
            }

        async def fake_signal(*_args, **_kwargs):
            return None

        def boom(**_kwargs):
            raise RuntimeError("dispatch.db locked")

        monkeypatch.setattr(server, "cherry_pick_session_worktree", fake_cherry_pick)
        monkeypatch.setattr(
            server, "_signal_session_merge_celebration", fake_signal,
        )
        monkeypatch.setattr(server, "record_worktree_merge_run", boom)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/cherry-pick")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_commit_merge_endpoint_returns_structured_rebase_required_payload(self, test_client, monkeypatch):
        server, fake = _install_fake_monitor(monkeypatch, [_row(ff=False, live=True)])

        def fake_merge(_session_name, _repo_name, _sha):
            raise RebaseRequiredError(
                target_branch="master",
                commits_behind=3,
                fork_sha="2d10a47deadbeef",
                session_live=True,
            )

        monkeypatch.setattr(server, "merge_session_worktree_commit", fake_merge)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/commits/abcdef1/merge")

        assert resp.status_code == 409
        assert resp.json() == {
            "error": "rebase_required",
            "message": "Parent has advanced 3 commits, rebase required before merge.",
            "commits_behind": 3,
            "session_live": True,
            "target_branch": "master",
            "fork_sha": "2d10a47deadbeef",
        }
        assert fake.refresh_count == 0

    def test_cleanup_endpoint_calls_workspace_cleanup_and_invalidates(self, test_client, monkeypatch):
        server, fake = _install_fake_monitor(monkeypatch, [_row()])
        called = {}

        def fake_cleanup(session_name, *, force=False, worktrees_dir):
            called["args"] = (session_name, force)
            called["worktrees_dir"] = worktrees_dir
            return CleanupResult(
                removed=["/tmp/worktrees/auto-test/autonomy"],
                preserved=[("/tmp/worktrees/auto-test/widgets", "local commits")],
                errors=[],
            )

        monkeypatch.setattr(server, "cleanup_session_worktrees", fake_cleanup)

        resp = test_client.post("/api/worktrees/auto-test/cleanup", json={"force": True})

        assert resp.status_code == 200
        assert resp.json() == {
            "ok": True,
            "removed": ["/tmp/worktrees/auto-test/autonomy"],
            "preserved": [
                {
                    "path": "/tmp/worktrees/auto-test/widgets",
                    "reason": "local commits",
                },
            ],
            "errors": [],
        }
        assert called["args"] == ("auto-test", True)
        assert fake.refresh_count == 0
        assert fake.invalidations == [("auto-test", "autonomy", "cleanup")]

    def test_discard_endpoint_calls_repo_cleanup_and_invalidates(self, test_client, monkeypatch):
        server, fake = _install_fake_monitor(monkeypatch, [_row(dirty=True)])
        called = {}

        def fake_cleanup(session_name, repo_name, *, force=False, worktrees_dir):
            called["args"] = (session_name, repo_name, force)
            called["worktrees_dir"] = worktrees_dir
            return CleanupResult(
                removed=["/tmp/worktrees/auto-test/autonomy"],
                preserved=[],
                errors=[],
            )

        monkeypatch.setattr(server, "cleanup_session_worktree", fake_cleanup)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/discard")

        assert resp.status_code == 200
        assert resp.json() == {
            "ok": True,
            "removed": ["/tmp/worktrees/auto-test/autonomy"],
            "preserved": [],
            "errors": [],
        }
        assert called["args"] == ("auto-test", "autonomy", True)
        assert fake.refresh_count == 0
        assert fake.invalidations == [("auto-test", "autonomy", "discard")]

    def test_discard_endpoint_surfaces_live_worktree_rejection(self, test_client, monkeypatch):
        server, _fake = _install_fake_monitor(monkeypatch, [_row(dirty=True, live=True)])

        def fake_cleanup(_session_name, _repo_name, *, force=False, worktrees_dir):
            assert force is True
            raise WorkspaceError("cannot discard live worktree for session auto-test")

        monkeypatch.setattr(server, "cleanup_session_worktree", fake_cleanup)

        resp = test_client.post("/api/worktrees/auto-test/autonomy/discard")

        assert resp.status_code == 409
        assert resp.json()["error"] == "cannot discard live worktree for session auto-test"


class TestWorktreePage:
    def test_worktrees_page_shell_and_fragment_render(self, test_client):
        shell = test_client.get("/worktrees")
        assert shell.status_code == 200
        assert "/static/js/pages/worktrees.js" in shell.text
        assert "/static/vendor/highlightjs/highlight-11.11.1.min.js" in shell.text
        assert "/static/vendor/highlightjs/github-dark-11.11.1.min.css" in shell.text
        assert 'href="/worktrees"' in shell.text

        fragment = test_client.get("/pages/worktrees")
        assert fragment.status_code == 200
        html = fragment.text
        assert "worktreesPage()" in html
        assert 'data-testid="worktrees-table"' in html
        assert 'data-testid="review-commit-button"' in html
        assert 'data-testid="discard-dirty-button"' in html
        assert 'data-testid="worktree-commit-merge-button"' in html

    def test_static_js_wires_polling_and_actions(self):
        js = (JS_DIR / "pages" / "worktrees.js").read_text()
        assert "fetch('/api/worktrees')" in js
        # Fetches are org-scoped: the page shows one organization at a time.
        assert "fetch('/api/worktrees/refresh' + orgQuery, { method: 'POST' })" in js
        assert "fetch('/api/worktrees' + orgQuery)" in js
        assert "fetch('/api/worktrees/orgs')" in js
        assert "localStorage.getItem('worktrees.org')" in js
        assert "_highlightDiffText(path, text)" in js
        assert "hljs.highlight(source, { language, ignoreIllegals: true })" in js
        assert "get uncommittedChangesCount()" in js
        assert "return this.rows.filter(row => row.is_dirty).length;" in js
        assert "if (item.row.is_dirty) return 'Uncommitted changes are present in this worktree';" not in js
        assert "'/api/worktrees/' + encodeURIComponent(row.session_name)" in js
        assert "'/sync-base'" in js
        assert "dashboard.session.crosstalk.worktree.rebase" in js
        assert "'/request-rebase'" not in js
        assert "rebase_required" in js
        assert "canDiscardDirtyRow(row)" in js
        assert "fitPath(path, el)" in js
        assert "repoName(row)" in js
        assert "row.repo_name === 'autonomy'" in js
        assert "IntersectionObserver" in js
        assert "observeReviewTitleSentinel()" in js
        assert "'/commits/'" in js
        assert "'/merge'" in js
        assert "'/changes'" in js
        assert "'/discard'" in js
        assert "setInterval(() => {" in js
        assert "window.showToast" in js
        # Deeplink: the session-viewer's workspace-changes anchor lands
        # here with ?session=<tmux_name> and expects the review screen
        # to open directly. Without _handleDeeplink the page is just
        # the list view and the operator has to find their row.
        assert "_handleDeeplink()" in js
        assert "params.get('session')" in js
        assert "this.sessionReviewItems = this.buildSessionReviewItems(this.sessionReviewRows);" in js
        assert "await this.openSessionReviewAt(0);" in js

    def test_session_overlay_navigation_spans_rows_and_dirty_changes(self):
        js = (JS_DIR / "pages" / "worktrees.js").read_text()
        overlay = _rendered_template("partials", "worktree-review-overlays.html")

        assert "sessionReviewItems: []" in js
        assert "buildSessionReviewItems(rows)" in js
        assert "if (row.is_dirty) items.push({ kind: 'dirty', row });" in js
        assert "await this.openSessionReviewAt(0);" in js
        assert "detailGeneration = ++this.reviewDetailGeneration" in js
        assert "this.reviewDetailGeneration !== detailGeneration" in js
        assert 'data-testid="session-review-pager"' in overlay
        assert "'change ' + (sessionReviewIndex + 1) + ' of ' + sessionReviewItems.length" in overlay
        assert "!sessionReviewActive && selectedCommit.row.session_live" in overlay
        assert '@click="closeReviewOverlay()"' in overlay

    def test_mcp_approval_uses_request_and_dashboard_defaults(self):
        js = (JS_DIR / "pages" / "worktrees.js").read_text()
        assert "const requestedOrg = String(req.requested_org || '').trim();" in js
        assert "const defaultOrg = String(r.default_org || '').trim();" in js
        # No literal org fallback (auto-2v6ay.2): requested, then default,
        # then the first real org.
        assert "orgs.includes('autonomy') ? 'autonomy'" not in js
        assert "req.requested_level : 'read'" in js
        assert "ttl: '86400'" in js
        assert "autonomyOrg: ''" not in js

    def test_spa_router_knows_worktrees_route(self):
        app_js = (JS_DIR.parent / "app.js").read_text()
        assert "renderWorktreesFragment" in app_js
        assert "fetch('/pages/worktrees')" in app_js
        assert "path === '/worktrees'" in app_js
        assert "async function route(" in app_js
        assert "await _checkVersion();" in app_js
        assert "data-hard-reload" in app_js
        assert "_watchWorktreesBoot" not in app_js
        # Worktrees should not own a bespoke reload path. The generic fatal
        # refresh modal in app.js is allowed to call reload for all routes.
        assert "data-testid', 'fatal-modal-refresh'" in app_js

    def test_link_decision_handlers_forward_both_arguments(self):
        """The link signer takes ``(self, req, options)``. A handler once
        passed only ``req``, which landed in ``self`` and left ``req``
        undefined, so every revoke Approve crashed client-side and read as a
        decline. The signer now lives in components/link-signing.js
        (auto-fkhq0.10a) and its one caller is the Central link review."""
        worktrees = (JS_DIR / "pages" / "worktrees.js").read_text()
        signing = (JS_DIR / "components" / "link-signing.js").read_text()
        central = (JS_DIR / "components" / "link-central-approval.js").read_text()
        assert "_signLinkDecision" not in worktrees
        assert "export async function _signLinkDecision(self, req, {" in signing
        assert "sign(null, sheet.approval, options)" in central

    def test_revoke_decision_path_has_its_own_shape(self):
        """The revoke path is not the publish path: its envelope payload must
        be EMPTY (the server refuses anything else), its retained-authority
        match reads the frozen org_uuid (the empty payload carries none), and
        it unlocks through the ONE shared factor-aware control. Each absence
        once broke the approve (2026-07-30)."""
        signing = (JS_DIR / "components" / "link-signing.js").read_text()
        central = (JS_DIR / "components" / "link-central-approval.js").read_text()
        assert "const isRevoke = req.op === 'revoke';" in signing
        assert "req.orgUuid || (" in signing
        assert "orgUuid: signing?.org_uuid || null," in central
        assert "await import('../ceremony/open-root.js')" in signing
        assert "session.signOnWithRootSeed(opened.seed, opened.rootPub, {\n" in signing
        assert "org: req.orgSlug, requireServingRuntime: true," in signing
        assert "(isOrgJoin || isOrgFollow || isRevoke) ? { envelope } : { envelope, ttl }" in signing

    def test_share_links_sign_tunnel_pop_bytes_not_registry_bytes(self):
        """D19 (Codex finding #3): a share-link approval must sign the tunnel
        proof-of-possession bytes (TUNNEL + a /control path) that the
        dashboard's _verify_local_publish_authority reconstructs, not the
        registry method/path. The browser and executor must agree on these
        exact strings. The signer lives in components/link-signing.js."""
        js = (JS_DIR / "components" / "link-signing.js").read_text()
        assert "const signMethod = 'TUNNEL'" in js
        assert "'/control/revoke-link' : '/control/create-link'" in js
        assert "const isOrgJoin = !isRevoke && rr.payload && rr.payload.target_type === 'org:join'" in js
        # org:follow takes no duration (auto-eky23): no TTL signed or sent.
        assert "const isOrgFollow = !isRevoke && rr.payload && rr.payload.target_type === 'org:follow'" in js
        assert "(isOrgJoin || isOrgFollow || isRevoke) ? { envelope } : { envelope, ttl }" in js
        assert "signer.signRegistryRequest(" in js
        assert "signMethod, signPath, payload, { org: req.orgSlug }" in js

    def test_template_uses_required_status_labels(self):
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()
        assert "LIVE" in js
        assert "ORPHANED" in js
        assert "DEAD-CLEAN" in js
        assert "Worktrees" in template
        assert "Commits" in template
        assert "Changes" in template
        assert "Sync Worktree to Latest" in template
        assert "Request Rebase" in template
        assert 'data-testid="rebase-required-dialog"' in template
        assert 'x-markdown="selectedCommit.commit.body"' in template
        assert 'x-text="fitPath(file.path, $el)"' in template
        assert 'x-text="repoName(item.row)"' in template
        assert 'x-text="row.session_title"' in template
        # Design 255aeae1 v5: the card meta line dropped the companion-commit
        # chip and the LIVE/ORPHANED text badges — liveness is the dot on the
        # session chip. The status helpers survive for the review overlay.
        assert "changesCompanionCommitLabel(row)" not in template
        assert 'data-testid="worktree-session-chip"' in template
        assert "row.session_live ? 'bg-emerald-400' : 'bg-slate-500'" in template
        assert 'x-text="tile(uncommittedChangesCount, true)"' in template
        assert 'data-testid="worktree-merge-disabled-reason"' in template
        assert 'x-show="canDiscardDirtyRow(row)"' in template
        assert 'x-text="refreshing ? \'Refreshing...\' : \'Refresh\'"' in template
        # Design d993646a: Refresh is a plain button teleported into the
        # global toolbar (#app-topbar-slot) — the hard-reload anchor is gone.
        assert '@click="refresh(true)"' in template
        assert 'x-teleport="#app-topbar-slot"' in template
        # The org select is the shared x-org-picker, carrying the test id.
        assert "testId: 'worktrees-org-select'" in template
        assert template.lstrip().startswith('<div data-testid="worktrees-fragment-root">')
        assert '<style>' in template
        assert '<div x-data="worktreesPage()"' in template
        assert "worktreesBooted" not in js
        assert 'x-show="!refreshing"' not in template
        assert 'x-show="refreshing"' not in template
        assert "Are you sure you want to delete this Worktree?" in template
        # Session badge in the review screen links back to the session
        # viewer for live rows — both the commit-review and the
        # dirty-review badge route to /session/<project>/<tmux>.
        assert "selectedCommit.row.session_project" in template
        assert "selectedDirtyRow.session_project" in template
        assert "'/session/' + encodeURIComponent(selectedCommit.row.session_project)" in template
        assert "'/session/' + encodeURIComponent(selectedDirtyRow.session_project)" in template
        assert 'x-ref="dirtyDetailScroller"' in template
        assert 'x-ref="commitTitleSentinel"' in template
        assert 'x-ref="dirtyTitleSentinel"' in template
        assert 'x-ref="dirtyTitleBar"' in template
        assert 'x-ref="dirtyFilesHeader"' in template
        assert 'class="worktree-diff-code hljs whitespace-pre px-2 pr-3"' in template
        assert 'x-html="line.html || \'&nbsp;\'"' in template

    def test_style_first_fragments_have_wrapper_root(self):
        worktrees = _rendered_template("pages", "worktrees.html").lstrip()
        collab = (TEMPLATE_DIR / "pages" / "collab.html").read_text().lstrip()
        design_plugin = (
            TEMPLATE_DIR.parent / "plugins" / "design_studio" / "page.html"
        ).read_text().lstrip()

        assert worktrees.startswith('<div data-testid="worktrees-fragment-root">')
        assert collab.startswith('<div data-testid="collab-fragment-root">')
        assert design_plugin.startswith('<link rel="stylesheet" href="/static/plugins/design_studio/page.css">')
        assert '<div data-testid="design-studio-fragment-root"' in design_plugin

    def test_pr_badge_template_and_helpers_wired(self):
        """The PR badge fragment from the settled design (3435e03f) is in
        the template and the Alpine helpers ``rowPrs`` / ``prBadgeClass`` /
        ``prDotClass`` / ``prIsFlashing`` are wired in worktrees.js.

        Post-binding migration (auto-nrqbs): badges loop over
        ``rowPrs(item.row)`` to support stacked PRs; the singular
        ``rowPr`` survives as a back-compat alias for first-or-null.
        """
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        # Design 255aeae1 v5: the commit card wears ONE badge — the bottom
        # of the stack — with extra depth folded in as a dimmed "+N". The
        # PRs view still renders one badge per PR.
        assert 'data-testid="pr-badge"' in template
        assert 'x-if="rowPr(item.row)"' in template
        assert ':class="prBadgeClass(rowPr(item.row))"' in template
        assert 'x-text="rowPrBadgeExtra(item.row)"' in template
        assert 'x-for="pr in item.prs"' in template
        assert ':class="prBadgeClass(pr)"' in template
        assert ':class="prDotClass(pr)"' in template

        # Helpers expose both plural ``rowPrs`` and singular ``rowPr``.
        assert "rowPrs(row) {" in js
        assert "rowPr(row) {" in js
        assert "row.source_control" in js
        # Adapter: cache → flat pr shape, with derived state/checks.
        assert "_adaptReview(review, mode) {" in js
        assert "running: !!review.running" in js
        assert "pr_checks: checks" in js
        # Visual classes come straight from the design — green is passing,
        # yellow is the not-passing color, animate-pulse is the running
        # overlay (only on green when watch is active).
        assert "border-emerald-300/20 bg-emerald-300/10 text-emerald-100" in js
        assert "border-amber-300/20 bg-amber-300/10 text-amber-100" in js
        assert "bg-emerald-300" in js
        assert "bg-amber-200" in js
        assert "animate-pulse" in js

    def test_check_tooltip_popover_wired(self):
        """The rich check-tooltip popover (settled design 3435e03f, lines
        779-788) replaces the native ``title`` attribute on each
        navigator disc. Hover/focus opens it; click-outside / Escape
        closes it; click-on-disc toggles."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        # Tooltip element with the right anchor + transition.
        assert 'data-testid="check-tooltip"' in template
        assert 'x-show="checkTooltip.visible"' in template
        assert "x-transition.opacity.duration.75ms" in template
        assert "'left:' + checkTooltip.x + 'px; top:' + checkTooltip.y + 'px;'" in template
        # Outside-click + Escape close.
        assert '@click.window="hideCheckTooltip()"' in template
        assert '@keydown.escape.window="hideCheckTooltip()"' in template
        # Discs bind hover/focus/click — no native ``title`` attribute.
        assert '@mouseenter="showCheckTooltip($event, check)"' in template
        assert '@mouseleave="hideCheckTooltip()"' in template
        assert '@focus="showCheckTooltip($event, check)"' in template
        assert '@click.stop.prevent="toggleCheckTooltip($event, check)"' in template
        # The old native title attribute must be gone (we replaced it
        # specifically because it didn't carry the rich detail body).
        assert ":title=\"check.label" not in template

        # JS state + helpers exist.
        assert "checkTooltip:" in js
        assert "showCheckTooltip(event, check) {" in js
        assert "hideCheckTooltip()" in js
        assert "toggleCheckTooltip(event, check) {" in js
        assert "tooltipAnchorPoint(event)" in js
        assert "describeCheckStatus(status) {" in js
        # Tooltip text format matches the design ("label — passing/running/...").
        assert "describeCheckStatus(check.status)" in js

    def test_pr_review_overlay_wired(self):
        """The overlay (settled design 3435e03f, lines 460+) renders the
        PR title/body + integrated diff when ``selectedCommit.prMode``
        is true. PR-row click on the navigator opens this view; pager
        and per-commit merge buttons are hidden in PR mode."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        # Template fork on isPrReview().
        assert "isPrReview()" in template
        assert 'data-testid="review-pr-badge"' in template
        # Pager + commit-merge buttons gated off in PR mode.
        assert '!isPrReview() && selectedCommit.total > 1' in template
        assert '!isPrReview() && supportsDashboardMerge' in template
        # PR badge in the overlay header reuses prBadgeClass / prDotClass.
        assert ':class="prBadgeClass(selectedCommit.pr)"' in template
        assert ':class="prDotClass(selectedCommit.pr)"' in template
        assert "'PR #' + selectedCommit.pr.number" in template

        # JS: openReviewPr now actually fetches /pr-diff and slots the
        # integrated diff into selectedCommit with prMode: true. Stack
        # support (auto-nrqbs) added an explicit ``pr`` arg so per-PR
        # navigator clicks can scope ``?review_id=`` to the right row.
        assert "openReviewPr(row, pr, options)" in js
        assert "'/pr-diff'" in js
        assert "prMode: true" in js
        assert "isPrReview()" in js
        # PR-mode commit subject comes from the PR title; body from PR body.
        assert "subject: pr.title" in js
        assert "body: pr.body" in js

    def test_pr_review_stale_banner_wired(self):
        """PR-mode Review should surface the backend's stale diff signal
        instead of silently rendering an empty or misleading diff."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert 'data-testid="review-pr-stale-banner"' in template
        assert 'isPrReview() && selectedCommit.commit.stale' in template
        assert "Refresh required" in template
        assert "selectedCommit.commit.stale_reason" in template
        assert "Refresh PR state and reopen Review." in template

        assert "stale: false" in js
        assert "stale_reason: ''" in js
        assert "stale: !!detail.stale" in js
        assert "stale_reason: detail.reason || ''" in js

    def test_per_row_refresh_button_wired(self):
        """The review overlay's Refresh button posts to the per-row
        force-GET endpoint — restoring the operator's force-fetch
        affordance after the top-level refresh became local-git only.
        """
        template = _rendered_template("pages", "worktrees.html")
        shared_overlay = _rendered_template("partials", "worktree-review-overlays.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        # Button rendered in both overlay entry paths + disabled-while-loading wired.
        assert 'data-testid="review-overlay-refresh-button"' in template
        assert 'data-testid="review-overlay-refresh-button"' in shared_overlay
        assert 'rowRefreshing' in template
        assert 'rowRefreshing' in shared_overlay
        assert "@click=\"refreshSelectedRow()\"" in template
        assert "@click=\"refreshSelectedRow()\"" in shared_overlay

        # JS handler exists and POSTs to the per-row endpoint.
        assert "refreshSelectedRow()" in js
        assert "rowRefreshing" in js
        assert "'/refresh'" in js
        assert "method: 'POST'" in js
        # Updates this.rows in place so the cards page also sees fresh
        # state without waiting for the next /api/worktrees poll.
        assert "this.rows.splice(idx, 1, updated)" in js
        assert "this.syncOverlayRows()" in js

    def test_merge_confetti_is_viewport_fixed_outside_commit_dialog(self):
        """Merge/cherry-pick celebration should not be anchored to the
        bottom action row, and closing the commit dialog should not unmount
        the burst before it finishes.
        """
        template = _rendered_template("pages", "worktrees.html")
        shared_overlay = _rendered_template("partials", "worktree-review-overlays.html")
        base = (TEMPLATE_DIR / "base.html").read_text()

        for markup in (template, shared_overlay):
            assert 'data-testid="worktree-merge-confetti-layer"' in markup
            assert 'fixed inset-0' in markup
            assert 'top-1/2' in markup
            assert '-top-16' not in markup

        assert "@keyframes mergeConfettiBurst" in base
        assert ".merge-confetti-piece" in base

    def test_cherry_pick_closes_dialog_without_waiting_for_cached_refresh(self):
        """Cherry-pick success must close the dialog directly. A stale
        /api/worktrees cache response can still contain the just-picked
        commit while the server's background refresh is running.
        """
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert "markCherryPickedRowLanded(row)" in js
        assert "cherry_pick_eligible: false" in js
        assert "cherry_pick_commit: null" in js
        assert "this.selectedCommit = null;" in js
        assert "refresh(manual, options)" in js
        assert "suppressErrorToast" in js
        assert "this.refresh(false, { suppressErrorToast: true })" in js

    def test_pr_state_note_replaces_empty_state_cta(self):
        """Discovery runs inside the page Refresh (auto-jwbgb), so cards
        state facts instead of asking for clicks: an authoritative
        snapshot with zero PRs renders a quiet note; no snapshot renders
        nothing; the per-card Check-for-PRs CTA is gone everywhere."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert 'data-testid="pr-empty-state-cta"' not in template
        assert "Check for PRs" not in template
        assert 'data-testid="pr-state-note"' in template
        assert 'item.row.source_control && !rowPrs(item.row).length' in template
        assert "No linked PRs for this branch." in template
        assert "GitHub is not configured for this repo." in template
        assert "sourceControlUnavailable(row) {" in js

        # The row-scoped force-refresh path survives (overlay Refresh).
        assert "cardRefreshing: {}" in js
        assert "isCardRefreshing(row) {" in js
        assert "async _refreshRowFromServer(row) {" in js
        assert "async refreshRowSourceControl(row) {" in js
        assert "delete this.cardRefreshing[key];" in js

    def test_pr_nag_controls_wired(self):
        """The card-level Silent / Nag All Changes / Nag When Done
        controls (settled design 3435e03f, lines 485-498) bind to the
        rowNagMode / setNagMode helpers and route writes through
        PUT /api/worktrees/{session}/{repo}/watch."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        # All three buttons render with the design's labels.
        assert 'data-testid="pr-nag-controls"' in template
        assert 'data-testid="pr-nag-silent"' in template
        assert 'data-testid="pr-nag-all"' in template
        assert 'data-testid="pr-nag-done"' in template
        assert ">Silent<" in template
        assert ">Nag All Changes<" in template
        assert ">Nag When Done<" in template
        # Buttons drive setNagMode with the backend's mode strings.
        assert "setNagMode(item.row, 'silent')" in template
        assert "setNagMode(item.row, 'nag_all')" in template
        assert "setNagMode(item.row, 'nag_done')" in template

        # JS helpers exist and read source_control.watch.mode.
        assert "rowNagMode(row) {" in js
        assert "row.source_control && row.source_control.watch" in js
        assert "nagButtonClass(row, mode) {" in js
        assert "setNagMode(row, mode) {" in js
        # Watch writes go through the new endpoint.
        assert "'/watch'" in js
        assert "method: 'PUT'" in js
        # rowPr derives watch_active from nag mode (not literal false).
        assert "mode !== 'silent'" in js

    def test_pr_navigator_template_and_helpers_wired(self):
        """The on-card PR/commit navigator (settled design 3435e03f, lines
        205-258) renders only when the row has a PR, exposes grouped PR
        sections with nested commit rows, and ties click handlers to
        ``openReviewPr`` / ``openReviewCommit``."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        # Navigator gate: renders when at least one PR is bound to the row.
        assert 'data-testid="pr-navigator"' in template
        assert 'data-testid="pr-navigator-pr-row"' in template
        assert 'data-testid="pr-navigator-commit-row"' in template
        assert 'data-testid="pr-navigator-commit-stats"' in template
        assert 'data-testid="pr-navigator-merge-summary"' in template
        assert 'data-testid="pr-navigator-unlinked-row"' in template
        # Groups come from rowReviewGroups (one PR section per binding,
        # plus an optional Unlinked commits section).
        assert 'x-if="rowPrs(item.row).length"' in template
        assert 'x-for="group in rowReviewGroups(item.row)"' in template
        assert 'x-for="entry in groupCardEntries(item.row, group)"' in template
        assert '@click="openReviewPr(item.row, group.pr)"' in template
        assert '@click="openReviewCommit(item.row, entry.index)"' in template
        # Both rows render the icon disc strip with checkIconClass coloring.
        assert ':class="checkIconClass(check.status)"' in template
        assert 'x-text="check.icon"' in template
        # PR row uses rowPrChecks(item.row, pr) (per-PR checks); commit
        # rows use reviewCommitChecks, grouped under the owning PR.
        assert 'check in rowPrChecks(item.row, group.pr)' in template
        assert 'check in reviewCommitChecks(entry.commit)' in template
        assert 'x-text="commitStatsSummary(entry.commit)"' in template

        # Helpers exist with the expected shapes.
        assert "hasStackedPrs(row) {" in js
        assert "stackedCardCountLabel(row, total) {" in js
        assert "stackedCardSummary(row) {" in js
        assert "commitStatsSummary(commit) {" in js
        assert "isMergeCommit(commit) {" in js
        assert "mergeEntryBadge(entry) {" in js
        assert "mergeEntrySummary(entry) {" in js
        assert "rowReviewGroups(row) {" in js
        assert "groupCardEntries(row, group) {" in js
        assert "rowPrChecks(row, pr)" in js
        assert "reviewCommitChecks(_commit)" in js  # Returns [] until per-commit data lands.
        assert "checkIconClass(status) {" in js
        assert "openReviewPr(row, pr, options) {" in js
        assert "openReviewCommit(row, idx) {" in js
        assert "openReviewDefault(row) {" in js
        # Disc colors lifted from the design — emerald pass, amber running,
        # rose fail, white pending.
        assert "border-emerald-300/20 bg-emerald-300/12 text-emerald-100" in js
        assert "border-amber-300/20 bg-amber-300/12 text-amber-100" in js
        assert "border-rose-300/20 bg-rose-300/12 text-rose-100" in js

    def test_row_review_groups_prefers_commit_shas_then_safe_fallback(self):
        """Grouped PR rendering should use explicit commit_shas when the
        backend provides them, then fall back to conservative local
        boundary slicing and preserve leftovers as Unlinked commits."""
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert "commit_shas: Array.isArray(review.commit_shas) ? review.commit_shas.slice() : []" in js
        assert "const explicitShas = Array.isArray(pr.commit_shas) ? pr.commit_shas : [];" in js
        assert "const start = Math.max(" in js
        assert "label: 'Unlinked commits'" in js

    def test_stacked_rows_render_unified_card_body(self):
        """Design 255aeae1 v5: stacked cards read like normal cards — the
        stacked-summary placeholder body and the src→dst arrow rows are
        gone. Stack depth shows as the count chip, the "+N later commits"
        footer, and the dimmed "+N" inside the PR badge; the per-PR
        navigator below the body still steps through the stack."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert 'data-testid="stacked-pr-summary"' not in template
        # Cards show no merge target and no src→dst choreography; the
        # review overlay keeps its src→dst header (that's the screen
        # with the merge button, where the destination is load-bearing).
        assert 'x-text="targetBranch(item.row)"' not in template
        assert 'x-text="targetBranch(selectedCommit.row)"' in template
        assert 'x-text="stackedCardCountLabel(item.row, item.total)"' in template
        assert "' later commits in this stack'" in template
        assert 'x-text="sourceBranch(item.row)"' in template
        assert "rowPrBadgeExtra(row) {" in js
        assert "return prCount + ' PRs · ' + total + ' commits';" in js

    def test_stacked_merge_commits_collapse_into_subdued_summary_rows(self):
        """Stacked cards should stop rendering merge commits as full-weight
        commit rows. Consecutive merge commits collapse into a subdued
        summary entry keyed off the commit subject we already have."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert "return /^merge(\\b|:)/i.test(subject);" in js
        assert "kind: 'merge'" in js
        assert "mergeCluster.push(entry);" in js
        assert "mergeEntrySummary(entry)" in template
        assert "mergeEntryBadge(entry)" in template
        assert "entry.kind === 'merge'" in template

    def test_default_review_entry_prefers_pr_review(self):
        """Default review entry should land on PR status when review
        data exists, whether the operator entered from the page button,
        the session-viewer overlay, or the ?session= deeplink."""
        template = _rendered_template("pages", "worktrees.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert '@click="openReviewDefault(item.row)"' in template
        assert "async openReviewDefault(row) {" in js
        # The session-viewer overlay pages a row's items PR-first
        # (auto-at5hz); the ?session= deeplink picks a row with PRs first.
        assert "items.push({ kind: 'pr', row, pr: prs[0] });" in js
        assert "await this.openReviewPr(item.row, item.pr, { preserveSessionContext: true });" in js
        assert "const withPrs = matches.find((r) => this.rowPrs(r).length > 0);" in js
        assert "await this.openReviewDefault(withPrs);" in js

    def test_pr_mode_refresh_and_row_sync_preserve_pr_context(self):
        """Refreshing or syncing a PR-mode overlay should keep the
        operator centered on the selected PR instead of falling through
        to commit 1."""
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        assert "matchingRowPr(row, pr) {" in js
        assert "if (this.selectedCommit.prMode) {" in js
        assert "pr: nextPr," in js
        assert "const currentPr = prMode ? this.selectedCommit.pr : null;" in js
        assert "const refreshedPr = this.matchingRowPr(updated, currentPr);" in js
        assert "await this.openReviewPr(updated, refreshedPr);" in js

    def test_commit_review_overlay_shows_owning_pr_and_keeps_it_on_sync(self):
        """Commit-mode Review should keep the operator oriented inside a
        stacked row by showing which PR owns the selected commit and
        preserving that ownership across row syncs."""
        page_template = _rendered_template("pages", "worktrees.html")
        partial_template = _rendered_template("partials", "worktree-review-overlays.html")
        js = (JS_DIR / "pages" / "worktrees.js").read_text()

        for template in (page_template, partial_template):
            assert 'data-testid="review-commit-owning-pr-button"' in template
            assert '@click="openReviewPr(selectedCommit.row, selectedCommit.pr)"' in template
            assert "!isPrReview() && selectedCommit.pr" in template
            assert "owning pr" in template

        assert "prForCommitIndex(row, index) {" in js
        assert "pr: this.prForCommitIndex(row, safeIndex)," in js
        assert "const nextPr = this.prForCommitIndex(row, nextIndex);" in js
        assert "pr: nextPr," in js


# ── Worktrees row-scoped GitHub operation surface (auto-ltibi) ─────────


class _DockerExecRecorder:
    """Capture ``run_cli`` calls made by the GitHub capability service and replay scripted
    ``(stdout, stderr, returncode, timed_out)`` tuples in order.

    First inspect call is treated as the container liveness probe and is
    stubbed independently from gh invocations.
    """

    def __init__(self, *, container_running=True, gh_results=None):
        self.calls: list[list[str]] = []
        self.envs: list[dict | None] = []
        self._container_running = container_running
        self._gh_results = list(gh_results or [])

    async def run_cli(self, cmd, *, timeout=30, env=None):
        self.calls.append(list(cmd))
        self.envs.append(env)
        # docker inspect probe → liveness
        if cmd[:3] == ["docker", "inspect", "-f"]:
            running = "true" if self._container_running else "false"
            rc = 0 if self._container_running else 1
            return running, "", rc, False
        # docker exec ... gh ...  OR host-mode plain gh → scripted result
        if cmd[:2] == ["docker", "exec"] or cmd[:1] == ["gh"]:
            if not self._gh_results:
                raise AssertionError(
                    f"unexpected gh call with no scripted result: {cmd!r}"
                )
            return self._gh_results.pop(0)
        raise AssertionError(f"unexpected run_cli command: {cmd!r}")


def _live_row(session="auto-test", repo="autonomy"):
    return _row(session=session, repo=repo, live=True)


def _session_gh_argv(call: list[str], container: str) -> list[str]:
    """The gh argv of a ``docker exec`` into a session container.

    The call goes through ``session_exec_argv``: ``docker exec <container>``,
    then a step that loads the session's /run/secrets/env.* files (its
    CROSSTALK_TOKEN is not docker env), then the gh argv after
    ``autonomy-exec``. Asserts that exact wrapper and returns the gh argv."""
    from agents.session_launcher import session_exec_argv
    i = call.index("autonomy-exec")
    assert call[:i + 1] == session_exec_argv(container, [])
    gh = call[i + 1:]
    assert gh[:1] == ["gh"]
    return gh


def _install_github_stubs(
    monkeypatch,
    *,
    rows,
    container_running=True,
    gh_results=None,
    repo_slug="anchore/autonomy",
):
    """Stub the capability service for tests and return ``(wg, recorder, rows)``.

    The capability service no longer reaches into Dashboard caches —
    callers pass ``rows`` to each public op. Tests use the returned
    ``rows`` value to invoke ops with the same row list the recorder
    is rigged for.
    """
    from agents.capabilities.github import service as wg

    rows_list = list(rows)
    recorder = _DockerExecRecorder(
        container_running=container_running,
        gh_results=gh_results,
    )
    monkeypatch.setattr(wg, "run_cli", recorder.run_cli)
    monkeypatch.setattr(wg, "derive_repo_slug", lambda _path: repo_slug)
    return wg, recorder, rows_list


def _unmapped(owner, **_kw):
    """Stand-in resolver: no vault credential mapped for ``owner``."""
    from agents.capabilities.github import service as wg
    raise wg.GithubCredentialError(f"no mapping for {owner}", owner=owner)


class TestGithubHostExecution:
    """Host-mode gh execution (auto-rn1dp; credential by owner from the
    audited vault, auto-0zlbj): with a vault credential mapped for the
    repository's owner, the capability runs ``gh`` in the dashboard
    process — no docker exec, and DEAD rows become refreshable. Resolver
    unit tests: agents/capabilities/github/tests/test_credential.py."""

    def test_dead_row_refreshes_via_host_mode(self, monkeypatch):
        """The headline capability: a DEAD session's bound row fetches PR
        state by id with zero docker involvement — impossible before."""
        from agents.capabilities.github import service as wg

        dead = _row(session="auto-dead", repo="widgets_ng", live=False)
        recorder = _DockerExecRecorder(
            gh_results=[("{\"number\": 577}", "", 0, False)],
        )
        monkeypatch.setattr(wg, "run_cli", recorder.run_cli)
        from tools.dashboard import gh_broker

        def run_gh(args, env, cwd, timeout, secrets=()):
            out, err, code, timed_out = asyncio.run(
                recorder.run_cli(["gh", *args], timeout=timeout, env=env))
            return code, out.encode(), err, timed_out

        monkeypatch.setattr(gh_broker, "_run_gh", run_gh)
        monkeypatch.setattr(
            wg, "derive_repo_host_and_slug",
            lambda _p: ("github.com", "anchore/widgets_ng"),
        )
        monkeypatch.setattr(
            wg, "github_token_for_owner",
            lambda owner, **_kw: "sekrit" if owner == "anchore" else None,
        )

        import asyncio
        result = asyncio.run(wg.source_control_review_read_by_id_v1(
            "auto-dead", "widgets_ng", org="autonomy", review_id="577", rows=[dead],
        ))

        assert result.ok, (result.failure, result.error_message)
        assert result.container_name is None
        # Host mode: plain gh argv, token ONLY in env — never argv/command.
        assert recorder.calls == [
            ["gh", "api", "-i", "/repos/anchore/widgets_ng/pulls/577"],
        ]
        env = recorder.envs[0]
        assert env is not None and env["GH_TOKEN"] == "sekrit"
        assert env.get("GH_PROMPT_DISABLED") == "1"
        assert all("sekrit" not in part for part in result.command)

    def test_no_token_falls_back_to_container_mode(self, monkeypatch):
        from agents.capabilities.github import service as wg

        live = _row(session="auto-live", repo="widgets_ng", live=True)
        recorder = _DockerExecRecorder(
            container_running=True,
            gh_results=[("{}", "", 0, False)],
        )
        monkeypatch.setattr(wg, "run_cli", recorder.run_cli)
        monkeypatch.setattr(
            wg, "derive_repo_host_and_slug",
            lambda _p: ("github.com", "anchore/widgets_ng"),
        )
        monkeypatch.setattr(wg, "github_token_for_owner", _unmapped)

        import asyncio
        result = asyncio.run(wg.source_control_review_read_by_id_v1(
            "auto-live", "widgets_ng", org="autonomy", review_id="9", rows=[live],
        ))

        assert result.ok
        assert result.container_name == "auto-live"
        assert recorder.calls[0][:3] == ["docker", "inspect", "-f"]
        assert recorder.calls[1][:2] == ["docker", "exec"]

    def test_dead_row_without_token_still_fails_no_live_row(self, monkeypatch):
        from agents.capabilities.github import service as wg

        dead = _row(session="auto-dead", repo="widgets_ng", live=False)
        monkeypatch.setattr(
            wg, "derive_repo_host_and_slug",
            lambda _p: ("github.com", "anchore/widgets_ng"),
        )
        monkeypatch.setattr(wg, "github_token_for_owner", _unmapped)

        import asyncio
        result = asyncio.run(wg.source_control_review_read_by_id_v1(
            "auto-dead", "widgets_ng", org="autonomy", review_id="9", rows=[dead],
        ))
        assert result.failure == wg.FAILURE_NO_LIVE_ROW


class TestWorktreeGithubResolution:
    def test_find_live_worktree_row_returns_only_live_match(self):
        from agents.capabilities.github import service as wg

        rows = [
            _row(session="auto-dead", repo="autonomy", live=False),
            _row(session="auto-live", repo="autonomy", live=True),
            _row(session="auto-live", repo="widgets", live=True),
        ]

        live = wg.find_live_worktree_row("auto-live", "widgets", rows)
        assert live is not None
        assert live.session_name == "auto-live"
        assert live.repo_name == "widgets"

        dead = wg.find_live_worktree_row("auto-dead", "autonomy", rows)
        assert dead is None

    def test_find_live_worktree_row_returns_none_for_empty_rows(self):
        from agents.capabilities.github import service as wg

        match = wg.find_live_worktree_row("auto-x", "autonomy", [])
        assert match is None

    def test_classify_failure_maps_canonical_states(self):
        from agents.capabilities.github import service as wg

        assert wg.classify_failure("", "", 0, False) is None
        assert wg.classify_failure("", "timeout", -1, True) == wg.FAILURE_TIMED_OUT
        assert (
            wg.classify_failure("", 'OCI runtime exec failed: exec failed: unable to start container process: exec: "gh"', 126, False)
            == wg.FAILURE_GH_MISSING
        )
        assert wg.classify_failure("", "", 127, False) == wg.FAILURE_GH_MISSING
        assert (
            wg.classify_failure("", "Try authenticating with: gh auth login", 4, False)
            == wg.FAILURE_AUTH_MISSING
        )
        assert (
            wg.classify_failure("", "HTTP 401 Unauthorized", 1, False)
            == wg.FAILURE_AUTH_MISSING
        )
        assert wg.classify_failure("", "boom", 2, False) == wg.FAILURE_EXEC_FAILED


class TestWorktreePRSnapshot:
    def test_snapshot_runs_gh_pr_view_in_live_container(self, monkeypatch):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[(
                '{"number": 42, "state": "OPEN", "title": "Demo"}',
                "",
                0,
                False,
            )],
        )

        result = asyncio.run(
            wg.source_control_review_read_v1("auto-test", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is True
        assert result.failure is None
        assert result.operation == wg.OP_REVIEW_READ
        assert result.session_name == "auto-test"
        assert result.repo_name == "autonomy"
        assert result.exit_code == 0
        assert result.timed_out is False
        assert result.container_name == "auto-test"
        assert result.branch == "session/auto-test"
        assert result.repo_slug == "anchore/autonomy"
        assert result.stdout == '{"number": 42, "state": "OPEN", "title": "Demo"}'
        assert result.error_message is None

        # docker inspect ran first (liveness), then docker exec ... gh ...
        assert recorder.calls[0][:3] == ["docker", "inspect", "-f"]
        assert recorder.calls[0][-1] == "auto-test"
        gh_call = _session_gh_argv(recorder.calls[1], "auto-test")
        # ``gh pr list --head <branch>`` surfaces every PR on the ref so
        # stacked PRs (multiple PRs sharing one branch) all show up.
        assert "pr" in gh_call and "list" in gh_call
        assert "--head" in gh_call
        assert "session/auto-test" in gh_call
        assert "--repo" in gh_call
        assert "anchore/autonomy" in gh_call
        assert "--json" in gh_call
        # Same docker exec command surfaces in the result for diagnostics.
        assert result.command == recorder.calls[1]

    def test_snapshot_returns_no_live_row_when_session_is_dead(self, monkeypatch):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_row(session="auto-dead", live=False)],
        )

        result = asyncio.run(
            wg.source_control_review_read_v1("auto-dead", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is False
        assert result.failure == wg.FAILURE_NO_LIVE_ROW
        assert result.container_name is None
        assert result.command == []
        assert "no live worktree row" in (result.error_message or "")
        # Must not exec into any container if the row isn't live.
        assert recorder.calls == []

    def test_snapshot_returns_no_live_container_when_inspect_fails(self, monkeypatch):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            container_running=False,
            gh_results=[],
        )

        result = asyncio.run(
            wg.source_control_review_read_v1("auto-test", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is False
        assert result.failure == wg.FAILURE_NO_LIVE_CONTAINER
        assert result.container_name is None
        # docker inspect was probed; docker exec was not.
        assert any(c[:3] == ["docker", "inspect", "-f"] for c in recorder.calls)
        assert not any(c[:2] == ["docker", "exec"] for c in recorder.calls)

    def test_snapshot_surfaces_gh_missing_when_exit_127(self, monkeypatch):
        wg, _recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("", "gh: command not found", 127, False)],
        )

        result = asyncio.run(
            wg.source_control_review_read_v1("auto-test", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is False
        assert result.failure == wg.FAILURE_GH_MISSING
        assert result.exit_code == 127
        assert "command not found" in (result.error_message or "")

    def test_snapshot_surfaces_auth_missing_when_gh_says_login(self, monkeypatch):
        wg, _recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("", "Run `gh auth login` to authenticate.", 4, False)],
        )

        result = asyncio.run(
            wg.source_control_review_read_v1("auto-test", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is False
        assert result.failure == wg.FAILURE_AUTH_MISSING
        assert "gh auth login" in (result.error_message or "")

    def test_snapshot_surfaces_timeout(self, monkeypatch):
        wg, _recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("", "timeout after 30s", -1, True)],
        )

        result = asyncio.run(
            wg.source_control_review_read_v1("auto-test", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is False
        assert result.failure == wg.FAILURE_TIMED_OUT
        assert result.timed_out is True

    def test_snapshot_surfaces_no_repo_slug_when_remote_unparseable(self, monkeypatch):
        from agents.capabilities.github import service as wg

        rows = [_live_row()]
        monkeypatch.setattr(wg, "derive_repo_slug", lambda _p: None)
        # run_cli must NOT be called — we should fail before reaching docker.
        async def _explode(*a, **k):
            raise AssertionError("run_cli should not be invoked when repo slug is missing")
        monkeypatch.setattr(wg, "run_cli", _explode)

        result = asyncio.run(
            wg.source_control_review_read_v1("auto-test", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is False
        assert result.failure == wg.FAILURE_NO_REPO_SLUG
        assert result.container_name is None


class TestWorktreePRRefresh:
    def test_refresh_runs_same_gh_pr_view_template_as_snapshot(self, monkeypatch):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("{}", "", 0, False)],
        )

        result = asyncio.run(
            wg.source_control_review_refresh_v1("auto-test", "autonomy", org="autonomy", rows=rows)
        )

        assert result.ok is True
        assert result.operation == wg.OP_REVIEW_REFRESH
        gh_call = _session_gh_argv(recorder.calls[1], "auto-test")
        assert "pr" in gh_call and "list" in gh_call
        assert "--head" in gh_call
        assert "session/auto-test" in gh_call


class TestWorktreePRWatchSet:
    @pytest.mark.parametrize(
        ("mode", "expected_state"),
        [
            ("subscribed", "SUBSCRIBED"),
            ("ignored", "IGNORED"),
            ("default", "UNSUBSCRIBED"),
        ],
    )
    def test_watch_set_uses_pr_level_graphql_when_node_ids_are_supplied(
        self, monkeypatch, mode, expected_state,
    ):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("", "", 0, False)],
        )

        result = asyncio.run(
            wg.source_control_gates_watch_set_v1(
                "auto-test",
                "autonomy",
                mode,
                org="autonomy",
                rows=rows,
                review_node_ids=["PR_kwDOA1", "PR_kwDOA2"],
            )
        )

        assert result.ok is True
        assert result.operation == wg.OP_GATES_WATCH_SET
        gh_call = _session_gh_argv(recorder.calls[1], "auto-test")
        gh_text = " ".join(gh_call)
        assert "graphql" in gh_call
        assert "updateSubscription" in gh_text
        assert "PR_kwDOA1" in gh_text
        assert "PR_kwDOA2" in gh_text
        assert f"state: {expected_state}" in gh_text

    def test_watch_set_empty_node_ids_falls_back_to_repo_subscription(self, monkeypatch):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("", "", 0, False)],
        )

        result = asyncio.run(
            wg.source_control_gates_watch_set_v1(
                "auto-test",
                "autonomy",
                "subscribed",
                org="autonomy",
                rows=rows,
                review_node_ids=["", ""],
            )
        )

        assert result.ok is True
        gh_call = recorder.calls[1]
        assert "graphql" not in gh_call
        assert "/repos/anchore/autonomy/subscription" in gh_call
        assert "subscribed=true" in gh_call

    @pytest.mark.parametrize(
        ("mode", "expected_subscribed", "expected_ignored", "expected_method"),
        [
            ("subscribed", "subscribed=true", "ignored=false", "PUT"),
            ("ignored", "subscribed=false", "ignored=true", "PUT"),
        ],
    )
    def test_watch_set_put_subscribed_and_ignored(
        self, monkeypatch, mode, expected_subscribed, expected_ignored, expected_method,
    ):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("", "", 0, False)],
        )

        result = asyncio.run(
            wg.source_control_gates_watch_set_v1("auto-test", "autonomy", mode, org="autonomy", rows=rows)
        )

        assert result.ok is True
        assert result.operation == wg.OP_GATES_WATCH_SET
        gh_call = _session_gh_argv(recorder.calls[1], "auto-test")
        assert "api" in gh_call
        assert expected_method in gh_call
        assert "/repos/anchore/autonomy/subscription" in gh_call
        assert expected_subscribed in gh_call
        assert expected_ignored in gh_call

    def test_watch_set_default_clears_subscription_via_delete(self, monkeypatch):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[("", "", 0, False)],
        )

        result = asyncio.run(
            wg.source_control_gates_watch_set_v1("auto-test", "autonomy", "default", org="autonomy", rows=rows)
        )

        assert result.ok is True
        gh_call = recorder.calls[1]
        assert "DELETE" in gh_call
        assert "/repos/anchore/autonomy/subscription" in gh_call

    def test_watch_set_rejects_unknown_mode_without_executing(self, monkeypatch):
        wg, recorder, rows = _install_github_stubs(
            monkeypatch,
            rows=[_live_row()],
            gh_results=[],
        )

        result = asyncio.run(
            wg.source_control_gates_watch_set_v1("auto-test", "autonomy", "muted", org="autonomy", rows=rows)
        )

        assert result.ok is False
        assert result.failure == wg.FAILURE_INVALID_MODE
        assert "muted" in (result.error_message or "")
        # Invalid mode short-circuits before ANY docker call — including
        # the inspect liveness probe — to avoid touching infra on bad input.
        assert recorder.calls == []


class TestWorktreeGithubExecResultSerialization:
    def test_to_dict_round_trips_all_fields(self):
        from agents.capabilities.github import service as wg

        result = wg.WorktreeGithubExecResult(
            operation=wg.OP_REVIEW_READ,
            session_name="auto-x",
            repo_name="autonomy",
            ok=False,
            stdout="payload",
            stderr="err",
            exit_code=127,
            timed_out=False,
            container_name="auto-x",
            branch="session/auto-x",
            repo_slug="anchore/autonomy",
            command=["docker", "exec", "auto-x", "gh", "pr", "view"],
            failure=wg.FAILURE_GH_MISSING,
            error_message="gh CLI is not installed in the live container",
        )
        data = result.to_dict()
        assert data["operation"] == wg.OP_REVIEW_READ
        assert data["ok"] is False
        assert data["failure"] == wg.FAILURE_GH_MISSING
        assert data["command"] == ["docker", "exec", "auto-x", "gh", "pr", "view"]
        assert data["exit_code"] == 127
        assert data["timed_out"] is False
        assert data["container_name"] == "auto-x"
        assert data["branch"] == "session/auto-x"
        assert data["repo_slug"] == "anchore/autonomy"
        assert data["error_message"] == "gh CLI is not installed in the live container"


# ── Review payload normalization ──────────────────────────────────────


class TestNormalizeReviewPayload:
    def test_returns_none_for_empty_or_whitespace(self):
        from agents.capabilities.github import service as wg

        assert wg.normalize_review_payload("") is None
        assert wg.normalize_review_payload("   \n  ") is None

    def test_returns_none_for_unparseable_or_non_object(self):
        from agents.capabilities.github import service as wg

        assert wg.normalize_review_payload("not json") is None
        assert wg.normalize_review_payload("[1, 2, 3]") is None

    def test_minimal_payload_yields_green_aggregate_with_no_checks(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 42, "state": "OPEN", "title": "Add thing", "body": "body",'
            ' "url": "https://github.com/x/y/pull/42", "headRefName": "feat",'
            ' "headRefOid": "abc1234", "baseRefName": "main", "isDraft": false,'
            ' "mergeable": "MERGEABLE", "reviewDecision": "APPROVED",'
            ' "statusCheckRollup": []}'
        )
        review = wg.normalize_review_payload(raw)
        assert review is not None
        assert review.number == 42
        assert review.title == "Add thing"
        assert review.body == "body"
        assert review.url == "https://github.com/x/y/pull/42"
        assert review.head_sha == "abc1234"
        assert review.base_branch == "main"
        assert review.state == "open"
        assert review.is_draft is False
        assert review.aggregate_state == "green"
        assert review.running is False
        assert review.checks == ()

    def test_check_run_completed_success_normalizes_to_pass(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": ['
            '{"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}'
            ']}'
        )
        review = wg.normalize_review_payload(raw)
        assert review.aggregate_state == "green"
        assert review.running is False
        assert [c.to_dict() for c in review.checks] == [
            {"id": "build", "icon": "B", "label": "build", "status": "pass", "detail": None}
        ]

    def test_check_run_completed_failure_marks_yellow(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": ['
            '{"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"}'
            ']}'
        )
        review = wg.normalize_review_payload(raw)
        assert review.aggregate_state == "yellow"
        assert review.running is False
        assert review.checks[0].status == "fail"

    def test_in_progress_check_marks_running_overlay_not_color(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": ['
            '{"__typename": "CheckRun", "name": "tests", "status": "IN_PROGRESS"}'
            ']}'
        )
        review = wg.normalize_review_payload(raw)
        # Running is a separate overlay — color stays green when nothing has failed yet.
        assert review.aggregate_state == "green"
        assert review.running is True
        assert review.checks[0].status == "running"

    def test_status_context_state_failure_marks_yellow(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": ['
            '{"__typename": "StatusContext", "context": "ci/circleci", "state": "FAILURE",'
            ' "description": "step failed: build"}'
            ']}'
        )
        review = wg.normalize_review_payload(raw)
        assert review.aggregate_state == "yellow"
        # ``ci/circleci`` strips the ``ci/`` prefix and yields ``C`` (a single
        # alpha glyph from the trailing token); navigator collisions across
        # CI providers are disambiguated by the full ``label``.
        assert [c.to_dict() for c in review.checks] == [{
            "id": "ci/circleci",
            "icon": "C",
            "label": "ci/circleci",
            "status": "fail",
            "detail": "step failed: build",
        }]

    def test_skipped_check_is_filtered_out(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": ['
            '{"__typename": "CheckRun", "name": "optional", "status": "COMPLETED", "conclusion": "SKIPPED"}'
            ']}'
        )
        review = wg.normalize_review_payload(raw)
        assert review.checks == ()

    def test_changes_requested_review_marks_yellow(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": [],'
            ' "reviewDecision": "CHANGES_REQUESTED"}'
        )
        review = wg.normalize_review_payload(raw)
        assert review.aggregate_state == "yellow"

    def test_conflicting_mergeable_marks_yellow(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": [],'
            ' "mergeable": "CONFLICTING"}'
        )
        review = wg.normalize_review_payload(raw)
        assert review.aggregate_state == "yellow"

    def test_unrecognized_rollup_entry_is_dropped_not_raised(self):
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": ['
            '{"weird": "shape"}'
            ']}'
        )
        review = wg.normalize_review_payload(raw)
        assert review.checks == ()
        assert review.aggregate_state == "green"

    def test_check_icon_derives_glyph_from_label(self):
        """``icon`` is a 1–2 char glyph derived from the check label so
        the navigator can render disc-sized badges. Path prefixes are
        stripped; multi-token labels yield two-char glyphs."""
        from agents.capabilities.github import service as wg

        # Single-token label → first letter uppercased.
        assert wg._icon_from_label("build") == "B"
        assert wg._icon_from_label("test") == "T"
        # Path prefix is stripped (last segment after / wins).
        assert wg._icon_from_label("ci/circleci") == "C"
        # Multi-token labels (separated by space, dash, underscore) yield
        # the first alpha char of each of the first two tokens.
        assert wg._icon_from_label("build_lint") == "BL"
        assert wg._icon_from_label("integration test") == "IT"
        assert wg._icon_from_label("e2e-suite") == "ES"
        # Defensive: empty / non-alpha → ``?``.
        assert wg._icon_from_label("") == "?"
        assert wg._icon_from_label("   ") == "?"
        assert wg._icon_from_label("///") == "?"

    def test_stack_orders_prs_by_local_commit_position(self):
        """``normalize_review_stack`` orders stacked PRs by which PR's
        last claimed commit comes later in local rev-list order, and
        chains each PR's ``base_sha`` to the previous PR's head_sha so
        per-PR diffs scope correctly."""
        from agents.capabilities.github import service as wg

        # gh returns the array in arbitrary order. Two PRs on one ref:
        # PR #303 claims commit ``ddd``, PR #302 claims commit ``ccc``.
        # Local rev-list order is ccc -> ddd -> eee, so #302 comes
        # before #303 in the stack.
        raw = (
            '[{"number": 303, "state": "OPEN", "title": "step 2",'
            ' "url": "https://x/y/pull/303", "headRefOid": "ddd",'
            ' "baseRefOid": "ccc", "baseRefName": "main",'
            ' "statusCheckRollup": [],'
            ' "commits": [{"oid": "ddd"}]},'
            '{"number": 302, "state": "OPEN", "title": "step 1",'
            ' "url": "https://x/y/pull/302", "headRefOid": "ccc",'
            ' "baseRefOid": "main_base", "baseRefName": "main",'
            ' "statusCheckRollup": [],'
            ' "commits": [{"oid": "ccc"}]}]'
        )
        stack = wg.normalize_review_stack(
            raw, local_commit_shas=("ccc", "ddd", "eee"),
        )
        assert len(stack) == 2
        # Ordered: #302 first (its commit ccc lands at index 0 of local),
        # then #303 (its commit ddd at index 1).
        assert [r.number for r in stack] == [302, 303]
        # First PR keeps its baseRefOid; second PR's base chains to first's head.
        assert stack[0].base_sha == "main_base"
        assert stack[1].base_sha == "ccc"
        # commit_shas mirror the local-order subset each PR claims.
        assert stack[0].commit_shas == ("ccc",)
        assert stack[1].commit_shas == ("ddd",)

    def test_stack_returns_empty_for_no_open_prs(self):
        """``gh pr list`` returns ``[]`` when the branch has no open PRs."""
        from agents.capabilities.github import service as wg

        assert wg.normalize_review_stack("[]") == ()

    def test_running_check_carries_icon(self):
        """End-to-end: an in-progress check normalizes with both status
        and icon so the UI's check disc renders correctly."""
        from agents.capabilities.github import service as wg

        raw = (
            '{"number": 1, "state": "OPEN", "statusCheckRollup": ['
            '{"__typename": "CheckRun", "name": "tests", "status": "IN_PROGRESS"}'
            ']}'
        )
        review = wg.normalize_review_payload(raw)
        assert [c.to_dict() for c in review.checks] == [{
            "id": "tests",
            "icon": "T",
            "label": "tests",
            "status": "running",
            "detail": None,
        }]


# ── Capability probe (autonomy/github) ────────────────────────────────


class TestGithubProbe:
    def _patched_probe(self, monkeypatch, *, container_running, gh_results):
        from agents.capabilities.github import probe as gh_probe
        from agents.capabilities.github import service as wg

        recorder = _DockerExecRecorder(
            container_running=container_running,
            gh_results=gh_results,
        )
        # Probe imports run_cli + resolve_live_container from service; patch service.
        monkeypatch.setattr(wg, "run_cli", recorder.run_cli)
        return gh_probe, recorder

    def test_no_live_container_returns_unavailable(self, monkeypatch):
        gh_probe, _recorder = self._patched_probe(
            monkeypatch, container_running=False, gh_results=[],
        )

        result = asyncio.run(gh_probe.probe_v1("auto-dead"))

        assert result.state == "unavailable"
        assert result.reason == "no_live_container"
        assert result.contract == "source_control"
        assert result.implementation == "autonomy/github"
        assert result.delivery_mode == "image_baked"
        assert result.missing_tools == ()
        assert result.missing_env == ()

    def test_ready_when_gh_auth_status_succeeds(self, monkeypatch):
        gh_probe, recorder = self._patched_probe(
            monkeypatch,
            container_running=True,
            gh_results=[("Logged in to github.com as foo", "", 0, False)],
        )

        result = asyncio.run(gh_probe.probe_v1("auto-live"))

        assert result.state == "ready"
        assert result.reason is None
        assert result.missing_tools == ()
        assert result.missing_env == ()
        # docker exec hit gh auth status, not gh pr view.
        assert _session_gh_argv(recorder.calls[-1], "auto-live") == ["gh", "auth", "status"]

    def test_gh_missing_marks_degraded_with_missing_tool(self, monkeypatch):
        gh_probe, _recorder = self._patched_probe(
            monkeypatch,
            container_running=True,
            gh_results=[("", "executable file not found in $PATH", 127, False)],
        )

        result = asyncio.run(gh_probe.probe_v1("auto-live"))

        assert result.state == "degraded"
        assert result.reason == "tool_missing"
        assert result.missing_tools == ("gh",)
        assert result.missing_env == ()

    def test_auth_failure_names_no_session_token(self, monkeypatch):
        # A session holds no GitHub token, so an auth failure is reported
        # as the probe's failure, never as a missing GH_TOKEN.
        gh_probe, _recorder = self._patched_probe(
            monkeypatch,
            container_running=True,
            gh_results=[("", "You are not logged into any GitHub hosts. Run gh auth login", 1, False)],
        )

        result = asyncio.run(gh_probe.probe_v1("auto-live"))

        assert result.state == "degraded"
        assert result.reason == "probe_failed"
        assert result.missing_env == ()
        assert "not logged into" in result.details["stderr"]

    def test_other_failure_marks_degraded_probe_failed_with_details(self, monkeypatch):
        gh_probe, _recorder = self._patched_probe(
            monkeypatch,
            container_running=True,
            gh_results=[("", "weird state", 7, False)],
        )

        result = asyncio.run(gh_probe.probe_v1("auto-live"))

        assert result.state == "degraded"
        assert result.reason == "probe_failed"
        assert result.details["exit_code"] == 7
        assert "weird state" in result.details["stderr"]


# ── WorktreeMonitor source_control composition ────────────────────────


class TestWorktreeMonitorCapabilityCache:
    """Refresh fans out source_control fetches for live rows; the result
    is cached and exposed via ``get_source_control``.
    """

    def _make_monitor(self, monkeypatch, *, rows, snapshots=None, exceptions=None):
        from tools.dashboard import worktree_monitor as wm_module

        snapshots = snapshots or {}
        exceptions = exceptions or {}

        async def fake_fetch(row, all_rows, *, watch_mode="silent"):
            key = (row.session_name, row.repo_name)
            if key in exceptions:
                raise exceptions[key]
            return snapshots.get(key, {
                "state": "ready",
                "implementation": "autonomy/github",
                "reason": None,
                "review": None,
                "watch": {"mode": watch_mode},
            })

        async def fake_scan_thread():  # to_thread expects sync; sub via attr
            return list(rows)

        monkeypatch.setattr(wm_module, "_fetch_source_control", fake_fetch)
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: list(rows))
        return wm_module.WorktreeMonitor()

    def test_refresh_caches_snapshots_for_live_rows_only(self, monkeypatch):
        rows = [
            _row(session="auto-live", live=True),
            _row(session="auto-dead", live=False),
        ]
        snapshot = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": {"number": 7},
        }
        monitor = self._make_monitor(
            monkeypatch,
            rows=rows,
            snapshots={("auto-live", "autonomy"): snapshot},
        )

        # Use force_capabilities=True since the new background policy
        # never fetches silent rows by default. Operator-forced refresh
        # is the seeding path.
        asyncio.run(monitor.refresh(force_capabilities=True))

        assert monitor.get_source_control("auto-live", "autonomy") == snapshot
        # Non-live row got no fetch and therefore no cache entry.
        assert monitor.get_source_control("auto-dead", "autonomy") is None

    def test_refresh_drops_cache_when_no_live_rows(self, monkeypatch):
        # Seed the cache via one refresh, then refresh again with no live rows.
        rows_first = [_row(session="auto-live", live=True)]
        snapshot = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": None,
        }
        monitor = self._make_monitor(
            monkeypatch,
            rows=rows_first,
            snapshots={("auto-live", "autonomy"): snapshot},
        )
        asyncio.run(monitor.refresh(force_capabilities=True))
        assert monitor.get_source_control("auto-live", "autonomy") is not None

        from tools.dashboard import worktree_monitor as wm_module
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: [])
        asyncio.run(monitor.refresh())

        assert monitor.get_source_control("auto-live", "autonomy") is None

    def test_refresh_swallows_per_row_exception_with_degraded_marker(self, monkeypatch):
        rows = [_row(session="auto-live", live=True)]
        monitor = self._make_monitor(
            monkeypatch,
            rows=rows,
            exceptions={("auto-live", "autonomy"): RuntimeError("boom")},
        )

        # Refresh must not raise even though the per-row fetch did.
        # Force-refresh because the new policy gates silent rows.
        asyncio.run(monitor.refresh(force_capabilities=True))

        snapshot = monitor.get_source_control("auto-live", "autonomy")
        assert snapshot is not None
        assert snapshot["state"] == "degraded"
        assert snapshot["reason"] == "probe_failed"
        assert snapshot["review"] is None


@pytest.mark.usefixtures("isolated_settings_db")
class TestWorktreeMonitorBackgroundFetchPolicy:
    """Per Jeremy's directive (2026-04-30) the background poll must not
    do external network. Only exception: a watch-active row whose
    cached snapshot shows ``review.running == True`` AND poll budget
    remaining AND watch TTL elapsed. Operator-forced refresh bypasses
    every gate (subject only to the rate-limit backoff).

    Tests use the real clock with tiny TTLs / budgets — patching
    ``time.monotonic`` globally is unreliable because asyncio's event
    loop also reads it.
    """

    def _make_monitor(self, monkeypatch, *, rows, snapshot=None):
        from tools.dashboard import worktree_monitor as wm_module

        call_count = {"n": 0}
        snapshot = snapshot or {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": None,
            "watch": {"mode": "silent"},
        }

        async def fake_fetch(row, all_rows, *, watch_mode="silent"):
            call_count["n"] += 1
            # Echo through the watch_mode so the snapshot reflects the
            # row's current nag state.
            return {**snapshot, "watch": {"mode": watch_mode}}

        monkeypatch.setattr(wm_module, "_fetch_source_control", fake_fetch)
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: list(rows))
        return wm_module.WorktreeMonitor(), call_count

    def test_silent_row_never_fetches_in_background(self, monkeypatch):
        """No matter how many ticks, a silent row's background path
        does ZERO gh calls. Cards rely on operator-forced refresh or
        watch-active opt-in to populate."""
        rows = [_row(session="auto-live", live=True)]
        monitor, call_count = self._make_monitor(monkeypatch, rows=rows)

        for _ in range(5):
            asyncio.run(monitor.refresh())

        assert call_count["n"] == 0
        # Without a cached seed, no source_control block surfaces.
        assert monitor.get_source_control("auto-live", "autonomy") is None

    def test_force_capabilities_seeds_silent_row(self, monkeypatch):
        """An operator-forced refresh fetches even for silent rows —
        that's how the badge gets its first cached snapshot."""
        rows = [_row(session="auto-live", live=True)]
        monitor, call_count = self._make_monitor(monkeypatch, rows=rows)

        asyncio.run(monitor.refresh(force_capabilities=True))

        assert call_count["n"] == 1
        # Subsequent silent background ticks carry the snapshot
        # forward without re-fetching.
        asyncio.run(monitor.refresh())
        assert call_count["n"] == 1
        assert monitor.get_source_control("auto-live", "autonomy") is not None

    def test_watch_active_with_non_running_review_does_not_fetch(self, monkeypatch):
        """Watch-active rows still skip when cached.review.running is
        False — there's nothing transitioning to poll for."""
        rows = [_row(session="auto-live", live=True)]
        non_running_snapshot = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": {"running": False, "aggregate_state": "green", "checks": []},
            "watch": {"mode": "nag_all"},
        }
        monitor, call_count = self._make_monitor(
            monkeypatch, rows=rows, snapshot=non_running_snapshot,
        )
        monitor.set_nag_mode("auto-live", "autonomy", "nag_all")

        # Seed via force, then any number of background ticks must skip.
        asyncio.run(monitor.refresh(force_capabilities=True))
        seeded = call_count["n"]
        for _ in range(3):
            asyncio.run(monitor.refresh())

        assert call_count["n"] == seeded  # no additional fetches

    def test_watch_active_with_running_review_polls_in_background(
        self, monkeypatch,
    ):
        """The one allowed background-fetch path: watch-active row whose
        cached snapshot shows running checks. TTL gates frequency."""
        from tools.dashboard import worktree_monitor as wm_module
        # 1ms TTL so a tiny sleep lets the next background tick poll.
        monkeypatch.setattr(wm_module, "SOURCE_CONTROL_WATCH_TTL_SECONDS", 0.001)

        rows = [_row(session="auto-live", live=True)]
        running_snapshot = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": {"running": True, "aggregate_state": "green", "checks": []},
            "watch": {"mode": "nag_all"},
        }
        monitor, call_count = self._make_monitor(
            monkeypatch, rows=rows, snapshot=running_snapshot,
        )
        monitor.set_nag_mode("auto-live", "autonomy", "nag_all")

        # Seed via force.
        asyncio.run(monitor.refresh(force_capabilities=True))
        time.sleep(0.005)
        # Background tick: row is watch-active + running + TTL lapsed,
        # so it polls.
        asyncio.run(monitor.refresh())
        assert call_count["n"] >= 2

    def test_watch_active_running_blocked_by_poll_budget(self, monkeypatch):
        """Stuck-running PR can't drain quota indefinitely — the
        per-row hourly budget caps polling frequency."""
        from tools.dashboard import worktree_monitor as wm_module
        # 1ms TTL + 3-poll hourly cap. Anything past 3 polls in the
        # rolling hour stops fetching.
        monkeypatch.setattr(wm_module, "SOURCE_CONTROL_WATCH_TTL_SECONDS", 0.001)
        monkeypatch.setattr(wm_module, "MAX_POLLS_PER_HOUR_PER_ROW", 3)

        rows = [_row(session="auto-live", live=True)]
        running_snapshot = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": {"running": True, "aggregate_state": "green", "checks": []},
            "watch": {"mode": "nag_all"},
        }
        monitor, call_count = self._make_monitor(
            monkeypatch, rows=rows, snapshot=running_snapshot,
        )
        monitor.set_nag_mode("auto-live", "autonomy", "nag_all")

        # Seed (counts as one poll), then run many background ticks.
        asyncio.run(monitor.refresh(force_capabilities=True))
        for _ in range(10):
            time.sleep(0.002)
            asyncio.run(monitor.refresh())

        # Force seed = 1, plus at most 2 more background polls until
        # we hit the cap of 3 in the rolling window.
        assert call_count["n"] <= 3

    def test_bound_nag_all_running_review_polls_via_rest(self, monkeypatch):
        """Binding-backed ``nag_all`` rows must refresh via REST once
        their running/TTL/budget gate clears; the cache-only binding
        composer would otherwise leave the row stale forever."""
        from tools.dashboard import worktree_monitor as wm_module
        from tools.graph import settings_ops

        monkeypatch.setattr(wm_module, "SOURCE_CONTROL_WATCH_TTL_SECONDS", 0.001)

        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-live:autonomy:session/auto-live:99",
            {"base_sha": "fa9bcd"},
            org="autonomy",
        )

        rows = [_row(session="auto-live", live=True)]
        seen = {"rest": 0, "fetch": 0}
        refreshed = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "reviews": [{"review_id": "99", "running": True, "checks": []}],
            "review": None,
            "watch": {"mode": "nag_all"},
        }

        async def fake_fetch(*_args, **_kwargs):
            seen["fetch"] += 1
            raise AssertionError("bound nag_all background poll should use REST")

        async def fake_refresh_bindings(*_args, **_kwargs):
            seen["rest"] += 1
            return refreshed, False

        monkeypatch.setattr(wm_module, "_fetch_source_control", fake_fetch)
        monkeypatch.setattr(wm_module, "_refresh_bindings_via_rest", fake_refresh_bindings)
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: list(rows))

        monitor = wm_module.WorktreeMonitor()
        key = ("auto-live", "autonomy")
        monitor.set_nag_mode(*key, "nag_all")
        monitor._source_control_cache[key] = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "reviews": [{"review_id": "99", "running": True, "checks": []}],
            "review": None,
            "watch": {"mode": "nag_all"},
        }
        monitor._source_control_fetched_at[key] = time.monotonic() - 1.0

        asyncio.run(monitor.refresh())

        assert seen["rest"] == 1
        assert seen["fetch"] == 0
        assert monitor.get_source_control(*key) == refreshed


class TestWorktreeMonitorDiscovery:
    """Repo-level PR discovery (auto-jwbgb): one host-mode pr list per
    repo; local headRefName→branch matching across live AND dead rows;
    binding auto-seed for unbound matches; authoritative empty snapshots
    for unmatched rows; token-less repos never clobber good caches."""

    def _monitor(self):
        from tools.dashboard import worktree_monitor as wm_module
        return wm_module, wm_module.WorktreeMonitor()

    def _prs_json(self):
        import json as _json
        return _json.dumps([
            {"number": 5008, "headRefName": "session/auto-a", "title": "one",
             "url": "https://x/5008", "state": "OPEN", "isDraft": False,
             "commits": [], "statusCheckRollup": [], "baseRefName": "main"},
            {"number": 5009, "headRefName": "session/auto-a", "title": "two",
             "url": "https://x/5009", "state": "OPEN", "isDraft": False,
             "commits": [], "statusCheckRollup": [], "baseRefName": "main"},
        ])

    def test_discovery_matches_and_seeds_across_liveness(self, monkeypatch):
        wm_module, monitor = self._monitor()
        rows = [
            _row(session="auto-a", repo="widgets_ng", live=False),   # dead, 2 PRs
            _row(session="auto-b", repo="widgets_ng", live=True),    # live, 0 PRs
        ]
        monkeypatch.setattr(
            wm_module, "derive_repo_host_and_slug",
            lambda _p: ("github.com", "anchore/widgets_ng"),
        )
        listed = {"calls": 0}

        async def fake_list(host, slug, *, timeout=30, limit=100, **_kw):
            listed["calls"] += 1
            assert (host, slug) == ("github.com", "anchore/widgets_ng")
            return self._prs_json(), None

        monkeypatch.setattr(wm_module, "source_control_repo_reviews_v1", fake_list)
        monkeypatch.setattr(wm_module, "_read_bindings", lambda _row: [])
        seeded = []
        monkeypatch.setattr(
            wm_module, "_seed_bindings_from_legacy_reviews",
            lambda row, stack: seeded.append((row.session_name, len(stack))),
        )

        asyncio.run(monitor.discover_prs(rows))

        assert listed["calls"] == 1  # ONE call for the whole repo, not per row
        snap_a = monitor._source_control_cache[("auto-a", "widgets_ng")]
        snap_b = monitor._source_control_cache[("auto-b", "widgets_ng")]
        assert len(snap_a["reviews"]) == 2       # dead row hydrated
        assert snap_b["reviews"] == []           # authoritative no-PRs
        assert snap_b["state"] == "ready"
        assert seeded == [("auto-a", 2)]

    def test_discovery_respects_existing_bindings(self, monkeypatch):
        wm_module, monitor = self._monitor()
        rows = [_row(session="auto-a", repo="widgets_ng", live=True)]
        monkeypatch.setattr(
            wm_module, "derive_repo_host_and_slug",
            lambda _p: ("github.com", "anchore/widgets_ng"),
        )

        async def fake_list(host, slug, *, timeout=30, limit=100, **_kw):
            return self._prs_json(), None

        monkeypatch.setattr(wm_module, "source_control_repo_reviews_v1", fake_list)
        monkeypatch.setattr(wm_module, "_read_bindings", lambda _row: [object()])
        monkeypatch.setattr(
            wm_module, "_seed_bindings_from_legacy_reviews",
            lambda row, stack: (_ for _ in ()).throw(AssertionError("must not seed")),
        )

        asyncio.run(monitor.discover_prs(rows))
        snap = monitor._source_control_cache[("auto-a", "widgets_ng")]
        assert len(snap["reviews"]) == 2

    def test_discovery_no_token_marks_unavailable_without_clobbering(self, monkeypatch):
        from tools.dashboard import worktree_monitor as wm_module
        from agents.capabilities.github.service import FAILURE_NO_HOST_TOKEN
        monitor = wm_module.WorktreeMonitor()
        rows = [
            _row(session="auto-a", repo="autonomy", live=False),
            _row(session="auto-b", repo="autonomy", live=False),
        ]
        monkeypatch.setattr(
            wm_module, "derive_repo_host_and_slug",
            lambda _p: ("github-autonomy", "auto-network/autonomy"),
        )

        async def fake_list(host, slug, *, timeout=30, limit=100, **_kw):
            return None, FAILURE_NO_HOST_TOKEN

        monkeypatch.setattr(wm_module, "source_control_repo_reviews_v1", fake_list)
        # auto-b already has a good snapshot — it must survive.
        good = {"state": "ready", "reviews": [{"number": 1}], "review": {"number": 1},
                "implementation": "autonomy/github", "reason": None,
                "watch": {"mode": "silent"}}
        monitor._source_control_cache[("auto-b", "autonomy")] = good

        asyncio.run(monitor.discover_prs(rows))

        snap_a = monitor._source_control_cache[("auto-a", "autonomy")]
        assert snap_a["state"] == "unavailable"
        assert snap_a["reason"] == FAILURE_NO_HOST_TOKEN
        assert monitor._source_control_cache[("auto-b", "autonomy")] is good

    def test_discovery_query_stays_under_graphql_node_cap(self, monkeypatch):
        """Regression: the full PR_LIST_FIELDS (commits + statusCheckRollup
        nested connections) x --limit 100 exceeded GitHub's 500k GraphQL
        node cap on widgets_ng. Discovery must use the scalar-only
        field set; heavy fields come later via bound REST-by-id."""
        from agents.capabilities.github import service as wg
        captured = {}

        from tools.dashboard import gh_broker

        def fake_run(args, env, cwd, timeout, secrets=()):
            captured["cmd"] = ["gh", *args]
            return 0, b"[]", "", False

        monkeypatch.setattr(gh_broker, "_run_gh", fake_run)
        monkeypatch.setattr(wg, "github_token_for_owner", lambda _o, **_kw: "tok")
        stdout, failure = asyncio.run(
            wg.source_control_repo_reviews_v1("github.com", "anchore/widgets_ng"))
        assert failure is None and stdout == "[]"
        json_arg = captured["cmd"][captured["cmd"].index("--json") + 1]
        assert "commits" not in json_arg
        assert "statusCheckRollup" not in json_arg
        assert "headRefName" in json_arg and "headRefOid" in json_arg

    def test_discovery_serializes_on_the_monitor_lock(self, monkeypatch):
        """Regression (round-6 live race): discovery wrote 29/29 snapshots
        while the startup sweep's read-then-replace ran concurrently and
        lost 18 of them. Discovery and the bound-chase must hold the same
        lock as refresh()/_refresh_source_control."""
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()

        async def run():
            monitor._lock = asyncio.Lock()
            await monitor._lock.acquire()
            task = asyncio.ensure_future(monitor.discover_prs([]))
            await asyncio.sleep(0.05)
            assert not task.done(), "discover_prs must wait for the monitor lock"
            monitor._lock.release()
            await asyncio.wait_for(task, timeout=5)

            await monitor._lock.acquire()
            task = asyncio.ensure_future(monitor.refresh_bound_rows([]))
            await asyncio.sleep(0.05)
            assert not task.done(), "refresh_bound_rows must wait for the monitor lock"
            monitor._lock.release()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(run())

    def test_refresh_bound_rows_chases_only_bound(self, monkeypatch):
        """After discovery, the org refresh force-fetches full PR state
        (REST-by-id + checks) for rows with bindings only — bounded work,
        unbound rows untouched."""
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        bound = _row(session="auto-bound", repo="widgets_ng", live=False)
        unbound = _row(session="auto-unbound", repo="widgets_ng", live=True)
        monkeypatch.setattr(
            wm_module, "_read_bindings_batch",
            lambda rows: {("auto-bound", "widgets_ng"): [object()]},
        )
        chased = []

        async def fake_one(row, all_rows):
            chased.append(row.session_name)

        monkeypatch.setattr(monitor, "_refresh_one_source_control", fake_one)
        asyncio.run(monitor.refresh_bound_rows([bound, unbound]))
        assert chased == ["auto-bound"]

    def test_dead_row_snapshots_survive_background_ticks(self, monkeypatch):
        """Regression (round-5 live verification): discovery hydrated 36
        rows, then the 30s background tick rebuilt the snapshot cache
        from LIVE rows only and silently evicted every dead row's
        snapshot. Dead rows keep their snapshots as long as the worktree
        exists; vanished worktrees are still GC'd."""
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        dead = _row(session="auto-dead", repo="widgets_ng", live=False)
        gone_key = ("auto-gone", "widgets_ng")
        snap = {"state": "ready", "reviews": [{"number": 578}],
                "review": {"number": 578}, "implementation": "autonomy/github",
                "reason": None, "watch": {"mode": "silent"}}
        monitor._source_control_cache[("auto-dead", "widgets_ng")] = snap
        monitor._source_control_cache[gone_key] = dict(snap)

        # Tick with NO live rows: dead row retained, vanished key GC'd.
        asyncio.run(monitor._refresh_source_control([dead]))
        assert monitor._source_control_cache[("auto-dead", "widgets_ng")] is snap
        assert gone_key not in monitor._source_control_cache

        # Tick with a live sibling: dead row still retained.
        live = _row(session="auto-live", repo="widgets_ng", live=True)
        monkeypatch.setattr(wm_module, "_read_bindings_batch", lambda rows: {})
        asyncio.run(monitor._refresh_source_control([dead, live]))
        assert monitor._source_control_cache[("auto-dead", "widgets_ng")] is snap

    def test_discovery_failure_surfaces_degraded_without_clobbering(self, monkeypatch):
        """A failed pr list (e.g. host gh too old for a JSON field) marks
        cache-less rows state=degraded with the failure code — never
        blank, never clobbering an existing good snapshot."""
        from agents.capabilities.github.service import FAILURE_EXEC_FAILED
        wm_module, monitor = self._monitor()
        rows = [
            _row(session="auto-a", repo="widgets_ng", live=False),
            _row(session="auto-b", repo="widgets_ng", live=True),
        ]
        monkeypatch.setattr(
            wm_module, "derive_repo_host_and_slug",
            lambda _p: ("github.com", "anchore/widgets_ng"),
        )

        async def fake_list(host, slug, *, timeout=30, limit=100, **_kw):
            return None, FAILURE_EXEC_FAILED

        monkeypatch.setattr(wm_module, "source_control_repo_reviews_v1", fake_list)
        good = {"state": "ready", "reviews": [{"number": 1}], "review": {"number": 1},
                "implementation": "autonomy/github", "reason": None,
                "watch": {"mode": "silent"}}
        monitor._source_control_cache[("auto-b", "widgets_ng")] = good

        asyncio.run(monitor.discover_prs(rows))

        snap_a = monitor._source_control_cache[("auto-a", "widgets_ng")]
        assert snap_a["state"] == "degraded"
        assert snap_a["reason"] == FAILURE_EXEC_FAILED
        assert monitor._source_control_cache[("auto-b", "widgets_ng")] is good

    def test_discovery_skips_unparseable_remote(self, monkeypatch):
        wm_module, monitor = self._monitor()
        rows = [_row(session="auto-a", repo="scratch", live=True)]
        monkeypatch.setattr(wm_module, "derive_repo_host_and_slug", lambda _p: None)

        async def boom(host, slug, *, timeout=30, limit=100):
            raise AssertionError("must not list for unparseable remotes")

        monkeypatch.setattr(wm_module, "source_control_repo_reviews_v1", boom)
        asyncio.run(monitor.discover_prs(rows))
        assert ("auto-a", "scratch") not in monitor._source_control_cache


class TestWorktreeMonitorRefreshOne:
    """``refresh_one`` is the operator-explicit force-GET path: scoped
    to one (session, repo). Bypasses TTL + poll budget for the target
    row, leaves all other rows alone, still respects rate-limit
    backoff so the operator can't accidentally deepen the hole.
    """

    def _make_monitor(self, monkeypatch, *, rows, snapshot=None):
        from tools.dashboard import worktree_monitor as wm_module

        snapshot = snapshot or {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": None,
            "watch": {"mode": "silent"},
        }
        captured = {"calls": []}

        async def fake_fetch(row, all_rows, *, watch_mode="silent"):
            captured["calls"].append((row.session_name, row.repo_name))
            return {**snapshot, "watch": {"mode": watch_mode}}

        monkeypatch.setattr(wm_module, "_fetch_source_control", fake_fetch)
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: list(rows))
        return wm_module.WorktreeMonitor(), captured

    def test_refresh_one_fetches_only_target_row(self, monkeypatch):
        rows = [
            _row(session="auto-target", live=True),
            _row(session="auto-other", live=True),
        ]
        monitor, captured = self._make_monitor(monkeypatch, rows=rows)

        asyncio.run(monitor.refresh_one("auto-target", "autonomy"))

        # Exactly one fetch — the target row. ``auto-other`` was
        # untouched (the whole point of the per-row endpoint).
        assert captured["calls"] == [("auto-target", "autonomy")]

    def test_refresh_one_dead_bound_row_fetches_in_host_mode(self, monkeypatch):
        """auto-rn1dp: a DEAD session's row refreshes in host mode when its
        owner has a credential mapped, bound or not (auto-l3j2q); one
        without a mapping still skips the fetch."""
        from tools.dashboard import worktree_monitor as wm_module

        rows = [_row(session="auto-dead", live=False)]
        monitor, captured = self._make_monitor(monkeypatch, rows=rows)

        async def fake_bound_refresh(row, all_rows, bindings, *, watch_mode="silent"):
            captured["calls"].append((row.session_name, row.repo_name))
            return ({"state": "ready", "implementation": "autonomy/github",
                     "reason": None, "reviews": [], "review": None,
                     "watch": {"mode": watch_mode}}, False)

        monkeypatch.setattr(
            "tools.dashboard.worktree_monitor._refresh_bindings_via_rest",
            fake_bound_refresh,
        )
        monkeypatch.setattr(
            "agents.capabilities.github.service.derive_repo_host_and_slug",
            lambda _p: ("github.com", "anchore/autonomy"),
        )
        monkeypatch.setattr(
            "agents.capabilities.github.service.github_credential_entry",
            lambda _o, **_kw: "anchore:github.token",
        )
        monkeypatch.setattr(wm_module, "_read_bindings", lambda _row: [object()])

        asyncio.run(monitor.refresh_one("auto-dead", "autonomy"))
        assert captured["calls"] == [("auto-dead", "autonomy")]

        # Without a mapped credential, the dead row is skipped as before.
        captured["calls"].clear()
        monkeypatch.setattr(
            "agents.capabilities.github.service.github_credential_entry",
            _unmapped,
        )
        asyncio.run(monitor.refresh_one("auto-dead", "autonomy"))
        assert captured["calls"] == []

        # Mapped but unbound → refreshes too: its reads run host-side and
        # probe no container (auto-l3j2q).
        monkeypatch.setattr(
            "agents.capabilities.github.service.github_credential_entry",
            lambda _o, **_kw: "anchore:github.token",
        )
        monkeypatch.setattr(wm_module, "_read_bindings", lambda _row: [])
        asyncio.run(monitor.refresh_one("auto-dead", "autonomy"))
        assert captured["calls"] == [("auto-dead", "autonomy")]

    def test_refresh_one_bypasses_ttl(self, monkeypatch):
        from tools.dashboard import worktree_monitor as wm_module
        monkeypatch.setattr(wm_module, "SOURCE_CONTROL_WATCH_TTL_SECONDS", 60.0)

        rows = [_row(session="auto-x", live=True)]
        monitor, captured = self._make_monitor(monkeypatch, rows=rows)

        # Seed via background-allowed force, then do a per-row force —
        # second call must fetch even though we're well within the TTL.
        asyncio.run(monitor.refresh(force_capabilities=True))
        asyncio.run(monitor.refresh_one("auto-x", "autonomy"))

        assert len(captured["calls"]) == 2

    def test_refresh_one_respects_rate_limit_backoff(self, monkeypatch):
        from tools.dashboard import worktree_monitor as wm_module
        monkeypatch.setattr(wm_module, "RATE_LIMIT_BACKOFF_SECONDS", 60.0)

        rate_limited_snap = {
            "state": "degraded",
            "implementation": "autonomy/github",
            "reason": "rate_limited",
            "review": None,
            "watch": {"mode": "silent"},
        }
        rows = [_row(session="auto-x", live=True)]
        monitor, captured = self._make_monitor(
            monkeypatch, rows=rows, snapshot=rate_limited_snap,
        )

        # First call hits rate-limit -> arms backoff.
        asyncio.run(monitor.refresh_one("auto-x", "autonomy"))
        assert monitor._capability_backoff_until > 0.0
        assert len(captured["calls"]) == 1

        # Second call within the backoff window must NOT fetch — the
        # cached snapshot reflects the backoff.
        asyncio.run(monitor.refresh_one("auto-x", "autonomy"))
        assert len(captured["calls"]) == 1
        snap = monitor.get_source_control("auto-x", "autonomy")
        assert snap["reason"] == "rate_limited"
        assert "backoff_seconds_remaining" in (snap.get("details") or {})

    def test_refresh_one_clears_backoff_on_clean_response(self, monkeypatch):
        from tools.dashboard import worktree_monitor as wm_module
        monkeypatch.setattr(wm_module, "RATE_LIMIT_BACKOFF_SECONDS", 60.0)

        # Pre-arm the backoff to simulate "rate-limit recovered."
        rows = [_row(session="auto-x", live=True)]
        monitor, captured = self._make_monitor(monkeypatch, rows=rows)
        monitor._capability_backoff_until = time.monotonic() - 1.0  # already passed

        asyncio.run(monitor.refresh_one("auto-x", "autonomy"))

        # Clean response → backoff cleared.
        assert monitor._capability_backoff_until == 0.0


class TestWorktreeSemanticInvalidation:
    def test_session_org_resolver_reads_dashboard_row(self, monkeypatch):
        from tools.dashboard import org_identity
        from tools.dashboard import worktree_monitor as module

        monkeypatch.setattr(
            module.dashboard_db, "get_session",
            lambda session: {"project": "autonomy-codex"},
        )
        monkeypatch.setattr(
            org_identity, "session_org_slug",
            lambda row: "autonomy" if row["project"] == "autonomy-codex" else "",
        )
        assert module.org_for_session("auto-own") == "autonomy"

    def test_session_org_resolver_warns_on_db_failure(self, monkeypatch, caplog):
        import sqlite3
        from tools.dashboard import worktree_monitor as module

        def fail(_session):
            raise sqlite3.OperationalError("database unavailable")

        monkeypatch.setattr(module.dashboard_db, "get_session", fail)
        with caplog.at_level(logging.WARNING):
            assert module.org_for_session("auto-own") is None
        assert "failed to resolve org for session=auto-own" in caplog.text

    def test_session_org_resolver_does_not_hide_programming_errors(
        self, monkeypatch,
    ):
        from tools.dashboard import worktree_monitor as module

        def fail(_session):
            raise AttributeError("broken resolver wiring")

        monkeypatch.setattr(module.dashboard_db, "get_session", fail)
        with pytest.raises(AttributeError, match="broken resolver wiring"):
            module.org_for_session("auto-own")

    def test_pending_map_is_bounded_and_overflow_collapses_to_known_rows(
        self, monkeypatch,
    ):
        from tools.dashboard import worktree_monitor as module

        monkeypatch.setattr(module, "MAX_PENDING_INVALIDATIONS", 2)
        monitor = module.WorktreeMonitor()
        monitor._cache = [
            _row(session="auto-a", repo="one"),
            _row(session="auto-b", repo="two"),
        ]
        assert monitor.invalidate("new-a", "one") is True
        assert monitor.invalidate("new-b", "two") is True
        assert monitor.invalidate("new-c", "three") is False
        assert monitor._pending_invalidations == {}
        assert monitor._full_reconciliation_required is True

    def test_burst_coalesces_and_skips_capability_fetch(self, monkeypatch):
        from tools.dashboard import worktree_monitor as module

        async def scenario():
            monitor = module.WorktreeMonitor(interval_seconds=999)
            old = _row(session="auto-x", repo="autonomy", dirty=False)
            changed = _row(session="auto-x", repo="autonomy", dirty=True)
            monitor._cache = [old]
            monitor._lock = asyncio.Lock()
            monitor._invalidation_event = asyncio.Event()
            scans = []

            def fake_scan(*, session_filter=None, repo_filter=None):
                scans.append(
                    session_filter("auto-x") and repo_filter("autonomy")
                )
                return [changed]

            monkeypatch.setattr(module, "scan_all_worktrees", fake_scan)
            capability_calls = []

            async def forbidden(*args, **kwargs):
                capability_calls.append(True)

            monkeypatch.setattr(monitor, "_refresh_source_control", forbidden)
            published = []
            monitor.set_snapshot_callback(
                lambda sequence, rows: _capture(published, sequence, rows)
            )
            task = asyncio.create_task(monitor._invalidation_loop())
            try:
                for _ in range(100):
                    assert monitor.invalidate(
                        "auto-x", "autonomy", reason="post-commit",
                    )
                await asyncio.sleep(0.8)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert scans == [True]
            assert capability_calls == []
            assert monitor.get_all()[0].is_dirty is True
            assert len(published) == 1

        async def _capture(target, sequence, rows):
            target.append((sequence, rows))

        asyncio.run(scenario())


class TestWorktreeMonitorRateLimitBackoff:
    """When gh reports rate-limited, the monitor backs off all
    capability fetches for a window so we don't deepen the hole.
    Operator-forced refresh resets the back-off when the limit recovers.
    """

    def _make_monitor(self, monkeypatch, *, rows, responses):
        from tools.dashboard import worktree_monitor as wm_module

        idx = {"n": 0}

        async def fake_fetch(row, all_rows, *, watch_mode="silent"):
            i = idx["n"]
            idx["n"] += 1
            return responses[min(i, len(responses) - 1)]

        monkeypatch.setattr(wm_module, "_fetch_source_control", fake_fetch)
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: list(rows))
        return wm_module.WorktreeMonitor(), idx

    def test_rate_limited_response_arms_backoff_and_skips_subsequent(
        self, monkeypatch,
    ):
        from tools.dashboard import worktree_monitor as wm_module
        # Long backoff so the second refresh is comfortably inside it.
        monkeypatch.setattr(wm_module, "RATE_LIMIT_BACKOFF_SECONDS", 60.0)

        rate_limited = {
            "state": "degraded",
            "implementation": "autonomy/github",
            "reason": "rate_limited",
            "review": None,
            "watch": {"mode": "silent"},
            "details": {"error": "GitHub API rate limit exceeded"},
        }
        rows = [_row(session="auto-live", live=True)]
        monitor, idx = self._make_monitor(
            monkeypatch, rows=rows, responses=[rate_limited],
        )

        # Force the seed since silent rows don't fetch in background
        # under the new policy; rate-limit reply is what we want to
        # arm the back-off.
        asyncio.run(monitor.refresh(force_capabilities=True))
        # Subsequent unforced refresh is back-off-skipped.
        asyncio.run(monitor.refresh())

        # Only one actual fetch — the second was skipped due to back-off.
        assert idx["n"] == 1
        snap = monitor.get_source_control("auto-live", "autonomy")
        assert snap is not None
        assert snap["reason"] == "rate_limited"

    def test_force_capabilities_clears_backoff_on_clean_refresh(self, monkeypatch):
        from tools.dashboard import worktree_monitor as wm_module
        monkeypatch.setattr(wm_module, "RATE_LIMIT_BACKOFF_SECONDS", 60.0)

        rate_limited = {
            "state": "degraded",
            "implementation": "autonomy/github",
            "reason": "rate_limited",
            "review": None,
            "watch": {"mode": "silent"},
        }
        ready = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": None,
            "watch": {"mode": "silent"},
        }
        rows = [_row(session="auto-live", live=True)]
        monitor, idx = self._make_monitor(
            monkeypatch, rows=rows, responses=[rate_limited, ready],
        )
        # Force seed — rate-limited reply arms the back-off.
        asyncio.run(monitor.refresh(force_capabilities=True))
        assert monitor._capability_backoff_until > 0.0

        asyncio.run(monitor.refresh(force_capabilities=True))
        assert monitor._capability_backoff_until == 0.0
        snap = monitor.get_source_control("auto-live", "autonomy")
        assert snap["reason"] is None

    def test_rate_limited_synth_for_previously_uncached_row(self, monkeypatch):
        from tools.dashboard import worktree_monitor as wm_module
        monkeypatch.setattr(wm_module, "RATE_LIMIT_BACKOFF_SECONDS", 60.0)

        rate_limited = {
            "state": "degraded",
            "implementation": "autonomy/github",
            "reason": "rate_limited",
            "review": None,
            "watch": {"mode": "silent"},
        }

        rows_first = [_row(session="auto-old", live=True)]
        idx = {"n": 0}

        async def fake_fetch(row, all_rows, *, watch_mode="silent"):
            idx["n"] += 1
            return rate_limited

        monkeypatch.setattr(wm_module, "_fetch_source_control", fake_fetch)
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: list(rows_first))
        monitor = wm_module.WorktreeMonitor()

        # Force seed — rate-limited reply arms the back-off.
        asyncio.run(monitor.refresh(force_capabilities=True))
        # New row appears in the next scan — no cached snapshot for it.
        rows_second = [
            _row(session="auto-old", live=True),
            _row(session="auto-new", live=True),
        ]
        monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: list(rows_second))
        asyncio.run(monitor.refresh())

        # Still only one underlying fetch — second refresh was
        # back-off-skipped for both rows.
        assert idx["n"] == 1
        new_snap = monitor.get_source_control("auto-new", "autonomy")
        assert new_snap is not None
        assert new_snap["reason"] == "rate_limited"
        assert "backoff_seconds_remaining" in (new_snap.get("details") or {})


# ── /api/worktrees row JSON includes source_control when cached ───────


class TestWorktreeApiSourceControlBlock:
    """Row JSON emits ``source_control`` only when the monitor has a
    cached snapshot. Non-live rows must not carry the field.
    """

    def test_get_worktrees_includes_source_control_when_cached(
        self, test_client, monkeypatch,
    ):
        from tools.dashboard import server

        rows = [_row(session="auto-live", live=True)]
        snapshot = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": {
                "number": 99,
                "url": "https://github.com/x/y/pull/99",
                "title": "Wire it",
                "body": "",
                "head_sha": "deadbeef",
                "base_branch": "main",
                "state": "open",
                "is_draft": False,
                "aggregate_state": "green",
                "running": False,
                "checks": [],
            },
        }

        monkeypatch.setattr(server.worktree_monitor, "get_all", lambda: list(rows))
        monkeypatch.setattr(
            server.worktree_monitor, "get_rendered_json", lambda org="": None,
        )
        monkeypatch.setattr(
            server.worktree_monitor,
            "get_source_control",
            lambda session, repo: snapshot if (session, repo) == ("auto-live", "autonomy") else None,
        )

        resp = test_client.get("/api/worktrees")

        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["source_control"] == snapshot

    def test_get_worktrees_omits_source_control_when_not_cached(
        self, test_client, monkeypatch,
    ):
        from tools.dashboard import server

        rows = [_row(session="auto-dead", live=False)]
        monkeypatch.setattr(server.worktree_monitor, "get_all", lambda: list(rows))
        monkeypatch.setattr(
            server.worktree_monitor, "get_rendered_json", lambda org="": None,
        )
        monkeypatch.setattr(
            server.worktree_monitor, "get_source_control", lambda *_: None,
        )

        resp = test_client.get("/api/worktrees")

        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert "source_control" not in data[0]


# ── Serializer purity + pre-rendered payload (auto-yq27f) ─────────────


class TestWorktreeSerializerOffLoop:
    """The ~0.5s /api/worktrees event-loop stall came from the request-path
    serializer spawning ~400 git subprocesses to resolve ``target_branch``,
    plus a per-request json.dumps of a 6.5 MiB payload. Both now happen once
    per sweep on the worker thread; the request path is git-free and reuses
    pre-encoded bytes.
    """

    def test_worktree_state_json_is_pure_no_git(self, monkeypatch):
        """The row serializer must spawn zero git. Belt-and-braces: make
        ``_git_output`` explode and assert the serializer still returns.

        This test FAILS against ``master`` (where the serializer calls
        ``worktree_target_branch_name`` → ``_repo_default_branch`` → git) and
        passes once the label is read off the row.
        """
        from tools.dashboard import server
        from agents import workspace_manager

        def _boom(*_a, **_k):
            raise AssertionError(
                "git spawned from the request-path worktree serializer"
            )

        monkeypatch.setattr(workspace_manager, "_git_output", _boom)
        monkeypatch.setattr(workspace_manager, "_git_output_bytes", _boom)
        # Isolate from the sessions DB so the test asserts serializer purity,
        # not DB wiring — the org/meta lookup is a DB read, never git.
        monkeypatch.setattr(server, "_session_meta_for_tmux", lambda _name: {
            "title": "", "project": "", "harness": None, "model": None,
            "org": {
                "slug": "autonomy", "name": "Autonomy", "color": "#000",
                "initial": "A", "favicon": None, "resolved": True,
            },
        })
        monkeypatch.setattr(
            server.worktree_monitor, "get_source_control", lambda *_: None,
        )

        payload = server._worktree_state_json(_row(target_branch="master"))

        assert payload["target_branch"] == "master"

    def test_api_worktrees_serves_prerendered_bytes(self, test_client, monkeypatch):
        """The polling endpoint returns the sweep's pre-encoded bytes and does
        NOT re-serialize rows per request (acceptance #2b)."""
        from tools.dashboard import server

        sentinel = [{
            "session_name": "auto-pre",
            "target_branch": "master",
            "org": {"slug": "autonomy"},
        }]
        raw = json.dumps(
            sentinel, ensure_ascii=False, allow_nan=False, indent=None,
            separators=(",", ":"),
        ).encode("utf-8")

        monkeypatch.setattr(
            server.worktree_monitor, "get_rendered_json",
            lambda org="": raw if org == "" else b"[]",
        )

        def _boom(*_a, **_k):
            raise AssertionError("row serializer ran on the request path")

        monkeypatch.setattr(server, "_worktree_state_json", _boom)

        resp = test_client.get("/api/worktrees")

        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.content == raw
        assert resp.json() == sentinel

    def test_api_worktrees_falls_back_when_no_render_yet(self, test_client, monkeypatch):
        """Before the first sweep renders (``get_rendered_json`` → None) the
        handler renders per-request from ``get_all`` so a cold cache still
        serves correct data."""
        _server, _fake = _install_fake_monitor(monkeypatch, [_row(session="auto-cold")])

        resp = test_client.get("/api/worktrees")

        assert resp.status_code == 200
        data = resp.json()
        assert [r["session_name"] for r in data] == ["auto-cold"]
        assert data[0]["target_branch"] == "master"

    def test_build_rendered_payload_partitions_and_is_byte_identical(self):
        """The sweep's per-org pre-encode is byte-identical to what a
        per-request ``JSONResponse`` would have produced, so caching it is a
        pure performance move (acceptance #4)."""
        from starlette.responses import JSONResponse
        from tools.dashboard.worktree_monitor import WorktreeMonitor

        mon = WorktreeMonitor()
        rows = [
            _row(session="auto-a", repo="autonomy"),
            _row(session="auto-b", repo="widgets_ng"),
        ]
        mon._cache = rows
        org_by_session = {"auto-a": "autonomy", "auto-b": "anchore"}

        def _render(row):
            return {
                "session_name": row.session_name,
                "target_branch": row.target_branch,
                "org": {"slug": org_by_session[row.session_name]},
            }

        mon.set_row_renderer(_render)
        by_org = mon._build_rendered_payload()

        assert set(by_org) == {"", "autonomy", "anchore"}
        full = [_render(r) for r in rows]
        assert by_org[""] == JSONResponse(full).body
        assert by_org["autonomy"] == JSONResponse([full[0]]).body
        assert by_org["anchore"] == JSONResponse([full[1]]).body
        assert json.loads(by_org[""]) == full

    def test_refresh_calls_snapshot_callback_after_releasing_lock(
        self, monkeypatch,
    ):
        from tools.dashboard import worktree_monitor as wm_module

        row = _row(session="auto-live", live=True)
        monkeypatch.setattr(
            wm_module, "scan_all_worktrees", lambda **kwargs: [row],
        )
        monitor = wm_module.WorktreeMonitor()
        observations = []

        async def callback(sequence, rows):
            observations.append((sequence, list(rows), monitor._lock.locked()))

        monitor.set_snapshot_callback(callback)
        result = asyncio.run(monitor.refresh())

        assert result == [row]
        assert observations == [(1, [row], False)]

    def test_refresh_callback_failure_preserves_authoritative_cache(
        self, monkeypatch, caplog,
    ):
        from tools.dashboard import worktree_monitor as wm_module

        row = _row(session="auto-live", live=True)
        monkeypatch.setattr(
            wm_module, "scan_all_worktrees", lambda **kwargs: [row],
        )
        monitor = wm_module.WorktreeMonitor()

        async def callback(_sequence, _rows):
            raise RuntimeError("event bus unavailable")

        monitor.set_snapshot_callback(callback)
        result = asyncio.run(monitor.refresh())

        assert result == [row]
        assert monitor.get_all() == [row]
        assert "snapshot callback failed" in caplog.text

    def test_refresh_one_calls_snapshot_callback_after_releasing_lock(
        self, monkeypatch,
    ):
        from tools.dashboard import worktree_monitor as wm_module

        row = _row(session="auto-dead", live=False)
        monkeypatch.setattr(
            wm_module, "scan_all_worktrees", lambda **kwargs: [row],
        )
        monkeypatch.setattr(wm_module, "_read_bindings", lambda _row: [])
        monitor = wm_module.WorktreeMonitor()
        observations = []

        async def callback(sequence, rows):
            observations.append((sequence, list(rows), monitor._lock.locked()))

        monitor.set_snapshot_callback(callback)
        result = asyncio.run(monitor.refresh_one("auto-dead", "autonomy"))

        assert result == [row]
        assert observations == [(1, [row], False)]


def _published_worktree_events(monkeypatch, snapshots):
    """Publish each (sequence, rows) through a real EventBus; return the
    ``worktrees`` payloads a subscriber received (the bus's dedup applies)."""
    from tools.dashboard import server
    from tools.dashboard.event_bus import EventBus

    bus = EventBus()
    monkeypatch.setattr(server, "event_bus", bus)
    monkeypatch.setattr(
        server, "_worktree_state_json",
        lambda row: {
            "session_name": row.session_name,
            "repo_name": row.repo_name,
            "commits_ahead": row.commits_ahead,
            "is_dirty": row.is_dirty,
            "dirty_count": len(row.dirty_files or []),
            "dirty_files": row.dirty_files,
            "commits": [{"sha": "a" * 40, "body": "x" * 500}],
            "worktree_path": "/somewhere/" + row.session_name,
        },
    )
    monkeypatch.setattr(server, "_published_worktree_snapshot_sequence", 0)

    async def go():
        queue = bus.subscribe()
        for sequence, rows in snapshots:
            await server._publish_worktree_snapshot(sequence, rows)
        out = []
        while not queue.empty():
            topic, data, _seq = queue.get_nowait()
            if topic == "worktrees":
                out.append(data)
        return out

    return asyncio.run(go())


def test_worktree_snapshot_publisher_broadcasts_changed_rows_once(monkeypatch):
    clean = _row(session="auto-live", live=True)
    dirty = replace(clean, is_dirty=True)

    events = _published_worktree_events(monkeypatch, [
        (1, [clean]), (2, [clean]), (3, [dirty]), (2, [clean]),
    ])

    assert len(events) == 2
    assert events[-1][0]["is_dirty"] is True


def test_a_refresh_that_only_reorders_rows_is_not_broadcast(monkeypatch):
    """SJC-2, 2026-11-02: refreshing one row moved it to the end of the
    monitor's cache, and each reorder re-broadcast the full list (up to 20
    times in 2.5 s). Sorted summaries make a reorder the same payload."""
    a = _row(session="auto-a", live=True)
    b = _row(session="auto-b", live=True)

    events = _published_worktree_events(monkeypatch, [(1, [a, b]), (2, [b, a])])

    assert len(events) == 1


def test_worktree_bus_rows_are_summaries_without_commits_or_paths(monkeypatch):
    """Every bus consumer reads a few per-row fields; commit lists, file
    lists and paths stay on GET /api/worktrees."""
    from tools.dashboard import worktree_summary

    row = replace(_row(session="auto-live", live=True), is_dirty=True,
                  dirty_files=["a.py", "b.py"])

    (event,) = _published_worktree_events(monkeypatch, [(1, [row])])

    (published,) = event
    assert set(published) <= set(worktree_summary.SUMMARY_FIELDS)
    assert "commits" not in published and "dirty_files" not in published
    assert "worktree_path" not in published
    assert published["dirty_count"] == 2 and published["is_dirty"] is True


# ── Watch / nag mode persistence (P4) ─────────────────────────────────


@pytest.mark.usefixtures("isolated_settings_db")
class TestWorktreeMonitorNagMode:
    """``WorktreeMonitor`` persists the per-row nag mode in memory and
    exposes it on the cached source_control snapshot.
    """

    def test_default_nag_mode_is_silent(self):
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        assert monitor.get_nag_mode("auto-x", "autonomy") == "silent"

    def test_set_nag_mode_persists_across_lookups(self):
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        monitor.set_nag_mode("auto-x", "autonomy", "nag_all")
        assert monitor.get_nag_mode("auto-x", "autonomy") == "nag_all"
        # Distinct repo on the same session keeps its own default.
        assert monitor.get_nag_mode("auto-x", "widgets") == "silent"

    def test_set_nag_mode_persists_across_monitor_restart(self):
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        monitor.set_nag_mode("auto-x", "autonomy", "nag_all", duration_seconds=600)

        fresh = wm_module.WorktreeMonitor()
        assert fresh.get_nag_mode("auto-x", "autonomy") == "nag_all"
        assert 0.0 < fresh.get_nag_expiry_remaining("auto-x", "autonomy") <= 600.0

    def test_set_nag_mode_rejects_invalid_value(self):
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        with pytest.raises(ValueError):
            monitor.set_nag_mode("auto-x", "autonomy", "loud")

    def test_set_nag_mode_updates_cached_snapshot_in_place(self):
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        monitor._source_control_cache[("auto-x", "autonomy")] = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "review": None,
            "watch": {"mode": "silent"},
        }
        monitor.set_nag_mode("auto-x", "autonomy", "nag_done")
        cached = monitor.get_source_control("auto-x", "autonomy")
        # Cached watch block now carries both the mode and the
        # operator-visible expiry countdown — every nag request is
        # time-limited (Jeremy 2026-04-30).
        assert cached["watch"]["mode"] == "nag_done"
        assert cached["watch"]["expires_in_seconds"] > 0

    def test_nag_mode_auto_reverts_to_silent_after_expiry(self, monkeypatch):
        """Per Jeremy (2026-04-30): you can never request infinite nags.
        After the configured duration elapses, ``get_nag_mode`` returns
        silent without any explicit revert call.
        """
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        # Duration must comfortably outlast the set_nag_mode Settings write
        # plus scheduler jitter under a loaded parallel run — with 1.0s the
        # immediate lookup raced expiry and flaked (observed >1.1s elapsed).
        monitor.set_nag_mode(
            "auto-x", "autonomy", "nag_all", duration_seconds=3.0,
        )
        assert monitor.get_nag_mode("auto-x", "autonomy") == "nag_all"
        time.sleep(3.4)
        # Past expiry — entry remains in-memory but the live mode is
        # silent so the polling decision tree won't poll any more.
        assert monitor.get_nag_mode("auto-x", "autonomy") == "silent"
        assert monitor.get_nag_expiry_remaining("auto-x", "autonomy") == 0.0

    def test_set_nag_mode_clamps_long_durations_to_max(self):
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        # Try to ask for 100 hours — should be clamped to the 4-hour
        # ceiling (NAG_MAX_DURATION_SECONDS).
        monitor.set_nag_mode(
            "auto-x", "autonomy", "nag_all", duration_seconds=360_000.0,
        )
        remaining = monitor.get_nag_expiry_remaining("auto-x", "autonomy")
        assert remaining <= wm_module.NAG_MAX_DURATION_SECONDS

    def test_set_nag_mode_rejects_zero_or_negative_duration(self):
        from tools.dashboard import worktree_monitor as wm_module

        monitor = wm_module.WorktreeMonitor()
        with pytest.raises(ValueError):
            monitor.set_nag_mode(
                "auto-x", "autonomy", "nag_all", duration_seconds=0.0,
            )
        with pytest.raises(ValueError):
            monitor.set_nag_mode(
                "auto-x", "autonomy", "nag_all", duration_seconds=-5.0,
            )

    def test_expired_persisted_watch_reverts_to_silent_after_restart(self):
        from tools.dashboard import worktree_monitor as wm_module
        from tools.graph import settings_ops

        settings_ops.upsert_by_key(
            "dashboard.worktree.watch",
            1,
            "auto-x:autonomy",
            {
                "mode": "nag_all",
                "expires_at": time.time() - 60.0,
            },
            org="autonomy",
        )

        fresh = wm_module.WorktreeMonitor()
        assert fresh.get_nag_mode("auto-x", "autonomy") == "silent"
        row = settings_ops.read_set_key(
            "dashboard.worktree.watch",
            "auto-x:autonomy",
            org="autonomy",
        )
        assert row is None


@pytest.mark.usefixtures("isolated_settings_db")
class TestWorktreeWatchEndpoint:
    """``PUT /api/worktrees/{session}/{repo}/watch`` writes the nag mode."""

    def test_put_watch_sets_mode(self, test_client, monkeypatch):
        from tools.dashboard import server

        captured = {}

        def fake_set(session, repo, mode, *, duration_seconds=None):
            captured["args"] = (session, repo, mode)
            captured["duration_seconds"] = duration_seconds
            return mode

        monkeypatch.setattr(server.worktree_monitor, "set_nag_mode", fake_set)
        monkeypatch.setattr(
            server.worktree_monitor, "get_nag_expiry_remaining",
            lambda *_: 3600.0,
        )

        resp = test_client.put(
            "/api/worktrees/auto-x/autonomy/watch",
            json={"mode": "nag_all"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "ok": True,
            "session_name": "auto-x",
            "repo_name": "autonomy",
            "mode": "nag_all",
            "expires_in_seconds": 3600,
        }
        assert captured["args"] == ("auto-x", "autonomy", "nag_all")
        # No explicit duration passed in body -> None reaches set_nag_mode,
        # which then applies its own NAG_DEFAULT_DURATION_SECONDS.
        assert captured["duration_seconds"] is None

    def test_put_watch_accepts_explicit_duration(self, test_client, monkeypatch):
        """Body can include ``duration_seconds`` to override the default."""
        from tools.dashboard import server

        captured = {}

        def fake_set(session, repo, mode, *, duration_seconds=None):
            captured["duration_seconds"] = duration_seconds
            return mode

        monkeypatch.setattr(server.worktree_monitor, "set_nag_mode", fake_set)
        monkeypatch.setattr(
            server.worktree_monitor, "get_nag_expiry_remaining",
            lambda *_: 600.0,
        )

        resp = test_client.put(
            "/api/worktrees/auto-x/autonomy/watch",
            json={"mode": "nag_done", "duration_seconds": 600},
        )

        assert resp.status_code == 200
        assert captured["duration_seconds"] == 600
        assert resp.json()["expires_in_seconds"] == 600

    def test_put_watch_rejects_unknown_mode(self, test_client, monkeypatch):
        from tools.dashboard import server

        called = {"set": False}

        def fake_set(*_):
            called["set"] = True
            raise AssertionError("set_nag_mode should not run on invalid mode")

        monkeypatch.setattr(server.worktree_monitor, "set_nag_mode", fake_set)

        resp = test_client.put(
            "/api/worktrees/auto-x/autonomy/watch",
            json={"mode": "loud"},
        )

        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid mode"
        assert called["set"] is False

    def test_put_watch_defaults_missing_mode_to_silent(self, test_client, monkeypatch):
        from tools.dashboard import server

        captured = {}

        def fake_set(session, repo, mode, *, duration_seconds=None):
            captured["args"] = (session, repo, mode)
            return mode

        monkeypatch.setattr(server.worktree_monitor, "set_nag_mode", fake_set)
        monkeypatch.setattr(
            server.worktree_monitor, "get_nag_expiry_remaining", lambda *_: 0.0,
        )

        resp = test_client.put("/api/worktrees/auto-x/autonomy/watch", json={})

        assert resp.status_code == 200
        assert captured["args"] == ("auto-x", "autonomy", "silent")


# ── Operator-declared review bindings (auto-nrqbs) ─────────────────────


@pytest.fixture
def isolated_settings_db(monkeypatch, tmp_path):
    """Hermetic Settings, orgs-tree, NO pin: binding/cache writes go at
    explicit org='autonomy' while server paths also touch 'personal' —
    no single pin agrees with both under the fail-loud resolver."""
    from tools.graph.db import GraphDB
    orgs = tmp_path / "orgs"
    orgs.mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    db_path = orgs / "autonomy.db"
    # The module's autouse org-DB seeder may have already created this in
    # the same tree; create only when absent so the two don't collide.
    if not db_path.exists():
        GraphDB.create_org_db("autonomy").close()
    yield db_path


class TestWorktreeReviewBindings:
    """Resolver wiring: bindings drive composition; absence falls back to legacy."""

    def test_no_bindings_falls_back_to_legacy_auto_detect(
        self, isolated_settings_db, monkeypatch,
    ):
        """When no binding exists, the resolver still runs the legacy
        ``gh pr list`` auto-detect path. Behavior unchanged for unbound rows.
        """
        from agents.capabilities.github import probe as github_probe
        from agents.capabilities.github import service as wg
        from tools.dashboard import worktree_monitor as wm

        async def fake_probe(_session, *, timeout=3):
            return github_probe.ProbeResult(state=github_probe.STATE_READY, reason=None)

        async def fake_review_read(*args, **kwargs):
            return wg.WorktreeGithubExecResult(
                operation=wg.OP_REVIEW_READ,
                session_name=kwargs.get("session_name") or "auto-x",
                repo_name="autonomy",
                ok=True,
                stdout='[{"number": 7, "title": "Legacy auto-detected", '
                       '"body": "", "state": "OPEN", "headRefName": "session/auto-x", '
                       '"baseRefName": "main", "isDraft": false, '
                       '"statusCheckRollup": [], "commits": []}]',
            )

        monkeypatch.setattr(github_probe, "probe_v1", fake_probe)
        monkeypatch.setattr(wm, "source_control_review_read_v1", fake_review_read)
        monkeypatch.setattr(wm, "_seed_bindings_from_legacy_reviews", lambda *_args, **_kwargs: None)

        row = _row(session="auto-x", repo="autonomy", live=True)
        snapshot = asyncio.run(wm._fetch_source_control(row, [row]))
        assert snapshot["state"] == "ready"
        # Legacy single-PR review wraps as a 1-item plural list.
        assert len(snapshot["reviews"]) == 1
        assert snapshot["reviews"][0]["number"] == 7
        # Back-compat alias also present.
        assert snapshot["review"]["number"] == 7

    def test_mapped_owner_reads_host_side_without_probing_the_container(
        self, isolated_settings_db, monkeypatch,
    ):
        """auto-l3j2q: a row whose owner has a credential mapped is read in
        host mode; the session's container, which holds no GitHub
        credential, is never probed."""
        from agents.capabilities.github import probe as github_probe
        from agents.capabilities.github import service as wg
        from tools.dashboard import worktree_monitor as wm

        async def no_probe(_session, *, timeout=3):
            raise AssertionError("the container must not be probed")

        async def fake_review_read(*args, **kwargs):
            return wg.WorktreeGithubExecResult(
                operation=wg.OP_REVIEW_READ, session_name="auto-x", repo_name="autonomy",
                ok=True,
                stdout='[{"number": 9, "title": "Host", "body": "", "state": "OPEN", '
                       '"headRefName": "session/auto-x", "baseRefName": "main", '
                       '"isDraft": false, "statusCheckRollup": [], "commits": []}]',
            )

        monkeypatch.setattr(github_probe, "probe_v1", no_probe)
        monkeypatch.setattr(wm, "source_control_review_read_v1", fake_review_read)
        monkeypatch.setattr(wm, "_seed_bindings_from_legacy_reviews", lambda *_a, **_k: None)
        monkeypatch.setattr(wm, "_owner_mapped", lambda _row: True)

        row = _row(session="auto-x", repo="autonomy", live=True)
        snapshot = asyncio.run(wm._fetch_source_control(row, [row]))
        assert snapshot["state"] == "ready"
        assert snapshot["reviews"][0]["number"] == 9

    def test_legacy_path_auto_seeds_bindings_and_review_cache(
        self, monkeypatch, isolated_settings_db,
    ):
        """First observation through the legacy branch-discovery path
        should seed both review bindings and the persistent review cache."""
        from agents.capabilities.github import probe as github_probe
        from agents.capabilities.github import service as wg
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        head100 = "1000000000000000000000000000000000000100"
        head101 = "1010000000000000000000000000000000000101"
        base000 = "0000000000000000000000000000000000000001"

        async def fake_probe(_session, *, timeout=3):
            return github_probe.ProbeResult(state=github_probe.STATE_READY, reason=None)

        raw = json.dumps([
            {
                "number": 100,
                "id": "PR_kwDO100",
                "title": "Stack base",
                "body": "",
                "state": "OPEN",
                "url": "https://github.com/x/y/pull/100",
                "headRefName": "session/auto-x",
                "headRefOid": head100,
                "baseRefName": "main",
                "isDraft": False,
                "statusCheckRollup": [],
                "commits": [{"oid": head100}],
            },
            {
                "number": 101,
                "id": "PR_kwDO101",
                "title": "Stack top",
                "body": "",
                "state": "OPEN",
                "url": "https://github.com/x/y/pull/101",
                "headRefName": "session/auto-x",
                "headRefOid": head101,
                "baseRefName": "main",
                "isDraft": False,
                "statusCheckRollup": [],
                "commits": [{"oid": head101}],
            },
        ])

        async def fake_review_read(*args, **kwargs):
            return wg.WorktreeGithubExecResult(
                operation=wg.OP_REVIEW_READ,
                session_name=kwargs.get("session_name") or "auto-x",
                repo_name="autonomy",
                ok=True,
                stdout=raw,
            )

        monkeypatch.setattr(github_probe, "probe_v1", fake_probe)
        monkeypatch.setattr(wm, "source_control_review_read_v1", fake_review_read)
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")
        monkeypatch.setattr(wm, "_default_binding_base_sha", lambda _row: base000)

        row = _row(
            session="auto-x",
            repo="autonomy",
            live=True,
            ahead=2,
            commits=[
                _commit(head100, "Stack base commit"),
                _commit(head101, "Stack top commit"),
            ],
        )
        snapshot = asyncio.run(wm._fetch_source_control(row, [row]))

        assert snapshot["state"] == "ready"
        assert [review["number"] for review in snapshot["reviews"]] == [100, 101]

        bindings = settings_ops.read_set(
            "autonomy.worktree.review_binding",
            prefix="auto-x:autonomy:session/auto-x",
            org="autonomy",
        ).to_dict()
        assert bindings["auto-x:autonomy:session/auto-x:100"].payload["base_sha"] == base000
        assert bindings["auto-x:autonomy:session/auto-x:101"].payload["base_sha"] == head100

        cache_rows = settings_ops.read_set(
            "autonomy.source_control.review_state",
            prefix="owner/repo",
            org="autonomy",
        ).to_dict()
        assert cache_rows["owner/repo:100"].payload["head_sha"] == head100
        assert cache_rows["owner/repo:101"].payload["head_sha"] == head101
        assert cache_rows["owner/repo:100"].payload["node_id"] == "PR_kwDO100"
        assert cache_rows["owner/repo:101"].payload["node_id"] == "PR_kwDO101"
        assert cache_rows["owner/repo:100"].payload["checks"] == []

    def test_binding_present_composes_from_cache_with_zero_gh_calls(
        self, isolated_settings_db, monkeypatch,
    ):
        """When the operator declared a binding and the cache is hot,
        the snapshot is composed from the Setting rows alone — no
        docker exec / gh fan-out."""
        from tools.graph import settings_ops
        from tools.dashboard import worktree_monitor as wm
        from agents.capabilities.github import service as wg

        # Seed binding + cache.
        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:session/auto-x:42",
            {"base_sha": "fa12cd34"},
            org="autonomy",
        )
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:42",
            {
                "title": "Cached PR", "body": "from cache",
                "node_id": "PR_kwDO42",
                "state": "open", "head_sha": "head456", "base_sha": "real-base",
                "base_branch": "main", "is_draft": False, "provider": "github",
                "url": "https://example/pull/42",
                "checks": [
                    {"id": "build", "label": "build", "status": "pass"},
                    {"id": "test",  "label": "test",  "status": "running"},
                ],
            },
            org="autonomy",
        )

        # If anything reaches gh, the test fails loudly.
        async def boom(*args, **kwargs):
            raise AssertionError("legacy auto-detect should not run when binding exists")

        monkeypatch.setattr(wm, "source_control_review_read_v1", boom)
        # ``worktree_monitor`` imported derive_repo_slug at module load,
        # so patch the already-bound name on the consumer module rather
        # than the source — patching wg.derive_repo_slug would no-op.
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        row = _row(session="auto-x", repo="autonomy", live=True)
        snapshot = asyncio.run(wm._fetch_source_control(row, [row]))
        assert snapshot["state"] == "ready"
        assert len(snapshot["reviews"]) == 1
        review = snapshot["reviews"][0]
        assert review["number"] == 42
        assert review["node_id"] == "PR_kwDO42"
        assert review["title"] == "Cached PR"
        # Binding base_sha overrides cache.base_sha for per-PR scoping.
        assert review["base_sha"] == "fa12cd34"
        # Running disc bubbles up from the cached check entries.
        assert review["running"] is True

    def test_background_refresh_rehydrates_bound_snapshot_from_settings_after_restart(
        self, isolated_settings_db, monkeypatch,
    ):
        """A monitor restart should rebuild the visible source_control block
        from persistent bindings + review_state without requiring a force refresh."""
        from tools.graph import settings_ops
        from tools.dashboard import worktree_monitor as wm

        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:session/auto-x:42",
            {"base_sha": "fa12cd34"},
            org="autonomy",
        )
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:42",
            {
                "title": "Cached PR", "body": "from cache",
                "state": "open", "head_sha": "head456", "base_sha": "real-base",
                "base_branch": "main", "is_draft": False, "provider": "github",
                "url": "https://example/pull/42",
                "checks": [
                    {"id": "build", "label": "build", "status": "pass"},
                ],
            },
            org="autonomy",
        )

        async def boom(*args, **kwargs):
            raise AssertionError("restart rehydrate should not hit gh")

        monkeypatch.setattr(wm, "source_control_review_read_v1", boom)
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        row = _row(session="auto-x", repo="autonomy", live=True)
        monitor = wm.WorktreeMonitor()
        asyncio.run(monitor._refresh_source_control([row]))

        snapshot = monitor.get_source_control("auto-x", "autonomy")
        assert snapshot is not None
        assert snapshot["state"] == "ready"
        assert snapshot["reviews"][0]["number"] == 42
        assert snapshot["reviews"][0]["title"] == "Cached PR"

    def test_stacked_pr_bindings_compose_into_ordered_list(
        self, isolated_settings_db, monkeypatch,
    ):
        """Two bindings on one branch produce a 2-item ``reviews`` list."""
        from tools.graph import settings_ops
        from tools.dashboard import worktree_monitor as wm
        from agents.capabilities.github import service as wg

        for review_id, base_sha in [("100", "ba100abc"), ("101", "ba101abc")]:
            settings_ops.add_setting(
                "autonomy.worktree.review_binding", 1,
                f"auto-x:autonomy:session/auto-x:{review_id}",
                {"base_sha": base_sha},
                org="autonomy",
            )
            settings_ops.add_setting(
                "autonomy.source_control.review_state", 1,
                f"owner/repo:{review_id}",
                {
                    "title": f"Stack #{review_id}", "body": "",
                    "state": "open", "head_sha": f"head{review_id}",
                    "base_sha": "ignored-by-resolver", "base_branch": "main",
                    "is_draft": False, "provider": "github",
                },
                org="autonomy",
            )

        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")
        row = _row(session="auto-x", repo="autonomy", live=True)
        snapshot = asyncio.run(wm._fetch_source_control(row, [row]))
        ids = sorted(r["review_id"] for r in snapshot["reviews"])
        assert ids == ["100", "101"]

    def test_branch_renamed_bindings_fall_back_by_cached_head_sha(
        self, isolated_settings_db, monkeypatch,
    ):
        """If the branch name changed but the same stacked PR head SHAs
        are still in the local commit list, the resolver should recover
        the old binding set instead of dropping the whole PR surface."""
        from tools.graph import settings_ops
        from tools.dashboard import worktree_monitor as wm

        head100 = "1000000000000000000000000000000000000100"
        head101 = "1010000000000000000000000000000000000101"
        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:feature/old-stack:100",
            {"base_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
            org="autonomy",
        )
        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:feature/old-stack:101",
            {"base_sha": head100},
            org="autonomy",
        )
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:100",
            {
                "title": "Recovered #100", "body": "",
                "state": "open", "head_sha": head100,
                "base_sha": "ignored", "base_branch": "main",
                "is_draft": False, "provider": "github",
            },
            org="autonomy",
        )
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:101",
            {
                "title": "Recovered #101", "body": "",
                "state": "open", "head_sha": head101,
                "base_sha": "ignored", "base_branch": "main",
                "is_draft": False, "provider": "github",
            },
            org="autonomy",
        )

        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")
        row = replace(_row(
            session="auto-x",
            repo="autonomy",
            live=True,
            ahead=2,
            commits=[
                _commit(head100, "Recovered commit one"),
                _commit(head101, "Recovered commit two"),
            ],
        ), branch="feature/new-stack")
        snapshot = asyncio.run(wm._fetch_source_control(row, [row]))
        ids = sorted(r["review_id"] for r in snapshot["reviews"])
        assert ids == ["100", "101"]

    def test_branch_fallback_requires_cached_head_sha_match(
        self, isolated_settings_db, monkeypatch,
    ):
        """Branch-scoped fallback must not bleed stale bindings onto an
        unrelated branch when none of the cached PR heads exist locally."""
        from tools.graph import settings_ops
        from tools.dashboard import worktree_monitor as wm

        oldhead = "2000000000000000000000000000000000000200"
        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:feature/old-stack:100",
            {"base_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},
            org="autonomy",
        )
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:100",
            {
                "title": "Stale #100", "body": "",
                "state": "open", "head_sha": oldhead,
                "base_sha": "ignored", "base_branch": "main",
                "is_draft": False, "provider": "github",
            },
            org="autonomy",
        )

        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")
        row = replace(_row(
            session="auto-x",
            repo="autonomy",
            live=True,
            ahead=1,
            commits=[_commit("9990000000000000000000000000000000000999", "Unrelated branch commit")],
        ), branch="feature/new-stack")
        assert wm._read_bindings(row) == []

    def test_binding_without_cache_marks_review_stale(
        self, isolated_settings_db, monkeypatch,
    ):
        """An operator declared the binding but no fetch has populated
        the cache yet — surface a stub flagged ``stale: True`` so the
        UI nudges toward Refresh."""
        from tools.graph import settings_ops
        from tools.dashboard import worktree_monitor as wm

        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:session/auto-x:9",
            {"base_sha": "abc123"},
            org="autonomy",
        )
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        row = _row(session="auto-x", repo="autonomy", live=True)
        snapshot = asyncio.run(wm._fetch_source_control(row, [row]))
        assert snapshot["state"] == "ready"
        assert snapshot.get("stale") is True
        assert snapshot["reviews"][0]["stale"] is True

    def test_cleanup_deletes_bindings_keeps_review_state_cache(
        self, isolated_settings_db,
    ):
        """``cleanup_session_worktrees`` wipes bindings for the session;
        the per-org review_state cache survives so the next worktree
        targeting the same review re-uses it."""
        from tools.graph import settings_ops
        from agents import workspace_manager

        # Seed: one binding for the session, one cache row for the same
        # review id (different setting key prefix).
        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-doomed:autonomy:session/auto-doomed:42",
            {"base_sha": "abc"},
            org="autonomy",
        )
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:42",
            {
                "title": "T", "body": "", "state": "open",
                "head_sha": "h", "base_sha": "b", "base_branch": "main",
                "is_draft": False, "provider": "github",
            },
            org="autonomy",
        )

        # Helper directly — exercising the same path cleanup_session_worktrees
        # invokes after the worktree directory is removed.
        deleted = workspace_manager._delete_review_bindings_for_session("auto-doomed")
        assert deleted == 1

        binding_rows = settings_ops.read_set(
            "autonomy.worktree.review_binding",
            prefix="auto-doomed",
            org="autonomy",
        )
        assert list(binding_rows.members) == []

        cache_rows = settings_ops.read_set(
            "autonomy.source_control.review_state",
            prefix="owner/repo",
            org="autonomy",
        ).to_dict()
        assert "owner/repo:42" in cache_rows

    def test_pr_diff_endpoint_uses_binding_base_sha_when_present(
        self, test_client, isolated_settings_db, monkeypatch,
    ):
        """``GET /api/worktrees/.../pr-diff`` scopes the diff to
        ``binding.base_sha..cache.head_sha`` when a binding exists."""
        from tools.dashboard import server
        from tools.graph import settings_ops

        # Prime the worktree monitor's snapshot cache directly so the
        # diff resolver reads our review object — no probe required.
        snapshot = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "reviews": [
                {
                    "number": 11, "review_id": "11", "url": "",
                    "title": "Bound PR", "body": "",
                    "head_sha": "headSHA", "base_sha": "baseSHA",
                    "state": "open", "is_draft": False,
                    "aggregate_state": "green", "running": False, "checks": [],
                },
            ],
            "review": None,
            "watch": {"mode": "silent"},
        }
        server.worktree_monitor._source_control_cache[("auto-x", "autonomy")] = snapshot

        captured: dict = {}

        def fake_detail(session_name, repo_name, *, base_sha=None, head_sha=None):
            captured["base"] = base_sha
            captured["head"] = head_sha
            return server.WorktreeDirtyDetail(files=[], patch="")

        monkeypatch.setattr(server, "get_session_worktree_integrated_diff", fake_detail)
        # The /api/worktrees stub bypass — we don't need monitor.refresh.
        monkeypatch.setattr(server.worktree_monitor, "get_all", lambda: [])
        # The monitor's background _loop() (started by the TestClient lifespan)
        # periodically calls refresh(), which REASSIGNS _source_control_cache to
        # a freshly built dict and drops our primed ("auto-x", "autonomy") key.
        # Alone the request beats the first refresh; under load the refresh fires
        # first and this flakes. Neutralise the rebuild so the primed cache is
        # stable regardless of timing.
        async def _no_refresh():
            return None
        monkeypatch.setattr(server.worktree_monitor, "refresh", _no_refresh)

        resp = test_client.get("/api/worktrees/auto-x/autonomy/pr-diff")
        assert resp.status_code == 200
        assert captured["base"] == "baseSHA"
        assert captured["head"] == "headSHA"
        # cleanup
        server.worktree_monitor._source_control_cache.pop(("auto-x", "autonomy"), None)

    def test_pr_diff_endpoint_returns_stale_for_orphaned_shas(
        self, test_client, isolated_settings_db, monkeypatch, tmp_path,
    ):
        """When the cached head_sha doesn't exist locally (force-push
        orphaned it), the response carries ``stale: true`` instead
        of crashing."""
        from tools.dashboard import server
        from agents import workspace_manager

        # Real worktree path that exists but has no commits — git
        # cat-file on a fake sha returns rc=1, exercising the stale path.
        worktree_dir = tmp_path / "worktrees" / "auto-y" / "autonomy"
        worktree_dir.mkdir(parents=True)
        # Init a real (empty) git repo so cat-file actually runs.
        import subprocess
        subprocess.run(["git", "init", "-q", str(worktree_dir)], check=True)

        snapshot = {
            "state": "ready",
            "reviews": [{
                "number": 12, "review_id": "12",
                "head_sha": "deadbeefdeadbeef", "base_sha": "facefacefaceface",
            }],
            "review": None,
            "watch": {"mode": "silent"},
        }
        server.worktree_monitor._source_control_cache[("auto-y", "autonomy")] = snapshot
        monkeypatch.setattr(server.worktree_monitor, "get_all", lambda: [])
        # Same race as test_pr_diff_endpoint_uses_binding_base_sha_when_present:
        # the background refresh() rebuilds and reassigns _source_control_cache,
        # dropping the primed ("auto-y", "autonomy") key under load. No-op it.
        async def _no_refresh():
            return None
        monkeypatch.setattr(server.worktree_monitor, "refresh", _no_refresh)

        # Patch the integrated_diff entry-point's directory resolution to
        # land in our scratch worktree.
        def fake_detail(session, repo, *, base_sha=None, head_sha=None):
            return workspace_manager.get_session_worktree_integrated_diff(
                session, repo,
                base_sha=base_sha, head_sha=head_sha,
                worktrees_dir=tmp_path / "worktrees",
            )

        monkeypatch.setattr(server, "get_session_worktree_integrated_diff", fake_detail)

        resp = test_client.get("/api/worktrees/auto-y/autonomy/pr-diff")
        assert resp.status_code == 200
        body = resp.json()
        assert body["stale"] is True
        assert "reason" in body
        server.worktree_monitor._source_control_cache.pop(("auto-y", "autonomy"), None)


class TestRefreshOneOverBindings:
    """``refresh_one`` walks bindings + REST when present."""

    def _seed_binding(self):
        from tools.graph import settings_ops
        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:session/auto-x:99",
            {"base_sha": "fa9bcd"},
            org="autonomy",
        )

    def test_refresh_one_binding_path_writes_cache_and_recomposes(
        self, isolated_settings_db, monkeypatch,
    ):
        from agents.capabilities.github import service as wg
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        self._seed_binding()

        # Stub the REST review fetch + check-runs fetch.
        async def fake_review(*args, **kwargs):
            return wg.WorktreeGithubExecResult(
                operation=wg.OP_REVIEW_READ_BY_ID,
                session_name="auto-x", repo_name="autonomy",
                ok=True,
                stdout=(
                    'HTTP/2.0 200 OK\r\nETag: "etag-A"\r\n\r\n'
                    '{"title":"Bound","body":"B","state":"open",'
                    '"draft":false,"html_url":"https://example/pull/99",'
                    '"head":{"sha":"headSHA"},'
                    '"base":{"sha":"baseSHA","ref":"main"}}'
                ),
            )

        async def fake_checks(*args, **kwargs):
            return [{"id": "actions::build", "label": "build", "status": "pass"}]

        monkeypatch.setattr(wm, "source_control_review_read_by_id_v1", fake_review)
        monkeypatch.setattr(wm, "read_tracking_checks", fake_checks)
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        # Use a fresh monitor so global state doesn't leak across tests.
        monitor = wm.WorktreeMonitor()
        row = _row(session="auto-x", repo="autonomy", live=True)
        # Drive _refresh_one_source_control synchronously via asyncio.run.
        asyncio.run(monitor._refresh_one_source_control(row, [row]))

        # Cache row landed.
        cached = settings_ops.read_set(
            "autonomy.source_control.review_state",
            prefix="owner/repo", org="autonomy",
        ).to_dict()
        assert "owner/repo:99" in cached
        payload = cached["owner/repo:99"].payload
        assert payload["title"] == "Bound"
        assert payload["head_sha"] == "headSHA"
        assert payload["etag"] == '"etag-A"'
        assert payload["checks"][0]["status"] == "pass"

        # Snapshot recomposes from the freshly written cache.
        snapshot = monitor.get_source_control("auto-x", "autonomy")
        assert snapshot is not None
        assert snapshot["reviews"][0]["title"] == "Bound"

    def test_refresh_one_binding_path_rechecks_non_terminal_304(
        self, isolated_settings_db, monkeypatch,
    ):
        from agents.capabilities.github import service as wg
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        self._seed_binding()
        # Pre-seed cache with a non-terminal review + etag.
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:99",
            {
                "title": "Cached", "body": "B", "state": "open",
                "head_sha": "headSHA", "base_sha": "baseSHA",
                "base_branch": "main", "is_draft": False, "provider": "github",
                "etag": '"etag-A"',
                "checks": [{"id": "build", "label": "build", "status": "running"}],
            },
            org="autonomy",
        )
        seen = {"review_calls": 0, "checks_head_sha": None}

        async def fake_review(*args, **kwargs):
            seen["review_calls"] += 1
            return wg.WorktreeGithubExecResult(
                operation=wg.OP_REVIEW_READ_BY_ID,
                session_name="auto-x", repo_name="autonomy",
                ok=False,
                failure=wg.FAILURE_NOT_MODIFIED,
                stdout="HTTP/2.0 304 Not Modified\r\n\r\n",
            )

        async def fake_checks(*args, **kwargs):
            seen["checks_head_sha"] = kwargs.get("head_sha")
            return [{"id": "actions::build", "label": "build", "status": "pass"}]

        monkeypatch.setattr(wm, "source_control_review_read_by_id_v1", fake_review)
        monkeypatch.setattr(wm, "read_tracking_checks", fake_checks)
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        monitor = wm.WorktreeMonitor()
        row = _row(session="auto-x", repo="autonomy", live=True)
        asyncio.run(monitor._refresh_one_source_control(row, [row]))

        cached = settings_ops.read_set(
            "autonomy.source_control.review_state",
            prefix="owner/repo", org="autonomy",
        ).to_dict()
        payload = cached["owner/repo:99"].payload
        assert seen["review_calls"] == 1
        assert seen["checks_head_sha"] == "headSHA"
        assert payload["checks"][0]["status"] == "pass"

        snapshot = monitor.get_source_control("auto-x", "autonomy")
        assert snapshot["reviews"][0]["title"] == "Cached"
        assert snapshot["reviews"][0]["checks"][0]["status"] == "pass"

    def test_refresh_one_binding_path_skips_terminal_cached_review(
        self, isolated_settings_db, monkeypatch,
    ):
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        self._seed_binding()
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:99",
            {
                "title": "Merged", "body": "B", "state": "merged",
                "head_sha": "headSHA", "base_sha": "baseSHA",
                "base_branch": "main", "is_draft": False, "provider": "github",
                "etag": '"etag-A"',
                "checks": [],
            },
            org="autonomy",
        )

        async def boom_review(*args, **kwargs):
            raise AssertionError("terminal cached review should not probe GitHub")

        async def boom_checks(*args, **kwargs):
            raise AssertionError("terminal cached review should not fetch check-runs")

        monkeypatch.setattr(wm, "source_control_review_read_by_id_v1", boom_review)
        monkeypatch.setattr(wm, "read_tracking_checks", boom_checks)
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        monitor = wm.WorktreeMonitor()
        row = _row(session="auto-x", repo="autonomy", live=True)
        asyncio.run(monitor._refresh_one_source_control(row, [row]))

        snapshot = monitor.get_source_control("auto-x", "autonomy")
        assert snapshot["reviews"][0]["title"] == "Merged"
        assert snapshot["reviews"][0]["state"] == "merged"

    def test_refresh_one_binding_path_reanchors_open_pr_after_rebase(
        self, isolated_settings_db, monkeypatch,
    ):
        """Regression for auto-0629-114616 (PR #578): a cached OPEN
        review whose checks currently show nothing running/pending
        must still hit GitHub on every refresh — not just closed/merged
        PRs. Previously ``_is_review_refresh_terminal`` treated
        "no pending checks in the stale cache" as license to skip the
        network call forever, so a rebase/force-push that moved the
        real head never got noticed even across repeated forced
        refreshes."""
        from agents.capabilities.github import service as wg
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        self._seed_binding()
        # Cache pins an OPEN PR whose checks all completed — this is
        # exactly the state a false-terminal verdict leaves behind.
        settings_ops.add_setting(
            "autonomy.source_control.review_state", 1,
            "owner/repo:99",
            {
                "title": "Stale", "body": "B", "state": "open",
                "head_sha": "staleSHA", "base_sha": "baseSHA",
                "base_branch": "main", "is_draft": False, "provider": "github",
                "etag": '"etag-old"',
                "checks": [
                    {"id": "build", "label": "build", "status": "pass"},
                ],
                "checks_stable": True,
            },
            org="autonomy",
        )

        seen = {"review_calls": 0}

        async def fake_review(*args, **kwargs):
            seen["review_calls"] += 1
            # GitHub reports the PR moved to a new head (a rebase
            # landed) with checks still in flight for the new commit.
            return wg.WorktreeGithubExecResult(
                operation=wg.OP_REVIEW_READ_BY_ID,
                session_name="auto-x", repo_name="autonomy",
                ok=True,
                stdout=(
                    'HTTP/2.0 200 OK\r\nETag: "etag-new"\r\n\r\n'
                    '{"title":"Stale","body":"B","state":"open",'
                    '"draft":false,"html_url":"https://example/pull/99",'
                    '"head":{"sha":"freshSHA"},'
                    '"base":{"sha":"baseSHA","ref":"main"}}'
                ),
            )

        async def fake_checks(*args, **kwargs):
            assert kwargs.get("head_sha") == "freshSHA"
            return [{"id": "actions::build", "label": "build", "status": "running"}]

        monkeypatch.setattr(wm, "source_control_review_read_by_id_v1", fake_review)
        monkeypatch.setattr(wm, "read_tracking_checks", fake_checks)
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        monitor = wm.WorktreeMonitor()
        row = _row(session="auto-x", repo="autonomy", live=True)

        # Three consecutive forced refreshes — mirrors the live repro
        # (three forced /refresh calls all returned the same stale head).
        for _ in range(3):
            asyncio.run(monitor._refresh_one_source_control(row, [row]))

        assert seen["review_calls"] == 3

        cached = settings_ops.read_set(
            "autonomy.source_control.review_state",
            prefix="owner/repo", org="autonomy",
        ).to_dict()
        payload = cached["owner/repo:99"].payload
        assert payload["head_sha"] == "freshSHA"
        assert payload["checks"][0]["status"] == "running"

        snapshot = monitor.get_source_control("auto-x", "autonomy")
        assert snapshot["reviews"][0]["head_sha"] == "freshSHA"


# ── Smart-cadence + nag-when-terminal (auto-bugm6) ─────────────────────


class TestNextPollDelay:
    """``next_poll_delay`` schedule for nag-armed rows."""

    def test_first_poll_at_30s(self):
        from tools.dashboard.worktree_monitor import next_poll_delay
        # Anywhere in [0, 30) the function returns 30 — the first poll
        # fires when ``elapsed >= 30``.
        assert next_poll_delay(0) == 30.0
        assert next_poll_delay(15) == 30.0
        assert next_poll_delay(29.9) == 30.0

    def test_60s_tier_through_5min(self):
        from tools.dashboard.worktree_monitor import next_poll_delay
        for elapsed in (30, 60, 90, 150, 240, 299.9):
            assert next_poll_delay(elapsed) == 60.0

    def test_5min_tier_after_5min(self):
        from tools.dashboard.worktree_monitor import next_poll_delay
        for elapsed in (300, 600, 1800, 3600, 7199.9):
            assert next_poll_delay(elapsed) == 300.0

    def test_returns_none_at_or_past_2h(self):
        from tools.dashboard.worktree_monitor import next_poll_delay
        # 2-hour cap. Past it the row must disarm rather than poll forever.
        assert next_poll_delay(7200) is None
        assert next_poll_delay(7201) is None
        assert next_poll_delay(100_000) is None


@pytest.mark.usefixtures("isolated_settings_db")
class TestArmingNagWhenDone:
    """``set_nag_mode("nag_done", ...)`` arms the smart-cadence clock and
    clears any prior fired-state for the row."""

    def test_arming_sets_armed_at(self):
        from tools.dashboard import worktree_monitor as wm

        monitor = wm.WorktreeMonitor()
        before = time.monotonic()
        monitor.set_nag_mode(
            "auto-x", "autonomy", "nag_done",
            duration_seconds=wm.NAG_DONE_TIMEOUT_SECONDS,
        )
        after = time.monotonic()
        armed = monitor._armed_at[("auto-x", "autonomy")]
        assert before <= armed <= after

    def test_arming_clears_previous_fired_state(self):
        from tools.dashboard import worktree_monitor as wm

        monitor = wm.WorktreeMonitor()
        # Pretend a previous arm fired a notification for PR #42.
        monitor._terminal_fired[("auto-x", "autonomy")] = {"42": "old-sha"}
        monitor.set_nag_mode("auto-x", "autonomy", "nag_done")
        # Re-arming gives the row a fresh ledger so a re-terminalized
        # PR (even at the same head_sha) re-fires once.
        assert monitor._terminal_fired[("auto-x", "autonomy")] == {}

    def test_silent_clears_armed_at_and_fired(self):
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        monitor = wm.WorktreeMonitor()
        monitor.set_nag_mode("auto-x", "autonomy", "nag_done")
        monitor._terminal_fired[("auto-x", "autonomy")]["42"] = "sha"
        settings_ops.upsert_by_key(
            "dashboard.worktree.terminal_fire",
            1,
            "auto-x:autonomy:42:sha",
            {"fired_at": time.time()},
            org="autonomy",
        )
        monitor.set_nag_mode("auto-x", "autonomy", "silent")
        assert ("auto-x", "autonomy") not in monitor._armed_at
        assert ("auto-x", "autonomy") not in monitor._terminal_fired
        assert settings_ops.read_set_key(
            "dashboard.worktree.terminal_fire",
            "auto-x:autonomy:42:sha",
            org="autonomy",
        ) is None

    def test_nag_all_does_not_set_armed_at(self):
        from tools.dashboard import worktree_monitor as wm

        monitor = wm.WorktreeMonitor()
        monitor.set_nag_mode("auto-x", "autonomy", "nag_all")
        # nag_all uses the legacy budget gate, not the smart cadence.
        assert ("auto-x", "autonomy") not in monitor._armed_at

    def test_rearming_clears_persisted_terminal_fire_rows(self):
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        settings_ops.upsert_by_key(
            "dashboard.worktree.terminal_fire",
            1,
            "auto-x:autonomy:42:sha",
            {"fired_at": time.time()},
            org="autonomy",
        )

        monitor = wm.WorktreeMonitor()
        monitor.set_nag_mode("auto-x", "autonomy", "nag_done")
        assert settings_ops.read_set_key(
            "dashboard.worktree.terminal_fire",
            "auto-x:autonomy:42:sha",
            org="autonomy",
        ) is None

    def test_restart_restores_armed_at_for_nag_done(self):
        from tools.dashboard import worktree_monitor as wm

        monitor = wm.WorktreeMonitor()
        monitor.set_nag_mode("auto-x", "autonomy", "nag_done")

        fresh = wm.WorktreeMonitor()
        assert fresh.get_nag_mode("auto-x", "autonomy") == "nag_done"
        armed = fresh._armed_at[("auto-x", "autonomy")]
        assert armed <= time.monotonic()


@pytest.mark.usefixtures("isolated_settings_db")
@pytest.mark.usefixtures("isolated_settings_db")
class TestAutomaticReviewTracking:
    """A PR created or pushed through the dashboard starts CI tracking by
    itself: ``track_review`` arms ``nag_done`` and refreshes the row now, so
    the Worktrees card shows the PR and the session gets a CrossTalk when its
    checks finish -- no helper the session has to remember."""

    def _monitor(self, monkeypatch, row):
        from tools.dashboard import worktree_monitor as wm

        monkeypatch.setattr(wm, "_store_org", lambda session: "autonomy")
        monitor = wm.WorktreeMonitor()
        monitor._cache = [row]
        refreshed = []

        async def fake_refresh_one(session, repo):
            refreshed.append((session, repo))
            return list(monitor._cache)

        monitor.refresh_one = fake_refresh_one
        return monitor, refreshed

    def _bind(self, key="auto-x:autonomy:session/auto-x:42"):
        from tools.graph import settings_ops

        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1, key,
            {"base_sha": "fa12cd34"}, org="autonomy",
        )

    def test_a_bound_row_is_armed_and_refreshed_now(self, monkeypatch):
        monitor, refreshed = self._monitor(monkeypatch, _row(session="auto-x", live=True))
        self._bind()

        started = asyncio.run(monitor.track_review("auto-x", "autonomy", reason="pr create"))

        assert started is True
        assert monitor.get_nag_mode("auto-x", "autonomy") == "nag_done"
        assert ("auto-x", "autonomy") in monitor._armed_at
        assert refreshed == [("auto-x", "autonomy")]

    @pytest.mark.parametrize("held, at_least", [(60.0, 7100), (3 * 3600.0, 10700)])
    def test_a_row_that_reports_every_change_keeps_doing_so(self, monkeypatch, held, at_least):
        monitor, _refreshed = self._monitor(monkeypatch, _row(session="auto-x", live=True))
        self._bind()
        monitor.set_nag_mode("auto-x", "autonomy", "nag_all", duration_seconds=held)

        asyncio.run(monitor.track_review("auto-x", "autonomy", reason="push"))

        assert monitor.get_nag_mode("auto-x", "autonomy") == "nag_all"
        assert monitor.get_nag_expiry_remaining("auto-x", "autonomy") >= at_least

    def test_an_unbound_row_is_left_silent(self, monkeypatch):
        """Unbound polling would fall back to branch scanning -- the
        rate-limited path bindings replaced -- so a push without a PR arms
        nothing."""
        monitor, refreshed = self._monitor(monkeypatch, _row(session="auto-x", live=True))

        started = asyncio.run(monitor.track_review("auto-x", "autonomy", reason="push"))

        assert started is False
        assert monitor.get_nag_mode("auto-x", "autonomy") == "silent"
        assert refreshed == []

    def test_a_re_arm_after_a_push_keeps_the_reported_head(self, monkeypatch):
        """GitHub may still show the previous head right after a push; the
        commit that already reported must not report again."""
        monitor, _ = self._monitor(monkeypatch, _row(session="auto-x", live=True))
        self._bind()
        monitor._terminal_fired[("auto-x", "autonomy")] = {"42": "old-sha"}

        asyncio.run(monitor.track_review("auto-x", "autonomy", reason="push"))

        assert monitor._terminal_fired[("auto-x", "autonomy")] == {"42": "old-sha"}

    def test_a_stale_empty_snapshot_is_replaced_by_the_bound_pr(self, monkeypatch):
        """The #957 case: an earlier Refresh cached "no PRs"; the binding
        written at create time must reach the card without another click."""
        from tools.dashboard import worktree_monitor as wm

        monkeypatch.setattr(wm, "_store_org", lambda session: "autonomy")
        monkeypatch.setattr(wm, "derive_repo_slug", lambda clone: "owner/repo")
        monitor = wm.WorktreeMonitor()
        row = _row(session="auto-x", live=True)
        monitor._cache = [row]
        monitor._source_control_cache[("auto-x", "autonomy")] = wm._ready_snapshot(
            [], watch_mode="silent",
        )
        self._bind()

        async def fake_rest(row, all_rows, bindings, *, watch_mode):
            return wm._ready_snapshot([{"review_id": "42", "number": 42}],
                                      watch_mode=watch_mode), False

        monkeypatch.setattr(wm, "_refresh_bindings_via_rest", fake_rest)
        monkeypatch.setattr(
            wm, "scan_all_worktrees", lambda session_filter=None: [row],
        )
        monkeypatch.setattr(wm.WorktreeMonitor, "refresh_rendered_cache",
                            lambda self: asyncio.sleep(0))

        assert asyncio.run(monitor.track_review("auto-x", "autonomy", reason="pr create"))

        snapshot = monitor.get_source_control("auto-x", "autonomy")
        assert [r["number"] for r in snapshot["reviews"]] == [42]
        assert snapshot["watch"]["mode"] == "nag_done"


class TestAutomaticReviewTrackingRoutes:
    """The dashboard routes a PR's creation and pushes pass through start
    tracking; a session may refresh (and arm) only its own rows."""

    def test_a_bound_pr_create_starts_tracking(self, test_client, monkeypatch):
        from tools.dashboard import attention_routes, gh_broker, server

        started = []
        monkeypatch.setattr(server, "_start_review_tracking",
                            lambda s, r, *, reason: started.append((s, r, reason)))
        monkeypatch.setattr(gh_broker, "run",
                            lambda *a, **k: gh_broker.Result(0, review_bound=True))
        monkeypatch.setattr(attention_routes, "approval_runtime",
                            lambda: type("R", (), {"github_write_desk": None})())

        resp = test_client.post("/api/worktrees/auto-x/app/gh",
                                json={"argv": ["pr", "create", "--title", "t"]})

        assert resp.status_code == 200
        assert started == [("auto-x", "app", "pr create")]

    def test_other_gh_commands_start_nothing(self, test_client, monkeypatch):
        from tools.dashboard import attention_routes, gh_broker, server

        started = []
        monkeypatch.setattr(server, "_start_review_tracking",
                            lambda s, r, *, reason: started.append((s, r, reason)))
        monkeypatch.setattr(gh_broker, "run", lambda *a, **k: gh_broker.Result(0))
        monkeypatch.setattr(attention_routes, "approval_runtime",
                            lambda: type("R", (), {"github_write_desk": None})())

        resp = test_client.post("/api/worktrees/auto-x/app/gh",
                                json={"argv": ["pr", "view"]})

        assert resp.status_code == 200 and started == []

    def test_a_push_starts_tracking(self, test_client, monkeypatch):
        from tools.dashboard import push_signed, server

        started = []
        monkeypatch.setattr(server, "_start_review_tracking",
                            lambda s, r, *, reason: started.append((s, r, reason)))
        monkeypatch.setattr(push_signed, "push_signed",
                            lambda s, r, b: {"pushed": True, "branch": b})

        resp = test_client.post("/api/worktrees/auto-x/app/push-signed",
                                json={"branch": "feature"})

        assert resp.status_code == 200
        assert started == [("auto-x", "app", "push")]

    def test_a_refused_push_starts_nothing(self, test_client, monkeypatch):
        from tools.dashboard import push_signed, server

        started = []
        monkeypatch.setattr(server, "_start_review_tracking",
                            lambda s, r, *, reason: started.append((s, r, reason)))

        def refuse(s, r, b):
            raise push_signed.Refused("unsigned")

        monkeypatch.setattr(push_signed, "push_signed", refuse)

        resp = test_client.post("/api/worktrees/auto-x/app/push-signed",
                                json={"branch": "feature"})

        assert resp.status_code == 409 and started == []

    def test_a_session_cannot_refresh_another_sessions_row(self, test_client, monkeypatch):
        from tools.dashboard import server

        monkeypatch.setattr(server, "_other_sessions_request", lambda request, s: True)

        async def never(*_):
            raise AssertionError("another session's row must not be refreshed")

        monkeypatch.setattr(server.worktree_monitor, "refresh_one", never)

        resp = test_client.post("/api/worktrees/auto-x/autonomy/refresh?nag_when_terminal=1")

        assert resp.status_code == 403


class TestSmartCadenceShouldPoll:
    """``_should_poll_in_background`` for nag_done rows respects the
    smart-cadence schedule keyed off ``armed_at``."""

    def _seeded_monitor(self):
        from tools.dashboard import worktree_monitor as wm

        monitor = wm.WorktreeMonitor()
        # Seed a non-degraded snapshot so the cached-is-None gate clears.
        monitor._source_control_cache[("auto-x", "autonomy")] = {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "reviews": [{"running": False, "checks": []}],
            "review": None,
            "watch": {"mode": "nag_done"},
        }
        return monitor

    def _arm_at(self, monitor, *, armed_at_offset, now):
        """Set up the monitor so it looks armed at ``now+armed_at_offset``.

        The mode-expiry must outlive the synthetic ``now`` we'll pass to
        ``_should_poll_in_background``, which itself reads
        ``time.monotonic()`` for the expiry comparison. We pin the
        expiry well into the future relative to the real clock so the
        live expiry never trips the test.
        """
        monitor._armed_at[("auto-x", "autonomy")] = armed_at_offset
        # Use the real monotonic now + a generous slack for expiry,
        # since get_nag_mode reads the live clock.
        monitor._nag_modes[("auto-x", "autonomy")] = (
            "nag_done", time.monotonic() + 100_000,
        )

    def test_does_not_poll_within_first_30s(self):
        monitor = self._seeded_monitor()
        armed = 1000.0
        self._arm_at(monitor, armed_at_offset=armed, now=armed)
        # 10s after arm — too early.
        assert not monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            armed + 10,
        )

    def test_polls_at_or_after_30s_when_no_prior_fetch(self):
        monitor = self._seeded_monitor()
        armed = 1000.0
        self._arm_at(monitor, armed_at_offset=armed, now=armed)
        # No prior fetch -> first eligible poll at t=arm+30s.
        assert monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            armed + 30,
        )

    def test_does_not_repoll_until_60s_after_last_poll_in_minute_tier(self):
        monitor = self._seeded_monitor()
        armed = 1000.0
        self._arm_at(monitor, armed_at_offset=armed, now=armed)
        # Pretend we just polled at t=arm+60s.
        monitor._source_control_fetched_at[("auto-x", "autonomy")] = armed + 60
        # Still in 60s tier — must wait 60s after last fetch before
        # the next poll (regime says delay = 60).
        assert not monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            armed + 100,
        )
        assert monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            armed + 120,
        )

    def test_5min_tier_uses_300s_gap(self):
        monitor = self._seeded_monitor()
        armed = 1000.0
        self._arm_at(monitor, armed_at_offset=armed, now=armed)
        # Past 5min — gap is now 300s.
        monitor._source_control_fetched_at[("auto-x", "autonomy")] = armed + 600
        assert not monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            armed + 800,
        )
        assert monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            armed + 900,
        )

    def test_2h_cap_disarms_via_cadence(self):
        monitor = self._seeded_monitor()
        armed = 1000.0
        self._arm_at(monitor, armed_at_offset=armed, now=armed)
        monitor._source_control_fetched_at[("auto-x", "autonomy")] = armed + 7000
        assert not monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            armed + 7300,
        )

    def test_silent_row_does_not_poll_even_if_armed_at_is_set(self):
        # Defensive: a residual ``_armed_at`` entry must not bypass the
        # silent gate.
        monitor = self._seeded_monitor()
        now = 1000.0
        monitor._armed_at[("auto-x", "autonomy")] = now  # leftover
        # No entry in _nag_modes -> get_nag_mode returns 'silent'.
        assert not monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            now + 60,
        )

    def test_restart_rehydrates_nag_done_cadence_clock(self):
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        settings_ops.upsert_by_key(
            "dashboard.worktree.watch",
            1,
            "auto-x:autonomy",
            {
                "mode": "nag_done",
                "expires_at": time.time() + 600.0,
                "armed_at": time.time() - 31.0,
            },
            org="autonomy",
        )

        monitor = self._seeded_monitor()
        assert monitor.get_nag_mode("auto-x", "autonomy") == "nag_done"
        assert monitor._should_poll_in_background(
            ("auto-x", "autonomy"),
            monitor._source_control_cache[("auto-x", "autonomy")],
            time.monotonic(),
        )


@pytest.mark.usefixtures("isolated_settings_db")
class TestFireTerminalTransitions:
    """``_fire_terminal_transitions`` per-PR CrossTalk delivery."""

    def _arm(self, monitor, key=("auto-x", "autonomy")):
        from tools.dashboard import worktree_monitor as wm
        monitor.set_nag_mode(*key, "nag_done")

    def _terminal_review(self, *, number=42, head="abc", green=True, checks_stable=True):
        if green:
            checks = [
                {"id": "build", "label": "build", "status": "pass"},
                {"id": "test",  "label": "test",  "status": "pass"},
            ]
        else:
            checks = [
                {"id": "build", "label": "build", "status": "fail"},
                {"id": "lint",  "label": "lint",  "status": "fail"},
                {"id": "test",  "label": "test",  "status": "pass"},
                {"id": "deploy","label": "deploy","status": "pass"},
            ]
        return {
            "number": number,
            "review_id": str(number),
            "head_sha": head,
            "checks": checks,
            "checks_stable": checks_stable,
        }

    def _ready(self, reviews):
        return {
            "state": "ready",
            "implementation": "autonomy/github",
            "reason": None,
            "reviews": reviews,
            "review": reviews[0] if reviews else None,
            "watch": {"mode": "nag_done"},
        }

    def test_green_pr_fires_green_message(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        snapshot = self._ready([self._terminal_review(number=42, green=True)])
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        assert len(sent) == 1
        target, msg = sent[0]
        assert target == "auto-x"
        assert "PR #42 — GREEN" in msg
        assert "All 2 checks passed" in msg

    def test_red_pr_lists_failing_check_names(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        snapshot = self._ready([self._terminal_review(number=303, green=False)])
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        assert len(sent) == 1
        msg = sent[0][1]
        assert "PR #303 — RED" in msg
        assert "2 of 4 checks failed" in msg
        assert "build" in msg and "lint" in msg

    def test_does_not_fire_when_running_check_remains(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        review = self._terminal_review()
        review["checks"].append(
            {"id": "deploy", "label": "deploy", "status": "running"},
        )
        asyncio.run(
            monitor._fire_terminal_transitions(
                ("auto-x", "autonomy"), self._ready([review]),
            ),
        )
        assert sent == []

    def test_does_not_fire_when_checks_not_yet_stable(self):
        """A terminal-looking review whose check count hasn't been
        confirmed stable across two consecutive fetches must not fire
        yet — this is the partial-check-set race guard (auto-0629-114616,
        PR #578: an early poll saw 8/9 checks all passing before the
        9th check-run even existed)."""
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        review = self._terminal_review(checks_stable=False)
        asyncio.run(
            monitor._fire_terminal_transitions(
                ("auto-x", "autonomy"), self._ready([review]),
            ),
        )
        assert sent == []

    def test_fires_once_checks_become_stable(self):
        """The same PR: held back while unstable, fires on the next
        pass once the same head_sha reports the same check count."""
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        unstable = self._terminal_review(number=42, head="abc", checks_stable=False)
        asyncio.run(
            monitor._fire_terminal_transitions(
                ("auto-x", "autonomy"), self._ready([unstable]),
            ),
        )
        assert sent == []

        stable = self._terminal_review(number=42, head="abc", checks_stable=True)
        asyncio.run(
            monitor._fire_terminal_transitions(
                ("auto-x", "autonomy"), self._ready([stable]),
            ),
        )
        assert len(sent) == 1

    def test_fires_only_when_mode_is_nag_done(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)

        # nag_all should NOT trigger a terminal fire.
        monitor.set_nag_mode("auto-x", "autonomy", "nag_all")
        asyncio.run(
            monitor._fire_terminal_transitions(
                ("auto-x", "autonomy"),
                self._ready([self._terminal_review()]),
            ),
        )
        assert sent == []

        # Same row in nag_done — fires.
        monitor.set_nag_mode("auto-x", "autonomy", "nag_done")
        asyncio.run(
            monitor._fire_terminal_transitions(
                ("auto-x", "autonomy"),
                self._ready([self._terminal_review()]),
            ),
        )
        assert len(sent) == 1

    def test_does_not_refire_for_same_head_sha(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        snapshot = self._ready([self._terminal_review(number=42, head="abc")])
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        # Second pass at the same head_sha — already fired.
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        assert len(sent) == 1

    def test_restart_does_not_refire_same_head_sha(self):
        from tools.dashboard import worktree_monitor as wm

        first_sent = []
        async def first_notifier(target, msg):
            first_sent.append((target, msg))

        first = wm.WorktreeMonitor()
        first.set_terminal_notifier(first_notifier)
        self._arm(first)
        snapshot = self._ready([self._terminal_review(number=42, head="abc")])
        asyncio.run(
            first._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        assert len(first_sent) == 1

        second_sent = []
        async def second_notifier(target, msg):
            second_sent.append((target, msg))

        fresh = wm.WorktreeMonitor()
        fresh.set_terminal_notifier(second_notifier)
        asyncio.run(
            fresh._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        assert second_sent == []

    def test_refires_after_new_head_sha(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        first = self._ready([self._terminal_review(number=42, head="abc")])
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), first),
        )
        # Push lands -> new head_sha. Should fire again.
        second = self._ready([self._terminal_review(number=42, head="def")])
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), second),
        )
        assert len(sent) == 2

    def test_rearm_allows_same_head_sha_to_fire_again(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append((target, msg))

        first = wm.WorktreeMonitor()
        first.set_terminal_notifier(fake)
        self._arm(first)
        snapshot = self._ready([self._terminal_review(number=42, head="abc")])
        asyncio.run(
            first._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        assert len(sent) == 1

        fresh = wm.WorktreeMonitor()
        fresh.set_terminal_notifier(fake)
        fresh.set_nag_mode("auto-x", "autonomy", "nag_done")
        asyncio.run(
            fresh._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        assert len(sent) == 2

    def test_stacked_prs_each_fire_separate_message(self):
        from tools.dashboard import worktree_monitor as wm

        sent = []
        async def fake(target, msg):
            sent.append(msg)

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(fake)
        self._arm(monitor)

        stacked = self._ready([
            self._terminal_review(number=100, head="aaa", green=True),
            self._terminal_review(number=101, head="bbb", green=False),
        ])
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), stacked),
        )
        assert len(sent) == 2
        joined = "\n".join(sent)
        assert "PR #100 — GREEN" in joined
        assert "PR #101 — RED" in joined

    def test_no_notifier_does_nothing(self):
        # Defensive: the monitor must not crash when no notifier is wired.
        from tools.dashboard import worktree_monitor as wm

        monitor = wm.WorktreeMonitor()
        self._arm(monitor)
        # Should not raise.
        asyncio.run(
            monitor._fire_terminal_transitions(
                ("auto-x", "autonomy"),
                self._ready([self._terminal_review()]),
            ),
        )

    def test_notifier_failure_does_not_record_fire(self):
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        async def boom(target, msg):
            raise RuntimeError("tmux dead")

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(boom)
        self._arm(monitor)

        snapshot = self._ready([self._terminal_review(number=42, head="abc")])
        # Must not raise — best-effort delivery.
        asyncio.run(
            monitor._fire_terminal_transitions(("auto-x", "autonomy"), snapshot),
        )
        # Failure means we did NOT record the fire — the next call (with
        # a working notifier) re-attempts at the same head_sha.
        fired = monitor._terminal_fired.get(("auto-x", "autonomy"), {})
        assert fired.get("42") != "abc"
        assert settings_ops.read_set_key(
            "dashboard.worktree.terminal_fire",
            "auto-x:autonomy:42:abc",
            org="autonomy",
        ) is None


class TestFormatTerminalMessage:
    """``_format_terminal_message`` wording matches the bead spec."""

    def test_singular_check_grammar(self):
        from tools.dashboard.worktree_monitor import _format_terminal_message
        msg = _format_terminal_message({
            "number": 7, "review_id": "7", "head_sha": "x",
            "checks": [{"id": "build", "label": "build", "status": "pass"}],
        })
        assert "All 1 check passed" in msg

    def test_red_uses_label_when_present_else_id(self):
        from tools.dashboard.worktree_monitor import _format_terminal_message
        msg = _format_terminal_message({
            "number": 7, "review_id": "7", "head_sha": "x",
            "checks": [
                {"id": "fallback-id", "label": "", "status": "fail"},
                {"id": "ci", "label": "CI / build", "status": "pass"},
            ],
        })
        # Empty label falls back to id.
        assert "fallback-id" in msg


class TestNagWhenTerminalEndpoint:
    """``POST /api/worktrees/{session}/{repo}/refresh?nag_when_terminal=1``
    arms ``nag_done`` with the 2-hour cap before doing the refresh."""

    def test_query_param_arms_nag_done_with_2h_cap(self, test_client, monkeypatch):
        from tools.dashboard import server

        captured = {}

        def fake_set(session, repo, mode, *, duration_seconds=None):
            captured["args"] = (session, repo, mode)
            captured["duration_seconds"] = duration_seconds
            return mode

        async def fake_refresh_one(session, repo):
            return [_row(session=session, repo=repo, live=True)]

        monkeypatch.setattr(server.worktree_monitor, "set_nag_mode", fake_set)
        monkeypatch.setattr(server.worktree_monitor, "refresh_one", fake_refresh_one)

        resp = test_client.post(
            "/api/worktrees/auto-x/autonomy/refresh?nag_when_terminal=1",
        )
        assert resp.status_code == 200
        assert captured["args"] == ("auto-x", "autonomy", "nag_done")
        # Spec: 2-hour cap (NAG_DONE_TIMEOUT_SECONDS).
        assert captured["duration_seconds"] == 7200.0

    def test_default_refresh_does_not_arm(self, test_client, monkeypatch):
        from tools.dashboard import server

        called = {"set": False}

        def fake_set(*_args, **_kwargs):
            called["set"] = True
            return "silent"

        async def fake_refresh_one(session, repo):
            return [_row(session=session, repo=repo, live=True)]

        monkeypatch.setattr(server.worktree_monitor, "set_nag_mode", fake_set)
        monkeypatch.setattr(server.worktree_monitor, "refresh_one", fake_refresh_one)

        resp = test_client.post("/api/worktrees/auto-x/autonomy/refresh")
        assert resp.status_code == 200
        assert called["set"] is False

    def test_truthy_aliases_recognized(self, test_client, monkeypatch):
        from tools.dashboard import server

        captured = []

        def fake_set(session, repo, mode, *, duration_seconds=None):
            captured.append(mode)
            return mode

        async def fake_refresh_one(session, repo):
            return [_row(session=session, repo=repo, live=True)]

        monkeypatch.setattr(server.worktree_monitor, "set_nag_mode", fake_set)
        monkeypatch.setattr(server.worktree_monitor, "refresh_one", fake_refresh_one)

        for raw in ("1", "true", "TRUE", "yes", "on"):
            resp = test_client.post(
                f"/api/worktrees/auto-x/autonomy/refresh?nag_when_terminal={raw}",
            )
            assert resp.status_code == 200
        assert captured == ["nag_done"] * 5


class TestRefreshOneFiresOnArm:
    """The refresh-with-arm flow: when the row is armed before the
    cache write inside ``refresh_one``, the post-write transition
    helper fires once a terminal PR's checks are confirmed stable
    across two consecutive fetches — never on the very first sighting
    (auto-0629-114616: firing on first sighting is exactly how a
    partially-registered check-run set produces a false GREEN)."""

    def test_armed_row_does_not_fire_on_first_sighting(
        self, isolated_settings_db, monkeypatch,
    ):
        from agents.capabilities.github import service as wg
        from tools.dashboard import worktree_monitor as wm
        from tools.graph import settings_ops

        # Bind a single PR.
        settings_ops.add_setting(
            "autonomy.worktree.review_binding", 1,
            "auto-x:autonomy:session/auto-x:303",
            {"base_sha": "fa9bcd"},
            org="autonomy",
        )

        async def fake_review(*args, **kwargs):
            return wg.WorktreeGithubExecResult(
                operation=wg.OP_REVIEW_READ_BY_ID,
                session_name="auto-x", repo_name="autonomy",
                ok=True,
                stdout=(
                    'HTTP/2.0 200 OK\r\nETag: "etag-X"\r\n\r\n'
                    '{"title":"Done","body":"","state":"open",'
                    '"draft":false,"html_url":"https://example/pull/303",'
                    '"head":{"sha":"headXYZ"},'
                    '"base":{"sha":"baseSHA","ref":"main"}}'
                ),
            )

        async def fake_checks(*args, **kwargs):
            return [{"id": "actions::build", "label": "build", "status": "pass"},
                    {"id": "actions::test", "label": "test", "status": "pass"}]

        monkeypatch.setattr(wm, "source_control_review_read_by_id_v1", fake_review)
        monkeypatch.setattr(wm, "read_tracking_checks", fake_checks)
        monkeypatch.setattr(wm, "derive_repo_slug", lambda _p: "owner/repo")

        sent = []
        async def notifier(target, message):
            sent.append((target, message))

        monitor = wm.WorktreeMonitor()
        monitor.set_terminal_notifier(notifier)
        # Arm BEFORE the cache write — mirrors the API endpoint flow.
        monitor.set_nag_mode("auto-x", "autonomy", "nag_done")

        row = _row(session="auto-x", repo="autonomy", live=True)
        asyncio.run(monitor._refresh_one_source_control(row, [row]))

        # First-ever fetch: no prior cache to compare against, so
        # checks_stable is False even though nothing is running —
        # must not fire yet.
        assert sent == []

        # Second fetch reports the identical head_sha + check count —
        # now confirmed stable, fires exactly once.
        asyncio.run(monitor._refresh_one_source_control(row, [row]))
        assert len(sent) == 1
        assert sent[0][0] == "auto-x"
        assert "PR #303 — GREEN" in sent[0][1]


class TestDeclarePrAmendedHelper:
    """The helper script under ``agents/capabilities/github/bin/`` exists
    and is documented in the SKILL.md, per the bead's acceptance line."""

    def test_helper_script_exists_and_is_executable(self):
        helper = (
            Path(__file__).resolve().parents[3]
            / "agents" / "capabilities" / "github"
            / "bin" / "declare-pr-amended.sh"
        )
        assert helper.exists(), f"missing: {helper}"
        # Must be executable so dispatcher containers can invoke directly.
        import os
        assert os.access(helper, os.X_OK), f"not executable: {helper}"
        text = helper.read_text()
        # Sanity: hits the refresh endpoint with the arming query param.
        assert "nag_when_terminal=1" in text
        assert "/api/worktrees/" in text

    def test_skill_md_documents_the_helper(self):
        skill = (
            Path(__file__).resolve().parents[3]
            / "agents" / "capabilities" / "github" / "SKILL.md"
        )
        text = skill.read_text()
        assert "declare-pr-amended.sh" in text
        # Wording cue from the bead's acceptance: "I just amended a commit"
        # workflow. Match loosely so future copy-edits don't break.
        assert "amended" in text.lower()


class TestDeclareReviewBindingHelper:
    """The review-binding helper should support a one-call current-PR flow."""

    def test_helper_script_infers_current_pr_and_base_sha_from_gh(self, tmp_path):
        import os
        import subprocess

        helper = (
            Path(__file__).resolve().parents[3]
            / "agents" / "capabilities" / "github"
            / "bin" / "declare-review-binding.sh"
        )

        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
        (repo / "README.md").write_text("base\n")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(
            ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "base"],
            check=True,
        )
        base_sha = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "feature"], check=True)

        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        gh_log = tmp_path / "gh.log"
        graph_log = tmp_path / "graph.log"

        (fake_bin / "gh").write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "printf '%s\\n' \"$@\" > \"$FAKE_GH_LOG\"\n"
            "printf '%s\\n' \"$FAKE_GH_JSON\"\n"
        )
        (fake_bin / "graph").write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "printf '%s\\n' \"$@\" > \"$FAKE_GRAPH_LOG\"\n"
        )
        (fake_bin / "jq").write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "raw = sys.stdin.read()\n"
            "if args == ['-r', '.number // empty']:\n"
            "    print(json.loads(raw).get('number', '') or '')\n"
            "elif args == ['-r', '.baseRefOid // empty']:\n"
            "    print(json.loads(raw).get('baseRefOid', '') or '')\n"
            "elif len(args) >= 5 and args[0] == '-cn' and args[1] == '--arg' and args[2] == 'base_sha':\n"
            "    print(json.dumps({'base_sha': args[3]}))\n"
            "else:\n"
            "    raise SystemExit(f'unsupported fake jq args: {args}')\n"
        )
        os.chmod(fake_bin / "gh", 0o755)
        os.chmod(fake_bin / "graph", 0o755)
        os.chmod(fake_bin / "jq", 0o755)

        env = os.environ.copy()
        for name in ("AUTONOMY_DASHBOARD", "GRAPH_API", "DASHBOARD_URL"):
            env.pop(name, None)  # no dashboard: the binding alone, no tracking call
        env.update({
            "SESSION_NAME": "auto-test",
            "REPO_NAME": "autonomy",
            "PATH": f"{fake_bin}:{env['PATH']}",
            "FAKE_GH_LOG": str(gh_log),
            "FAKE_GH_JSON": json.dumps({"number": 303, "baseRefOid": base_sha}),
            "FAKE_GRAPH_LOG": str(graph_log),
        })

        result = subprocess.run(
            [str(helper)],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )

        assert "declared binding: auto-test:autonomy:feature:303" in result.stdout
        assert f"base_sha={base_sha}" in result.stdout
        assert gh_log.read_text().splitlines() == [
            "pr", "view", "--json", "number,baseRefOid",
        ]

        graph_args = graph_log.read_text().splitlines()
        assert graph_args[:3] == ["set", "add", "autonomy.worktree.review_binding#1"]
        key_index = graph_args.index("--key") + 1
        inline_index = graph_args.index("--inline") + 1
        assert graph_args[key_index] == "auto-test:autonomy:feature:303"
        assert json.loads(graph_args[inline_index]) == {"base_sha": base_sha}
        # The session's own org, from its bearer -- never a hard-coded one (auto-l3j2q).
        assert "--org" not in graph_args

    @staticmethod
    def _fake_curl(tmp_path):
        import os

        fake_bin = tmp_path / "curlbin"
        fake_bin.mkdir()
        (fake_bin / "curl").write_text(
            "#!/usr/bin/env bash\n"
            "printf '%s\\n' \"$@\" > \"$FAKE_CURL_LOG\"\n"
        )
        os.chmod(fake_bin / "curl", 0o755)
        return fake_bin

    def test_amended_helper_reaches_the_dashboard_as_the_session(self, tmp_path):
        """Container sessions reach the dashboard at $GRAPH_API with their own
        bearer; localhost and an unauthenticated call fail there. A resumed
        session has only AUTONOMY_SESSION, and the repo comes from origin."""
        import os
        import subprocess

        helper = (
            Path(__file__).resolve().parents[3]
            / "agents" / "capabilities" / "github" / "bin" / "declare-pr-amended.sh"
        )
        repo = tmp_path / "widgets-ng"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                        "autonomy-dashboard::git@github.com:acme/widgets-ng.git"], check=True)
        fake_bin = self._fake_curl(tmp_path)
        curl_log = tmp_path / "curl.log"
        env = {k: v for k, v in os.environ.items()
               if k not in ("SESSION_NAME", "REPO_NAME", "AUTONOMY_DASHBOARD", "DASHBOARD_URL")}
        env.update({
            "PATH": f"{fake_bin}:{env['PATH']}",
            "AUTONOMY_SESSION": "auto-0903-135224",
            "GRAPH_API": "https://dashboard:8080",
            "CROSSTALK_TOKEN": "tok-123",
            "FAKE_CURL_LOG": str(curl_log),
        })

        subprocess.run([str(helper)], cwd=repo, env=env, check=True)

        args = curl_log.read_text().splitlines()
        assert "Authorization: Bearer tok-123" in args
        assert args[-1] == ("https://dashboard:8080/api/worktrees/auto-0903-135224/"
                            "widgets-ng/refresh?nag_when_terminal=1")

    def test_binding_helper_starts_ci_tracking(self, tmp_path):
        import os
        import subprocess

        bin_dir = (
            Path(__file__).resolve().parents[3]
            / "agents" / "capabilities" / "github" / "bin"
        )
        repo = tmp_path / "app"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "feature"], cwd=repo, check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                        "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty",
                        "-m", "base"], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                        "git@github.com:acme/app.git"], check=True)
        fake_bin = self._fake_curl(tmp_path)
        (fake_bin / "graph").write_text("#!/usr/bin/env bash\nexit 0\n")
        os.chmod(fake_bin / "graph", 0o755)
        curl_log = tmp_path / "curl.log"
        env = {k: v for k, v in os.environ.items()
               if k not in ("SESSION_NAME", "REPO_NAME", "BRANCH", "AUTONOMY_DASHBOARD",
                            "DASHBOARD_URL")}
        env.update({
            "PATH": f"{fake_bin}:{env['PATH']}",
            "AUTONOMY_SESSION": "auto-x",
            "GRAPH_API": "https://dashboard:8080",
            "CROSSTALK_TOKEN": "tok",
            "FAKE_CURL_LOG": str(curl_log),
        })

        result = subprocess.run(
            [str(bin_dir / "declare-review-binding.sh"), "--base-sha", "a" * 40, "7"],
            cwd=repo, env=env, capture_output=True, text=True, check=True,
        )

        assert "declared binding: auto-x:app:feature:7" in result.stdout
        assert "tracking CI" in result.stdout
        assert curl_log.read_text().splitlines()[-1] == (
            "https://dashboard:8080/api/worktrees/auto-x/app/refresh?nag_when_terminal=1")

    def test_skill_md_documents_zero_arg_binding_helper(self):
        skill = (
            Path(__file__).resolve().parents[3]
            / "agents" / "capabilities" / "github" / "SKILL.md"
        )
        text = skill.read_text()
        assert "declare-review-binding.sh" in text
        assert "gh pr view" in text
        assert "derive" in text.lower()
        assert "baseRefOid" in text


# ── commit provenance (Autonomy-Provenance trailer) ────────────────

class TestCommitProvenance:
    def test_parse_full_stamp(self):
        from tools.dashboard import server

        body = (
            "Explain the change.\n\n"
            "Autonomy-Provenance: autonomy://PERSONAKEY/auto-0905-213828/42\n"
        )
        parsed = server._parse_commit_provenance(body)
        assert parsed == {
            "persona": "PERSONAKEY",
            "session": "auto-0905-213828",
            "turn": 42,
            "locator": "autonomy://PERSONAKEY/auto-0905-213828/42",
            "session_href": "/session/auto-0905-213828",
        }

    def test_parse_degraded_offline_stamp(self):
        from tools.dashboard import server

        parsed = server._parse_commit_provenance(
            "body\n\nAutonomy-Provenance: autonomy://-/auto-x/-\n")
        assert parsed["persona"] is None
        assert parsed["session"] == "auto-x"
        assert parsed["turn"] is None
        assert parsed["locator"] == "autonomy://-/auto-x/-"

    def test_parse_absent_or_malformed(self):
        from tools.dashboard import server

        assert server._parse_commit_provenance(None) is None
        assert server._parse_commit_provenance("") is None
        assert server._parse_commit_provenance("plain body") is None
        assert server._parse_commit_provenance(
            "Autonomy-Provenance: https://not-a-locator") is None
        assert server._parse_commit_provenance(
            "prefix Autonomy-Provenance: autonomy://p/s/1") is None

    def test_worktree_commit_json_emits_provenance(self):
        from tools.dashboard import server

        commit = _commit()
        stamped = replace(
            commit,
            body="Body.\n\nAutonomy-Provenance: autonomy://PK/auto-y/7",
        )
        assert "provenance" not in server._worktree_commit_json(commit)
        data = server._worktree_commit_json(stamped)
        assert data["provenance"]["session"] == "auto-y"
        assert data["provenance"]["turn"] == 7
        assert data["provenance"]["session_href"] == "/session/auto-y"

    def test_session_current_turn_matches_graph_extractor(self, tmp_path):
        from tools.dashboard import server

        jsonl = tmp_path / "session.jsonl"
        lines = [
            {"type": "user", "uuid": "u1", "timestamp": "2026-09-06T00:00:00Z",
             "message": {"role": "user", "content": "please fix the login bug"}},
            {"type": "assistant", "uuid": "a1", "parentUuid": "u1",
             "timestamp": "2026-09-06T00:00:01Z",
             "message": {"role": "assistant",
                         "content": [{"type": "text",
                                      "text": "Looking at the login flow now."}]}},
            {"type": "user", "uuid": "u2", "timestamp": "2026-09-06T00:00:02Z",
             "message": {"role": "user", "content": "thanks, also update the docs"}},
        ]
        jsonl.write_text("\n".join(json.dumps(line) for line in lines) + "\n")

        from tools.graph.ingest import parse_claude_code_session
        _meta, turns = parse_claude_code_session(jsonl)
        expected = turns[-1]["turn_number"] if turns else None
        assert expected is not None

        assert server._session_current_turn(str(jsonl)) == expected

    def test_session_current_turn_missing_or_empty(self, tmp_path):
        from tools.dashboard import server

        assert server._session_current_turn(None) is None
        assert server._session_current_turn(str(tmp_path / "nope.jsonl")) is None

    def test_provenance_stamp_endpoint(self, monkeypatch):
        from tools.dashboard import server

        monkeypatch.setattr(
            server, "authenticate_session_request",
            lambda request: (("auto-sess-1", "autonomy"), None))
        monkeypatch.setattr(
            server.dashboard_db, "get_session",
            lambda name: {"jsonl_path": "/tmp/whatever.jsonl"})
        monkeypatch.setattr(server, "_session_current_turn", lambda path: 42)
        monkeypatch.setattr(
            server, "_org_operator_persona", lambda org: "PERSONAKEY")

        class _Req:
            query_params = {}

        resp = asyncio.run(server.api_session_provenance_stamp(_Req()))
        data = json.loads(resp.body)
        assert data["locator"] == "autonomy://PERSONAKEY/auto-sess-1/42"
        assert data["trailer"] == (
            "Autonomy-Provenance: autonomy://PERSONAKEY/auto-sess-1/42")
        assert data["session"] == "auto-sess-1"
        assert data["turn"] == 42

        class _ReqLocator:
            query_params = {"format": "locator"}

        resp = asyncio.run(server.api_session_provenance_stamp(_ReqLocator()))
        assert resp.body.decode() == "autonomy://PERSONAKEY/auto-sess-1/42"

    def test_provenance_stamp_endpoint_degrades(self, monkeypatch):
        """No session row, no persona, unparseable transcript → still a
        well-formed locator with the operator fallback and '-' turn."""
        from tools.dashboard import server

        monkeypatch.setattr(
            server, "authenticate_session_request",
            lambda request: (("auto-sess-2", None), None))
        monkeypatch.setattr(
            server.dashboard_db, "get_session", lambda name: None)

        class _Req:
            query_params = {"format": "locator"}

        resp = asyncio.run(server.api_session_provenance_stamp(_Req()))
        assert resp.body.decode() == "autonomy://operator/auto-sess-2/-"

    def test_templates_render_provenance_chip(self):
        page = _rendered_template("pages", "worktrees.html")
        overlay = _rendered_template("partials", "worktree-review-overlays.html")
        for html in (page, overlay):
            assert "selectedCommit.commit.provenance" in html
            assert "provenance.session_href" in html


def test_only_the_two_signing_bars_add_the_safe_area_insets():
    """The review layer's scroller already pads by the safe-area insets
    (base.html #worktree-review-layer). Only the two screen-fixed signing bars
    may add them; content or the pinned title adding them again doubled the
    inset on iPhone (postmortem 2026-10-08). Headless browsers have no real
    env() insets, so this is checked on the template."""
    panels = (TEMPLATE_DIR / "partials" / "worktree-review-panels.html").read_text()
    uses = [line.strip() for line in panels.splitlines()
            if "safe-area-inset" in line and not line.strip().startswith(("{#", "#}"))
            and "env(" in line]
    assert len(uses) == 2, uses
    assert any("safe-area-inset-top" in u for u in uses)
    assert any("safe-area-inset-bottom" in u for u in uses)


def test_a_vm_sessions_rows_join_the_sweep_and_survive_a_one_session_refresh(monkeypatch):
    """auto-smc8m: the Worktrees list includes microVM sessions, whose clones
    are read through their hosts (microvm_worktrees.host_rows), beside the local
    scan; a one-session refresh reads that session's again instead of
    dropping it, and only local rows get a source-control fetch."""
    from tools.dashboard import microvm_worktrees
    from tools.dashboard import worktree_monitor as wm_module

    local, vm = _row(session="auto-local", live=True), _row(session="auto-vm", live=True)
    asked, fetched = [], []

    async def vm_rows(session_filter=None):
        asked.append(session_filter)
        return [("h", "o", [vm] if session_filter is None or session_filter("auto-vm") else [])]

    async def fake_fetch(row, all_rows, *, watch_mode="silent"):
        fetched.append(row.session_name)
        return {"state": "ready", "implementation": "autonomy/github", "reason": None,
                "review": None, "watch": {"mode": watch_mode}}

    monkeypatch.setattr(microvm_worktrees, "host_rows", vm_rows)
    monkeypatch.setattr(wm_module, "_fetch_source_control", fake_fetch)
    monkeypatch.setattr(wm_module, "scan_all_worktrees",
                        lambda session_filter=None, **kw: [local] if session_filter is None
                        or session_filter("auto-local") else [])
    monitor = wm_module.WorktreeMonitor()
    asyncio.run(monitor.refresh(force_capabilities=True))
    assert {r.session_name for r in monitor.get_all()} == {"auto-local", "auto-vm"}
    assert fetched == ["auto-local"]
    asyncio.run(monitor.refresh_one("auto-vm", "autonomy"))
    assert {r.session_name for r in monitor.get_all()} == {"auto-local", "auto-vm"}
    asyncio.run(monitor.refresh_local_one("auto-vm", "autonomy"))
    assert {r.session_name for r in monitor.get_all()} == {"auto-local", "auto-vm"}



def test_a_vm_host_that_does_not_answer_leaves_every_other_row_publishing(monkeypatch):
    """Validator on auto-smc8m: one VM host failing leaves out its own rows
    this sweep; the container rows and another host's VM rows publish, so
    containers behave as before VM rows existed."""
    from tools.dashboard import microvm_worktrees
    from tools.dashboard import worktree_monitor as wm_module

    local, vm = _row(session="auto-local"), _row(session="auto-vm-ok")

    async def host_rows(session_filter=None):
        return [("f3" * 32, "o", microvm_worktrees.VmWorktreeError("down", 502)),
                ("f4" * 32, "o", [vm])]

    monkeypatch.setattr(microvm_worktrees, "host_rows", host_rows)
    monkeypatch.setattr(wm_module, "scan_all_worktrees", lambda **kw: [local])
    monitor = wm_module.WorktreeMonitor()
    asyncio.run(monitor.refresh())
    assert {r.session_name for r in monitor.get_all()} == {"auto-local", "auto-vm-ok"}
