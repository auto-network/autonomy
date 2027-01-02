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
build is tried again: while a base image is absent, when no session can start
(auto-4g2yv), after 1, 5 and 15 minutes and every hour, and when the dashboard
or somebody's session starts; with the older ones there, on which sessions go
on starting, a day after the last failure and when somebody asks (auto-u9a6r).
A fault of Docker's own store (:func:`store_fault`) says nothing about what is
built: after one, a base or a workspace build is tried again after a minute,
five times at growing distances, whatever is there.
Each workspace build records
the image id its Dockerfile's FROM image resolved to (:func:`from_image_id`,
auto-mun9m), and a workspace image whose FROM image has another id now is
stale, so a rebuilt base rebuilds every workspace image built on it.

By itself a workspace image is built only from the person's own recipe, in an
organization they trust fully (:func:`not_by_itself`). Any other is built when
the person starts the workspace; an image that is there stays usable.

:func:`refresh` is the one entry point: the base, then every workspace, one
refresh at a time on this machine. The dashboard's worker runs it, at its start
and then by itself; an update of the software doesn't wait for it.

Builds are gentle (auto-r26li): each has a memory limit, and none begins when
too little disk space would be left. Those nobody waits for, ``background``
ones that renew an image that is there, also run at low priority, with a pause
between two, and not beside a full test pass, for a day at most. ``waiting``
is a renewal that has not happened while the present image is there: sessions
start on that one meanwhile. A workspace build killed at its limit is tried
once more with half of the machine's memory. No build ends for taking long,
only for standing still (:mod:`agents.image_build_run`).

Runs host-side only (the dashboard worker, the update helper, or
``agents/build.sh --from-settings`` → ``python -m agents.image_builder``).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.graph import cross_org, ops

from agents import image_build_run
from agents.workspace_settings import PROVISION_SET_ID, _dockerfile_here, image_here, resolve_provision

IMAGE_BUILD_SET_ID = "autonomy.workspace.image-build"
IMAGE_BUILD_REVISION = 1

BASE_BUILD_SET_ID = "autonomy.session.base-image-build"
BASE_BUILD_REVISION = 1
BASE_BUILD_KEY = "default"
#: What ``agents/build.sh --core-only`` builds.
BASE_IMAGES = ("autonomy-session", "autonomy-session-platform",
               "autonomy-host-terminal", "autonomy-session-dind")
#: Files that determine image freshness. The four runtime-mounted scripts
#: still have baked fallback copies, but changing them does not renew images.
BASE_INPUTS = (
    "agents/Dockerfile", "agents/Dockerfile.platform",
    "agents/Dockerfile.host-terminal", "agents/Dockerfile.dind",
)
# Labels from the last builds with these Dockerfiles before the scripts moved
# to runtime (b92c49aed, dded2c2a9, 92daae467). Keyed by the Dockerfile-only
# input hash so an actual change to a Dockerfile still requires a build.
_LEGACY_IMAGE_INPUTS = {
    "0bc421806b9497234e3d31d24c6da4a3dd5a44c36ebe99fd7ba0713c5617da82": (
        "18f869e3a6b59b74adf6071d4d811f7a7d320ab88b64b2af1da9acf7f2ba142b",
        "50f7f8909f9bca0dbc90f0171e081909d45f3a2d75d6a2366f9a8175d5cb920a",
        "0a92b105d57a98037473645d2e19586dee8536a5a939bd47d299c69d71fd8f11",
    ),
    "8db9ffdcb41f0c9679d642b082a3cc766664b32ff3db83d6a0893562b12602d3": (
        "45c2965c16a81fc0420d9049f4bb3c0365ab658f668665ca32c8d020ae4b9fc7",
        "7dc32532740576192f896a2910598b6874f044dc4178b23ffaa9c0ea4e5fd6e5",
        "f5a73579d7e7c07d45c6cf2a977a760d89104d8471f9003530a54d33bf61c21f",
    ),
    "bd9efac598472e92e3081ffa65a38bba0e2fefb504bbcf09615c391b2249bfd6": (
        "90897cc05889d53f4256c132ccc8140e8c48c3d0fdbda2889f5b035e9a779587",
        "7252aef08dc8b760449dadc52657f1a78783d18b72ac5beb67cefc1f0d51a796",
        "8ad268b5f510f07036738160da64e8a9af035d4b5d55c9e111df39953231ca2d",
    ),
    "dffd0760e31496f7f24fd7912ed62313d9c307f0777f32ed71463a15e82a4424": (
        "d5950ab240605dcedf608e673295654abe3cd7157e2ba4a4b37cddf5099e3894",
        "9ead2c96b3661e493b66cc11f3b9b814d17d465e31179b2238338185a1267458",
        "c03d5b6a89601e4aae8114ef17eecbb8c80300770d194f18199eaacab9bcd7c0",
    ),
}
#: The label build.sh gives each base image: the hash of what it is built from.
BUILT_FROM = "autonomy.built-from"
BASE_BUILD_COMMAND = ["bash", "agents/build.sh", "--core-only"]
#: While a base image is absent, how long after each failed build the next one
#: begins; the last value goes on.
BASE_RETRY_AFTER_S = (60, 300, 900, 3600)
#: The same with the older images there: nobody waits, and a try is heavy.
RENEWAL_RETRY_AFTER_S = 24 * 3600
#: After a fault of Docker's own store, with an older image there or not: the
#: same build goes through right after one (seen three times, 2026-12-23).
STORE_RETRY_AFTER_S = (60, 300, 900, 3600, 3 * 3600)
_STORE_FAULT = re.compile(
    r"\blease\b[^\n]{0,90}(does not exist|not found)|failed to (commit|export (layer|image))|"
    r"content digest sha256:\w+: not found|"
    r"rename /var/lib/(docker|containerd)/[^\n]*no such file or directory", re.I)
THERE, ABSENT, UNKNOWN = "there", "absent", "unknown"
#: How long somebody who starts a session waits for Docker's answer.
SESSION_LOOK_S = 5


def derive_image_name(org: str, workspace_id: str) -> str:
    """``<org>/<workspace-id>`` — the whole naming scheme, from key alone."""
    return f"{org}/{workspace_id}"


def builder_of(image: str, org: str | None) -> str | None:
    """The workspace of *org* that builds *image* here, or None. A workspace
    may start the image that another one builds."""
    if not org or not image.startswith(f"{org}/"):
        return None
    workspace_id = image.removeprefix(f"{org}/")
    return workspace_id if resolve_provision(workspace_id, org=org).get("dockerfile") else None


@dataclass
class BuildResult:
    org: str
    workspace_id: str
    image: str
    action: str          # built | failed | skipped | collision | waiting
    detail: str = ""
    tried: bool = False  # a build ran, whatever came of it
    overdue: bool = False  # it went ahead beside a full test pass
    again_at: str = ""   # when a failed workspace build is tried again by itself


logger = logging.getLogger(__name__)

_GIB = 1024 ** 3
#: The pause between two background builds.
PAUSE_S = 20
#: How long a renewal waits for full test passes to end.
WAIT_AT_MOST = timedelta(days=1)
#: A build's memory limit in GB, where half of the machine's memory is more.
MEMORY_GB = 8
#: Agent Test runs this long, or of this many selectors, are a full pass.
FULL_PASS_S, FULL_PASS_SELECTORS = 600, 100
#: What a build is taken to write when its present image says less.
BUILD_WRITES = 6 * _GIB
NO_SPACE = "There is too little free disk space."


KILLED = "A step was killed; it probably reached the build's memory limit"


def half_memory_gb() -> int:
    """Half of the machine's memory, at least 2 GB."""
    return max(2, os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // _GIB // 2)


def build_limits(*, low: bool, memory_gb: int | None = None, runner=subprocess.run) -> list[str]:
    """The ``docker build`` arguments that keep a build small, in the words the
    builder here knows: *memory_gb*, or half of the machine's memory and
    :data:`MEMORY_GB` at most, and with *low* an eighth of the usual share of
    the processors."""
    memory = f"{memory_gb or min(MEMORY_GB, half_memory_gb())}g"
    limits = {"memory": memory, "memory-swap": memory}
    if low:
        limits["cpu-shares"] = "128"
    known = _docker(["build", "--help"], runner=runner, timeout=60).stdout or ""
    if "--memory " in known:
        return [f"--{name}={value}" for name, value in limits.items()]
    if "--resource " in known:
        return [f"--resource={name}={value}" for name, value in limits.items()]
    logger.warning("this machine's docker build knows no limits; building without")
    return []


def full_test_pass() -> str | None:
    """That a full test pass runs on this machine, in words, or None."""
    from tools.graph.schemas.agent_test_capacity import LEASE_SET_ID

    try:
        runs = [m.payload for m in ops.read_set(LEASE_SET_ID, org="machine", peers=[]).members]
    except Exception:
        logger.warning("the running tests could not be read; building beside them", exc_info=True)
        return None
    for run in runs:
        if float(run.get("expires_at") or 0) <= time.time():
            continue
        takes = float(run.get("estimated_high_seconds") or run.get("estimated_seconds") or 0)
        if takes >= FULL_PASS_S or int(run.get("selector_count") or 0) >= FULL_PASS_SELECTORS:
            return "a full test pass is running on this machine"
    return None


def _wait_for_tests(row: dict, write) -> tuple[str | None, bool]:
    """``(why, overdue)``: why a renewal waits now, and whether it goes ahead
    beside a full pass, having waited :data:`WAIT_AT_MOST`. Since when it waits
    is in its status *row*, which the build's own record replaces; an image
    without a row waits as long as the passes last."""
    why = full_test_pass()
    if why is None:
        return None, False
    if not row.get("waiting_since"):
        if row:
            write({**row, "waiting_since": _now()})
        return why, False
    if datetime.now(timezone.utc) - datetime.fromisoformat(row["waiting_since"]) < WAIT_AT_MOST:
        return why, False
    return None, True


def _waits_no_more(row: dict, write) -> None:
    """The need for a renewal went away without a build."""
    if "waiting_since" in row:
        write({k: v for k, v in row.items() if k != "waiting_since"})


_OVERDUE = "it has waited for a day and goes ahead beside a full test pass"


def _disk(runner) -> tuple[int, int] | None:
    """Total and free bytes of the disk Docker writes to, or None. Inside a
    container that is the one its own root lies on."""
    root = "/"
    if not Path("/.dockerenv").exists():
        info = _docker(["info", "--format", "{{.DockerRootDir}}"], runner=runner, timeout=60)
        root = (info.stdout or "").strip()
    try:
        usage = shutil.disk_usage(root)
    except OSError:
        return None
    return usage.total, usage.free


LARGE_IMAGE_BYTES = 20 * _GIB
LARGE_RENEWAL_INTERVAL = timedelta(days=7)
LARGE_WAIT_AT_MOST = timedelta(days=14)
QUIET_HOUR_S = 3600
LARGE_IMAGE_ACTIVE = "This large image waits for an hour without session activity."
LARGE_IMAGE_RECENT = "This large image waits until a week has passed since its last build."


def _quiet_for_large_renewal(now: datetime) -> bool:
    """Whether any local session ran a turn or had activity in the past hour."""
    from tools.dashboard.dao import dashboard_db

    try:
        busy = dashboard_db.get_conn().execute(
            "SELECT 1 FROM tmux_sessions WHERE last_activity >= ? "
            "OR (state NOT IN ('ENDED','FAILED') AND activity_state IN ('working','thinking')) LIMIT 1",
            (now.timestamp() - QUIET_HOUR_S,),
        ).fetchone()
    except Exception:
        logger.warning("Cannot verify a quiet hour for large image renewal", exc_info=True)
        return False
    return busy is None


def _image_size(image: str, runner) -> int:
    result = _docker(["image", "inspect", "--format", "{{.Size}}", image],
                     runner=runner, timeout=60)
    size = (result.stdout or "").strip()
    return int(size) if result.returncode == 0 and size.isdigit() else 0


def too_little_space(images, *, absent: bool, runner=subprocess.run, size: int = 0) -> str | None:
    """Why building *images* would leave too little free disk space, or None.
    10 GB or a twentieth of the disk stays free; 2 GB when they are *absent*,
    because without them nothing starts."""
    disk = _disk(runner)
    if disk is None:
        return f"{NO_SPACE} Free space could not be measured." if size >= LARGE_IMAGE_BYTES else None
    total, free = disk
    if size:
        writes = max(BUILD_WRITES, size)
    else:
        sizes = _docker(["image", "inspect", "--format", "{{.Size}}", *images],
                        runner=runner, timeout=60).stdout or ""
        writes = max([BUILD_WRITES, *(int(n) for n in sizes.split() if n.isdigit())])
    stays = 2 * _GIB if absent else max(10 * _GIB, total // 20)
    required = max(writes + stays, 3 * size if size >= LARGE_IMAGE_BYTES else 0)
    if free >= required:
        return None
    return (f"{NO_SPACE} {free / _GIB:.0f} GB are free, "
            f"and building needs {required / _GIB:.0f} GB")


def _failure(proc, limit: int) -> str:
    """The end of a failed build's output. A failed step's output is on stdout,
    the reason on stderr's last lines: the end of both says which and why."""
    said = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if re.search(r"(code|status):? 137\b", said[-limit:]):
        said += f"\n{KILLED}."
    return said[-limit:]


def store_fault(error: str) -> bool:
    """Whether a build failed on Docker's own store, not on what it builds."""
    end = error[-2000:]
    return bool(_STORE_FAULT.search(end)) and "no space left" not in end


def _after_a_store_fault(last: dict, error: str) -> tuple[int, int | None]:
    """Which failure in a row *error* is, of the build *last* tells of, and in
    how many seconds it is tried again for being a fault of Docker's store."""
    fault = store_fault(error)
    tries = int(last.get("tries") or 0) + 1 if store_fault(str(last.get("error") or "")) == fault else 1
    return tries, STORE_RETRY_AFTER_S[tries - 1] if fault and tries <= len(STORE_RETRY_AFTER_S) else None


def _in(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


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


def image_inputs(repo_root: Path) -> list[str]:
    """What :data:`BUILT_FROM` says on each of :data:`BASE_IMAGES` when it was
    built from the files at *repo_root*: the files the base image takes, and
    the Dockerfile of a variant."""
    shared = [rel for rel in BASE_INPUTS if not rel.startswith("agents/Dockerfile.")]

    def said(*variant: str) -> str:
        h = hashlib.sha256()
        for rel in (*shared, *variant):
            h.update(rel.encode() + b"\0" + (repo_root / rel).read_bytes() + b"\0")
        return h.hexdigest()
    return [said(), said("agents/Dockerfile.platform"), said("agents/Dockerfile.host-terminal"),
            said("agents/Dockerfile.dind")]


def built_elsewhere(repo_root: Path, *, runner=subprocess.run) -> bool:
    """Whether the base images here say themselves that they are built from the
    files at *repo_root*: a release's, or an earlier installation's."""
    try:
        inspect = _docker(["image", "inspect", "--format",
                           '{{index .Config.Labels "%s"}}' % BUILT_FROM, *BASE_IMAGES],
                          runner=runner, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    actual = (inspect.stdout or "").split()
    expected = image_inputs(repo_root)
    return inspect.returncode == 0 and len(actual) == len(expected) and all(
        got == want or got in _LEGACY_IMAGE_INPUTS.get(want, ())
        for got, want in zip(actual, expected)
    )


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
    if (last.get("content_hash") != base_inputs_hash(repo_root) or not last.get("digest")) \
            and not built_elsewhere(repo_root, runner=runner):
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


def build_base(repo_root: Path, *, runner=subprocess.run, again: bool = False, asked: bool = False,
               limited: bool = False, background: bool = False) -> BuildResult:
    """Rebuild the base images with build.sh when :func:`base_staleness`
    says so, and record the result. A failed build of the same inputs is not
    retried until they change, except while a base image is absent: then when
    its next try is due, or at once with *again*, which begins a new series;
    a renewal, with older images there, only when somebody *asked*: a start of
    the dashboard is no reason to try it before its day is over.
    *limited*: with a memory limit and only with disk space for it, as the
    dashboard builds; a host that builds goldens from another checkout does
    not ask for it. *background*: see the module's text."""
    image = ",".join(BASE_IMAGES)
    last = _base_row()
    content_hash = base_inputs_hash(repo_root)
    if (last.get("content_hash") != content_hash or not last.get("digest")) \
            and built_elsewhere(repo_root, runner=runner):
        identity = base_identity(runner=runner)
        if identity is not None:
            _write_base({"content_hash": content_hash, "built_at": _now(), "digest": identity})
            logger.info("the session images here are built from this version's files; not built again")
            return BuildResult("", "base", image, "skipped", "unchanged")
    failed_before = bool(last.get("error")) and last.get("content_hash") == content_hash
    if failed_before:
        due = next_base_try(last)
        when = None
        renewal = bool(last.get("failed_since"))
        here = images_here(BASE_IMAGES, runner=runner) if renewal else None
        # The older images are gone since: no session can start, so at once.
        at_once = here == ABSENT if renewal else again
        if asked or at_once or (due is not None and datetime.now(timezone.utc) >= due):
            here = here or images_here(BASE_IMAGES, runner=runner)
            if here == UNKNOWN:
                when = "Docker did not say whether the images are there"
            elif here == THERE and not renewal:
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
        _waits_no_more(last, _write_base)
        return BuildResult("", "base", image, "skipped", "unchanged")
    if asked and failed_before and last.get("failed_since"):
        # Due from now on: a wish that has to wait below is kept until its try.
        last = {**last, "next_try_at": _now()}
        _write_base(last)
    absent = images_here(BASE_IMAGES, runner=runner) == ABSENT
    low, overdue = background and not absent, False
    if low:
        held, overdue = _wait_for_tests(last, _write_base)
        if held:
            return BuildResult("", "base", image, "waiting", held)
    command, no_space = list(BASE_BUILD_COMMAND), None
    if limited:
        no_space = too_little_space(BASE_IMAGES, absent=absent, runner=runner)
        if no_space and not absent:
            return BuildResult("", "base", image, "waiting", no_space)
        command += [f"--limit={arg}" for arg in build_limits(low=low, runner=runner)]
    if low:
        command.append(f"--pause={PAUSE_S}")
    if no_space:
        # No session can start: a failure like another, tried again.
        proc = subprocess.CompletedProcess(command, 1, "", no_space)
    else:
        logger.info("session image build begins: %s, because %s: %s", image,
                    f"{reason}; {_OVERDUE}" if overdue else reason, " ".join(command))
        proc = _build(command, runner=runner, cwd=str(repo_root))
    identity = base_identity(runner=runner) if proc.returncode == 0 else None
    if identity is None:
        detail = _failure(proc, 2000)
        row = {"content_hash": content_hash, "built_at": _now(),
               "error": detail or "agents/build.sh --core-only failed"}
        # Docker not answering may be why it failed; whether they are absent is
        # asked again before the next try.
        there = images_here(BASE_IMAGES, runner=runner) == THERE
        same = failed_before and there == bool(last.get("failed_since"))
        series = last if same and not (again or asked) else {}
        if there:
            tries, wait = _after_a_store_fault(series, row["error"])
            wait = wait or RENEWAL_RETRY_AFTER_S
            row["failed_since"] = last.get("failed_since") or row["built_at"]
        else:
            tries = int(series.get("tries") or 0) + 1
            wait = BASE_RETRY_AFTER_S[min(tries, len(BASE_RETRY_AFTER_S)) - 1]
        row["tries"], row["next_try_at"] = tries, _in(wait)
        _write_base(row)
        return BuildResult("", "base", image, "failed", detail, tried=True, overdue=overdue)
    _write_base({"content_hash": content_hash, "built_at": _now(), "digest": identity})
    return BuildResult("", "base", image, "built", f"{reason}: {identity}", tried=True,
                       overdue=overdue)


#: Open files for a workspace build's steps. Docker's default limit failed a
#: recipe whose ``lake exe cache get`` unpacks ~8,700 files at once
#: (SJC-2, 2026-11-30: "No file descriptors available (os error 24)").
BUILD_NOFILE = "nofile=1048576:1048576"


def _build(command: list[str], *, runner, cwd: str | None = None):
    """Run a build until it ends or stands still (:mod:`agents.image_build_run`);
    a *runner* of somebody else's is asked as it is."""
    if runner is subprocess.run:
        with image_store():
            return image_build_run.run(command, cwd=cwd)
    return runner(command, capture_output=True, text=True, **({"cwd": cwd} if cwd else {}))


def _docker(args: list[str], *, runner, timeout: int):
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


#: What was said of a recipe that isn't built by itself, so that the log hears
#: of it once and not at every look.
_left: dict[tuple[str, str], str] = {}


def not_by_itself(org: str, workspace_id: str, dockerfile: str) -> str | None:
    """Why this image is not built before somebody starts the workspace, or
    None. By itself only the person's own recipe is built, in an organization
    they trust fully: every row it is made from is signed with their persona
    there, and *dockerfile*, which is what would be built, stands in those
    rows. What can't be told is no yes."""
    if org == "personal":
        return None
    from agents import organization_trust
    from tools.graph import org_ops, settings_ops

    def stands_in(*payloads) -> bool:
        said = [p["dockerfile"] for p in payloads if isinstance(p, dict) and isinstance(p.get("dockerfile"), str)]
        return any(_dockerfile_here(text, workspace_id, org) == dockerfile for text in said)

    try:
        if not organization_trust.is_full(org):
            return "the organization is not trusted fully"
        variant = ops.read_set_key(PROVISION_SET_ID, workspace_id, org="personal", peers=[]) or {}
        if stands_in(variant.get("payload")):
            return None             # the person's own, which goes before the organization's
        rows = settings_ops.written_by(PROVISION_SET_ID, workspace_id, org=org)
        # An organization without a ledger here has no signatures yet, and
        # nobody else's rows. In one that has, an unsigned row is an old one
        # whose writer can't be told.
        if genesis := organization_trust._ids_of(org)[0]:
            signers, own = {who for who, _payload in rows}, org_ops.persona_pub_for_org(genesis)
            if None in signers:
                return "its recipe is not signed"
            if signers != {own}:
                return "its recipe is another member's"
        return None if stands_in(*(payload for _who, payload in rows)) else "its recipe changed while it was read"
    except Exception as exc:  # noqa: BLE001 - asked again at the next look
        return f"it can't be told whether it may be ({type(exc).__name__})"


def _left_alone(org: str, workspace_id: str, dockerfile: str) -> BuildResult | None:
    """The result for a recipe that isn't built by itself, or None."""
    why = not_by_itself(org, workspace_id, dockerfile)
    if why is None:
        _left.pop((org, workspace_id), None)
        return None
    if _left.get((org, workspace_id)) != why:
        _left[(org, workspace_id)] = why
        logger.info("the image of %s/%s is built when somebody starts it, not before: %s",
                    org, workspace_id, why)
    return BuildResult(org, workspace_id, derive_image_name(org, workspace_id), "skipped",
                       f"built at a start: {why}")


def build_workspace(
    org: str,
    workspace_id: str,
    *,
    repo_root: Path,
    force: bool = False,
    runner=subprocess.run,
    background: bool = False,
    pause: float = 0,
    starting: bool = False,
    beside_tests: bool = False,
    by_itself: bool = False,
) -> BuildResult | None:
    """Build one workspace's image if its resolved dockerfile changed.

    Returns None when the workspace has no dockerfile content at all.
    *background*: nobody waits for it, see the module's text; *pause*: how
    long to wait before a build begins; *starting*: a session starts on it,
    so a failed build is tried again, but not one its memory limit killed
    while the present image is there, nor one that failed while the start
    waited for it; *beside_tests*: do not wait for them; *by_itself*: nobody
    asked for this one, so only what :func:`not_by_itself` leaves is built.
    """
    dockerfile = resolve_provision(workspace_id, org=org).get("dockerfile")
    if not dockerfile:
        return None
    if by_itself and (left := _left_alone(org, workspace_id, dockerfile)):
        return left
    image = derive_image_name(org, workspace_id)
    asked_at = datetime.now(timezone.utc)
    while True:
        with _lock_for(image):
            result = _build_locked(
                org, workspace_id, image, dockerfile,
                repo_root=repo_root, force=force, runner=runner,
                background=background, pause=bool(pause), starting=starting, asked_at=asked_at,
                beside_tests=beside_tests,
            )
        if result is not None:
            return result
        # Not in the lock: a session may start on this image meanwhile.
        time.sleep(pause)
        pause = 0


def _build_locked(
    org: str,
    workspace_id: str,
    image: str,
    dockerfile: str,
    *,
    repo_root: Path,
    force: bool,
    runner,
    background: bool,
    pause: bool,
    starting: bool,
    asked_at: datetime,
    beside_tests: bool,
) -> BuildResult | None:
    """None: a build would begin, after the *pause* asked for."""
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

    def is_absent() -> bool:
        return images_here([image], runner=runner) == ABSENT

    same = last.get("content_hash") == content_hash and last.get("base") == base_before
    due = next_base_try(last)
    if not force and same and not (due is not None and datetime.now(timezone.utc) >= due):
        if KILLED in (last.get("error") or "") and last.get("build_flags") == BUILD_NOFILE \
                and not is_absent():
            return BuildResult(org, workspace_id, image, "waiting", KILLED)
        if last.get("digest") and not (starting and is_absent()):
            _waits_no_more(last, lambda row: _write_status(org, workspace_id, row))
            return BuildResult(org, workspace_id, image, "skipped", "unchanged")
        if starting and last.get("error") and datetime.fromisoformat(last["built_at"]) >= asked_at:
            return BuildResult(org, workspace_id, image, "failed", last["error"])
        if last.get("error") and last.get("build_flags") == BUILD_NOFILE and not starting:
            # A failed build of the same recipe on the same base is not
            # retried: every attempt rebuilt the whole recipe and failed
            # the same way (SJC-2, 2026-11-29: 14 attempts of a 13 GB
            # recipe). It is retried when the recipe, its base or the build
            # flags change, or when forced.
            return BuildResult(org, workspace_id, image, "skipped",
                               "failed before with these inputs",
                               again_at=last.get("next_try_at") or "")

    absent = is_absent()
    size = 0 if absent else _image_size(image, runner)
    automatic_large_renewal = (
        size >= LARGE_IMAGE_BYTES and background and not starting and not force
        and last.get("content_hash") == content_hash
    )
    if automatic_large_renewal:
        now = datetime.now(timezone.utc)
        try:
            built_at = datetime.fromisoformat(last["built_at"])
            if built_at.tzinfo is None:
                built_at = built_at.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            built_at = now - LARGE_WAIT_AT_MOST
        eligible = built_at + LARGE_RENEWAL_INTERVAL
        if eligible > now:
            return BuildResult(org, workspace_id, image, "waiting", LARGE_IMAGE_RECENT,
                               again_at=eligible.isoformat())
        if (held := full_test_pass()):
            return BuildResult(org, workspace_id, image, "waiting", held)
        if now - built_at < LARGE_WAIT_AT_MOST and not _quiet_for_large_renewal(now):
            return BuildResult(org, workspace_id, image, "waiting", LARGE_IMAGE_ACTIVE)
    low, overdue = background and not absent, False
    if low and pause:
        return None
    if low and not beside_tests and not automatic_large_renewal:
        held, overdue = _wait_for_tests(last, lambda row: _write_status(org, workspace_id, row))
        if held:
            return BuildResult(org, workspace_id, image, "waiting", held)
    no_space = too_little_space([image], absent=absent, runner=runner, size=size)
    if no_space:
        return BuildResult(org, workspace_id, image, "failed" if absent else "waiting", no_space)
    reason = ("it is absent here" if absent else "it was asked for" if force
              else "its Dockerfile changed" if last.get("content_hash") != content_hash
              else "the image it is built on changed" if last.get("base") != base_before
              else "its last build failed") + (f"; {_OVERDUE}" if overdue else "")
    # What an earlier build of it needed, or the usual limit, then once half
    # of the memory.
    half = half_memory_gb()
    memory = min(half, max(MEMORY_GB, int(last.get("memory_gb") or 0)))
    while True:
        limits = build_limits(low=low, memory_gb=memory, runner=runner)
        logger.info("session image build begins: %s, because %s: %s", image, reason, " ".join(limits))
        with tempfile.TemporaryDirectory(prefix="wsimg-") as ctx:
            (Path(ctx) / "Dockerfile").write_text(dockerfile)
            # --force-rm: a failed step's container is removed too. The legacy
            # builder keeps it otherwise, and each kept a recipe's whole layer
            # (12.5 GB each on SJC-2, which filled its disk).
            proc = _build(
                ["docker", "build", "--force-rm", "--ulimit", BUILD_NOFILE, *limits,
                 "-t", image, "-f", str(Path(ctx) / "Dockerfile"), ctx],
                runner=runner,
            )
        killed = proc.returncode != 0 and KILLED in _failure(proc, 4000)
        if not (killed and limits and memory < half):
            break
        reason, memory = f"it was killed at its limit of {memory} GB", half
    if proc.returncode != 0:
        detail = _failure(proc, 4000)
        tries, wait = _after_a_store_fault(last if same and not force else {}, detail)
        again = {"tries": tries, "next_try_at": _in(wait)} if wait else {"tries": tries}
        _write_status(org, workspace_id, {
            "content_hash": content_hash,
            "base": base_before,
            # How it was built: a change to the build itself retries it.
            "build_flags": BUILD_NOFILE,
            "built_at": _now(),
            "memory_gb": memory,
            "error": detail or "docker build failed",
            **again,
        })
        return BuildResult(org, workspace_id, image,
                           "waiting" if killed and not absent else "failed",
                           KILLED if killed and not absent else detail, tried=True,
                           again_at=again.get("next_try_at", ""))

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
        return BuildResult(org, workspace_id, image, "failed", detail, tried=True)
    _write_status(org, workspace_id, {
        "content_hash": content_hash,
        "built_at": _now(),
        "digest": digest,
        "base": base,
        "memory_gb": memory,
    })
    return BuildResult(
        org, workspace_id, image, "built",
        digest + _image_drift(org, workspace_id, image), tried=True,
    )


def _image_drift(org: str, workspace_id: str, image: str) -> str:
    """A workspace whose provision row builds an image should launch it.

    Cross-SET agreement can't live in schema validate (it sees one
    payload), so the builder reports it where the mismatch bites.
    """
    from tools.graph.schemas.workspace import WORKSPACE_SET_ID
    row = ops.read_set_key(WORKSPACE_SET_ID, workspace_id, org=org, peers=[])
    declared = ((row or {}).get("payload") or {}).get("image")
    if declared and image_here(declared, org) != image:
        return (f"  DRIFT: workspace launches image {declared!r}, "
                f"not the {image!r} just built")
    return ""


def sweep(
    *,
    repo_root: Path,
    orgs: list[str] | None = None,
    force: bool = False,
    runner=subprocess.run,
    background: bool = False,
    after_a_build: bool = False,
    beside_tests: bool = False,
) -> list[BuildResult]:
    """Build every changed workspace image across the given orgs.

    ``orgs=None`` sweeps every organization on this machine. The personal
    store is not swept as an org: personal rows act only as per-field
    shadows inside each org resolution, exactly as at launch. Nor is an
    organization this machine only follows: nothing of it is built here.
    Nobody asked for these images by name: see :func:`not_by_itself`.
    """
    results: list[BuildResult] = []
    for org in (orgs if orgs is not None else cross_org.list_org_slugs()):
        if cross_org.is_mirror(org):
            continue
        members = ops.read_set(PROVISION_SET_ID, org=org, peers=[]).members
        for member in members:
            result = build_workspace(
                org, member.key,
                repo_root=repo_root, force=force, runner=runner,
                background=background, pause=PAUSE_S if after_a_build else 0,
                beside_tests=beside_tests, by_itself=True,
            )
            if result is not None:
                results.append(result)
                after_a_build = after_a_build or result.tried
    return results


@contextlib.contextmanager
def image_store(*, clean_up: bool = False):
    """While Docker's images are written by a build, or removed by a
    *clean_up*: builds go on beside each other and wait for a clean-up; a
    clean-up never waits. Yields whether it may go on. A clean-up beside a
    build takes away what the build is writing, or the image it has just made
    (24 of 24 builds failed, 2026-12-24)."""
    path = _refresh_lock_path().with_name("image-store.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB if clean_up else fcntl.LOCK_SH)
        except BlockingIOError:
            yield False
        else:
            yield True


def _refresh_lock_path() -> Path:
    from tools.data_paths import DATA_ROOT

    return Path(DATA_ROOT) / "image-build" / "refresh.lock"


def refresh(
    *,
    repo_root: Path,
    runner=subprocess.run,
    lock_path: Path | None = None,
    again: bool = False,
    asked: bool = False,
    background: bool = False,
) -> list[BuildResult]:
    """The base images, then every workspace image, each rebuilt only when
    stale: the base result first, then the sweep's. One refresh at a time on
    this machine (an flock: an old and a new dashboard, and the command, are
    processes of their own).
    *again*, *asked*: see :func:`build_base`; *background*: see the module's text. While a base image is absent the
    workspaces wait: their builds would only fail on it."""
    path = lock_path or _refresh_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        os.utime(path)  # since when, for base_state
        base = build_base(repo_root, runner=runner, again=again, asked=asked,
                          limited=True, background=background)
        if base.action == "failed" and images_here(BASE_IMAGES, runner=runner) == ABSENT:
            return [base]
        if base.action == "waiting":
            # Built on the present base they would be built twice.
            return [base]
        return [base, *sweep(repo_root=repo_root, runner=runner, background=background,
                             after_a_build=base.tried, beside_tests=base.overdue)]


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


#: Why there are none, each a sentence that stands by itself on a page.
NOT_DOWNLOADED = "Couldn't prepare sessions: a download failed."
NOT_BUILT = "Couldn't prepare sessions: the build failed."
NO_ROOM = "Couldn't prepare sessions: not enough free disk space."
_NO_DOWNLOAD = re.compile(
    r"could not resolve|temporary failure|timed? ?out|timeout|connection (refused|reset)|"
    r"network is unreachable|no route to host|TLS handshake|failed to fetch|toomanyrequests|"
    r"rate limit|no such host|failed commit on ref|unable to connect|EOF$", re.I | re.M)
#: The same of a renewal, while sessions go on starting on the older images.
_RENEWAL_REASON = {
    NOT_DOWNLOADED: "Something they need could not be downloaded.",
    NOT_BUILT: "Building them failed.",
    NO_ROOM: "This computer has too little free disk space.",
}


def waits_for(why: str) -> str:
    """*why* a renewal waits (:func:`too_little_space`, :func:`full_test_pass`),
    as a sentence for the page."""
    if why.startswith(NO_SPACE):
        return f"It waits for free disk space:{why.removeprefix(NO_SPACE)}."
    if why in (LARGE_IMAGE_ACTIVE, LARGE_IMAGE_RECENT):
        return why
    return "It waits until the tests running on this computer are done."


def _why(error: str) -> str:
    return NO_ROOM if NO_SPACE in error else NOT_DOWNLOADED if _NO_DOWNLOAD.search(error[-600:]) else NOT_BUILT


def base_state(repo_root: Path, *, runner=subprocess.run, lock_path: Path | None = None) -> dict:
    """Whether sessions can start here, for the page: ``ready``, ``building``
    or ``failed``, and what there is to say about it. ``renewal``: since when
    building them for this version has failed while they start on older ones."""
    state = {"state": "ready", "started_at": None, "step": None, "reason": None,
             "error_end": None, "next_try_at": None, "tries": 0, "renewal": None}
    last = _base_row()
    here = images_here(BASE_IMAGES, runner=runner, timeout=SESSION_LOOK_S)
    if here == THERE or (here == UNKNOWN and last.get("digest")):
        if last.get("failed_since") and last.get("content_hash") == base_inputs_hash(repo_root):
            state["renewal"] = {
                "failed_since": last["failed_since"], "reason": _RENEWAL_REASON[_why(str(last["error"]))],
                "next_try_at": last.get("next_try_at"),
                "trying": _refresh_running(lock_path or _refresh_lock_path()) is not None}
        return state
    since = _refresh_running(lock_path or _refresh_lock_path())
    if since is not None or not last.get("error") \
            or last.get("content_hash") != base_inputs_hash(repo_root):
        return {**state, "state": "building",
                "started_at": since.isoformat(timespec="seconds") if since else None}
    error = str(last["error"])
    return {**state, "state": "failed", "error_end": error[-600:],
            "reason": _why(error),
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
        if results[0].action in ("failed", "waiting"):
            return 1
        return 2 if any(r.action in ("failed", "collision", "waiting") for r in results[1:]) else 0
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
    return 1 if any(r.action in ("failed", "collision", "waiting") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
