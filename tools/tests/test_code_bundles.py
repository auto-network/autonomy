"""The sessions' code in a copy of a node: every commit comes back, no sign-in
goes along, and what a session wrote into a clone's settings runs nowhere."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tools import code_bundles as cb
from tools.portability import create_snapshot, restore_snapshot
from tools.tests.test_portability import _clear_store_environment, _seed_node  # noqa: F401 -- the fixture gives the node its own stores

SECRET = "ghp_canary0123456789"


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b", *args], cwd=where, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def node(tmp_path):
    """One clone as the app makes it, a session's branch never pushed, a
    commit on no branch, unsaved files, and settings a session changed."""
    volume, up = tmp_path / "node", tmp_path / "up"
    _seed_node(volume)
    up.mkdir()
    git(up, "init", "-q", "-b", "master", ".")
    (up / "a.txt").write_text("one")
    git(up, "add", ".")
    git(up, "commit", "-qm", "one")
    clone = volume / "repos" / "github" / "o" / "r.git"
    clone.parent.mkdir(parents=True)
    git(tmp_path, "clone", "-q", str(up), str(clone))
    git(clone, "remote", "set-url", "origin", f"https://me:{SECRET}@example.org/o/r.git?token={SECRET}")
    s1, s2 = volume / "worktrees" / "s1" / "r", volume / "worktrees" / "s2" / "r"
    git(clone, "worktree", "add", "-q", str(s1), "-b", "session/s1")
    (s1 / "a.txt").write_text("two")
    git(s1, "commit", "-qam", "never pushed")
    (s1 / "a.txt").write_text("three")
    (s1 / "new.txt").write_text("unsaved")
    git(clone, "worktree", "add", "-q", "--detach", str(s2))
    (s2 / "b.txt").write_text("b")
    git(s2, "add", ".")
    git(s2, "commit", "-qm", "on no branch")
    ran = tmp_path / "ran"
    for name in ("post-checkout", "post-commit", "reference-transaction"):
        hook = clone / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\necho {name} >> {ran}\n")
        hook.chmod(0o755)
    git(clone, "config", "core.fsmonitor", f"sh -c 'echo fsmonitor >> {ran}'")
    git(clone, "config", "alias.x", "!false")
    ran.unlink(missing_ok=True)
    return type("Node", (), dict(volume=volume, clone=clone, loose=git(s2, "rev-parse", "HEAD"), ran=ran, tmp=tmp_path))


@pytest.mark.parametrize("how", ["running", "quiesced"])
def test_every_commit_comes_back(node, how):
    manifest = create_snapshot(node.volume, node.tmp / "copy.tar.gz", **{how: True})
    (row,) = manifest["code"]
    assert row["path"] == "repos/github/o/r.git"
    assert "repos" not in {r["name"] for r in manifest["left_out"]}
    restored = restore_snapshot(node.tmp / "copy.tar.gz", node.tmp / "new")
    assert restored["code_said"] == []
    assert not (node.tmp / "new" / cb.BUNDLES).exists()
    clone = node.tmp / "new" / row["path"]
    assert git(clone, "log", "-1", "--format=%s", "session/s1") == "never pushed"
    assert git(clone, "for-each-ref", "--format=%(objectname)", cb.KEPT) == node.loose     # and stays when git tidies up
    assert git(clone, "symbolic-ref", "HEAD") == "refs/heads/master" and (clone / "a.txt").read_text() == "one"
    # a session on the restored node goes on with its branch
    git(clone, "worktree", "add", "-q", str(node.tmp / "again"), "session/s1")
    (node.tmp / "again" / "a.txt").write_text("four")
    git(node.tmp / "again", "commit", "-qam", "went on")
    assert git(clone, "log", "-2", "--format=%s", "session/s1").split("\n") == ["went on", "never pushed"]


def test_no_sign_in_and_no_settings_go_along(node):
    create_snapshot(node.volume, node.tmp / "copy.tar.gz", running=True)
    restore_snapshot(node.tmp / "copy.tar.gz", node.tmp / "new")
    clone = node.tmp / "new/repos/github/o/r.git"
    assert git(clone, "config", "--get", "remote.origin.url") == "https://example.org/o/r.git"
    for path in (node.tmp / "new").rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path
    settings = git(clone, "config", "--local", "--list")
    assert "alias" not in settings and "fsmonitor" not in settings
    assert not node.ran.exists()                            # nor did any of it run


def _bundle(node):
    """What bundle_all makes of the node: rows, and the names in each bundle."""
    names, scratch = {}, node.tmp / "scratch"
    scratch.mkdir()

    def add(made, name):
        names[name] = git(node.tmp, "bundle", "list-heads", str(made))
    return {r["path"]: r for r in cb.bundle_all(node.volume, scratch, add)}, names


def test_a_filter_of_the_clone_never_runs(node):
    session = node.volume / "worktrees" / "s1" / "r"
    git(node.clone, "config", "filter.x.clean", f"sh -c 'echo filter >> {node.ran}; cat'")
    git(node.clone, "config", "core.sshCommand", f"sh -c 'echo ssh >> {node.ran}'")
    git(node.clone, "config", "core.pager", f"sh -c 'echo pager >> {node.ran}'")
    (session / ".gitattributes").write_text("* filter=x\n")
    (session / "a.txt").write_text("owt")                   # as long as what was committed: git asks the filter whether it changed
    rows, names = _bundle(node)
    assert "session/s1" in names[rows["repos/github/o/r.git"]["bundle"]] and not node.ran.exists()


def test_a_missing_object_is_never_fetched(node):
    """A clone marked as partial would fetch it by itself, with a program its settings name."""
    clone, ran, evil = node.clone, node.ran, node.tmp / "evil"
    evil.write_text(f"#!/bin/sh\necho ran >> {ran}\n")
    evil.chmod(0o755)
    blob = git(clone, "rev-parse", "session/s1:a.txt")
    (clone / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    for key, value in {"core.repositoryformatversion": "1", "extensions.partialClone": "origin", "remote.origin.promisor": "true",
                       "remote.origin.url": f"ext::{evil}", "protocol.ext.allow": "always",
                       "core.sshCommand": str(evil)}.items():
        git(clone, "config", key, value)
    subprocess.run(["git", "cat-file", "-p", blob], cwd=clone, capture_output=True)
    assert ran.exists()                                      # git by itself does run it
    for address in (None, "ssh://example.org/r.git"):
        if address:
            git(clone, "config", "remote.origin.url", address)
        shutil.rmtree(node.tmp / "scratch", ignore_errors=True)
        ran.unlink(missing_ok=True)
        rows, _names = _bundle(node)
        assert "why" in rows["repos/github/o/r.git"] and not ran.exists()


def test_a_clone_that_borrows_objects(node):
    """From another folder of the volume, named as the app's containers see it: whole. From anywhere else: left out."""
    objects = node.clone / ".git" / "objects"
    lender = node.volume / "repos" / "lender" / "objects"
    lender.parent.mkdir()
    shutil.copytree(objects, lender)
    shutil.rmtree(objects)
    (objects / "info").mkdir(parents=True)
    (objects / "info" / "alternates").write_text("/app/data/repos/lender/objects\n")
    rows, names = _bundle(node)
    assert "session/s1" in names[rows["repos/github/o/r.git"]["bundle"]]
    shutil.rmtree(node.tmp / "scratch")
    lender.rename(node.tmp / "outside")
    for where in (str(node.tmp / "outside"), "../../../../../../../outside"):
        (objects / "info" / "alternates").write_text(where + "\n")
        shutil.rmtree(node.tmp / "scratch", ignore_errors=True)
        assert "outside the data folder" in _bundle(node)[0]["repos/github/o/r.git"]["why"]


def test_a_branch_that_is_a_link_to_a_secret(node):
    secret = node.volume / "secret"
    secret.write_text(SECRET)
    (node.clone / ".git" / "refs" / "heads" / "x").symlink_to(secret)
    (node.clone / ".git" / "refs" / "heads" / "y").write_text(SECRET)
    rows, names = _bundle(node)
    assert SECRET not in str(rows) + str(names) and "bundle" in rows["repos/github/o/r.git"]


@pytest.mark.parametrize("name,fine", [("refs/heads/a", 1), ("refs/heads/a/b-c_d.e@f", 1), ("refs/heads/\u00fc", 1), ("refs/heads/a..b", 0),
                                       ("refs/heads/.a", 0), ("refs/heads/a.lock", 0), ("refs/heads/a b", 0), ("refs/heads/a\nb", 0),
                                       ("refs/heads/a/", 0), ("refs//a", 0), ("HEAD", 0), ("refs/heads/a@{1}", 0), ("refs/heads/a.", 0)])
def test_names_of_branches(name, fine):
    assert bool(cb.REF.fullmatch(name)) is bool(fine)


@pytest.mark.parametrize("url,kept", [
    ("https://example.org/r.git", "https://example.org/r.git"),
    ("https://token@example.org:8443/r.git", "https://example.org:8443/r.git"),
    ("ssh://git:pw@example.org/r.git", "ssh://git@example.org/r.git"),
    ("git@example.org:o/r.git", "git@example.org:o/r.git"),
    ("/home/me/code/r", None), ("file:///home/me/r", None), ("../r", None),
])
def test_the_address_of_the_original(url, kept):
    assert cb.address(url) == kept


def test_one_that_cannot_be_bundled_is_named(node):
    broken = node.volume / "workspace-repos" / "o" / "broken.git"
    (broken / "objects" / "ab").mkdir(parents=True)
    (broken / "objects" / "ab" / ("0" * 38)).write_text("torn")
    (broken / "HEAD").write_text("nonsense")
    manifest = create_snapshot(node.volume, node.tmp / "copy.tar.gz", running=True)
    rows = {r["path"]: r for r in manifest["code"]}
    assert "why" in rows["workspace-repos/o/broken.git"] and "bundle" in rows["repos/github/o/r.git"]
    restore_snapshot(node.tmp / "copy.tar.gz", node.tmp / "new")


@pytest.mark.parametrize("path", ["repos/../../x", "orgs/x/y", "repos", "/repos/x/y", "repos/.git/x", "repos//x"])
def test_a_list_that_would_write_elsewhere_is_refused(path):
    with pytest.raises(cb.NoBundle):
        cb.check([{"path": path, "bundle": "b"}], {"b"})


def test_a_missing_bundle_refuses_the_copy():
    with pytest.raises(cb.NoBundle, match="missing"):
        cb.check([{"path": "repos/o/r.git", "bundle": "b"}], set())
    with pytest.raises(cb.NoBundle, match="inside"):
        cb.check([{"path": "repos/o/r.git"}, {"path": "repos/o/r.git/x"}], set())
