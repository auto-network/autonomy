"""Release vault values to host processes that cannot open the vault.

The dashboard holds the vault key; a host cron job or a sidecar container
does not. Those processes read values the dashboard RELEASES into the host's
ramfs key cache (``/run/autonomy-keycache/<subdir>/``) -- the carrier the
serving connector's key already uses (link_serving_supervisor.
_release_serving_key). One value per file, 0600, temp-then-rename, refused
unless the directory is ramfs. A reboot empties it: until the vault is
unlocked again, those processes have nothing, which is the operator's ruling
("we don't need to be running backups if we're not live"). auto-5gdao.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

#: One release at a time per process: unlock, a hot-reload restore and a
#: config change can each start one, and two writers must not interleave.
RELEASE_LOCK = threading.Lock()


def keycache_dir() -> Path:
    from agents.secret_ramfs import KEYCACHE_MOUNT

    return Path(os.environ.get("AUTONOMY_KEYCACHE_MOUNT") or KEYCACHE_MOUNT)


def release_dir(subdir: str) -> Path:
    return keycache_dir() / subdir


def write_files(directory: Path, files: dict[str, bytes], *, memory_check=None) -> None:
    """Write each ``{name: bytes}`` into *directory* (0700), 0600 each, after
    proving the directory is ramfs. Raises on any failure; never logs a value."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if memory_check is None:
        from tools.network.storagekit.memory_cache import assert_memory_backed

        memory_check = assert_memory_backed
    memory_check(directory)          # ramfs only: never tmpfs, never disk
    for name, data in files.items():
        tmp = directory / f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp, flags, 0o600)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        os.replace(tmp, directory / name)


def clear_files(directory: Path, names) -> None:
    for name in names:
        try:
            (directory / name).unlink()
        except FileNotFoundError:
            pass


def read_file(directory: Path, name: str) -> str:
    """A released value, or "" when it has not been released."""
    try:
        return (directory / name).read_text().strip()
    except OSError:
        return ""


#: Host cron jobs that read audited vault values: keycache subdir ->
#: {audited vault key: released file name}. Released on every vault unlock
#: (unlock_routes._schedule_vault_releases).
JOB_RELEASES: dict[str, dict[str, str]] = {
    # American Retirement Plan daily view counts: a Cloudflare token limited
    # to Account Analytics Read, read by the operator's crontab collector.
    "ara-analytics": {"cloudflare.auto.network.analytics": "cloudflare-analytics-token"},
}


def release_audited(subdir: str, vault_files: dict[str, str], *,
                    directory: Path | None = None, memory_check=None,
                    log_name: str = __name__) -> str:
    """Release audited vault values into ``<keycache>/<subdir>/``; the status
    (``ok``, ``vault-cold`` -- released files kept --, ``unsealed`` --
    cleared --, or ``release-failed``). Never raises; never logs a value.
    Decrypts: call off the event loop."""
    from tools.graph import settings_ops
    from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

    directory = release_dir(subdir) if directory is None else directory
    with RELEASE_LOCK:
        try:
            if not settings_ops.personal_delegate_audited_is_warm():
                return "vault-cold"
            files: dict[str, bytes] = {}
            for key, name in vault_files.items():
                row = settings_ops.read_set_key(VAULT_AUDITED_SET_ID, key,
                                                org=None, peers=[])
                if row is not None and row.get("vault_error") is not None:
                    return "vault-cold"
                value = (((row or {}).get("payload") or {}).get("value") or "").strip()
                if not value:
                    clear_files(directory, vault_files.values())
                    return "unsealed"
                files[name] = value.encode("utf-8")
            write_files(directory, files, memory_check=memory_check)
            return "ok"
        except Exception:
            import logging

            logging.getLogger(log_name).exception("%s: credential release failed", subdir)
            return "release-failed"


def release_jobs() -> None:
    """Release every JOB_RELEASES entry. Never raises."""
    for subdir, vault_files in JOB_RELEASES.items():
        release_audited(subdir, vault_files)
