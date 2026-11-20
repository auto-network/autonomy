"""Stable repository identity and per-node timing aggregation."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


#: Repositories an orphan clone may belong to: the session's own checkout.
#: A clone with no remote that shares this checkout's root commit is the
#: same project, so its runs join the same history.
HOME_REPOSITORIES = (Path("/workspace/repo"),)


def _git(repo: Path, *args: str, timeout: float = 5) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _remote_identity(remote: str) -> str:
    if "://" in remote:
        parsed = urlsplit(remote)
        host = (parsed.hostname or "").lower()
        path = parsed.path.strip("/")
        identity = f"{host}/{path}" if host else path
    elif ":" in remote:
        host_part, path = remote.split(":", 1)
        identity = f"{host_part.rsplit('@', 1)[-1].lower()}/{path.strip('/')}"
    else:
        identity = remote
    return identity.removesuffix(".git")[:1000]


def _root_commit(repo: Path) -> str:
    roots = _git(repo, "rev-list", "--max-parents=0", "HEAD", timeout=10).split()
    return sorted(roots)[0] if roots else ""


def repository_identity(repo: Path, *, _depth: int = 0) -> str:
    """Return a stable, credential-free identity shared by worktrees and clones.

    A worktree shares its repository's ``origin``. A clone of a local
    checkout (``git clone /workspace/repo /tmp/master-check``) has that path
    as its origin, so the path is followed to the identity it resolves to. A
    clone with no remote at all (an ``init`` + bundle fetch) is matched to
    the session's checkout by root commit, else named by its root commit, so
    review and master clones never scatter history across per-directory
    names such as ``local:master-check``.
    """
    remote = _git(repo, "config", "--get", "remote.origin.url", timeout=2)
    if remote:
        local = Path(remote.removeprefix("file://"))
        if _depth < 3 and "://" not in remote.removeprefix("file://") and local.is_dir():
            if local.resolve() != repo.resolve():
                return repository_identity(local, _depth=_depth + 1)
        return _remote_identity(remote)
    root = _root_commit(repo)
    if not root:
        return f"local:{repo.name}"
    if _depth == 0:
        for home in HOME_REPOSITORIES:
            try:
                if not home.is_dir() or home.resolve() == repo.resolve():
                    continue
            except OSError:
                continue
            if _root_commit(home) == root:
                return repository_identity(home, _depth=_depth + 1)
    return f"root:{root[:16]}"


def aggregate_test_durations(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sum setup/call/teardown reports into one observation per test node."""
    reports: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        if event.get("kind") != "report":
            continue
        nodeid = str(event.get("nodeid") or "")
        phase = str(event.get("phase") or "")
        if nodeid and phase in {"setup", "call", "teardown"}:
            reports[(nodeid, phase)] = event

    by_node: dict[str, list[dict[str, Any]]] = {}
    for (nodeid, _phase), report in reports.items():
        by_node.setdefault(nodeid, []).append(report)
    observations: list[dict[str, Any]] = []
    for nodeid, node_reports in sorted(by_node.items()):
        outcomes = {str(report.get("outcome") or "") for report in node_reports}
        phases = {str(report.get("phase") or "") for report in node_reports}
        if "failed" in outcomes:
            outcome = "failed" if any(
                report.get("phase") == "call" and report.get("outcome") == "failed"
                for report in node_reports
            ) else "error"
        elif "call" not in phases or "skipped" in outcomes:
            outcome = "skipped"
        else:
            outcome = "passed"
        duration = sum(
            max(0.0, float(report.get("duration") or 0.0))
            for report in node_reports
        )
        observations.append(
            {"nodeid": nodeid, "duration_seconds": duration, "outcome": outcome}
        )
    return observations


def format_estimate(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    if seconds < 3600:
        return f"{seconds / 60:.1f}m"
    return f"{seconds / 3600:.1f}h"
