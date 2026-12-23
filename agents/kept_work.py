"""What cleanup keeps for :data:`KEEP_DAYS` days before it removes a
session's worktree (auto-4c4yy, decided 2026-12-23).

* **Commits** that are on no base, or that git can't answer for, get a ref in
  the managed clone: ``refs/kept/<session>/<repo>/<stamp>-<id>``. Every session
  with a worktree of that repository can read its objects already, so this shows
  nobody anything new.
* **Files** nobody added to git (and, when the removal is forced, changed ones)
  go into an archive in the ``kept_work`` store: this machine only, readable by
  the dashboard's user only, never in a backup and never in git, where every such
  session could read them. A file nobody added is often a secret.

The session wrote those files, so nothing about them is trusted: names come
from git with ``-z``, a link is stored as a link, and only plain files inside
the worktree are opened.

Everything is written and read back before the caller removes anything. To get
something back: ``graph worktree kept``. By hand: ``tar -xzf`` the archive, and
``git branch <name> refs/kept/...`` in the clone.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from tools.data_paths import resolve_store

logger = logging.getLogger(__name__)

KEEP_DAYS = 30
FILE_MAX_BYTES = 50 * 1024 ** 2
ARCHIVE_MAX_BYTES = 500 * 1024 ** 2
TOTAL_MAX_BYTES = 20 * 1024 ** 3
#: Forced removals (finished agent runs, jobs) come many times a day: they may
#: fill this much of it, so ordinary ones always find room.
FORCED_MAX_BYTES = TOTAL_MAX_BYTES // 2
REFS = "refs/kept"
_STAMP = "%Y%m%dT%H%M%SZ"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ARCHIVE = re.compile(r"(?P<repo>.+)-(?P<stamp>\d{8}T\d{6}Z)(?P<forced>\.forced)?\.tar\.gz")
_REF = re.compile(re.escape(REFS) + r"/(?P<session>[^/]+)/(?P<repo>[^/]+)/(?P<stamp>\d{8}T\d{6}Z)-[0-9a-f]+")


class CannotKeep(RuntimeError):
    """Something would be lost with the worktree and could not be kept."""


@dataclass
class Kept:
    refs: list[str] = field(default_factory=list)
    archive: Path | None = None
    #: What was not kept, and why: only a forced removal goes on with any.
    left_out: list[str] = field(default_factory=list)
    #: Settings files git ignores, which go with the worktree: named in the log.
    ignored_env: list[str] = field(default_factory=list)


def _git(args, cwd, timeout=60):
    from agents.workspace_manager import _git_output

    return _git_output(args, cwd, timeout=timeout)


def _keep_commits(worktree: Path, clone: Path, prefix: str, stamp: str, branch: str) -> list[str]:
    from agents.workspace_manager import _worktree_has_commits_ahead_of_base

    refs = []
    for name in ("HEAD", f"refs/heads/{branch}"):
        rc, _, _ = (0, "", "") if name == "HEAD" else _git(["show-ref", "--verify", "--quiet", name], worktree)
        if rc == 1:                 # git's own "no such ref"
            continue
        sha = _git(["rev-parse", "--verify", name], worktree)[1].strip() if rc == 0 else ""
        if not sha:
            raise CannotKeep(f"{name} could not be read")
        ref = f"{prefix}/{stamp}-{sha[:12]}"
        if ref in refs or not _worktree_has_commits_ahead_of_base(worktree, sha):
            continue
        rc, _, err = _git(["update-ref", ref, sha], clone)
        if rc != 0 or _git(["rev-parse", "--verify", ref], clone)[1].strip() != sha:
            raise CannotKeep(f"no ref for {sha[:12]}: {err.strip()}")
        refs.append(ref)
    return refs


def _files(worktree: Path, changed: bool) -> list[str]:
    lists = [["ls-files", "-z", "--others", "--exclude-standard"]]
    if changed:
        lists.append(["diff", "--name-only", "-z", "--no-renames", "HEAD"])
    return _names(worktree, *lists)


def _names(worktree: Path, *lists: list[str]) -> list[str]:
    from agents.workspace_manager import _git_output_bytes

    names: dict[str, None] = {}
    for args in lists:
        # Bytes: a session may have named a file anything.
        rc, out, err = _git_output_bytes(args, worktree, timeout=60)
        if rc != 0:
            raise CannotKeep(f"git could not list its files: {os.fsdecode(err).strip()}")
        names.update(dict.fromkeys(os.fsdecode(n) for n in out.split(b"\0") if n))
    return list(names)


def _plan(worktree: Path, names: list[str]) -> tuple[list[tuple[str, int]], list[str]]:
    """What to archive as ``(name, size)``, and what can't be: a repository
    inside the worktree, a file over a limit, a path that leaves the worktree."""
    root = worktree.resolve()
    take, left, total = [], [], 0
    for name in names:
        path = worktree / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue                # deleted: a tracked file, still in its commit
        except OSError as exc:
            left.append(f"{name}: {exc.strerror}")
            continue
        if name.endswith("/") or stat.S_ISDIR(info.st_mode):
            left.append(f"{name}: a repository of its own")
        elif not path.parent.resolve().is_relative_to(root):
            left.append(f"{name}: outside the worktree")
        elif stat.S_ISLNK(info.st_mode):
            take.append((name, 0))
        elif not stat.S_ISREG(info.st_mode):
            continue                # a pipe, socket or device holds nothing to keep
        elif info.st_size > FILE_MAX_BYTES or total + info.st_size > ARCHIVE_MAX_BYTES:
            left.append(f"{name}: {info.st_size} bytes, over the limit")
        else:
            take.append((name, info.st_size))
            total += info.st_size
    return take, left


def _add(tar: tarfile.TarFile, worktree: Path, name: str) -> None:
    path = worktree / name
    member = tarfile.TarInfo(name)
    if path.is_symlink():
        member.type, member.linkname = tarfile.SYMTYPE, os.readlink(path)
        tar.addfile(member)
        return
    # Never a link swapped in since, and never a wait on a pipe.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > FILE_MAX_BYTES:
            raise CannotKeep(f"{name} changed while it was being kept")
        member.size, member.mode, member.mtime = info.st_size, info.st_mode & 0o777, int(info.st_mtime)
        tar.addfile(member, source)


def root() -> Path:
    return resolve_store("kept_work")


def _archives() -> list[Path]:
    return [p for p in root().glob("*/*.tar.gz") if _ARCHIVE.fullmatch(p.name)] if root().is_dir() else []


def _write_archive(worktree: Path, folder: Path, name: str, take: list[tuple[str, int]]) -> Path:
    sizes = [(p.stat().st_size, bool(_ARCHIVE.fullmatch(p.name)["forced"])) for p in _archives()]
    limits = [("the archives hold", sum(n for n, _f in sizes), TOTAL_MAX_BYTES)]
    if _ARCHIVE.fullmatch(name)["forced"]:
        limits.append(("those of forced removals hold", sum(n for n, f in sizes if f), FORCED_MAX_BYTES))
    for what, held, limit in limits:
        if held + sum(size for _n, size in take) > limit:
            raise CannotKeep(f"{what} {held} bytes, the limit is {limit}")
    for directory in (root(), folder):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
    part, whole = folder / f".{name}.part", folder / name
    part.unlink(missing_ok=True)
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as out:
            with tarfile.open(fileobj=out, mode="w:gz", compresslevel=1) as tar:
                for item, _size in take:
                    _add(tar, worktree, item)
            out.flush()
            os.fsync(out.fileno())
        with tarfile.open(part, "r:gz") as tar:      # reads it to its end
            if [m.name for m in tar] != [item for item, _size in take]:
                raise CannotKeep("the archive did not read back whole")
        os.rename(part, whole)
    except (OSError, tarfile.TarError) as exc:
        raise CannotKeep(f"the archive could not be written: {exc}") from exc
    finally:
        part.unlink(missing_ok=True)
    return whole


def keep(worktree: Path, clone: Path, session: str, repo: str, branch: str, *, forced: bool,
         now: float | None = None) -> Kept:
    """Keep what would go with *worktree*. Raises :class:`CannotKeep` when
    something can't be kept, unless *forced*: that keeps what it can, commits
    first since they need no space, and logs the rest."""
    if not _NAME.fullmatch(session) or not _NAME.fullmatch(repo):
        raise CannotKeep(f"{session}/{repo} is no name to keep it under")
    stamp = time.strftime(_STAMP, time.gmtime(now))
    kept = Kept()

    def attempt(step):
        try:
            step()
        except CannotKeep as exc:
            if not forced:
                raise
            kept.left_out.append(str(exc))

    def commits():
        kept.refs = _keep_commits(worktree, clone, f"{REFS}/{session}/{repo}", stamp, branch)

    def files():
        take, left = _plan(worktree, _files(worktree, changed=forced))
        if left and not forced:
            raise CannotKeep("; ".join(left[:5]) + (f" and {len(left) - 5} more" if len(left) > 5 else ""))
        kept.left_out += left
        if take:
            kept.archive = _write_archive(worktree, root() / session, f"{repo}-{stamp}{'.forced' if forced else ''}.tar.gz", take)

    attempt(commits)
    attempt(files)
    try:
        kept.ignored_env = _names(worktree, ["ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                                             "--", ":(glob)**/.env*", ":(exclude,glob)**/node_modules/**"])
    except CannotKeep:
        pass                        # only for the log
    if kept.ignored_env:
        logger.info("workspace cleanup: %s goes with settings files git ignores, not kept: %s", worktree,
                    ", ".join(repr(n) for n in kept.ignored_env[:20]))
    if kept.refs or kept.archive:
        logger.info("workspace cleanup: kept %s for %d days: %s", worktree, KEEP_DAYS,
                    ", ".join([*kept.refs, *([str(kept.archive)] if kept.archive else [])]))
    if kept.left_out:
        logger.error("workspace cleanup: removing %s by force WITHOUT keeping: %s", worktree,
                     "; ".join(kept.left_out))
    return kept


def _clones(repos_dir: Path | None = None) -> list[Path]:
    from agents.workspace_manager import REPOS_DIR

    base, found = repos_dir or REPOS_DIR, []
    for folder, below, _files in os.walk(base):
        # local/<org>/<id>.git, <host>/<owner>/<name>.git or a mirrored path;
        # never into a clone, which may hold a whole checkout.
        found += [Path(folder) / name for name in below if name.endswith(".git")]
        below[:] = [name for name in below if not name.endswith(".git")]
    return sorted(found)


def _refs(clone: Path, session: str = "") -> list[str]:
    rc, out, err = _git(["for-each-ref", "--format=%(refname)", f"{REFS}/{session}".rstrip("/")], clone)
    if rc != 0:
        logger.warning("workspace cleanup: kept refs of %s could not be read: %s", clone, err.strip())
        return []
    return [line for line in out.splitlines() if _REF.fullmatch(line)]


def _old(stamp: str, now: float) -> bool:
    import calendar

    return now - calendar.timegm(time.strptime(stamp, _STAMP)) > KEEP_DAYS * 86400


def expire(*, now: float | None = None, repos_dir: Path | None = None) -> dict[str, int]:
    """Remove what is older than :data:`KEEP_DAYS` days: the archives here and
    the refs this module wrote. Counts, for the log."""
    now = time.time() if now is None else now
    counts = {"held": 0, "removed": 0, "bytes": 0}
    for path in _archives():
        if _old(_ARCHIVE.fullmatch(path.name)["stamp"], now):
            path.unlink(missing_ok=True)
            counts["removed"] += 1
            try:
                path.parent.rmdir()
            except OSError:
                pass                # others of that session
        else:
            counts["held"] += 1
            counts["bytes"] += path.stat().st_size
    for clone in _clones(repos_dir):
        for ref in _refs(clone):
            if _old(_REF.fullmatch(ref)["stamp"], now) and _git(["update-ref", "-d", ref], clone)[0] == 0:
                counts["removed"] += 1
            else:
                counts["held"] += 1
    if counts["held"] or counts["removed"]:
        logger.info("workspace cleanup: keeps %(held)d (%(bytes)d bytes of archives), removed %(removed)d "
                    "that were too old", counts)
    return counts


_expired_at: float | None = None


def expire_daily() -> None:
    """:func:`expire` at the first call and then once a day: the cleanup pass
    that calls it runs every few minutes, and this asks every clone."""
    global _expired_at
    if _expired_at is None or time.monotonic() - _expired_at >= 86400:
        _expired_at = time.monotonic()
        expire()


# ── getting it back (graph worktree kept) ───────────────────────────────────


def listing(session: str = "", *, repos_dir: Path | None = None) -> list[dict]:
    """What is kept, of *session* or of all, oldest first."""
    found = [{"session": p.parent.name, "repo": m["repo"], "stamp": m["stamp"], "archive": p,
              "bytes": p.stat().st_size}
             for p in _archives() if (m := _ARCHIVE.fullmatch(p.name)) and session in ("", p.parent.name)]
    for clone in _clones(repos_dir):
        for ref in _refs(clone, session):
            m = _REF.fullmatch(ref)
            found.append({"session": m["session"], "repo": m["repo"], "stamp": m["stamp"], "ref": ref,
                          "clone": clone})
    return sorted(found, key=lambda row: (row["stamp"], row["session"]))


def unpack(session: str, target: Path, *, repos_dir: Path | None = None) -> list[str]:
    """Write everything kept of *session* into the new folder *target*: each
    archive's files, and each ref's commits as a git bundle. A link that leads
    out of *target* isn't made. Returns lines that say what was written."""
    rows = listing(session, repos_dir=repos_dir) if session else []
    if not rows:
        raise CannotKeep(f"nothing is kept of {session or 'no session'}")
    target.mkdir(mode=0o700, parents=True)      # never into something that exists
    said = []
    for row in rows:
        name = f"{row['repo']}-{row['stamp']}"
        if "archive" in row:
            skipped = []

            def safe(member, path):
                try:
                    return tarfile.data_filter(member, path)
                except tarfile.FilterError:
                    skipped.append(member.name)
                    return None

            with tarfile.open(row["archive"], "r:gz") as tar:
                tar.extractall(target / name, filter=safe)
            said.append(f"{target / name}/: the files" + (f"; not made: {', '.join(skipped)}" if skipped else ""))
        else:
            bundle = target / f"{name}-{row['ref'].rsplit('-', 1)[1]}.bundle"
            from agents.workspace_manager import _repo_integration_base_ref

            # What the base has is left out, unless that leaves nothing.
            create = ["bundle", "create", str(bundle.resolve()), row["ref"]]
            rc, _, err = _git([*create, "--not", _repo_integration_base_ref(row["clone"])], row["clone"], timeout=600)
            if rc != 0:
                rc, _, err = _git(create, row["clone"], timeout=600)
            if rc != 0:
                raise CannotKeep(f"{row['ref']} could not be written: {err.strip()}")
            said.append(f"{bundle}: commits; in a checkout of it: git fetch {bundle} {row['ref']}:refs/heads/kept")
    return said
