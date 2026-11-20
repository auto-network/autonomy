"""The name an uploaded file is stored under: one rule for the dashboard's
upload route (server._store_uploads) and the host service's upload into a
session VM (tools/fleet/hostsvc/runtime_api, auto-hcddq), so the two cannot
drift."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Callable


def upload_name(filename: str | None) -> str:
    """*filename*'s base name, every character but word characters, ``.``
    and ``-`` made ``_``, at most 200 characters; ``upload`` when nothing
    is left."""
    name = PurePosixPath(filename).name if filename else "upload"
    return re.sub(r"[^\w.\-]", "_", name)[:200] or "upload"


def unique_name(name: str, exists: Callable[[str], bool]) -> str:
    """*name*, or the first of ``<stem>_1<suffix>``, ``<stem>_2<suffix>``, ...
    for which *exists* is false."""
    stem, suffix = PurePosixPath(name).stem, PurePosixPath(name).suffix
    candidate, counter = name, 1
    while exists(candidate):
        candidate = f"{stem}_{counter}{suffix}"
        counter += 1
    return candidate
