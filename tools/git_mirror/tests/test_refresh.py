"""The git-mirror refresh (auto-7hn16; graph://5c028ad6-074 §6.5-6.6):
against local repositories, the job's fetch is fetch-only into a bare
mirror created with transfer.unpackLimit=1 and gc.auto=0, each refresh keeps
its pack (nothing repacks), and the bytes and seconds reach the run row. The
dashboard's routes are a stand-in."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.git_mirror import refresh


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


URL = "git@github.com:anchore/widgets.git"


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """A managed clone (main, two commits) and a job checkout: a worktree
    sharing it, as a session's is."""
    clone = tmp_path / "repos" / "enterprise"
    clone.mkdir(parents=True)
    _git(clone, "init", "-q", "-b", "main")
    for i in range(2):
        (clone / "f.txt").write_text(f"v{i}\n")
        _git(clone, "add", "f.txt")
        _git(clone, "commit", "-q", "-m", f"c{i}")
    checkout = tmp_path / "worktrees" / "job-ws-git-mirror-20261126T041700Z" / "enterprise"
    _git(clone, "worktree", "add", "-q", "-b", "session/job", str(checkout))
    work = tmp_path / "work"
    work.mkdir()
    # The managed clone of URL (workspace_manager.managed_clone_path's path
    # in the job's container) is this clone.
    monkeypatch.setattr(refresh, "managed_clone", lambda url: clone if url == URL else None)
    return SimpleNamespace(clone=clone, checkout=checkout, work=work)


class FakeDashboard:
    def __init__(self, work, state="committed", lease_state="held"):
        self.work, self.state, self.calls, self.notes = work, state, [], []
        self.lease_state, self.releases = lease_state, []


    def fetch_origin(self, repo):
        self.calls.append(("fetch-origin", repo))
        return {"fetched": True}

    def acquire(self, folder):
        self.calls.append(("acquire", folder))
        return {"state": self.lease_state, "working_path": str(self.work)}

    def commit(self, folder):
        self.calls.append(("commit", folder))
        size = sum(p.stat().st_size for p in self.work.rglob("*") if p.is_file())
        if self.state == "no_changes":
            return {"ok": True, "state": "no_changes"}
        return {"state": self.state, "commit_bytes": size, "generation": 3}

    def note(self, text):
        self.notes.append(text)


def _mirror(repos):
    return repos.work / "enterprise.git"


def _packs(mirror):
    return sorted((mirror / "objects" / "pack").glob("*.pack"))


def _loose(mirror):
    return [p for p in (mirror / "objects").iterdir() if len(p.name) == 2]


def test_the_first_refresh_creates_the_bare_mirror_and_fetches_the_base(repos):
    dash = FakeDashboard(repos.work)
    note = refresh.refresh("enterprise-git", "enterprise", URL, dash)
    mirror = _mirror(repos)
    assert _git(mirror, "rev-parse", "--is-bare-repository") == "true"
    assert _git(mirror, "config", "transfer.unpackLimit") == "1"
    assert _git(mirror, "config", "gc.auto") == "0"
    assert _git(mirror, "rev-parse", "refs/heads/main") == _git(repos.clone, "rev-parse", "main")
    assert _git(mirror, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert len(_packs(mirror)) == 1 and _loose(mirror) == []      # kept as one pack
    # The dashboard refreshes the managed clone first, then the lease, then the commit.
    assert dash.calls == [("fetch-origin", "enterprise"), ("acquire", "enterprise-git"),
                          ("commit", "enterprise-git")]
    assert dash.notes == [note]
    assert note.startswith("git-mirror enterprise (main) -> enterprise-git: fetch ")
    assert " bytes in " in note and "committed generation 3" in note


def test_a_later_refresh_only_fetches_and_keeps_every_pack(repos):
    dash = FakeDashboard(repos.work)
    refresh.refresh("enterprise-git", "enterprise", URL, dash)
    (repos.clone / "f.txt").write_text("v2\n")
    _git(repos.clone, "commit", "-q", "-am", "c2")
    refresh.refresh("enterprise-git", "enterprise", URL, dash)
    mirror = _mirror(repos)
    assert _git(mirror, "rev-parse", "refs/heads/main") == _git(repos.clone, "rev-parse", "main")
    # A new pack beside the first: nothing repacked or collected them.
    assert len(_packs(mirror)) == 2 and _loose(mirror) == []
    assert _git(mirror, "rev-list", "--count", "main") == "3"


def test_only_the_base_branch_is_mirrored(repos):
    _git(repos.clone, "branch", "feature")
    refresh.refresh("enterprise-git", "enterprise", URL, FakeDashboard(repos.work))
    refs = _git(_mirror(repos), "for-each-ref", "--format=%(refname)").splitlines()
    assert refs == ["refs/heads/main"]


def test_the_base_is_the_worktree_codes_integration_base(repos):
    """workspace_manager's _repo_integration_base_ref and
    _repo_default_branch choose it, as for a worktree."""
    assert refresh.base_ref(repos.clone) == ("refs/heads/main", "main")
    _git(repos.clone, "update-ref", "refs/remotes/origin/main", "main")
    (repos.clone / "f.txt").write_text("ahead on origin\n")
    _git(repos.clone, "commit", "-q", "-am", "origin moved")
    _git(repos.clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repos.clone, "reset", "-q", "--hard", "HEAD~1")
    assert refresh.base_ref(repos.clone) == ("refs/remotes/origin/main", "main")


def test_the_managed_clone_is_workspace_managers(monkeypatch):
    from agents import workspace_manager

    monkeypatch.undo()
    assert refresh.managed_clone(URL) == workspace_manager.managed_clone_path(URL)


def _member(key, **payload):
    return SimpleNamespace(key=key, payload=payload)


def test_the_workspaces_git_mirror_mounts_and_checkouts_are_found():
    members = [
        _member("ws:enterprise", shared_folder="enterprise-git", git_mirror={"repo": "enterprise"}),
        _member("ws:plain", shared_folder="plain-folder"),
        _member("other:enterprise", shared_folder="x-git", git_mirror={"repo": "enterprise"}),
        _member("ws:license", container_path="/opt/l"),
    ]
    assert refresh.mirror_mounts("ws", read_set=lambda: members) == [("enterprise-git", "enterprise")]
    workspace = SimpleNamespace(repos=[SimpleNamespace(url=URL),
                                       SimpleNamespace(url="https://github.com/anchore/sbom-tool.git")])
    assert refresh.workspace_repos("ws", get_workspace=lambda ws: workspace) == {
        "enterprise": URL, "sbom-tool": "https://github.com/anchore/sbom-tool.git"}


def test_the_script_documents_its_cron_line():
    assert "graph job run <workspace>:git-mirror --org <org>" in refresh.__doc__
    assert "17 4 * * *" in refresh.__doc__
