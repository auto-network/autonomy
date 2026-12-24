"""Git on a copy of a repository that a session can write.

:func:`run` runs git with a configuration of ours. The copy supplies objects,
refs and the state of its worktrees; its config, hooks and attributes file
aren't read, and a filter named in a tracked ``.gitattributes`` runs only if
the operator's own configuration defines it.

The caller names the copy, from our own record. A worktree is accepted when
its entry in that copy names this very worktree. A copy with links where git
reads or writes, or with borrowed objects, is refused (:class:`RefusedCopy`)
before git starts.

These checks look at the copy before git runs. They don't hold it still while
git runs.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

#: Ambient variables that would point git at another repository.
_AMBIENT = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_NAMESPACE",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX")

#: What the copy lends to our common directory. A link to a file that doesn't
#: exist yet is right: git then creates it in the copy.
_LENT = ("objects", "refs", "packed-refs", "logs", "worktrees", "shallow")

_FLAGS = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
          "-c", "core.alternateRefsCommand=", "-c", "protocol.ext.allow=never")

_CONFIG = """[core]
\trepositoryformatversion = {version}
\tbare = {bare}
\tlogAllRefUpdates = always
[gc]
\tauto = 0
[maintenance]
\tauto = false
[submodule]
\trecurse = false
[fetch]
\trecurseSubmodules = false
[diff]
\tignoreSubmodules = all
"""


class RefusedCopy(Exception):
    """This copy isn't one we run git on. Nothing was run and nothing changed."""


def _refuse(what: str) -> RefusedCopy:
    return RefusedCopy(f"This workspace's copy of the code was changed in a way we don't use: {what}")


def _no_link(path: str) -> os.stat_result | None:
    """*path*'s own state, None when it isn't there; refused when a link."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(found.st_mode):
        raise _refuse(f"{path} is a link")
    return found


def _no_links_below(path: str) -> None:
    found = _no_link(path)
    if found is None or not stat.S_ISDIR(found.st_mode):
        return
    folders = [path]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if entry.is_symlink():
                    raise _refuse(f"{entry.path} is a link")
                if entry.is_dir(follow_symlinks=False):
                    folders.append(entry.path)


def _line(path: str) -> str:
    """The one line of a small file of git's."""
    found = _no_link(path)
    if found is None or not stat.S_ISREG(found.st_mode) or found.st_size > 8192:
        raise _refuse(f"{path} isn't a file of git's")
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        return fh.read().strip()


def git_folder(copy: str | Path) -> str:
    """The git folder of *copy*: its ``.git``, or itself when bare."""
    copy = os.path.realpath(copy)
    inner = os.path.join(copy, ".git")
    found = _no_link(inner)
    folder = copy if found is None else inner
    if (found is not None and not stat.S_ISDIR(found.st_mode)) or not all(
            os.path.lexists(os.path.join(folder, name)) for name in ("HEAD", "objects")):
        raise _refuse(f"{copy} isn't a repository of its own")
    return folder


def _entry(folder: str, work_tree: str) -> str:
    """*work_tree*'s own folder inside the copy at *folder*."""
    if os.path.join(work_tree, ".git") == folder:
        return folder
    pointer = _line(os.path.join(work_tree, ".git"))
    name = os.path.basename(pointer)
    entry = os.path.join(folder, "worktrees", name)
    _no_link(os.path.join(folder, "worktrees"))
    if (not pointer.startswith("gitdir: ") or name in ("", ".", "..")
            or os.path.realpath(pointer[len("gitdir: "):]) != entry):
        raise _refuse(f"{work_tree} belongs to another copy")
    _no_links_below(entry)
    back = _line(os.path.join(entry, "gitdir"))
    if (os.path.basename(back) != ".git"
            or os.path.realpath(os.path.dirname(back)) != work_tree):
        raise _refuse(f"{entry} belongs to another worktree")
    # git finds the refs by this file, whatever GIT_COMMON_DIR says.
    if _line(os.path.join(entry, "commondir")) != "../..":
        raise _refuse(f"{entry} names another repository")
    return entry


def _look(folder: str) -> None:
    """Refuses a copy whose stores lead out of it."""
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_symlink() and entry.name != "hooks":
                raise _refuse(f"{entry.path} is a link")
    if os.path.lexists(os.path.join(folder, "commondir")):
        raise _refuse(f"{folder} names another repository")
    for name in ("refs", "logs", "objects"):
        _no_links_below(os.path.join(folder, name))
    for name in ("alternates", "http-alternates"):
        if os.path.lexists(os.path.join(folder, "objects", "info", name)):
            raise _refuse("it borrows objects of another repository")


def _sha256(folder: str) -> bool:
    config = os.path.join(folder, "config")
    found = _no_link(config)
    if found is None or not stat.S_ISREG(found.st_mode):
        return False
    with open(config, encoding="utf-8", errors="replace") as fh:
        return bool(re.search(r"(?im)^\s*objectformat\s*=\s*sha256\s*$", fh.read()))


def _quoted(value: str) -> str:
    if any(c in value for c in "\n\0"):
        raise ValueError("a git setting is one line")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _env(env: dict | None) -> dict:
    out = dict(env) if env is not None else {k: v for k, v in os.environ.items() if k not in _AMBIENT}
    out.update(GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1")
    out.setdefault("GIT_TERMINAL_PROMPT", "0")
    return out


@contextmanager
def _ours(folder: str, *, bare: bool, origin: str | None):
    """A common directory with our config that lends the copy's stores."""
    _look(folder)
    for name in ("logs", "worktrees"):  # git makes no folder through a link to none
        os.makedirs(os.path.join(folder, name), exist_ok=True)
    sha256 = _sha256(folder)
    config = _CONFIG.format(version=int(sha256), bare=str(bare).lower())
    if sha256:
        config += "[extensions]\n\tobjectFormat = sha256\n"
    if origin is not None:
        config += (f'[remote "origin"]\n\turl = {_quoted(origin)}\n'
                   "\tfetch = +refs/heads/*:refs/remotes/origin/*\n")
    with tempfile.TemporaryDirectory(prefix="autonomy-git-") as ours:
        Path(ours, "config").write_text(config, encoding="utf-8")
        Path(ours, "HEAD").write_text("ref: refs/heads/autonomy-no-branch\n", encoding="utf-8")
        for name in _LENT:
            os.symlink(os.path.join(folder, name), os.path.join(ours, name))
        yield ours


def _command(args) -> list[str]:
    """*args* with the options that keep git out of nested repositories."""
    args = [str(a) for a in args]
    at = 0
    while at < len(args) and args[at] == "-c":
        at += 2
    sub, rest = args[at] if at < len(args) else "", args[at + 1:]
    if sub == "config":
        raise ValueError("a copy's settings are read and written with read_setting and write_setting")
    extra = []
    if sub in ("status", "diff", "diff-index", "diff-files", "diff-tree", "log", "show"):
        extra = ["--ignore-submodules=all"]
    elif sub in ("checkout", "switch"):
        extra = ["-q"]  # without it git ends by listing what differs, nested repositories too
    return ["git", *args[:at], *_FLAGS, sub, *extra, *rest]


@contextmanager
def prepared(args, *, copy: str | Path, work_tree: str | Path | None = None,
             origin: str | None = None, env: dict | None = None):
    """``(argv, env, cwd)`` for one git command, good while the context lasts.

    *copy* is the repository, from our own record. *work_tree* is one of its
    worktrees; without it the command has none. *origin* is the address that
    ``origin`` stands for, from our own record too."""
    folder = git_folder(copy)
    if work_tree is not None:
        work_tree = os.path.realpath(work_tree)
    entry = folder if work_tree is None else _entry(folder, work_tree)
    with _ours(folder, bare=work_tree is None, origin=origin) as ours:
        call = _env(env)
        call.update(GIT_COMMON_DIR=ours, GIT_DIR=entry)
        if work_tree is not None:
            call["GIT_WORK_TREE"] = work_tree
        yield _command(args), call, work_tree or folder


def run(args, *, copy: str | Path, work_tree: str | Path | None = None, origin: str | None = None,
        env: dict | None = None, text: bool = True, **more) -> subprocess.CompletedProcess:
    """One git command on a copy, see :func:`prepared`."""
    more.setdefault("capture_output", True)
    with prepared(args, copy=copy, work_tree=work_tree, origin=origin, env=env) as (argv, call, cwd):
        return subprocess.run(argv, env=call, cwd=cwd, text=text, **more)


def add_worktree(copy: str | Path, work_tree: str | Path, ref: str, *, new_branch: str | None = None,
                 options=(), timeout: float | None = None) -> None:
    """A new worktree of *copy* at *ref*, on *new_branch* when given. *options*
    go to git before the command. Raises CalledProcessError when git fails."""
    if ref == "HEAD" or ref.startswith("-"):
        raise ValueError(f"name a branch or a commit, not {ref!r}")
    folder = git_folder(copy)
    work_tree = os.path.realpath(work_tree)
    branch = ["--no-track", "-b", new_branch] if new_branch else []
    with _ours(folder, bare=True, origin=None) as ours:
        call = _env(None)
        call["GIT_DIR"] = ours
        subprocess.run(_command([*options, "worktree", "add", "--no-checkout", *branch, work_tree, ref]),
                       env=call, cwd=folder, capture_output=True, text=True, check=True, timeout=timeout)
        # git chose the entry's name; it isn't always the folder's.
        pointer = os.path.join(work_tree, ".git")
        name = os.path.basename(_line(pointer))
    Path(pointer).write_text(f"gitdir: {os.path.join(folder, 'worktrees', name)}\n", encoding="utf-8")
    try:
        run([*options, "reset", "--hard", "--quiet"], copy=copy, work_tree=work_tree,
            check=True, timeout=timeout)
    except (subprocess.SubprocessError, RefusedCopy):
        run(["worktree", "remove", "--force", work_tree], copy=copy)
        raise


def _settings_file(copy, work_tree) -> str:
    folder = git_folder(copy)
    if work_tree is None:
        path = os.path.join(folder, "config")
    else:
        path = os.path.join(_entry(folder, os.path.realpath(work_tree)), "config.worktree")
    _no_link(path)
    _no_link(path + ".lock")
    return path


def _setting(args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "config", *args], env=_env(None), cwd="/", capture_output=True,
                          text=True, timeout=15)


def read_setting(copy: str | Path, key: str, *, work_tree: str | Path | None = None) -> str | None:
    """What the copy's own config says for *key*. A session can write it."""
    done = _setting(["--file", _settings_file(copy, work_tree), "--no-includes", "--get", key])
    return done.stdout.rstrip("\n") if done.returncode == 0 else None


def write_setting(copy: str | Path, key: str, value: str | None, *,
                  work_tree: str | Path | None = None) -> None:
    """Sets *key* for the git of whoever uses the copy; None takes it out."""
    path = _settings_file(copy, work_tree)
    done = _setting(["--file", path, "--unset-all", key] if value is None
                    else ["--file", path, "--replace-all", key, value])
    if done.returncode and not (value is None and done.returncode == 5):
        raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout, done.stderr)
