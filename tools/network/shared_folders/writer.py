"""The writer's copy in Docker sessions (graph://0fba493b-78d v8, component 4).

Granted to a live session that holds the lease, at the working path the
launcher gave every declaring session: an empty directory
``<folder>/work/<session>``, bound into the session at ``<mount path>-work``
with mount propagation. On a grant the host mounts an overlay on it, and the
mount appears in the running container:

- **lower**: ``<folder>/lowers/<session>``, a hard-linked snapshot of the
  machine copy (directories plus hard links, no file data). The folder
  service changes the machine copy only by new file plus rename, or unlink,
  so the lower never changes while mounted.
- **upper** and overlay **work**: ``<folder>/writers/<session>/``. The first
  edit to a file copies that file up.

When the lease ends the working path is detached and the copy destroyed.

The overlay must be mounted in the Docker daemon's mount namespace, on the
daemon-frame path of the working directory, so that propagation carries it
into the session. A host-process node runs the mount itself (as root); a
containerized node runs it through the one-shot privileged ``nsenter``
helper it already uses for host mounts (``agents.secret_ramfs``).

Firecracker sessions (a ZFS clone exported over NFS) are not built yet.
"""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import paths as folder_paths

logger = logging.getLogger(__name__)

#: The session agent's uid in every current session image
#: (``agents.secret_ramfs.SESSION_SECRET_UID``): the overlay's root
#: directory is the upper's, so it is made the agent's.
SESSION_UID = 1000

#: Overlay options: nothing written to the lower, no index, no metacopy
#: (v8 component 4; tested on ext4 and tmpfs, kernel 6.6).
OVERLAY_OPTIONS = "index=off,metacopy=off,redirect_dir=off"


class WriterCopyError(RuntimeError):
    """The writer's copy could not be created, frozen or destroyed."""


@dataclass(frozen=True)
class CopyPaths:
    """One session's writer's copy, in the dashboard's frame."""

    target: Path        # <folder>/work/<session>: the mountpoint
    lower: Path         # <folder>/lowers/<session>
    writer: Path        # <folder>/writers/<session>
    root: Path          # <folder>

    @property
    def upper(self) -> Path:
        return self.writer / "upper"

    @property
    def overlay_work(self) -> Path:
        return self.writer / "work"


def copy_paths(org: str, folder_id: str, session: str, *, root: Path | None = None) -> CopyPaths:
    folder = folder_paths.folder_root(org, folder_id, root=root)
    return CopyPaths(
        target=folder_paths.session_work_path(org, folder_id, session, root=root),
        lower=folder_paths.lower_path(org, folder_id, session, root=root),
        writer=folder / "writers" / session,
        root=folder,
    )


# ── where the host's mount namespace is ─────────────────────────────────


class HostRuntime:
    """How this node reaches the Docker daemon's mount namespace.

    Every hook is injectable for tests. By default: whether the dashboard
    is a host process comes from ``agents.mount_plan``; a host-process node
    runs scripts directly, a containerized one through the privileged
    ``nsenter`` helper; paths translate with the launcher's daemon-frame
    resolver.
    """

    def __init__(self, *,
                 host_process: bool | None = None,
                 run_host_script: Callable[[str, str], None] | None = None,
                 daemon_frame: Callable[[Path], str | None] | None = None,
                 run_helper: Callable[[list[str], bytes], bytes] | None = None):
        self._host_process = host_process
        self._run_host_script = run_host_script
        self._daemon_frame = daemon_frame
        self._run_helper = run_helper

    @property
    def host_process(self) -> bool:
        if self._host_process is None:
            from agents import mount_plan
            self._host_process = bool(mount_plan.discover_topology().is_host_process)
        return self._host_process

    def daemon_path(self, node_path: Path) -> str:
        if self._daemon_frame is not None:
            found = self._daemon_frame(Path(node_path))
        elif self.host_process:
            found = str(node_path)
        else:
            from agents.workspace_manager import _daemon_frame_source
            found = _daemon_frame_source(Path(node_path))
        if not found:
            raise WriterCopyError(f"{node_path} has no path in the Docker daemon's frame")
        return found

    def in_host_ns(self, script: str, what: str) -> None:
        if self._run_host_script is not None:
            return self._run_host_script(script, what)
        if self.host_process:
            r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=90)
            if r.returncode != 0:
                raise WriterCopyError(f"{what} (rc={r.returncode}): {(r.stderr or r.stdout).strip()}")
            return None
        from agents import secret_ramfs
        try:
            secret_ramfs._run_in_host_mount_ns(script, what=what)
        except secret_ramfs.ProvisionError as exc:
            raise WriterCopyError(str(exc)) from exc
        return None

    def helper(self, extra_args: list[str], stdin: bytes) -> bytes:
        """Run ``python3 -m tools.network.shared_folders.snapshot_job`` in a
        one-shot container of this dashboard's own image, with its volumes,
        uid and code, plus *extra_args* (the writer's copy bind)."""
        if self._run_helper is not None:
            return self._run_helper(extra_args, stdin)
        from agents import secret_ramfs
        from agents.mount_plan import _own_container_id
        cid = _own_container_id()
        if cid is None:
            raise WriterCopyError("snapshot helper: own container id is unknown")
        image = secret_ramfs._own_image(cid)
        argv = ["docker", "run", "--rm", "-i", "--volumes-from", cid,
                "--user", f"{os.getuid()}:{os.getgid()}", "--network", "none",
                "--workdir", "/app", *extra_args,
                "--entrypoint", "python3", image,
                "-m", "tools.network.shared_folders.snapshot_job"]
        r = subprocess.run(argv, input=stdin, capture_output=True, timeout=6 * 3600)
        if not r.stdout:
            raise WriterCopyError(
                f"snapshot helper (rc={r.returncode}): {r.stderr.decode(errors='replace')[-800:]}")
        return r.stdout


def _q(path: str) -> str:
    return shlex.quote(path)


# ── the copy's lifecycle ─────────────────────────────────────────────────


class WriterCopies:
    """Create, freeze, thaw and destroy writers' copies on this machine."""

    def __init__(self, runtime: HostRuntime | None = None, *, root: Path | None = None,
                 link_tree: Callable[[Path, Path], None] | None = None):
        self.runtime = runtime or HostRuntime()
        self.root = root
        self._link_tree = link_tree or _link_tree

    def paths(self, org: str, folder_id: str, session: str) -> CopyPaths:
        return copy_paths(org, folder_id, session, root=self.root)

    def exists(self, org: str, folder_id: str, session: str) -> bool:
        return self.paths(org, folder_id, session).writer.exists()

    def sessions(self, org: str, folder_id: str) -> list[str]:
        """Sessions with a writer's copy of this folder on this machine."""
        writers = folder_paths.folder_root(org, folder_id, root=self.root) / "writers"
        try:
            return sorted(p.name for p in writers.iterdir() if p.is_dir())
        except FileNotFoundError:
            return []

    def create(self, org: str, folder_id: str, session: str) -> CopyPaths:
        """Hard-link the machine copy into a lower and mount the overlay on
        the session's working directory. The caller holds the folder
        service's lock, so the machine copy is not mid-apply."""
        p = self.paths(org, folder_id, session)
        if p.writer.exists() or p.lower.exists():
            self.destroy(org, folder_id, session)
        current = folder_paths.read_path(org, folder_id, root=self.root)
        current.mkdir(parents=True, exist_ok=True)
        p.target.mkdir(parents=True, exist_ok=True)
        p.upper.mkdir(parents=True)
        p.overlay_work.mkdir(parents=True)
        p.lower.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._link_tree(current, p.lower)
            rt = self.runtime
            target, lower = rt.daemon_path(p.target), rt.daemon_path(p.lower)
            upper, work = rt.daemon_path(p.upper), rt.daemon_path(p.overlay_work)
            options = f"lowerdir={lower},upperdir={upper},workdir={work},{OVERLAY_OPTIONS}"
            rt.in_host_ns(
                "set -e; "
                f"chown {SESSION_UID}:{SESSION_UID} {_q(upper)}; "
                f"mountpoint -q {_q(target)} && umount -l {_q(target)}; "
                f"mount -t overlay overlay -o {_q(options)} {_q(target)}; "
                f"mountpoint -q {_q(target)}",
                what=f"mount the writer's copy of {org}/{folder_id} for {session}",
            )
        except Exception:
            self._remove_quietly(p)
            raise
        return p

    def freeze(self, org: str, folder_id: str, session: str) -> None:
        """Read-only while a commit snapshots it, so it is read consistently."""
        self._remount(org, folder_id, session, "ro")

    def thaw(self, org: str, folder_id: str, session: str) -> None:
        self._remount(org, folder_id, session, "rw")

    def _remount(self, org: str, folder_id: str, session: str, mode: str) -> None:
        target = self.runtime.daemon_path(self.paths(org, folder_id, session).target)
        self.runtime.in_host_ns(
            f"set -e; mountpoint -q {_q(target)}; mount -o remount,{mode} {_q(target)}",
            what=f"remount the writer's copy of {org}/{folder_id} {mode}",
        )

    def destroy(self, org: str, folder_id: str, session: str) -> None:
        """Detach the working path (lazily if a file is open) and delete the
        copy: upper, overlay work and the hard-linked lower. Uncommitted
        changes are gone. Idempotent."""
        p = self.paths(org, folder_id, session)
        if not (p.writer.exists() or p.lower.exists()):
            return
        rt = self.runtime
        target = rt.daemon_path(p.target)
        doomed = [rt.daemon_path(x) for x in (p.writer, p.lower)]
        root = rt.daemon_path(p.root).rstrip("/") + "/"
        if any(not d.startswith(root) for d in doomed):
            raise WriterCopyError("writer's copy paths are outside the folder root")
        # The overlay's work directory holds a root-owned entry, so the
        # removal runs where the mount does, as root.
        rt.in_host_ns(
            f"if mountpoint -q {_q(target)}; then umount -l {_q(target)}; fi; "
            f"rm -rf {' '.join(_q(d) for d in doomed)}",
            what=f"destroy the writer's copy of {org}/{folder_id} for {session}",
        )

    def _remove_quietly(self, p: CopyPaths) -> None:
        try:
            self.destroy(*_parts(p))
        except Exception:
            logger.warning("cleaning up a failed writer's copy at %s failed", p.writer,
                           exc_info=True)

    # ── reading it for a commit ─────────────────────────────────────────

    def snapshot(self, org: str, folder_id: str, session: str, *, parent: str | None,
                 index_root: Path, out: Path):
        """The commit's snapshot of the session's copy (``snapshot_job``),
        run where the overlay is visible."""
        import json

        from . import snapshot_job

        p = self.paths(org, folder_id, session)
        if self.runtime.host_process:
            return snapshot_job.run(p.target, parent, index_root, out)
        request = json.dumps({"folder": "/writer", "parent": parent,
                              "index_root": str(index_root), "out": str(out)}).encode()
        bind = f"type=bind,src={self.runtime.daemon_path(p.target)},dst=/writer,readonly"
        raw = self.runtime.helper(["--mount", bind], request)
        try:
            body = json.loads(raw)
        except ValueError as exc:
            raise WriterCopyError(f"snapshot helper answered {raw[:200]!r}") from exc
        if "error" in body:
            raise WriterCopyError(f"snapshot failed: {body['error']}: {body.get('detail', '')}")
        return snapshot_job.SnapshotResult(**body)


def _parts(p: CopyPaths) -> tuple[str, str, str]:
    # <store>/<org>/<folder>/writers/<session>
    return p.root.parent.name, p.root.name, p.writer.name


def _link_tree(src: Path, dst: Path) -> None:
    """Directories plus hard links, no file data (``cp -al``)."""
    r = subprocess.run(["cp", "-al", "--", str(src), str(dst)],
                       capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise WriterCopyError(f"hard-linking the machine copy failed: {r.stderr.strip()}")
