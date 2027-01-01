"""Per-session workspace preparation — managed clones and worktrees.

Given a WorkspaceV1 and a session name, this module:

1. Ensures a managed clone of each repo URL exists under ``data/repos/``.
2. Runs ``git fetch origin --prune`` on every clone.
3. For writable repos, creates a per-session worktree under
   ``data/worktrees/{session_name}/`` on a fresh ``session/{session_name}``
   branch based on the managed clone's current integration base
   (local ``main``/``master`` when that contains newer unpushed work,
   otherwise the freshest remote-tracking default branch).
4. Returns a mount spec dict for ``agents.session_launcher.launch_session``.

Mount layout for a writable repo:
    - worktree → container mount path (rw)
    - managed clone → its own absolute host path (rw) so the worktree's
      ``.git`` file (which uses absolute paths) resolves inside the container.
      The clone must be rw because ``git add``/``commit`` in the worktree
      writes into ``<clone>/.git/worktrees/<name>/`` (index, HEAD, refs) and
      into the clone's shared object store.

Read-only repos are checked out to that same current integration base in the
managed clone itself and mounted directly at the container mount path.

SSH credentials for ``git clone``/``git fetch`` come from the host user's
environment (SSH agent or ~/.ssh keys) — the dashboard server runs on the
host, not in a container.

Design refs:
    graph://e9448254-18f  Pluggable project-specific container sessions
    graph://eabec73c-baa  Workspaces & Orgs signpost
"""

from __future__ import annotations

import logging
import json
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
import fcntl
import tempfile
import threading
import sys
import time
import traceback
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable

from tools.data_paths import DATA_ROOT
from tools.graph.git_hosts import github_host  # noqa: F401 — re-exported (wm.github_host)
from agents.git_status import has_working_tree_changes
from agents.workspace_settings import (
    RepoMount,
    WorkspaceV1,
    WorkspaceMountInvalidError,
    WorkspaceMountFrameError,
    WorkspaceMountMissingError,
)
from agents import commit_author, git_safe, kept_work, mount_plan, tasks_rest
from agents.machine_reach import Ours

#: The org-partitioned volume workspace mounts resolve inside (auto-m7vh7).
ORGS_VOLUME_NAME = "autonomy-orgs"

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = DATA_ROOT
REPOS_DIR = DATA_DIR / "repos"
WORKTREES_DIR = DATA_DIR / "worktrees"
LOCAL_WORKSPACE_REPOS_DIR = DATA_DIR / "workspace-repos"

_LOCAL_WORKSPACE_COMPONENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

logger = logging.getLogger(__name__)
# This module's logger is routed to the ``monitors`` log channel
# (tools/dashboard/log_channels.py). The reset of a managed clone's default
# branch back to origin logs here instead, a name outside that route, so it
# reaches the catch-all ``dashboard.log`` (auto-y30fi).
_clone_reset_logger = logging.getLogger("agents.managed_clone")


def _refuse_pytest_against_real_worktrees(worktrees_dir: Path, op: str) -> None:
    if worktrees_dir == WORKTREES_DIR and "pytest" in sys.modules:
        raise RuntimeError(
            f"refusing {op} against production WORKTREES_DIR while pytest is loaded"
        )


class WorkspaceError(RuntimeError):
    """Raised when repo clone, fetch, or worktree operations fail."""


class SecretNeeded(WorkspaceError):
    """The code can't be fetched for want of a secret. The text is for the
    log; a person is told the sentence of *kind* (launch_failures.NAMED) with
    the names in *about*."""

    def __init__(self, message: str, *, kind: str, about: dict):
        super().__init__(message)
        self.kind = kind
        self.about = about


class CodeNotFetched(WorkspaceError):
    """A repository could not be fetched, and it isn't for want of a secret.
    The text is for the log; a person is told git's own reason, one line of
    it, which never holds a command or a secret."""

    kind = "code-not-fetched"

    def __init__(self, failed: WorkspaceError):
        super().__init__(str(failed))
        lines = [m[1].strip() for line in str(failed).splitlines()
                 if (m := re.match(r"(?:.*\): )?(?:remote: |ssh: |fatal: |error: )+(.+)", line))]
        # "Could not read from remote repository" only says that the line before it holds.
        lines = [line for line in lines if not line.startswith("Could not read from remote")] or lines
        said = re.sub(r"://[^/@\s]*@", "://", lines[0] if lines else "").rstrip(".")
        self.about = {"said": said[:160]} if said else None


class NothingComes(WorkspaceError):
    """Fetching was ended because nothing has come for a while."""

    kind = "code-stands-still"

    def __init__(self, message: str, *, seconds: float):
        super().__init__(message)
        self.about = {"seconds": f"{seconds:g}"}


class WorktreeUnread(WorkspaceError):
    """Git gave no answer about a worktree. Nothing may be concluded from it,
    least of all that it holds nothing (auto-4c4yy)."""


#: ``git cherry`` compares the content of every commit a branch has of its own:
#: about 3 ms each, 18 s for the longest branch seen.
CHERRY_TIMEOUT_S = 60


def _answer(args: list[str], worktree: Path, *, timeout: int, no: tuple[int, ...] = ()) -> tuple[int, str]:
    """``(rc, stdout)`` when git answered: rc 0, or one of *no*, its own "no".
    Anything else raises :class:`WorktreeUnread`, with the time it was given."""
    rc, out, err = _git_output(args, worktree, timeout=timeout)
    if rc == 0 or rc in no:
        return rc, out
    raise WorktreeUnread(f"git {args[0]} gave no answer in {timeout} s" if rc == 124
                         else f"git {args[0]} failed: {err.strip()[:200] or f'exit {rc}'}")


def local_workspace_repo_path(
    org: str,
    workspace_id: str,
    *,
    root: Path = LOCAL_WORKSPACE_REPOS_DIR,
) -> Path:
    """Return the dashboard-owned bare repository for a local workspace.

    Both path components are strict slugs so an API caller cannot escape the
    runtime data directory.  Repositories are bare because they are backing
    stores: every agent session receives an isolated writable worktree, while
    accepted commits fast-forward this durable base for subsequent sessions.
    """
    for label, value in (("org", org), ("workspace_id", workspace_id)):
        if not isinstance(value, str) or not _LOCAL_WORKSPACE_COMPONENT_RE.fullmatch(value):
            raise WorkspaceError(f"invalid local workspace repository {label}: {value!r}")
    return root / org / workspace_id


def ensure_local_workspace_repository(
    org: str,
    workspace_id: str,
    *,
    name: str | None = None,
    root: Path = LOCAL_WORKSPACE_REPOS_DIR,
) -> tuple[Path, bool]:
    """Create an API-managed local Git backing store, idempotently.

    The initial commit carries a small README so Git has a real ``main`` ref
    from which session worktrees can branch.  Returns ``(path, created)``.
    Existing paths are accepted only when they are bare Git repositories.
    """
    target = local_workspace_repo_path(org, workspace_id, root=root)
    return create_local_repository(target, name=name or workspace_id)


def _plain_git(args: list[str], cwd: Path, *, timeout: float = 15, must: bool = False) -> tuple[int, str, str]:
    """Git in a repository this process has made itself, or is about to make."""
    done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
    if must and done.returncode:
        raise WorkspaceError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.returncode, done.stdout, done.stderr


def create_local_repository(
    target: Path,
    *,
    name: str | None = None,
) -> tuple[Path, bool]:
    """Create a bare local backing repository at ``target``, idempotently.

    The initial commit carries a small README so Git has a real ``main``
    ref from which session worktrees can branch. Returns
    ``(path, created)``. An existing path is accepted only when it is a
    bare Git repository.
    """
    if target.exists():
        rc, out, _ = _plain_git(
            ["rev-parse", "--is-bare-repository"], target, timeout=15,
        )
        if rc != 0 or out.strip() != "true":
            raise WorkspaceError(
                f"local workspace repository path exists but is not a bare Git repository: {target}"
            )
        return target, False

    workspace_id = target.name
    target.parent.mkdir(parents=True, exist_ok=True)
    display_name = str(name or workspace_id).strip() or workspace_id
    try:
        with tempfile.TemporaryDirectory(
            prefix=f".{workspace_id}-init-", dir=target.parent,
        ) as tmp:
            seed = Path(tmp)
            _plain_git(["init", "-q", "-b", "main"], seed, must=True, timeout=30)
            (seed / "README.md").write_text(
                f"# {display_name}\n\n"
                "This local repository is the durable working area for the "
                f"{display_name} workspace.\n"
            )
            _plain_git(["add", "README.md"], seed, must=True, timeout=15)
            _plain_git(
                [
                    "-c", "user.name=Autonomy Workspace",
                    "-c", "user.email=workspace@local",
                    "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "Initialize workspace",
                ],
                seed, must=True, timeout=30,
            )
            _run_git(["clone", "-q", "--bare", str(seed), str(target)], timeout=60)
    except Exception:
        # A failed first creation must not poison all future idempotent calls.
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        raise
    return target, True


class RebaseRequiredError(WorkspaceError):
    """Raised when a selected commit requires rebase before dashboard merge."""

    def __init__(
        self,
        *,
        target_branch: str,
        commits_behind: int,
        fork_sha: str,
        session_live: bool,
    ) -> None:
        noun = "commit" if commits_behind == 1 else "commits"
        super().__init__(f"Parent has advanced {commits_behind} {noun}, rebase required before merge.")
        self.target_branch = target_branch
        self.commits_behind = commits_behind
        self.fork_sha = fork_sha
        self.session_live = session_live


_SSH_RE = re.compile(r"^(?P<user>[\w.-]+)@(?P<host>[\w.-]+):(?P<path>.+?)/?$")
_URL_RE = re.compile(r"^(?:https?|ssh|git)://(?:[\w.-]+@)?(?P<host>[\w.-]+)(?::\d+)?/(?P<path>.+?)/?$")


def _is_local_url(url: str) -> bool:
    """True when ``url`` is an absolute host filesystem path, not a git URL.

    Local-first repos (e.g. a ``git svn`` mirror with no git remote) are
    configured with ``url`` set to the absolute host checkout path. ``git
    clone``/``fetch`` work against a local path directly, so no network
    remote is required — only the URL *parsing* and clone-path derivation
    need to special-case it. SSH scp-form (``user@host:path``) and
    ``scheme://`` URLs never start with ``/``.
    """
    return url.startswith("/")


def parse_repo_url(url: str) -> tuple[str, str]:
    """Parse a git URL into (host, path) where path has no trailing ``.git``.

    Examples::

        git@github.com:anchore/widgets.git  →  ("github.com", "anchore/widgets")
        https://github.com/foo/bar.git         →  ("github.com", "foo/bar")
    """
    m = _SSH_RE.match(url)
    if not m:
        m = _URL_RE.match(url)
    if not m:
        raise WorkspaceError(f"unrecognized git URL: {url!r}")
    path = m.group("path")
    if path.endswith(".git"):
        path = path[:-4]
    return m.group("host"), path


_NO_ADDRESS = "This workspace's code address isn't one we can use: "


def _copy_named(root: Path, name: str, url: str) -> Path:
    """The folder *name* under *root*, for a name out of a workspace's row:
    it stays under *root*, isn't inside another copy and is no option."""
    name = name.strip("/")
    parts = [part for part in f"{name}.git".split("/") if part]
    if (url.startswith("-") or not name or any(p in (".", "..") or p.startswith("-") for p in name.split("/"))
            or any(p.endswith(".git") for p in parts[:-1])):
        raise WorkspaceError(_NO_ADDRESS + repr(url[:200]))
    place = root.joinpath(*parts)
    if not place.resolve().is_relative_to(root.resolve()):
        raise WorkspaceError(_NO_ADDRESS + repr(url[:200]))
    return place


def managed_clone_path(url: str, *, repos_dir: Path = REPOS_DIR) -> Path:
    """Return the filesystem path where ``url`` is cloned under ``repos_dir``."""
    if _is_local_url(url):
        # A dashboard-managed local workspace repo lives at
        # .../workspace-repos/<org>/<workspace-id>. Key the managed clone by
        # that stable logical suffix, NOT the absolute path: embedding the
        # absolute path re-pointed every local repo when the data root moved
        # (2026-08-31 native→Compose cutover) and buried a redundant data-root
        # prefix inside repos/local/. The suffix is unique per (org, workspace)
        # and independent of where the data volume is mounted.
        p = url.rstrip("/")
        marker = "/workspace-repos/"
        idx = p.rfind(marker)
        # "<org>/<workspace-id>"; another local origin keeps the legacy path-mirroring form.
        rel = p[idx + len(marker):] if idx != -1 else p.strip("/")
        return _copy_named(repos_dir / "local", rel, url)
    host, path = parse_repo_url(url)
    if host.lower() == "local":  # the folder above
        raise WorkspaceError(_NO_ADDRESS + repr(url[:200]))
    return _copy_named(repos_dir, f"{host}/{path}", url)


_URL_SIGN_IN = re.compile(r"://[^/@\s]*@")

#: Fetching ends when git has reported nothing for this long. How long the
#: whole takes is the line's affair.
STANDSTILL_S = 60


def _is_ours(path: Path) -> bool:
    """Whether *path* is a repository no session can write: the store behind a
    local workspace, or the platform's own checkout unless this computer runs
    tasks, which are given its ``.git``."""
    path = Path(path).resolve()
    if path == Path(REPO_ROOT).resolve():
        return tasks_rest.resting()
    return path.is_relative_to(LOCAL_WORKSPACE_REPOS_DIR.resolve())


def _is_a_copys_place(path: Path) -> bool:
    """Whether a managed copy may lie at *path*: under data/repos, not inside another copy."""
    path, root = Path(path).resolve(), Path(REPOS_DIR).resolve()
    return (path != root and path.is_relative_to(root)
            and not any(part.endswith(".git") for part in path.relative_to(root).parts[:-1]))


def _copy_and_tree(path: Path) -> dict:
    """What :mod:`agents.git_safe` calls *path*, a managed copy or a worktree
    of one: ``{copy, work_tree}``. RefusedCopy when it is neither."""
    is_worktree = (Path(path) / ".git").is_file()
    if not is_worktree and (_is_a_copys_place(path) or Path(path).resolve() == Path(REPO_ROOT).resolve()):
        return {"copy": path, "work_tree": path if (Path(path) / ".git").is_dir() else None}
    copy = _find_managed_clone_for_worktree(Path(path))
    if copy is None:
        raise git_safe.RefusedCopy(f"no copy of ours has {path} as a worktree")
    return {"copy": copy, "work_tree": path}


def git_at(args: list[str], cwd: Path, *, origin: str | None = None, **more) -> subprocess.CompletedProcess:
    """One git command in *cwd*: in a repository of ours as it is, in a managed
    copy or a worktree of one through :mod:`agents.git_safe`, which takes
    ``origin``'s address from the caller. RefusedCopy for any other place."""
    if _is_ours(cwd):
        more.setdefault("capture_output", True)
        more.setdefault("text", True)
        return subprocess.run(["git", *args], cwd=str(cwd), **more)
    return git_safe.run([*_who_commits(cwd), *args], **_copy_and_tree(cwd), origin=origin, **more)


def _who_commits(cwd: Path) -> list[str]:
    """The platform's checkout is where the dashboard makes commits; its own
    config names who by, else the user's. In a copy it makes none. What nobody
    has said anywhere is Autonomy's: git merges no work that has moved apart
    without a name."""
    if Path(cwd).resolve() != Path(REPO_ROOT).resolve():
        return []
    said = []
    for key, stand_in in (("user.name", "Autonomy"), ("user.email", "autonomy@localhost.invalid")):
        value = git_safe.read_setting(REPO_ROOT, key) or subprocess.run(
            ["git", "config", "--global", "--get", key], cwd="/", capture_output=True, text=True, timeout=10).stdout.strip()
        said += ["-c", f"{key}={value or stand_in}"]
    return said


@contextmanager
def _git_prepared(args: list[str], cwd: Path | None, env: dict | None, origin: str | None):
    """``(argv, env, cwd)`` of the command :func:`git_at` would run."""
    if cwd is None or _is_ours(cwd):
        yield ["git", *args], env, cwd
    else:
        with git_safe.prepared([*_who_commits(cwd), *args], **_copy_and_tree(cwd), origin=origin,
                               env=env) as prepared:
            yield prepared


@contextmanager
def _to_fetch_from(repo: Path, *, head: str | None = None):
    """The path another repository's git fetches *repo* from. Who fetches its
    HEAD says which commit that is."""
    if _is_ours(repo):
        yield str(repo)
    else:
        try:
            with git_safe.lent(repo, head=head) as place:
                yield place
        except git_safe.RefusedCopy as exc:
            raise WorkspaceError(str(exc)) from exc


def recorded_address(copy: Path) -> str | None:
    """The address *copy* was made from, read off its place under data/repos
    (:func:`managed_clone_path`): the copy isn't asked. A path for a
    repository of this computer, ``git@host:path.git`` for any other."""
    if not _is_a_copys_place(copy):
        return None
    place = Path(copy).resolve().relative_to(Path(REPOS_DIR).resolve())
    host, *path = place.parts
    if not path:
        return None
    path = "/".join(path).removesuffix(".git")
    if host != "local":
        return f"git@{host}:{path}.git"
    ours = LOCAL_WORKSPACE_REPOS_DIR / path
    return str(ours) if ours.exists() else f"/{path}"


def _run_git(args: list[str], *, cwd: Path | None = None, origin: str | None = None, timeout: int | None = 600,
             env: dict | None = None, secrets: tuple[str, ...] = (),
             standstill: float | None = None, moved: Callable[[], None] | None = None) -> str:
    """Git's output, or a WorkspaceError. With *standstill* git reports its
    progress, and is ended when none has come for that many seconds; *moved*
    is told, every few seconds at most, that some has."""
    if standstill is not None:
        return _run_git_while_it_moves(args, cwd=cwd, origin=origin, timeout=timeout, env=env,
                                       secrets=secrets, standstill=standstill, moved=moved)
    try:
        with _git_prepared(args, cwd, env, origin) as (argv, call_env, place):
            result = subprocess.run(argv, cwd=place, env=call_env, capture_output=True, text=True,
                                    timeout=timeout)
    except subprocess.TimeoutExpired:
        raise WorkspaceError(f"git {' '.join(args)} timed out after {timeout}s")
    except git_safe.RefusedCopy as exc:
        raise WorkspaceError(str(exc)) from exc
    if result.returncode != 0:
        stderr = result.stderr or ""
        for secret in secrets:
            stderr = stderr.replace(secret, "***")
        raise WorkspaceError(
            f"git {' '.join(args)} failed "
            f"(cwd={cwd}, rc={result.returncode}): {stderr.strip()}"
        )
    return result.stdout


def _run_git_while_it_moves(args: list[str], *, cwd, origin, **more) -> str:
    env = more.pop("env")
    try:
        with _git_prepared([args[0], "--progress", *args[1:]], cwd, env, origin) as (argv, call_env, place):
            return _watch_git(argv, args, cwd=place, env=call_env, **more)
    except git_safe.RefusedCopy as exc:
        raise WorkspaceError(str(exc)) from exc


def _watch_git(argv, args, *, cwd, timeout, env, secrets, standstill, moved) -> str:
    said, out = bytearray(), bytearray()
    child = subprocess.Popen(argv, cwd=cwd, env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True)
    began = last = time.monotonic()
    told = began - 5
    what = f"git {' '.join(args)}"
    with child, selectors.DefaultSelector() as pipes:
        pipes.register(child.stdout, selectors.EVENT_READ, out)
        pipes.register(child.stderr, selectors.EVENT_READ, said)
        try:
            while pipes.get_map():
                for ready, _ in pipes.select(0.2):
                    chunk = os.read(ready.fd, 65536)
                    if not chunk:
                        pipes.unregister(ready.fileobj)
                        continue
                    last = time.monotonic()
                    ready.data.extend(chunk)
                    if ready.data is said and len(said) > 200_000:
                        del said[:-100_000]
                now = time.monotonic()
                if moved is not None and last > told and now - told >= 5:
                    told = now
                    moved()
                if timeout is not None and now - began > timeout:
                    raise WorkspaceError(f"{what} timed out after {timeout}s")
                if now - last > standstill:
                    raise NothingComes(f"{what} was ended: nothing has come for {standstill:g} s", seconds=standstill)
        except BaseException:
            # Git takes a half clone away itself when it is asked to end.
            for signum in (signal.SIGTERM, signal.SIGKILL):
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signum)
                with suppress(subprocess.TimeoutExpired):
                    child.wait(5)
                    break
            raise
    if child.returncode != 0:
        # A progress line is written over the one before it: only its end counts
        # (ssh ends its own lines with \r\n).
        lines = [line.rstrip("\r").rsplit("\r", 1)[-1] for line in said.decode("utf-8", "replace").split("\n")]
        stderr = "\n".join(line for line in lines if not re.search(r"\b\d+% ?(\(|$)", line)).strip()
        for secret in secrets:
            stderr = stderr.replace(secret, "***")
        raise WorkspaceError(f"{what} failed (cwd={cwd}, rc={child.returncode}): {stderr}")
    return out.decode("utf-8", "replace")


def _clone_lock_file(clone_path: Path) -> Path:
    return clone_path.with_name(f".{clone_path.name}.lock")


@contextmanager
def _clone_lock(clone_path: Path, moved: Callable[[], None] | None = None):
    """One git command at a time in a managed clone, across this process's
    threads and every other process of the node (the dispatcher, the
    dashboard's next worker): git refuses a second one with "index.lock"
    instead of waiting. Every opening of the file is a lock of its own, so
    threads wait for each other too; the kernel frees it with the process.
    *moved* is told while waiting: whoever has it is fetching, and ends by
    itself when nothing comes."""
    clone_path.parent.mkdir(parents=True, exist_ok=True)
    with open(_clone_lock_file(clone_path), "a") as turn:
        told = 0.0
        while moved is not None:
            try:
                fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() - told >= 5:
                    told = time.monotonic()
                    moved()
                time.sleep(0.5)
        else:
            fcntl.flock(turn, fcntl.LOCK_EX)
        yield


def _owner_git_auth(url: str, org: str | None) -> dict:
    """``_run_git`` keyword arguments that fetch a github.com ``url`` with
    ``org``'s audited vault token for the repository's owner (auto-4kn86), or
    ``{}`` when ``org`` maps no ``autonomy.github.credential`` for that owner:
    git then fetches the origin as configured with no credential, so a private
    repository's fetch fails with git's own error.

    The token reaches git only through the subprocess environment, as for
    fetch-origin and push-signed; the origin URL stays as configured and is
    rewritten to https for this one process. A mapped owner whose entry does
    not open raises naming the entry; as :class:`SecretNeeded` when it is
    absent or locked, which matters only for a private repository.
    """
    if not org or _is_local_url(url):
        return {}
    try:
        host, slug = parse_repo_url(url)
    except WorkspaceError:
        return {}
    if not github_host(host) or "/" not in slug:
        return {}
    from agents.capabilities.github.service import (
        GithubCredentialError, github_credential_entry, github_token_for_owner,
    )

    owner = slug.split("/", 1)[0]
    try:
        github_credential_entry(owner, org=org)
    except GithubCredentialError:
        return {}
    try:
        token = github_token_for_owner(owner, org=org)
    except GithubCredentialError as exc:
        message = f"cannot fetch {url}: {exc}"
        if exc.problem not in ("absent", "locked"):
            raise WorkspaceError(message) from exc
        about, can_add = _secret_names(org, exc.credential)
        kind = ("secret-locked" if exc.problem == "locked"
                else "secret-missing" if can_add else "secret-not-described")
        raise SecretNeeded(message, kind=kind, about=about) from exc
    return _token_git_auth(host, token)


def _secret_names(org: str, entry: str = "") -> tuple[dict, bool]:
    """The names a person knows *org* and vault entry *entry* by, and whether
    each member adds that secret themselves (the organization describes it)."""
    from tools.graph import org_ops
    from tools.graph.schemas import vault_definition

    name, definition = entry.removeprefix(f"{org}:"), None
    try:
        shown = org_ops.show_org(org) or {}
        org_name = ((shown.get("identity") or {}).get("payload") or {}).get("name") or org
    except Exception:  # noqa: BLE001 — the launch fails with the names it has
        logger.warning("workspace: no name for organization %s", org, exc_info=True)
        org_name = org
    try:
        definition = vault_definition.read_definition(org, name) if name else None
    except Exception:  # noqa: BLE001
        logger.warning("workspace: no definition of %s in %s", name, org, exc_info=True)
    about = {"org": org_name, "secret": (definition or {}).get("title") or name, "entry": entry}
    return about, entry == f"{org}:{name}" and (definition or {}).get("scope") == "member"


#: What git says when GitHub wants a sign-in it wasn't given: over https, over
#: ssh, and over ssh on a computer that never used GitHub before.
_SIGN_IN_WANTED = ("could not read Username for 'https://github.com'", "Permission denied (publickey)",
                   "Host key verification failed")


def sign_in_wanted(exc: Exception) -> bool:
    """Whether git failed because GitHub wants a sign-in it wasn't given."""
    return any(said in str(exc) for said in _SIGN_IN_WANTED)


def token_or_none(token_for, owner: str, org: str | None):
    """``(token, None)``, or ``(None, error)`` when the token for *owner* isn't in
    the vault or the vault is locked: a public repository is read without one, so
    the error counts only once GitHub wants a sign-in (:func:`sign_in_wanted`).
    Every other GithubCredentialError is raised."""
    from agents.capabilities.github.service import GithubCredentialError

    try:
        return token_for(owner, org=org), None
    except GithubCredentialError as exc:
        if exc.problem not in ("absent", "locked"):
            raise
        return None, exc


def _without_a_named_token(url: str, org: str | None, exc: WorkspaceError) -> WorkspaceError:
    """*exc*, or what a person can do about it: GitHub asked for a sign-in, and
    *org* names no token for the repository's owner."""
    from agents.capabilities.github.service import GithubCredentialError, github_credential_entry

    if not org or _is_local_url(url):
        return exc
    host, slug = parse_repo_url(url)
    # An alias of ours is an entry in one computer's own ssh configuration.
    unknown_alias = host != "github.com" and f"Could not resolve hostname {host}:" in str(exc)
    if not sign_in_wanted(exc) and not unknown_alias:
        return exc
    if not github_host(host) or "/" not in slug:
        return exc
    try:
        github_credential_entry(slug.split("/", 1)[0], org=org)
    except GithubCredentialError as unnamed:
        if unnamed.problem == "unmapped":
            return SecretNeeded(str(exc), kind="github-no-token-named", about=_secret_names(org)[0])
    return exc


def _no_sign_in_env() -> dict:
    """An environment in which git signs in nowhere: no helper, header or
    question, and no ``~/.netrc``, which git's https reads by itself; the
    account's own git configuration stays."""
    own = Path(os.environ.get("GIT_CONFIG_GLOBAL") or Path.home() / ".gitconfig")
    return {**os.environ, "HOME": os.devnull, "GIT_CONFIG_GLOBAL": str(own if own.is_file() else os.devnull),
            "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "",  # empty: SSH_ASKPASS isn't asked either
            "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": "http.https://github.com/.extraHeader", "GIT_CONFIG_VALUE_1": ""}


def _token_git_auth(host: str, token: str | None) -> dict:
    """``_run_git`` keyword arguments that reach https://github.com/ with
    ``token`` in the subprocess environment only (push_signed._auth), or with
    no sign-in at all when there is none, with the
    SSH forms of an origin on github.com, or on the ssh-config alias ``host``,
    rewritten to https://github.com/ for that one process."""
    from tools.dashboard.push_signed import _auth

    if token:
        env, secrets = _auth(token)
    else:
        env, secrets = _no_sign_in_env(), ()
    base = int(env["GIT_CONFIG_COUNT"])
    hosts = ["github.com"] + ([host] if host != "github.com" else [])
    rewrites = [p for h in hosts for p in (f"git@{h}:", f"ssh://git@{h}/")]
    for i, prefix in enumerate(rewrites, start=base):
        env[f"GIT_CONFIG_KEY_{i}"] = "url.https://github.com/.insteadOf"
        env[f"GIT_CONFIG_VALUE_{i}"] = prefix
    env["GIT_CONFIG_COUNT"] = str(base + len(rewrites))
    return {"env": env, "secrets": secrets}


def ensure_managed_clone(
    url: str,
    *,
    repos_dir: Path = REPOS_DIR,
    git_timeout: int = 600,
    org: str | None = None,
    moved: Callable[[], None] | None = None,
) -> Path:
    """Clone ``url`` under ``repos_dir`` if missing, otherwise fetch + prune.

    Returns the path to the managed clone. Subsequent calls for the same URL
    are idempotent (just a fetch). Concurrent launches of one workspace take
    turns per clone: two fetches into one repository race on its ref locks.
    ``org`` is the workspace's organization: when it maps the repository's
    GitHub owner to a vault credential, that credential fetches
    (:func:`_owner_git_auth`).
    """
    clone_path = managed_clone_path(url, repos_dir=repos_dir)

    def fetch(auth: dict) -> Path:
        with _clone_lock(clone_path, moved):
            return _ensure_managed_clone_locked(url, clone_path, git_timeout=git_timeout,
                                                auth=auth, moved=moved)

    def as_anybody(otherwise: WorkspaceError | None) -> Path | None:
        """Fetched from GitHub without a sign-in, as a public repository can
        be. Where GitHub wants one: *otherwise* is raised, or None returned."""
        try:
            clone = fetch(_token_git_auth(parse_repo_url(url)[0], None))
        except WorkspaceError as exc:
            if not sign_in_wanted(exc):
                raise
            _saw(url, public=False)
            if otherwise is not None:
                raise otherwise from exc
            return None
        _saw(url, public=True)
        return clone

    try:
        try:
            auth = _owner_git_auth(url, org)
        except SecretNeeded as needed:
            # A public repository needs no token: only GitHub knows which it is.
            return as_anybody(needed)
        if auth or not org or _is_local_url(url):
            return fetch(auth)
        host = parse_repo_url(url)[0]
        if github_host(host) and host != "github.com":
            # An alias of ours exists in one computer's ssh configuration and
            # on nobody else's: https first, and ssh for what isn't public.
            clone = as_anybody(None)
            if clone is not None:
                return clone
        try:
            return fetch(auth)
        except WorkspaceError as exc:
            said = _without_a_named_token(url, org, exc)
            if not isinstance(said, SecretNeeded):
                raise
            if host != "github.com" or _SIGN_IN_WANTED[0] in str(exc):
                raise said from exc  # GitHub was asked over https already
            # Refused over ssh, where every repository wants a key.
            return as_anybody(said)
    except (SecretNeeded, NothingComes):
        raise
    except WorkspaceError as exc:
        failed = CodeNotFetched(exc)
        raise (failed if failed.about else exc) from exc.__cause__


def _saw(url: str, *, public: bool) -> None:
    """Tell the check of what a workspace needs what this fetch has shown."""
    from agents import public_repos

    public_repos.saw(parse_repo_url(url)[1], public)


def _ensure_managed_clone_locked(url: str, clone_path: Path, *, git_timeout: int,
                                 auth: dict | None = None, limit: int | None = None,
                                 moved: Callable[[], None] | None = None) -> Path:
    """*git_timeout* is for git's work on this computer. What comes from
    elsewhere ends at a standstill, and after *limit* seconds only where
    somebody can't wait longer; *moved* is told while it comes."""
    auth = auth or {}
    elsewhere = {**auth, "timeout": limit, "standstill": STANDSTILL_S, **({"moved": moved} if moved else {})}
    if clone_path.exists():
        try:
            _drop_locks_from_before(Path(git_safe.check(clone_path)))
        except git_safe.RefusedCopy as exc:
            raise WorkspaceError(str(exc)) from exc
        _keep_all_reflogs(clone_path)
        knew = git_safe.read_setting(clone_path, "remote.origin.url")
        if not knew:
            _give_origin(clone_path, url)
        logger.info("workspace: fetching %s", clone_path)
        _run_git(["fetch", "origin", "--prune"], cwd=clone_path, origin=url, **elsewhere)
        if not knew:
            try:                                # which branch is the main one there
                _run_git(["remote", "set-head", "origin", "--auto"], cwd=clone_path, origin=url, **auth,
                         timeout=STANDSTILL_S)
            except WorkspaceError:
                logger.info("workspace: %s has no main branch", clone_path, exc_info=True)
        # Refresh the local integration branch when it is merely stale behind
        # origin, but preserve any local-only commits operators may have
        # staged onto the managed clone as the current base.
        default = _repo_default_branch(clone_path)
        if default:
            _refresh_local_branch_from_remote(clone_path, default, timeout=min(git_timeout, 15))
        _sync_managed_clone_from_platform_checkout(clone_path, git_timeout=git_timeout)
    else:
        logger.info("workspace: cloning %s → %s", url, clone_path)
        clone_path.parent.mkdir(parents=True, exist_ok=True)
        clone_args = ["clone"]
        # Beside its place until it is whole: git can't go on with half a one,
        # and a process that ended in the middle must not leave one there.
        partial = clone_path.with_name(f".{clone_path.name}.partial")
        shutil.rmtree(partial, ignore_errors=True)
        if _is_local_url(url):
            # Local source on the same filesystem: force a self-contained copy
            # (no object hardlinks into the host checkout) so the managed clone
            # is safe to mount into containers independently of the checkout.
            # It copies without a word, so there is no progress to go by.
            clone_args.append("--no-hardlinks")
            elsewhere = {**auth, "timeout": git_timeout}
        try:
            _run_git([*clone_args, url, str(partial)], **elsewhere)
            partial.rename(clone_path)
        finally:
            shutil.rmtree(partial, ignore_errors=True)
        _keep_all_reflogs(clone_path)
    return clone_path


def _computer_started() -> float | None:
    """When this computer started, by its present clock."""
    try:
        return next(float(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime "))
    except (OSError, ValueError, StopIteration, IndexError):
        return None


def _drop_locks_from_before(git_dir: Path) -> list[Path]:
    """Take away git's lock files that a restart of the computer left behind:
    git never does, and refuses every later command. Only one that is older
    than the start of the computer, so that no process can still hold it, and
    that is the same a moment later. What other sessions keep under
    ``worktrees/`` is theirs and isn't looked at."""
    started = _computer_started()
    if started is None:
        return []

    def left_behind() -> dict[Path, tuple[int, int]]:
        found = {}
        for lock in (*git_dir.glob("*.lock"), *(git_dir / "refs").rglob("*.lock")):
            with suppress(OSError):
                at = lock.lstat()
                if at.st_mtime < started - 5:  # the clock may have been set a little since
                    found[lock] = (at.st_ino, at.st_mtime_ns)
        return found
    first = left_behind()
    if not first:
        return []
    time.sleep(1)
    gone = []
    for lock, was in left_behind().items():
        if first.get(lock) == was:
            with suppress(OSError):
                lock.unlink()
                gone.append(lock)
                logger.warning("workspace: took away %s, left behind by a restart of the computer", lock)
    return gone


def _whole(checkout: Path) -> bool:
    """Whether *checkout* is a git checkout whose commit and list of files can be read."""
    return ((checkout / ".git").exists()
            and _git_output(["rev-parse", "--verify", "--quiet", "HEAD^{tree}"], cwd=checkout)[0] == 0
            and _git_output(["ls-files", "--", "no such file"], cwd=checkout)[0] == 0)  # reads the list, says nothing


def _give_origin(clone_path: Path, url: str) -> None:
    """A clone that doesn't know where it is from, as one made anew from a copy
    can be: from where its workspace says. Without it no session would start."""
    logger.warning("workspace: %s had no origin; it is %s now", clone_path, _URL_SIGN_IN.sub("://", url))
    _set(clone_path, "remote.origin.url", url)
    _set(clone_path, "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    with _clone_target_repo_lock:
        _clone_target_repo_memo.pop(clone_path, None)


def _set(copy: Path, key: str, value: str | None, *, worktree: Path | None = None) -> None:
    """Set *key* for the sessions' own git: in the config of *copy*, or of one *worktree* of it."""
    try:
        git_safe.write_setting(copy, key, value, work_tree=worktree)
    except (git_safe.RefusedCopy, subprocess.SubprocessError) as exc:
        raise WorkspaceError(f"{key} could not be set in {copy}: {exc}") from exc


def _keep_all_reflogs(clone_path: Path) -> None:
    """Keep reflogs for every ref, including refs/dashboard/synced-source/*.

    Git logs only branches and remote-tracking refs by default; the
    synced-source marker needs ``always`` so its history is on record
    (auto-y30fi).
    """
    _set(clone_path, "core.logAllRefUpdates", "always")


def _worktree_basename(url: str) -> str:
    if _is_local_url(url):
        return Path(url.rstrip("/")).name
    _host, path = parse_repo_url(url)
    return path.rsplit("/", 1)[-1]


def _session_worktree_dir(
    worktrees_dir: Path, session_name: str, repo_name: str,
) -> Path:
    """Resolve the on-disk worktree directory for a ``(session, repo)`` pair.

    New worktrees use a session-unique basename ``<repo>-<session>`` (bead
    auto-jbz67). ``git worktree add`` derives a worktree's registration name
    (``<clone>/.git/worktrees/<name>/``) from the path *basename* only, and
    appends the first free numeric suffix when that basename is already taken.
    Because every session's worktree for a repo previously shared the bare
    ``<repo>`` basename, git's suffix allocator was the sole differentiator —
    and a ``git worktree prune`` could free a suffix while a stale sibling
    ``.git`` file still referenced it, letting a later ``add`` REUSE that name.
    Two ``.git`` files then pointed at one registration and the first cleanup
    of either destroyed the other's metadata (``exit 128`` on the survivor).
    A session-unique basename removes the shared basename entirely, so git
    never needs a suffix and can never reuse one.

    Worktrees created before this scheme live at the bare ``<repo>`` basename.
    We must never rename or recreate a live worktree, so when a *real* legacy
    worktree (one with a ``.git`` pointer) already exists for this pair we keep
    resolving to it — its name reads back off disk via
    :func:`_worktree_metadata_name` and continues to work. Only genuinely new
    worktrees get the unique basename.
    """
    session_dir = worktrees_dir / session_name
    legacy = session_dir / repo_name
    if (legacy / ".git").exists():
        return legacy
    return session_dir / f"{repo_name}-{session_name}"


def _logical_repo_name(worktree_dir_name: str, session_name: str) -> str:
    """Return the logical repo name for an on-disk worktree directory name.

    Reverses :func:`_session_worktree_dir`'s ``<repo>-<session>`` naming so the
    rest of the system (dashboard rows, ``repo_name == "autonomy"`` special
    cases, review-binding keys) keeps seeing the bare repo name regardless of
    the directory's physical basename. Legacy bare-``<repo>`` directories are
    returned unchanged.
    """
    suffix = f"-{session_name}"
    if worktree_dir_name.endswith(suffix) and len(worktree_dir_name) > len(suffix):
        return worktree_dir_name[: -len(suffix)]
    return worktree_dir_name


def _worktree_metadata_name(worktree_dir: Path) -> str:
    """Return the bare clone's metadata-dir name for this worktree.

    The worktree's ``.git`` file is a pointer of the form ``gitdir: <path>``
    where ``<path>`` ends in ``<clone>/.git/worktrees/<name>``. ``<name>`` is
    usually the worktree path's basename but git appends a numeric suffix on
    collisions (e.g. ``widgets_ng14``), so we read it back from disk
    rather than recomputing it.
    """
    try:
        git_file = git_safe.line_of(worktree_dir / ".git")
    except git_safe.RefusedCopy as exc:
        raise RuntimeError(str(exc)) from exc
    if not git_file.startswith("gitdir:"):
        raise RuntimeError(
            f"worktree {worktree_dir} has unexpected .git contents: {git_file[:120]!r}"
        )
    gitdir = git_file.split(":", 1)[1].strip()
    return Path(gitdir).name


def detect_worktree_registration_collisions(
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> dict[tuple[str, str], list[Path]]:
    """Find registration names referenced by more than one worktree ``.git``.

    A healthy estate maps each ``<clone>/.git/worktrees/<name>/`` registration
    to exactly one worktree whose ``.git`` file points at it. When two
    worktrees' ``.git`` files reference the same ``(clone, name)`` pair, the
    first cleanup of either destroys the other's registration and the survivor
    can no longer open its repo (``fatal: not a git repository`` / ``exit
    128``). This scan surfaces those collisions so an operator (or a startup
    hook) can repair them before they detonate, instead of discovering them
    only as a failed session resume.

    Returns ``{(clone, name): [worktree_dir, ...]}`` for every colliding pair.
    An empty dict means the estate is clean.
    """
    if not worktrees_dir.exists():
        return {}
    seen: dict[tuple[str, str], list[Path]] = {}
    try:
        session_dirs = sorted(worktrees_dir.iterdir())
    except OSError:
        logger.exception("collision scan: failed to enumerate %s", worktrees_dir)
        return {}
    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue
        try:
            repo_dirs = sorted(session_dir.iterdir())
        except OSError:
            continue
        for repo_dir in repo_dirs:
            if not (repo_dir / ".git").is_file():
                continue
            try:
                name = _worktree_metadata_name(repo_dir)
            except (OSError, RuntimeError):
                continue
            clone = _copy_a_worktree_names(repo_dir)
            key = (str(clone) if clone else "?", name)
            seen.setdefault(key, []).append(repo_dir)
    return {key: paths for key, paths in seen.items() if len(paths) > 1}


def _warn_on_metadata_collision(
    clone: Path,
    metadata_name: str,
    own_worktree: Path,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> list[Path]:
    """Log loudly if another worktree already references ``metadata_name``.

    Scoped, cheap counterpart to
    :func:`detect_worktree_registration_collisions` — it only inspects the one
    registration name this session is about to mount read-write, and reads the
    tiny ``.git`` pointer files. Returns the list of *other* worktrees that
    collide (empty when clean). Never raises: a collision is reported, not
    fatal, because the whole point is to avoid failing setup at ``exit 128``.
    """
    clone_key = str(clone)
    others: list[Path] = []
    if not worktrees_dir.exists():
        return others
    own = own_worktree.resolve()
    try:
        session_dirs = list(worktrees_dir.iterdir())
    except OSError:
        return others
    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue
        try:
            repo_dirs = list(session_dir.iterdir())
        except OSError:
            continue
        for repo_dir in repo_dirs:
            if repo_dir.resolve() == own:
                continue
            if not (repo_dir / ".git").is_file():
                continue
            try:
                if _worktree_metadata_name(repo_dir) != metadata_name:
                    continue
            except (OSError, RuntimeError):
                continue
            other_clone = _copy_a_worktree_names(repo_dir)
            if (str(other_clone) if other_clone else "?") != clone_key:
                continue
            others.append(repo_dir)
    if others:
        logger.error(
            "workspace: WORKTREE REGISTRATION COLLISION — %s/.git/worktrees/%s "
            "is referenced by this session's worktree %s AND by %s. The "
            "read-write metadata mount would hand this container control of a "
            "sibling's registration; the next cleanup of either destroys the "
            "other. Repair the registrations (recreate gitdir/commondir/HEAD "
            "and rebuild the index) before this collision detonates.",
            clone, metadata_name, own_worktree,
            ", ".join(str(p) for p in others),
        )
    return others


def _refresh_existing_worktree(
    managed_clone: Path,
    worktree_dir: Path,
    branch: str,
    *,
    git_timeout: int = 600,
) -> None:
    """Refresh a reused worktree to the current integration base when safe.

    Fresh workspace launches may reuse an old per-session worktree directory if a
    prior attempt with the same tmux name already created it. In that case we
    want a current checkout, not a stale branch from some earlier origin state.

    Safety rule:
    - only refresh when the worktree is still on the expected session branch
    - only refresh when there are no local session commits ahead of the
      managed clone's current integration base

    Uncommitted changes/untracked files are discarded in this path on purpose:
    they are stale byproducts from the earlier failed launch, not resume state.
    Resume flows call ``prepare_session_mounts(..., refresh_existing_worktree=False)``
    and therefore bypass this reset entirely.
    """
    current_branch = _worktree_branch_name(worktree_dir)
    if current_branch != branch:
        logger.info(
            "workspace: preserving existing worktree %s (branch=%s expected=%s)",
            worktree_dir, current_branch, branch,
        )
        return
    if _worktree_has_commits_ahead_of_base(worktree_dir):
        logger.info(
            "workspace: preserving existing worktree %s (local session commits ahead of base)",
            worktree_dir,
        )
        return
    base_ref = _repo_integration_base_ref(managed_clone)
    logger.info(
        "workspace: refreshing existing worktree %s to %s",
        worktree_dir,
        base_ref,
    )
    _run_git(["reset", "--hard", base_ref], cwd=worktree_dir, timeout=git_timeout)
    _run_git(["clean", "-fd"], cwd=worktree_dir, timeout=git_timeout)


#: Complete spare worktrees kept per managed clone, so a launch moves one
#: into place instead of writing the whole tree. Enterprise's checkout is
#: 7,138 files / 4.7 GB: 1.3 s to write with parallel workers, plus ~5 s of
#: writeback that the launch's first ``docker run`` then waits for. Taking a
#: spare and switching it to the session branch measured 0.26 s.
WORKTREE_SPARES_PER_CLONE = 2
#: A refill waits this long after the launch that triggered it. A spare
#: written during a launch is flushed by that launch's own ``docker run``
#: (it took 6.5 s instead of 1.1 s when the refill started at once), and a
#: burst of launches should drain the pool before anything refills it.
SPARE_REFILL_DELAY_S = 45.0
#: A spare still under construction this long after it started was left by a
#: dashboard process that died mid-build.
_SPARE_BUILD_STALE_S = 900.0

_SPARE_LOCKS: dict[Path, threading.Lock] = {}
_SPARE_REFILLS: set[Path] = set()
_SPARE_GUARD = threading.Lock()


def _spare_lock(clone: Path) -> threading.Lock:
    with _SPARE_GUARD:
        return _SPARE_LOCKS.setdefault(clone, threading.Lock())


def _spare_root(spares_dir: Path, clone: Path) -> Path:
    import hashlib
    digest = hashlib.sha1(str(clone).encode()).hexdigest()[:8]
    return spares_dir / f"{clone.name}-{digest}"


def _take_spare(clone: Path, spares_dir: Path, worktree_dir: Path) -> bool:
    """Move a ready spare of *clone* to *worktree_dir*. False when none is
    ready or the move fails (the caller then checks out normally)."""
    ready = _spare_root(spares_dir, clone) / "ready"
    with _spare_lock(clone):
        try:
            candidates = sorted(ready.iterdir())
        except OSError:
            return False
        for spare in candidates:
            rc, _, err = _git_output(
                ["worktree", "move", str(spare), str(worktree_dir)], clone, timeout=60,
            )
            if rc == 0:
                return True
            logger.warning("workspace: could not take spare %s: %s", spare, err.strip())
    return False


def _remove_spare(clone: Path, spare: Path) -> None:
    rc, _, _ = _git_output(["worktree", "remove", "--force", str(spare)], clone, timeout=60)
    if rc != 0:
        shutil.rmtree(spare, ignore_errors=True)
        _git_output(["worktree", "prune"], clone, timeout=15)


def refill_worktree_spares(
    clone: Path,
    spares_dir: Path,
    *,
    count: int = WORKTREE_SPARES_PER_CLONE,
    git_timeout: int = 600,
) -> int:
    """Top *clone* up to *count* ready spares at its integration base. A
    spare is a complete detached worktree built under ``building/`` and moved
    to ``ready/`` only once finished. Returns the number built."""
    root = _spare_root(spares_dir, clone)
    building, ready = root / "building", root / "ready"
    building.mkdir(parents=True, exist_ok=True)
    ready.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for leftover in building.iterdir():
        try:
            stale = now - leftover.stat().st_mtime > _SPARE_BUILD_STALE_S
        except OSError:
            continue
        if stale:
            _remove_spare(clone, leftover)
    built = 0
    while sum(1 for _ in ready.iterdir()) < count:
        name = f"{clone.name.removesuffix('.git')}-spare-{os.urandom(4).hex()}"
        spare = building / name
        base_ref = _repo_integration_base_ref(clone)
        try:
            _add_worktree(clone, spare, base_ref, detach=True, timeout=git_timeout)
            # Refresh the index after the files' mtimes: entries written in
            # the same instant as the index are "racily clean" and the first
            # checkout re-hashes them all (3.7-9.9 s for enterprise).
            time.sleep(1.1)
            _run_git(["update-index", "-q", "--refresh"], cwd=spare, timeout=git_timeout)
            _run_git(["worktree", "move", str(spare), str(ready / name)],
                     cwd=clone, timeout=60)
            # Flush it now, on this thread, rather than leave gigabytes dirty
            # for the next launch's docker run to wait on. syncfs of the
            # spare's filesystem only: a global sync would also wait on NFS.
            subprocess.run(["sync", "-f", str(ready / name)], timeout=git_timeout,
                           capture_output=True)
        except WorkspaceError:
            logger.warning("workspace: building a spare of %s failed", clone, exc_info=True)
            if spare.exists():
                _remove_spare(clone, spare)
            break
        built += 1
    return built


def start_worktree_spare_refill(
    clone: Path, spares_dir: Path, *, git_timeout: int = 600,
    delay_s: float = SPARE_REFILL_DELAY_S,
) -> None:
    """Refill *clone*'s spares on a daemon thread after *delay_s*, at most
    one pending refill per clone."""
    with _SPARE_GUARD:
        if clone in _SPARE_REFILLS:
            return
        _SPARE_REFILLS.add(clone)

    def run() -> None:
        try:
            time.sleep(delay_s)
            refill_worktree_spares(clone, spares_dir, git_timeout=git_timeout)
        except Exception:
            logger.exception("workspace: spare refill for %s failed", clone)
        finally:
            with _SPARE_GUARD:
                _SPARE_REFILLS.discard(clone)

    threading.Thread(target=run, name=f"spares-{clone.name}", daemon=True).start()


#: One checkout worker per core: writing enterprise's 7,138 files (4.7 GB)
#: took 10.1 s serially and 1.3 s in parallel on a 128-core node.
_PARALLEL = ("-c", "checkout.workers=0")


def _add_worktree(clone: Path, worktree: Path, ref: str, *, timeout: float | None, **how) -> None:
    try:
        git_safe.add_worktree(clone, worktree, ref, options=_PARALLEL, timeout=timeout, **how)
    except (git_safe.RefusedCopy, subprocess.SubprocessError) as exc:
        said = (getattr(exc, "stderr", None) or str(exc)).strip()
        raise WorkspaceError(f"no worktree of {clone} at {worktree}: {said}") from exc


def _claims(clone: Path, worktree: Path, record: Path) -> str | None:
    """Why *record*, which holds nothing, can't be taken as *worktree*'s."""
    spare = re.escape(clone.name.removesuffix(".git")) + r"-spare-[0-9a-f]{8}"
    if not re.fullmatch(rf"{re.escape(worktree.name)}\d*|{spare}", record.name):
        return "its name is none this worktree's record can have"
    for other in worktree.parent.parent.glob("*/*/.git"):
        try:
            if (other != worktree / ".git" and stat.S_ISREG(os.lstat(other).st_mode)
                    and Path(other.read_text().removeprefix("gitdir:").strip()) == record):
                return f"{other.parent} names it too"
        except (OSError, UnicodeDecodeError):
            continue
    return None


def _not_this_worktrees(clone: Path, worktree: Path) -> str | None:
    """Why the record a session's ``.git`` pointer leads to is not this
    worktree's, or None. A session writes its own pointer, so what it says
    decides nothing: what is there does. A record that names the same session's
    worktree at a path that is gone (a moved or restored data folder, another
    computer's view of it) is its own."""
    pointer = worktree / ".git"
    name = _worktree_metadata_name(worktree)
    records = clone / ".git" / "worktrees"
    try:
        said = pointer.read_text().strip()
    except (OSError, UnicodeDecodeError):
        said = ""
    if said.startswith("gitdir:"):
        named = Path(said.removeprefix("gitdir:").strip())
        if os.path.realpath(named) != os.path.realpath(records / name) and os.path.lexists(named):
            return f"its .git names {named}, which is not a record of this clone"
    record = records / name
    if name in ("", ".", "..") or record.is_symlink():
        return f"{name!r} is not a record"
    if not os.path.lexists(record):
        return None
    if record.is_dir() and not any(record.iterdir()):
        return _claims(clone, worktree, record)
    back = record / "gitdir"
    if not back.is_symlink() and back.is_file():
        other = Path(back.read_text(errors="replace").strip())
        if (os.path.realpath(other) == os.path.realpath(pointer)
                or (not os.path.exists(other) and other.parts[-3:] == pointer.parts[-3:])):
            return None
    return f"the record {name} does not name it back"


def _require_own_record(clone: Path, worktree: Path) -> None:
    """Refuse, before git or a mount uses it, a record that is not this
    worktree's (:func:`_not_this_worktrees`)."""
    why = _not_this_worktrees(clone, worktree)
    if why:
        raise WorkspaceError(f"{worktree}: {why}")


def _unfit_to_write(clone: Path, worktree: Path, record: Path, wanted: dict[str, str]) -> str | None:
    """Why a lost or partial record must not be written under *record*'s name."""
    if record.is_symlink() or (os.path.lexists(record) and not record.is_dir()):
        return "it is not a folder of its own"
    for name, text in wanted.items():
        entry = record / name
        if os.path.lexists(entry) and (entry.is_symlink() or not entry.is_file()
                                       or entry.read_text(errors="replace") != text):
            return f"its {name} is not what this worktree's would be"
    return _claims(clone, worktree, record)


def _write_new(folder: Path, files: dict[str, str]) -> None:
    """Write *files* into *folder*, which must be a folder and no link: each
    whole or not at all, and never over anything. Every write is made through
    the folder as it was opened, so what is put at its path later gets none."""
    held = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name, text in files.items():
            temp = f".writing-{os.urandom(8).hex()}"
            handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=held)
            try:
                with os.fdopen(handle, "w") as out:
                    os.fchmod(out.fileno(), 0o644)     # as git's own
                    out.write(text)
                os.link(temp, name, src_dir_fd=held, dst_dir_fd=held)
            finally:
                os.unlink(temp, dir_fd=held)
    finally:
        os.close(held)


def _heal_worktree_record(clone: Path, worktree: Path, branch: str, *,
                          git_timeout: int = 600) -> bool:
    """Write the record of *worktree* anew when *clone* has lost it (a
    ``git worktree prune`` inside the session's own container removes it). Only
    what is missing is written, so nothing that exists is changed, and no file
    of the worktree is. True when something was written. Refused, with a
    warning and nothing written, when the record could be another's."""
    pointer = worktree / ".git"
    try:
        if not stat.S_ISREG(os.lstat(pointer).st_mode):
            return False
        said = pointer.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return False
    records = clone / ".git" / "worktrees"
    record = Path(said.removeprefix("gitdir:").strip())
    if not said.startswith("gitdir:") or record.parent != records or record.name in ("", ".", ".."):
        return False
    # gitdir first: once it is there the record says whose it is.
    wanted = {"gitdir": f"{pointer}\n", "commondir": "../..\n", "HEAD": f"ref: refs/heads/{branch}\n"}
    with _spare_lock(clone):    # no spare is taken or built, no second repair runs
        missing = [name for name in wanted if not os.path.lexists(record / name)]
        # A repair that ended before the index was rebuilt is finished.
        if not missing and os.path.lexists(record / "index"):
            return False
        why = _unfit_to_write(clone, worktree, record, wanted)
        if why:
            logger.warning("workspace: %s's record %s is not written: %s", worktree, record.name, why)
            return False
        rc, _, _ = _git_output(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=clone)
        if rc != 0:
            raise WorkspaceError(f"{worktree} has lost its record and {branch} is not there to write it from")
        record.mkdir(exist_ok=True)
        _write_new(record, {name: wanted[name] for name in missing})
        if not os.path.lexists(record / "index"):
            # The index alone: the files stay as they are, and so does a merge
            # or cherry-pick under way, which ``git reset`` would end.
            _run_git(["read-tree", "HEAD"], cwd=worktree, timeout=git_timeout)
        differs = len(_run_git(["--no-optional-locks", "status", "--porcelain"],
                               cwd=worktree, timeout=git_timeout).splitlines())
    logger.warning("workspace: %s had lost its record; written anew on %s (%s), %d path(s) differ from it",
                   worktree, branch, ", ".join(missing) or "index", differs)
    return True


def create_worktree(
    managed_clone: Path,
    worktree_dir: Path,
    branch: str,
    *,
    refresh_existing: bool = False,
    git_timeout: int = 600,
    spares_dir: Path | None = None,
    preserve_existing: bool = False,
) -> Path:
    """Create a new worktree at ``worktree_dir`` on ``branch`` from the
    managed clone's current integration base.

    If the worktree already exists it is reused. Callers can request a safe
    refresh of stale launch leftovers via ``refresh_existing=True``. With
    *spares_dir*, a new branch starts from a ready spare when one exists
    (:func:`refill_worktree_spares`).
    """
    if preserve_existing and os.path.lexists(worktree_dir):
        if worktree_dir.is_symlink() or _copy_a_worktree_names(worktree_dir) != managed_clone:
            raise WorkspaceError(f"Git cannot identify the existing folder {worktree_dir.name}.")
    if worktree_dir.exists():
        if not (worktree_dir / ".git").exists():
            # The directory exists but is not a worktree — a partial removal
            # (interrupted rmtree, raced cleanup) left a husk. Empty husks
            # are recreated below; a husk with content needs a human — blind
            # recreation could bury data and ``git worktree add`` refuses
            # non-empty dirs anyway.
            if any(worktree_dir.iterdir()):
                # Quarantine, don't refuse. ``git worktree remove`` deletes
                # the .git link and unregisters the worktree BEFORE it fails
                # on files it cannot unlink, so a husk is unrecoverable by
                # retry -- no .git means no resolvable clone, which sends
                # cleanup down the rmtree path that already failed -- and it
                # blocks EVERY future launch of that session, permanently.
                # Renaming buries nothing: the tree stays on disk beside its
                # replacement for a human to inspect, and the launch
                # proceeds. auto-0908-130313 sat unresumable for an hour on
                # 2026-09-09 until this was done by hand.
                quarantine = worktree_dir.with_name(
                    f"{worktree_dir.name}.husk-{time.strftime('%Y%m%dT%H%M%S')}"
                )
                worktree_dir.rename(quarantine)
                logger.warning(
                    "workspace: %s was a husk (no .git, not empty) left by a "
                    "partial cleanup; moved aside to %s and recreating",
                    worktree_dir, quarantine,
                )
            else:
                worktree_dir.rmdir()
        else:
            # Only a resume heals. A refresh resets and cleans a worktree it
            # can read, so a fresh start leaves one without a record as it was.
            if not refresh_existing:
                _heal_worktree_record(managed_clone, worktree_dir, branch, git_timeout=git_timeout)
            _require_own_record(managed_clone, worktree_dir)
            if refresh_existing:
                _refresh_existing_worktree(
                    managed_clone,
                    worktree_dir,
                    branch,
                    git_timeout=git_timeout,
                )
            return worktree_dir
    worktree_dir.parent.mkdir(parents=True, exist_ok=True)
    # If the session branch already exists in the managed clone — typically
    # because a prior cleanup deleted its worktree but couldn't reach the
    # _delete_branch step (rmtree EACCES on root-owned __pycache__) — attach
    # a fresh worktree to the existing branch instead of failing with
    # "branch already exists". The branch may carry committed work the
    # operator wants to resume on top of; force-recreating would lose it.
    rc, _, _ = _git_output(
        ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=managed_clone,
    )
    if rc == 0:
        _add_worktree(managed_clone, worktree_dir, branch, timeout=git_timeout)
    else:
        base_ref = _repo_integration_base_ref(managed_clone)
        if spares_dir is not None and _take_spare(managed_clone, spares_dir, worktree_dir):
            try:
                _run_git([*_PARALLEL, "checkout", "-q", "-B", branch, base_ref],
                         cwd=worktree_dir, timeout=git_timeout)
                return worktree_dir
            except WorkspaceError:
                logger.warning("workspace: spare at %s could not switch to %s; "
                               "checking out normally", worktree_dir, branch, exc_info=True)
                _remove_spare(managed_clone, worktree_dir)
                # checkout -B may have created the branch (at base_ref) before
                # failing; attach to it rather than fail on "already exists".
                rc, _, _ = _git_output(
                    ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                    cwd=managed_clone,
                )
                if rc == 0:
                    _add_worktree(managed_clone, worktree_dir, branch, timeout=git_timeout)
                    return worktree_dir
        _add_worktree(managed_clone, worktree_dir, base_ref, new_branch=branch, timeout=git_timeout)
    return worktree_dir


def _update_readonly_clone(clone: Path, *, git_timeout: int = 600,
                           moved: Callable[[], None] | None = None) -> None:
    """Fast-forward the managed clone's working tree to the current base ref.

    Read-only repos are mounted directly from the managed clone, so the
    clone's own checkout must be current. We use ``checkout --detach`` so
    the clone stays on a detached HEAD and never conflicts with worktrees.
    """
    with _clone_lock(clone, moved):
        _run_git(
            ["checkout", "--force", "--detach", _repo_integration_base_ref(clone)],
            cwd=clone,
            timeout=git_timeout,
        )


def _repo_identity(url: str) -> tuple[str, str] | str:
    """Return a comparable canonical identity for a git repo location.

    URL-shaped values resolve to the ``(host, path)`` pair from
    :func:`parse_repo_url`; file-system paths fall back to a resolved
    absolute string so on-disk repos compare cleanly across symlinks and
    relative forms. Used to verify a host checkout's ``origin`` matches a
    workspace repo URL when ``base_source`` is set.
    """
    try:
        return parse_repo_url(url)
    except WorkspaceError:
        return str(Path(url).resolve())


def _enable_worktree_config(worktree: Path) -> None:
    """Turn on ``extensions.worktreeConfig`` for the worktree's managed clone.

    With the extension on, a bare clone's shared ``core.bare true`` applies
    to every linked worktree too, and each refuses to run ("must be run in a
    work tree"). As git-worktree(1) directs, it moves to the main worktree's
    ``config.worktree`` first. Idempotent.
    """
    copy = _copy_and_tree(worktree)["copy"]
    if (git_safe.read_setting(copy, "extensions.worktreeConfig") or "").lower() == "true":
        return
    if (git_safe.read_setting(copy, "core.bare") or "").lower() == "true":
        _set(copy, "core.bare", "true", worktree=copy)
        _set(copy, "core.bare", None)
    _set(copy, "extensions.worktreeConfig", "true")


COMMIT_SIGN_SHIM = os.environ.get("COMMIT_SIGN_SHIM", "/usr/local/bin/commit-sign-shim")


def commit_repo_slug(url: str) -> str:
    """The repository slug a commit policy is resolved for: the GitHub slug
    when one can be derived, else the worktree basename (a container's
    worktree setup and a VM session's launch bundle alike)."""
    try:
        from agents.capabilities.github.service import derive_repo_slug
        return derive_repo_slug(url)
    except Exception:
        return _worktree_basename(url)


def commit_identity(org: str | None) -> tuple[str, str] | None:
    """``(name, email)`` the operator declared for *org*'s session commits
    (``autonomy.commit.identity``, keyed by org slug), or None when there is
    no row: nothing is guessed (102 commits went out under a wrong name).
    agents/commit_author.py says who it is then."""
    if not org:
        return None
    try:
        from tools.graph import settings_ops
        from tools.graph.schemas.commit_identity import COMMIT_IDENTITY_SET_ID
        row = settings_ops.read_set_key(COMMIT_IDENTITY_SET_ID, org, org="personal", peers=[])
    except Exception:
        logger.exception("commit identity for %s unreadable", org)
        return None
    payload = (row or {}).get("payload") or {}
    name, email = str(payload.get("name") or "").strip(), str(payload.get("email") or "").strip()
    return (name, email) if name and email else None


def commit_policy_git_config(
    *,
    repo_slug: str,
    org: str | None = None,
    workspace_id: str | None = None,
    shim_path: str = COMMIT_SIGN_SHIM,
) -> tuple[list[tuple[str, str]], bool]:
    """The git config the workspace's resolved commit policy prescribes for a
    session's checkout of *repo_slug*: ``(entries, signing)``. The first entry
    is always ``autonomy.provenance.trailer`` (read by the commit-msg hook: a
    policy may forbid the Autonomy-Provenance trailer). When the policy
    requires a GPG signature (*signing*), the rest route an ordinary ``git
    commit`` through the signing shim (the operator reviews and signs in their
    browser; the agent never sees a key): ``commit.gpgSign``, ``gpg.program``,
    ``autonomy.sign.requireSignoff`` when it requires a sign-off, and the org
    signing identity for GitHub "Verified". Raises what the resolution raises.
    A container's worktree (:func:`configure_commit_signing`) and a VM
    session's clone (:func:`session_commit_setup`) both write these."""
    from tools.graph.commit_policy import resolve_commit_policy
    resolved = resolve_commit_policy(
        workspace_id=workspace_id, repo_slug=repo_slug, org=org,
    )
    payload = resolved.payload or {}
    author = payload.get("author_policy") or {}
    entries: list[tuple[str, str]] = [
        ("autonomy.provenance.trailer",
         "false" if author.get("provenance_trailer") is False else "true"),
    ]
    sig_req = str(payload.get("signature_requirement", "none"))
    if "gpg" not in sig_req:
        return entries, False
    entries += [("commit.gpgSign", "true"), ("gpg.program", shim_path)]
    if "signoff" in sig_req:
        # Read by the commit-msg hook (auto-append) and the shim (enforce).
        entries.append(("autonomy.sign.requireSignoff", "true"))
    # Org signing identity so GitHub shows "Verified" (committer email must
    # match a verified email on the key's account). Best-effort from policy.
    ident = payload.get("author_policy", {}).get("required_identity") or {}
    if isinstance(ident, dict):
        if ident.get("email"):
            entries.append(("user.email", str(ident["email"])))
            entries.append(("user.signingKey", str(ident["email"])))
        if ident.get("name"):
            entries.append(("user.name", str(ident["name"])))
    return entries, True


def configure_commit_signing(
    worktree: Path,
    *,
    repo_slug: str,
    org: str | None = None,
    workspace_id: str | None = None,
    shim_path: str = COMMIT_SIGN_SHIM,
    url: str | None = None,
) -> bool:
    """Configure a worktree to sign commits via the operator when its policy says so
    (:func:`commit_policy_git_config`). No session or worktree identity is
    written: the shim's bearer names the session and the dashboard finds the
    worktree from the commit. Returns True if signing was configured.
    Idempotent and best-effort — never raises into worktree setup.
    """
    try:
        entries, signing = commit_policy_git_config(
            repo_slug=repo_slug, org=org, workspace_id=workspace_id, shim_path=shim_path,
        )
        # The trailer is written per worktree: workspaces with different
        # policies share one managed clone, and a plain ``git config`` here
        # would set it for all of them (auto-61ii2). The shared value stays
        # as the fallback for worktrees set up before this.
        _enable_worktree_config(worktree)
        copy = _copy_and_tree(worktree)["copy"]
        _set(copy, *entries[0], worktree=worktree)
        # The author, per worktree: the managed clone's config is shared by
        # every session and any of them can write [user] there; a
        # config.worktree value wins over it. A signed policy that names the
        # identity (below) still wins.
        named = {e[0] for e in entries}
        ident = commit_identity(org)
        if ident is None and url and git_safe.read_setting(copy, "user.email") in (None, "", commit_author.STAND_IN):
            ident = commit_author.of(org, url)
        for key, value in zip(("user.name", "user.email"), ident or ()):
            if key not in named:
                _set(copy, key, value, worktree=worktree)
        if not signing:
            return False
        # Who is signing and in which worktree is never recorded here: git
        # config in a worktree is the managed clone's shared file, so a value
        # written for one session is read by every other (2026-10-08). The
        # shim's bearer names the session and the dashboard finds its
        # worktree from the commit. Clear what older setups left behind.
        for stale in ("autonomy.sign.session", "autonomy.sign.repo"):
            _set(copy, stale, None)
        for key, value in entries[1:]:
            _set(copy, key, value)
        if ("autonomy.sign.requireSignoff", "true") in entries:
            _install_commit_msg_hook(worktree)
        return True
    except Exception:
        logger.exception("configure_commit_signing failed for %s", worktree)
        return False


def session_commit_setup(
    *,
    repo_slug: str,
    repo_name: str,
    org: str | None = None,
    workspace_id: str | None = None,
    url: str | None = None,
) -> dict:
    """What a container's worktree setup writes into a writable checkout
    (:func:`configure_commit_signing`, :func:`_install_commit_msg_hook`,
    :func:`_install_invalidation_hooks`), for a VM session's clone, which the
    guest applies at bundle.apply (auto-5xjcf, graph://aaecb7c9-ab2 task 1):
    ``{"config": [[key, value], ...], "hooks": {name: script}}``, the same
    config entries and the same hook scripts. Best-effort as the container's:
    a policy that cannot be resolved contributes no config, and the hooks are
    still given."""
    try:
        entries, _signing = commit_policy_git_config(
            repo_slug=repo_slug, org=org, workspace_id=workspace_id,
        )
    except Exception:
        logger.exception("commit policy resolution failed for %s", repo_slug)
        entries = []
    # The author a container's worktree commits as (configure_commit_signing):
    # the operator's declared identity for the org. A VM's clone is
    # standalone, so without it the first commit fails "Author identity
    # unknown". A signed policy that names the identity still wins.
    set_keys = {e[0] for e in entries}
    ident = commit_identity(org) or (commit_author.of(org, url) if url else None)
    if ident:
        entries = [*entries, *((k, v) for k, v in
                               (("user.name", ident[0]), ("user.email", ident[1]))
                               if k not in set_keys)]
    hooks = {"commit-msg": _COMMIT_MSG_HOOK}
    hooks.update({name: _invalidation_hook_script(name) for name in _INVALIDATION_HOOK_NAMES})
    return {"config": [list(e) for e in entries] + [["autonomy.worktree.repo", repo_name]],
            "hooks": hooks}


# commit-msg hook: session-worktree commit hygiene, two independent self-gated
# steps. (1) Auto-append Signed-off-by when the commit policy requires it, so
# the agent never has to remember --signoff — gated on the same
# autonomy.sign.requireSignoff flag the shim enforces. (2) Stamp an
# Autonomy-Provenance trailer (the persona/session/turn locator minted by the
# dashboard) so the fast-forward merge carries per-commit session provenance to
# master — gated on the worktree being a session worktree (session/* branch or
# AUTONOMY_SESSION). Both steps are idempotent (interpret-trailers), best-effort
# (no failure ever blocks a commit — an unreachable dashboard degrades the
# stamp to a session-only locator), and the hook is self-marked so we never
# clobber a repo's own commit-msg hook. The hooks path is shared by every
# linked worktree of a managed clone (graph note c95f4a28-010), which is safe
# precisely because both steps gate on per-worktree state, not hook identity.
_COMMIT_MSG_HOOK_MARKER = "# autonomy-commit-msg-hook"
_LEGACY_SIGNOFF_HOOK_MARKER = "# autonomy-signoff-hook"
_COMMIT_MSG_HOOK = f"""#!/usr/bin/env bash
{_COMMIT_MSG_HOOK_MARKER} — Signed-off-by (policy-gated) + Autonomy-Provenance stamp.
set -uo pipefail

if [ "$(git config --get autonomy.sign.requireSignoff 2>/dev/null || true)" = "true" ]; then
  name="$(git config user.name 2>/dev/null || true)"
  email="$(git config user.email 2>/dev/null || true)"
  if [ -n "$email" ]; then
    git interpret-trailers --if-exists doNothing \\
      --trailer "Signed-off-by: ${{name}} <${{email}}>" --in-place "$1" || true
  fi
fi

session="${{AUTONOMY_SESSION:-}}"
if [ -z "$session" ]; then
  branch="$(git branch --show-current 2>/dev/null || true)"
  case "$branch" in session/*) session="${{branch#session/}}" ;; esac
fi
[ -n "$session" ] || exit 0
# The commit policy may forbid the trailer (author_policy.provenance_trailer).
[ "$(git config --get autonomy.provenance.trailer 2>/dev/null || true)" = "false" ] && exit 0
if git interpret-trailers --parse "$1" 2>/dev/null | grep -qi '^Autonomy-Provenance:'; then
  exit 0
fi
stamp=""
# A VM session holds no token: its dashboard calls go through the guest's
# relay, where the channel is the identity (no Authorization header).
auth=()
[ -n "${{CROSSTALK_TOKEN:-}}" ] && auth=(-H "Authorization: Bearer ${{CROSSTALK_TOKEN}}")
if [ -n "${{CROSSTALK_TOKEN:-}}" ] || [ "${{AUTONOMY_SESSION_BACKEND:-}}" = microvm ]; then
  stamp="$(curl -ks -m 5 ${{auth[@]+"${{auth[@]}}"}} \\
    "${{GRAPH_API:-https://localhost:8080}}/api/provenance-stamp?format=locator" \\
    2>/dev/null | tr -d '[:space:]' || true)"
fi
case "$stamp" in autonomy://*) ;; *) stamp="autonomy://-/${{session}}/-" ;; esac
git interpret-trailers --if-exists doNothing \\
  --trailer "Autonomy-Provenance: ${{stamp}}" --in-place "$1" || true
exit 0
"""


def _hooks_dir(worktree: Path) -> Path | None:
    """The folder of hooks of *worktree*'s copy, made when missing. None for a
    repository that isn't a copy of ours, or when a link stands in its place."""
    copy = _copy_and_tree(worktree)["copy"]
    if Path(copy).resolve() == Path(REPO_ROOT).resolve():
        return None
    hooks = Path(git_safe.git_folder(copy)) / "hooks"
    if hooks.is_symlink():
        return None
    hooks.mkdir(exist_ok=True)
    return hooks


def _hook_there(hook: Path) -> str | None:
    """What *hook* says; "" for one that isn't ours to read (a link, a very
    large file). None when there is none, or something that is no file."""
    try:
        found = hook.lstat()
        said = git_safe.file_text(hook, 1_000_000)
    except FileNotFoundError:
        return None
    if said is not None:
        return said
    return "" if stat.S_ISLNK(found.st_mode) or stat.S_ISREG(found.st_mode) else None


def _write_hook(hook: Path, script: str) -> None:
    """Puts *script* in *hook*'s place in one step; a link there is replaced, not followed."""
    fd, fresh = tempfile.mkstemp(dir=hook.parent, prefix=".hook-")
    with os.fdopen(fd, "w") as fh:
        fh.write(script)
        os.fchmod(fd, 0o755)
    os.replace(fresh, hook)


def _install_commit_msg_hook(worktree: Path) -> bool:
    """Install the combined commit-msg hook (signoff + provenance stamp).

    Best-effort — signing correctness is enforced by the shim and provenance
    degrades gracefully, so a failure here is non-fatal. Refuses to clobber a
    repo's own commit-msg hook; overwrites autonomy-managed revisions
    (current marker or the legacy signoff-only marker)."""
    try:
        hooks_dir = _hooks_dir(worktree)
        if hooks_dir is None:
            return False
        hook = hooks_dir / "commit-msg"
        existing = _hook_there(hook)
        if (
            existing is not None
            and _COMMIT_MSG_HOOK_MARKER not in existing
            and _LEGACY_SIGNOFF_HOOK_MARKER not in existing
        ):
            return False
        _write_hook(hook, _COMMIT_MSG_HOOK)
        return True
    except Exception:
        logger.exception("commit-msg hook install failed for %s", worktree)
        return False


_INVALIDATION_HOOK_MARKER = "# autonomy-worktree-invalidation-hook"
_INVALIDATION_HOOK_NAMES = (
    "post-commit", "post-rewrite", "post-checkout", "post-merge",
)


def _invalidation_hook_script(name: str) -> str:
    """Return a chained, failure-isolated semantic invalidation hook."""
    reason = name.replace("-", "_")
    return f"""#!/usr/bin/env bash
{_INVALIDATION_HOOK_MARKER} {name}
set +e
preserved="$0.autonomy-preserved"
preserved_status=0
if [ -x "$preserved" ]; then
  "$preserved" "$@"
  preserved_status=$?
fi
session="${{AUTONOMY_SESSION:-}}"
if [ -z "$session" ]; then
  branch="$(git branch --show-current 2>/dev/null || true)"
  case "$branch" in session/*) session="${{branch#session/}}" ;; esac
fi
repo="$(git config --get autonomy.worktree.repo 2>/dev/null || true)"
# A VM session holds no token: the relay's channel is its identity.
auth=()
[ -n "${{CROSSTALK_TOKEN:-}}" ] && auth=(-H "Authorization: Bearer ${{CROSSTALK_TOKEN}}")
if [ -n "$session" ] && [ -n "$repo" ] && {{ [ -n "${{CROSSTALK_TOKEN:-}}" ] || [ "${{AUTONOMY_SESSION_BACKEND:-}}" = microvm ]; }}; then
  (curl -ks --connect-timeout 0.1 --max-time 0.25 --retry 0 \
    -X POST "${{auth[@]}}" \
    -H "Content-Type: application/json" \
    --data '{{"reason":"{reason}"}}' \
    "${{GRAPH_API:-https://localhost:8080}}/api/worktrees/${{session}}/${{repo}}/invalidate" \
    >/dev/null 2>&1 &) >/dev/null 2>&1
fi
exit "$preserved_status"
"""


def _install_invalidation_hooks(worktree: Path, repo_name: str) -> bool:
    """Install idempotent wrappers while preserving repository hooks exactly."""
    try:
        hooks_dir = _hooks_dir(worktree)
        if hooks_dir is None:
            return False
        _set(_copy_and_tree(worktree)["copy"], "autonomy.worktree.repo", repo_name)
        for name in _INVALIDATION_HOOK_NAMES:
            hook = hooks_dir / name
            preserved = hooks_dir / f"{name}.autonomy-preserved"
            existing = _hook_there(hook)
            if existing is not None and _INVALIDATION_HOOK_MARKER not in existing:
                if os.path.lexists(preserved):
                    logger.warning(
                        "refusing invalidation hook install: %s and %s exist",
                        hook, preserved,
                    )
                    return False
                os.replace(hook, preserved)
            _write_hook(hook, _invalidation_hook_script(name))
        return True
    except Exception:
        logger.exception("worktree invalidation hook install failed for %s", worktree)
        return False


def _ensure_declared_local_repo(repo) -> None:
    """Create a declared-but-missing local repository at first launch.

    The declaration itself is the authority: ``local_path`` says this is
    a local-first repository, so a missing path can only mean "not
    created yet" — the launcher creates it (bare, ``main``, initial
    commit) exactly as the workspace-create API does, wherever it was
    declared. A path that exists but is not a bare repository stays a
    hard error.
    """
    if not repo.local_path:
        return
    path = Path(repo.local_path)
    if path.exists():
        return
    created_path, created = create_local_repository(path)
    if created:
        logger.info(
            "workspace: created declared local repo %s at first launch",
            created_path,
        )


def prepare_session_mounts(
    workspace: WorkspaceV1,
    session_name: str,
    *,
    repos_dir: Path = REPOS_DIR,
    worktrees_dir: Path = WORKTREES_DIR,
    refresh_existing_worktree: bool = False,
    progress_callback: Callable[[int, int, str], None] | None = None,
    git_timeout: int = 600,
    worktree_spares: bool = False,
    moved: Callable[[], None] | None = None,
    resumed: bool = False,
    resume_notices: list[str] | None = None,
    previous_repo_mounts: list[str] | None = None,
) -> dict[str, str]:
    """Prepare clones + worktrees for ``workspace`` and return launch_session mounts.

    ``resumed``: the session goes on with what is here. A repository whose
    folder is here and whole is neither fetched nor changed, so it needs no
    network, no secret, and waits for nobody else's fetch. One that isn't is
    prepared as at a first start.

    ``worktree_spares`` starts new session branches from ready spare
    worktrees under ``<worktrees_dir>/../worktree-spares`` and refills them
    in the background afterwards.

    The returned dict maps host paths to ``container_path[:mode]`` strings,
    suitable for ``launch_session(mounts=...)``.

    Broken enabled capabilities are omitted by composition and reported in
    ``workspace.capability_issues``. They never block preparation of the base
    workspace: an invalid optional integration must not lock the operator out
    of starting a session that can repair it.

    ``progress_callback`` (auto-ja51w): optional ``(repo_index, total_repos,
    repo_name) -> None`` called once per repo as each completes. Used by
    ``api_session_create`` to broadcast per-repo progress to the SSE registry
    while this function runs inside ``asyncio.to_thread``. Callback exceptions
    are swallowed — progress reporting must never break the actual mount prep.
    ``moved`` is told, from any thread, while a repository's code is coming.
    What it raises ends the fetch.
    """
    if workspace.capability_issues:
        logger.warning(
            "workspace %s: continuing launch without %d invalid enabled "
            "capability chain(s): %s",
            workspace.id,
            len(workspace.capability_issues),
            "; ".join(issue.detail for issue in workspace.capability_issues),
        )
    mounts: dict[str, str] = {}
    total = len(workspace.repos)
    # Resolve existing folders before fetching any source. The configured
    # address can change while the worktree still belongs to its original clone.
    kept: dict[int, Path] = {}
    original_urls: dict[int, str] = {}
    if resumed:
        claimed = set()
        missing_worktree = False
        for repo in workspace.repos:
            clone = managed_clone_path(repo.url, repos_dir=repos_dir)
            if not repo.writable:
                if clone.exists() and _whole(clone):
                    kept[id(repo)] = clone
                continue
            name = _worktree_basename(repo.url)
            worktree = _session_worktree_dir(worktrees_dir, session_name, name)
            legacy = worktree.parent / name
            unique = worktree.parent / f"{name}-{session_name}"
            if worktree in claimed or (os.path.lexists(legacy) and os.path.lexists(unique)):
                raise WorkspaceError(f"More than one repository or folder matches {name}.")
            claimed.add(worktree)
            if not os.path.lexists(worktree) and not os.path.lexists(legacy):
                missing_worktree = True
                continue
            if worktree.is_symlink() or not (worktree / ".git").is_file():
                raise WorkspaceError(f"Git cannot identify the existing folder for {name}.")
            existing = _find_managed_clone_for_worktree(worktree)
            if existing is None or not _whole(worktree):
                # A lost registration on the same clone can still be repaired
                # by the existing create_worktree path.
                if _copy_a_worktree_names(worktree) == clone and not _resolve_gitdir(worktree):
                    continue
                raise WorkspaceError(f"Git cannot read the existing worktree for {name}.")
            kept[id(repo)] = existing
            if existing.resolve() != clone.resolve():
                original = recorded_address(existing) or str(existing)
                original_urls[id(repo)] = original
                if resume_notices is not None:
                    old_host = "a local repository" if _is_local_url(original) else parse_repo_url(original)[0]
                    new_host = "a local repository" if repo.local_path else parse_repo_url(repo.url)[0]
                    resume_notices.append(
                        f"The {name} worktree comes from {old_host}. The workspace now names {new_host}."
                    )

        session_dir = worktrees_dir / session_name
        if session_dir.is_dir():
            unmatched = sorted(
                folder.name for folder in session_dir.iterdir()
                if folder not in claimed and os.path.lexists(folder / ".git")
            )
            if unmatched and missing_worktree:
                raise WorkspaceError(
                    f"Git cannot match the existing folders to the workspace: {', '.join(unmatched)}."
                )
            if resume_notices is not None:
                for folder in unmatched:
                    name = _logical_repo_name(folder, session_name)
                    resume_notices.append(f"The workspace no longer lists {name}. Its folder is still on disk.")


    def _clone(repo) -> Path | None:
        here = kept.get(id(repo))
        if here is not None:
            if repo.writable:
                worktree = _session_worktree_dir(worktrees_dir, session_name, _worktree_basename(repo.url))
                _require_own_record(here, worktree)
                _drop_locks_from_before(here / ".git" / "worktrees" / _worktree_metadata_name(worktree))
                _drop_locks_from_before(here / ".git")
            return here
        try:
            _ensure_declared_local_repo(repo)
            return ensure_managed_clone(
                repo.url,
                repos_dir=repos_dir,
                git_timeout=git_timeout,
                org=getattr(workspace, "graph_project", None),
                **({"moved": moved} if moved else {}),
            )
        except WorkspaceError:
            if not resumed or previous_repo_mounts is None or repo.mount in previous_repo_mounts:
                raise
            logger.warning("Resume could not fetch the repository for %s", repo.mount)
            return None

    with ThreadPoolExecutor(max_workers=max(1, total)) as pool:
        clones = list(pool.map(_clone, workspace.repos))
    for idx, (repo, clone) in enumerate(zip(workspace.repos, clones)):
        if clone is None:
            if resume_notices is not None:
                resume_notices.append(
                    f"The session started without {_worktree_basename(repo.url)} because Git could not fetch it."
                )
            continue
        if repo.writable:
            worktree = _session_worktree_dir(
                worktrees_dir, session_name, _worktree_basename(repo.url),
            )
            spares_dir = worktrees_dir.parent / "worktree-spares" if worktree_spares else None
            if id(repo) not in kept:
                create_worktree(
                    clone,
                    worktree,
                    f"session/{session_name}",
                    refresh_existing=refresh_existing_worktree and not resumed,
                    git_timeout=git_timeout,
                    spares_dir=spares_dir,
                    preserve_existing=resumed,
                )
                if resumed and not _whole(worktree):
                    raise WorkspaceError(f"Git cannot read the worktree for {worktree.name}.")
                if spares_dir is not None:
                    start_worktree_spare_refill(clone, spares_dir, git_timeout=git_timeout)
                if _local_workspace_target_for_clone(clone) is not None:
                    # API-managed repos have no operator-level Git config to
                    # inherit. Make a brand-new workspace commit-ready without
                    # mutating global or host configuration.
                    _set(clone, "user.name", "Autonomy Workspace")
                    _set(clone, "user.email", "workspace@local")
            source_url = original_urls.get(id(repo), repo.url)
            # If the workspace's commit policy requires a GPG signature, wire the
            # worktree to sign via the operator's browser (best-effort; a policy
            # that doesn't require signing writes nothing, and any failure is
            # swallowed so it never breaks mount prep).
            configure_commit_signing(
                worktree,
                repo_slug=commit_repo_slug(source_url),
                org=getattr(workspace, "graph_project", None),
                workspace_id=getattr(workspace, "workspace_id", None)
                or getattr(workspace, "id", None),
                url=source_url,
            )
            # Every session commit gets an Autonomy-Provenance trailer so the
            # fast-forward merge carries persona/session/turn to master.
            _install_commit_msg_hook(worktree)
            _install_invalidation_hooks(
                worktree, _worktree_basename(repo.url),
            )
            mounts[Ours(worktree)] = repo.mount
            # The worktree's record names <worktree>/.git. With that file there
            # inside the container too, ``git worktree prune`` run in the
            # session finds nothing to take: without it, it removed the
            # session's own record.
            mounts[Ours(worktree / ".git")] = f"{worktree / '.git'}:ro"
            # Worktree's .git file points at an absolute host path inside the
            # managed clone — mount the clone at that same path (rw) so the
            # container can resolve it and so ``git add``/``commit`` can
            # write the worktree's per-worktree git state (index, refs) that
            # lives at ``<clone>/.git/worktrees/<name>/``.
            mounts[Ours(clone)] = str(clone)
            # Its git folder is a mount of its own, so that nobody in the
            # container can move it, with the protected folder below in it.
            mounts[Ours(clone / ".git")] = str(clone / ".git")
            # Protect the bare clone's shared worktree metadata from cross-
            # container corruption (e.g. an in-container ``git worktree prune``
            # that decides every sibling session's host path is missing).
            # The parent ``.git/worktrees/`` is bind-mounted read-only on top
            # of the clone mount; the container's own session metadata subdir
            # is then bind-mounted read-write on top of that, so normal git
            # ops in this worktree (``add``/``commit`` writing index/HEAD/refs
            # into ``<clone>/.git/worktrees/<name>/``) still work while
            # ``prune``/``add``/``remove`` against siblings fails with EACCES.
            git_worktrees_dir = clone / ".git" / "worktrees"
            own_metadata_name = _worktree_metadata_name(worktree)
            # Never another's record, whatever the worktree's pointer says.
            _require_own_record(clone, worktree)
            # Guard the isolation boundary this mount pair establishes: the
            # read-write metadata mount is keyed on the registration NAME, so
            # if a sibling session's worktree resolves to the same name this
            # container would receive read-write access to that sibling's
            # registration while believing it is its own (bead auto-jbz67).
            # Unique basenames make this impossible for new worktrees, but a
            # legacy collision could still exist — detect and log it loudly
            # here rather than letting the container fail 128 at git setup.
            _warn_on_metadata_collision(
                clone, own_metadata_name, worktree,
                worktrees_dir=worktrees_dir,
            )
            mounts[Ours(git_worktrees_dir)] = f"{git_worktrees_dir}:ro"
            mounts[Ours(git_worktrees_dir / own_metadata_name)] = str(
                git_worktrees_dir / own_metadata_name
            )
        else:
            if id(repo) not in kept:
                _update_readonly_clone(clone, git_timeout=git_timeout, **({"moved": moved} if moved else {}))
            mounts[Ours(clone)] = f"{repo.mount}:ro"
        if progress_callback is not None:
            try:
                progress_callback(idx + 1, total, _worktree_basename(repo.url))
            except Exception:
                logger.debug(
                    "prepare_session_mounts: progress_callback raised — swallowing",
                    exc_info=True,
                )
    _apply_workspace_mount_settings(workspace, mounts, session_name=session_name)
    # Explicit live-host-root opt-in (auto-j3oj3): a workspace that stated a
    # reason gets the LIVE platform checkout — data/ included — read-only at
    # the platform path, overriding the launcher's snapshot default. A repo
    # already claiming /workspace/repo contradicts the opt-in; fail the
    # launch rather than let docker pick a winner.
    if getattr(workspace, "host_root_mount_reason", None):
        claimed = {spec.split(":", 1)[0] for spec in mounts.values()}
        if "/workspace/repo" in claimed:
            raise WorkspaceError(
                f"workspace {workspace.id!r}: host_root_mount conflicts with "
                "a repo or mount already at /workspace/repo"
            )
        logger.warning(
            "workspace %s: mounting LIVE host root at /workspace/repo — "
            "stated reason: %s",
            workspace.id, workspace.host_root_mount_reason,
        )
        mounts[str(REPO_ROOT)] = "/workspace/repo:ro"
    return mounts


def _orgs_mount_context(topo) -> "tuple[str, str | None, bool] | None":
    """Where the autonomy-orgs pool lives in the node's OWN frame, and how to
    translate a resolved path in that frame to a host path the daemon can bind.

    Returns ``(node_view_root, host_source, is_host_process)``:

    * host-process (dev): the node's view IS the host, so the pool is a real
      path under DATA_ROOT and there is nothing to translate (host_source None).
    * containerized: the autonomy-orgs volume's container mount point plus its
      host source, both from vm8qh's cached self-inspection — no docker call
      per launch. host_source may be None if self-inspect found no Source; the
      caller REFUSES in that case (never binds the node-container path).

    Returns ``None`` on a containerized node that has NO autonomy-orgs volume:
    the caller must refuse rather than hand the daemon a node-container path it
    would fabricate on the host (the fabrication bug, one layer down).
    """
    if topo.is_host_process:
        # DATA_DIR/org-mounts, NOT DATA_DIR/orgs: the latter already holds the
        # per-org DATABASES (orgs/<org>.db). autonomy-orgs (the mountable pool)
        # and autonomy-data (secret-bearing, never session-mountable) are SEPARATE
        # volumes on a node, so they get separate names in the dev frame too —
        # otherwise dev merges them into one tree and can't catch a mistake prod
        # would (the epic's core failure shape). The subpath is then the same
        # string in both frames.
        return str(DATA_DIR / "org-mounts"), None, True
    for v in topo.volumes:
        if v.name == ORGS_VOLUME_NAME:
            return v.mount_point, (v.host_source or None), False
    return None


def _machine_located_mount_source(key: str, org: str) -> str | None:
    """Where THIS machine says a machine-located mount sits.

    The org row declares that the mount exists; an ``autonomy.artifact-path``
    row keyed ``<org>:<mount-name>`` in this machine's own store says where.
    Returns None when this machine does not declare it — including when no
    machine store exists here at all — which simply means this machine does
    not have the mount.
    """
    from tools.graph import ops
    from tools.graph.db import GraphDBMissing
    from agents.workspace_settings import ARTIFACT_PATH_SET_ID

    mount_name = key.split(":", 1)[1] if ":" in key else key
    try:
        row = ops.read_set_key(
            ARTIFACT_PATH_SET_ID, f"{org}:{mount_name}", org="machine", peers=[],
        )
    except GraphDBMissing:
        return None
    path = ((row or {}).get("payload") or {}).get("path")
    if not isinstance(path, str) or not path:
        return None
    # Where the paths are this process's own, a link is what it leads to.
    return os.path.realpath(path) if mount_plan.discover_topology().is_host_process else os.path.normpath(path)


def folders_of_this_machine(workspace: WorkspaceV1) -> list[str]:
    """The folders that this machine's own list gives *workspace*: the sources
    :func:`_apply_workspace_mount_settings` mounts for its machine-located mounts."""
    found = []
    for key, rs in (getattr(workspace, "mounts", None) or {}).items():
        payload = rs.payload
        if (_pinned_elsewhere(payload) is None and getattr(payload, "shared_folder", None) is None
                and payload.subpath is None and workspace.graph_project):
            source = _machine_located_mount_source(key, workspace.graph_project)
            if source is not None:
                found.append(source)
    return found


def _mount_is_node_storage(payload) -> bool:
    """A writable directory mount is STORAGE the node provides.

    A ``kind: dir, mode: rw`` mount cannot mean operator-supplied content:
    content the workspace only reads is declared ``ro``, and a writable
    directory needs no content to be correct — an empty directory IS its
    correct provisioning. So the declaration is the authority (the same
    rule :func:`_ensure_declared_local_repo` applies to repositories): a
    missing target means "not created yet", not "refuse the launch".
    ``ro`` and ``kind: file`` mounts stay refuse-on-missing — creating an
    empty stand-in for expected content (a license file, a dataset) would
    make the launch succeed and the workspace fail later, wrongly and
    quietly.
    """
    return payload.kind == "dir" and payload.mode == "rw"


def _local_machine_id() -> str | None:
    """This machine's durable fleet machine id, or None before enrollment."""
    try:
        from tools.network import machine_boot

        return machine_boot.machine_id()
    except Exception:
        logger.debug("workspace: machine id unavailable", exc_info=True)
        return None


def _machine_label(machine_id: str) -> str:
    try:
        from tools.network import fleet_machine_profile

        label = fleet_machine_profile.names().get(machine_id)
    except Exception:
        label = None
    return label or machine_id[:12]


def _pinned_elsewhere(payload) -> str | None:
    """The machine id a ``machine`` mount is pinned to when that is not this
    machine, else None (auto-83bfo). A pinned mount is enforced only on its
    machine; an unpinned one keeps meaning "each machine provides its own"
    and is enforced everywhere. A machine that does not know its own id
    (not enrolled) cannot tell, so it enforces, as before."""
    pin = getattr(payload, "machine_id", None)
    if not pin or getattr(payload, "visibility", "machine") != "machine":
        return None
    local = _local_machine_id()
    if local is None or local == pin:
        return None
    return pin


def _resolve_org_mount(key, rs, orgs_ctx, org, *, create_missing=False):
    """Resolve one rev-2 mount to ``(host_path, container_spec, node_path)``.

    The hybrid resolver (graph b20f2468-b12): build
    ``orgs/<authenticated-org>/<subpath>`` in the node's own frame, realpath it
    and REFUSE if it escapes the org tree (a planted symlink reaching a sibling
    org), check the target's type against ``kind`` (refuse present-but-wrong-
    type), then TRANSLATE the node-frame path to a host path for the bind. The
    org comes from session identity, never the payload. Returns ``None`` for an
    optional mount whose target is absent.

    ``create_missing`` (launch path only — readiness stays a pure read):
    an absent target that :func:`_mount_is_node_storage` classifies as
    node-provided storage is created inside the already-guarded org tree
    instead of refused.
    """
    payload = rs.payload
    subdesc = f"orgs/{org}/{payload.subpath}"

    if orgs_ctx is None:
        # Containerized node without the autonomy-orgs volume: cannot resolve a
        # host path without fabricating one. Refuse loudly (deploy auto-m7vh7).
        raise WorkspaceMountFrameError(
            mount_key=key,
            reason=(
                "autonomy-orgs volume is not mounted on this node; refusing to "
                "resolve a workspace mount rather than fabricate a host path"
            ),
        )
    node_root, host_source, is_host_process = orgs_ctx

    # On a containerized node host_source is REQUIRED and must be absolute — it is
    # the only thing that maps the node-container view to a real host path. Its
    # absence is NOT the host-process case (view == host); binding the node path
    # would fabricate on the host. Refuse. Only host-process legitimately has no
    # host_source, and there the node view IS the host.
    if not is_host_process and (not host_source or not os.path.isabs(host_source)):
        raise WorkspaceMountFrameError(
            mount_key=key,
            reason=(
                "autonomy-orgs host source is unknown or not absolute on this node; "
                "refusing rather than bind a node-container path the daemon would "
                "fabricate on the host"
            ),
        )
    # org is the authenticated identity segment; guard it as one clean component.
    if os.sep in org or org in ("", ".", ".."):
        raise WorkspaceMountInvalidError(
            mount_key=key, reason=f"invalid org segment {org!r} for a scoped mount")

    node_real = os.path.realpath(node_root)
    # The org root must be the LITERAL direct child of the pool root — not itself
    # a symlink redirecting elsewhere, or the "authorized boundary" is attacker-
    # movable (orgs/<me> -> orgs/<other-org> would make a sibling's tree look
    # in-bounds). Validate that BEFORE trusting org_real as the boundary.
    org_real = os.path.realpath(os.path.join(node_root, org))
    if org_real != os.path.join(node_real, org):
        raise WorkspaceMountInvalidError(
            mount_key=key,
            reason=f"org root for {org!r} is redirected (symlink) — refused")

    # realpath the target IN THE NODE'S FRAME; a component symlinking out of the
    # org tree is caught here — the attack that killed "just bind the constructed
    # path". (The container_path guard lives at the schema: absolute, normalized.)
    resolved = os.path.realpath(os.path.join(node_root, org, payload.subpath))
    if resolved != org_real and not resolved.startswith(org_real + os.sep):
        raise WorkspaceMountInvalidError(
            mount_key=key,
            reason=(
                f"subpath {payload.subpath!r} resolves outside {org!r}'s tree "
                f"(symlink or traversal escape) — refused"
            ),
        )

    # existence + STRICT type: absent vs present-but-wrong-type vs ok. kind=file
    # means a regular file (S_ISREG) and kind=dir a directory (S_ISDIR) — a FIFO,
    # socket or device passing as a "file" is the same succeeds-by-exit/wrong-by-
    # content class kind exists to catch. os.path.isfile/isdir are exactly those
    # stat checks (and follow the already-resolved, symlink-free path).
    if not os.path.exists(resolved):
        if create_missing and _mount_is_node_storage(payload):
            # The containment guard above already proved `resolved` sits
            # inside this org's tree, so every intermediate directory this
            # creates does too.
            os.makedirs(resolved, exist_ok=True)
            logger.info(
                "workspace: created node-storage mount %s (%s) at first use",
                key, subdesc,
            )
        elif payload.required:
            raise WorkspaceMountMissingError(
                mount_key=key, origin_org=rs.org, state=rs.state,
                host_path=subdesc, container_path=payload.container_path,
            )
        else:
            logger.debug(
                "workspace: optional mount %s absent (%s) — skipping", key, subdesc,
            )
            return None
    if payload.kind == "dir" and not os.path.isdir(resolved):
        raise WorkspaceMountInvalidError(
            mount_key=key, reason=f"declares kind=dir but {subdesc} is not a directory")
    if payload.kind == "file" and not os.path.isfile(resolved):
        raise WorkspaceMountInvalidError(
            mount_key=key, reason=f"declares kind=file but {subdesc} is not a regular file")

    # (c) TRANSLATE node-frame -> host path. On a containerized node the node's
    # view is a container path meaningless to the daemon; rebase it onto the
    # volume's host source. On host-process the view IS the host.
    #
    # LOCAL VOLUME DRIVER ASSUMPTION (a trust boundary, not a detected condition):
    # rebasing onto host_source TRUSTS that autonomy-orgs is a local-driver volume
    # whose docker-reported Source is a concrete path bind-mountable on THIS daemon
    # host (the default `local` driver). The guard above only catches the cases it
    # actually can — a missing or relative Source — and refuses those early. It
    # does NOT certify usability: a non-local driver (NFS, cloud, CSI, plugin) can
    # report an ABSOLUTE Source/Mountpoint that is not a usable local bind, and no
    # arithmetic here detects that. Non-local drivers are simply UNSUPPORTED; the
    # strict `--mount type=bind` emission is the backstop — it at least refuses the
    # launch if the translated Source does not exist, rather than fabricating one.
    if is_host_process:
        host_path = resolved
    else:
        host_path = os.path.join(host_source, os.path.relpath(resolved, node_real))
    # DECLARE strict-bind provenance on the spec itself (BindRefuseMissing): the
    # emission MUST be `--mount type=bind` (refuse-missing), never `-v` (which
    # fabricates a vanished source). Carried through the mount dict to
    # build_mount_plan explicitly — never rediscovered by comparing this
    # daemon-host path in the node frame, which is the wrong-frame op this epic
    # removes.
    container_spec = mount_plan.BindRefuseMissing(f"{payload.container_path}:{payload.mode}")
    return host_path, container_spec, resolved


@dataclass(frozen=True)
class VolumeMountReadinessIssue:
    """A schema-hook finding produced by the launch mount resolver."""

    kind: str
    detail: str
    field: str
    subject: str
    looked_in: str
    severity: str = "blocking"
    frame: str = "platform-host-volume"
    remediation_id: str = "workspace.declared-path.v1"
    remediation_params: dict = field(default_factory=dict)
    #: The declaring row's own display text, as separate fields so a reader
    #: (the workspace doctor, the settings cards) never parses ``detail``.
    name: str = ""
    description: str = ""
    help: str = ""


#: The host-setup step that makes shared-folder working paths propagate.
SHARED_FOLDER_PROPAGATION_FIX = (
    "mount --bind {root} {root} && mount --make-rshared {root}"
)


def _check_shared_folder_propagation(*, key: str, typed):
    """An advisory when the shared-folders store's mount, in the Docker
    daemon's frame, is neither shared nor slave: sessions still launch and
    read the folder, but a working copy mounted at lease time would not
    appear in a running one. Silent when the probe cannot run (nothing is
    known) or the mount propagates."""
    from tools.network.shared_folders import paths as folder_paths

    try:
        root = folder_paths.store_root()
        root.mkdir(parents=True, exist_ok=True)
        daemon_root = _daemon_frame_source(root)
        if not daemon_root:
            return ()
        from agents.session_launcher import daemon_propagating_cached
        found = daemon_propagating_cached([daemon_root])
    except Exception:
        logger.debug("shared-folder propagation check failed", exc_info=True)
        return ()
    if found is None or daemon_root in found:
        return ()
    fix = SHARED_FOLDER_PROPAGATION_FIX.format(root=daemon_root)
    return (VolumeMountReadinessIssue(
        "shared_folder_not_propagating",
        f"shared folder {typed.shared_folder}: {daemon_root} is not a shared "
        f"mount on the Docker host, so a lease's working copy cannot appear "
        f"in a running session (reading is unaffected). Fix on the host, once "
        f"per boot: {fix}",
        "shared_folder",
        key,
        f"mount propagation of {daemon_root} in the Docker daemon's frame",
        "advisory",
        frame="platform-host",
        remediation_id="",
        remediation_params={},
        name=typed.name or "",
        description=typed.description or "",
        help=typed.help or "",
    ),)


def _check_machine_located_mount_readiness(*, key: str, typed, org: str):
    """Findings for a machine-located mount, on THIS machine's terms.

    The finding names the exact artifact-path row to write, so the step
    that would have said "provision this" is never skipped: a machine
    without the row does not have the mount (advisory when optional,
    blocking when required), and a row whose path is absent or of the
    wrong type is a provisioning error either way.
    """
    mount_name = key.split(":", 1)[1] if ":" in key else key
    subject = f"autonomy.artifact-path {org}:{mount_name}"
    source = _machine_located_mount_source(key, org)
    if source is None:
        return (VolumeMountReadinessIssue(
            "missing_path",
            f"this machine declares no location for the mount — write "
            f"{subject} with the local path, or leave it absent if this "
            f"machine does not have the content",
            "path",
            subject,
            "this machine's own store",
            "blocking" if typed.required else "advisory",
            frame="platform-host",
        ),)
    if not mount_plan.discover_topology().is_host_process:
        # The declared path is in the daemon's frame; a containerized node
        # cannot stat it. Say so rather than answer from the wrong
        # filesystem — the launch preflight verifies it in the right frame.
        return (VolumeMountReadinessIssue(
            "unanswerable_here",
            f"cannot verify {source!r} from a containerized node; the "
            f"launch preflight checks it in the daemon's frame",
            "path",
            source,
            "the daemon host's filesystem",
            frame="container-fs",
        ),)
    exists = os.path.exists(source)
    if not exists:
        return (VolumeMountReadinessIssue(
            "missing_path",
            f"{subject} points at {source!r}, which is not present",
            "path",
            source,
            "this machine's filesystem",
            "blocking" if typed.required else "advisory",
            frame="platform-host",
        ),)
    if typed.kind == "dir" and not os.path.isdir(source):
        return (VolumeMountReadinessIssue(
            "invalid_mount",
            f"declares kind=dir but {source} is not a directory",
            "path", source, "this machine's filesystem",
            frame="platform-host",
        ),)
    if typed.kind == "file" and not os.path.isfile(source):
        return (VolumeMountReadinessIssue(
            "invalid_mount",
            f"declares kind=file but {source} is not a regular file",
            "path", source, "this machine's filesystem",
            frame="platform-host",
        ),)
    return ()


def check_org_mount_readiness(*, key: str, payload: dict, org: str):
    """Check a VOLUME-origin mount through the exact launch resolver.

    Presence and containment are blocking.  A present but empty FILE is
    advisory (a zero-byte stub is likely unprovisioned); an empty DIRECTORY is
    ready — it is a valid mount target and binds fine, so emptiness there is
    not a finding.  A node that cannot see/translate ``autonomy-orgs`` reports
    an unanswered question instead of guessing from the wrong filesystem.
    """
    from types import SimpleNamespace
    from tools.graph.schemas.mount import WorkspaceMountV5

    typed = WorkspaceMountV5.model_validate(payload)
    pinned = _pinned_elsewhere(typed)
    if pinned is not None:
        # Its data lives on another machine; this one launches without it.
        label = _machine_label(pinned)
        # No remediation: nothing is to be provisioned HERE -- the data is
        # on the pinned machine (sharing it is a later design). The default
        # workspace.declared-path.v1 ("provision the path") would be wrong,
        # and it supports neither this kind nor any params.
        what = " — ".join(t for t in (typed.name, typed.description) if t)
        return (VolumeMountReadinessIssue(
            "machine_mount_elsewhere",
            f"machine-local mount pinned to {label} ({pinned[:12]}); this "
            f"machine launches without it" + (f" ({what})" if what else ""),
            "machine_id",
            key,
            "the mount row's pinned machine",
            "advisory",
            frame="platform-host",
            remediation_id="",
            remediation_params={},
            name=typed.name or "",
            description=typed.description or "",
            help=typed.help or "",
        ),)
    if typed.shared_folder is not None:
        # The machine's copy is created at launch and filled by the folder
        # service; launch never waits for it, so there is nothing to provision
        # and nothing blocking. Its sync status is the folder service's. The
        # one thing to check is the host: a lease's working copy reaches a
        # running session only through mount propagation.
        return _check_shared_folder_propagation(key=key, typed=typed)
    if typed.subpath is None:
        return _check_machine_located_mount_readiness(key=key, typed=typed, org=org)
    subject = f"orgs/{org}/{typed.subpath}"
    rs = SimpleNamespace(payload=typed, org=org, state="")
    try:
        resolved_mount = _resolve_org_mount(
            key, rs, _orgs_mount_context(mount_plan.discover_topology()), org,
        )
    except WorkspaceMountFrameError as exc:
        return (VolumeMountReadinessIssue(
            "unanswerable_here",
            f"cannot answer whether {subject!r} is present: {exc.reason}",
            "subpath",
            subject,
            "a process without a usable autonomy-orgs volume view",
            frame="container-fs",
        ),)
    except WorkspaceMountMissingError:
        if _mount_is_node_storage(typed):
            # Readiness is a pure read; the launch path creates this
            # node-provided storage directory itself, so its absence is
            # provisioning-not-done, never launch-blocking.
            return (VolumeMountReadinessIssue(
                "missing_path",
                f"subpath resolves to {subject!r}, which is not present — "
                f"node storage, created at first launch",
                "subpath",
                subject,
                "the node's autonomy-orgs volume",
                "advisory",
            ),)
        return (VolumeMountReadinessIssue(
            "missing_path",
            f"subpath resolves to {subject!r}, which is not present",
            "subpath",
            subject,
            "the node's autonomy-orgs volume",
            "blocking" if typed.required else "advisory",
        ),)
    except WorkspaceMountInvalidError as exc:
        return (VolumeMountReadinessIssue(
            "invalid_mount",
            exc.reason,
            "subpath",
            subject,
            "the node's autonomy-orgs volume",
        ),)
    if resolved_mount is None:
        return (VolumeMountReadinessIssue(
            "missing_path",
            f"optional subpath resolves to {subject!r}, which is not present",
            "subpath",
            subject,
            "the node's autonomy-orgs volume",
            "advisory",
        ),)

    _host_path, _container_spec, node_path = resolved_mount
    # A present DIRECTORY is ready whether or not it holds anything: an empty
    # directory is a valid mount target that binds and works, so its emptiness
    # is not a finding. Only an empty FILE is worth an advisory — a zero-byte
    # file is an unprovisioned stub, not real content. (Operator: the doctor
    # must not complain merely because an org mount directory is empty.)
    if typed.kind == "file" and os.path.getsize(node_path) == 0:
        return (VolumeMountReadinessIssue(
            "unpopulated_path",
            f"{subject!r} is present but empty",
            "subpath",
            subject,
            "the node's autonomy-orgs volume",
            "advisory",
        ),)
    return ()


def _apply_workspace_mount_settings(
    workspace: WorkspaceV1, mounts: dict[str, str], *, session_name: str | None = None,
) -> None:
    """Extend *mounts* with ``autonomy.workspace.mount#3`` mounts, dispatched
    by which source form the payload carries:

    * ``subpath`` -> the guarded resolver: resolved under ``orgs/<workspace-org>/``
      in autonomy-orgs, realpath-refused if it escapes, type-checked against
      ``kind``, translated to a host path and emitted strict-bind
      (:func:`_resolve_org_mount`).
    * no source -> MACHINE-LOCATED: this machine's own
      ``autonomy.artifact-path`` row (key ``<org>:<mount-name>``) supplies
      the daemon-frame path; a machine without the row does not have the
      mount.

    Required mounts whose target is absent raise
    :class:`WorkspaceMountMissingError`; optional absent ones are skipped.
    """
    if not workspace.mounts:
        return
    org = getattr(workspace, "graph_project", None)
    orgs_ctx = None
    orgs_ctx_ready = False   # discover topology lazily — only if a subpath row needs it
    for key, rs in workspace.mounts.items():
        payload = rs.payload
        pinned = _pinned_elsewhere(payload)
        if pinned is not None:
            logger.info(
                "workspace: org %s mount %s is pinned to %s (%s); launching "
                "without it on this machine", org, key, _machine_label(pinned),
                pinned[:12],
            )
            continue
        if getattr(payload, "shared_folder", None) is not None:
            if not org:
                raise WorkspaceMountInvalidError(
                    mount_key=key,
                    reason="workspace has no org (graph_project) to own a "
                           "shared folder",
                )
            _apply_shared_folder_mount(key, payload, org, session_name, mounts)
            continue
        if payload.subpath is not None:
            # Guarded path. Org identity and node topology are needed only here.
            if not org:
                raise WorkspaceMountInvalidError(
                    mount_key=key,
                    reason="workspace has no org (graph_project) to scope a subpath "
                           "mount under",
                )
            if not orgs_ctx_ready:
                orgs_ctx = _orgs_mount_context(mount_plan.discover_topology())
                orgs_ctx_ready = True
            spec = _resolve_org_mount(key, rs, orgs_ctx, org, create_missing=True)
            if spec is None:
                continue
            host_path, container_spec, _node_path = spec
            mounts[Ours(host_path)] = container_spec
        else:
            # MACHINE-LOCATED: the org row carries no location; this
            # machine's own artifact-path row supplies it. No row means
            # this machine does not have the mount.
            if not org:
                raise WorkspaceMountInvalidError(
                    mount_key=key,
                    reason="workspace has no org (graph_project) to resolve "
                           "a machine-located mount for",
                )
            source = _machine_located_mount_source(key, org)
            descriptor = (
                f"autonomy.artifact-path "
                f"{org}:{key.split(':', 1)[1] if ':' in key else key} "
                f"(this machine's store)"
            )
            if source is None:
                if payload.required:
                    raise WorkspaceMountMissingError(
                        mount_key=key, origin_org=rs.org, state=rs.state,
                        host_path=descriptor,
                        container_path=payload.container_path,
                    )
                logger.debug(
                    "workspace: machine-located mount %s not declared on "
                    "this machine — skipping", key,
                )
                continue
            # The declared path is in the DAEMON'S frame — where docker
            # binds from. A host-process node can (and must) verify it; a
            # containerized node cannot see that frame, so it emits the
            # strict bind unverified and the launch preflight — which
            # checks sources in the daemon frame — plus refuse-missing
            # semantics are the guards. Never a node-frame exists() on a
            # containerized node: that is the wrong-frame op this epic
            # removed.
            if not orgs_ctx_ready:
                _topology = mount_plan.discover_topology()
                orgs_ctx = _orgs_mount_context(_topology)
                orgs_ctx_ready = True
            else:
                _topology = None
            is_host_process = (
                _topology.is_host_process if _topology is not None
                else (orgs_ctx is not None and orgs_ctx[2])
            )
            if is_host_process:
                host = Path(source)
                if not host.exists():
                    if payload.required:
                        raise WorkspaceMountMissingError(
                            mount_key=key, origin_org=rs.org, state=rs.state,
                            host_path=source,
                            container_path=payload.container_path,
                        )
                    logger.debug(
                        "workspace: machine-located mount %s path %s absent "
                        "— skipping", key, source,
                    )
                    continue
                if payload.kind == "dir" and not host.is_dir():
                    raise WorkspaceMountInvalidError(
                        mount_key=key,
                        reason=f"declares kind=dir but {source} is not a "
                               f"directory")
                if payload.kind == "file" and not host.is_file():
                    raise WorkspaceMountInvalidError(
                        mount_key=key,
                        reason=f"declares kind=file but {source} is not a "
                               f"regular file")
            mounts.pop(source, None)  # a name of ours for it doesn't make it ours
            mounts[source] = mount_plan.BindRefuseMissing(
                f"{payload.container_path}:{payload.mode}"
            )


def _apply_shared_folder_mount(key: str, payload, org: str,
                               session_name: str | None, mounts: dict) -> None:
    """Mount an organization-shared folder (graph://0fba493b-78d v6,
    "Into sessions" and component 4, Docker).

    The READ path is the machine's one copy, bound read-only. Launch never
    waits for it or refuses for it (v13): a folder not yet pulled here, or
    disabled here, is an empty directory until the folder service fills it,
    and it fills in place (files are renamed
    into this directory, which keeps its inode) so the bind sees it.

    The WORKING path is an empty per-session directory bound with receive-
    only propagation beside the read path. Docker cannot add a mount to a
    running container, so it exists from launch; when this session takes
    the folder's lease the host mounts the working copy on that directory
    and it appears inside without a restart. It stays empty otherwise.

    Both sources are platform paths in the node's frame (the
    ``shared_folders`` volume store), so they are created here and mapped
    to the daemon's frame by the mount plan like every other NODE mount.
    The working directory is emitted as a strict bind from its daemon-frame
    path so its ``rslave`` propagation survives (mount_plan keeps it only
    where the daemon finds the source's mount shared or slave).
    """
    from tools.network.shared_folders import paths as folder_paths

    folder = payload.shared_folder
    # Launch never refuses or waits for a shared folder (operator decision,
    # v13): disabled here, not yet pulled, or even uncreatable, the session
    # starts -- in the last case without the mount, and the log says why.
    if _shared_folder_disabled_here(org, folder):
        # Never create current/ for a folder this machine does not keep: the
        # lease's acquire reads an existing copy directory as "has a copy".
        # The session gets an empty placeholder and no working path.
        try:
            placeholder = folder_paths.empty_placeholder()
            placeholder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("workspace: shared folder %s disabled here and no "
                           "placeholder (%s); launching without it", key, exc)
            return
        mounts[Ours(placeholder)] = f"{payload.container_path}:ro"
        return
    try:
        read_src = folder_paths.read_path(org, folder)
        read_src.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        logger.warning("workspace: shared folder %s unavailable here (%s); the "
                       "session launches without it", key, exc)
        return
    mounts[Ours(read_src)] = f"{payload.container_path}:ro"
    if not session_name:
        return
    try:
        work_src = folder_paths.session_work_path(org, folder, session_name)
        work_src.mkdir(parents=True, exist_ok=True)
        commit_src = folder_paths.session_commit_path(org, folder, session_name)
        commit_src.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        logger.warning("workspace: shared folder %s: no working or commit directory "
                       "(%s); the session launches without them", key, exc)
        return
    # The commit directory (v19 component 3): the host puts the base bundle
    # here at a lease grant and the session writes its candidate delta here.
    # Files only, so a plain bind: nothing is mounted into it later.
    mounts[Ours(commit_src)] = f"{folder_paths.commit_container_path(payload.container_path)}:rw"
    daemon_src = _daemon_frame_source(work_src)
    if daemon_src is None:
        logger.warning(
            "workspace: shared folder %s: no daemon-frame path for %s; the "
            "session launches without a working path", key, work_src)
        return
    mounts[Ours(daemon_src)] = mount_plan.SharedFolderWorkBind(
        f"{folder_paths.working_container_path(payload.container_path)}:rw"
    )


def _shared_folder_disabled_here(org: str, folder: str) -> bool:
    """Whether the per-machine toggle disabled *folder* on this machine (v12)."""
    try:
        from tools.network.shared_folders.keep import MachineDisabledFolders
        return MachineDisabledFolders().is_disabled(org, folder)
    except Exception:
        logger.debug("shared folder %s/%s: disabled state unreadable", org, folder,
                     exc_info=True)
        return False


def _daemon_frame_source(node_path: Path) -> str | None:
    """*node_path* as the docker daemon sees it: itself on a host-process
    node, else through the node mount (bind or volume) that contains it."""
    topo = mount_plan.discover_topology()
    if topo.is_host_process:
        return str(node_path)
    resolved = mount_plan.resolve(
        mount_plan.mount_spec(str(node_path), "/probe"), topo)
    if resolved is None:
        return None
    if resolved.host_source:
        return resolved.host_source
    if resolved.volume:
        host = mount_plan._volume_host_source(topo, resolved.volume)
        if host:
            return os.path.join(host, resolved.subpath or "")
    return None


# ── Session teardown ──────────────────────────────────────────────

# Branch name prefix used by ``create_worktree`` in ``prepare_session_mounts``.
SESSION_BRANCH_PREFIX = "session/"


@dataclass
class CleanupResult:
    """Outcome of a session-worktree cleanup pass."""

    removed: list[str] = field(default_factory=list)
    preserved: list[tuple[str, str]] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.removed or self.preserved or self.errors)


@dataclass(frozen=True)
class GitFileChange:
    """A file-level git change surfaced in the worktree dashboard."""

    status: str
    path: str
    additions: int = 0
    deletions: int = 0
    is_dir: bool = False


@dataclass(frozen=True)
class WorktreeCommit:
    """A committed change waiting on a session worktree branch."""

    sha: str
    short_sha: str
    subject: str
    author: str
    date: str
    body: str
    files: list[GitFileChange] = field(default_factory=list)
    patch: str | None = None


@dataclass(frozen=True)
class WorktreeDuplicateRef:
    """A commit suppressed on this row because another row already lists it."""

    sha: str
    short_sha: str
    subject: str
    of_session: str
    of_repo: str


@dataclass(frozen=True)
class WorktreeState:
    """Current state of a session worktree for dashboard inspection."""

    session_name: str
    repo_name: str
    worktree_path: Path
    managed_clone: Path | None
    branch: str | None
    commits_ahead: int
    is_dirty: bool
    ff_eligible: bool
    clone_stale: bool
    rebase_required: bool
    session_live: bool
    cherry_pick_eligible: bool = False
    cherry_pick_commit: str | None = None
    # The dashboard target-branch label (``worktree_target_branch_name``).
    # Resolved once per sweep on the worker thread and carried on the row
    # so the request-path serializer never spawns git for it (auto-yq27f).
    # ``None`` only on rows built outside ``scan_all_worktrees`` (e.g. test
    # fixtures); the serializer emits it verbatim.
    target_branch: str | None = None
    commits: list[WorktreeCommit] = field(default_factory=list)
    dirty_files: list[GitFileChange] = field(default_factory=list)
    net_empty: bool = False
    duplicate_commits: list[WorktreeDuplicateRef] = field(default_factory=list)
    # The worktree directory exists but its git bookkeeping (the gitdir
    # its .git pointer references) is gone — typically a `git worktree
    # prune` run inside a container. Cannot be fingerprinted or scanned
    # meaningfully; prime reaping candidate.
    orphaned: bool = False
    # Why git could not be asked about its commits, or "". The commit fields
    # are then the last known ones or empty, and prove nothing.
    unread: str = ""


@dataclass(frozen=True)
class WorktreeDirtyDetail:
    """Uncommitted file detail for a worktree review screen.

    ``stale`` flags the case where the requested base/head SHAs no
    longer exist locally (force-push to a rewritten branch, an
    operator-bound review whose head SHA was orphaned by a rebase,
    etc.). The dashboard renders a "stale, refresh required"
    indicator instead of crashing.
    """

    files: list[GitFileChange] = field(default_factory=list)
    patch: str | None = None
    stale: bool = False
    reason: str | None = None


# Process-lifetime count of git-output helper invocations. Coarse and
# unscoped by design: callers that want a sweep-scoped count take a
# before/after snapshot via :func:`git_call_count` rather than us
# threading a counter object through every helper's signature (which
# would touch every call site in this module). Approximate under
# concurrent git usage from other paths (an operator action racing a
# sweep) — acceptable for attribution logging, not a hard metric.
_git_call_total = 0


def git_call_count() -> int:
    """Return the process-lifetime ``_git_output`` call count.

    Callers scope this to one operation by diffing two snapshots, e.g.
    ``before = git_call_count(); ...; calls = git_call_count() - before``.
    """
    return _git_call_total


def _git_output(args: list[str], cwd: Path, *, timeout: int = 15) -> tuple[int, str, str]:
    """Run git and return (rc, stdout, stderr); never raises on non-zero exit."""
    global _git_call_total
    _git_call_total += 1
    try:
        r = git_at(args, cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except git_safe.RefusedCopy as exc:
        return 128, "", str(exc)
    except FileNotFoundError as e:
        return 127, "", str(e)
    return r.returncode, r.stdout, r.stderr


def _git_output_bytes(
    args: list[str], cwd: Path, *, timeout: int = 15,
) -> tuple[int, bytes, bytes]:
    """Run git and return raw output for commands that may emit binary blobs."""
    global _git_call_total
    _git_call_total += 1
    try:
        r = git_at(args, cwd, timeout=timeout, text=False)
    except subprocess.TimeoutExpired:
        return 124, b"", f"timeout after {timeout}s".encode()
    except git_safe.RefusedCopy as exc:
        return 128, b"", str(exc).encode()
    except FileNotFoundError as e:
        return 127, b"", str(e).encode()
    return r.returncode, r.stdout, r.stderr


def _force_rmtree(path: Path) -> None:
    """Remove a tree, escalating via a root-uid container when host rm
    can't unlink files written by container-root processes.

    Dispatched containers that run tooling as root (tox/pytest/pip)
    create on-disk artefacts — most often Python ``__pycache__/`` —
    owned by host UID 0 because there's no userns-remap. The host user
    running cleanup can't ``unlink`` those files, so ``shutil.rmtree``
    fails with EACCES partway through, leaving a half-deleted worktree
    that the next launch silently bind-mounts.

    The escalation reaches UID 0 -- the same UID realm that wrote the
    files -- but HOW depends on whether this node is itself a container,
    because a path only means something in the namespace that holds it:

    - host process: mount ``path``'s parent into an ``alpine`` container
      and ``rm -rf`` the named child. Scoped to the parent so the target
      resolves to one child, not an arbitrary host path.
    - containerized node: ``docker exec --user 0`` back into our OWN
      container. Our /app/data is a volume; asking the daemon to bind
      that container path gets a phantom empty host dir instead (see the
      comment on the call), so the only namespace where the tree exists
      is ours.

    Raises ``OSError`` if both paths fail or if the directory still
    exists after the docker fallback.
    """
    try:
        shutil.rmtree(path)
        return
    except PermissionError:
        logger.info(
            "workspace cleanup: host rmtree hit EACCES on %s; "
            "escalating via docker rm", path,
        )
    # WHERE the escalation runs depends on where WE run. ``docker run -v
    # <path>`` hands <path> to the daemon, which resolves it on the HOST --
    # so from inside a container, whose /app/data is a VOLUME, the daemon
    # creates an EMPTY host directory, bind-mounts that, and ``rm -rf``
    # succeeds against nothing: rc=0, tree untouched, plus a phantom host
    # dir. Silent, and it produced three husks (2026-09-03 x2, 2026-09-09)
    # that the GC retried 141 times and that blocked every resume of those
    # sessions until a human moved them aside. Inside a container the only
    # place the path is real is our own mount namespace -- re-enter it as
    # uid 0 instead of asking the daemon for a host path we do not have.
    topo = mount_plan.discover_topology()
    cid = None if topo.is_host_process else mount_plan._own_container_id()
    if cid:
        cmd = ["docker", "exec", "--user", "0", cid, "rm", "-rf", str(path)]
    else:
        cmd = ["docker", "run", "--rm",
               "-v", f"{path.parent}:/wt",
               "alpine", "rm", "-rf", f"/wt/{path.name}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise OSError(f"docker rmtree timed out for {path}") from None
    except FileNotFoundError as e:
        raise OSError(f"docker not on PATH for rmtree fallback: {e}") from None
    if r.returncode != 0 or path.exists():
        raise OSError(
            f"docker rmtree failed for {path}: rc={r.returncode} "
            f"stderr={r.stderr.strip()}"
        )
    logger.info(
        "workspace cleanup: docker rm succeeded after host EACCES on %s",
        path,
    )


def _copy_a_worktree_names(worktree: Path) -> Path | None:
    """The clone that *worktree*'s ``.git`` names, unchecked: a file
    ``gitdir: <clone>/.git/worktrees/<name>``, or ``<clone>/worktrees/<name>``
    for a bare one."""
    try:
        content = git_safe.line_of(worktree / ".git")
    except (git_safe.RefusedCopy, OSError):
        return None
    gitdir = Path(content.removeprefix("gitdir:").strip())
    if not content.startswith("gitdir:") or gitdir.parent.name != "worktrees":
        return None
    clone = gitdir.parent.parent
    return clone.parent if clone.name == ".git" else clone


def _find_managed_clone_for_worktree(worktree: Path) -> Path | None:
    """The managed clone of *worktree*: the one its ``.git`` names, when that
    lies where our copies are kept (or is the platform's own checkout) and
    names this very worktree back. None otherwise."""
    clone = _copy_a_worktree_names(worktree)
    if clone is None or not (_is_a_copys_place(clone) or clone.resolve() == Path(REPO_ROOT).resolve()):
        return None
    try:
        git_safe.check_worktree(clone, worktree)
    except (git_safe.RefusedCopy, OSError) as exc:
        logger.warning("workspace: %s", exc)
        return None
    return clone


def _worktree_branch_name(worktree: Path) -> str | None:
    """Return the current branch name, or None for detached / unreadable HEAD."""
    rc, out, _ = _git_output(["rev-parse", "--abbrev-ref", "HEAD"], worktree, timeout=15)
    if rc != 0:
        return None
    branch = out.strip()
    if not branch or branch == "HEAD":
        return None
    return branch


def _worktree_merge_base_ref(worktree: Path) -> str | None:
    """Return the preferred base ref for ahead/ff checks.

    The dashboard feature targets ``master`` per bead spec, but tests and
    some local clones still default to ``main`` with only ``origin/HEAD``
    available. Prefer ``master`` when present and fall back to ``origin/HEAD``.
    """
    for ref in ("master", "origin/HEAD"):
        # --quiet: a missing ref is 1, and 128 stays what it says, a failure
        # (no repository, one git won't trust, a broken one).
        rc, _ = _answer(["rev-parse", "--verify", "--quiet", ref], worktree, timeout=15, no=(1,))
        if rc == 0:
            return ref
    return None


def _repo_default_branch(repo: Path) -> str | None:
    """Return the preferred local integration branch name for ``repo``."""
    for branch in ("main", "master"):
        rc, _, _ = _git_output(["rev-parse", "--verify", f"refs/heads/{branch}"], repo, timeout=15)
        if rc == 0:
            return branch

    rc, out, _ = _git_output(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], repo, timeout=15)
    if rc == 0:
        ref = out.strip()
        if ref:
            return ref.rsplit("/", 1)[-1]
    return None


def _refresh_local_branch_from_remote(
    repo: Path,
    branch: str,
    *,
    timeout: int = 15,
) -> None:
    """Fast-forward ``refs/heads/<branch>`` from origin when safe.

    Managed clones should normally track origin exactly. The only supported
    case where the local integration branch may intentionally diverge is when
    the dashboard explicitly synced it from another checkout (``base_source``
    or the operator-triggered sync-base path). Preserve only that explicit
    synced-source branch; otherwise rewrite local divergence back to origin so
    stale accidental clone commits cannot pin future launches.
    """
    local_ref = f"refs/heads/{branch}"
    remote_ref = f"refs/remotes/origin/{branch}"
    local_ok = _git_output(["rev-parse", "--verify", local_ref], repo, timeout=timeout)[0] == 0
    remote_ok = _git_output(["rev-parse", "--verify", remote_ref], repo, timeout=timeout)[0] == 0
    if not remote_ok:
        return
    if not local_ok:
        _git_output(["update-ref", local_ref, remote_ref], repo, timeout=timeout)
        return

    local_head = _git_output(["rev-parse", "--verify", local_ref], repo, timeout=timeout)[1].strip()
    remote_head = _git_output(["rev-parse", "--verify", remote_ref], repo, timeout=timeout)[1].strip()
    if not local_head or not remote_head:
        return
    sync_head = _managed_clone_synced_source_head(repo, branch)
    if local_head == remote_head:
        if sync_head:
            _managed_clone_clear_synced_source_ref(repo, branch)
        return

    rc, _, _ = _git_output(
        ["merge-base", "--is-ancestor", local_ref, remote_ref],
        repo,
        timeout=timeout,
    )
    if rc == 0:
        _git_output(["update-ref", local_ref, remote_ref], repo, timeout=timeout)
        _managed_clone_clear_synced_source_ref(repo, branch)
        return

    if sync_head and sync_head == local_head:
        logger.info(
            "workspace: preserving explicitly synced local %s in %s (local=%s remote=%s)",
            branch,
            repo,
            local_head,
            remote_head,
        )
        return

    # Clearing the marker deletes its reflog, so read its history first and
    # put it in the reset line (auto-y30fi).
    rc, marker_reflog, _ = _git_output(
        ["reflog", "show", "--date=iso", "-n", "10", _managed_clone_synced_source_ref(branch)],
        repo,
        timeout=timeout,
    )
    marker_history = "; ".join(marker_reflog.splitlines()) if rc == 0 else ""
    _git_output(["update-ref", local_ref, remote_ref], repo, timeout=timeout)
    _managed_clone_clear_synced_source_ref(repo, branch)
    _clone_reset_logger.info(
        "workspace: reset divergent local %s in %s back to origin "
        "(local=%s remote=%s marker=%s marker_reflog=[%s])",
        branch,
        repo,
        local_head,
        remote_head,
        sync_head,
        marker_history,
    )


def _repo_integration_base_ref(repo: Path) -> str:
    """Return the best base ref for fresh worktrees and cleanup checks.

    Preference order:
    - local default branch when it was explicitly synced from another checkout
    - remote-tracking default branch when local is simply behind upstream
    - ``origin/HEAD`` as a final fallback
    """
    branch = _repo_default_branch(repo)
    if branch:
        local_ref = f"refs/heads/{branch}"
        remote_ref = f"refs/remotes/origin/{branch}"
        local_ok = _git_output(["rev-parse", "--verify", local_ref], repo, timeout=15)[0] == 0
        remote_ok = _git_output(["rev-parse", "--verify", remote_ref], repo, timeout=15)[0] == 0
        if local_ok and remote_ok:
            local_head = _git_output(["rev-parse", "--verify", local_ref], repo, timeout=15)[1].strip()
            remote_head = _git_output(["rev-parse", "--verify", remote_ref], repo, timeout=15)[1].strip()
            if local_head and remote_head and local_head != remote_head:
                sync_head = _managed_clone_synced_source_head(repo, branch)
                if sync_head and sync_head == local_head:
                    return branch
                rc, _, _ = _git_output(["merge-base", "--is-ancestor", local_ref, remote_ref], repo, timeout=15)
                if rc == 0:
                    return f"origin/{branch}"
                return f"origin/{branch}"
            return branch
        if local_ok:
            return branch
        if remote_ok:
            return f"origin/{branch}"
    return "origin/HEAD"


def _repo_branch_head(repo: Path, branch: str) -> str | None:
    """Return the local branch SHA for ``repo``/``branch`` or None."""
    rc, out, _ = _git_output(["rev-parse", "--verify", f"refs/heads/{branch}"], repo, timeout=15)
    if rc != 0:
        return None
    head = out.strip()
    return head or None


def _autonomy_target_branch_and_head() -> tuple[str | None, str | None]:
    """Return the host-side autonomy integration branch and current HEAD SHA."""
    branch = _repo_default_branch(REPO_ROOT)
    if branch is None:
        return None, None
    return branch, _repo_branch_head(REPO_ROOT, branch)


def _local_workspace_target_for_clone(clone: Path) -> Path | None:
    """Resolve an API-managed local backing repo from a managed clone.

    Arbitrary local origins are deliberately excluded.  The merge endpoint may
    advance only bare repositories created beneath
    :data:`LOCAL_WORKSPACE_REPOS_DIR`; this keeps a workspace declaration from
    turning the dashboard into a write primitive for unrelated host repos.
    """
    raw = recorded_address(clone)
    if not raw or not raw.startswith("/"):
        return None
    target = Path(raw).resolve()
    root = LOCAL_WORKSPACE_REPOS_DIR.resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    rc, bare, _ = _git_output(
        ["rev-parse", "--is-bare-repository"], target, timeout=15,
    )
    if rc != 0 or bare.strip() != "true":
        return None
    return target


_platform_identity_memo: dict = {}


def _platform_origin() -> str | None:
    """The origin that the live platform checkout's own config stores: the same
    question whether sessions can write the checkout (:func:`_is_ours`) or not,
    and without the url.insteadOf rewrites of whoever asks."""
    try:
        return (git_safe.read_setting(REPO_ROOT, "remote.origin.url") or "").strip() or None
    except (git_safe.RefusedCopy, subprocess.TimeoutExpired, OSError):
        return None


def _platform_checkout_identity():
    """Comparable identity of the live platform checkout's origin.

    Memoized per REPO_ROOT value (tests repoint REPO_ROOT; production
    resolves it once per process).
    """
    key = str(Path(REPO_ROOT).resolve())
    if key not in _platform_identity_memo:
        origin = _platform_origin()
        _platform_identity_memo[key] = _repo_identity(origin) if origin else None
    return _platform_identity_memo[key]


_clone_target_repo_memo: dict[Path, "Path | None"] = {}
_clone_target_repo_lock = threading.Lock()


def _worktree_target_repo(clone: Path | None) -> Path | None:
    """The host-side repo whose head is this clone's merge target.

    Generic — no repo-name test: an API-managed local workspace resolves
    to its bare backing repo under ``LOCAL_WORKSPACE_REPOS_DIR``; a clone
    of the platform repo resolves to the live platform checkout
    (``REPO_ROOT``), recognized by origin identity or a local origin path
    equal to the checkout — the platform repo is simply the instance of
    "based on a host live checkout" that ships by default. Clones with a
    plain remote origin and no host-side base have no moving local
    target and return None (their base ref uses the static fallback).

    Read-only companion to :func:`_local_workspace_target_for_clone` —
    that function's restriction to the backing-repo directory is MERGE
    authority (the dashboard must not become a write primitive for
    arbitrary host repos) and is unchanged; resolving a target here only
    ever reads its HEAD for cache keying and verdicts.
    """
    if clone is None:
        return None
    with _clone_target_repo_lock:
        if clone in _clone_target_repo_memo:
            return _clone_target_repo_memo[clone]
    resolved = _resolve_worktree_target_repo(clone)
    with _clone_target_repo_lock:
        _clone_target_repo_memo[clone] = resolved
    return resolved


def _resolve_worktree_target_repo(clone: Path) -> Path | None:
    backing = _local_workspace_target_for_clone(clone)
    if backing is not None:
        return backing
    origin = recorded_address(clone)
    if origin is None:
        return None
    if origin.startswith("/"):
        try:
            if Path(origin).resolve() == Path(REPO_ROOT).resolve():
                return REPO_ROOT
        except OSError:
            return None
    # A clone that tracks the SAME upstream as the platform checkout has
    # the checkout as its merge target — identity compares origins, so
    # both URL-shaped and path-shaped remotes resolve.
    # A GitHub SSH alias (git@github-autonomy:...) is the same repository as
    # github.com (_github_folded_identity): SJC-2's managed clone has the
    # alias while its checkout follows https://github.com/..., and without the
    # fold the clone had no target, so a VM session's row was never stale.
    platform_identity = _platform_checkout_identity()
    if platform_identity is not None and _github_folded_identity(origin) == (
            ("github.com", platform_identity[1])
            if isinstance(platform_identity, tuple) and github_host(platform_identity[0])
            else platform_identity):
        return REPO_ROOT
    return None


def _target_repo_branch_and_head(target: Path) -> tuple[str | None, str | None]:
    """(default branch, its head SHA) of a resolved target repo."""
    branch = _repo_default_branch(target)
    if branch is None:
        return None, None
    return branch, _repo_branch_head(target, branch)


def _managed_clone_synced_source_ref(branch: str) -> str:
    """Ref that records an explicit non-origin source for ``branch``."""
    return f"refs/dashboard/synced-source/{branch}"


def _managed_clone_synced_source_head(repo: Path, branch: str) -> str | None:
    """Return the head SHA for the explicit synced-source marker, if any."""
    rc, out, _ = _git_output(
        ["rev-parse", "--verify", _managed_clone_synced_source_ref(branch)],
        repo,
        timeout=15,
    )
    if rc != 0:
        return None
    head = out.strip()
    return head or None


def _managed_clone_clear_synced_source_ref(repo: Path, branch: str) -> None:
    """Drop the explicit synced-source marker when origin resumes ownership."""
    _git_output(
        ["update-ref", "-d", _managed_clone_synced_source_ref(branch)],
        repo,
        timeout=15,
    )


def _sync_managed_clone_branch_ref(
    clone: Path,
    source_repo: Path,
    branch: str,
    *,
    timeout: int = 600,
    source_ref: str | None = None,
) -> None:
    """Sync ``clone``'s local branch ref from ``source_repo`` using a temp ref.

    The managed clone can have the destination branch checked out, so fetch into
    a temporary ref first and then advance the local branch with ``update-ref``.
    *source_ref* is the ref read in ``source_repo`` (default: the same branch).
    """
    temp_ref = "refs/tmp_sync"
    source_ref = source_ref or f"refs/heads/{branch}"
    head = _run_git(["rev-parse", "--verify", "HEAD"], cwd=source_repo).strip() if source_ref == "HEAD" else None
    try:
        with _to_fetch_from(source_repo, head=head) as place:
            _run_git(["fetch", place, f"{source_ref}:{temp_ref}"], cwd=clone, timeout=timeout)
        _run_git(
            ["update-ref", f"refs/heads/{branch}", temp_ref],
            cwd=clone,
            timeout=timeout,
        )
        _run_git(
            ["update-ref", _managed_clone_synced_source_ref(branch), temp_ref],
            cwd=clone,
            timeout=timeout,
        )
    finally:
        _git_output(["update-ref", "-d", temp_ref], clone, timeout=15)


def _sync_managed_clone_from_platform_checkout(clone: Path, *, git_timeout: int = 600) -> None:
    """Bring a platform clone's integration branch to the live checkout's.

    A landing made directly on the live checkout (not through a dashboard
    merge path, which syncs the clone itself) would otherwise leave every
    later launch on the clone's older base (auto-kdipb). The target is the
    clone's resolved merge target, derived from its origin identity — never a
    stored path. Only the platform checkout (``REPO_ROOT``) is synced from; a
    checkout with no default branch (a detached deploy) has nothing to give.
    Same force-set and marker as the merge paths.
    """
    target = _worktree_target_repo(clone)
    if target is None or Path(target).resolve() != Path(REPO_ROOT).resolve():
        return
    branch = _repo_default_branch(REPO_ROOT)
    if branch is None or _repo_branch_head(REPO_ROOT, branch) is None:
        return
    before = _repo_branch_head(clone, branch)
    _sync_managed_clone_branch_ref(clone, REPO_ROOT, branch, timeout=git_timeout)
    after = _repo_branch_head(clone, branch)
    if after != before:
        logger.info(
            "workspace: managed clone %s %s moved to the live checkout's: %s -> %s",
            clone, branch, before, after,
        )


def _github_folded_identity(url: str):
    """:func:`_repo_identity` with a GitHub SSH alias host (``github-autonomy``,
    :func:`github_host`) read as ``github.com``: SJC-2's checkout follows
    https://github.com/auto-network/autonomy.git while its managed clone's
    origin is git@github-autonomy:auto-network/autonomy.git, one repository."""
    if not url:
        return None
    identity = _repo_identity(url)
    if isinstance(identity, tuple) and github_host(identity[0]):
        return ("github.com", identity[1])
    return identity


def sync_platform_clones_to_checkout(*, repos_dir: Path | None = None,
                                     git_timeout: int = 600) -> list[tuple[Path, str, str]]:
    """Set every managed clone of the platform repository to the commit the
    live checkout runs: its integration branch moves to ``REPO_ROOT``'s HEAD,
    with the synced-source marker, as :func:`_sync_managed_clone_branch_ref`
    writes it, so a launch keeps it (:func:`_refresh_local_branch_from_remote`).

    A platform clone is one whose origin names the checkout's repository,
    GitHub SSH aliases read as github.com (:func:`_github_folded_identity`).
    Called by a software update right after it moved the checkout
    (tools/dashboard/software_update_apply), so sessions launched afterwards
    start from the deployed code (graph://2018893a-478 §2; auto-7hfrn check
    4). HEAD, not a branch: a dev machine's checkout may be detached, where
    the launch-time sync (:func:`_sync_managed_clone_from_platform_checkout`)
    has nothing to read. Returns ``(clone, branch, commit)`` for each moved.
    """
    repos_dir = REPOS_DIR if repos_dir is None else repos_dir
    head = _git_output(["rev-parse", "--verify", "HEAD"], REPO_ROOT, timeout=15)[1].strip()
    platform = _github_folded_identity(_platform_origin() or "")
    moved = []
    for clone in sorted(repos_dir.glob("*/*/*.git")):
        origin = recorded_address(clone)
        if platform is None or not origin or _github_folded_identity(origin) != platform:
            continue
        branch = _repo_default_branch(clone)
        if branch is None:
            continue
        _sync_managed_clone_branch_ref(clone, REPO_ROOT, branch, timeout=git_timeout,
                                       source_ref="HEAD")
        moved.append((clone, branch, head))
        logger.info("workspace: managed clone %s %s set to the deployed commit %s",
                    clone, branch, head)
    return moved


_TARGET_BRANCH_UNSET = object()


def worktree_target_branch_name(
    session_name: str,
    repo_name: str,
    branch: str | None,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
    target_branch_and_head: tuple[str | None, str | None] | None = None,
    clone: Path | None | object = _TARGET_BRANCH_UNSET,
    clone_target_memo: dict[Path, tuple[bool, str | None]] | None = None,
) -> str:
    """Return the dashboard target-branch label for a worktree.

    ``target_branch_and_head`` lets a caller that already resolved
    :func:`_autonomy_target_branch_and_head` once (e.g. ``scan_all_worktrees``
    doing it once per sweep instead of once per row) pass it in; standalone
    callers omit it and it's resolved internally, unchanged. For the
    dominant ``repo_name == "autonomy"`` case this means the answer is
    produced with **zero git** when the value is passed in.

    ``clone`` similarly lets the scan pass the managed clone it already
    resolved for the row, skipping the ``.git`` re-read. ``clone_target_memo``
    (keyed by clone path) memoizes the non-autonomy local-target default-branch
    lookup across a sweep so several worktrees of one repo resolve it once —
    the same per-sweep-resolution pattern used elsewhere in this file. The
    computed label is byte-identical to the un-memoized path (auto-yq27f).
    """
    resolved_target, _target_head = (
        target_branch_and_head if target_branch_and_head is not None
        else _autonomy_target_branch_and_head()
    )
    if clone is _TARGET_BRANCH_UNSET and (repo_name != "autonomy" or resolved_target is None):
        worktree = _session_worktree_dir(worktrees_dir, session_name, repo_name)
        clone = _find_managed_clone_for_worktree(worktree)
    clone_path = clone if isinstance(clone, Path) else None
    # The host checkout names no main/master branch on a machine whose code is
    # deployed as a detached reset (SJC-2): the worktree's own managed clone
    # still carries the integration branch, so ask it before guessing "main",
    # a branch that does not exist there and fails every git call on it.
    default_branch = (
        resolved_target
        or (_repo_default_branch(clone_path) if clone_path is not None else None)
        or "main"
    )
    if repo_name == "autonomy":
        return default_branch
    if clone_target_memo is not None and clone_path is not None \
            and clone_path in clone_target_memo:
        has_local_target, local_default = clone_target_memo[clone_path]
    else:
        local_target = (
            _local_workspace_target_for_clone(clone_path)
            if clone_path is not None else None
        )
        has_local_target = local_target is not None
        local_default = (
            _repo_default_branch(local_target) if has_local_target else None
        )
        if clone_target_memo is not None and clone_path is not None:
            clone_target_memo[clone_path] = (has_local_target, local_default)
    if has_local_target:
        return local_default or default_branch
    if branch and branch != f"{SESSION_BRANCH_PREFIX}{session_name}":
        return branch
    return default_branch


def _worktree_dashboard_base_ref(
    worktree: Path,
    repo_name: str,
    *,
    target_branch_and_head: tuple[str | None, str | None] | None = None,
) -> str | None:
    """Return the review base ref used by the dashboard for a worktree.

    Generic — no repo-name test: the base is the head of the worktree's
    target repo (resolved by :func:`_worktree_target_repo`: the platform
    checkout, or a local-workspace backing repo), when that head is an
    ancestor of the worktree HEAD; otherwise the static merge-base
    fallback. ``target_branch_and_head`` lets a caller that already
    resolved THIS row's target head (``scan_all_worktrees`` memoizes one
    lookup per distinct target per sweep) pass it in; standalone callers
    omit it and the target resolves internally.
    """
    fallback = _worktree_merge_base_ref(worktree)
    if target_branch_and_head is not None:
        _target_branch, target_head = target_branch_and_head
    else:
        clone = _find_managed_clone_for_worktree(worktree)
        target = _worktree_target_repo(clone)
        if target is None:
            return fallback
        _target_branch, target_head = _target_repo_branch_and_head(target)
    if not target_head:
        return fallback
    rc, _, _ = _git_output(
        ["merge-base", "--is-ancestor", target_head, "HEAD"],
        worktree,
        timeout=15,
    )
    return target_head if rc == 0 else fallback


def _shares_history_with_base(worktree: Path, base_ref: str) -> bool:
    """True when ``base_ref`` and ``HEAD`` have a common ancestor.

    ``git cherry`` / ``rev-list base..HEAD`` / ``diff base...HEAD`` all
    assume the branch descends from the base. When they share no common
    ancestor — after a base history rewrite, or for an orphaned branch —
    those commands stop being O(unmerged) and become O(all commits): every
    commit is "ahead", and ``git cherry`` computes a patch-id diff for each
    one. That turned the startup worktree sweep into a 55s hang across ~70
    orphaned branches on 2026-07-30. ``git merge-base`` is a commit-graph
    walk with no diffing, so it stays cheap even on unrelated histories, and
    an empty result lets callers short-circuit before the expensive command.
    """
    rc, out = _answer(["merge-base", base_ref, "HEAD"], worktree, timeout=15, no=(1,))
    return rc == 0 and bool(out.strip())


def _worktree_commits_ahead(worktree: Path, *, base_ref: str | None = None) -> int:
    """Count commits whose patches are NOT yet on the merge base ref.

    Previously did a plain ``git rev-list --count base..HEAD``, which
    counts SHA-distinct commits. That overstated "ahead" any time a
    commit had already been cherry-picked onto master — the cherry-pick
    has a different SHA but the same patch-id, so the original commit
    on the session branch kept counting forward forever (until the
    branch was rebased).

    ``git cherry <base>`` does patch-id matching: each commit on HEAD is
    annotated with ``+`` (patch-id not in base) or ``-`` (patch-id
    already in base, e.g. a cherry-pick of this commit). Counting only
    the ``+`` lines gives "commits whose work the operator still needs
    to land", which is the intent every caller actually wants:

    - dual-state lit indicator on the session viewer's worktree button
    - ff_eligible (no point fast-forwarding zero meaningful commits)
    - the commit count on the worktree review card

    Merge commits are skipped by ``git cherry`` by design, mirroring the
    old behaviour.
    """
    base_ref = base_ref or _worktree_merge_base_ref(worktree)
    if base_ref is None:
        return 0
    if not _shares_history_with_base(worktree, base_ref):
        # No common ancestor: the branch cannot land on this base by any
        # normal path, and `git cherry` would scan its whole history. Report
        # nothing pending rather than pay O(all commits).
        return 0
    _, out = _answer(["cherry", base_ref, "HEAD"], worktree, timeout=CHERRY_TIMEOUT_S)
    return sum(1 for line in out.splitlines() if line.startswith("+ "))


def _worktree_net_empty(worktree: Path, *, base_ref: str | None = None) -> bool:
    """Return True when the branch's integrated diff against base is empty.

    ``git diff --quiet <base>...HEAD`` compares HEAD's tree to the merge
    base: exit 0 means the branch's commits cancel out to no content change
    (e.g. a commit followed by its revert), so there is nothing to land
    even though ``git cherry`` still lists both commits as pending. Any
    git failure is treated as "not empty" — the conservative direction.
    """
    base_ref = base_ref or _worktree_merge_base_ref(worktree)
    if base_ref is None:
        return False
    try:
        if not _shares_history_with_base(worktree, base_ref):
            # `diff base...HEAD` resolves the merge base; with none it is
            # neither cheap nor meaningful. Conservative: report not-empty.
            return False
    except WorktreeUnread:
        return False
    rc, _, _ = _git_output(
        ["diff", "--quiet", f"{base_ref}...HEAD"],
        worktree,
        timeout=30,
    )
    return rc == 0


def _worktree_ff_only_safe(worktree: Path, *, base_ref: str | None = None) -> bool:
    """Return True when the merge base ref is an ancestor of HEAD."""
    base_ref = base_ref or _worktree_merge_base_ref(worktree)
    if base_ref is None:
        return False
    rc, _, _ = _git_output(["merge-base", "--is-ancestor", base_ref, "HEAD"], worktree, timeout=15)
    return rc == 0


def _parse_numstat(value: str) -> int:
    """Parse git numstat integers, treating binary markers as zero."""
    try:
        return int(value)
    except ValueError:
        return 0


def _worktree_dirty_files(worktree: Path) -> list[GitFileChange] | None:
    """Return ``git status --porcelain`` paths for uncommitted worktree files.

    Untracked directories are collapsed to a single entry (git's default,
    ``--untracked-files=normal``) rather than exploded into every file
    beneath them: one ``node_modules/`` row instead of tens of thousands.
    ``--untracked-files`` affects only untracked reporting — tracked
    modifications, deletions, and staged changes are always listed per-file.
    """
    rc, out, _ = _git_output(
        ["status", "--porcelain", "--untracked-files=normal"],
        worktree,
        timeout=15,
    )
    if rc != 0:
        return None

    files: list[GitFileChange] = []
    for line in out.splitlines():
        if not line:
            continue
        status = line[:2].strip() or line[:2]
        path = line[3:].strip() if len(line) > 3 else ""
        if path:
            # git emits a trailing slash on collapsed untracked directories.
            files.append(GitFileChange(
                status=status, path=path, is_dir=path.endswith("/"),
            ))
    return files


def _worktree_dirty_numstats(worktree: Path) -> dict[str, tuple[int, int]]:
    """Return numstat details for dirty tracked files relative to ``HEAD``."""
    rc, out, _ = _git_output(
        ["diff", "--numstat", "--find-renames", "HEAD"],
        worktree,
        timeout=30,
    )
    if rc != 0:
        return {}

    numstats: dict[str, tuple[int, int]] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        path = parts[-1].strip()
        if not path:
            continue
        numstats[path] = (_parse_numstat(parts[0]), _parse_numstat(parts[1]))
    return numstats


def _worktree_dirty_patch(worktree: Path) -> str | None:
    """Return a unified diff for dirty tracked files relative to ``HEAD``."""
    rc, out, _ = _git_output(
        ["diff", "--patch", "--find-renames", "HEAD"],
        worktree,
        timeout=30,
    )
    if rc != 0:
        return None
    return out.strip()


def _worktree_integrated_patch(worktree: Path, base_ref: str | None) -> str | None:
    """Return the unified diff for ``base_ref..HEAD`` (the integrated PR diff).

    This is the same diff a reviewer sees on the PR page: every commit on
    the branch combined into one patch. ``base_ref`` is the worktree's
    merge-base ref (typically ``main``/``master``); when missing we
    can't compute the integrated diff.
    """
    if base_ref is None:
        return None
    rc, out, _ = _git_output(
        ["diff", "--patch", "--find-renames", f"{base_ref}...HEAD"],
        worktree,
        timeout=60,
    )
    if rc != 0:
        return None
    return out.strip()


def _worktree_integrated_numstats(
    worktree: Path, base_ref: str | None,
) -> dict[str, tuple[int, int]]:
    """Numstat per file for the integrated ``base_ref..HEAD`` diff."""
    if base_ref is None:
        return {}
    rc, out, _ = _git_output(
        ["diff", "--numstat", "--find-renames", f"{base_ref}...HEAD"],
        worktree,
        timeout=30,
    )
    if rc != 0:
        return {}
    out_map: dict[str, tuple[int, int]] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        path = parts[-1].strip()
        if not path:
            continue
        out_map[path] = (_parse_numstat(parts[0]), _parse_numstat(parts[1]))
    return out_map


def _worktree_integrated_name_status(
    worktree: Path, base_ref: str | None,
) -> list[GitFileChange]:
    """File-level name/status list for the integrated diff (no additions/deletions)."""
    if base_ref is None:
        return []
    rc, out, _ = _git_output(
        ["diff", "--name-status", "--find-renames", f"{base_ref}...HEAD"],
        worktree,
        timeout=30,
    )
    if rc != 0:
        return []
    files: list[GitFileChange] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0].strip()
        path = parts[-1].strip()
        if not path:
            continue
        files.append(GitFileChange(status=status[:1] or "M", path=path))
    return files


def _worktree_commit_shas(worktree: Path, *, base_ref: str | None = None) -> list[str]:
    """List commit SHAs reachable from HEAD but not from the merge base ref."""
    base_ref = base_ref or _worktree_merge_base_ref(worktree)
    if base_ref is None:
        return []
    _, out = _answer(["rev-list", "--reverse", f"{base_ref}..HEAD"], worktree, timeout=30)
    return [line.strip() for line in out.splitlines() if line.strip()]


def _cherry_unmerged_shas(worktree: Path, base_ref: str) -> set[str]:
    """Return SHAs on ``HEAD`` whose patches are NOT already on ``base_ref``.

    One ``git cherry <base_ref> HEAD`` run **in the worktree**: each commit
    unique to HEAD is prefixed ``+`` (patch not on base) or ``-`` (a
    patch-id-equivalent commit is already on base, e.g. a cherry-pick or
    rebase landed it under a different SHA). Only the ``+`` set is returned.
    A commit that's a SHA-identical ancestor of base doesn't appear at all —
    correctly treated as merged, since only ``+`` means "still pending".

    Runs in the worktree because that is the one repo where both sides
    resolve: the session branch's objects and the shared integration ref
    live in the managed clone the worktree is linked to. No answer from
    git raises :class:`WorktreeUnread`.
    """
    _, out = _answer(["cherry", base_ref, "HEAD"], worktree, timeout=CHERRY_TIMEOUT_S)
    unmerged: set[str] = set()
    for line in out.splitlines():
        marker, _, sha = line.strip().partition(" ")
        if marker == "+":
            unmerged.add(sha.strip())
    return unmerged


def _dashboard_pending_commit_shas(
    worktree: Path,
    repo_name: str,
    *,
    base_ref: str | None = None,
) -> list[str]:
    """Return worktree ahead SHAs that are not already on the integration base.

    ``rev-list`` gives the SHA-level ahead set; ``git cherry`` (patch-id)
    then drops commits whose work already landed on the base under a
    different SHA. Both run in the worktree against ``base_ref`` — the
    session worktrees are linked worktrees of the managed clone, so the
    integration ref they see is the clone's, refreshed from origin/host on
    every session launch.

    Earlier versions ran the patch-id check via ``git cherry`` in the host
    checkout (``REPO_ROOT``) instead, which does not contain session-branch
    objects: the command failed on unknown SHAs and the filter silently
    no-opped, leaving already-merged commits listed forever. It was also
    autonomy-only; running in the worktree makes the same logic valid for
    every repo. Note ``git cherry`` never reports merge commits, so they
    are filtered here too — matching :func:`_worktree_commits_ahead`, which
    has always counted only cherry ``+`` lines.
    """
    base_ref = base_ref or _worktree_merge_base_ref(worktree)
    if base_ref is not None and not _shares_history_with_base(worktree, base_ref):
        # No common ancestor: `rev-list base..HEAD` would list the branch's
        # entire history as pending and `git cherry` would patch-id every
        # commit. Nothing on this branch can land on this base by a normal
        # path, so report nothing pending rather than pay O(all commits).
        return []
    pending = _worktree_commit_shas(worktree, base_ref=base_ref)
    if not pending or base_ref is None:
        return pending
    unmerged = _cherry_unmerged_shas(worktree, base_ref)
    return [sha for sha in pending if sha in unmerged]


def _worktree_clone_stale(
    repo_name: str,
    clone: Path | None,
    *,
    target_branch_and_head: tuple[str | None, str | None] | None = None,
) -> bool:
    """Return True when the managed clone lags its target repo's branch.

    Generic — no repo-name test: any clone with a host-side target (the
    platform checkout, or a local-workspace backing repo) can lag it; a
    clone with no local target has nothing to lag. ``repo_name`` is kept
    for caller compatibility only.
    """
    if clone is None:
        return False
    target = _worktree_target_repo(clone)
    if target is None:
        return False
    if target_branch_and_head is not None:
        target_branch, target_head = target_branch_and_head
    else:
        target_branch, target_head = _target_repo_branch_and_head(target)
    if target_branch is None or target_head is None:
        return False

    clone_head = _repo_branch_head(clone, target_branch)
    if clone_head is None:
        return True
    return clone_head != target_head


def _worktree_rebase_required(
    worktree: Path,
    repo_name: str,
    *,
    has_pending_commits: bool,
    clone_stale: bool,
    target_branch_and_head: tuple[str | None, str | None] | None = None,
) -> bool:
    """True when the target branch has advanced past the worktree fork point.

    Generic — no repo-name test: the verdict compares against the head of
    the worktree's target repo (platform checkout or local-workspace
    backing repo); a worktree with no local target never requires rebase
    through the dashboard.
    """
    if not has_pending_commits or clone_stale:
        return False

    if target_branch_and_head is not None:
        _target_branch, target_head = target_branch_and_head
    else:
        clone = _find_managed_clone_for_worktree(worktree)
        target = _worktree_target_repo(clone)
        if target is None:
            return False
        _target_branch, target_head = _target_repo_branch_and_head(target)
    if not target_head:
        return False

    rc, _, _ = _git_output(["merge-base", "--is-ancestor", target_head, "HEAD"], worktree, timeout=15)
    return rc != 0


def _parse_commit_file_changes(
    numstat_text: str,
    name_status_text: str,
) -> list[GitFileChange]:
    """Parse paired ``--numstat``/``--name-status`` bodies into file changes.

    Shared by the single-commit path (:func:`_commit_file_changes`) and the
    batched per-row path (:func:`_read_worktree_commits_batch`) so both
    produce byte-identical results from the same underlying git data —
    including the pre-existing quirk that a renamed file reports
    additions=0/deletions=0: numstat's compact ``old => new`` rename path
    never matches name-status's bare new-path key, so the lookup misses and
    the trailing "unseen numstat entries" pass appends a second, spurious
    ``status="?"`` row keyed on the arrow-joined path. That's existing
    dashboard behavior; this function preserves it rather than fixing it.

    An empty string for either argument is treated the same whether it
    came from "the git call failed" or "the git call succeeded with no
    output" — both cases produce the same result in the original
    per-commit code (verified by inspection), so no separate rc signal is
    needed here.
    """
    numstats: dict[str, tuple[int, int]] = {}
    for line in numstat_text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        path = parts[-1].strip()
        if not path:
            continue
        numstats[path] = (_parse_numstat(parts[0]), _parse_numstat(parts[1]))

    if not name_status_text:
        return [
            GitFileChange(status="?", path=path, additions=adds, deletions=dels)
            for path, (adds, dels) in sorted(numstats.items())
        ]

    files: list[GitFileChange] = []
    seen: set[str] = set()
    for line in name_status_text.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        raw_status = parts[0].strip()
        path = parts[-1].strip()
        if not raw_status or not path:
            continue
        status = raw_status[0]
        additions, deletions = numstats.get(path, (0, 0))
        files.append(GitFileChange(
            status=status,
            path=path,
            additions=additions,
            deletions=deletions,
        ))
        seen.add(path)

    for path, (additions, deletions) in sorted(numstats.items()):
        if path not in seen:
            files.append(GitFileChange(
                status="?",
                path=path,
                additions=additions,
                deletions=deletions,
            ))

    return files


def _commit_file_changes(worktree: Path, sha: str) -> list[GitFileChange]:
    """Return file-level status and numstat details for one commit."""
    rc, out, _ = _git_output(
        ["show", "--numstat", "--format=", "--find-renames", sha],
        worktree,
        timeout=30,
    )
    numstat_text = out if rc == 0 else ""

    rc, out, _ = _git_output(
        ["show", "--name-status", "--format=", "--find-renames", sha],
        worktree,
        timeout=30,
    )
    name_status_text = out if rc == 0 else ""

    return _parse_commit_file_changes(numstat_text, name_status_text)


def _read_worktree_commit(
    worktree: Path,
    sha: str,
    *,
    include_patch: bool = False,
) -> WorktreeCommit | None:
    """Read one commit from a worktree branch."""
    fmt = "%H%x1f%h%x1f%an%x1f%ad%x1f%s%x1f%b"
    rc, out, _ = _git_output(
        ["show", "-s", f"--format={fmt}", "--date=format:%Y-%m-%d %H:%M", sha],
        worktree,
        timeout=15,
    )
    if rc != 0:
        return None
    parts = out.rstrip("\n").split("\x1f", 5)
    if len(parts) != 6:
        return None

    patch = None
    if include_patch:
        rc, patch_out, _ = _git_output(
            ["show", "--format=", "--patch", "--find-renames", sha],
            worktree,
            timeout=30,
        )
        if rc == 0:
            patch = patch_out.strip()

    return WorktreeCommit(
        sha=parts[0].strip(),
        short_sha=parts[1].strip(),
        author=parts[2].strip(),
        date=parts[3].strip(),
        subject=parts[4].strip(),
        body=parts[5].strip(),
        files=_commit_file_changes(worktree, parts[0].strip()),
        patch=patch,
    )


# Record separator prefixed to each commit's fields in the batched ``git
# log`` calls below, so splitting the whole blob on it yields one clean
# chunk per commit. Field separator matches ``_read_worktree_commit``'s
# single-commit ``--format`` exactly.
_LOG_RECORD_SEP = "\x1e"
_LOG_FIELD_SEP = "\x1f"


def _batch_log_diffstat_chunks(
    worktree: Path,
    diff_flag: str,
    shas: list[str],
) -> dict[str, str]:
    """Run one ``git log <diff_flag> --find-renames`` over all of ``shas``.

    Returns ``{sha: diffstat_text}`` where each value is byte-identical to
    what ``git show <diff_flag> --format= --find-renames <sha>`` would have
    produced for that sha alone — so :func:`_parse_commit_file_changes` can
    consume it unchanged. One call replaces N per-commit ``git show`` calls.
    """
    if not shas:
        return {}
    rc, out, _ = _git_output(
        [
            "log", "--no-walk=unsorted", f"--format={_LOG_RECORD_SEP}%H",
            diff_flag, "--find-renames", *shas,
        ],
        worktree,
        timeout=30,
    )
    if rc != 0:
        return {}
    chunks: dict[str, str] = {}
    for chunk in out.split(_LOG_RECORD_SEP):
        if not chunk:
            continue
        sha, _, rest = chunk.partition("\n")
        chunks[sha.strip()] = rest
    return chunks


def _read_worktree_commits_batch(
    worktree: Path,
    shas: list[str],
) -> dict[str, WorktreeCommit]:
    """Batched equivalent of calling ``_read_worktree_commit`` once per sha.

    Three ``git log`` invocations total for the whole list (header fields,
    numstat, name-status) instead of three ``git show``/``git diff`` style
    invocations PER COMMIT — the dominant cost the sweep redesign targets.
    Patch text is never populated here (``_worktree_commits`` never asked
    ``_read_worktree_commit`` for it either — only the explicit single-commit
    detail readers pass ``include_patch=True``).
    """
    if not shas:
        return {}

    fmt = f"{_LOG_RECORD_SEP}%H{_LOG_FIELD_SEP}%h{_LOG_FIELD_SEP}%an{_LOG_FIELD_SEP}%ad{_LOG_FIELD_SEP}%s{_LOG_FIELD_SEP}%b"
    rc, header_out, _ = _git_output(
        ["log", "--no-walk=unsorted", f"--format={fmt}", "--date=format:%Y-%m-%d %H:%M", *shas],
        worktree,
        timeout=30,
    )
    if rc != 0:
        return {}

    numstat_chunks = _batch_log_diffstat_chunks(worktree, "--numstat", shas)
    name_status_chunks = _batch_log_diffstat_chunks(worktree, "--name-status", shas)

    commits: dict[str, WorktreeCommit] = {}
    for chunk in header_out.split(_LOG_RECORD_SEP):
        if not chunk:
            continue
        parts = chunk.rstrip("\n").split(_LOG_FIELD_SEP, 5)
        if len(parts) != 6:
            continue
        sha = parts[0].strip()
        files = _parse_commit_file_changes(
            numstat_chunks.get(sha, ""),
            name_status_chunks.get(sha, ""),
        )
        commits[sha] = WorktreeCommit(
            sha=sha,
            short_sha=parts[1].strip(),
            author=parts[2].strip(),
            date=parts[3].strip(),
            subject=parts[4].strip(),
            body=parts[5].strip(),
            files=files,
            patch=None,
        )
    return commits


def _worktree_commits(
    worktree: Path,
    repo_name: str,
    *,
    base_ref: str | None = None,
) -> list[WorktreeCommit]:
    """Return dashboard-pending commit details for one worktree."""
    shas = _dashboard_pending_commit_shas(
        worktree,
        repo_name,
        base_ref=base_ref,
    )
    if not shas:
        return []
    by_sha = _read_worktree_commits_batch(worktree, shas)
    if any(sha not in by_sha for sha in shas):
        raise WorktreeUnread(f"git did not say what {len(shas) - len(by_sha)} of its {len(shas)} commits are")
    # Order follows ``shas``: oldest ahead-commit first.
    return [by_sha[sha] for sha in shas]


def _workflow_resolved_commits(
    repo_name: str,
    commits: list[WorktreeCommit],
) -> list[WorktreeCommit]:
    """Filter dashboard commits through commit-workflow lifecycle state.

    The workflow store owns the displayed outstanding set. Git topology flags
    are computed separately from the physical branch and must not use this
    filtered subset as their source of truth.

    The input list has already passed through ``_dashboard_pending_commit_shas``,
    which removes git/patch-id merged commits for every repo, so the
    resolver's ``git_merged_shas`` branch is exercised by DAO-level callers
    and future integrations that pass a merged set explicitly.
    """
    if not commits:
        return commits
    try:
        from tools.dashboard.dao.commit_workflow_db import (
            resolve_worktree_outstanding,
        )
    except Exception:
        logger.exception("workspace scan: commit workflow resolver import failed")
        return commits
    try:
        dispositions = resolve_worktree_outstanding(
            repo_slug=repo_name,
            scanned_shas=[commit.sha for commit in commits],
            git_merged_shas=set(),
        )
    except Exception:
        logger.exception(
            "workspace scan: commit workflow resolver failed for repo=%s",
            repo_name,
        )
        return commits
    outstanding = {
        disposition.sha
        for disposition in dispositions
        if disposition.outstanding
    }
    return [commit for commit in commits if commit.sha in outstanding]


def _resolve_worktree_commit(worktree: Path, sha: str) -> str:
    """Resolve a user-supplied SHA/prefix to a full commit SHA in ``worktree``."""
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        raise WorkspaceError(f"invalid commit SHA: {sha!r}")
    rc, out, err = _git_output(["rev-parse", "--verify", f"{sha}^{{commit}}"], worktree, timeout=15)
    if rc != 0:
        raise WorkspaceError(f"commit not found in worktree: {sha} ({err.strip()})")
    return out.strip()


def _live_session_names() -> set[str]:
    """Return live dashboard session names.

    Imported lazily so workspace-manager tests can run without importing the
    dashboard stack unless the scanner is actually used.
    """
    try:
        from tools.dashboard.dao.dashboard_db import get_live_sessions
    except Exception:
        return set()
    try:
        return {str(row["tmux_name"]) for row in get_live_sessions()}
    except Exception:
        logger.exception("workspace scan: failed to enumerate live sessions")
        return set()


def _session_is_live(session_name: str) -> bool:
    """Return True when the dashboard currently marks ``session_name`` live."""
    return session_name in _live_session_names()


# ── Sweep memoization (auto-0peos Phase 1) ───────────────────────────
#
# A worktree row is a pure function of: the worktree's HEAD commit, its
# index state, the working tree's dirt, and the managed clone's
# integration ref (patch-equivalence against master). Everything except
# unstaged tree edits leaves a trace in five small files, so a
# pure-file-read fingerprint (measured 115µs/row on the real fleet vs a
# p50 3.48s / 757-subprocess sweep) decides whether the expensive
# per-row git recompute can be skipped. Live rows additionally refresh
# their dirt every pass (unstaged edits touch neither HEAD nor index).
# Known accepted gap: unstaged manual edits inside a DEAD session's
# worktree go unnoticed until any ref/index change — nothing legitimate
# writes to dead worktrees except dashboard actions, which move refs.


def _read_ref_sha(gitdir: Path, ref_or_head: str = "HEAD") -> str | None:
    """Resolve a ref to a sha with file reads only — no subprocess.

    Handles linked worktrees (per-worktree gitdir + ``commondir``),
    loose refs, and ``packed-refs``. Returns None when the structure is
    missing/undecipherable (the orphaned-worktree case).
    """
    try:
        head = (gitdir / ref_or_head).read_text().strip()
    except OSError:
        return None
    if not head.startswith("ref: "):
        return head or None
    ref = head[5:].strip()
    common = gitdir
    try:
        cd = gitdir / "commondir"
        if cd.exists():
            common = (gitdir / cd.read_text().strip()).resolve()
        loose = common / ref
        if loose.exists():
            return loose.read_text().strip() or None
        packed = common / "packed-refs"
        if packed.exists():
            for line in packed.read_text().splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0]
    except OSError:
        return None
    return None


def _resolve_gitdir(worktree: Path) -> Path | None:
    """Worktree → its gitdir; None when the pointer target is gone."""
    gitpath = worktree / ".git"
    try:
        if gitpath.is_dir():
            return gitpath
        if gitpath.is_file():
            target = Path(gitpath.read_text().split(":", 1)[1].strip())
            return target if target.exists() else None
    except (OSError, IndexError):
        return None
    return None


def _worktree_fingerprint(
    worktree: Path,
    clone_master_sha: str | None,
) -> tuple | None:
    """Cheap invalidation key for a worktree row, or None if orphaned."""
    gitdir = _resolve_gitdir(worktree)
    if gitdir is None:
        return None
    head_sha = _read_ref_sha(gitdir)
    if head_sha is None:
        return None
    try:
        head_mtime = (gitdir / "HEAD").stat().st_mtime_ns
    except OSError:
        return None
    idx = gitdir / "index"
    try:
        index_mtime = idx.stat().st_mtime_ns if idx.exists() else 0
    except OSError:
        index_mtime = 0
    return (head_sha, head_mtime, index_mtime, clone_master_sha)


def _clone_master_sha(clone: Path | None) -> str | None:
    """The managed clone's integration ref sha, by file read."""
    if clone is None:
        return None
    gitdir = _resolve_gitdir(clone)
    if gitdir is None:
        return None
    for ref in ("refs/heads/master", "refs/heads/main"):
        # _read_ref_sha resolves via loose-then-packed; feed it a
        # symbolic-style content by reading directly.
        common = gitdir
        try:
            loose = common / ref
            if loose.exists():
                return loose.read_text().strip() or None
        except OSError:
            continue
    try:
        packed = gitdir / "packed-refs"
        if packed.exists():
            for line in packed.read_text().splitlines():
                if line.endswith((" refs/heads/master", " refs/heads/main")):
                    return line.split(" ", 1)[0]
    except OSError:
        return None
    return None


# path → (fingerprint, row-with-stale-liveness). Guarded by a plain
# lock: scans run on worker threads (asyncio.to_thread).
# worktree -> (fingerprint, target head the row was computed against, row)
_row_cache: dict[Path, tuple[tuple, "str | None", "WorktreeState"]] = {}
_row_cache_lock = threading.Lock()
_scan_cache_hits = 0
_scan_cache_misses = 0
_ROW_CACHE_SNAPSHOT_VERSION = 2   # v2: entries carry target_head


def _json_compatible(value):
    """Turn the frozen row-cache dataclasses into JSON-safe primitives."""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_compatible(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_compatible(item) for item in value]
    return value


def _row_from_snapshot(value: object) -> WorktreeState:
    """Rebuild the nested immutable dashboard row from persisted JSON."""
    if not isinstance(value, dict):
        raise ValueError("worktree row is not an object")
    commits = value.get("commits")
    dirty_files = value.get("dirty_files")
    duplicate_commits = value.get("duplicate_commits")
    if not isinstance(commits, list) or not isinstance(dirty_files, list) or not isinstance(duplicate_commits, list):
        raise ValueError("worktree row has malformed nested collections")
    return WorktreeState(
        session_name=value["session_name"],
        repo_name=value["repo_name"],
        worktree_path=Path(value["worktree_path"]),
        managed_clone=(Path(value["managed_clone"])
                       if value.get("managed_clone") is not None else None),
        branch=value.get("branch"),
        commits_ahead=value["commits_ahead"],
        is_dirty=value["is_dirty"],
        ff_eligible=value["ff_eligible"],
        clone_stale=value["clone_stale"],
        rebase_required=value["rebase_required"],
        session_live=value["session_live"],
        cherry_pick_eligible=value.get("cherry_pick_eligible", False),
        cherry_pick_commit=value.get("cherry_pick_commit"),
        target_branch=value.get("target_branch"),
        commits=[
            WorktreeCommit(
                sha=commit["sha"], short_sha=commit["short_sha"],
                subject=commit["subject"], author=commit["author"],
                date=commit["date"], body=commit["body"],
                files=[GitFileChange(**file) for file in commit.get("files", [])],
                patch=commit.get("patch"),
            )
            for commit in commits
        ],
        dirty_files=[GitFileChange(**file) for file in dirty_files],
        net_empty=value.get("net_empty", False),
        duplicate_commits=[WorktreeDuplicateRef(**ref) for ref in duplicate_commits],
        orphaned=value.get("orphaned", False),
    )


def save_row_cache(path: Path | str) -> None:
    """Atomically persist fingerprint-gated worktree rows across hot reloads.

    A subsequent scan still compares every restored entry with fresh on-disk
    fingerprints before using it, so this file accelerates startup without
    becoming a source of truth for worktree state.
    """
    try:
        target = Path(path)
        with _row_cache_lock:
            entries = [
                {
                    "worktree": str(worktree),
                    "fingerprint": _json_compatible(fingerprint),
                    "target_head": target_head,
                    "row": _json_compatible(asdict(row)),
                }
                for worktree, (fingerprint, target_head, row) in _row_cache.items()
            ]
        # A reload can interrupt its replacement while that process is still
        # doing its first sweep.  Its cache is empty at shutdown, but replacing
        # a known-good snapshot with that empty state turns the next reload
        # cold.  Retain the older rows: each is fingerprint-validated before
        # use, so stale entries are harmless cache misses.
        if not entries:
            logger.info("workspace_manager row-cache empty; retaining prior snapshot")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps({"version": _ROW_CACHE_SNAPSHOT_VERSION, "entries": entries}))
        tmp.replace(target)
        logger.info("workspace_manager saved %d worktree row-cache entries", len(entries))
    except Exception:
        logger.exception("workspace_manager.save_row_cache(%s) failed", path)


def load_row_cache(path: Path | str) -> bool:
    """Seed the in-memory row cache from a previous process snapshot."""
    try:
        target = Path(path)
        if not target.is_file():
            return False
        state = json.loads(target.read_text())
        if (not isinstance(state, dict)
                or state.get("version") != _ROW_CACHE_SNAPSHOT_VERSION
                or not isinstance(state.get("entries"), list)):
            return False
        restored: dict[Path, tuple[tuple, str | None, WorktreeState]] = {}
        for entry in state["entries"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("fingerprint"), list):
                raise ValueError("worktree cache entry is malformed")
            row = _row_from_snapshot(entry.get("row"))
            worktree = Path(entry["worktree"])
            if worktree != row.worktree_path:
                raise ValueError("worktree cache key does not match row path")
            target_head = entry.get("target_head")
            if target_head is not None and not isinstance(target_head, str):
                raise ValueError("worktree cache target_head is malformed")
            restored[worktree] = (tuple(entry["fingerprint"]), target_head, row)
        with _row_cache_lock:
            _row_cache.clear()
            _row_cache.update(restored)
        logger.info("workspace_manager restored %d worktree row-cache entries", len(restored))
        return bool(restored)
    except Exception:
        logger.exception("workspace_manager.load_row_cache(%s) failed", path)
        return False


def scan_cache_stats() -> tuple[int, int]:
    """(hits, misses) counters for sweep attribution logging."""
    return _scan_cache_hits, _scan_cache_misses


def _bump_scan_cache(*, hit: bool) -> None:
    global _scan_cache_hits, _scan_cache_misses
    if hit:
        _scan_cache_hits += 1
    else:
        _scan_cache_misses += 1


def invalidate_row_cache(worktree: Path | None = None) -> None:
    """Drop cached rows (one worktree, or all when None)."""
    with _row_cache_lock:
        if worktree is None:
            _row_cache.clear()
        else:
            _row_cache.pop(worktree, None)
    # The clone->target mapping is stable in production (an origin is not
    # repointed under a running dashboard) but tests repoint REPO_ROOT and
    # rebuild fixtures — clear it whenever rows are invalidated.
    with _clone_target_repo_lock:
        _clone_target_repo_memo.clear()


def scan_all_worktrees(
    *,
    worktrees_dir: Path = WORKTREES_DIR,
    live_session_names: Iterable[str] | None = None,
    session_filter: Callable[[str], bool] | None = None,
    repo_filter: Callable[[str], bool] | None = None,
    use_cache: bool = True,
) -> list[WorktreeState]:
    """Scan ``data/worktrees`` and return one state row per session/repo worktree.

    ``session_filter`` and ``repo_filter`` limit the sweep to matching names — the
    worktree monitor uses it to rescan one org or one session without
    paying for every other worktree's git calls. A skipped session does
    no git work at all.

    ``use_cache`` (default True) enables the fingerprint-gated row memo
    (auto-0peos Phase 1): rows whose fingerprint is unchanged reuse the
    previous pass's computed row (liveness re-stamped; live rows'
    working-tree dirt re-checked). ``use_cache=False`` forces the full
    stateless recompute — the correctness gate compares the two.
    """
    if not worktrees_dir.exists():
        return []

    live = set(live_session_names) if live_session_names is not None else _live_session_names()
    out: list[WorktreeState] = []
    clone_sha_memo: dict[Path | None, str | None] = {}
    # Per-sweep memo for the non-autonomy local-target default-branch lookup
    # behind ``worktree_target_branch_name`` — keyed by managed clone so
    # several worktrees of one repo resolve it once (auto-yq27f). Autonomy
    # rows never touch it: their label comes straight from
    # ``target_branch_and_head`` below with no git.
    clone_target_memo: dict[Path, tuple[bool, str | None]] = {}

    # Per-sweep target memos — generic, no repo-name test: each clone
    # resolves its target repo once (platform checkout or local backing
    # repo), and each distinct target repo's (branch, head) resolves once
    # per sweep. One git head-read per target per sweep is what makes the
    # target head usable as a cache key below.
    target_repo_memo: dict[Path, Path | None] = {}
    target_pair_memo: dict[Path, tuple[str | None, str | None]] = {}

    def _row_target_pair(clone: Path | None) -> tuple[str | None, str | None]:
        if clone is None:
            return (None, None)
        if clone not in target_repo_memo:
            target_repo_memo[clone] = _worktree_target_repo(clone)
        target = target_repo_memo[clone]
        if target is None:
            return (None, None)
        if target not in target_pair_memo:
            target_pair_memo[target] = _target_repo_branch_and_head(target)
        return target_pair_memo[target]

    try:
        session_dirs = sorted(worktrees_dir.iterdir())
    except OSError:
        logger.exception("workspace scan: failed to enumerate %s", worktrees_dir)
        return []

    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue
        if session_filter is not None and not session_filter(session_dir.name):
            continue
        try:
            repo_dirs = sorted(session_dir.iterdir())
        except OSError:
            logger.exception("workspace scan: failed to enumerate %s", session_dir)
            continue
        for repo_dir in repo_dirs:
            if not repo_dir.is_dir():
                continue
            # The filter speaks logical repo names, the same names every
            # caller passes (refresh_local_one's repo_name). Matching the
            # session-unique on-disk basename instead silently excluded every
            # ``<repo>-<session>`` worktree, so a targeted rescan returned
            # nothing and the monitor kept the stale row.
            if repo_filter is not None and not repo_filter(
                _logical_repo_name(repo_dir.name, session_dir.name)
            ):
                continue
            # Only scan real git worktrees. A half-provisioned workspace dir
            # (e.g. clones not yet landed) has no `.git`; running git there
            # makes git walk UP to the enclosing autonomy superrepo, and
            # `git status` then traverses the entire data/
            # tree (every worktree, agent-runs, graph.db, …) — pegging CPU and
            # ballooning RSS until the scan never returns and the dashboard
            # startup hook hangs forever. Skip non-worktree dirs.
            if not (repo_dir / ".git").exists():
                continue
            # The on-disk directory basename is session-unique
            # (``<repo>-<session>``, bead auto-jbz67) but every consumer —
            # dashboard rows, ``repo_name == "autonomy"`` special-casing,
            # review-binding keys, and the ``_session_worktree_dir`` resolver
            # that maps back to this path — expects the bare repo name. Recover
            # it here; legacy bare-``<repo>`` directories pass through unchanged.
            logical_name = _logical_repo_name(repo_dir.name, session_dir.name)
            clone = _find_managed_clone_for_worktree(repo_dir)

            # ── Fingerprint gate (auto-0peos Phase 1) ────────────────
            row_is_live = session_dir.name in live
            target_branch_and_head = _row_target_pair(clone)
            row_target_head = target_branch_and_head[1]
            fp = cached = None
            if use_cache:
                if clone not in clone_sha_memo:
                    clone_sha_memo[clone] = _clone_master_sha(clone)
                fp = _worktree_fingerprint(repo_dir, clone_sha_memo[clone])
                if fp is not None:
                    with _row_cache_lock:
                        cached = _row_cache.get(repo_dir)
                    if cached is not None and cached[0] == fp:
                        # A row's verdicts depend on its target repo's head
                        # (base ref, ff-eligibility), which moves without
                        # touching anything the fingerprint hashes — so the
                        # target head the row was computed against is part
                        # of the reuse key: rows recompute only on sweeps
                        # where their target actually moved. Rows already
                        # requiring rebase stay reusable across forward
                        # target movement (monotonic — it cannot become
                        # false; their base ref is the static fallback).
                        reusable = (
                            cached[1] == row_target_head
                            or cached[2].rebase_required
                        )
                        if reusable:
                            row = replace(cached[2], session_live=row_is_live)
                            if row_is_live:
                                # Unstaged edits touch neither HEAD nor index —
                                # live rows re-check dirt every pass.
                                dirty_or_none = _worktree_dirty_files(repo_dir)
                                dirty_now = dirty_or_none or []
                                tracked_now = [f for f in dirty_now if f.status != "??"]
                                row = replace(
                                    row,
                                    dirty_files=dirty_now,
                                    is_dirty=(True if dirty_or_none is None
                                              else bool(tracked_now)),
                                )
                            _bump_scan_cache(hit=True)
                            out.append(row)
                            continue
                _bump_scan_cache(hit=False)
            branch = _worktree_branch_name(repo_dir)
            clone_stale = _worktree_clone_stale(
                logical_name, clone,
                target_branch_and_head=target_branch_and_head,
            )
            dirty_files_or_none = _worktree_dirty_files(repo_dir)
            dirty_files = dirty_files_or_none or []
            # Tracked-only dirty: untracked '??' entries do not block rebase /
            # merge / cherry-pick and conflating them produces misleading
            # "stash or commit uncommitted changes" tooltips on worktrees that
            # only have leftover runtime artifacts.
            tracked_dirty = [f for f in dirty_files if f.status != "??"]
            # Preserve the previous safety behavior: if git status fails,
            # treat the worktree as dirty even though paths are unavailable.
            is_dirty = True if dirty_files_or_none is None else bool(tracked_dirty)
            unread = ""
            try:
                base_ref = _worktree_dashboard_base_ref(
                    repo_dir, logical_name,
                    target_branch_and_head=target_branch_and_head,
                )
                raw_commits = _worktree_commits(
                    repo_dir, logical_name, base_ref=base_ref,
                )
                # What _worktree_commits_ahead would count: both take git cherry's
                # "+" lines, and cherry is most of what a row costs.
                raw_commits_ahead = len(raw_commits)
                net_empty = bool(raw_commits) and _worktree_net_empty(
                    repo_dir, base_ref=base_ref,
                )
                if net_empty:
                    # Commits that cancel out (e.g. an add followed by its
                    # revert) leave nothing to land; listing them as pending
                    # only asks the operator to merge a no-op.
                    raw_commits = []
                commits = _workflow_resolved_commits(logical_name, raw_commits)
                commits_ahead = len(commits)
                rebase_required = _worktree_rebase_required(
                    repo_dir,
                    logical_name,
                    has_pending_commits=bool(raw_commits),
                    clone_stale=clone_stale,
                    target_branch_and_head=target_branch_and_head,
                )
                git_ff_eligible = (
                    branch is not None
                    and raw_commits_ahead > 0
                    and not clone_stale
                    and not rebase_required
                    and _worktree_ff_only_safe(repo_dir, base_ref=base_ref)
                )
                ff_eligible = git_ff_eligible and commits_ahead > 0
                cherry_pick_eligible, cherry_pick_commit = (
                    _compute_cherry_pick_eligibility(
                        repo_name=logical_name,
                        clone=clone,
                        commits=raw_commits,
                        commits_ahead=raw_commits_ahead,
                        ff_eligible=git_ff_eligible,
                        clone_stale=clone_stale,
                        target_branch_and_head=target_branch_and_head,
                    )
                )
            except WorktreeUnread as exc:
                # Never read as empty: what was last known, and that it isn't now.
                unread = str(exc)
                logger.warning("workspace scan: %s could not be read: %s", repo_dir, unread)
                last = cached[2] if cached is not None else None
                commits = list(last.commits) if last else []
                commits_ahead = last.commits_ahead if last else 0
                net_empty = rebase_required = ff_eligible = cherry_pick_eligible = False
                cherry_pick_commit = None
            if commits_ahead == 0:
                cherry_pick_eligible = False
                cherry_pick_commit = None
            # Resolve the dashboard target-branch label HERE, on the sweep's
            # worker thread, and carry it on the row — the request-path
            # serializer must never spawn git for it (auto-yq27f). Reuses the
            # per-sweep ``target_branch_and_head`` and the clone we already
            # resolved above, so autonomy rows (the dominant case) add no git.
            row_target_branch = worktree_target_branch_name(
                session_dir.name,
                logical_name,
                branch,
                worktrees_dir=worktrees_dir,
                target_branch_and_head=target_branch_and_head,
                clone=clone,
                clone_target_memo=clone_target_memo,
            )
            row = WorktreeState(
                session_name=session_dir.name,
                repo_name=logical_name,
                worktree_path=repo_dir,
                managed_clone=clone,
                branch=branch,
                commits_ahead=commits_ahead,
                is_dirty=is_dirty,
                ff_eligible=ff_eligible,
                clone_stale=clone_stale,
                rebase_required=rebase_required,
                session_live=row_is_live if use_cache else (session_dir.name in live),
                cherry_pick_eligible=cherry_pick_eligible,
                cherry_pick_commit=cherry_pick_commit,
                target_branch=row_target_branch,
                commits=commits,
                dirty_files=dirty_files,
                net_empty=net_empty,
                # fp is None under use_cache when the gitdir is gone —
                # the scan above ran against a broken structure.
                orphaned=(use_cache and fp is None and branch is None),
                unread=unread,
            )
            if use_cache and fp is not None and not unread:
                # Re-fingerprint AFTER the compute: the scan's own
                # ``git status`` refreshes the index file, so a key
                # captured before the scan self-invalidates every pass.
                # The post-scan key reflects the state the scan leaves
                # behind; status does not rewrite an already-fresh
                # index, so the next pass matches. Costs one extra
                # ~115µs fingerprint per MISS only.
                store_fp = _worktree_fingerprint(repo_dir, clone_sha_memo[clone])
                if store_fp is not None:
                    with _row_cache_lock:
                        _row_cache[repo_dir] = (
                            store_fp, row_target_head, row,
                        )
            out.append(row)

    return _suppress_cross_worktree_duplicates(out)


def _duplicate_canonical_rank(row: WorktreeState) -> tuple[bool, bool, str]:
    """Rank choosing which row keeps a commit listed by several rows.

    Higher ranks win: the session that owns the branch (its own
    ``session/<name>`` branch — the author, vs a review checkout), then a
    live session over a dead one, then the most recent session (names are
    date-encoded, so lexicographic order is chronological) — review
    checkouts of an in-flight branch tend to be older than the session
    still driving it.
    """
    owns_branch = row.branch == f"{SESSION_BRANCH_PREFIX}{row.session_name}"
    return (owns_branch, row.session_live, row.session_name)


# sha → stable patch-id. A commit's patch-id is derived from its diff
# content; both are immutable once the sha exists, so this memo never
# invalidates. It converts the dedup pass's per-row subprocess pair
# into a pure dict read on warm sweeps (auto-0peos Phase 1).
_patch_id_memo: dict[str, str] = {}


def _pending_patch_ids(worktree: Path, shas: list[str]) -> dict[str, str]:
    """Map each pending SHA to its stable patch-id.

    One ``git log --no-walk --patch`` piped through ``git patch-id
    --stable`` per row — for the memo-missing SHAs only. SHAs whose
    patch-id can't be computed (empty patches, git failure) are simply
    absent — callers fall back to the SHA itself as the identity key.
    """
    if not shas:
        return {}
    known = {sha: _patch_id_memo[sha] for sha in shas if sha in _patch_id_memo}
    missing = [sha for sha in shas if sha not in known]
    if not missing:
        return known
    rc, patches, _ = _git_output(
        ["log", "--no-walk", "--patch", "--format=commit %H", *missing],
        worktree,
        timeout=60,
    )
    if rc != 0:
        return {}
    try:
        proc = subprocess.run(
            ["git", "patch-id", "--stable"],
            input=patches,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return known
    for line in proc.stdout.splitlines():
        pid, _, sha = line.strip().partition(" ")
        if pid and sha:
            known[sha.strip()] = pid
            _patch_id_memo[sha.strip()] = pid
    return known


def _suppress_cross_worktree_duplicates(rows: list[WorktreeState]) -> list[WorktreeState]:
    """List every pending change on exactly one row.

    The same change shows up on several rows whenever a branch is checked
    out in more than one worktree (review checkouts — identical SHAs) or
    was rebased/copied across session branches (same patch, different
    SHAs). Identity is therefore the patch-id, falling back to the SHA
    when one can't be computed. Keep each ``(repo, patch)`` on one
    canonical row (:func:`_duplicate_canonical_rank`) and move it to
    ``duplicate_commits`` on the rest, so the Worktrees view counts
    pending work once and rows that only mirror another row's commits
    read as resolved.

    Costs one extra ``git log --patch`` + ``git patch-id`` pair per row
    that still has pending commits after the merged filter — and nothing
    when at most one row does.
    """
    with_commits = [row for row in rows if row.commits]
    if len(with_commits) < 2:
        return rows

    row_keys: dict[int, dict[str, tuple[str, str]]] = {}
    for row in with_commits:
        pids = _pending_patch_ids(row.worktree_path, [c.sha for c in row.commits])
        row_keys[id(row)] = {
            commit.sha: (row.repo_name, pids.get(commit.sha, commit.sha))
            for commit in row.commits
        }

    canonical: dict[tuple[str, str], WorktreeState] = {}
    for row in with_commits:
        for key in row_keys[id(row)].values():
            best = canonical.get(key)
            if best is None or _duplicate_canonical_rank(row) > _duplicate_canonical_rank(best):
                canonical[key] = row

    out: list[WorktreeState] = []
    for row in rows:
        keys = row_keys.get(id(row), {})
        dupes = [
            commit for commit in row.commits
            if canonical[keys[commit.sha]] is not row
        ]
        if not dupes:
            out.append(row)
            continue
        kept = [commit for commit in row.commits if commit not in dupes]
        commits_ahead = len(kept)
        out.append(replace(
            row,
            commits=kept,
            commits_ahead=commits_ahead,
            ff_eligible=row.ff_eligible and commits_ahead > 0,
            cherry_pick_eligible=row.cherry_pick_eligible and commits_ahead > 0,
            cherry_pick_commit=row.cherry_pick_commit if commits_ahead > 0 else None,
            duplicate_commits=[
                WorktreeDuplicateRef(
                    sha=commit.sha,
                    short_sha=commit.short_sha,
                    subject=commit.subject,
                    of_session=canonical[keys[commit.sha]].session_name,
                    of_repo=canonical[keys[commit.sha]].repo_name,
                )
                for commit in dupes
            ],
        ))
    return out


def _worktree_has_uncommitted_changes(worktree: Path, *, nested: bool = False) -> bool:
    """Return True if the worktree has TRACKED-file modifications.

    *nested* is for whoever would delete the worktree: a repository inside it
    that has files counts too, since git isn't sent to look into it.

    Untracked files (``git status`` ``??`` lines) do NOT count — they don't
    block rebase, merge, or cherry-pick, and conflating them with real
    uncommitted changes produces misleading "stash or commit" tooltips on
    worktrees that just have leftover runtime artifacts (data/agent-runs/,
    data/experiments.db, etc.) which neither side gitignores.
    """
    return has_working_tree_changes(
        worktree,
        git=git_at,
        nested=nested,
        untracked="no",
        timeout=15,
        error_is_dirty=True,
    )


def _compute_cherry_pick_eligibility(
    *,
    repo_name: str,
    clone: Path | None,
    commits: list,
    commits_ahead: int,
    ff_eligible: bool,
    clone_stale: bool,
    target_branch_and_head: tuple[str | None, str | None] | None = None,
) -> tuple[bool, str | None]:
    """Decide whether to surface a "Cherry Pick to <branch>" button.

    Eligibility (initial scope — single ahead commit):
      - autonomy repo (matches existing merge restriction)
      - clone is in sync (clone_stale==False) so the dry-run target is real
      - exactly one commit ahead, and FF is not already possible
      - ``git merge-tree`` returns a clean tree (no ``<<<<<<<`` markers)

    The dry-run is purely tree-level (no working tree / index / HEAD writes).
    Multi-commit cherry-pick is intentionally out of scope for now — those
    cases remain on the rebase path.
    """
    if repo_name != "autonomy" or clone is None:
        return False, None
    if ff_eligible or clone_stale:
        return False, None
    if commits_ahead != 1 or not commits:
        return False, None
    target_branch, _ = (
        target_branch_and_head if target_branch_and_head is not None
        else _autonomy_target_branch_and_head()
    )
    if target_branch is None:
        return False, None
    sha = commits[0].sha
    clean, _ = _cherry_pick_dry_run(clone, sha, target_branch)
    return (clean, sha if clean else None)


def _cherry_pick_dry_run(
    clone: Path, commit_sha: str, target_branch: str,
) -> tuple[bool, str]:
    """Return ``(clean, summary)`` — True if cherry-picking ``commit_sha`` onto
    ``target_branch`` would auto-merge without conflicts.

    Uses ``git merge-tree BASE OURS THEIRS`` (git 2.34+ legacy syntax) on the
    managed clone. The operation is purely tree-level — no working tree, index,
    or HEAD mutation. Conflicts surface as ``<<<<<<<`` markers in stdout.

    The dry-run does not write any state. Safe to call on every worktree row
    refresh.
    """
    # ``merge-tree`` can include complete blob contents in its output. Keep
    # that output as bytes: a clean commit containing a PNG is not UTF-8 and
    # must not make the worktree scanner fail while checking for conflicts.
    rc, out, _ = _git_output_bytes(
        ["merge-tree", f"{commit_sha}^", target_branch, commit_sha],
        clone,
        timeout=20,
    )
    if rc != 0:
        return False, f"merge-tree exited {rc}"
    if b"<<<<<<<" in out:
        return False, "would conflict"
    return True, "clean"


def _worktree_has_commits_ahead_of_base(worktree: Path, ref: str = "HEAD") -> bool:
    """Return True if *ref* has commits whose patches are not on the base ref.

    Uses ``git cherry`` patch-id matching, mirroring the dashboard's
    :func:`_worktree_commits_ahead`. Without this, a commit that has been
    cherry-picked onto the base ref with a different SHA stays counted
    forever — the original commit on the session branch is not reachable
    from the cherry-picked SHA, so a raw ``rev-list --count base..HEAD``
    keeps reporting it as ahead and ``cleanup_session_worktrees``
    preserves the worktree past the point where its work has landed.

    If the comparison can't be made (git error), returns True so we
    preserve by default.
    """
    base_ref = _repo_integration_base_ref(worktree)
    rc, out, _ = _git_output(
        ["cherry", base_ref, ref],
        worktree,
        timeout=CHERRY_TIMEOUT_S,
    )
    if rc != 0:
        return True
    return any(line.startswith("+ ") for line in out.splitlines())


#: How the reason starts when a worktree stays because kept_work.keep refused.
NOT_KEPT = "could not be kept"


def _reasons_to_preserve(worktree: Path, branch: str) -> tuple[list[str], str | None]:
    """``(why, checked)``: why cleanup must keep *worktree* and its session's
    *branch* (empty when nothing in either would be lost; what git can't
    answer is a reason), and the commit of *branch* that was checked, None
    when there is no such branch.

    The branch is asked as well as HEAD: a session can end with something else
    checked out (a detached HEAD, a stopped rebase, another branch), and
    cleanup deletes the session's branch by name. Any other branch it made
    stays in the clone.
    """
    if _find_managed_clone_for_worktree(worktree) is None and any(worktree.iterdir()):
        # Without its own .git, git would answer for the repository around it.
        return ["its repository can't be found, so nothing says what is in it"], None
    if _worktree_has_uncommitted_changes(worktree, nested=True):
        return ["uncommitted changes"], None
    # Commits only when the tree is clean: a mid-edit worktree is kept anyway.
    if _worktree_has_commits_ahead_of_base(worktree):
        return ["local commits"], None
    ref = f"refs/heads/{branch}"
    rc, _, _ = _git_output(["show-ref", "--verify", "--quiet", ref], worktree, timeout=15)
    if rc == 1:                     # git's own "no such ref"
        return [], None
    sha = _git_output(["rev-parse", "--verify", ref], worktree, timeout=15)[1].strip() if rc == 0 else ""
    if not sha:
        return [f"{branch} could not be read"], None
    if _worktree_has_commits_ahead_of_base(worktree, sha):
        return [f"local commits on {branch}, which is not checked out"], None
    return [], sha


def _delete_checked_branch(clone: Path, branch: str, checked: str | None) -> None:
    """Delete *branch* only while it still is at *checked*, the commit
    :func:`_reasons_to_preserve` looked at; anything that came in since stays.
    As ``git branch -D``, never one that a worktree has checked out."""
    if checked is None:
        return
    ref = f"refs/heads/{branch}"
    rc, held, _ = _git_output(["for-each-ref", "--format=%(worktreepath)", ref], clone, timeout=15)
    if rc != 0 or held.strip():
        logger.warning("workspace cleanup: kept branch %s in %s: %s", branch, clone,
                       f"checked out at {held.strip()}" if rc == 0 else "it could not be read")
        return
    rc, _, err = _git_output(["update-ref", "-d", ref, checked], clone, timeout=15)
    if rc != 0:
        logger.warning("workspace cleanup: kept branch %s in %s: no longer at %s, which was checked (%s)",
                       branch, clone, checked[:12], err.strip())


def _delete_branch(clone: Path, branch: str) -> None:
    """Delete ``branch`` from ``clone`` whatever is on it (a forced cleanup);
    best-effort, logged on failure."""
    rc, _, err = _git_output(["branch", "-D", branch], clone, timeout=15)
    if rc != 0 and "not found" not in err.lower():
        logger.warning(
            "workspace cleanup: failed to delete branch %s in %s: %s",
            branch, clone, err.strip(),
        )


def _log_worktree_removed(path: Path | str, *, method: str) -> None:
    """Log a worktree-directory removal at INFO with a caller stack snippet.

    Every code path that deletes a worktree under ``data/worktrees/`` MUST
    log via this helper (or call something that does). The stack snippet
    makes it possible to attribute a missing-worktree incident to a
    specific call site months after the fact — without it, a silent
    deletion path leaves no audit trail and root-causing requires
    re-instrumenting every caller. See the 2026-05-02 auto-0502-123849
    incident for the original motivation.
    """
    # Trim the immediate frame (this helper) and any internal trampoline
    # so the first non-noise frame the operator sees is the deletion call.
    stack = traceback.extract_stack()[:-1]
    # Keep the last 4 frames — caller chain is short for these helpers
    # and 4 is enough to identify both the workspace_manager function
    # and the upstream API/dispatcher entry point.
    chain = " ← ".join(f"{f.name}@{Path(f.filename).name}:{f.lineno}" for f in stack[-4:])
    logger.info(
        "workspace cleanup: REMOVED %s  method=%s  caller=%s",
        path, method, chain,
    )


def _worktree_remove(clone: Path, worktree: Path) -> tuple[bool, str]:
    """``git worktree remove --force`` from the managed clone. Returns (ok, err)."""
    rc, _, err = _git_output(
        ["worktree", "remove", str(worktree), "--force"],
        clone,
        timeout=30,
    )
    if rc == 0:
        _log_worktree_removed(worktree, method="git-worktree-remove")
    return rc == 0, err.strip()


def _worktree_prune(clone: Path) -> None:
    """Prune stale worktree metadata in the managed clone."""
    _git_output(["worktree", "prune"], clone, timeout=15)


# Process-lifetime memo of the last logged preserve verdict per worktree
# path. ``prune_orphan_worktrees`` re-derives the same "preserve" decision
# for the same stale worktree every 600s forever — before this, that was a
# WARNING every time (a 45-line burst each prune tick for a stable set of
# old worktrees). Only a NEW or CHANGED verdict is worth an operator's
# attention; an unchanged repeat is DEBUG. Module-level dict is acceptable
# for Phase 0 (no persistence across process restarts needed — a fresh
# process logging the first WARNING again is fine).
_preserve_verdict_seen: dict[str, str] = {}


def _log_preserve_verdict(entry: Path, reason: str) -> None:
    """Log a worktree-preserve verdict, demoted to DEBUG on an exact repeat."""
    key = str(entry)
    if _preserve_verdict_seen.get(key) == reason:
        logger.debug("workspace cleanup: preserving %s (%s)", entry, reason)
        return
    _preserve_verdict_seen[key] = reason
    logger.warning("workspace cleanup: preserving %s (%s)", entry, reason)


def cleanup_session_worktrees(
    session_name: str,
    *,
    force: bool = False,
    worktrees_dir: Path,
) -> CleanupResult:
    """Remove worktrees and branch for ``session_name``.

    Walks ``data/worktrees/{session_name}/`` and, for each repo subdirectory:

    - If the worktree has uncommitted changes, or local commits on what is
      checked out or on its ``session/{session_name}`` branch, preserve it
      (unless ``force=True``) and record the reason.
    - Otherwise keep for a while what git doesn't have (:mod:`agents.kept_work`);
      what can't be kept preserves it too.
    - Otherwise run ``git worktree remove --force`` against the managed
      clone, delete the session branch, and prune the clone's worktree
      metadata.

    The containing ``{session_name}`` directory is removed once empty.
    Returns a :class:`CleanupResult` summarizing what was done.
    """
    _refuse_pytest_against_real_worktrees(worktrees_dir, "cleanup_session_worktrees")
    result = CleanupResult()
    session_dir = worktrees_dir / session_name
    if not session_dir.exists():
        return result
    if not session_dir.is_dir():
        result.errors.append((str(session_dir), "not a directory"))
        return result

    branch = f"{SESSION_BRANCH_PREFIX}{session_name}"
    # Each clone touched, with the commit of the session's branch that was checked.
    clones_touched: dict[Path, str | None] = {}

    for entry in sorted(session_dir.iterdir()):
        if not entry.is_dir():
            continue
        checked: str | None = None
        clone = _find_managed_clone_for_worktree(entry)

        if not force:
            reasons, checked = _reasons_to_preserve(entry, branch)
            if reasons:
                reason = ", ".join(reasons)
                result.preserved.append((str(entry), reason))
                _log_preserve_verdict(entry, reason)
                continue

        if clone is not None:
            try:
                kept_work.keep(entry, clone, session_name, _logical_repo_name(entry.name, session_name),
                               branch, forced=force)
            except Exception as exc:  # noqa: BLE001 - what isn't kept isn't removed
                reason = f"{NOT_KEPT}: {exc}"
                if not force:
                    result.preserved.append((str(entry), reason))
                    _log_preserve_verdict(entry, reason)
                    continue
                logger.exception("workspace cleanup: %s is removed by force, nothing kept", entry)

        if clone is None:
            # Stale worktree with no resolvable clone — remove the directory.
            try:
                _force_rmtree(entry)
                _log_worktree_removed(entry, method="rmtree-no-clone")
                result.removed.append(str(entry))
            except OSError as e:
                result.errors.append((str(entry), f"rmtree: {e}"))
            continue

        invalidate_row_cache(entry)
        ok, err = _worktree_remove(clone, entry)
        if not ok:
            # ``git worktree remove`` can fail if the clone's metadata is
            # out of sync with the filesystem; fall back to rmtree + prune.
            if entry.exists():
                try:
                    _force_rmtree(entry)
                    _log_worktree_removed(entry, method="rmtree-fallback")
                except OSError as e:
                    result.errors.append((str(entry), f"remove failed: {err}; rmtree: {e}"))
                    continue
            logger.info(
                "workspace cleanup: 'worktree remove' failed for %s (%s); "
                "fell back to rmtree",
                entry, err,
            )

        result.removed.append(str(entry))
        clones_touched[clone] = checked

    # Drop the now-empty session directory (may still hold files if errors)
    if session_dir.exists():
        try:
            remaining = [p for p in session_dir.iterdir()]
        except OSError:
            remaining = []
        if not remaining:
            try:
                session_dir.rmdir()
                _log_worktree_removed(session_dir, method="rmdir-empty-parent")
            except OSError as e:
                result.errors.append((str(session_dir), f"rmdir: {e}"))

    # Delete the session branch and prune stale worktree metadata in each
    # managed clone we touched. Both are best-effort — a failure here does
    # not roll back the removed worktrees.
    for clone, checked in clones_touched.items():
        # Pruned first: a removed worktree's leftover record would count as
        # having the branch checked out.
        _worktree_prune(clone)
        if force:
            _delete_branch(clone, branch)
        else:
            _delete_checked_branch(clone, branch, checked)

    # Wipe operator-declared review bindings for this session — they're
    # scoped to the worktree and would dangle otherwise. The
    # ``review_state`` cache is per-org and survives this on purpose so
    # the next worktree against the same review re-uses it.
    _delete_review_bindings_for_session(session_name)

    return result


def cleanup_session_worktree(
    session_name: str,
    repo_name: str,
    *,
    force: bool = False,
    worktrees_dir: Path,
) -> CleanupResult:
    """Remove one repo worktree for ``session_name`` while preserving others."""
    _refuse_pytest_against_real_worktrees(worktrees_dir, "cleanup_session_worktree")
    result = CleanupResult()
    session_dir = worktrees_dir / session_name
    entry = _session_worktree_dir(worktrees_dir, session_name, repo_name)
    if not entry.exists():
        return result
    if not entry.is_dir():
        result.errors.append((str(entry), "not a directory"))
        return result
    if session_name in _live_session_names():
        raise WorkspaceError(f"cannot discard live worktree for session {session_name}")

    branch = f"{SESSION_BRANCH_PREFIX}{session_name}"
    clone = _find_managed_clone_for_worktree(entry)

    if not force:
        reasons, checked = _reasons_to_preserve(entry, branch)
        if reasons:
            result.preserved.append((str(entry), ", ".join(reasons)))
            logger.warning(
                "workspace cleanup: preserving %s (%s)",
                entry, ", ".join(reasons),
            )
            return result

    if clone is not None:
        try:
            kept_work.keep(entry, clone, session_name, _logical_repo_name(entry.name, session_name),
                           branch, forced=force)
        except Exception as exc:  # noqa: BLE001 - what isn't kept isn't removed
            reason = f"{NOT_KEPT}: {exc}"
            if not force:
                result.preserved.append((str(entry), reason))
                _log_preserve_verdict(entry, reason)
                return result
            logger.exception("workspace cleanup: %s is removed by force, nothing kept", entry)

    if clone is None:
        try:
            _force_rmtree(entry)
            _log_worktree_removed(entry, method="rmtree-no-clone")
            result.removed.append(str(entry))
        except OSError as e:
            result.errors.append((str(entry), f"rmtree: {e}"))
            return result
    else:
        ok, err = _worktree_remove(clone, entry)
        if not ok:
            if entry.exists():
                try:
                    _force_rmtree(entry)
                    _log_worktree_removed(entry, method="rmtree-fallback")
                except OSError as e:
                    result.errors.append((str(entry), f"remove failed: {err}; rmtree: {e}"))
                    return result
            logger.info(
                "workspace cleanup: 'worktree remove' failed for %s (%s); "
                "fell back to rmtree",
                entry, err,
            )

        result.removed.append(str(entry))
        _worktree_prune(clone)
        if force:
            _delete_branch(clone, branch)
        else:
            _delete_checked_branch(clone, branch, checked)

    if session_dir.exists():
        try:
            remaining = [p for p in session_dir.iterdir()]
        except OSError:
            remaining = []
        if not remaining:
            try:
                session_dir.rmdir()
                _log_worktree_removed(session_dir, method="rmdir-empty-parent")
            except OSError as e:
                result.errors.append((str(session_dir), f"rmdir: {e}"))

    # Wipe operator-declared review bindings scoped to this exact
    # (session, repo) pair. The cache stays put.
    _delete_review_bindings_for_session_repo(session_name, repo_name)

    return result


def _review_binding_org(session_name: str) -> str:
    """Where a session's review bindings live: the same org the Worktrees
    monitor writes them to (``worktree_monitor._store_org``: the session's
    org, else personal), so cleanup deletes the rows that exist. It was the
    literal "autonomy" (auto-2v6ay.2, D5)."""
    try:
        from tools.dashboard.worktree_monitor import _store_org
        return _store_org(session_name)
    except Exception:
        return "personal"


def _delete_review_bindings_for_session(session_name: str) -> int:
    """Hard-delete every review-binding row scoped to ``session_name``."""
    try:
        from tools.graph import settings_ops
        from tools.graph.schemas.worktree_review_binding import (
            SET_ID as REVIEW_BINDING_SET_ID,
        )
    except Exception:
        logger.warning(
            "workspace cleanup: settings_ops unavailable; skipping "
            "review binding cleanup for %s",
            session_name,
        )
        return 0
    try:
        return settings_ops.remove_settings_by_key_prefix(
            REVIEW_BINDING_SET_ID,
            prefix=session_name,
            org=_review_binding_org(session_name),
        )
    except Exception:
        logger.warning(
            "workspace cleanup: review binding cleanup failed for %s",
            session_name,
            exc_info=True,
        )
        return 0


def _delete_review_bindings_for_session_repo(
    session_name: str,
    repo_name: str,
) -> int:
    """Hard-delete every review-binding row scoped to ``(session, repo)``."""
    try:
        from tools.graph import settings_ops
        from tools.graph.schemas.worktree_review_binding import (
            SET_ID as REVIEW_BINDING_SET_ID,
        )
    except Exception:
        return 0
    try:
        return settings_ops.remove_settings_by_key_prefix(
            REVIEW_BINDING_SET_ID,
            prefix=f"{session_name}:{repo_name}",
            org=_review_binding_org(session_name),
        )
    except Exception:
        logger.warning(
            "workspace cleanup: review binding cleanup failed for %s/%s",
            session_name,
            repo_name,
            exc_info=True,
        )
        return 0


def prune_orphan_worktrees(
    live_session_names: Iterable[str],
    *,
    force: bool = False,
    worktrees_dir: Path,
) -> dict[str, CleanupResult]:
    """Clean worktrees for sessions no longer in ``live_session_names``.

    Scans ``worktrees_dir`` and calls :func:`cleanup_session_worktrees` for
    each subdirectory whose name is not in ``live_session_names``.
    Returns a mapping of ``session_name → CleanupResult``.
    """
    _refuse_pytest_against_real_worktrees(worktrees_dir, "prune_orphan_worktrees")
    if not worktrees_dir.exists():
        return {}
    live = set(live_session_names)
    results: dict[str, CleanupResult] = {}
    for entry in sorted(worktrees_dir.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name in live:
            continue
        results[entry.name] = cleanup_session_worktrees(
            entry.name, force=force, worktrees_dir=worktrees_dir,
        )
    return results


def moving_branch_followed() -> str | None:
    """The moving branch (dev) this machine follows, or None. While it follows
    one, its next update resets the platform checkout to that branch's tip
    (software_update.apply_update), which removes any commit merged here
    (auto-16gvd)."""
    from tools.dashboard import software_update

    branch = software_update._track_branch()
    return branch if branch in software_update._MOVING_BRANCHES else None


def _refuse_merge_the_next_update_removes() -> None:
    """Raise WorkspaceError where a merge here would not last. Called before a
    session's commit moves the checkout."""
    branch = moving_branch_followed()
    if branch is not None:
        raise WorkspaceError(
            f"not merged: this machine follows {branch}, so its next update would remove a "
            "commit merged here. Send your branch name and commit ids to the merge coordinator "
            "on Home (graph crosstalk send), which lands them for every machine"
        )


def merge_session_worktree(
    session_name: str,
    repo_name: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> dict[str, str]:
    """Fast-forward a local checkout from a session worktree's branch."""
    worktree = _session_worktree_dir(worktrees_dir, session_name, repo_name)
    if not worktree.exists() or not worktree.is_dir():
        raise WorkspaceError(f"worktree not found: {worktree}")

    clone = _find_managed_clone_for_worktree(worktree)
    if clone is None:
        raise WorkspaceError(f"managed clone not found for worktree: {worktree}")

    branch = _worktree_branch_name(worktree)
    if branch is None:
        raise WorkspaceError(f"worktree is detached or unreadable: {worktree}")

    is_dirty = _worktree_has_uncommitted_changes(worktree)
    base_ref = _worktree_dashboard_base_ref(worktree, repo_name)
    commits_ahead = _worktree_commits_ahead(worktree, base_ref=base_ref)
    ff_eligible = commits_ahead > 0 and _worktree_ff_only_safe(worktree, base_ref=base_ref)
    if not ff_eligible:
        raise WorkspaceError(
            f"worktree {session_name}/{repo_name} is not ff-eligible "
            f"(ahead={commits_ahead}, dirty={is_dirty}, branch={branch!r})"
        )
    return merge_branch_from_clone(clone, repo_name, branch)


def merge_branch_from_clone(clone: Path, repo_name: str, branch: str) -> dict[str, str]:
    """Fast-forward the local target of *repo_name* to managed clone
    *clone*'s *branch*: a container worktree's merge, and a microVM
    session's once its commits are imported into the clone (auto-smc8m)."""
    if repo_name == "autonomy":
        _refuse_merge_the_next_update_removes()
        target_repo = REPO_ROOT
        target_branch, _target_head = _autonomy_target_branch_and_head()
        if target_branch is None:
            raise WorkspaceError("could not determine autonomy integration branch")
    else:
        target_repo = _local_workspace_target_for_clone(clone)
        if target_repo is None:
            raise WorkspaceError(
                f"merge target unsupported for repo {repo_name!r}; expected "
                "an API-managed local workspace repository"
            )
        target_branch = _repo_default_branch(target_repo)
        if target_branch is None:
            raise WorkspaceError(
                f"could not determine integration branch for local workspace repo {repo_name!r}"
            )

    with _to_fetch_from(clone) as place:
        _run_git(["fetch", place, branch], cwd=target_repo)
    target_sha = _run_git(["rev-parse", "FETCH_HEAD"], cwd=target_repo).strip()
    rc, current_head, _ = _git_output(
        ["rev-parse", "--verify", f"refs/heads/{target_branch}"],
        target_repo,
        timeout=15,
    )
    if rc != 0:
        raise WorkspaceError(f"target branch not found: {target_branch}")
    current_head = current_head.strip()

    rc, _, _ = _git_output(["merge-base", "--is-ancestor", current_head, target_sha], target_repo, timeout=15)
    if rc != 0:
        raise WorkspaceError(
            f"selected branch tip is not fast-forward eligible from {target_branch}"
        )

    if repo_name == "autonomy":
        rc, head_branch, _ = _git_output(
            ["symbolic-ref", "--quiet", "--short", "HEAD"],
            target_repo,
            timeout=15,
        )
    else:
        # API-managed repositories are bare, so no working tree can be checked
        # out. Advancing the branch ref is the complete fast-forward operation.
        rc, head_branch = 1, ""
    if rc == 0 and head_branch.strip() == target_branch:
        _run_git(["merge", "--ff-only", target_sha], cwd=target_repo)
    else:
        _run_git(
            ["update-ref", f"refs/heads/{target_branch}", target_sha, current_head],
            cwd=target_repo,
        )

    commit = _run_git(
        ["rev-parse", "--verify", f"refs/heads/{target_branch}"],
        cwd=target_repo,
    ).strip()
    _sync_managed_clone_branch_ref(clone, target_repo, target_branch)
    message = _run_git(["log", "-1", "--pretty=%s", commit], cwd=target_repo).strip()
    return {
        "commit": commit,
        "message": message,
        "target_repo": str(target_repo),
        "target_branch": target_branch,
    }


def cherry_pick_session_worktree(
    session_name: str,
    repo_name: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> dict[str, str]:
    """Apply a single ahead commit from a session worktree onto host ``target_branch``.

    Pre-checked eligibility (one-ahead + clean merge-tree dry-run + autonomy +
    not stale) is recomputed before commit so a stale row in the UI cannot
    drive a cherry-pick that would conflict.

    On any failure during ``git cherry-pick`` (rare given the pre-check, but
    possible if state changed between dry-run and apply), the in-progress
    cherry-pick is aborted so the host repo is left in its prior state.
    """
    worktree = _session_worktree_dir(worktrees_dir, session_name, repo_name)
    if not worktree.exists() or not worktree.is_dir():
        raise WorkspaceError(f"worktree not found: {worktree}")

    clone = _find_managed_clone_for_worktree(worktree)
    if clone is None:
        raise WorkspaceError(f"managed clone not found for worktree: {worktree}")

    branch = _worktree_branch_name(worktree)
    if branch is None:
        raise WorkspaceError(f"worktree is detached or unreadable: {worktree}")

    if repo_name != "autonomy":
        raise WorkspaceError(
            f"cherry-pick unsupported for repo {repo_name!r}; "
            "only 'autonomy' can be cherry-picked from the dashboard today"
        )
    _refuse_merge_the_next_update_removes()

    base_ref = _worktree_dashboard_base_ref(worktree, repo_name)
    commits = _worktree_commits(worktree, repo_name, base_ref=base_ref)
    commits_ahead = _worktree_commits_ahead(worktree, base_ref=base_ref)
    clone_stale = _worktree_clone_stale(repo_name, clone)
    ff_eligible = (
        commits_ahead > 0
        and not clone_stale
        and _worktree_ff_only_safe(worktree, base_ref=base_ref)
    )
    eligible, sha = _compute_cherry_pick_eligibility(
        repo_name=repo_name,
        clone=clone,
        commits=commits,
        commits_ahead=commits_ahead,
        ff_eligible=ff_eligible,
        clone_stale=clone_stale,
    )
    if not eligible or sha is None:
        raise WorkspaceError(
            f"worktree {session_name}/{repo_name} is not cherry-pick eligible "
            f"(ahead={commits_ahead}, ff_eligible={ff_eligible}, "
            f"clone_stale={clone_stale})"
        )

    target_branch, _ = _autonomy_target_branch_and_head()
    if target_branch is None:
        raise WorkspaceError("could not determine autonomy integration branch")

    target_repo = REPO_ROOT
    rc, head_branch, _ = _git_output(
        ["symbolic-ref", "--quiet", "--short", "HEAD"], target_repo, timeout=15,
    )
    if rc != 0 or head_branch.strip() != target_branch:
        raise WorkspaceError(
            f"host HEAD must be on {target_branch} to cherry-pick "
            f"(currently on {head_branch.strip() or 'detached'!r})"
        )

    # Auto-stash any uncommitted host edits so cherry-pick can apply.
    # Host working trees are *live* (uvicorn --reload watches the same
    # files), so leaving the operator with no remediation but "stash or
    # commit before cherry-picking" silently regressed deployed
    # behaviour every time someone had unsaved tweaks. We stash, run
    # the cherry-pick, then pop — mirroring the recovery logic in
    # ``agents/dispatcher.py:merge_branch`` so both paths handle dirty
    # trees the same way. Untracked files don't count
    # (``_worktree_has_uncommitted_changes`` already filters them).
    stashed = False
    if _worktree_has_uncommitted_changes(target_repo):
        rc, _, stash_err = _git_output(
            ["stash", "push", "-m",
             f"dispatcher-auto-stash-cherry-pick-{session_name}"],
            target_repo, timeout=15,
        )
        if rc != 0:
            raise WorkspaceError(
                f"host working tree has uncommitted tracked changes and "
                f"git stash failed: {stash_err.strip()}"
            )
        stashed = True

    fetched_sha: str | None = None
    cherry_landed = False
    try:
        with _to_fetch_from(clone) as place:
            _run_git(["fetch", place, branch], cwd=target_repo)
        fetched_sha = _run_git(
            ["rev-parse", "FETCH_HEAD"], cwd=target_repo,
        ).strip()

        rc, cherry_out, cherry_err = _git_output(
            ["cherry-pick", fetched_sha], target_repo, timeout=60,
        )
        if rc != 0:
            # Apply failed despite clean dry-run — rare, but possible
            # if the repo state shifted between probe and apply. Abort
            # so the host tree returns to its prior state, then surface
            # the error. The ``finally`` below pops our stash, so the
            # operator's edits are restored before the raise propagates.
            _git_output(["cherry-pick", "--abort"], target_repo, timeout=15)
            raise WorkspaceError(
                f"cherry-pick failed: {cherry_err.strip() or cherry_out.strip()}"
            )
        cherry_landed = True

        new_commit = _run_git(
            ["rev-parse", "--verify", f"refs/heads/{target_branch}"],
            cwd=target_repo,
        ).strip()
        _sync_managed_clone_branch_ref(clone, target_repo, target_branch)
        message = _run_git(
            ["log", "-1", "--pretty=%s", new_commit], cwd=target_repo,
        ).strip()
        return {
            "commit": new_commit,
            "source_commit": sha,
            "message": message,
            "target_repo": str(target_repo),
            "target_branch": target_branch,
        }
    finally:
        # Restore the host's working-tree edits unconditionally so we
        # don't quietly leave the host stripped across an error path.
        if stashed:
            rc, _, pop_err = _git_output(
                ["stash", "pop"], target_repo, timeout=15,
            )
            if rc != 0 and cherry_landed:
                # Pop conflicts with the just-cherry-picked commit. The
                # host's local edits and the picked commit touch the
                # same hunks. Revert the cherry-pick so the host's
                # edits can be popped back; the operator must
                # re-trigger after resolving.
                _git_output(
                    ["reset", "--hard", "HEAD~1"], target_repo, timeout=15,
                )
                _git_output(["stash", "pop"], target_repo, timeout=15)
                raise WorkspaceError(
                    f"STASH_POP_CONFLICT: cherry-pick of "
                    f"{(fetched_sha or '?')[:8]} succeeded but host "
                    f"edits conflict with the picked code. Reverted "
                    f"cherry-pick to restore host state. Resolve the "
                    f"host edits and re-trigger. ({pop_err.strip()})"
                )
            # If the cherry-pick had already raised (cherry_landed=False)
            # and pop ALSO failed, we leave the stash in place. The
            # cherry-pick error is already propagating; the stash sits
            # in ``git stash list`` for the operator to recover
            # manually. Don't shadow the original error from finally.


def _session_worktree_path(
    session_name: str,
    repo_name: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> Path:
    worktree = _session_worktree_dir(worktrees_dir, session_name, repo_name)
    if not worktree.exists() or not worktree.is_dir():
        raise WorkspaceError(f"worktree not found: {worktree}")
    return worktree


def _session_worktree_context(
    session_name: str,
    repo_name: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> tuple[Path, Path, str]:
    """Resolve a session/repo pair to worktree, managed clone, and branch."""
    worktree = _session_worktree_path(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )

    clone = _find_managed_clone_for_worktree(worktree)
    if clone is None:
        raise WorkspaceError(f"managed clone not found for worktree: {worktree}")

    branch = _worktree_branch_name(worktree)
    if branch is None:
        raise WorkspaceError(f"worktree is detached or unreadable: {worktree}")

    return worktree, clone, branch


def _rebase_required_info(
    session_name: str,
    target_repo: Path,
    target_branch: str,
    commit_sha: str,
) -> dict[str, str | int | bool]:
    """Return structured rebase metadata for ``commit_sha`` against ``target_branch``."""
    rc, out, err = _git_output(
        ["merge-base", f"refs/heads/{target_branch}", commit_sha],
        target_repo,
        timeout=15,
    )
    if rc != 0:
        raise WorkspaceError(
            f"could not determine fork point for {commit_sha[:7]} against {target_branch}: {err.strip()}"
        )
    fork_sha = out.strip()
    rc, out, err = _git_output(
        ["rev-list", "--count", f"{fork_sha}..refs/heads/{target_branch}"],
        target_repo,
        timeout=15,
    )
    if rc != 0:
        raise WorkspaceError(
            f"could not determine commits behind for {commit_sha[:7]} against {target_branch}: {err.strip()}"
        )
    try:
        commits_behind = int(out.strip() or "0")
    except ValueError as exc:
        raise WorkspaceError(
            f"could not parse commits-behind count for {commit_sha[:7]} against {target_branch}"
        ) from exc
    return {
        "target_branch": target_branch,
        "commits_behind": commits_behind,
        "fork_sha": fork_sha,
        "session_live": _session_is_live(session_name),
    }


def get_session_worktree_rebase_info(
    session_name: str,
    repo_name: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
    sync_managed_clone_target: bool = False,
) -> dict[str, str | int | bool]:
    """Return rebase guidance for the next pending dashboard commit."""
    worktree, clone, branch = _session_worktree_context(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )

    if repo_name != "autonomy":
        raise WorkspaceError(
            f"merge target unsupported for repo {repo_name!r}; "
            "only 'autonomy' can be merged from the dashboard today"
        )

    target_branch, _target_head = _autonomy_target_branch_and_head()
    if target_branch is None:
        raise WorkspaceError("could not determine autonomy integration branch")

    if sync_managed_clone_target:
        _sync_managed_clone_branch_ref(clone, REPO_ROOT, target_branch)

    # Ensure the target repo can resolve the selected commit SHA when we
    # compute fork-point / behind counts for request-rebase and merge errors.
    with _to_fetch_from(clone) as place:
        _run_git(["fetch", place, branch], cwd=REPO_ROOT)

    base_ref = _worktree_dashboard_base_ref(worktree, repo_name)
    pending = _dashboard_pending_commit_shas(worktree, repo_name, base_ref=base_ref)
    if not pending:
        raise WorkspaceError("no pending commits for this worktree")

    info = _rebase_required_info(
        session_name,
        REPO_ROOT,
        target_branch,
        pending[0],
    )
    info["commit"] = pending[0]
    info["is_dirty"] = _worktree_has_uncommitted_changes(worktree)
    return info


def sync_session_worktree_base(
    session_name: str,
    repo_name: str,
    *,
    org: str | None = None,
    worktrees_dir: Path = WORKTREES_DIR,
) -> dict[str, str]:
    """Sync the managed clone's integration branch from the repository's own
    source (:func:`sync_managed_clone_base`; *org*, the session's, for a
    GitHub repository's token)."""
    _worktree, clone, _branch = _session_worktree_context(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )
    return {
        "target_branch": sync_managed_clone_base(clone, repo_name, org=org),
        "managed_clone": str(clone),
    }


def sync_managed_clone_base(clone: Path, repo_name: str, *, org: str | None = None) -> str:
    """Sync managed clone *clone*'s integration branch from the repository's
    own source (a container worktree's sync-base, and a microVM session's
    before its guest is sent the commits, auto-smc8m): the branch. The source
    is chosen by :func:`_worktree_target_repo` (auto-fe1rl):

    * the platform checkout (``REPO_ROOT``): its integration branch, as
      always;
    * an API-managed local backing repository: its default branch, exactly
      as :func:`merge_branch_from_clone` syncs the clone after a merge;
    * a GitHub repository: fetch-origin's refresh (the launch-time fetch,
      :func:`_ensure_managed_clone_locked`, with *org*'s token for the
      repository's owner); its default branch."""
    target_repo = _worktree_target_repo(clone)
    if target_repo is not None and Path(target_repo).resolve() == Path(REPO_ROOT).resolve():
        target_branch, _target_head = _autonomy_target_branch_and_head()
        if target_branch is None:
            raise WorkspaceError("could not determine autonomy integration branch")
        _sync_managed_clone_branch_ref(clone, REPO_ROOT, target_branch)
        return target_branch

    local = _local_workspace_target_for_clone(clone)
    if local is not None:
        target_branch = _repo_default_branch(local)
        _sync_managed_clone_branch_ref(clone, local, target_branch)
        return target_branch

    from agents.capabilities.github.service import GithubCredentialError, github_token_for_owner

    url = recorded_address(clone) or ""
    host, slug = parse_repo_url(url)
    if not github_host(host):
        raise WorkspaceError(f"{repo_name!r}: origin is on {host!r}, not a GitHub repository")
    if not org:
        raise WorkspaceError(f"{repo_name!r}: the session's organization is not known")
    try:
        token, missing = token_or_none(github_token_for_owner, slug.split("/", 1)[0], org)
    except GithubCredentialError as exc:
        raise WorkspaceError(str(exc)) from exc
    try:
        with _clone_lock(clone):
            _ensure_managed_clone_locked(url, clone, git_timeout=300, limit=300,
                                         auth=_token_git_auth(host, token))
    except WorkspaceError as exc:
        if missing is not None and sign_in_wanted(exc):
            raise WorkspaceError(str(missing)) from exc
        raise
    return _repo_default_branch(clone)


def get_session_worktree_commit_detail(
    session_name: str,
    repo_name: str,
    sha: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> WorktreeCommit:
    """Return one ahead commit, including its patch, for API review."""
    worktree, _clone, _branch = _session_worktree_context(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )
    base_ref = _worktree_dashboard_base_ref(worktree, repo_name)
    resolved = _resolve_worktree_commit(worktree, sha)
    pending = _dashboard_pending_commit_shas(worktree, repo_name, base_ref=base_ref)
    if resolved not in pending:
        raise WorkspaceError(f"commit is not in worktree ahead range: {sha}")
    commit = _read_worktree_commit(worktree, resolved, include_patch=True)
    if commit is None:
        raise WorkspaceError(f"commit could not be read: {sha}")
    return commit


def get_session_worktree_bundle(
    session_name: str,
    repo_name: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> bytes:
    """The worktree's ahead range (the dashboard's review base..branch) as a
    git bundle, so another machine fetches exactly these commits, authors and
    messages included, instead of a patch file handed around by hand."""
    worktree, _clone, branch = _session_worktree_context(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )
    base_ref = _worktree_dashboard_base_ref(worktree, repo_name)
    if not base_ref:
        raise WorkspaceError(f"worktree has no review base: {worktree}")
    try:
        result = git_at(["bundle", "create", "-", f"{base_ref}..{branch}"], worktree, text=False, timeout=120)
    except git_safe.RefusedCopy as exc:
        raise WorkspaceError(str(exc)) from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        if "empty bundle" in detail:
            raise WorktreeNothingAhead(f"no commits ahead of the review base: {session_name}/{repo_name}")
        raise WorkspaceError(detail or f"bundle failed for {session_name}/{repo_name}")
    return result.stdout


class WorktreeNothingAhead(WorkspaceError):
    """The worktree has no commits ahead of its review base: nothing to bundle."""


_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git's canonical empty tree


def sign_request_diff(
    session_name: str,
    repo_name: str,
    parent_sha: str | None,
    tree_sha: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> dict:
    """Files + unified patch for a commit that is not yet in history.

    A commit blocked awaiting its signature has no SHA, but git has already
    written its tree object, so the change can be diffed live from the payload's
    parent and tree — the same subprocess-git-on-the-worktree pattern the commit
    overlay already uses. Returns ``{"files": [{"status","path"}], "patch": str}``.
    A root commit (no parent) diffs against the empty tree. Raises
    WorkspaceError when the worktree or the tree object is gone: an empty diff
    would read as "no changes" to someone about to sign it.
    """
    worktree = _session_worktree_path(session_name, repo_name, worktrees_dir=worktrees_dir)
    return _tree_diff(worktree, repo_name, parent_sha, tree_sha)


class DiffTooLarge(WorkspaceError):
    """A commit's patch over the bound a signature may cover: refused whole,
    never truncated (an approval covers the whole diff)."""

    def __init__(self, limit: int):
        self.limit = limit
        super().__init__(f"diff too large: more than {limit} bytes")


def bundled_tree_diff(clone: Path, bundle: bytes | None, repo_name: str, parent_sha: str | None,
                      tree_sha: str, *, signed=None, max_patch: int | None = None,
                      deadline_s: float | None = None) -> dict:
    """:func:`sign_request_diff` for a microVM session, from the objects
    themselves (auto-5xjcf): *bundle* (its guest's git.bundle with the
    commit's tree) is fetched into a scratch repository whose alternate is
    the managed *clone* (read only: nothing is written into it), and the
    tree must be there, else WorkspaceError. *bundle* None: the guest had
    nothing beyond the base to send (a tree the base already holds).

    The parent is bound too (security review): it must be at or behind the
    clone's integration base (``merge-base --is-ancestor`` in the clone, not
    the scratch), or a commit *signed* accepts (``signed(scratch, parent)``:
    an earlier commit of the session, signed through the desk); anything
    else is refused, so a fabricated parent cannot carry content the
    operator never saw. The patch is read in one pass, at most *max_patch*
    bytes within *deadline_s* seconds: past either, git is killed there and
    then, and :class:`DiffTooLarge` (or WorkspaceError) is raised."""
    import tempfile

    try:
        common = git_safe.check(clone, every_object=True)
    except (git_safe.RefusedCopy, OSError) as exc:
        raise WorkspaceError(f"no managed clone of {repo_name}: {exc}") from exc
    with tempfile.TemporaryDirectory(prefix="sign-bundle-") as tmp:
        scratch = Path(tmp) / "scratch.git"
        rc, _, err = _plain_git(["init", "-q", "--bare", str(scratch)], Path(tmp))
        if rc != 0:
            raise WorkspaceError(f"scratch repository: {err.strip()}")
        (scratch / "objects" / "info" / "alternates").write_text(
            str(Path(common) / "objects") + "\n")
        if bundle is not None:
            path = Path(tmp) / "sign.bundle"
            path.write_bytes(bundle)
            rc, _, err = _plain_git(
                ["fetch", "-q", "--no-tags", str(path), "+refs/*:refs/fetched/*"], scratch, timeout=600)
            if rc != 0:
                raise WorkspaceError(f"the session's bundle of {repo_name} does not fetch: "
                                     f"{err.strip()[:500]}")
        if parent_sha is not None:
            if _plain_git(["cat-file", "-e", f"{parent_sha}^{{commit}}"], scratch)[0] != 0:
                raise WorkspaceError(f"parent {parent_sha} is not in {repo_name}")
            base = _repo_integration_base_ref(clone)
            in_base = _git_output(["merge-base", "--is-ancestor", parent_sha, base], clone)[0] == 0
            if not in_base and not (signed is not None and signed(scratch, parent_sha)):
                raise WorkspaceError(f"parent {parent_sha} is neither at or behind {base} "
                                     f"of {repo_name} nor a signed commit")
        patch = None
        if max_patch is not None:
            if _plain_git(["cat-file", "-e", f"{tree_sha}^{{tree}}"], scratch)[0] != 0:
                raise WorkspaceError(f"tree {tree_sha} is not in {repo_name}")
            patch = _bounded_patch(scratch, parent_sha or _EMPTY_TREE, tree_sha,
                                   max_patch, deadline_s)
        return _tree_diff(scratch, repo_name, parent_sha, tree_sha, patch=patch, git=_plain_git)


def _bounded_patch(repo: Path, base: str, tree: str, limit: int,
                   deadline_s: float | None) -> str:
    """git's patch of *base*..*tree*, read once: at most *limit* bytes and
    within *deadline_s* seconds (its exit included), git killed the moment
    either is passed (:class:`DiffTooLarge`, or WorkspaceError for the
    deadline); a nonzero exit is WorkspaceError, never an empty patch."""
    import selectors
    import time

    proc = subprocess.Popen(["git", "diff-tree", "-p", "--find-renames", base, tree],
                            cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    end = None if deadline_s is None else time.monotonic() + deadline_s
    out = bytearray()
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            while True:
                wait = None if end is None else end - time.monotonic()
                if wait is not None and wait <= 0:
                    raise WorkspaceError(f"the diff of {tree} took longer than {deadline_s} s")
                if not sel.select(wait):
                    continue
                chunk = os.read(proc.stdout.fileno(), 1 << 20)
                if not chunk:
                    break
                out += chunk
                if len(out) > limit:
                    raise DiffTooLarge(limit)
        wait = None if end is None else max(0.0, end - time.monotonic())
        try:
            status = proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            raise WorkspaceError(f"the diff of {tree} took longer than {deadline_s} s") from None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
    if status != 0:
        # Never an empty patch: that would read as "no changes".
        raise WorkspaceError(f"git diff-tree of {tree} exited {status}")
    return out.decode("utf-8", "replace")


def _tree_diff(worktree: Path, repo_name: str, parent_sha: str | None, tree_sha: str,
               *, patch: str | None = None, git=None) -> dict:
    git = git or _git_output
    rc_tree, _, _ = git(["cat-file", "-e", f"{tree_sha}^{{tree}}"], worktree)
    if rc_tree != 0:
        raise WorkspaceError(f"tree {tree_sha} is not in {repo_name}")
    base = parent_sha or _EMPTY_TREE
    # per-file add/delete counts, so the overlay's "+N -N" summary renders
    counts: dict[str, tuple[int, int]] = {}
    rc_num, numstat, _ = git(
        ["diff-tree", "-r", "--numstat", "--find-renames", base, tree_sha], worktree
    )
    if rc_num == 0:
        for line in numstat.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                add = 0 if parts[0] == "-" else int(parts[0])
                dele = 0 if parts[1] == "-" else int(parts[1])
                counts[parts[-1]] = (add, dele)
    rc_ns, name_status, _ = git(
        ["diff-tree", "-r", "--name-status", "--find-renames", base, tree_sha], worktree
    )
    files = []
    if rc_ns == 0:
        for line in name_status.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                path = parts[-1]
                add, dele = counts.get(path, (0, 0))
                files.append({"status": parts[0], "path": path,
                              "additions": add, "deletions": dele})
    if patch is not None:
        # Already read, in its one bounded pass (bundled_tree_diff).
        return {"files": files, "patch": patch}
    rc_p, patch, _ = git(
        ["diff-tree", "-p", "--find-renames", base, tree_sha], worktree
    )
    return {"files": files, "patch": patch if rc_p == 0 else ""}


def get_repo_commit_detail(
    repo_path: Path,
    sha: str,
    *,
    include_patch: bool = True,
) -> WorktreeCommit:
    """Read one commit (subject, body, files, optionally patch) from any repo path.

    Used by the activity-feed worktree-merge diff overlay (auto-24a60):
    after a merge to master, the commit is no longer in any session
    worktree's "ahead range" (which is what
    :func:`get_session_worktree_commit_detail` requires), but it is in
    the main repo's history. This wrapper shares the same reader
    plumbing without the ahead-range gate.
    """
    if not repo_path.exists():
        raise WorkspaceError(f"repo path does not exist: {repo_path}")
    resolved = _resolve_worktree_commit(repo_path, sha)
    commit = _read_worktree_commit(repo_path, resolved, include_patch=include_patch)
    if commit is None:
        raise WorkspaceError(f"commit could not be read: {sha}")
    return commit


def get_session_worktree_dirty_detail(
    session_name: str,
    repo_name: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> WorktreeDirtyDetail:
    """Return dirty file metadata and unified diff for one worktree."""
    worktree = _session_worktree_path(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )
    dirty_files = _worktree_dirty_files(worktree)
    if dirty_files is None:
        raise WorkspaceError(f"could not read dirty file state for worktree: {worktree}")

    numstats = _worktree_dirty_numstats(worktree)
    files = [
        GitFileChange(
            status=file.status,
            path=file.path,
            additions=numstats.get(file.path, (0, 0))[0],
            deletions=numstats.get(file.path, (0, 0))[1],
        )
        for file in dirty_files
    ]
    return WorktreeDirtyDetail(
        files=files,
        patch=_worktree_dirty_patch(worktree),
    )


def get_session_worktree_integrated_diff(
    session_name: str,
    repo_name: str,
    *,
    base_sha: str | None = None,
    head_sha: str | None = None,
    worktrees_dir: Path = WORKTREES_DIR,
) -> WorktreeDirtyDetail:
    """Return the integrated PR diff for one worktree.

    Default is ``merge-base..HEAD``: the operator-classic "everything
    on this branch" diff. When ``base_sha`` and ``head_sha`` are both
    supplied, the diff is scoped to ``base_sha..head_sha`` so stacked
    reviews render only their own commits.

    When the explicit base/head SHAs aren't present locally, the
    return value carries ``stale=True`` with a human-readable
    ``reason`` instead of raising — the UI surfaces a refresh-needed
    indicator instead of silently diffing the wrong range.
    """
    worktree = _session_worktree_path(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )
    if base_sha and head_sha:
        if not _worktree_has_object(worktree, base_sha) or not _worktree_has_object(
            worktree, head_sha
        ):
            return WorktreeDirtyDetail(
                files=[],
                patch=None,
                stale=True,
                reason="cached SHA not present locally; refresh required",
            )
        return _diff_for_explicit_shas(worktree, base_sha, head_sha)
    base_ref = _worktree_dashboard_base_ref(worktree, repo_name)
    if base_ref is None:
        raise WorkspaceError(
            f"could not resolve base ref for worktree: {worktree}",
        )
    name_status = _worktree_integrated_name_status(worktree, base_ref)
    numstats = _worktree_integrated_numstats(worktree, base_ref)
    files = [
        GitFileChange(
            status=f.status,
            path=f.path,
            additions=numstats.get(f.path, (0, 0))[0],
            deletions=numstats.get(f.path, (0, 0))[1],
        )
        for f in name_status
    ]
    return WorktreeDirtyDetail(
        files=files,
        patch=_worktree_integrated_patch(worktree, base_ref),
    )


def _worktree_has_object(worktree: Path, sha: str) -> bool:
    """Return True iff ``sha`` resolves to a commit object in the repo."""
    if not sha:
        return False
    rc, _, _ = _git_output(
        ["cat-file", "-e", f"{sha}^{{commit}}"],
        worktree,
        timeout=10,
    )
    return rc == 0


def _diff_for_explicit_shas(
    worktree: Path,
    base_sha: str,
    head_sha: str,
) -> WorktreeDirtyDetail:
    """Compute unified diff + file metadata for ``base_sha..head_sha``."""
    rc, patch, _ = _git_output(
        ["diff", "--patch", "--find-renames", f"{base_sha}..{head_sha}"],
        worktree,
        timeout=60,
    )
    if rc != 0:
        return WorktreeDirtyDetail(files=[], patch=None, stale=True, reason="git diff failed")
    rc, name_status_out, _ = _git_output(
        ["diff", "--name-status", "--find-renames", f"{base_sha}..{head_sha}"],
        worktree,
        timeout=30,
    )
    rc2, numstat_out, _ = _git_output(
        ["diff", "--numstat", "--find-renames", f"{base_sha}..{head_sha}"],
        worktree,
        timeout=30,
    )
    if rc != 0 or rc2 != 0:
        return WorktreeDirtyDetail(
            files=[],
            patch=patch.strip() or None,
            stale=True,
            reason="git metadata read failed",
        )
    numstats: dict[str, tuple[int, int]] = {}
    for line in numstat_out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        path = parts[-1].strip()
        if not path:
            continue
        numstats[path] = (_parse_numstat(parts[0]), _parse_numstat(parts[1]))
    files: list[GitFileChange] = []
    for line in name_status_out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0].strip()
        path = parts[-1].strip()
        if not path:
            continue
        adds, dels = numstats.get(path, (0, 0))
        files.append(
            GitFileChange(
                status=status[:1] or "M",
                path=path,
                additions=adds,
                deletions=dels,
            )
        )
    return WorktreeDirtyDetail(files=files, patch=patch.strip() or None)

def merge_session_worktree_commit(
    session_name: str,
    repo_name: str,
    sha: str,
    *,
    worktrees_dir: Path = WORKTREES_DIR,
) -> dict[str, str]:
    """Fast-forward the local checkout to a selected session commit."""
    worktree, clone, branch = _session_worktree_context(
        session_name,
        repo_name,
        worktrees_dir=worktrees_dir,
    )

    if repo_name != "autonomy":
        raise WorkspaceError(
            f"merge target unsupported for repo {repo_name!r}; "
            "only 'autonomy' can be merged from the dashboard today"
        )
    _refuse_merge_the_next_update_removes()

    base_ref = _worktree_dashboard_base_ref(worktree, repo_name)
    resolved = _resolve_worktree_commit(worktree, sha)
    pending = _dashboard_pending_commit_shas(worktree, repo_name, base_ref=base_ref)
    if resolved not in pending:
        raise WorkspaceError(f"commit is not in worktree ahead range: {sha}")
    if not pending or pending[0] != resolved:
        raise WorkspaceError(
            f"selected commit {resolved[:7]} is not the next pending commit for this worktree"
        )

    target_branch, _target_head = _autonomy_target_branch_and_head()
    if target_branch is None:
        raise WorkspaceError("could not determine autonomy integration branch")
    if _worktree_clone_stale(repo_name, clone):
        raise WorkspaceError("managed clone base is stale; sync worktree to latest before merge")

    target_repo = REPO_ROOT
    with _to_fetch_from(clone) as place:
        _run_git(["fetch", place, branch], cwd=target_repo)

    rc, current_head, _ = _git_output(
        ["rev-parse", "--verify", f"refs/heads/{target_branch}"],
        target_repo,
        timeout=15,
    )
    if rc != 0:
        raise WorkspaceError(f"target branch not found: {target_branch}")
    current_head = current_head.strip()

    rc, _, _ = _git_output(["merge-base", "--is-ancestor", current_head, resolved], target_repo, timeout=15)
    if rc != 0:
        info = _rebase_required_info(session_name, target_repo, target_branch, resolved)
        raise RebaseRequiredError(
            target_branch=target_branch,
            commits_behind=int(info["commits_behind"]),
            fork_sha=str(info["fork_sha"]),
            session_live=bool(info["session_live"]),
        )

    rc, head_branch, _ = _git_output(["symbolic-ref", "--quiet", "--short", "HEAD"], target_repo, timeout=15)
    # Same rationale as cherry_pick_session_worktree: auto-stash host
    # edits so ff-merge doesn't fail on a dirty working tree, then pop
    # back. ``update-ref`` is dirty-tree-safe so we only stash when
    # we're actually going to call ``git merge``.
    on_target_branch = rc == 0 and head_branch.strip() == target_branch
    stashed = False
    if on_target_branch and _worktree_has_uncommitted_changes(target_repo):
        rc_stash, _, stash_err = _git_output(
            ["stash", "push", "-m",
             f"dispatcher-auto-stash-merge-{session_name}"],
            target_repo, timeout=15,
        )
        if rc_stash != 0:
            raise WorkspaceError(
                f"host working tree has uncommitted tracked changes and "
                f"git stash failed: {stash_err.strip()}"
            )
        stashed = True

    merge_landed = False
    try:
        if on_target_branch:
            _run_git(["merge", "--ff-only", resolved], cwd=target_repo)
        else:
            _run_git(
                ["update-ref", f"refs/heads/{target_branch}", resolved, current_head],
                cwd=target_repo,
            )
        merge_landed = True

        commit = _run_git(
            ["rev-parse", "--verify", f"refs/heads/{target_branch}"],
            cwd=target_repo,
        ).strip()
        _sync_managed_clone_branch_ref(clone, target_repo, target_branch)
        message = _run_git(
            ["log", "-1", "--pretty=%s", commit], cwd=target_repo,
        ).strip()
        return {
            "commit": commit,
            "message": message,
            "target_repo": str(target_repo),
            "target_branch": target_branch,
        }
    finally:
        if stashed:
            rc_pop, _, pop_err = _git_output(
                ["stash", "pop"], target_repo, timeout=15,
            )
            if rc_pop != 0 and merge_landed:
                _git_output(
                    ["reset", "--hard", "HEAD~1"], target_repo, timeout=15,
                )
                _git_output(["stash", "pop"], target_repo, timeout=15)
                raise WorkspaceError(
                    f"STASH_POP_CONFLICT: ff-merge to {resolved[:8]} "
                    f"succeeded but host edits conflict with the merged "
                    f"code. Reverted merge to restore host state. "
                    f"({pop_err.strip()})"
                )
