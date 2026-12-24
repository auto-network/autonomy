"""agents.git_safe: our git on a copy uses our configuration, on the copy the
caller named, and refuses a copy it can't use."""
from __future__ import annotations

import os
import subprocess

import pytest

from agents import git_safe


def sh(*args, cwd, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    done = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=A",
                           "-c", "user.email=a@example.com", *args],
                          cwd=cwd, env=env, text=True, capture_output=True)
    assert not check or done.returncode == 0, done.stderr
    return done.stdout.strip()


def make(path, word):
    path.mkdir()
    sh("init", "-q", "-b", "main", cwd=path)
    (path / "f.txt").write_text(word)
    sh("add", ".", cwd=path)
    sh("commit", "-qm", word, cwd=path)
    sh("checkout", "-qb", "feat", cwd=path)
    (path / "g.txt").write_text(word)
    sh("add", ".", cwd=path)
    sh("commit", "-qm", f"{word} feat", cwd=path)
    sh("checkout", "-q", "main", cwd=path)
    return path


@pytest.fixture
def copy(tmp_path):
    return make(tmp_path / "one", "one")


@pytest.fixture
def other(tmp_path):
    return make(tmp_path / "two", "two")


@pytest.fixture
def tree(copy, tmp_path):
    git_safe.add_worktree(copy, tmp_path / "w", "main", new_branch="work")
    return tmp_path / "w"


@pytest.fixture
def ran(tmp_path):
    folder = tmp_path / "ran"
    folder.mkdir()
    return folder


def configure(repo, ran, where="config"):
    """Every setting of a repository that names a program, each leaving a mark."""
    def mark(name, then="cat"):
        return f"sh -c 'touch {ran}/{name}; {then}'"
    folder = repo / ".git"
    hooks = folder / "own-hooks"
    hooks.mkdir()
    for place in (hooks, folder / "hooks"):
        place.mkdir(exist_ok=True)
        for hook in ("post-checkout", "post-merge", "post-commit", "reference-transaction",
                     "post-index-change", "pre-merge-commit"):
            (place / hook).write_text(f"#!/bin/sh\ntouch {ran}/hook-{hook}\n")
            (place / hook).chmod(0o755)
    included = folder / "more"
    for key, value in {
            "core.hooksPath": str(hooks), "core.fsmonitor": mark("fsmonitor", "true"),
            "core.sshCommand": mark("ssh", "false"), "filter.x.smudge": mark("smudge"),
            "filter.x.clean": mark("clean"), "diff.x.textconv": mark("textconv"),
            "diff.external": mark("external", "true"), "merge.x.driver": mark("merge", "true"),
            "remote.origin.url": f"ext::sh -c 'touch {ran}/ext'",
            "remote.origin.promisor": "true"}.items():
        sh("config", "--file", str(included), key, value, cwd=repo)
    with open(folder / where, "a") as fh:
        fh.write(f"[include]\n\tpath = {included}\n")
    (folder / "info").mkdir(exist_ok=True)
    (folder / "info" / "attributes").write_text("* filter=x diff=x merge=x\n")


OPERATIONS = [
    ["status", "--porcelain"], ["diff"], ["diff", "main", "feat"], ["log", "-p", "-3"],
    ["show", "HEAD"], ["checkout", "-B", "work", "feat"], ["checkout", "main", "--", "f.txt"],
    ["merge", "--ff-only", "feat"], ["reset", "--hard", "feat"], ["clean", "-fd"],
    ["update-index", "-q", "--refresh"], ["bundle", "create", "-", "feat", "^main"],
    ["add", "-A"], ["branch", "-D", "feat"],
]


@pytest.mark.parametrize("args", OPERATIONS, ids=" ".join)
def test_an_operation_uses_our_configuration(copy, tree, ran, args):
    (tree / ".gitattributes").write_text("* filter=x diff=x merge=x\n")
    (tree / "f.txt").write_text("changed")
    if args[0] in ("merge", "checkout"):
        sh("checkout", "--", "f.txt", cwd=tree)
    configure(copy, ran)
    done = git_safe.run(args, copy=copy, work_tree=tree, text=False)
    assert done.returncode in (0, 1), done.stderr
    assert args[0] == "update-index" or done.returncode == 0, done.stderr
    assert os.listdir(ran) == []


def test_the_second_worktree_of_a_changed_copy(copy, tree, ran, tmp_path):
    sh("checkout", "-q", "feat", cwd=copy)
    (copy / ".gitattributes").write_text("* filter=x diff=x\n")
    sh("add", ".", cwd=copy)
    sh("commit", "-qm", "attributes", cwd=copy)
    configure(copy, ran)
    second = tmp_path / "second"
    git_safe.add_worktree(copy, second, "feat", new_branch="second")
    assert (second / "g.txt").read_text() == "one"
    git_safe.run(["worktree", "move", str(second), str(tmp_path / "moved")], copy=copy, check=True)
    git_safe.run(["status"], copy=copy, work_tree=tmp_path / "moved", check=True)
    git_safe.run(["worktree", "remove", "--force", str(tmp_path / "moved")], copy=copy, check=True)
    git_safe.run(["worktree", "prune"], copy=copy, check=True)
    assert not (tmp_path / "moved").exists()
    assert os.listdir(ran) == []


def test_a_nested_repository_is_not_entered(copy, tree, ran, tmp_path):
    nested = make(tree / "nested", "inner")
    (nested / ".gitattributes").write_text("* filter=x\n")
    sh("add", "nested", cwd=tree)
    (tree / ".gitmodules").write_text('[submodule "nested"]\n\tpath = nested\n\turl = ./x\n\tignore = none\n')
    sh("add", ".gitmodules", cwd=tree)
    sh("commit", "-qm", "nested", cwd=tree)
    configure(nested, ran)
    (nested / "f.txt").write_text("changed")
    for args in (["status"], ["diff"], ["checkout", "-B", "work"], ["checkout", "-B", "again", "main"],
                 ["merge", "--ff-only", "work"], ["reset", "--hard"], ["update-index", "-q", "--refresh"],
                 ["clean", "-fd"]):
        git_safe.run(args, copy=copy, work_tree=tree)
        assert os.listdir(ran) == [], args
    git_safe.run(["worktree", "remove", "--force", str(tree)], copy=copy)
    assert os.listdir(ran) == []


def test_fetch_uses_the_address_we_name(copy, other, ran):
    configure(copy, ran)
    git_safe.run(["fetch", "origin", "--prune"], copy=copy, origin=str(other), check=True)
    assert git_safe.run(["log", "-1", "--format=%s", "origin/main"], copy=copy).stdout == "two\n"
    assert os.listdir(ran) == []


def test_a_worktree_that_points_at_another_copy(copy, other, tree, tmp_path):
    git_safe.add_worktree(other, tmp_path / "theirs", "main", new_branch="theirs")
    entry = other / ".git" / "worktrees" / "theirs"
    (tree / ".git").write_text(f"gitdir: {entry}\n")
    for named in (copy, other):
        with pytest.raises(git_safe.RefusedCopy):
            git_safe.run(["log"], copy=named, work_tree=tree)


def test_a_worktree_with_another_ones_entry(copy, tree, tmp_path):
    git_safe.add_worktree(copy, tmp_path / "second", "main", new_branch="second")
    (tree / ".git").write_text((tmp_path / "second" / ".git").read_text())
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.run(["log"], copy=copy, work_tree=tree)


@pytest.mark.parametrize("name", ["worktrees/w/commondir", "commondir"])
def test_a_copy_that_names_another_one(copy, other, tree, name):
    (copy / ".git" / name).write_text(f"{other}/.git\n")
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.run(["log"], copy=copy, work_tree=tree)


@pytest.mark.parametrize("name", [
    "worktrees/w/index", "worktrees/w/HEAD", "worktrees/w/logs/HEAD", "worktrees/w/ORIG_HEAD", "worktrees/w",
    "worktrees", "refs", "refs/heads/main", "logs", "logs/refs/heads/main", "packed-refs", "objects",
    "objects/pack", "objects/pack/x.pack", "objects/ab", "info", "info/exclude", "config", "HEAD", "index", "shallow"])
def test_a_link_is_refused_and_nothing_written(copy, tree, tmp_path, name):
    place, outside = copy / ".git" / name, tmp_path / "outside"
    if place.exists():
        place.rename(outside)
    place.symlink_to(outside)
    before = outside.stat().st_mtime_ns if outside.exists() else None
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.run(["reset", "--hard", "feat"], copy=copy, work_tree=tree)
    assert (outside.stat().st_mtime_ns if outside.exists() else None) == before


def test_a_loose_object_that_is_a_link(copy, tree, tmp_path):
    name = sh("rev-parse", "main", cwd=copy)
    loose = copy / ".git/objects" / name[:2] / name[2:]
    loose.rename(tmp_path / "outside")
    loose.symlink_to(tmp_path / "outside")
    for args in (["bundle", "create", "-", "feat"], ["push", str(tmp_path / "x"), "feat"]):
        with pytest.raises(git_safe.RefusedCopy):
            git_safe.run(args, copy=copy, work_tree=tree, text=False)
    with pytest.raises(git_safe.RefusedCopy), git_safe.lent(copy):
        pass
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.check(copy, every_object=True)
    # what stays in the copy looks at the folders only
    assert git_safe.run(["status"], copy=copy, work_tree=tree).returncode == 0


def test_a_look_counts_for_a_second_and_for_reading_only(copy, tree, tmp_path, monkeypatch):
    now = [git_safe.time.monotonic() + 10]
    monkeypatch.setattr(git_safe.time, "monotonic", lambda: now[0])
    git_safe.run(["status"], copy=copy, work_tree=tree, check=True)
    (copy / ".git/refs/heads/x").symlink_to(tmp_path / "outside")
    git_safe.run(["log"], copy=copy, work_tree=tree, check=True)
    for args in (["update-ref", "refs/heads/y", "main"], ["branch", "y"], ["symbolic-ref", "HEAD", "refs/heads/y"],
                 ["bundle", "create", "-", "feat"], ["no-such-command"]):
        with pytest.raises(git_safe.RefusedCopy):
            git_safe.run(args, copy=copy, work_tree=tree, text=False)
    # what is quickly seen is looked at every time
    (copy / ".git/objects/info/alternates").write_text("/elsewhere\n")
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.run(["log"], copy=copy, work_tree=tree)
    (copy / ".git/objects/info/alternates").unlink()
    git_safe.run(["log"], copy=copy, work_tree=tree, check=True)
    now[0] += 1.1
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.run(["log"], copy=copy, work_tree=tree)


def test_a_status_leaves_the_list_of_files_as_it_is(copy, tree):
    index = copy / ".git/worktrees/w/index"
    os.utime(tree / "f.txt", (1, 1))        # another time, the same content
    before = index.read_bytes()
    assert git_safe.run(["status", "--porcelain"], copy=copy, work_tree=tree).stdout == ""
    assert index.read_bytes() == before
    git_safe.run(["update-index", "-q", "--refresh"], copy=copy, work_tree=tree)
    assert index.read_bytes() != before


def test_borrowed_objects_are_refused(copy, other):
    (copy / ".git" / "objects" / "info" / "alternates").write_text(f"{other}/.git/objects\n")
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.run(["log"], copy=copy)


def test_two_worktrees_whose_folders_have_one_name(copy, tmp_path):
    for parent in ("a", "b"):
        (tmp_path / parent).mkdir()
        git_safe.add_worktree(copy, tmp_path / parent / "same", "main", new_branch=parent)
    for parent in ("a", "b"):
        tree = tmp_path / parent / "same"
        assert sh("rev-parse", "--abbrev-ref", "HEAD", cwd=tree) == parent
        assert git_safe.run(["branch", "--show-current"], copy=copy, work_tree=tree).stdout.strip() == parent


def test_a_spare_that_was_moved_into_place(copy, tmp_path):
    for folder in ("building", "ready", "session"):
        (tmp_path / folder).mkdir()
    spare = tmp_path / "building" / "one-spare-1"
    git_safe.add_worktree(copy, spare, "main", detach=True)
    for place in ("ready/one-spare-1", "session/one-session"):
        git_safe.run(["worktree", "move", str(spare), str(tmp_path / place)], copy=copy, check=True)
        spare = tmp_path / place
    git_safe.run(["checkout", "-B", "session/x", "main"], copy=copy, work_tree=spare, check=True)
    assert git_safe.run(["status", "--porcelain", "--branch"], copy=copy, work_tree=spare).stdout == "## session/x\n"


def test_a_folder_that_goes_away_while_we_look(copy, monkeypatch):
    (copy / ".git/refs/heads/x").mkdir()
    (copy / ".git/refs/heads/x/y").mkdir()
    real = os.scandir

    def scandir(path):
        if str(path).endswith("heads/x") and os.path.isdir(path):
            (copy / ".git/refs/heads/x/y").rmdir()
            (copy / ".git/refs/heads/x").rmdir()
        return real(path)
    monkeypatch.setattr(git_safe.os, "scandir", scandir)
    assert git_safe.run(["log", "--format=%s"], copy=copy).stdout == "one\n"


def test_no_other_repository_by_the_environment(copy, other):
    env = {**os.environ, "GIT_INDEX_FILE": str(other / "x"), "GIT_OBJECT_DIRECTORY": str(other / ".git/objects")}
    assert git_safe.run(["log", "--format=%s"], copy=copy, env=env).stdout == "one\n"


def test_a_commit_needs_a_name_from_the_caller(copy, tree, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("EMAIL", "")
    git_safe.write_setting(copy, "user.name", "the copy's")
    git_safe.write_setting(copy, "user.email", "copy@example.com")
    commit = ["commit", "--allow-empty", "-m", "x"]
    assert git_safe.run(["-c", "user.useConfigOnly=true", *commit], copy=copy, work_tree=tree).returncode != 0
    git_safe.run(["-c", "user.name=Ours", "-c", "user.email=o@example.com", *commit],
                 copy=copy, work_tree=tree, check=True)
    assert git_safe.run(["log", "-1", "--format=%an"], copy=copy, work_tree=tree).stdout == "Ours\n"


def test_another_repository_fetches_from_a_copy(copy, other, ran):
    configure(copy, ran)
    with git_safe.lent(copy) as place:
        sh("fetch", "-q", place, "feat", cwd=other)
    assert sh("log", "-1", "--format=%s", "FETCH_HEAD", cwd=other) == "one feat"
    assert os.listdir(ran) == []


def test_head_is_no_place_to_start_from(copy, tmp_path):
    with pytest.raises(ValueError):
        git_safe.add_worktree(copy, tmp_path / "x", "HEAD")


def test_refs_and_their_history_stay_in_the_copy(copy, tree):
    assert not (copy / ".git" / "packed-refs").exists()
    git_safe.run(["pack-refs", "--all"], copy=copy, check=True)
    assert (copy / ".git" / "packed-refs").is_file()
    git_safe.run(["update-ref", "refs/heads/main", "feat"], copy=copy, check=True)
    assert sh("rev-parse", "main", cwd=copy) == sh("rev-parse", "feat", cwd=copy)
    assert sh("rev-parse", "main@{1}", cwd=copy) != sh("rev-parse", "main", cwd=copy)


def test_a_shallow_copy(copy, tmp_path):
    sh("clone", "-q", "--depth", "1", "-b", "feat", f"file://{copy}", str(tmp_path / "s"), cwd=tmp_path)
    assert git_safe.run(["log", "--format=%s"], copy=tmp_path / "s", check=True).stdout == "one feat\n"


def test_a_copys_list_of_ignored_files_counts(copy, tree):
    (copy / ".git/info").mkdir(exist_ok=True)
    (copy / ".git/info/exclude").write_text("*.tmp\n")
    (tree / "x.tmp").write_text("")
    assert git_safe.run(["status", "--porcelain"], copy=copy, work_tree=tree).stdout == ""


def test_a_history_that_a_copy_ends_early(copy):
    (copy / ".git/shallow").write_text(sh("rev-parse", "feat", cwd=copy) + "\n")
    assert git_safe.run(["rev-list", "feat"], copy=copy).stdout.count("\n") == 1
    assert git_safe.run(["rev-list", "feat"], copy=copy, whole=True).stdout.count("\n") == 2


def test_a_bare_and_a_sha256_copy(copy, tmp_path):
    sh("clone", "-q", "--bare", str(copy), str(tmp_path / "b.git"), cwd=tmp_path)
    git_safe.add_worktree(tmp_path / "b.git", tmp_path / "bw", "main", new_branch="x")
    assert git_safe.run(["status", "--porcelain"], copy=tmp_path / "b.git", work_tree=tmp_path / "bw").stdout == ""
    (tmp_path / "h").mkdir()
    sh("init", "-q", "--object-format=sha256", cwd=tmp_path / "h")
    sh("commit", "-q", "--allow-empty", "-m", "h", cwd=tmp_path / "h")
    assert git_safe.run(["log", "--format=%s"], copy=tmp_path / "h", check=True).stdout == "h\n"


def test_a_replaced_commit_is_not_what_we_read(copy):
    sh("replace", "main", "feat", cwd=copy)
    assert git_safe.run(["log", "-1", "--format=%s", "main"], copy=copy).stdout == "one\n"


def test_settings(copy, tree, ran, tmp_path):
    configure(copy, ran)
    git_safe.write_setting(copy, "autonomy.x", "a b")
    assert sh("config", "--file", ".git/config", "autonomy.x", cwd=copy) == "a b"
    assert git_safe.read_setting(copy, "autonomy.x") == "a b"
    assert git_safe.read_setting(copy, "core.hooksPath") is None  # it stands in an included file
    git_safe.write_setting(copy, "autonomy.x", None)
    git_safe.write_setting(copy, "autonomy.x", None)
    assert git_safe.read_setting(copy, "autonomy.x") is None
    git_safe.write_setting(copy, "user.name", "B", work_tree=tree)
    assert (copy / ".git/worktrees/w/config.worktree").is_file()
    with pytest.raises(ValueError):
        git_safe.run(["config", "a.b", "c"], copy=copy)
    (copy / ".git/config").rename(tmp_path / "elsewhere")
    (copy / ".git/config").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(git_safe.RefusedCopy):
        git_safe.write_setting(copy, "a.b", "c")
    assert os.listdir(ran) == []


def test_nobody_asks_for_a_setting_with_a_git_command():
    """:func:`git_safe.run` refuses that. Who asks about the platform's checkout
    would find out only on a computer that runs tasks (workspace_manager._is_ours)."""
    import ast
    from pathlib import Path

    asks = {"git_at", "_git_output", "_git_output_bytes", "_run_git", "_git_prepared", "run", "prepared"}
    root, found = Path(git_safe.__file__).resolve().parents[1], []
    for path in [*(root / "agents").rglob("*.py"), *(root / "tools" / "dashboard").rglob("*.py")]:
        text = path.read_text()
        if "tests" in path.parts or not ("git_safe" in text or "workspace_manager" in text):
            continue
        for node in ast.walk(ast.parse(text)):
            if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.List)):
                continue
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            words = [e.value for e in node.args[0].elts if isinstance(e, ast.Constant)]
            if called in asks and (words[:1] == ["config"] or words[:1] == ["remote"] and words[1:2] != ["set-head"]):
                found.append(f"{path.relative_to(root)}:{node.lineno}")
    assert found == []
