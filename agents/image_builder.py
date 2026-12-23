"""Build ``<org>/<workspace-id>`` session images from Settings.

The build input is the ``dockerfile`` field of
``autonomy.workspace.provision#1`` (resolved with the same per-field
personal shadow the launcher uses, so a personal Dockerfile builds a
personal variant on this operator's machines — coherent because docker
image stores are per-machine). The image name is derived from the org
and the row's key, never stored anywhere.

Everything else the build needs is derived too: rebuilds trigger on a
content-hash mismatch against the machine-homed
``autonomy.workspace.image-build#1`` status row, and the build context
is the Dockerfile ALONE — no repo tree, no sibling files. Startup
scripts are runtime-mounted now, which removes the old reason
per-project builds shipped the whole ``agents/projects/`` tree into the
context, and a minimal context is what keeps an org-writable Dockerfile
from reaching anything at build time.

A disk Dockerfile at ``agents/projects/<workspace>/Dockerfile`` and a
provision row for the same workspace is a hard error, never a silent
precedence: the migration is move-then-delete.

The base images (auto-eamj8, graph://11b8d0f1-4b0 §6.7): the four
``agents/build.sh --core-only`` builds are rebuilt, by build.sh itself, when
the files it builds them from (:data:`BASE_INPUTS`) at the commit this
machine runs hash differently from the machine-homed
``autonomy.session.base-image-build#1`` row, or one is absent. A failed base
build is not retried until its inputs change, except while a base image is
absent, when no session can start (auto-4g2yv): then after 1, 5 and 15
minutes and every hour, and when the dashboard or somebody's session starts.
Each workspace build records
the image id its Dockerfile's FROM image resolved to (:func:`from_image_id`,
auto-mun9m), and a workspace image whose FROM image has another id now is
stale, so a rebuilt base rebuilds every workspace image built on it.

:func:`refresh` is the one entry point: the base, then every workspace, one
refresh at a time on this machine. The dashboard's worker runs it, and the
software update runs it after every update (graph://2018893a-478 §3.3).

Runs host-side only (the dashboard worker, the update helper, or
``agents/build.sh --from-settings`` → ``python -m agents.image_builder``).
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.graph import cross_org, ops

from agents.workspace_settings import PROVISION_SET_ID, resolve_provision

IMAGE_BUILD_SET_ID = "autonomy.workspace.image-build"
IMAGE_BUILD_REVISION = 1
BUILD_TIMEOUT_S = 1800

BASE_BUILD_SET_ID = "autonomy.session.base-image-build"
BASE_BUILD_REVISION = 1
BASE_BUILD_KEY = "default"
#: What ``agents/build.sh --core-only`` builds.
BASE_IMAGES = ("autonomy-session", "autonomy-session-platform",
               "autonomy-host-terminal", "autonomy-session-dind")
#: What it builds them from: the files it copies into its context and the
#: Dockerfiles it builds (a test holds this to build.sh).
BASE_INPUTS = (
    "agents/Dockerfile", "agents/Dockerfile.platform",
    "agents/Dockerfile.host-terminal", "agents/Dockerfile.dind",
    "agents/session-entrypoint.sh", "agents/commit_sign_shim.sh",
    "agents/grok_auth_shim.sh", "agents/agent_browser_shim.sh",
)
BASE_BUILD_COMMAND = ["bash", "agents/build.sh", "--core-only"]
#: While a base image is absent, how long after each failed build the next one
#: begins; the last value goes on.
BASE_RETRY_AFTER_S = (60, 300, 900, 3600)
THERE, ABSENT, UNKNOWN = "there", "absent", "unknown"
#: How long somebody who starts a session waits for Docker's answer.
SESSION_LOOK_S = 5


def derive_image_name(org: str, workspace_id: str) -> str:
    """``<org>/<workspace-id>`` — the whole naming scheme, from key alone."""
    return f"{org}/{workspace_id}"


@dataclass
class BuildResult:
    org: str
    workspace_id: str
    image: str
    action: str          # built | failed | skipped | collision
    detail: str = ""
    tried: bool = False  # a base build ran, whatever came of it


def _status_row(org: str, workspace_id: str) -> dict:
    row = ops.read_set_key(
        IMAGE_BUILD_SET_ID, f"{org}:{workspace_id}",
        org="machine", peers=[],
    )
    return (row or {}).get("payload") or {}


def _write_status(org: str, workspace_id: str, payload: dict) -> None:
    ops.upsert_by_key(
        IMAGE_BUILD_SET_ID, IMAGE_BUILD_REVISION,
        f"{org}:{workspace_id}", payload, org="machine",
    )


def _base_row() -> dict:
    row = ops.read_set_key(BASE_BUILD_SET_ID, BASE_BUILD_KEY, org="machine", peers=[])
    return (row or {}).get("payload") or {}


def _write_base(payload: dict) -> None:
    ops.upsert_by_key(BASE_BUILD_SET_ID, BASE_BUILD_REVISION, BASE_BUILD_KEY, payload,
                      org="machine")


def base_inputs_hash(repo_root: Path) -> str:
    """sha256 over :data:`BASE_INPUTS` (each path and its bytes) at *repo_root*."""
    h = hashlib.sha256()
    for rel in BASE_INPUTS:
        h.update(rel.encode() + b"\0" + (repo_root / rel).read_bytes() + b"\0")
    return h.hexdigest()


def base_identity(*, runner=subprocess.run) -> str | None:
    """The base images on this machine as one value: sha256 hex over their
    image ids, or None when one is absent."""
    inspect = _docker(["image", "inspect", "--format", "{{.Id}}", *BASE_IMAGES],
                      runner=runner, timeout=60)
    if inspect.returncode != 0:
        return None
    return hashlib.sha256((inspect.stdout or "").encode()).hexdigest()


def images_here(names, *, runner=subprocess.run, timeout: int = 60) -> str:
    """:data:`THERE` when this machine has all of *names*, :data:`ABSENT` when
    Docker says it lacks one, :data:`UNKNOWN` when Docker does not say (busy,
    restarting, refused)."""
    try:
        inspect = _docker(["image", "inspect", "--format", "{{.Id}}", *names],
                          runner=runner, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    if inspect.returncode == 0:
        return THERE
    return ABSENT if "no such image" in (inspect.stderr or "").lower() else UNKNOWN


def from_image(dockerfile: str) -> str | None:
    """The image a Dockerfile's final stage is built FROM, following stage
    names (``FROM x AS build`` ... ``FROM build``); None when it names none
    that can be inspected: ``scratch``, or a reference built from an ARG."""
    stages: dict[str, str] = {}
    ref = None
    for line in dockerfile.splitlines():
        words = [w for w in line.split() if not w.startswith("--")]
        if len(words) < 2 or words[0].upper() != "FROM":
            continue
        ref = stages.get(words[1].lower(), words[1])
        if len(words) >= 4 and words[2].upper() == "AS":
            stages[words[3].lower()] = ref
    if ref is None or "$" in ref or ref == "scratch":
        return None
    return ref


def from_image_id(dockerfile: str, *, runner=subprocess.run) -> str | None:
    """The id of :func:`from_image` on this machine, or None."""
    ref = from_image(dockerfile)
    if ref is None:
        return None
    inspect = _docker(["image", "inspect", "--format", "{{.Id}}", ref],
                      runner=runner, timeout=60)
    if inspect.returncode != 0:
        return None
    return (inspect.stdout or "").strip() or None


def base_staleness(repo_root: Path, *, runner=subprocess.run) -> str | None:
    """Why the base images must be rebuilt here, or None."""
    last = _base_row()
    if last.get("content_hash") != base_inputs_hash(repo_root) or not last.get("digest"):
        return "base Dockerfiles changed since the last successful base build here"
    if images_here(BASE_IMAGES, runner=runner) == ABSENT:
        return "a base image is absent on this machine"
    return None


def next_base_try(last: dict) -> datetime | None:
    """When the failed base build *last* is tried again by itself, or None."""
    try:
        return datetime.fromisoformat(last["next_try_at"])
    except (KeyError, TypeError, ValueError):
        return None


def build_base(repo_root: Path, *, runner=subprocess.run, again: bool = False) -> BuildResult:
    """Rebuild the base images with build.sh when :func:`base_staleness`
    says so, and record the result. A failed build of the same inputs is not
    retried until they change, except while a base image is absent: then when
    its next try is due, or at once with *again*, which begins a new series."""
    image = ",".join(BASE_IMAGES)
    last = _base_row()
    content_hash = base_inputs_hash(repo_root)
    failed_before = bool(last.get("error")) and last.get("content_hash") == content_hash
    if failed_before:
        due = next_base_try(last)
        when = None
        if again or (due is not None and datetime.now(timezone.utc) >= due):
            here = images_here(BASE_IMAGES, runner=runner)
            if here == UNKNOWN:
                when = "Docker did not say whether the images are there"
            elif here == THERE:
                # Somebody built them otherwise: no try is due any more.
                when = "not retried until its inputs change"
                if {"tries", "next_try_at"} & set(last):
                    _write_base({k: v for k, v in last.items() if k not in ("tries", "next_try_at")})
        elif due is not None:
            when = f"tried again at {last['next_try_at']}"
        else:
            when = "not retried until its inputs change"
        if when is not None:
            return BuildResult("", "base", image, "failed", f"{when}: {last['error']}")
    reason = base_staleness(repo_root, runner=runner)
    if reason is None:
        return BuildResult("", "base", image, "skipped", "unchanged")
    proc = runner(BASE_BUILD_COMMAND, cwd=str(repo_root), capture_output=True, text=True)
    identity = base_identity(runner=runner) if proc.returncode == 0 else None
    if identity is None:
        # A failed step's output is on stdout, the reason on stderr's last
        # lines: the end of both says which step and why.
        detail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-2000:]
        row = {"content_hash": content_hash, "built_at": _now(),
               "error": detail or "agents/build.sh --core-only failed"}
        # Docker not answering may be why it failed; whether they are absent is
        # asked again before the next try.
        if images_here(BASE_IMAGES, runner=runner) != THERE:
            tries = int(last.get("tries") or 0) + 1 if failed_before and not again else 1
            wait = BASE_RETRY_AFTER_S[min(tries, len(BASE_RETRY_AFTER_S)) - 1]
            row["tries"] = tries
            row["next_try_at"] = (datetime.now(timezone.utc)
                                  + timedelta(seconds=wait)).isoformat(timespec="seconds")
        _write_base(row)
        return BuildResult("", "base", image, "failed", detail, tried=True)
    _write_base({"content_hash": content_hash, "built_at": _now(), "digest": identity})
    return BuildResult("", "base", image, "built", f"{reason}: {identity}", tried=True)


#: Open files for a workspace build's steps. Docker's default limit failed a
#: recipe whose ``lake exe cache get`` unpacks ~8,700 files at once
#: (SJC-2, 2026-11-30: "No file descriptors available (os error 24)").
BUILD_NOFILE = "nofile=1048576:1048576"


def _docker(args: list[str], *, runner, timeout: int = BUILD_TIMEOUT_S):
    return runner(
        ["docker", *args],
        capture_output=True, text=True, timeout=timeout,
    )


# The background sweep worker and the launch-time building_image stage
# share one process; a per-image lock coalesces their build attempts —
# the second caller waits, re-reads the freshly-written status row, and
# its hash gate turns the duplicate build into a skip.
_image_locks: dict[str, threading.Lock] = {}
_image_locks_guard = threading.Lock()


def _lock_for(image: str) -> threading.Lock:
    with _image_locks_guard:
        return _image_locks.setdefault(image, threading.Lock())


def image_staleness(
    org: str,
    workspace_id: str,
    *,
    runner=subprocess.run,
) -> str | None:
    """Why this workspace's built image can't launch as-is, or None.

    None means either "current" or "this workspace doesn't build an
    image at all" — in both cases launch proceeds without the
    building_image stage. The check is cheap (two settings reads and a
    docker inspect), so the launch path can afford it every time.
    """
    dockerfile = resolve_provision(workspace_id, org=org).get("dockerfile")
    if not dockerfile:
        return None
    last = _status_row(org, workspace_id)
    content_hash = hashlib.sha256(dockerfile.encode()).hexdigest()
    if last.get("content_hash") != content_hash or not last.get("digest"):
        return "dockerfile changed since the last successful build here"
    if last.get("base") != from_image_id(dockerfile, runner=runner):
        return "base image changed since the last successful build here"
    image = derive_image_name(org, workspace_id)
    inspect = _docker(
        ["image", "inspect", "--format", "{{.Id}}", image],
        runner=runner, timeout=60,
    )
    if inspect.returncode != 0:
        return "image absent on this machine"
    return None


def build_workspace(
    org: str,
    workspace_id: str,
    *,
    repo_root: Path,
    force: bool = False,
    runner=subprocess.run,
) -> BuildResult | None:
    """Build one workspace's image if its resolved dockerfile changed.

    Returns None when the workspace has no dockerfile content at all.
    """
    dockerfile = resolve_provision(workspace_id, org=org).get("dockerfile")
    if not dockerfile:
        return None
    image = derive_image_name(org, workspace_id)
    with _lock_for(image):
        return _build_locked(
            org, workspace_id, image, dockerfile,
            repo_root=repo_root, force=force, runner=runner,
        )


def _build_locked(
    org: str,
    workspace_id: str,
    image: str,
    dockerfile: str,
    *,
    repo_root: Path,
    force: bool,
    runner,
) -> BuildResult:
    disk = repo_root / "agents" / "projects" / workspace_id / "Dockerfile"
    if disk.exists():
        detail = (
            f"{disk} still exists beside the provision row; migration is "
            f"move-then-delete, and two sources for one image never race"
        )
        _write_status(org, workspace_id, {
            "content_hash": hashlib.sha256(dockerfile.encode()).hexdigest(),
            "built_at": _now(),
            "error": detail,
        })
        return BuildResult(org, workspace_id, image, "collision", detail)

    content_hash = hashlib.sha256(dockerfile.encode()).hexdigest()
    last = _status_row(org, workspace_id)
    base_before = from_image_id(dockerfile, runner=runner)
    if not force and last.get("content_hash") == content_hash \
            and last.get("base") == base_before:
        if last.get("digest"):
            return BuildResult(org, workspace_id, image, "skipped", "unchanged")
        if last.get("error") and last.get("build_flags") == BUILD_NOFILE:
            # A failed build of the same recipe on the same base is not
            # retried: every attempt rebuilt the whole recipe and failed
            # the same way (SJC-2, 2026-11-29: 14 attempts of a 13 GB
            # recipe). It is retried when the recipe, its base or the build
            # flags change, or when forced.
            return BuildResult(org, workspace_id, image, "skipped",
                               "failed before with these inputs")

    with tempfile.TemporaryDirectory(prefix="wsimg-") as ctx:
        (Path(ctx) / "Dockerfile").write_text(dockerfile)
        # --force-rm: a failed step's container is removed too. The legacy
        # builder keeps it otherwise, and each kept a recipe's whole layer
        # (12.5 GB each on SJC-2, which filled its disk).
        proc = _docker(
            ["build", "--force-rm", "--ulimit", BUILD_NOFILE,
             "-t", image, "-f", str(Path(ctx) / "Dockerfile"), ctx],
            runner=runner,
        )
    if proc.returncode != 0:
        # The step's own output is on stdout (the legacy builder prints each
        # step there); stderr holds only the final "returned a non-zero
        # code" line. Keep the end of both, so the record says why.
        detail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-4000:]
        _write_status(org, workspace_id, {
            "content_hash": content_hash,
            "base": base_before,
            # How it was built: a change to the build itself retries it.
            "build_flags": BUILD_NOFILE,
            "built_at": _now(),
            "error": detail or "docker build failed",
        })
        return BuildResult(org, workspace_id, image, "failed", detail)

    inspect = _docker(
        ["image", "inspect", "--format", "{{.Id}}", image],
        runner=runner, timeout=60,
    )
    digest = (inspect.stdout or "").strip() or "unknown"
    base = from_image_id(dockerfile, runner=runner)
    if base is None:
        detail = (f"the id of the image it is built FROM "
                  f"({from_image(dockerfile) or 'none named'}) could not be read, "
                  f"so a change of its base could not be seen")
        _write_status(org, workspace_id, {
            "content_hash": content_hash,
            "built_at": _now(),
            "error": detail,
        })
        return BuildResult(org, workspace_id, image, "failed", detail)
    _write_status(org, workspace_id, {
        "content_hash": content_hash,
        "built_at": _now(),
        "digest": digest,
        "base": base,
    })
    return BuildResult(
        org, workspace_id, image, "built",
        digest + _image_drift(org, workspace_id, image),
    )


def _image_drift(org: str, workspace_id: str, image: str) -> str:
    """A workspace whose provision row builds an image should launch it.

    Cross-SET agreement can't live in schema validate (it sees one
    payload), so the builder reports it where the mismatch bites.
    """
    from tools.graph.schemas.workspace import WORKSPACE_SET_ID
    row = ops.read_set_key(WORKSPACE_SET_ID, workspace_id, org=org, peers=[])
    declared = ((row or {}).get("payload") or {}).get("image")
    if declared and declared != image:
        return (f"  DRIFT: workspace launches image {declared!r}, "
                f"not the {image!r} just built")
    return ""


def sweep(
    *,
    repo_root: Path,
    orgs: list[str] | None = None,
    force: bool = False,
    runner=subprocess.run,
) -> list[BuildResult]:
    """Build every changed workspace image across the given orgs.

    ``orgs=None`` sweeps every organization on this machine. The personal
    store is not swept as an org: personal rows act only as per-field
    shadows inside each org resolution, exactly as at launch.
    """
    results: list[BuildResult] = []
    for org in (orgs if orgs is not None else cross_org.list_org_slugs()):
        members = ops.read_set(PROVISION_SET_ID, org=org, peers=[]).members
        for member in members:
            result = build_workspace(
                org, member.key,
                repo_root=repo_root, force=force, runner=runner,
            )
            if result is not None:
                results.append(result)
    return results


REFRESH_PHASES = ("rebuild_base_images", "rebuild_workspace_images")


def _refresh_lock_path() -> Path:
    from tools.data_paths import DATA_ROOT

    return Path(DATA_ROOT) / "image-build" / "refresh.lock"


def refresh(
    *,
    repo_root: Path,
    runner=subprocess.run,
    on_phase=lambda name: None,
    lock_path: Path | None = None,
    again: bool = False,
) -> list[BuildResult]:
    """The base images, then every workspace image, each rebuilt only when
    stale: the base result first, then the sweep's. One refresh at a time on
    this machine (an flock: the dashboard's worker and the update helper are
    two processes). *on_phase* is told each of :data:`REFRESH_PHASES`.
    *again*: see :func:`build_base`. While a base image is absent the
    workspaces wait: their builds would only fail on it."""
    path = lock_path or _refresh_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        os.utime(path)  # since when, for base_state
        on_phase(REFRESH_PHASES[0])
        base = build_base(repo_root, runner=runner, again=again)
        if base.action == "failed" and images_here(BASE_IMAGES, runner=runner) == ABSENT:
            return [base]
        on_phase(REFRESH_PHASES[1])
        return [base, *sweep(repo_root=repo_root, runner=runner)]


def _refresh_running(path: Path) -> datetime | None:
    """Since when a refresh runs on this machine, whoever began it, or None."""
    try:
        with open(path) as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return datetime.fromtimestamp(os.fstat(lock.fileno()).st_mtime, timezone.utc)
    except FileNotFoundError:
        pass
    return None


NOT_DOWNLOADED = "Something they need could not be downloaded."
_NO_DOWNLOAD = re.compile(
    r"could not resolve|temporary failure|timed? ?out|timeout|connection (refused|reset)|"
    r"network is unreachable|no route to host|TLS handshake|failed to fetch|toomanyrequests|"
    r"rate limit|no such host|failed commit on ref|unable to connect|EOF$", re.I | re.M)


def base_state(repo_root: Path, *, runner=subprocess.run, lock_path: Path | None = None) -> dict:
    """Whether sessions can start here, for the page: ``ready``, ``building``
    or ``failed``, and what there is to say about it."""
    state = {"state": "ready", "started_at": None, "step": None, "reason": None,
             "error_end": None, "next_try_at": None, "tries": 0}
    last = _base_row()
    here = images_here(BASE_IMAGES, runner=runner, timeout=SESSION_LOOK_S)
    if here == THERE or (here == UNKNOWN and last.get("digest")):
        return state
    since = _refresh_running(lock_path or _refresh_lock_path())
    if since is not None or not last.get("error") \
            or last.get("content_hash") != base_inputs_hash(repo_root):
        return {**state, "state": "building",
                "started_at": since.isoformat(timespec="seconds") if since else None}
    error = str(last["error"])
    return {**state, "state": "failed", "error_end": error[-600:],
            "reason": NOT_DOWNLOADED if _NO_DOWNLOAD.search(error[-600:])
            else "Building them failed.",
            "next_try_at": last.get("next_try_at"), "tries": int(last.get("tries") or 1)}


def absent_base(image: str, dockerfile: str | None, *, runner=subprocess.run) -> bool:
    """Whether the base image a session on *image* needs, itself or as the one
    *dockerfile* builds on, is absent here. Only when Docker says so: a Docker
    that does not answer refuses nobody."""
    needed = {name.removesuffix(":latest") for name in (image, from_image(dockerfile or "")) if name}
    needed &= set(BASE_IMAGES)
    return bool(needed) and images_here(sorted(needed), runner=runner, timeout=SESSION_LOOK_S) == ABSENT


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build <org>/<workspace-id> images from "
                    "autonomy.workspace.provision rows",
    )
    parser.add_argument("--org", help="sweep one org (default: all)")
    parser.add_argument("--workspace", help="build one workspace (needs --org)")
    parser.add_argument("--force", action="store_true",
                        help="rebuild even when the content hash is unchanged")
    parser.add_argument("--refresh", action="store_true",
                        help="refresh(): the base images, then every workspace image, "
                             "each only when stale; exit 1 when the base failed, 2 when "
                             "only a workspace image did")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    if args.refresh:
        results = refresh(repo_root=repo_root)
        for r in results:
            print(f"{r.action:9s} {r.image}  {r.detail[:100]}")
        if results[0].action == "failed":
            return 1
        return 2 if any(r.action in ("failed", "collision") for r in results[1:]) else 0
    if args.workspace:
        if not args.org:
            parser.error("--workspace requires --org")
        result = build_workspace(
            args.org, args.workspace, repo_root=repo_root, force=args.force,
        )
        results = [result] if result else []
        if not results:
            print(f"{args.org}/{args.workspace}: no dockerfile in its "
                  f"provision row")
    else:
        results = sweep(
            repo_root=repo_root,
            orgs=[args.org] if args.org else None,
            force=args.force,
        )
    for r in results:
        print(f"{r.action:9s} {r.image}  {r.detail[:100]}")
    return 1 if any(r.action in ("failed", "collision") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
