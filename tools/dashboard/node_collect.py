"""Cruft collection on a dashboard node (auto-o0fuk): the hosts' collectors
(tools/fleet/hostsvc/collect.py) with the rules a node has, run in this
process's own namespace and recorded in Settings (autonomy.machine.collect-run).

A node's Docker builds session and node images (image_builder, deploy
publish-images) and keeps their dangling layers and build cache; SJC-2 filled
its disk with abandoned image builds (2026-11-30). That Docker is also the
person's own whose computer it is. Scheduled collection removes old untagged
images made for this installation and expired rollback tags on images it
manages, using the same lock as the image builder. Build cache is collected
only when somebody asks for its tier. Run folders are not collected here.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.graph.schemas.machine_collect import (
    MACHINE_COLLECT_SCHEMA_REVISION,
    MACHINE_COLLECT_SET_ID,
    RUN_KEEP_DAYS,
)

logger = logging.getLogger(__name__)

#: The rules a dashboard node has: Docker's. (Its images are kept by the rule's
#: own list: the session builder's base images are never removed.)
NODE_RULES = ("docker_own_dangling", "docker_old_rollbacks", "docker_build_cache", "docker_unused_images")
STORE = "machine"


class _Local:
    """Commands run where this process runs (the node's Docker is the
    dashboard's own)."""

    @staticmethod
    def run(argv, check=True):
        return subprocess.run(argv, capture_output=True, text=True, check=check, timeout=1800)


def collectors(*, write=None, clock=time.time):
    from agents.image_builder import image_store
    from tools.fleet.hostsvc import collect

    # The run lock (runs take turns) and since when an image is unused; the
    # record is in Settings.
    lock_dir = os.path.join(tempfile.gettempdir(), "autonomy-node-collect")
    return collect.Collectors(_Local(), state_dir=lock_dir, served=lambda: [],
                              recipes=lambda genesis: [], rules=NODE_RULES, prefix=[],
                              record=write or record, clock=clock,
                              image_store=lambda: image_store(clean_up=True), keep_images=release_images,
                              owns_rollback=owns_rollback)


def owns_rollback(repository: str) -> bool:
    """Recognize node images, Autonomy session images and locally built workspaces."""
    from agents.image_builder import builder_of
    from agents.workspace_settings import load_workspaces
    from tools.fleet.hostsvc.collect import OWN_IMAGES

    if repository in OWN_IMAGES or repository.startswith("autonomy/autonomy-"):
        return True
    return any(workspace.image == repository and builder_of(repository, workspace.graph_project)
               for workspace in load_workspaces().values())


def release_images() -> set[str]:
    """The digests of the installed release's images and of those of the one
    before it, which going back takes (install-published.sh writes both)."""
    from tools.data_paths import DATA_ROOT

    release = Path(DATA_ROOT) / "release"
    before = sorted((release / "history").glob("*.env"), key=lambda p: p.stat().st_mtime)[-1:]
    here = release / "installed.env"
    return {digest for path in [*before, *([here] if here.exists() else [])]
            for digest in re.findall(r"@(sha256:[0-9a-f]{64})", path.read_text(encoding="utf-8"))}


def _key(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d:%H%M%S")


def record(run: dict) -> None:
    """Keep one run in this machine's Settings, and drop days past retention."""
    from tools.graph import ops as graph_ops
    from tools.graph import settings_ops

    payload = {k: run.get(k) for k in ("trigger", "tiers", "finished_at", "freed", "items",
                                       "skipped", "errors")}
    graph_ops.upsert_by_key(MACHINE_COLLECT_SET_ID, MACHINE_COLLECT_SCHEMA_REVISION,
                            _key(run["at"]), payload, org=STORE, state="raw")
    cut = (datetime.fromtimestamp(run["at"], timezone.utc) - timedelta(days=RUN_KEEP_DAYS)).strftime("%Y-%m-%d")
    days = {m.key.split(":", 1)[0] for m in settings_ops.read_set(MACHINE_COLLECT_SET_ID, org=STORE).members}
    for day in sorted(d for d in days if d < cut):
        settings_ops.remove_settings_by_key_prefix(MACHINE_COLLECT_SET_ID, prefix=day, org=STORE)


def tick() -> None:
    """One run by itself; nothing is recorded of one that found nothing."""
    collectors(write=lambda run: record(run) if run["items"] or run["skipped"] or run["errors"] else None).run(
        ("safe",), trigger="schedule")


def runs(limit: int = 50) -> list[dict]:
    """This machine's recorded runs, newest first."""
    from tools.graph import settings_ops

    members = settings_ops.read_set(MACHINE_COLLECT_SET_ID, org=STORE).members
    out = []
    for m in members:
        day, hms = m.key.split(":", 1)
        out.append({"at": f"{day}T{hms[:2]}:{hms[2:4]}:{hms[4:]}Z", **dict(m.payload)})
    return sorted(out, key=lambda r: r["at"], reverse=True)[:limit]
