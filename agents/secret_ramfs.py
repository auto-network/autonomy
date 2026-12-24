"""Automatic ramfs provisioning for the node's secret stores (auto-pw9bs.4).

One host ramfs mount the node needs, plus a per-container primitive:

  * KEY CACHE ``/run/autonomy-keycache`` — the dashboard's own memory-class
    home for opened key material (auto-a1pub). Bound into the dashboard with
    ``rslave`` propagation so this boot-time host mount reaches the running
    container; NEVER bound into a session — a different mount entirely, so a
    session cannot structurally reach it.
  * SESSION DELIVERY — a PRIVATE ramfs inside each session container's own
    mount namespace at ``/run/secrets``, created lazily at first delivery
    and written through one nsenter helper over stdin
    (:func:`deliver_secret_file`). Proven 2026-08-19 and adopted 2026-08-30
    after the shared-host-directory design's fourth incident: with no shared
    root there is no host-visible path for any other process to find or
    destroy, no per-uid subdirectory scheme, no sudo helper for sessions,
    and no sweeper reclaim — the kernel frees the private mount when the
    container dies. The old shared root (``/run/autonomy-secrets``) is
    retired; only legacy audit rows may still name paths under it.

Both MUST be ramfs, never tmpfs: tmpfs pages swap, and a swap slot cannot be
wiped from userspace, so a secret on tmpfs can reach disk. ``RAMFS_MAGIC`` /
``TMPFS_MAGIC`` come from :mod:`tools.network.storagekit` — one source of truth
for the numbers whose whole job is to be exactly right.

Automatic, no operator step:

  * Containerized node — it holds the Docker socket, which is effective
    host-root (it can launch a privileged container), so it asks the daemon to
    run a one-shot privileged helper that enters PID 1's mount namespace and
    mounts ramfs. No ``CAP_SYS_ADMIN`` on the dashboard container itself; the
    socket already is the privilege.
  * Host-native root — mounts directly.
  * Host-native unprivileged — refused with instructions for a one-time
    systemd mount unit (or the operator can run the root-owned
    ``agents/provision_ramfs.sh`` install by hand). This applies to the key
    cache only; session delivery needs no host mount at all.

Idempotent, every boot: an already-ramfs mount is left alone; ramfs is
ephemeral across a host reboot, so re-checking every boot is what self-heals.
Fail-closed: after mounting, ``RAMFS_MAGIC`` is the only success and
``TMPFS_MAGIC`` is refused by name — on the host side (the helper self-verifies)
and, for the container-bound cache, in the container too (``rslave`` propagation
is verified, not assumed).
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
from pathlib import Path

from agents.mount_plan import _own_container_id
from tools.network.storagekit import (
    RAMFS_MAGIC,
    TMPFS_MAGIC,
    MemoryClassError,
    assert_memory_backed,
    filesystem_magic,
)

#: RETIRED shared delivery root. Kept only so legacy audit rows and the
#: transition sweeper can name it; nothing provisions or binds it anymore.
LEGACY_DELIVERY_MOUNT = "/run/autonomy-secrets"
#: The dashboard's own key cache (bound into the dashboard via rslave; never a session).
KEYCACHE_MOUNT = "/run/autonomy-keycache"


def keycache_host_path() -> str:
    """Where the Docker daemon's frame holds the key cache that compose binds
    at :data:`KEYCACHE_MOUNT` (``AUTONOMY_KEYCACHE_HOST``; default the same
    path). Docker Desktop's VM has a private ``/run``, which ``rslave``
    refuses, so its installers choose a path on a shared mount instead."""
    return os.environ.get("AUTONOMY_KEYCACHE_HOST") or KEYCACHE_MOUNT


def keycache_daemon_source(path) -> str:
    """*path* (as this container sees it) as a bind source the Docker daemon
    resolves: a path under :data:`KEYCACHE_MOUNT` is moved under
    :func:`keycache_host_path`; any other path is returned unchanged. Every
    container the dashboard starts with a key-cache bind (the Service auth
    helpers, the passkey gate) needs its source in the daemon's frame: on
    Docker Desktop the container path is an empty directory there."""
    text = str(path)
    host = keycache_host_path()
    if host != KEYCACHE_MOUNT and (text == KEYCACHE_MOUNT or text.startswith(KEYCACHE_MOUNT + "/")):
        return host + text[len(KEYCACHE_MOUNT):]
    return text

_DOCKER_SOCKET = "/var/run/docker.sock"


class ProvisionError(Exception):
    """The secret ramfs could not be provisioned or did not verify as ramfs."""


def _host_helper_script(path: str) -> str:
    """A shell snippet, run in PID 1's mount namespace, that idempotently
    mounts ramfs at *path* and FAILS CLOSED unless it is ramfs afterwards.

    The magic values are injected from storagekit so the helper never carries
    a second, driftable copy of them.
    """
    ramfs = f"{RAMFS_MAGIC:x}"
    tmpfs = f"{TMPFS_MAGIC:x}"
    return (
        f'set -e; mkdir -p "{path}"; '
        f'mountpoint -q "{path}" || mount -t ramfs ramfs "{path}"; '
        # The dashboard binds this path with rslave propagation, which Docker
        # refuses unless the source is a shared or slave mount. A systemd
        # host's mounts are shared by default; a host whose root is private
        # (WSL without systemd, nested Docker) is not, and the next start fails.
        f'mount --make-shared "{path}"; '
        f'chmod 0700 "{path}"; '
        f'm=$(stat -f -c %t "{path}"); '
        f'case "$m" in '
        f'{ramfs}) : ;; '
        f'{tmpfs}) echo "REFUSE: {path} is tmpfs (0x{tmpfs}), swappable — secrets must not swap" >&2; exit 4 ;; '
        f'*) echo "REFUSE: {path} is not ramfs (magic 0x$m)" >&2; exit 3 ;; '
        f'esac'
    )


def _own_image(cid: str) -> str:
    out = subprocess.run(
        ["docker", "inspect", "--format", "{{.Config.Image}}", cid],
        capture_output=True, text=True, timeout=15,
    )
    if out.returncode != 0 or not out.stdout.strip():
        raise ProvisionError(
            f"could not resolve own image to reuse as the mount helper: {out.stderr.strip()}"
        )
    return out.stdout.strip()


def _run_in_host_mount_ns(script: str, *, what: str, timeout: int = 90) -> None:
    """Run *script* in PID 1's mount namespace through the Docker socket the node
    already has: a one-shot ``--privileged --pid=host`` helper that ``nsenter``s
    the host mount ns. No new capability on this container — the socket is the
    privilege. The script is expected to self-verify and exit non-zero (fail
    closed) on any problem."""
    cid = _own_container_id()
    if cid is None:
        raise ProvisionError(f"{what}: own container id is unknown")
    image = _own_image(cid)
    r = subprocess.run(
        ["docker", "run", "--rm", "--user", "0", "--privileged", "--pid=host",
         "--entrypoint", "nsenter", image,
         "-t", "1", "-m", "--", "sh", "-c", script],
        capture_output=True, text=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise ProvisionError(f"{what} (rc={r.returncode}): {(r.stderr or r.stdout).strip()}")


def _mount_via_socket_helper(path: str) -> None:
    """Provision the ramfs mount at *path* on the host — host-side + fail-closed."""
    _run_in_host_mount_ns(_host_helper_script(path), what=f"provision ramfs at {path}")


def _mount_host_native(path: str) -> None:
    if os.geteuid() != 0:
        raise ProvisionError(
            f"cannot mount ramfs at {path}: host-native node running unprivileged with no "
            f"Docker socket to borrow root from. Install a ramfs mount unit once — name it "
            f"with `systemd-escape -p --suffix=mount {path}`, Type=ramfs, Options=mode=0700, "
            f"then `systemctl enable --now` it — and this check passes."
        )
    Path(path).mkdir(parents=True, exist_ok=True)
    if subprocess.run(["mountpoint", "-q", path]).returncode != 0:
        subprocess.run(["mount", "-t", "ramfs", "ramfs", path], check=True)
    os.chmod(path, 0o700)


# ── Per-session secret delivery: a PRIVATE in-container ramfs ────────────────
# Each session that receives a vault release gets a ramfs mounted INSIDE its
# own mount namespace at ``SESSION_SECRET_DST`` — invisible in the host mount
# table and in every other container. The dashboard provisions and writes it
# in ONE nsenter helper run over the Docker socket it already holds (the
# socket is the privilege, host-native or containerized alike), with the
# plaintext transiting only the helper's stdin — never argv, env, or any
# on-disk docker config. A container that never receives a secret never
# mounts anything. When the container exits, the kernel frees the mount and
# its pages; nothing sweeps, so nothing can sweep wrongly.

#: Container-side mount point for a session's own private delivery ramfs.
SESSION_SECRET_DST = "/run/secrets"
#: All current session images run their unprivileged agent as uid 1000. Keep
#: the delivery helper and consumers on one value until per-session uids are
#: introduced.
SESSION_SECRET_UID = 1000

#: Docker's name for the runtime that gives a session a user namespace.
SYSBOX_RUNTIME = "sysbox-runc"

_SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _validated_name(label: str, value: str) -> str:
    if not isinstance(value, str) or not _SESSION_NAME_RE.match(value) \
            or value in (".", ".."):
        raise ProvisionError(f"unsafe {label} for secret delivery: {value!r}")
    return value


def _container_pid(container: str) -> int:
    out = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Pid}}", container],
        capture_output=True, text=True, timeout=15,
    )
    pid = out.stdout.strip()
    if out.returncode != 0 or not pid.isdigit() or int(pid) <= 0:
        raise ProvisionError(
            f"container {container!r} is not running (no pid): "
            f"{out.stderr.strip() or pid!r}"
        )
    return int(pid)


def _container_image(container: str) -> str:
    out = subprocess.run(
        ["docker", "inspect", "--format", "{{.Config.Image}}", container],
        capture_output=True, text=True, timeout=15,
    )
    if out.returncode != 0 or not out.stdout.strip():
        raise ProvisionError(
            f"could not resolve {container!r}'s image for the delivery "
            f"helper: {out.stderr.strip()}"
        )
    return out.stdout.strip()


def _enter_args(container: str, pid: int, uid: int | None = None) -> list:
    """The nsenter arguments that put a helper into *container*'s mounts, as
    *uid* (None: root).

    A Sysbox session has a user namespace of its own. Its files belong to that
    namespace's users, so root from outside can create nothing there ("Value
    too large for defined data type"), and a file given to uid 1000 would not
    be the session's. The helper enters the user namespace as well. A session
    without one refuses that (EINVAL), hence the question.
    """
    out = subprocess.run(
        ["docker", "inspect", "--format", "{{.HostConfig.Runtime}}", container],
        capture_output=True, text=True, timeout=15,
    )
    if out.returncode != 0:
        raise ProvisionError(
            f"could not resolve {container!r}'s runtime: {(out.stderr or '').strip()}")
    own_users = out.stdout.strip() == SYSBOX_RUNTIME
    args = ["-t", str(pid), "-m"]
    if own_users:
        args.append("-U")
        uid = uid or 0      # from outside, "root" is nobody in there
    if uid is not None:
        args += ["-S", str(int(uid)), "-G", str(int(uid))]
    return args


def _deliver_script(sizes: dict, uid: int) -> str:
    """One shell script, run inside the TARGET container's mount namespace:
    ensure the private ramfs (mounting fresh, INCLUDING over an orphaned
    ``//deleted`` bind left by the retired shared-root design — the
    writability probe is what detects that state), verify it is ramfs and
    not swappable tmpfs, then write each file atomically at 0600. *sizes*
    maps filename to byte count; the files arrive concatenated on stdin in
    that order and ``head -c`` (GNU, which reads no further than asked)
    splits them. Fails closed at every step."""
    ramfs = f"{RAMFS_MAGIC:x}"
    tmpfs = f"{TMPFS_MAGIC:x}"
    p = SESSION_SECRET_DST
    script = (
        f'set -e; mkdir -p "{p}" 2>/dev/null || true; '
        f'm=$(stat -f -c %t "{p}" 2>/dev/null || echo none); '
        # A healthy private ramfs is writable; an orphaned deleted-root bind
        # is ramfs by magic but every write fails — mount fresh over either
        # a non-ramfs or an unwritable one.
        f'if [ "$m" != "{ramfs}" ] || ! touch "{p}/.w" 2>/dev/null; '
        f'then mount -t ramfs ramfs "{p}"; else rm -f "{p}/.w"; fi; '
        f'm=$(stat -f -c %t "{p}"); '
        f'case "$m" in '
        f'{tmpfs}) echo "REFUSE: {p} is tmpfs, swappable" >&2; exit 4 ;; '
        f'{ramfs}) : ;; '
        f'*) echo "REFUSE: {p} is not ramfs (magic 0x$m)" >&2; exit 3 ;; '
        f'esac; '
        f'chown {int(uid)}:{int(uid)} "{p}"; chmod 0700 "{p}"; '
        f'umask 077; '
    )
    for filename, size in sizes.items():
        script += (
            f'head -c {int(size)} > "{p}/{filename}.tmp"; '
            f'chown {int(uid)}:{int(uid)} "{p}/{filename}.tmp"; '
            f'chmod 0600 "{p}/{filename}.tmp"; '
            f'mv -f "{p}/{filename}.tmp" "{p}/{filename}"; '
        )
    return script


def deliver_secret_file(
    container: str,
    filename: str,
    data: bytes,
    *,
    uid: int = SESSION_SECRET_UID,
    timeout: int = 60,
) -> str:
    """Write *data* into *container*'s private delivery ramfs as *filename*.

    Provisions (or heals) the in-container ramfs and writes the file in ONE
    privileged helper run: ``nsenter`` into the target container's mount
    namespace via the Docker socket, plaintext piped over stdin only. The
    helper reuses the target's own image (every session image carries
    nsenter). Returns the container-visible path. Raises
    :class:`ProvisionError` on any failure — the caller decides policy.
    """
    return deliver_secret_files(container, {filename: data}, uid=uid, timeout=timeout)[0]


def deliver_secret_files(
    container: str,
    files: dict,
    *,
    uid: int = SESSION_SECRET_UID,
    timeout: int = 60,
) -> list:
    """:func:`deliver_secret_file` for several files in one helper run. Each
    helper is a privileged ``docker run`` of about a second, and a launch
    delivers four or more files before its harness can start. Returns the
    container-visible paths in order; on failure none is guaranteed written."""
    _validated_name("container", container)
    for filename in files:
        _validated_name("filename", filename)
    pid = _container_pid(container)
    image = _container_image(container)
    r = subprocess.run(
        ["docker", "run", "--rm", "-i", "--user", "0", "--privileged", "--pid=host",
         "--entrypoint", "nsenter", image,
         *_enter_args(container, pid), "--", "sh", "-c",
         _deliver_script({f: len(d) for f, d in files.items()}, uid)],
        input=b"".join(files.values()), capture_output=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise ProvisionError(
            f"secret delivery into {container!r} failed (rc={r.returncode}): "
            f"{(r.stderr or r.stdout).decode(errors='replace').strip()}"
        )
    return [f"{SESSION_SECRET_DST}/{filename}" for filename in files]


def destroy_secret_file(
    container: str, filename: str, *, timeout: int = 30,
) -> None:
    """Remove ONE delivered file from *container*'s private ramfs.

    Addressed by exact (container, filename) from the durable audit row — this
    never enumerates a directory, so it cannot reach any other session's
    secret (the shared-root failure it replaces). If the container is not
    running, the kernel already freed its private mount, so absence is
    success. Raises :class:`ProvisionError` only when the container IS
    running and the unlink itself fails.
    """
    _validated_name("container", container)
    _validated_name("filename", filename)
    try:
        pid = _container_pid(container)
    except ProvisionError:
        return  # container gone -> file gone with its mount
    image = _container_image(container)
    r = subprocess.run(
        ["docker", "run", "--rm", "--user", "0", "--privileged", "--pid=host",
         "--entrypoint", "nsenter", image,
         *_enter_args(container, pid), "--", "sh", "-c",
         f'rm -f "{SESSION_SECRET_DST}/{filename}"'],
        capture_output=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise ProvisionError(
            f"secret destruction in {container!r} failed (rc={r.returncode}): "
            f"{(r.stderr or r.stdout).decode(errors='replace').strip()}"
        )


#: The largest delivered file :func:`read_secret_file` hands back.
MAX_SECRET_READ_BYTES = 1024 * 1024


def read_secret_file(
    container: str, filename: str, *, uid: int = SESSION_SECRET_UID, timeout: int = 10,
) -> bytes | None:
    """Read ONE delivered file back from *container*'s private ramfs: the
    credential a session was started with, for a child it launches on this
    runner (the runner keeps no copy after delivery).

    Same helper launch as :func:`destroy_secret_file`, addressed by exact
    (container, filename), never enumerating or mounting. The read itself
    runs as the session uid (``nsenter -S/-G``), not root: ``/run/secrets``
    and its files belong to the session, which may have replaced any entry
    with a symlink, FIFO or device, so a root read could hand back a file
    the session cannot read. Only a regular, non-symlink file is read, and
    at most ``MAX_SECRET_READ_BYTES``. The values returned are therefore
    ones the session could already read -- what it holds now, not a
    runner-verified copy of what was delivered.

    None when the container is gone or the file is absent. Raises
    :class:`ProvisionError` for anything else (not a regular file, too
    large, the helper failed); the error never carries file content.
    """
    _validated_name("container", container)
    _validated_name("filename", filename)
    try:
        pid = _container_pid(container)
    except ProvisionError:
        return None  # container gone -> its private mount and files with it
    image = _container_image(container)
    path = f"{SESSION_SECRET_DST}/{filename}"
    script = (
        f'f="{path}"; [ -e "$f" ] || [ -L "$f" ] || exit 2; '
        f'[ -f "$f" ] && [ ! -L "$f" ] || exit 5; '
        f'exec head -c {MAX_SECRET_READ_BYTES + 1} -- "$f"'
    )
    try:
        r = subprocess.run(
            ["docker", "run", "--rm", "--user", "0", "--privileged", "--pid=host",
             "--entrypoint", "nsenter", image,
             *_enter_args(container, pid, uid), "--", "sh", "-c", script],
            capture_output=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise ProvisionError(
            f"secret read of {filename!r} in {container!r} timed out") from None
    if r.returncode == 2:
        return None
    if r.returncode == 5:
        raise ProvisionError(
            f"secret read refused: {filename!r} in {container!r} is not a regular file")
    if r.returncode != 0:
        raise ProvisionError(
            f"secret read of {filename!r} in {container!r} failed (rc={r.returncode}): "
            f"{(r.stderr or b'').decode(errors='replace').strip()[:200]}"
        )
    if len(r.stdout) > MAX_SECRET_READ_BYTES:
        raise ProvisionError(
            f"secret read refused: {filename!r} in {container!r} exceeds "
            f"{MAX_SECRET_READ_BYTES} bytes")
    return r.stdout


def daemon_missing(paths: list) -> "list | None":
    """The subset of *paths* that do NOT exist in the frame the Docker daemon
    binds a ``--mount`` source from — or ``None`` if the check could not be run,
    so the caller fails OPEN (docker itself stays the backstop) instead of
    refusing a launch it could not actually disprove.

    On a containerized node the daemon binds from PID 1's mount namespace, which
    this container does NOT share: a session's per-session ramfs subdir and a
    volume's ``/var/lib/docker/volumes`` mountpoint both exist there and not
    here, and a translated volume path exists here at a different path than the
    daemon uses — so a stat in our own frame is wrong in both directions. Stat
    THERE, through the socket the node already holds, the same privilege used to
    provision the ramfs above. Paths are passed base64-encoded so a source with
    shell metacharacters cannot break the probe. On a host-native node the
    process frame IS the daemon frame, so stat in-process.
    """
    uniq = [p for p in dict.fromkeys(paths) if p]
    if not uniq:
        return []
    cid = _own_container_id()
    if cid is None:
        return [p for p in uniq if not os.path.exists(p)]
    if not Path(_DOCKER_SOCKET).exists():
        return None  # containerized but no socket to reach the daemon frame
    try:
        image = _own_image(cid)
    except ProvisionError:
        return None
    enc = " ".join(base64.b64encode(p.encode()).decode() for p in uniq)
    script = (
        f'for b in {enc}; do '
        f'p=$(printf %s "$b" | base64 -d); '
        f'[ -e "$p" ] || printf "%s\\n" "$p"; '
        f'done'
    )
    try:
        r = subprocess.run(
            ["docker", "run", "--rm", "--user", "0", "--privileged", "--pid=host",
             "--entrypoint", "nsenter", image,
             "-t", "1", "-m", "--", "sh", "-c", script],
            capture_output=True, text=True, timeout=60,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if r.returncode != 0:
        return None
    # Decode-then-stat can only report a path that was IN the probe set; trust
    # exact-match membership, not substring, so an odd path can't smuggle a line.
    absent = {ln for ln in r.stdout.splitlines() if ln}
    return [p for p in uniq if p in absent]


def _mountinfo_unescape(field: str) -> str:
    """A mountinfo path field with its octal escapes (``\\040`` etc.) decoded."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def propagating_from_mountinfo(mountinfo: str, resolved: dict) -> set:
    """The keys of *resolved* (``{source: realpath}``) whose containing mount is
    shared or slave, from a ``/proc/<pid>/mountinfo`` text.

    The containing mount is the one with the longest mount point that is the
    path or an ancestor of it; among stacked mounts on one point the last line
    (the top) wins. Its optional fields name its propagation: ``shared:N`` or
    ``master:N`` (a slave) propagate, none means private. Only a propagating
    source may be bound with ``bind-propagation=rslave``: docker refuses it
    otherwise ("path X is mounted on / but it is not a shared or slave mount").
    """
    mounts: list = []
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) < 7 or "-" not in fields[6:]:
            continue
        optional = fields[6:fields.index("-", 6)]
        mounts.append((
            _mountinfo_unescape(fields[4]),
            any(o.startswith(("shared:", "master:")) for o in optional),
        ))
    out: set = set()
    for source, real in resolved.items():
        if not real or not real.startswith("/"):
            continue
        best, best_len = False, -1
        for point, propagates in mounts:
            inside = point == "/" or real == point or real.startswith(point.rstrip("/") + "/")
            if inside and len(point) >= best_len:
                best, best_len = propagates, len(point)
        if best_len >= 0 and best:
            out.add(source)
    return out


def daemon_propagating(paths: list) -> "set | None":
    """The subset of *paths* whose mount, in the frame the Docker daemon binds
    from, is shared or slave — so ``bind-propagation=rslave`` is accepted for
    them — or ``None`` if the check could not be run (the caller then binds
    without propagation, which docker always accepts).

    Same frame and privilege as :func:`daemon_missing`: in-process on a
    host-native node, PID 1's mount namespace through the node's socket on a
    containerized one. Each path is resolved there (``readlink -f``), since a
    symlinked source is bound from its target's mount.
    """
    uniq = [p for p in dict.fromkeys(paths) if p]
    if not uniq:
        return set()
    cid = _own_container_id()
    if cid is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8") as fh:
                info = fh.read()
        except OSError:
            return None
        return propagating_from_mountinfo(info, {p: os.path.realpath(p) for p in uniq})
    if not Path(_DOCKER_SOCKET).exists():
        return None
    try:
        image = _own_image(cid)
    except ProvisionError:
        return None
    enc = " ".join(base64.b64encode(p.encode()).decode() for p in uniq)
    script = (
        'cat /proc/self/mountinfo; echo "--- resolved"; '
        f'for b in {enc}; do '
        f'p=$(printf %s "$b" | base64 -d); '
        f'printf "%s %s\\n" "$b" "$(readlink -f "$p" 2>/dev/null)"; '
        f'done'
    )
    try:
        r = subprocess.run(
            ["docker", "run", "--rm", "--user", "0", "--privileged", "--pid=host",
             "--entrypoint", "nsenter", image,
             "-t", "1", "-m", "--", "sh", "-c", script],
            capture_output=True, text=True, timeout=60,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if r.returncode != 0 or "--- resolved" not in r.stdout:
        return None
    info, _, tail = r.stdout.partition("--- resolved")
    by_b64 = {base64.b64encode(p.encode()).decode(): p for p in uniq}
    resolved: dict = {}
    for line in tail.splitlines():
        b, _, real = line.partition(" ")
        if b in by_b64:
            resolved[by_b64[b]] = real
    return propagating_from_mountinfo(info, resolved)


def _is_ramfs(path: str) -> bool:
    try:
        return filesystem_magic(path) == RAMFS_MAGIC
    except MemoryClassError:
        return False


def provision(path: str, *, container_bound: bool, host_path: str | None = None) -> None:
    """Ensure *path* is a ramfs mount, provisioning it if not. Idempotent.

    ``container_bound`` marks a path this container also binds (the key cache
    and delivery root, via ``rslave``): the in-container view is verified too,
    so a propagation failure is caught rather than assumed away.
    ``host_path`` is the bind's source in the daemon's frame when it differs
    from *path* (:func:`keycache_host_path`); a host-native node has one frame.
    """
    if container_bound and _is_ramfs(path):
        return  # already ramfs in our own view; nothing to do

    if _own_container_id() is not None and Path(_DOCKER_SOCKET).exists():
        # host-side, self-verifying, fail closed
        _mount_via_socket_helper(host_path or path)
    else:
        _mount_host_native(path)

    if container_bound:
        # Confirm rslave actually delivered the host mount into this container;
        # do not trust that it did.
        assert_memory_backed(path)


def main(argv: list[str] | None = None) -> int:
    # The key cache is bound into the dashboard via rslave; session
    # delivery is per-container and needs no boot-time provisioning.
    targets = [(KEYCACHE_MOUNT, True)]
    for path, bound in targets:
        try:
            provision(path, container_bound=bound, host_path=keycache_host_path())
        except (ProvisionError, MemoryClassError) as exc:
            print(f"ramfs-provision: FATAL for {path}: {exc}", flush=True)
            return 1
        print(f"ramfs-provision: ready {path} (ramfs)", flush=True)
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:] or None))
