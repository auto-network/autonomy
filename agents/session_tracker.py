"""The bead tracker a session gets: a folder made for it, never the original.

A tracker's own folder (``.beads`` and ``.beads/orgs/<org>``) names the database
and holds the password, and the dashboard and the dispatcher go by it. So it
isn't given to a session: the session gets a folder of its organization's
outside of it, with those three files written anew at each start. What it writes
there is read by nobody but its organization's sessions.

An organization without a tracker gets an empty one, never another's or the
shared one: its ``bd`` then asks the dashboard (tools/beads/bd).
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import stat
from pathlib import Path

logger = logging.getLogger(__name__)

FOLDER = "trackers-of-sessions"
#: Only the password's is closed. Were the others not readable in a session, its
#: bd would ask the dashboard without a word.
FILES = {"metadata.json": 0o644, "config.yaml": 0o644, "credentials.env": 0o600}
_ORG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}")
_MOST = 1 << 20


def server_env() -> list[str]:
    """``-e`` args with the tracker server's place for a session in the
    dashboard's own network: the one the dashboard itself uses there
    (docker-compose.yml). The port goes with the host: a tracker's config.yaml
    names the place as the computer reaches it, or none, and bd then dials 0."""
    host = os.environ.get("BEADS_DOLT_SERVER_HOST") or "dolt"
    port = os.environ.get("BEADS_DOLT_SERVER_PORT") or "3306"
    return ["-e", f"BEADS_DOLT_SERVER_HOST={host}", "-e", f"BEADS_DOLT_SERVER_PORT={port}"]


def original(org: str | None, beads_root: Path) -> Path | None:
    """The tracker that is *org*'s, made if it has none yet; None without one."""
    if org:
        own = beads_root / "orgs" / str(org)
        if (own / "metadata.json").is_file():
            return own
        try:
            from tools.beads_provision import ensure_org_beads_dir
            return Path(ensure_org_beads_dir(str(org), orgs_root=beads_root / "orgs"))
        except Exception as exc:  # noqa: BLE001 -- a session starts without one, too
            logger.warning("beads: org %r has no tracker here and none could be made (%s)", org, exc)
    from tools.dashboard.beads_home import uses_the_shared_one
    return beads_root if uses_the_shared_one(org) else None


def folder(org: str | None, *, beads_root: Path, data_root: Path) -> Path:
    """The folder a session of *org* gets, as its tracker is now."""
    if org and not _ORG.fullmatch(str(org)):
        raise ValueError(f"no organization is called {org!r}")
    given = data_root / FOLDER / (f"org-{org}" if org else "no-org")
    given.mkdir(parents=True, exist_ok=True)
    given.chmod(0o700)                                      # bd warns at every call of any other
    source = original(org, beads_root)
    for name, mode in FILES.items():
        try:
            _put(given, name, None if source is None else _read(source / name), mode)
        except OSError as exc:
            logger.warning("beads: %s of the sessions of %r could not be written: %s", name, org, exc)
    # A mask lies on it (build_mount_plan). Left to Docker, two first starts at
    # once both make it, and one ends in "file exists" (seen 2026-12-24).
    try:
        os.close(os.open(given / ".beads-credential-key", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        pass
    return given


def _read(file: Path) -> bytes | None:
    """A file of a tracker, None when there is none. No link is followed."""
    try:
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with open(fd, "rb") as opened:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{file} is no file")
        return opened.read(_MOST)


def _put(given: Path, name: str, content: bytes | None, mode: int) -> None:
    """*content* as *name*, whatever a session left in its place."""
    if content is None:
        (given / name).unlink(missing_ok=True)
        return
    beside = given / f".{name}.{secrets.token_hex(8)}"
    try:
        with open(os.open(beside, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "wb") as f:
            f.write(content)
            os.fchmod(f.fileno(), mode)
        os.replace(beside, given / name)
    finally:
        beside.unlink(missing_ok=True)
