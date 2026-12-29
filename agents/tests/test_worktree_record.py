"""A session's own worktree record: kept from a prune in its container, and
written anew when it was lost. Real git throughout."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agents import session_launcher, workspace_manager as wm
from agents.tests.test_workspace_manager import ProjectConfig, RepoMount, _make_local_checkout


def _git(where, *args, env=None):
    return subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True,
                          check=True, env=env).stdout


def _session(tmp_path):
    url = str(_make_local_checkout(tmp_path))
    project = ProjectConfig(
        id="db", name="db", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/db", writable=True),))

    def start():
        return wm.prepare_session_mounts(project, "sess-db", repos_dir=tmp_path / "repos",
                                         worktrees_dir=tmp_path / "worktrees")

    mounts = start()
    worktree = wm._session_worktree_dir(tmp_path / "worktrees", "sess-db", "local-checkout")
    record = Path((worktree / ".git").read_text().removeprefix("gitdir:").strip())
    return start, mounts, worktree, record


def test_the_pointer_is_mounted_at_the_path_the_record_names(tmp_path):
    _start, mounts, worktree, record = _session(tmp_path)

    # The sign the launcher takes to switch tidying off.
    assert any(t.endswith("/.git/worktrees:ro") for t in mounts.values())
    assert mounts[str(worktree / ".git")] == f"{worktree / '.git'}:ro"
    assert (record / "gitdir").read_text().strip() == str(worktree / ".git")


def test_a_prune_leaves_a_record_whose_path_is_there_as_a_file_alone(tmp_path):
    """What the container has: the tree elsewhere, the pointer at its recorded path."""
    _start, _mounts, worktree, record = _session(tmp_path)
    clone = record.parents[2]
    pointer = (worktree / ".git").read_text()
    moved = tmp_path / "in-the-container"
    worktree.rename(moved)
    assert "non-existent" in subprocess.run(
        ["git", "-C", str(moved), "worktree", "prune", "-n", "-v"],
        capture_output=True, text=True).stderr + _git(moved, "worktree", "prune", "-n", "-v")

    worktree.mkdir()
    (worktree / ".git").write_text(pointer)
    _git(moved, "worktree", "prune", "-v")
    _git(moved, "-c", "gc.worktreePruneExpire=now", "gc", "-q")

    assert (record / "gitdir").exists() and record.parent == clone / ".git" / "worktrees"
    _git(moved, "status")


def test_a_lost_record_is_written_anew_and_no_file_is_touched(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    (worktree / "Solution.sln").write_text("changed\n")
    (worktree / "new.txt").write_text("new\n")
    (worktree / "staged.txt").write_text("staged\n")
    _git(worktree, "add", "staged.txt")
    (worktree / "gone.txt").write_text("x")
    _git(worktree, "add", "gone.txt")
    _git(worktree, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "work", "gone.txt")
    head = _git(worktree, "rev-parse", "HEAD")
    (worktree / "gone.txt").unlink()
    settings = (record / "config.worktree").read_text() if (record / "config.worktree").exists() else None
    shutil.rmtree(record)

    start()

    assert {(record / n).stat().st_mode & 0o777 for n in ("gitdir", "commondir", "HEAD")} == {0o644}
    assert _git(worktree, "rev-parse", "--abbrev-ref", "HEAD").strip() == "session/sess-db"
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert (worktree / "Solution.sln").read_text() == "changed\n"
    assert (worktree / "new.txt").read_text() == "new\n"
    assert (worktree / "staged.txt").read_text() == "staged\n"
    assert not (worktree / "gone.txt").exists()
    status = _git(worktree, "status", "--porcelain")
    assert " M Solution.sln" in status and " D gone.txt" in status and "?? new.txt" in status
    # What a start writes into the record for the session is written again.
    again = (record / "config.worktree").read_text() if (record / "config.worktree").exists() else None
    assert again == settings


def test_a_folder_left_with_no_gitdir_is_completed_and_what_is_there_stays(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    (record / "gitdir").unlink()
    index = (record / "index").read_bytes()
    said = (record / "HEAD").read_text()
    # A status that may take a lock would write the index again for this.
    tracked = worktree / _git(worktree, "ls-files").splitlines()[0]
    os.utime(tracked, (1, 1))

    start()

    assert (record / "gitdir").read_text().strip() == str(worktree / ".git")
    assert (record / "HEAD").read_text() == said and (record / "index").read_bytes() == index


def test_a_record_that_exists_is_not_written_over(tmp_path):
    _start, _mounts, worktree, record = _session(tmp_path)
    clone = record.parents[2]
    before = {p.name: p.stat().st_mtime_ns for p in record.iterdir()}

    assert wm._heal_worktree_record(clone, worktree, "session/other") is False
    assert {p.name: p.stat().st_mtime_ns for p in record.iterdir()} == before


def test_nothing_is_written_through_a_link_or_outside_the_records(tmp_path):
    _start, _mounts, worktree, record = _session(tmp_path)
    clone = record.parents[2]
    outside = tmp_path / "outside"
    (record / "gitdir").unlink()
    os.symlink(outside, record / "gitdir")          # a link that leads nowhere yet

    wm._heal_worktree_record(clone, worktree, "session/sess-db")
    assert not outside.exists()

    (worktree / ".git").write_text(f"gitdir: {tmp_path / 'elsewhere' / 'r'}\n")
    assert wm._heal_worktree_record(clone, worktree, "session/sess-db") is False
    assert not (tmp_path / "elsewhere").exists()


def test_git_in_a_session_tidies_nothing_and_keeps_its_other_settings(tmp_path):
    env = [("GIT_CONFIG_KEY_0", "user.name", False), ("GIT_CONFIG_VALUE_0", "kept", False),
           ("GIT_CONFIG_COUNT", "1", False)]

    session_launcher.add_session_git_settings(env)

    mine = {**os.environ, **{name: value for name, value, _secret in env}}
    subprocess.run(["git", "init", "-q", str(tmp_path / "r")], check=True)
    for key, value in (("user.name", "kept"), ("gc.auto", "0"), ("maintenance.auto", "false"),
                       ("gc.worktreePruneExpire", "never")):
        assert _git(tmp_path / "r", "config", "--get", key, env=mine).strip() == value
    assert sum(name == "GIT_CONFIG_COUNT" for name, _v, _s in env) == 1


def _sibling(tmp_path, clone, name="sess-other"):
    """Another session's worktree of the same clone."""
    tree = tmp_path / "worktrees" / name / f"local-checkout-{name}"
    tree.parent.mkdir(parents=True)
    _git(clone, "worktree", "add", "-q", "-b", f"session/{name}", str(tree))
    return tree, Path((tree / ".git").read_text().removeprefix("gitdir:").strip())


def test_a_pointer_at_anothers_record_neither_writes_it_nor_mounts_it(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    _tree, theirs = _sibling(tmp_path, record.parents[2])
    (theirs / "HEAD").unlink()                     # incomplete, and not this session's
    before = {p.name for p in theirs.iterdir()}
    (worktree / ".git").write_text(f"gitdir: {theirs}\n")

    with pytest.raises(wm.WorkspaceError, match="name it back|not a record of this clone"):
        start()

    assert {p.name for p in theirs.iterdir()} == before


@pytest.mark.parametrize("lost", ["gitdir", "everything"])
def test_a_partial_or_emptied_record_of_another_is_not_adopted(tmp_path, lost):
    _start, _mounts, worktree, record = _session(tmp_path)
    clone = record.parents[2]
    _tree, theirs = _sibling(tmp_path, clone)
    for entry in [theirs / "gitdir"] if lost == "gitdir" else list(theirs.iterdir()):
        shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
    shutil.rmtree(record)
    (worktree / ".git").write_text(f"gitdir: {theirs}\n")

    assert wm._heal_worktree_record(clone, worktree, "session/sess-db") is False
    assert not (theirs / "gitdir").exists()


def test_a_name_another_worktree_claims_too_is_left_alone(tmp_path):
    _start, _mounts, worktree, record = _session(tmp_path)
    clone = record.parents[2]
    spare = record.parent / "local-checkout-spare-0123abcd"
    claimant = tmp_path / "worktrees" / "sess-z" / "local-checkout-sess-z"
    claimant.mkdir(parents=True)
    for tree in (claimant, worktree):
        (tree / ".git").write_text(f"gitdir: {record.parent / (clone.name.removesuffix('.git') + '-spare-0123abcd')}\n")

    assert wm._heal_worktree_record(clone, worktree, "session/sess-db") is False


def test_an_interrupted_repair_is_completed_at_the_next_start(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    for name in ("HEAD", "commondir", "index"):
        (record / name).unlink()

    start()

    assert _git(worktree, "rev-parse", "--abbrev-ref", "HEAD").strip() == "session/sess-db"


@pytest.mark.parametrize("refresh", [True, False])
def test_uncommitted_files_without_a_commit_survive_two_starts(tmp_path, refresh):
    """auto-1223-050731's case: a fresh start must not reset or clean them,
    this time or the next; a resume keeps them and writes the record."""
    url = str(_make_local_checkout(tmp_path))
    project = ProjectConfig(
        id="db", name="db", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/db", writable=True),))

    def start(**how):
        wm.prepare_session_mounts(project, "sess-db", repos_dir=tmp_path / "repos",
                                  worktrees_dir=tmp_path / "worktrees", **how)

    start()
    worktree = wm._session_worktree_dir(tmp_path / "worktrees", "sess-db", "local-checkout")
    (worktree / "Solution.sln").write_text("changed\n")
    (worktree / "new.txt").write_text("new\n")
    record = Path((worktree / ".git").read_text().removeprefix("gitdir:").strip())
    shutil.rmtree(record)

    for _ in range(2):
        start(refresh_existing_worktree=refresh)
        assert (worktree / "Solution.sln").read_text() == "changed\n"
        assert (worktree / "new.txt").read_text() == "new\n"
    assert (record / "gitdir").exists() is not refresh


def test_a_repair_that_stopped_before_the_index_is_finished(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    (record / "index").unlink()

    start()

    assert (record / "index").exists() and _git(worktree, "status", "--porcelain") == ""


def test_rebuilding_the_index_leaves_a_merge_and_a_cherry_pick_under_way(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    head = _git(worktree, "rev-parse", "HEAD")
    state = {"MERGE_HEAD": head, "MERGE_MSG": "a merge\n", "CHERRY_PICK_HEAD": head}
    for name, text in state.items():
        (record / name).write_text(text)
    (record / "index").unlink()

    start()

    assert (record / "index").exists()
    assert {name: (record / name).read_text() for name in state} == state


def test_an_index_is_not_rebuilt_over_a_record_that_does_not_match(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    (record / "index").unlink()
    (record / "commondir").write_text("../elsewhere\n")

    assert wm._heal_worktree_record(record.parents[2], worktree, "session/sess-db") is False
    assert not (record / "index").exists()


@pytest.mark.parametrize("backlink", [None, "/nowhere/at/all/.git\n"])
@pytest.mark.parametrize("refresh", [True, False])
def test_a_record_without_a_back_link_is_refused_before_git_touches_it(tmp_path, backlink, refresh):
    """A sibling's record that lost its gitdir, or points at nothing."""
    url = str(_make_local_checkout(tmp_path))
    project = ProjectConfig(
        id="db", name="db", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/db", writable=True),))

    def start(**how):
        wm.prepare_session_mounts(project, "sess-db", repos_dir=tmp_path / "repos",
                                  worktrees_dir=tmp_path / "worktrees", **how)

    start()
    worktree = wm._session_worktree_dir(tmp_path / "worktrees", "sess-db", "local-checkout")
    record = Path((worktree / ".git").read_text().removeprefix("gitdir:").strip())
    _tree, theirs = _sibling(tmp_path, record.parents[2])
    (theirs / "gitdir").unlink()
    if backlink:
        (theirs / "gitdir").write_text(backlink)
    before = {p.name: p.stat().st_mtime_ns for p in theirs.iterdir()}
    (worktree / ".git").write_text(f"gitdir: {theirs}\n")

    with pytest.raises(wm.WorkspaceError, match="name it back|not a record of this clone"):
        start(refresh_existing_worktree=refresh)

    assert {p.name: p.stat().st_mtime_ns for p in theirs.iterdir()} == before


def _project(tmp_path):
    url = str(_make_local_checkout(tmp_path))
    return ProjectConfig(
        id="db", name="db", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/db", writable=True),))


def _start(project, root, **how):
    wm.prepare_session_mounts(project, "sess-db", repos_dir=root / "repos",
                              worktrees_dir=root / "worktrees", **how)
    return wm._session_worktree_dir(root / "worktrees", "sess-db", "local-checkout")


@pytest.mark.parametrize("refresh", [True, False])
def test_the_same_place_under_a_path_that_is_gone_comes_back(tmp_path, refresh):
    """A host terminal's view of the path, or the data folder as it was before."""
    project = _project(tmp_path)
    worktree = _start(project, tmp_path / "data")
    record = Path((worktree / ".git").read_text().removeprefix("gitdir:").strip())
    elsewhere = f"/workspace/repo/data/worktrees/sess-db/{worktree.name}/.git"
    (record / "gitdir").write_text(elsewhere + "\n")

    _start(project, tmp_path / "data", refresh_existing_worktree=refresh)

    assert (record / "gitdir").read_text().strip() == elsewhere      # left as it was


@pytest.mark.parametrize("refresh", [True, False])
def test_an_installation_whose_data_folder_was_moved_starts_as_before(tmp_path, refresh):
    """Record and pointer both hold the old paths, which are gone."""
    project = _project(tmp_path)
    _start(project, tmp_path / "old")
    (tmp_path / "old").rename(tmp_path / "new")

    worktree = _start(project, tmp_path / "new", refresh_existing_worktree=refresh)

    assert (worktree / "Solution.sln").exists()


def test_a_pointer_out_of_the_clone_to_something_there_is_refused(tmp_path):
    project = _project(tmp_path)
    worktree = _start(project, tmp_path)
    fake = worktree / "fake" / worktree.name
    fake.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {fake}\n")

    with pytest.raises(wm.WorkspaceError, match="not a record of this clone"):
        _start(project, tmp_path)


def test_a_resume_takes_no_lock_from_anothers_record(tmp_path, monkeypatch):
    project = _project(tmp_path)
    worktree = _start(project, tmp_path)
    record = Path((worktree / ".git").read_text().removeprefix("gitdir:").strip())
    _tree, theirs = _sibling(tmp_path, record.parents[2])
    (theirs / "index.lock").write_text("")
    os.utime(theirs / "index.lock", (1, 1))
    monkeypatch.setattr(wm, "_computer_started", lambda: 1e12)
    (worktree / ".git").write_text(f"gitdir: {theirs}\n")

    with pytest.raises(wm.WorkspaceError):
        _start(project, tmp_path, resumed=True)

    assert (theirs / "index.lock").exists()


def test_a_record_folder_that_is_a_link_is_not_written_through(tmp_path):
    start, _mounts, worktree, record = _session(tmp_path)
    shutil.rmtree(record)
    target = tmp_path / "somewhere-else"
    target.mkdir()
    os.symlink(target, record)

    with pytest.raises(wm.WorkspaceError):
        start()

    assert list(target.iterdir()) == []
    with pytest.raises(OSError):
        wm._write_new(record, {"HEAD": "x"})
    assert list(target.iterdir()) == []
