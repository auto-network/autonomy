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
import time
from contextlib import contextmanager
from pathlib import Path

#: Variables that would point git at another repository.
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
\tcommitGraph = false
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
        try:
            entries = os.scandir(folders.pop())
        except FileNotFoundError:  # a session works meanwhile; what is gone holds no link
            continue
        with entries:
            for entry in entries:
                if entry.is_symlink():
                    raise _refuse(f"{entry.path} is a link")
                if entry.is_dir(follow_symlinks=False):
                    folders.append(entry.path)


def file_text(path: str | Path, limit: int) -> str | None:
    """What the ordinary file *path* says. None when it is anything else or
    longer than *limit*: a link isn't followed, a pipe isn't waited for."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise
    except OSError:
        return None
    with open(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        found = fh.read(limit + 1)
    return None if len(found) > limit else os.fsdecode(found)


def line_of(path: str | Path) -> str:
    """The one line of a small file of git's; refused when it is anything else."""
    try:
        said = file_text(path, 8192)
    except FileNotFoundError:
        said = None
    if said is None:
        raise _refuse(f"{path} isn't a file of git's")
    return said.strip()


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


def check(copy: str | Path, *, every_object: bool = False) -> str:
    """The git folder of *copy* once it was looked through, see the top."""
    folder = git_folder(copy)
    _look(folder, every_object=every_object)
    return folder


def check_worktree(copy: str | Path, work_tree: str | Path) -> None:
    """Refuses *work_tree* unless it is a worktree of *copy*."""
    _entry(git_folder(copy), os.path.realpath(work_tree))


def _entry(folder: str, work_tree: str) -> str:
    """*work_tree*'s own folder inside the copy at *folder*."""
    if os.path.join(work_tree, ".git") == folder:
        return folder
    pointer = line_of(os.path.join(work_tree, ".git"))
    name = os.path.basename(pointer)
    entry = os.path.join(folder, "worktrees", name)
    _no_link(os.path.join(folder, "worktrees"))
    if (not pointer.startswith("gitdir: ") or name in ("", ".", "..")
            or os.path.realpath(pointer[len("gitdir: "):]) != entry):
        raise _refuse(f"{work_tree} belongs to another copy")
    _no_links_below(entry)
    back = line_of(os.path.join(entry, "gitdir"))
    if (os.path.basename(back) != ".git"
            or os.path.realpath(os.path.dirname(back)) != work_tree):
        raise _refuse(f"{entry} belongs to another worktree")
    # git finds the refs by this file, whatever GIT_COMMON_DIR says.
    if line_of(os.path.join(entry, "commondir")) != "../..":
        raise _refuse(f"{entry} names another repository")
    return entry


def _no_links_in(path: str, but: tuple[str, ...] = ()) -> None:
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_symlink() and entry.name not in but:
                raise _refuse(f"{entry.path} is a link")


#: Commands that only read. For them a look counts for a second: a page asks
#: hundreds of questions about one copy. Whatever isn't here counts as writing.
_READS = frozenset(("status", "diff", "diff-files", "diff-index", "diff-tree", "log", "show", "rev-parse",
                    "rev-list", "merge-base", "for-each-ref", "show-ref", "cat-file", "ls-files", "ls-tree",
                    "cherry"))
_LOOK_COUNTS_S = 1.0
_looked: dict[str, float] = {}


def _only_reads(sub: str, rest: list[str]) -> bool:
    if sub == "symbolic-ref":  # with a second name it sets one
        return "-d" not in rest and "--delete" not in rest and sum(not a.startswith("-") for a in rest) == 1
    return sub in _READS or (sub, rest) == ("branch", ["--show-current"])


def _look(folder: str, *, every_object: bool, remembered: bool = False) -> None:
    """Refuses a copy whose stores lead out of it. There can be a hundred
    thousand loose objects: each is looked at only when *every_object*, which
    is for content that leaves the copy. The way through refs and logs takes
    longest: with *remembered* one of the last second is enough."""
    _no_links_in(folder, but=("hooks",))
    _no_links_in(os.path.join(folder, "objects"))
    if os.path.lexists(os.path.join(folder, "commondir")):
        raise _refuse(f"{folder} names another repository")
    for name in ("alternates", "http-alternates"):
        if os.path.lexists(os.path.join(folder, "objects", "info", name)):
            raise _refuse("it borrows objects of another repository")
    if remembered and 0 <= time.monotonic() - _looked.get(folder, float("-inf")) < _LOOK_COUNTS_S:
        return
    for name in ("refs", "logs", "info", *(("objects",) if every_object else ("objects/pack", "objects/info"))):
        _no_links_below(os.path.join(folder, name))
    _looked[folder] = time.monotonic()


def _sha256(folder: str) -> bool:
    try:
        said = file_text(os.path.join(folder, "config"), 1_000_000)
    except FileNotFoundError:
        said = None
    return bool(re.search(r"(?im)^\s*objectformat\s*=\s*sha256\s*$", said or ""))


def _quoted(value: str) -> str:
    if any(c in value for c in "\n\0"):
        raise ValueError("a git setting is one line")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _env(env: dict | None) -> dict:
    out = {k: v for k, v in (os.environ if env is None else env).items() if k not in _AMBIENT}
    out.update(GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1")
    out.setdefault("GIT_TERMINAL_PROMPT", "0")
    return out


@contextmanager
def _ours(folder: str, *, bare: bool, origin: str | None = None, whole: bool = False,
          every_object: bool = False, remembered: bool = False):
    """A common directory with our config that lends the copy's stores."""
    _look(folder, every_object=every_object, remembered=remembered)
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
            if whole and name == "shallow":
                continue
            os.symlink(os.path.join(folder, name), os.path.join(ours, name))
        os.mkdir(os.path.join(ours, "info"))  # the names git is to ignore, and not its attributes
        os.symlink(os.path.join(folder, "info", "exclude"), os.path.join(ours, "info", "exclude"))
        yield ours


def _parts(args) -> tuple[list[str], str, list[str]]:
    """``(options before it, the command, its arguments)``."""
    args = [str(a) for a in args]
    at = 0
    while at < len(args) and args[at] == "-c":
        at += 2
    return args[:at], args[at] if at < len(args) else "", args[at + 1:]


def _command(args) -> list[str]:
    """*args* with the options that keep git out of nested repositories."""
    before, sub, rest = _parts(args)
    if sub == "config" or (sub == "remote" and rest[:1] != ["set-head"]):
        raise ValueError("a copy's settings are read and written with read_setting and write_setting")
    extra = []
    if sub in ("status", "diff", "diff-index", "diff-files", "diff-tree", "log", "show"):
        extra = ["--ignore-submodules=all"]
    elif sub in ("checkout", "switch"):
        extra = ["-q"]  # without it git ends by listing what differs, nested repositories too
    return ["git", *before, *_FLAGS, sub, *extra, *rest]


@contextmanager
def prepared(args, *, copy: str | Path, work_tree: str | Path | None = None,
             origin: str | None = None, whole: bool = False, env: dict | None = None):
    """``(argv, env, cwd)`` for one git command, good while the context lasts.

    *copy* is the repository, from our own record. *work_tree* is one of its
    worktrees; without it the command has none. *origin* is the address that
    ``origin`` stands for, from our own record too. With *whole* a history that
    the copy ends early (``shallow``) is an error, not the end."""
    folder = git_folder(copy)
    if work_tree is not None:
        work_tree = os.path.realpath(work_tree)
    entry = folder if work_tree is None else _entry(folder, work_tree)
    _, sub, rest = _parts(args)
    reads = _only_reads(sub, rest)
    with _ours(folder, bare=work_tree is None, origin=origin, whole=whole,
               every_object=sub in ("push", "bundle"), remembered=reads) as ours:
        call = _env(env)
        if reads:  # writes nothing by the way, and is never in a session's way
            call["GIT_OPTIONAL_LOCKS"] = "0"
        call.update(GIT_COMMON_DIR=ours, GIT_DIR=entry)
        if work_tree is not None:
            call["GIT_WORK_TREE"] = work_tree
        yield _command(args), call, work_tree or folder


def run(args, *, copy: str | Path, work_tree: str | Path | None = None, origin: str | None = None,
        whole: bool = False, env: dict | None = None, text: bool = True, **more) -> subprocess.CompletedProcess:
    """One git command on a copy, see :func:`prepared`."""
    more.setdefault("capture_output", True)
    with prepared(args, copy=copy, work_tree=work_tree, origin=origin, whole=whole, env=env) as (argv, call, cwd):
        return subprocess.run(argv, env=call, cwd=cwd, text=text, **more)


@contextmanager
def lent(copy: str | Path, *, head: str | None = None):
    """A repository that shows *copy*'s objects and refs under our config, for
    another git to fetch from or to serve. Good while the context lasts. Its
    HEAD isn't the copy's: it is the commit *head*, or none."""
    if head is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        raise ValueError(f"not a commit: {head!r}")
    with _ours(git_folder(copy), bare=True, every_object=True) as ours:
        if head is not None:
            Path(ours, "HEAD").write_text(head + "\n", encoding="utf-8")
        yield ours


def add_worktree(copy: str | Path, work_tree: str | Path, ref: str, *, new_branch: str | None = None,
                 detach: bool = False, options=(), timeout: float | None = None) -> None:
    """A new worktree of *copy* at *ref*: on *new_branch*, detached, or on the
    branch *ref* itself. *options* go to git before the command. Raises
    CalledProcessError when git fails."""
    if ref == "HEAD" or ref.startswith("-"):
        raise ValueError(f"name a branch or a commit, not {ref!r}")
    folder = git_folder(copy)
    work_tree = os.path.realpath(work_tree)
    branch = ["--no-track", "-b", new_branch] if new_branch else ["--detach"] if detach else []
    with _ours(folder, bare=True) as ours:
        call = _env(None)
        call["GIT_DIR"] = ours
        subprocess.run(_command([*options, "worktree", "add", "--no-checkout", *branch, work_tree, ref]),
                       env=call, cwd=folder, capture_output=True, text=True, check=True, timeout=timeout)
        # git chose the entry's name; it isn't always the folder's.
        pointer = os.path.join(work_tree, ".git")
        name = os.path.basename(line_of(pointer))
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
    elif os.path.realpath(work_tree) == os.path.realpath(copy):
        path = os.path.join(folder, "config.worktree")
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
