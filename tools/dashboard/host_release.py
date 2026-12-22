"""Release vault values to host processes that cannot open the vault.

The dashboard holds the vault key; a host cron job or a sidecar container
does not. Those processes read values the dashboard RELEASES into the host's
ramfs key cache (``/run/autonomy-keycache/<subdir>/``) -- the carrier the
serving connector's key already uses (link_serving_supervisor.
_release_serving_key). One value per file, 0600, temp-then-rename, refused
unless the directory is ramfs. A reboot empties it: until the vault is
unlocked again, those processes have nothing, which is the operator's ruling
("we don't need to be running backups if we're not live"). auto-5gdao.

Which values are released is data: one ``autonomy.host.release`` row per file
(tools/graph/schemas/host_release.py). Every vault unlock releases every row
(unlock_routes._schedule_vault_releases). How to use it: graph://be70e2c8-078.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from pathlib import Path

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

logger = logging.getLogger(__name__)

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


#: Release statuses. ``no-rows``: nothing is declared for the subdirectory.
#: ``not-released``: declared, and no release has run since (the next vault
#: unlock runs one).
STATUS_OK = "ok"
STATUS_VAULT_COLD = "vault-cold"
STATUS_UNSEALED = "unsealed"
STATUS_RELEASE_FAILED = "release-failed"
STATUS_NO_ROWS = "no-rows"
STATUS_NOT_RELEASED = "not-released"

#: The last release of each subdirectory by this process: {status, detail, at,
#: files}. A fact about this process's own work, so it is not stored.
_LAST: dict[str, dict] = {}


def release_rows() -> list[dict]:
    """Every ``autonomy.host.release`` row: {subdir, file, vault_key, purpose},
    ordered by key. Read from the operator's own store alone."""
    from tools.graph import settings_ops
    from tools.graph.schemas.host_release import HOST_RELEASE_SET_ID, parse_key

    rows = []
    for member in settings_ops.read_owned_set(HOST_RELEASE_SET_ID, org="personal").members:
        subdir, name = parse_key(member.key)
        rows.append({"subdir": subdir, "file": name,
                     "vault_key": member.payload["vault_key"],
                     "purpose": member.payload["purpose"]})
    return sorted(rows, key=lambda r: (r["subdir"], r["file"]))


def _groups(rows: list[dict]) -> dict[str, dict[str, str]]:
    groups: dict[str, dict[str, str]] = {}
    for row in rows:
        groups.setdefault(row["subdir"], {})[row["file"]] = row["vault_key"]
    return groups


def release_audited(subdir: str, files: dict[str, str], *,
                    directory: Path | None = None, memory_check=None) -> str:
    """Release audited vault values into ``<keycache>/<subdir>/``, *files*
    being {file name: audited vault key}; the status (``ok``, ``vault-cold``
    -- released files kept --, ``unsealed`` -- cleared --, or
    ``release-failed``). All or nothing: one unsealed value clears the set.
    Never raises; never logs a value. Decrypts: call off the event loop."""
    from tools.graph import settings_ops
    from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

    directory = release_dir(subdir) if directory is None else directory

    def release() -> tuple[str, str]:
        if not settings_ops.personal_delegate_audited_is_warm():
            return STATUS_VAULT_COLD, ""
        values: dict[str, bytes] = {}
        for name, key in files.items():
            row = settings_ops.read_set_key(VAULT_AUDITED_SET_ID, key,
                                            org=None, peers=[])
            if row is not None and row.get("vault_error") is not None:
                return STATUS_VAULT_COLD, f"{key} could not be opened"
            value = (((row or {}).get("payload") or {}).get("value") or "").strip()
            if not value:
                clear_files(directory, files)
                return STATUS_UNSEALED, f"{key} is not in the audited vault"
            values[name] = value.encode("utf-8")
        write_files(directory, values, memory_check=memory_check)
        return STATUS_OK, ""

    with RELEASE_LOCK:
        try:
            status, detail = release()
        except Exception as exc:
            logger.exception("%s: credential release failed", subdir)
            status, detail = STATUS_RELEASE_FAILED, type(exc).__name__
        _LAST[subdir] = {"status": status, "detail": detail, "at": time.time(),
                         "files": dict(files)}
    return status


def release_all() -> None:
    """Release every ``autonomy.host.release`` row, one subdirectory at a
    time. Never raises. Decrypts: call off the event loop."""
    try:
        groups = _groups(release_rows())
    except Exception:
        logger.exception("host release rows could not be read")
        return
    for subdir, files in groups.items():
        release_audited(subdir, files)


def release_subdir(subdir: str) -> str:
    """Release the rows of one subdirectory now; the status (``no-rows`` when
    none is declared). Decrypts: call off the event loop."""
    files = _groups(release_rows()).get(subdir)
    return release_audited(subdir, files) if files else STATUS_NO_ROWS


def _row_status(row: dict) -> dict:
    from tools.graph import settings_ops

    last = _LAST.get(row["subdir"])
    if last is not None and last["files"].get(row["file"]) == row["vault_key"]:
        return {k: last[k] for k in ("status", "detail", "at")}
    # No release by this process covers the row as it now reads.
    warm = settings_ops.personal_delegate_audited_is_warm()
    return {"status": STATUS_NOT_RELEASED if warm else STATUS_VAULT_COLD,
            "detail": "", "at": None}


def release_status() -> list[dict]:
    """Every row with its status, the released path and whether the file is
    there now. Names only, never a value; decrypts nothing."""
    out = []
    for row in release_rows():
        path = release_dir(row["subdir"]) / row["file"]
        out.append({**row, "path": str(path), "present": path.is_file(),
                    **_row_status(row)})
    return out


def subdir_status(subdir: str) -> str:
    """One status for a subdirectory: the first of its rows that is not
    ``ok``, or ``no-rows``."""
    statuses = [_row_status(r)["status"] for r in release_rows() if r["subdir"] == subdir]
    if not statuses:
        return STATUS_NO_ROWS
    return next((s for s in statuses if s != STATUS_OK), STATUS_OK)


async def get_host_releases(request: Request) -> JSONResponse:
    """GET /api/host-releases: every release row and its status on this
    machine (``graph host-release``). Operator authority: the rows name the
    operator's own vault keys."""
    from tools.dashboard.api_auth import principal_from_request

    if not principal_from_request(request).global_authority:
        return JSONResponse({"error": "host releases require operator authority"},
                            status_code=403)
    return JSONResponse({"releases": await asyncio.to_thread(release_status)})


ROUTES = [Route("/api/host-releases", get_host_releases, methods=["GET"])]
