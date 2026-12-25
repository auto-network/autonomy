"""Docker operations for browser lease containers (auto-czoc0).

One container per lease, from ``autonomy-browser:local``, on the Docker
network ``autonomy-browser``, which only the dashboard and lease containers
join (no session container), and with no published ports. Each container is
capped (memory with no swap, CPUs, processes, a 1 GiB /dev/shm), runs with
restart policy ``no`` and ``--rm``, and keeps Chrome's sandbox through the
vendored seccomp profile. Design: graph://c330323d-986.

Secrets reach ``docker`` through its environment (``-e NAME`` without a
value), never on its command line.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from tools.data_paths import REPO_ROOT

IMAGE = "autonomy-browser:local"
NETWORK = "autonomy_leases"
AGENT_PORT = 7300
SHM_SIZE = "1g"
SECCOMP_PROFILE = REPO_ROOT / "tools" / "browser_broker" / "image" / "seccomp-chrome.json"
LABEL = "autonomy.browser"
DOCKER_TIMEOUT_S = 30

logger = logging.getLogger(__name__)


class DockerUnavailable(RuntimeError):
    pass


class NotSetUpHere(RuntimeError):
    """This computer has no browser image: each makes its own, while the
    workspaces' choice holds on all of them."""


class NameConflict(RuntimeError):
    """A container with this name exists: the persistent profile is in use."""


#: Docker's error wording differs by version and case (Home, Docker 29.7.2:
#: "error: no such object", "failed to connect to the docker API"; older
#: daemons: "Error: No such object", "Cannot connect to the Docker daemon").
#: Every classification of stderr goes through _says, which lowercases.
_DAEMON_DOWN = ("cannot connect to the docker daemon", "failed to connect to the docker api",
                "is the docker daemon running")


def _says(proc: subprocess.CompletedProcess, *phrases: str, all_of: bool = False) -> bool:
    err = (proc.stderr or "").lower()
    found = [phrase.lower() in err for phrase in phrases]
    return all(found) if all_of else any(found)


def _docker(*args: str, env: Optional[dict] = None, timeout: float = DOCKER_TIMEOUT_S,
            check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(["docker", *args], capture_output=True, text=True,
                              timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DockerUnavailable(f"docker {args[0]}: {exc}") from exc
    if proc.returncode != 0 and _says(proc, *_DAEMON_DOWN):
        raise DockerUnavailable(proc.stderr.strip()[:500])
    if check and proc.returncode != 0:
        if _says(proc, "is already in use", "conflict", all_of=True):
            raise NameConflict(proc.stderr.strip())
        if args[0] == "create" and _says(proc, "no such image"):
            raise NotSetUpHere(proc.stderr.strip()[:500])
        raise RuntimeError(f"docker {args[0]} failed: {proc.stderr.strip()[:500]}")
    return proc


def labels(*, lease_hash: str, session: str, org: str, workspace: str, profile: str,
           adapter: str, expires_at: float) -> dict[str, str]:
    """The labels the reconciler rebuilds its view from ("Lease identity")."""
    return {
        f"{LABEL}.lease": lease_hash,
        f"{LABEL}.session": session,
        f"{LABEL}.org": org,
        f"{LABEL}.workspace": workspace,
        f"{LABEL}.profile": profile,
        f"{LABEL}.adapter": adapter,
        f"{LABEL}.expires_at": str(int(expires_at)),
    }


@dataclass(frozen=True)
class Caps:
    memory_mb: int
    cpus: int
    pids: int


def create_args(*, name: str, lease_labels: dict[str, str], caps: Caps,
                mount_argv: list[str], timezone: Optional[str], gpu: str = "none",
                quotas: Optional[dict] = None) -> list[str]:
    """``docker create`` arguments for one lease container (no secrets)."""
    # Never fetched: it is made here, and nobody outside has one of this name.
    argv = ["create", "--pull", "never", "--name", name, "--network", NETWORK, "--restart", "no", "--rm",
            "--memory", f"{caps.memory_mb}m", "--memory-swap", f"{caps.memory_mb}m",
            "--cpus", str(caps.cpus), "--pids-limit", str(caps.pids), "--shm-size", SHM_SIZE,
            "--security-opt", f"seccomp={SECCOMP_PROFILE}",
            "--security-opt", "no-new-privileges",
            "-e", "BROWSER_LEASE_SECRET", "-e", "BROWSER_VNC_PASSWORD",
            "-e", "BROWSER_LEASE_EXPIRES_AT"]
    if timezone:
        argv += ["-e", f"TZ={timezone}"]
    # Capture and request quotas (observe.Quotas.from_env); not secrets.
    for env_name, value in sorted((quotas or {}).items()):
        argv += ["-e", f"{env_name}={int(value)}"]
    if gpu == "wsl":
        # The host GPU through WSL2: the paravirtual GPU device, the driver
        # libraries WSL provides, and Mesa's d3d12 driver (in the image).
        # Bind sources resolve on the Docker host, which is the WSL2 VM.
        argv += ["--device", "/dev/dxg", "-v", "/usr/lib/wsl:/usr/lib/wsl:ro",
                 "-e", "BROWSER_GPU=wsl", "-e", "LD_LIBRARY_PATH=/usr/lib/wsl/lib",
                 "-e", "GALLIUM_DRIVER=d3d12"]
    for key, value in sorted(lease_labels.items()):
        argv += ["--label", f"{key}={value}"]
    return argv + mount_argv + [IMAGE]


def ensure_network() -> None:
    """Create the plain lease network if missing and attach this dashboard to it,
    so the dashboard can reach its leases. No firewall rules are installed.

    The name sorts AFTER ``autonomy_default`` on purpose: Docker before 28
    ignores --gw-priority and gives the default route to the attached network
    whose name sorts first, so this keeps the dashboard's own route on its
    Compose network."""
    if _docker("network", "inspect", NETWORK, check=False).returncode != 0:
        proc = _docker("network", "create", "--driver", "bridge",
                       "--label", f"{LABEL}.network=1", NETWORK, check=False)
        if proc.returncode != 0 and not _says(proc, "already exists"):
            raise RuntimeError(f"cannot create {NETWORK}: {proc.stderr.strip()}")
    from agents.mount_plan import _own_container_id

    own = _own_container_id()
    if own:
        proc = _docker("network", "connect", "--gw-priority", "-1", NETWORK, own, check=False)
        if proc.returncode != 0 and _says(proc, "gw-priority"):
            proc = _docker("network", "connect", NETWORK, own, check=False)
        if proc.returncode != 0 and not _says(proc, "already exists", "already attached"):
            raise RuntimeError(f"cannot attach the dashboard to {NETWORK}: {proc.stderr.strip()}")


def profile_mount_argv(org: str, workspace: str, name: str) -> list[str]:
    from agents.mount_plan import MountPlan, discover_topology, mount_args
    from tools.browser_broker.profiles import profile_mount

    plan = MountPlan()
    plan.set(profile_mount(org, workspace, name))
    return mount_args(plan, discover_topology())


def prepare_profile_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)


def profile_integrity(path: Path) -> Optional[str]:
    """None if the profile is sound (or new), else a diagnostic.

    Only called while this lease holds the profile's container name, so Chrome
    is not running on it. Chrome starting on it is the lease's own health.
    """
    local_state = path / "Local State"
    if local_state.exists():
        try:
            json.loads(local_state.read_text())
        except (OSError, ValueError) as exc:
            return f"Local State does not parse: {exc.__class__.__name__}"
    cookies = path / "Default" / "Cookies"
    if cookies.exists():
        try:
            conn = sqlite3.connect(f"file:{cookies}?mode=ro", uri=True)
            try:
                result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error as exc:
            return f"Cookies database unreadable: {exc.__class__.__name__}"
        if result != "ok":
            return f"Cookies integrity_check: {result[:200]}"
    return None


def create_and_start(*, argv: list[str], secret: str, vnc_password: str,
                     expires_at: float, name: str,
                     before_start=None) -> str:
    """Create the container (claiming its name), run *before_start* (which may
    return a diagnostic to abort), start it, and return its address on the
    lease network."""
    env = {**os.environ, "BROWSER_LEASE_SECRET": secret, "BROWSER_VNC_PASSWORD": vnc_password,
           "BROWSER_LEASE_EXPIRES_AT": str(int(expires_at))}
    _docker(*argv, env=env)
    try:
        if before_start is not None:
            diagnostic = before_start()
            if diagnostic:
                raise ProfileDamaged(diagnostic)
        _docker("start", name)
        return address(name)
    except Exception:
        _docker("rm", "-f", name, check=False)
        raise


class ProfileDamaged(RuntimeError):
    pass


def address(name: str) -> str:
    proc = _docker("inspect", "--format",
                   "{{(index .NetworkSettings.Networks \"%s\").IPAddress}}" % NETWORK, name)
    return proc.stdout.strip()


def _missing(proc: subprocess.CompletedProcess) -> bool:
    return _says(proc, "no such object", "no such container")


def stop(name: str, *, lease_hash: str, grace_s: int = 5, removal_timeout_s: float = 20.0) -> None:
    """Stop and remove a lease container, returning only once it no longer exists.

    ``docker stop`` returns when the container exits, but ``--rm`` removes it
    asynchronously, so without the wait a lease could be recorded gone while
    its persistent profile's name is still held (measured on the node: the
    next request for the profile got 409). Everything after the first lookup
    uses the container's ID, never its name: once the name frees, a new lease
    for the same profile may take it, and must not be touched. The first lookup
    also reads the container's lease label: a container carrying another lease
    (ours already went, and a retry found the name reused) is left alone.
    Idempotent. A
    docker error other than "no such container" raises DockerUnavailable, so
    the lease stays releasing and is retried."""
    import time

    found = _docker("inspect", "--format",
                    '{{.Id}} {{index .Config.Labels "%s.lease"}}' % LABEL, name, check=False)
    if found.returncode != 0:
        if _missing(found):
            return
        raise DockerUnavailable(f"docker inspect {name}: {found.stderr.strip()[:200]}")
    container_id, _, labelled = found.stdout.strip().partition(" ")
    if labelled.strip() != lease_hash:
        return  # the name now belongs to another lease; ours is already gone
    _docker("stop", "-t", str(grace_s), container_id, check=False, timeout=grace_s + 20)
    _docker("rm", "-f", container_id, check=False)
    deadline = time.monotonic() + removal_timeout_s
    while True:
        # No stderr parsing: `ps --filter id=` exits 0 and prints nothing once
        # the container is gone, so a non-zero exit really is a daemon error.
        probe = _docker("ps", "-a", "-q", "--no-trunc", "--filter", f"id={container_id}", check=False)
        if probe.returncode != 0:
            raise DockerUnavailable(f"docker ps: {probe.stderr.strip()[:200]}")
        if not probe.stdout.strip():
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{name} ({container_id[:12]}) was not removed within "
                               f"{removal_timeout_s:.0f} s")
        time.sleep(0.2)
        _docker("rm", "-f", container_id, check=False)


@dataclass(frozen=True)
class LeaseContainer:
    name: str
    lease_hash: str
    state: str
    labels: dict


def list_containers() -> list[LeaseContainer]:
    proc = _docker("ps", "-a", "--no-trunc", "--filter", f"label={LABEL}.lease",
                   "--format", "{{json .}}")
    out = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        pairs = dict(p.split("=", 1) for p in (item.get("Labels") or "").split(",") if "=" in p)
        out.append(LeaseContainer(name=item["Names"], lease_hash=pairs.get(f"{LABEL}.lease", ""),
                                  state=item.get("State", ""), labels=pairs))
    return out


_NO_USAGE = {"cpu": None, "mem_mb": None}


def stats(name: str) -> dict:
    proc = _docker("stats", "--no-stream", "--format", "{{json .}}", name, check=False, timeout=10)
    try:
        item = json.loads(proc.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return dict(_NO_USAGE)
    return _usage(item)


def _usage(item: dict) -> dict:
    cpu = item.get("CPUPerc", "").rstrip("%")
    mem = (item.get("MemUsage", "").split("/")[0]).strip()
    return {"cpu": _float(cpu), "mem_mb": _mem_mb(mem)}


def stats_all() -> dict[str, dict]:
    """Usage of every running container, by name, from ONE ``docker stats``.

    ``docker stats --no-stream`` samples for about a second per call however
    many containers it reports, so one call for all of them costs what one
    call per container used to cost each. No names are passed: one name that
    has just gone makes docker refuse the whole call."""
    try:
        proc = _docker("stats", "--no-stream", "--format", "{{json .}}", check=False, timeout=15)
    except DockerUnavailable:
        return {}
    out: dict[str, dict] = {}
    for line in proc.stdout.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("Name"):
            out[item["Name"]] = _usage(item)
    return out


USAGE_MAX_AGE_S = 5.0
_usage_lock = threading.Lock()
_usage_cache: dict = {"at": float("-inf"), "data": {}, "refreshing": False}


def usage_snapshot() -> dict[str, dict]:
    """The latest container usage, never waiting for docker.

    Returns what is cached now; when it is older than ``USAGE_MAX_AGE_S``, one
    background refresh starts (single-flight), so a page polling every few
    seconds sees numbers one poll late and never stacks ``docker stats``
    calls behind each other."""
    with _usage_lock:
        stale = time.monotonic() - _usage_cache["at"] >= USAGE_MAX_AGE_S
        if stale and not _usage_cache["refreshing"]:
            _usage_cache["refreshing"] = True
            threading.Thread(target=_refresh_usage, name="browser-usage", daemon=True).start()
        return _usage_cache["data"]


def _refresh_usage() -> None:
    data = None
    try:
        data = stats_all()
    except Exception:
        logger.debug("browser: docker stats failed", exc_info=True)
    finally:
        with _usage_lock:
            if data is not None:
                _usage_cache["data"] = data
            _usage_cache["at"] = time.monotonic()
            _usage_cache["refreshing"] = False


def _float(value: str) -> Optional[float]:
    try:
        return float(value)
    except ValueError:
        return None


def _mem_mb(text: str) -> Optional[float]:
    units = {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "B": 1 / 1024 / 1024}
    for unit, factor in units.items():
        if text.endswith(unit) and _float(text[: -len(unit)]) is not None:
            return round(_float(text[: -len(unit)]) * factor, 1)
    return None


def free_gib(path: Path) -> float:
    return shutil.disk_usage(path).free / (1 << 30)


def agent_request(address_: str, secret: str, method: str, path: str,
                  body: Optional[dict] = None, timeout: float = 5.0) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"http://{address_}:{AGENT_PORT}{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"X-Lease-Secret": secret, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.load(exc)
        except ValueError:
            return exc.code, {}


def agent_lock(lease, locked: bool) -> bool:
    """Set a lease agent's lock; True only when the agent confirms it. A
    timeout, an error, or 404 from an image without /lock is a failure, so
    callers fail closed."""
    if not lease.address:
        return False
    try:
        status, reply = agent_request(lease.address, lease.secret, "POST", "/lock",
                                      {"locked": locked}, timeout=3)
    except Exception:
        status, reply = 0, {}
    confirmed = status == 200 and reply.get("locked") is locked
    if not confirmed:
        logger.warning("browser lease: agent %s not confirmed for %s (status %s)",
                       "lock" if locked else "unlock", lease.container_name, status)
    return confirmed
