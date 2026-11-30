"""The microVM launch bundle (design graph://11b8d0f1-4b0 §2 rows 2 and 21,
§10.3; bead auto-tyscf): a tar of exactly the files a container launch
mounts, at their in-guest absolute paths, plus ``/.autonomy/launch.json``
naming the harness and setup commands.

It is built from :func:`agents.session_launcher.prepare_launch`, the same
preparation a container launch runs, so the two cannot drift. The guest
agent's ``bundle.apply`` checks its SHA-256 and untars it at ``/``; the guest
reads ``launch.json`` for ``harness.start`` and ``setup.run``.

Left out of the tar, because a VM gets them another way or not at all:

* ``/workspace/output`` itself (the session disk) and the transcript
  directory (the guest's own, streamed back to the dashboard);
* the beads tracker mount and its ``/dev/null`` masks;
* the platform snapshot at ``/workspace/repo`` (the repository arrives as a
  git bundle, work breakdown E1) and the ``data/uploads`` view under it;
* every secret: no session token is minted for a VM (§3.3), sign-ins and
  vault links arrive sealed through ``POST /api/session/{s}/secrets``, and a
  secret env value (from the vault, the dashboard's own environment, or a
  file on it) travels sealed as ``env.<NAME>`` instead (register P4);
* a capability package's untracked files: its directory contributes only
  what git tracks in the platform checkout, so a ``host_install`` output
  (Mermaid's 199 MB ``node_modules``) is not shipped per launch.

The tar is written into a file object as it is built, never assembled in
memory; the SHA-256 is computed on the way.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

LAUNCH_JSON = "/.autonomy/launch.json"
#: The relayed dashboard endpoint inside the VM (§3.3, Contract R).
VM_GRAPH_API = "http://127.0.0.1:8080"
#: The in-guest destinations never bundled (and everything under them).
EXCLUDED_DESTS = ("/workspace/output", "/data/.beads", "/workspace/repo")


class BundleError(ValueError):
    """A mount the bundle cannot carry: its source is neither a file nor a
    directory (a socket, a device, or missing)."""

    code = "bundle-source-unusable"


def _excluded(dest: str, source: str, transcript_source: str) -> bool:
    if source == "/dev/null" or source == transcript_source:
        return True
    return any(dest == root or dest.startswith(root + "/") for root in EXCLUDED_DESTS)


def _tracked_files(directory: Path) -> list[Path]:
    """The files git tracks under *directory* in its checkout. A directory
    git cannot list is a refusal: carrying all of it, or none, would not be
    what the session uses."""
    try:
        listed = subprocess.run(["git", "-C", str(directory), "ls-files", "-z"],
                                capture_output=True, check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise BundleError(f"the capability package at {directory} is not listed by git "
                          f"({type(exc).__name__})") from exc
    paths = (directory / name for name in listed.decode().split("\0") if name)
    # A tracked file deleted from the checkout is not in a container's mount either.
    return sorted(p for p in paths if p.is_file())


def bundle_files(prep) -> dict[str, Path]:
    """In-guest absolute path -> local file, for every file the launch
    mounts that the bundle carries (a mounted directory contributes each
    file under it; a capability package directory only its git-tracked
    files)."""
    out: dict[str, Path] = {}
    transcript = str(prep.sessions_dir)
    packages = {str(Path(p)) for p in getattr(prep, "capability_sources", ())}
    for spec in prep.plan.specs():
        dest = spec.dest.rstrip("/") or "/"
        if _excluded(dest, str(spec.source), transcript):
            continue
        source = Path(spec.source)
        if source.is_file():
            out[dest] = source
        elif source.is_dir():
            files = (_tracked_files(source) if str(source) in packages
                     else sorted(p for p in source.rglob("*") if p.is_file()))
            for path in files:
                out[str(PurePosixPath(dest) / path.relative_to(source).as_posix())] = path
        else:
            # "Exactly the mounted files": a mount it cannot carry is a
            # refusal, never a silently missing file in the VM.
            raise BundleError(f"the mount at {dest} has a source that is neither a file "
                              f"nor a directory: {source}")
    return out


def launch_env(prep, *, session_type: str, name: str, graph_tags=None) -> dict[str, str]:
    """The env the harness and the setup script run with in the VM: the
    container's, less what only a container has (the session token, the
    tracker's SQL credentials, a Claude token credential) and less every
    value that came from the vault, with ``GRAPH_API`` the relay endpoint."""
    from agents.session_launcher import GROK_HOME
    from tools.dashboard.dao.dashboard_db import BACKEND_MICROVM

    env = {
        "BD_ACTOR": f"{session_type}:{name}",
        "AUTONOMY_SESSION": name,
        # The session's backend, as its record holds it: the graph CLI sends
        # no session token from a VM session (auto-2uxol.4, contract R).
        "AUTONOMY_SESSION_BACKEND": BACKEND_MICROVM,
        "BD_READONLY": "0",
        "GRAPH_API": VM_GRAPH_API,
        "CODEX_HOME": "/home/agent/.codex",
        "GROK_HOME": GROK_HOME,
    }
    if graph_tags:
        env["GRAPH_TAGS"] = (",".join(str(t) for t in graph_tags)
                             if isinstance(graph_tags, (list, tuple)) else str(graph_tags))
    for key, value, secret in prep.env:
        if not secret:
            env[key] = value
    return env


def startup_sync_prefix(repos) -> list[str]:
    """argv before the harness: ``graph worktree sync`` in each writable
    repository cloned from the host's copy of its mirror (``mirror``), as
    the session, before the harness starts (auto-ojwpp; the operator,
    2026-11-27: "doing the equivalent of a work tree sync at startup").
    The sync's own refusal (a repository it does not sync) leaves the
    harness to start as it would. Its output, with the time and exit status
    of each sync, is kept in the session's output folder
    (``STARTUP_SYNC_LOG``): it runs in the harness's terminal before the
    harness draws, where nothing else would keep it. Empty when no
    repository is cloned so."""
    import shlex

    mounts = [r["mount"] for r in repos or []
              if isinstance(r, dict) and r.get("mirror") and r.get("session_branch")]
    if not mounts:
        return []
    log = shlex.quote(STARTUP_SYNC_LOG)
    sync = "; ".join(
        f"(cd {shlex.quote(m)} && echo \"== $(date -u +%FT%TZ) graph worktree sync {m}\" "
        f"&& graph worktree sync; echo \"exit=$?\") >>{log} 2>&1" for m in mounts)
    return ["sh", "-c", f'{sync}; exec "$@"', "worktree-sync"]


#: Where the startup sync's output is kept: the session's output folder, which
#: the operator and other sessions read (GET /api/session/<name>/output/...).
STARTUP_SYNC_LOG = "/workspace/output/.startup-sync.log"


def launch_json(prep, *, session_type: str, name: str, graph_tags=None,
                repos=None) -> dict:
    """``/.autonomy/launch.json``: ``{v, harness: {name, argv, env}, setup:
    {argv, env}, working_dir}``. The harness argv is the one the container's
    entrypoint execs, behind the same sign-in wait (the sign-ins arrive in
    ``/run/secrets`` through the secrets route); setup is ``/startup.sh``
    when the workspace has one. The harness waits for every sign-in and
    credential env file (``env.<NAME>``) the dashboard delivers sealed."""
    from agents.session_launcher import ENV_FILE_PREFIX, signin_argv_prefix

    env = launch_env(prep, session_type=session_type, name=name, graph_tags=graph_tags)
    # The sign-ins, and every credential env binding by name: each arrives
    # sealed as /run/secrets/env.<NAME>, which the prefix exports, the form
    # a carried launch's credentials take in a container.
    awaited = [*prep.signins, *(prep.from_dashboard or {}).get("signins", ()),
               *(f"{ENV_FILE_PREFIX}{k}" for k in prep.credential_env)]
    argv = [*signin_argv_prefix(awaited, prep.vault_dests), *prep.command]
    argv = [*startup_sync_prefix(repos), *argv]
    setup = ({"argv": ["/startup.sh"], "env": env} if prep.startup_script is not None
             else {"argv": [], "env": env})
    # The harness's name: the guest follows that harness's transcript
    # directory (auto-2uxol.5).
    doc = {"v": 1, "harness": {"name": prep.harness, "argv": argv, "env": env},
           "setup": setup, "working_dir": prep.working_dir}
    if repos is not None:
        # The repositories the bundle carries (E1), as the hook described
        # them: the guest clones each at its mount.
        doc["repos"] = repos
    return doc


def _add(tar: tarfile.TarFile, path: str, data: bytes, mode: int) -> None:
    info = tarfile.TarInfo(path.lstrip("/"))
    info.size, info.mode, info.mtime = len(data), mode, 0
    info.uid = info.gid = 0
    tar.addfile(info, io.BytesIO(data))


def _add_file(tar: tarfile.TarFile, path: str, source: Path) -> None:
    """*source* at *path*, copied into the tar in pieces, never read whole."""
    stat = source.stat()
    info = tarfile.TarInfo(path.lstrip("/"))
    info.size, info.mode, info.mtime = stat.st_size, stat.st_mode & 0o777, 0
    info.uid = info.gid = 0
    with source.open("rb") as handle:
        tar.addfile(info, handle)


class _Hashing:
    """A write-only file that hashes what it passes to *out*."""

    def __init__(self, out):
        self.out, self.sha = out, hashlib.sha256()

    def write(self, data) -> int:
        self.sha.update(data)
        return self.out.write(data)


def build(prep, out, *, session_type: str, name: str, graph_tags=None,
          add_repository=None, archive: bool = False) -> str:
    """Write the launch bundle for *prep* into the binary file *out* as it is
    built, and return its SHA-256 (hex).

    *add_repository*: ``add_repository(tar) -> {"repos": [...]}``, called
    while the tar is open, to add the repositories' git bundles (E1's hook);
    its ``repos`` list goes into launch.json as it is. *archive*: a boot only
    so a reclaim can export the session's commits and output (auto-gpenb):
    the host starts no setup and no harness."""
    sink = _Hashing(out)
    with tarfile.open(fileobj=sink, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for dest, source in sorted(bundle_files(prep).items()):
            _add_file(tar, dest, source)
        repos = None
        if add_repository is not None:
            repos = (add_repository(tar) or {}).get("repos")
        doc = launch_json(prep, session_type=session_type, name=name, graph_tags=graph_tags,
                          repos=repos)
        if archive:
            doc["archive"] = True
        _add(tar, LAUNCH_JSON, (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode(), 0o644)
    return sink.sha.hexdigest()
