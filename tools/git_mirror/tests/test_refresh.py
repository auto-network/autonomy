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


@pytest.fixture
def repos(tmp_path):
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
    return SimpleNamespace(clone=clone, checkout=checkout, work=work)


class FakeDashboard:
    def __init__(self, work, state="committed", lease_state="held"):
        self.work, self.state, self.calls, self.notes = work, state, [], []
        self.lease_state, self.releases = lease_state, []

    def release(self, folder, discard):
        self.releases.append((folder, discard))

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
    note = refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), dash)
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
    refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), dash)
    (repos.clone / "f.txt").write_text("v2\n")
    _git(repos.clone, "commit", "-q", "-am", "c2")
    refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), dash)
    mirror = _mirror(repos)
    assert _git(mirror, "rev-parse", "refs/heads/main") == _git(repos.clone, "rev-parse", "main")
    # A new pack beside the first: nothing repacked or collected them.
    assert len(_packs(mirror)) == 2 and _loose(mirror) == []
    assert _git(mirror, "rev-list", "--count", "main") == "3"


def test_only_the_base_branch_is_mirrored(repos):
    _git(repos.clone, "branch", "feature")
    refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), FakeDashboard(repos.work))
    refs = _git(_mirror(repos), "for-each-ref", "--format=%(refname)").splitlines()
    assert refs == ["refs/heads/main"]


def test_the_base_is_origins_head_when_the_clone_has_one(repos):
    _git(repos.clone, "branch", "-m", "main", "trunk")
    _git(repos.clone, "update-ref", "refs/remotes/origin/trunk", "trunk")
    _git(repos.clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert refresh.base_branch(refresh.managed_clone(str(repos.checkout))) == "trunk"


def test_the_managed_clone_is_the_one_the_checkout_shares(repos):
    assert refresh.managed_clone(str(repos.checkout)) == repos.clone.resolve()


def test_a_commit_that_does_not_land_fails_the_refresh(repos):
    with pytest.raises(RuntimeError, match="commit dropped"):
        refresh.refresh("enterprise-git", "enterprise", str(repos.checkout),
                        FakeDashboard(repos.work, state="dropped"))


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
    workspace = _member("ws", repos=[{"repo": "anchore/widgets", "mount": "/workspace/widgets"},
                                     {"repo": "anchore/sbom-tool.git", "mount": "/workspace/sbom-tool"}])
    assert refresh.workspace_checkouts("ws", read_member=lambda: workspace) == {
        "enterprise": "/workspace/widgets", "sbom-tool": "/workspace/sbom-tool"}


def test_main_records_a_mirror_it_cannot_refresh_and_fails(monkeypatch, capsys):
    notes = []
    monkeypatch.setattr(refresh, "mirror_mounts", lambda ws: [("enterprise-git", "enterprise")])
    monkeypatch.setattr(refresh, "workspace_checkouts", lambda ws: {})
    monkeypatch.setattr(refresh.Dashboard, "note", lambda self, text: notes.append(text))
    assert refresh.main(["--workspace", "ws"]) == 1
    assert notes == ["git-mirror enterprise -> enterprise-git: failed: ws has no checkout of "
                     "enterprise"]


def test_the_script_documents_its_cron_line():
    assert "graph job run <workspace>:git-mirror --org <org>" in refresh.__doc__
    assert "17 4 * * *" in refresh.__doc__


def test_the_note_route_appends_only_a_jobs_own_note(monkeypatch):
    """POST /api/jobs/note: the job's own session (job-…) appends to its run
    row in its organization; any other caller is refused."""
    import asyncio

    from tools.dashboard import api_auth, jobs, server

    appended = []
    monkeypatch.setattr(jobs, "append_note",
                        lambda holder, note, org: appended.append((holder, note, org)) or True)

    class Request:
        def __init__(self, body):
            self._body = body

        async def json(self):
            return self._body

    def call(kind, subject, body):
        principal = api_auth.ApiPrincipal(kind, subject=subject, org="anchore")
        monkeypatch.setattr(api_auth, "principal_from_request", lambda request: principal)
        reply = asyncio.run(server.api_jobs_note(Request(body)))
        return reply.status_code

    job = "job-widgets-ng-git-mirror-20261126T041700Z"
    assert call(api_auth.ApiPrincipalKind.ORG_SESSION, job, {"note": "fetch 1.0s"}) == 200
    assert appended == [(job, "fetch 1.0s", "anchore")]
    assert call(api_auth.ApiPrincipalKind.ORG_SESSION, "auto-1126-000000", {"note": "x"}) == 403
    assert call(api_auth.ApiPrincipalKind.ORG_SESSION, job, {"note": ""}) == 400
    assert len(appended) == 1


@pytest.mark.parametrize("dash_kw, raises, releases", [
    ({}, None, []),                                       # committed: released with the commit
    ({"state": "no_changes"}, None, [("enterprise-git", True)]),   # unchanged: discard, release
    ({"state": "dropped"}, "commit dropped", [("enterprise-git", True)]),
    ({"lease_state": "syncing"}, "no lease", [("enterprise-git", True)]),
])
def test_the_lease_is_given_up_on_every_path(repos, dash_kw, raises, releases):
    dash = FakeDashboard(repos.work, **dash_kw)
    if raises:
        with pytest.raises(RuntimeError, match=raises):
            refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), dash)
    else:
        refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), dash)
    assert dash.releases == releases


def test_a_refused_release_fails_the_refresh_with_no_success_note(repos):
    """The release endpoint can refuse (409 uncommitted_changes); the
    refresh then fails, and main records the failure, never success."""
    from tools.graph.folder_cmd import FolderCommandError

    dash = FakeDashboard(repos.work, state="no_changes")

    def refuse(folder, discard):
        dash.releases.append((folder, discard))
        raise FolderCommandError("uncommitted changes", {"error": "uncommitted_changes"})

    dash.release = refuse
    with pytest.raises(RuntimeError, match="the lease was not released: uncommitted changes"):
        refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), dash)
    assert dash.releases == [("enterprise-git", True)] and dash.notes == []


def test_main_writes_the_failure_note_when_the_release_is_refused(repos, monkeypatch):
    from tools.graph.folder_cmd import FolderCommandError

    notes = []
    monkeypatch.setattr(refresh, "mirror_mounts", lambda ws: [("enterprise-git", "enterprise")])
    monkeypatch.setattr(refresh, "workspace_checkouts",
                        lambda ws: {"enterprise": str(repos.checkout)})
    fake = FakeDashboard(repos.work, state="no_changes")
    for verb in ("fetch_origin", "acquire", "commit"):
        monkeypatch.setattr(refresh.Dashboard, verb,
                            lambda self, *a, _v=verb: getattr(fake, _v)(*a))

    def refuse(self, folder, discard):
        raise FolderCommandError("uncommitted changes")

    monkeypatch.setattr(refresh.Dashboard, "release", refuse)
    monkeypatch.setattr(refresh.Dashboard, "note", lambda self, text: notes.append(text))
    assert refresh.main(["--workspace", "ws"]) == 1
    assert len(notes) == 1 and "failed" in notes[0] and "not released" in notes[0]


def test_a_failed_fetch_releases_the_lease_too(repos, monkeypatch):
    dash = FakeDashboard(repos.work)
    monkeypatch.setattr(refresh, "base_branch", lambda clone: "no-such-branch")
    with pytest.raises(subprocess.CalledProcessError):
        refresh.refresh("enterprise-git", "enterprise", str(repos.checkout), dash)
    assert dash.releases == [("enterprise-git", True)]


def test_fetch_origin_for_a_job_resolves_its_org_from_its_run_row(monkeypatch):
    """A job has no session row (worktree_monitor.org_for_session finds
    nothing): the fetch-origin route takes its organization from its run
    row, found as the lease finds it (jobs.run_for_holder), in the
    organization its token names."""
    from tools.dashboard import api_auth, jobs, server

    job = "job-widgets-ng-git-mirror-20261126T041700Z"
    runs = {(job, "anchore"): ("widgets-ng:git-mirror:20261126T041700Z", {"holder": job})}
    monkeypatch.setattr(jobs, "run_for_holder", lambda holder, org: runs.get((holder, org)))

    def org_of(org):
        principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=job,
                                          org=org)
        monkeypatch.setattr(api_auth, "principal_from_request", lambda request: principal)
        return server._job_org(object(), job)

    assert org_of("anchore") == "anchore"
    assert org_of("someone-else") is None                     # no run row there
    assert org_of(None) is None
