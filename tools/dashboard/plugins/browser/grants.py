"""Values the browser capability holds for one agent session.

Operator ruling 2026-10-04 (graph://a4df6fcd-5f8, decision 5): the browser
plugin, not the agent, holds the sealed index of the sign-in store. The agent
session asks; the operator approves a ``vault_open`` with
``deliver_to: "browser"``; the release lands here, never in the session.

A held value is one 0600 file per (session, name) under the dashboard's ramfs
key cache, so a dashboard reload does not ask the operator again and nothing
reaches a disk. It ends with the session: the vault release sweeper deletes it
when the session is gone or ends (``vault_release_sweeper``), through
:func:`forget`.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

ROOT = Path(os.environ.get("AUTONOMY_KEYCACHE_MOUNT") or "/run/autonomy-keycache") / "browser-grants"
_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: A store's address is a digest in base64url: it may begin with either sign.
NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}$")


def _path(session: str, name: str) -> Path:
    for label, value, form in (("session", session, _COMPONENT), ("name", name, NAME)):
        if not isinstance(value, str) or not form.fullmatch(value):
            raise ValueError(f"unsafe {label} for a browser grant")
    return ROOT / session / name


def deliver(session: str, name: str, value: str) -> None:
    """Hold *value* for *session* (written 0600 in a 0700 directory)."""
    path = _path(session, name)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, value.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(temporary, path)


def held(session: str, name: str) -> str | None:
    """The held value, or None when this session holds none."""
    try:
        return _path(session, name).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def forget(session: str, name: str) -> None:
    try:
        _path(session, name).unlink()
    except FileNotFoundError:
        pass
    try:
        (ROOT / session).rmdir()
    except OSError:
        pass


def forget_session(session: str) -> None:
    if isinstance(session, str) and _COMPONENT.fullmatch(session):
        shutil.rmtree(ROOT / session, ignore_errors=True)
