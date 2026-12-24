"""The sessions' code in a copy of a node: one git bundle per repository, with
every branch and every commit a session's working folder stands on
(tools/portability.py).

A commit nobody pushed exists on this computer only. Files a session never
committed are not in it.

A clone's settings are a session's to write, and git starts programs they name:
hooks, filters, the ssh of a fetch. So git never reads them. It works in a folder
of ours with settings of ours, and borrows only the clone's objects; the
branches are read here, as text. It runs as the clone's owner, never as root,
may fetch nothing, and what can't be bundled that way is named and left out. Of
the settings only the original's address goes into the copy, without a sign-in.

Every start of a session fetches from the original, so a clone made anew has to
know it. Autonomy keeps a clone of its own code as well: a new computer makes
that one from its own, and it is only in the copy for commits somebody added.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator
from urllib.parse import urlsplit, urlunsplit

#: The folders of the volume that hold clones (agents/workspace_manager.py).
HOMES = ("repos", "workspace-repos")
#: Where the bundles stand in a copy. Never a name of the app's own.
BUNDLES = "code-bundles"
#: The data folder as the clones name it inside the app's containers.
APP_DATA = "/app/data"
LONGEST_S = 1800
#: Where Autonomy keeps the clone of its own code (managed_clone_path of the
#: folder it runs from), and where a person's commits in it come back.
OWN_CODE = f"repos/local/{str(Path(__file__).resolve().parents[1]).strip('/')}.git"
BESIDE = "repos/local/autonomy-from-copy{}.git"
#: The clone of a repository that lies in the volume itself, by its place.
_LOCAL = re.compile(r"repos/local/([a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*)[.]git", re.I)
#: Commits no branch leads to, where a session's folder stands: kept under these.
KEPT = "refs/kept/"
ORIGINS = "refs/remotes/origin/"
HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
#: What git itself allows as a name, less what nobody uses.
REF = re.compile(r"refs(?:/(?![.])(?:(?![.]{2}|@[{])[^\x00-\x20\x7f~^:?*\[\\/])+(?<![.])(?<![.]lock))+")
LARGEST = 64 * 1024 * 1024


#: A copy has a gigabyte of memory in all (plugins/backup/node_run.py).
THRIFT = [word for setting in ("pack.threads=1", "pack.windowMemory=64m", "pack.deltaCacheSize=32m",
                               "core.bigFileThreshold=32m") for word in ("-c", setting)]


class NoBundle(RuntimeError):
    pass


def _git(at: Path, *args: str, owner: os.stat_result | None = None, stdout=subprocess.PIPE, said: str = "",
         bare: Path | None = None, may_fetch: str = "", timeout: float = LONGEST_S) -> str:
    """Run git in *at*, a folder of ours. *bare*: the git folder, never looked
    for. *may_fetch*: the way it may fetch, a bundle being a "file"."""
    as_owner = {}
    if os.geteuid() == 0:
        owner = owner or at.stat()
        if owner.st_uid:
            as_owner = {"user": owner.st_uid, "group": owner.st_gid, "extra_groups": []}
    done = subprocess.run(
        ["git", "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
         "-c", "gc.auto=0", *THRIFT, *args],
        cwd=at, input=said.encode("utf-8", "surrogateescape"), stdout=stdout, stderr=subprocess.PIPE, timeout=timeout,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "LC_ALL": "C.UTF-8",
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
             "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": may_fetch, "GIT_NO_REPLACE_OBJECTS": "1",
             **({"GIT_DIR": str(bare)} if bare else {})},
        **as_owner)
    if done.returncode:
        raise NoBundle(done.stderr.decode("utf-8", "replace").strip()[-200:] or f"git ended with {done.returncode}")
    return (done.stdout or b"").decode("utf-8", "surrogateescape").strip() if stdout == subprocess.PIPE else ""


def clones(volume: Path) -> list[Path]:
    """Every clone in the volume, its folder relative to it."""
    found = []
    for home in HOMES:
        for base, dirs, _files in os.walk(volume / home):
            here = Path(base)
            if (here / ".git" / "objects").is_dir() or ((here / "objects").is_dir() and (here / "HEAD").is_file()):
                found.append(here.relative_to(volume))
                dirs[:] = []
    return sorted(found)


def address(url: str) -> str | None:
    """The original's address without a sign-in in it; None when it names a
    place on the old computer."""
    if "://" not in url:
        return url if "@" in url.split(":", 1)[0] and ":" in url and not url.startswith("/") else None   # git@host:path
    parts = urlsplit(url)
    if parts.scheme == "file" or not parts.hostname:
        return None
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    if parts.scheme == "ssh" and parts.username:
        host = f"{parts.username}@{host}"               # a name there, not a secret
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def _text(path: Path) -> str:
    """A small file a session may have written; empty when it is none."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return ""
            if info.st_size > LARGEST:
                raise NoBundle(f"{path.name} is too large")
            return stream.read(LARGEST).decode("utf-8", "surrogateescape")
    except OSError:
        return ""


def _refs(git: Path) -> dict[str, str]:
    """The branches, tags and the rest of a git folder: name to commit."""
    if (git / "reftable").exists():
        raise NoBundle("its branches are kept in a way this copy can't read")
    found = {}
    for line in _text(git / "packed-refs").splitlines():
        commit, _, name = line.partition(" ")
        if HASH.fullmatch(commit) and REF.fullmatch(name):
            found[name] = commit
    for base, _dirs, files in os.walk(git / "refs"):
        for name in files:
            whole, commit = (Path(base) / name).relative_to(git).as_posix(), _text(Path(base) / name).strip()
            if REF.fullmatch(whole) and HASH.fullmatch(commit):
                found[whole] = commit
    return found


def _object_folders(volume: Path, git: Path) -> list[Path]:
    """Where the clone's objects lie, those it borrows itself included; only
    folders of the volume."""
    inside, found, todo = volume.resolve(), [], [git / "objects"]
    while todo:
        folder = todo.pop()
        real = folder.resolve()
        if inside not in real.parents or not real.is_dir() or "\n" in str(real) or str(real).startswith('"'):
            raise NoBundle("it borrows from a place outside the data folder")
        if real in found:
            continue
        found.append(real)
        if len(found) > 20:
            raise NoBundle("it borrows from too many places")
        for line in _text(real / "info" / "alternates").splitlines():
            if line and not line.startswith("#"):
                todo.append(volume / line[len(APP_DATA) + 1:] if line.startswith(APP_DATA + "/") else real / line)
    return found


@contextmanager
def _borrowed(volume: Path, clone: Path) -> Iterator[tuple[Path, dict[str, str]]]:
    """A git folder of ours that has the clone's objects and branches and
    nothing else of it, with the branches."""
    git = clone / ".git" if (clone / ".git").is_dir() else clone
    owner, refs, folders = clone.stat(), _refs(git), _object_folders(volume, git)
    heads = {entry.parent.name: _text(entry).strip() for entry in sorted((git / "worktrees").glob("*/HEAD"))}
    heads["HEAD"] = _text(git / "HEAD").strip()
    loose = {name: commit for name, commit in heads.items() if HASH.fullmatch(commit) and commit not in refs.values()}
    ours = Path(tempfile.mkdtemp(prefix="code-"))
    try:
        if os.geteuid() == 0:
            os.chown(ours, owner.st_uid, owner.st_gid)
        length = {len(commit) for commit in (*refs.values(), *loose.values())}
        if length:
            _git(ours, "init", "-q", "--bare", "--template=", f"--object-format={'sha256' if 64 in length else 'sha1'}", ".")
            (ours / "objects" / "info" / "alternates").write_bytes(b"".join(os.fsencode(f) + b"\n" for f in folders))
            shallow = [line for line in _text(git / "shallow").splitlines() if HASH.fullmatch(line)]
            if shallow:
                raise NoBundle("only a part of its history is here")

            def write() -> None:
                (ours / "packed-refs").write_text("# pack-refs with: \n" + "".join(
                    f"{commit} {name}\n" for name, commit in sorted(refs.items())), "utf-8", "surrogateescape")
            write()
            if loose:
                apart = set(_git(ours, "rev-list", "--ignore-missing", "--stdin", bare=ours, owner=owner,
                                 said="\n".join(dict.fromkeys(loose.values())) + "\n--not\n--all\n").split())
                for name, commit in loose.items():
                    if commit in apart and commit not in refs.values():
                        refs[KEPT + commit[:16]] = commit
                write()
        yield ours, refs
    finally:
        shutil.rmtree(ours, ignore_errors=True)


def original(path: str, url: str | None, here: set[str]) -> str | None:
    """Where the clone at *path* fetches from: a workspace's own repository in
    the volume by its place there, everything else by its address. *here*: the
    repositories in the volume."""
    if (local := _LOCAL.fullmatch(path)) and f"workspace-repos/{local[1]}" in here:
        return f"{APP_DATA}/workspace-repos/{local[1]}"
    return address(url) if url else None


def _persons(ours: Path, refs: dict[str, str], software: set[str], owner: os.stat_result) -> bool:
    """Whether the clone of Autonomy's own code has commits that aren't its."""
    theirs = {commit for name, commit in refs.items() if name.startswith(("refs/remotes/", "refs/dashboard/"))} | software
    return bool(_git(ours, "rev-list", "--max-count=1", "--ignore-missing", "--stdin", bare=ours, owner=owner,
                     said="\n".join([*dict.fromkeys(refs.values()), "--not", *sorted(theirs)]) + "\n"))


def bundle_all(volume: Path, scratch: Path, add: Callable[[Path, str], None]) -> list[dict]:
    """Bundle every clone, hand each bundle to *add* with its name in the copy,
    and say what there is: ``{path, bare, url, head, origin_head, bundle,
    bytes}``, or ``{path, why}`` for one that couldn't be bundled."""
    rows, all_of_them = [], clones(volume)
    here = {p.as_posix() for p in all_of_them}
    for number, relative in enumerate(all_of_them):
        clone, made = volume / relative, scratch / "code.bundle"
        git, row = clone / ".git" if (clone / ".git").is_dir() else clone, {"path": relative.as_posix()}
        try:
            owner = clone.stat()
            with _borrowed(volume, clone) as (ours, refs):
                if not refs:
                    if any((git / "objects").glob("[0-9a-f][0-9a-f]/*")) or any((git / "objects" / "pack").glob("*.pack")):
                        raise NoBundle("it has commits, but no branch that can be read")
                    continue                                # an empty one has nothing to lose
                stands = _text(git / "HEAD").strip()
                if row["path"] == OWN_CODE:
                    if not _persons(ours, refs, {stands} if HASH.fullmatch(stands) else set(), owner):
                        continue                            # a new computer has it
                    row["path"] = next(p for n in ("", *range(2, 999)) if (p := BESIDE.format(f"-{n}" if n else "")) not in here)
                    row["beside"] = True
                with made.open("wb") as stream:
                    _git(ours, "bundle", "create", "-", "--all", stdout=stream, bare=ours, owner=owner)
                try:                                        # one value out of one file: it includes no other and runs nothing
                    url = original(row["path"], _git(ours, "config", "--file", str((git / "config").resolve()), "--no-includes",
                                       "--get", "remote.origin.url", bare=ours, owner=owner), here)
                except NoBundle:
                    url = original(row["path"], None, here)
            head = stands.removeprefix("ref: ")
            leads = _text(git / "refs" / "remotes" / "origin" / "HEAD").strip().removeprefix("ref: ")
            row.update(bare=git == clone, url=url, head=head if head in refs else None,
                       origin_head=leads if leads in refs and leads.startswith(ORIGINS) else None,
                       bundle=f"{BUNDLES}/{number}.bundle", bytes=made.stat().st_size)
            add(made, row["bundle"])
        except (NoBundle, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            row = {"path": relative.as_posix(), "why": str(exc)[:200]}
        finally:
            made.unlink(missing_ok=True)
        rows.append(row)
    return rows


def check(rows: object, files: set[str]) -> None:
    """Refuse a list that would write anywhere but where clones lie."""
    if not isinstance(rows, list):
        raise NoBundle("invalid list of repositories")
    seen: set[str] = set()
    for row in rows:
        path = row.get("path") if isinstance(row, dict) else None
        pure = PurePosixPath(path) if isinstance(path, str) else None
        if pure is None or pure.as_posix() != path or ".." in pure.parts or len(pure.parts) < 2 \
                or pure.parts[0] not in HOMES or any(p.startswith(".") for p in pure.parts):
            raise NoBundle(f"a repository where none may be: {path!r}")
        if any(path == other or path.startswith(other + "/") or other.startswith(path + "/") for other in seen):
            raise NoBundle(f"a repository inside another: {path!r}")
        seen.add(path)
        if "bundle" in row and row["bundle"] not in files:
            raise NoBundle(f"the bundle of {path!r} is missing")


def unpack_all(volume: Path, rows: list[dict]) -> list[str]:
    """Make the clones anew from their bundles. A bundle that can't be
    unpacked stays where it is; returns what to say about those."""
    said = []
    for row in rows:
        if "bundle" not in row:
            continue
        bundle, clone = volume / row["bundle"], volume / row["path"]
        try:
            clone.mkdir(parents=True)
            _git(clone, "init", "-q", *(["--bare"] if row["bare"] else []), ".")
            _git(clone, "fetch", "-q", "--update-head-ok", "--no-write-fetch-head", str(bundle.resolve()), "+refs/*:refs/*",
                 may_fetch="file")
            _git(clone, "config", "core.logAllRefUpdates", "always")
            if row["url"]:
                _git(clone, "remote", "add", "origin", row["url"])
            leads = str(row.get("origin_head") or "")
            if leads.startswith(ORIGINS) and REF.fullmatch(leads):
                _git(clone, "symbolic-ref", ORIGINS + "HEAD", leads)
            head = row["head"] if str(row["head"]).startswith("refs/heads/") else None
            if head:
                _git(clone, "symbolic-ref", "HEAD", head)
                if not row["bare"]:
                    _git(clone, "reset", "-q", "--hard")
            bundle.unlink()
            if row.get("beside"):
                said.append(f"Commits of yours in Autonomy's own code are in {row['path']}, beside the new one.")
        except (NoBundle, OSError, subprocess.TimeoutExpired) as exc:
            said.append(f"{row['path']} could not be made anew ({str(exc)[:120]}); its commits are in {row['bundle']}")
    try:
        (volume / BUNDLES).rmdir()
    except OSError:
        pass
    return said
