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
  workspace env value that came from the vault is not written.
"""

from __future__ import annotations

import hashlib
import io
import json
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


def bundle_files(prep) -> dict[str, Path]:
    """In-guest absolute path -> local file, for every file the launch
    mounts that the bundle carries (a mounted directory contributes each
    file under it)."""
    out: dict[str, Path] = {}
    transcript = str(prep.sessions_dir)
    for spec in prep.plan.specs():
        dest = spec.dest.rstrip("/") or "/"
        if _excluded(dest, str(spec.source), transcript):
            continue
        source = Path(spec.source)
        if source.is_file():
            out[dest] = source
        elif source.is_dir():
            for path in sorted(p for p in source.rglob("*") if p.is_file()):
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


def build(prep, *, session_type: str, name: str, graph_tags=None,
          add_repository=None) -> tuple[bytes, str]:
    """The launch bundle for *prep* and its SHA-256 (hex).

    *add_repository*: ``add_repository(tar) -> {"repos": [...]}``, called
    while the tar is open, to add the repositories' git bundles (E1's hook);
    its ``repos`` list goes into launch.json as it is."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for dest, source in sorted(bundle_files(prep).items()):
            _add(tar, dest, source.read_bytes(), source.stat().st_mode & 0o777)
        repos = None
        if add_repository is not None:
            repos = (add_repository(tar) or {}).get("repos")
        doc = launch_json(prep, session_type=session_type, name=name, graph_tags=graph_tags,
                          repos=repos)
        _add(tar, LAUNCH_JSON, (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode(), 0o644)
    data = buffer.getvalue()
    return data, hashlib.sha256(data).hexdigest()
