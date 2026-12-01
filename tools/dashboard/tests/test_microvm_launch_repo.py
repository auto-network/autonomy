"""The workspace's repository reaches a microvm session as a git bundle in
its launch tar (graph://11b8d0f1-4b0 §10.4; auto-s99lk, E1).

Home bundles the managed clone's integration base -- what a container
session's worktree would start from -- and the guest clones that bundle
onto the session disk and checks out its session branch. The test plays
the guest with plain git on the tar Home produced.
"""

from __future__ import annotations

import hashlib
import io
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import microvm_launch_repo


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def clone(tmp_path):
    """A managed clone: master with history, and a remote-tracking
    origin/master behind it, as after a fetch of unpushed local work."""
    repo = tmp_path / "autonomy.git"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    for i in range(3):
        (repo / "file.txt").write_text(f"v{i}\n")
        _git(repo, "add", "file.txt")
        _git(repo, "commit", "-q", "-m", f"commit {i}")
    _git(repo, "branch", "side")
    (repo / "side.txt").write_text("not on the base\n")
    _git(repo, "checkout", "-q", "side")
    _git(repo, "add", "side.txt")
    _git(repo, "commit", "-q", "-m", "side work")
    _git(repo, "checkout", "-q", "master")
    return repo


@pytest.fixture
def workspace(monkeypatch, clone):
    from agents import workspace_manager, workspace_settings

    repos = (SimpleNamespace(url="git@github-autonomy:auto-network/autonomy.git",
                             host="github-autonomy", repo="auto-network/autonomy",
                             mount="/workspace/repo", writable=True),)
    ws = SimpleNamespace(repos=repos, graph_project="autonomy")
    asked = []
    monkeypatch.setattr(workspace_settings, "get_workspace",
                        lambda wid, org=None: asked.append((wid, org)) or ws)
    fetched = []
    monkeypatch.setattr(workspace_manager, "ensure_managed_clone",
                        lambda url, org=None, **kw: fetched.append((url, org)) or clone)
    monkeypatch.setattr(workspace_manager, "managed_clone_path", lambda url, **kw: clone)
    return SimpleNamespace(asked=asked, fetched=fetched)


def _launch_tar(project="autonomy-developer", session="auto-vm-1"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        manifest = microvm_launch_repo.add_base_bundle(tar, project, session=session,
                                                       org="autonomy")
    buf.seek(0)
    return manifest, buf


def test_the_base_branch_is_bundled_from_the_refreshed_managed_clone(workspace, clone):
    manifest, buf = _launch_tar()
    assert workspace.asked == [("autonomy-developer", "autonomy")]
    assert workspace.fetched == [("git@github-autonomy:auto-network/autonomy.git", "autonomy")]
    [repo] = manifest["repos"]
    assert repo["mount"] == "/workspace/repo" and repo["writable"] is True
    assert repo["session_branch"] == "session/auto-vm-1"
    assert repo["base_commit"] == _git(clone, "rev-parse", "master")
    assert repo["ref"] == "refs/heads/master"
    with tarfile.open(fileobj=buf) as tar:
        assert tar.getnames() == [repo["path"]] == ["repos/autonomy.bundle"]
        data = tar.extractfile(repo["path"]).read()
    assert hashlib.sha256(data).hexdigest() == repo["sha256"]
    assert len(data) == repo["size"]


def test_the_guest_gets_a_working_checkout_on_its_session_branch(workspace, clone, tmp_path):
    manifest, buf = _launch_tar()
    [repo] = manifest["repos"]
    bundle = tmp_path / "launch" / "autonomy.bundle"
    bundle.parent.mkdir()
    with tarfile.open(fileobj=buf) as tar:
        bundle.write_bytes(tar.extractfile(repo["path"]).read())
    checkout = tmp_path / "session-disk" / "repo"
    # What the guest does with the manifest entry.
    subprocess.run(["git", "clone", "-q", "--no-checkout", str(bundle), str(checkout)],
                   check=True)
    _git(checkout, "checkout", "-q", "-b", repo["session_branch"], repo["base_commit"])
    assert _git(checkout, "rev-parse", "--abbrev-ref", "HEAD") == "session/auto-vm-1"
    assert _git(checkout, "rev-parse", "HEAD") == repo["base_commit"]
    assert (checkout / "file.txt").read_text() == "v2\n"
    assert not (checkout / "side.txt").exists()          # only the base
    assert _git(checkout, "rev-list", "--count", "HEAD") == "3"      # with its history
    assert _git(checkout, "status", "--porcelain") == ""


def test_a_read_only_repository_has_no_session_branch(workspace, monkeypatch, clone):
    from agents import workspace_settings

    ro = SimpleNamespace(repos=(SimpleNamespace(url="git@github.com:o/docs.git",
                                                mount="/workspace/docs", writable=False),),
                         graph_project=None)
    monkeypatch.setattr(workspace_settings, "get_workspace", lambda wid, org=None: ro)
    manifest, _buf = _launch_tar()
    [repo] = manifest["repos"]
    assert repo["session_branch"] is None and repo["path"] == "repos/docs.bundle"


def test_an_unreadable_clone_is_a_bundle_error(workspace, monkeypatch, tmp_path):
    from agents import workspace_manager

    empty = tmp_path / "empty"
    empty.mkdir()
    _git(empty, "init", "-q")
    monkeypatch.setattr(workspace_manager, "ensure_managed_clone", lambda url, **kw: empty)
    with pytest.raises(microvm_launch_repo.RepoBundleError):
        _launch_tar()


def test_the_platform_is_the_hosts_drive_never_files_in_the_launch_bundle(
        workspace, clone, monkeypatch):
    """auto-lb9wv gave a VM without a /workspace/repo repository the
    platform's files there, read-only, as a container's snapshot. They came
    in every launch bundle: 52 MiB at the relay's 1.7 MiB/s, 30 s of each
    start (SJC-3, 2026-11-29). The host now mounts its platform drive there
    (vmlife.platform_drive) when the create request asks: wants_platform is
    the rule, and no bundle carries the files."""
    from agents import workspace_settings

    # autonomy-developer: its repository claims /workspace/repo.
    _, buf = _launch_tar()
    assert not any(n.startswith("workspace/repo/") for n in tarfile.open(fileobj=buf).getnames())
    assert microvm_launch_repo.wants_platform(workspace_settings.get_workspace("autonomy-developer")) is False

    # widgets-ng: its repositories sit elsewhere.
    elsewhere = SimpleNamespace(repos=(SimpleNamespace(
        url="git@github-autonomy:acme/widgets.git", mount="/workspace/widgets",
        writable=True),), graph_project="acme")
    monkeypatch.setattr(workspace_settings, "get_workspace", lambda wid, org=None: elsewhere)
    _, buf = _launch_tar(project="widgets-ng")
    assert not any(n.startswith("workspace/repo/") for n in tarfile.open(fileobj=buf).getnames())
    assert microvm_launch_repo.wants_platform(elsewhere) is True


def test_a_writable_repository_carries_the_containers_commit_setup(workspace, monkeypatch, clone):
    """auto-5xjcf: the launch bundle carries, for a writable repository, what
    a container's worktree setup writes into its checkout, resolved for the
    workspace's policy (workspace_manager.session_commit_setup)."""
    from agents import workspace_manager
    from tools.graph import commit_policy

    asked = []
    monkeypatch.setattr(commit_policy, "resolve_commit_policy", lambda **kw: asked.append(kw) or
                        SimpleNamespace(payload={"signature_requirement": "gpg", "author_policy": {}}))
    manifest, _buf = _launch_tar()
    [repo] = manifest["repos"]
    assert repo["git"] == workspace_manager.session_commit_setup(
        repo_slug=workspace_manager.commit_repo_slug(
            "git@github-autonomy:auto-network/autonomy.git"), repo_name="autonomy", org="autonomy",
        clone=workspace_manager.managed_clone_path("git@github-autonomy:auto-network/autonomy.git"))
    assert ["gpg.program", workspace_manager.COMMIT_SIGN_SHIM] in repo["git"]["config"]
    assert asked[0]["org"] == "autonomy"


def test_a_read_only_repository_carries_no_commit_setup(workspace, monkeypatch, clone):
    from agents import workspace_settings

    ro = SimpleNamespace(repos=(SimpleNamespace(url="git@github.com:o/docs.git",
                                                mount="/workspace/docs", writable=False),),
                         graph_project=None)
    monkeypatch.setattr(workspace_settings, "get_workspace", lambda wid, org=None: ro)
    manifest, _buf = _launch_tar()
    assert "git" not in manifest["repos"][0]


# ── a writable repository whose mirror the host holds (auto-ge2s4) ──────────

FID = "autonomy-mirror"
MANIFEST = "d" * 64


@pytest.fixture
def mirror(tmp_path, monkeypatch, clone):
    """This dashboard's copy of the git_mirror share, at version MANIFEST:
    its bare autonomy.git, the base branch only (as refresh.py writes it)."""
    from tools.network.shared_folders import paths as folder_paths
    from tools.network.shared_folders import state as folder_state

    monkeypatch.setenv("AUTONOMY_SHARED_FOLDERS_DIR", str(tmp_path / "shared-folders"))
    fdir = folder_state.FolderDir(folder_paths.folder_root("autonomy", FID))
    bare = fdir.current / "autonomy.git"
    bare.parent.mkdir(parents=True)
    _git(tmp_path, "init", "--bare", "-q", str(bare))
    _git(bare, "fetch", "-q", str(clone), "+refs/heads/master:refs/heads/master")
    _git(bare, "symbolic-ref", "HEAD", "refs/heads/master")
    fdir.write_state(folder_state.LocalState(4, MANIFEST, 0))
    monkeypatch.setattr(microvm_launch_repo, "mirror_shares",
                        lambda org: {"autonomy": (FID, "/shared/autonomy-mirror")})
    return bare


def _tar_with(host_folders):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        manifest = microvm_launch_repo.add_base_bundle(tar, "autonomy-developer",
                                                       session="auto-vm-1", org="autonomy",
                                                       host_folders=host_folders)
    buf.seek(0)
    with tarfile.open(fileobj=buf) as tar:
        names = tar.getnames()
    return manifest, names


@pytest.mark.parametrize("held", [
    {"generation": 4, "manifest_sha256": MANIFEST},                # the version Home has
    {"generation": 3, "manifest_sha256": "e" * 64},                # an older one: still no bundle
])
def test_any_version_the_host_holds_is_cloned_from_with_no_bundle(workspace, clone, mirror, held):
    """auto-ojwpp: whatever version the host's copy is, the guest clones from
    it and checks out its HEAD (no base_commit); the startup sync brings it
    up to Home's base."""
    manifest, names = _tar_with({FID: held})
    [repo] = manifest["repos"]
    assert repo["mirror"] == "/shared/autonomy-mirror/autonomy.git"
    assert "base_commit" not in repo and "sha256" not in repo and "size" not in repo
    # A bundle entry's path and ref (ruling b): the host's worktree routes
    # name the repository by the path's stem and sync onto origin/<ref>.
    assert (repo["path"], repo["ref"]) == ("repos/autonomy.bundle", "refs/heads/master")
    assert (repo["mount"], repo["writable"], repo["session_branch"]) == (
        "/workspace/repo", True, "session/auto-vm-1")
    assert "git" in repo
    assert not any(n.startswith("repos/") for n in names)          # no bundle shipped


@pytest.mark.parametrize("host_folders", [
    None,                                                          # no host status
    {},                                                            # the host holds no version
])
def test_otherwise_the_bundle_ships_as_today(workspace, clone, mirror, host_folders):
    manifest, names = _tar_with(host_folders)
    [repo] = manifest["repos"]
    assert "mirror" not in repo and repo["path"] == "repos/autonomy.bundle"
    assert "repos/autonomy.bundle" in names


def test_a_read_only_repository_launches_from_the_mirror_too(workspace, clone, mirror,
                                                            monkeypatch):
    """§6.7 has no writable-only condition (Home's Pass B): a read-only
    repository with a held mirror is cloned from it, detached."""
    from agents import workspace_settings

    ro = SimpleNamespace(repos=(SimpleNamespace(url="git@github-autonomy:auto-network/autonomy.git",
                             host="github-autonomy", repo="auto-network/autonomy",
                                                mount="/workspace/repo", writable=False),),
                         graph_project="autonomy")
    monkeypatch.setattr(workspace_settings, "get_workspace", lambda wid, org=None: ro)
    manifest, names = _tar_with({FID: {"generation": 4, "manifest_sha256": MANIFEST}})
    [repo] = manifest["repos"]
    assert repo["mirror"] == "/shared/autonomy-mirror/autonomy.git"
    assert (repo["writable"], repo["session_branch"]) == (False, None) and "git" not in repo
    assert not any(n.startswith("repos/") for n in names)


def test_a_mirror_backed_launch_does_not_fetch_the_origin(workspace, clone, mirror):
    """§6.7: a repository launched from the host's mirror skips the managed
    clone's refresh (ensure_managed_clone fetches and prunes the origin);
    one that ships its bundle refreshes it as before."""
    _tar_with({FID: {"generation": 4, "manifest_sha256": MANIFEST}})
    assert workspace.fetched == []
    _tar_with({})
    assert workspace.fetched == [("git@github-autonomy:auto-network/autonomy.git", "autonomy")]


def test_the_mirrors_are_the_organizations_mirror_folders(monkeypatch):
    """Operator, 2026-11-30: which repository a folder mirrors is the
    folder's fact (autonomy.org.shared-folder#2 git_mirror), so every
    workspace whose repositories include it gets the mirror, with no mount
    row of its own, at the mirror path; a workspace that mounts the folder
    itself sees it at its own path."""
    from tools.graph import ops

    folders = SimpleNamespace(members=[
        SimpleNamespace(key=FID, payload={"name": "cache", "git_mirror": {"repo": "autonomy"}}),
        SimpleNamespace(key="plain-folder", payload={"name": "plain"}),
        SimpleNamespace(key="w-git", payload={"name": "w", "git_mirror": {"repo": "widgets"}}),
    ])
    asked = []
    monkeypatch.setattr(ops, "read_set", lambda set_id, **kw: asked.append((set_id, kw)) or folders)
    assert microvm_launch_repo.mirror_shares("autonomy") == {
        "autonomy": (FID, f"/opt/shared/{FID}"), "widgets": ("w-git", "/opt/shared/w-git")}
    assert asked[0][0] == "autonomy.org.shared-folder" and asked[0][1]["org"] == "autonomy"

    repo = SimpleNamespace(url="git@github-autonomy:auto-network/autonomy.git")
    ws = SimpleNamespace(repos=[repo], graph_project="autonomy", mounts={})
    assert microvm_launch_repo.workspace_mirrors(ws) == {"autonomy": (FID, f"/opt/shared/{FID}")}
    own = SimpleNamespace(payload=SimpleNamespace(shared_folder=FID, container_path="/shared/m"))
    ws.mounts = {"ws:mirror": own}
    assert microvm_launch_repo.workspace_mirrors(ws) == {"autonomy": (FID, "/shared/m")}
    assert microvm_launch_repo.workspace_mirrors(
        SimpleNamespace(repos=[], graph_project="autonomy", mounts={})) == {}


def test_a_github_repository_carries_its_url_as_the_guests_origin(workspace, clone, mirror,
                                                                monkeypatch):
    """auto-8yrrt (e): a GitHub repository's entry names its URL as the
    guest clone's origin, from a bundle or from the host's mirror; a local
    repository's does not."""
    from agents import workspace_settings

    url = "git@github-autonomy:auto-network/autonomy.git"
    [bundled] = _tar_with({})[0]["repos"]
    [mirrored] = _tar_with({FID: {"generation": 4, "manifest_sha256": MANIFEST}})[0]["repos"]
    assert "path" in bundled and "mirror" in mirrored
    assert bundled["origin_url"] == mirrored["origin_url"] == url
    local = SimpleNamespace(repos=(SimpleNamespace(url=str(clone), mount="/workspace/repo",
                                                   writable=True),), graph_project="autonomy")
    monkeypatch.setattr(workspace_settings, "get_workspace", lambda wid, org=None: local)
    [entry] = _tar_with({})[0]["repos"]
    assert "origin_url" not in entry


def test_a_resume_ships_no_repository_and_names_the_same_base(workspace, clone):
    """auto-73rgq (SJC-4 2026-11-30: a resume uploaded 149 MiB in 86 s): the
    kept session disk holds the checkout and the guest leaves a mount that
    holds one as it is, so a resume's tar carries no repository bundle and
    its managed clone is not fetched; the entry still names the base commit
    and ref a launch would, which the guest's validation and the host's
    worktree routes read."""
    launched, _buf = _launch_tar()
    workspace.fetched.clear()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        manifest = microvm_launch_repo.add_base_bundle(tar, "autonomy-developer",
                                                       session="auto-vm-1", org="autonomy",
                                                       resume=True)
    buf.seek(0)
    with tarfile.open(fileobj=buf) as tar:
        assert tar.getnames() == []
    [repo] = manifest["repos"]
    [first] = launched["repos"]
    assert (repo["path"], repo["ref"], repo["base_commit"]) == (
        first["path"], first["ref"], first["base_commit"])
    assert repo["session_branch"] == "session/auto-vm-1" and repo["git"] == first["git"]
    assert "sha256" not in repo and workspace.fetched == []
