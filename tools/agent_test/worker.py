"""Detached Stage-1 run supervisor for Agent Test."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .environment import is_ancestor, project_config
from .lease_client import (
    dashboard_base,
    duration_request,
    error_request,
    lease_request,
    run_result_request,
    progress_request,
    telemetry_request,
)

DEFAULT_COORDINATOR_UNAVAILABLE_SECONDS = 90.0
HANG_MINIMUM_SECONDS = 120.0
HANG_MULTIPLIER = 3.0
HANG_UNKNOWN_SECONDS = 600.0
from .store import atomic_write_json, read_json, update_manifest, utc_now
from .timing import aggregate_test_durations
from .verdicts import KNOWN_VERDICTS, classify_failures, summary_line


_stop_requested = False


def _handle_stop(_signum, _frame) -> None:
    global _stop_requested
    _stop_requested = True


def _acquire_machine_lease(directory: Path, manifest: dict[str, Any]) -> tuple[str | None, str | None]:
    mode = os.environ.get("AGENT_TEST_MACHINE_LEASE", "auto")
    session = os.environ.get("AUTONOMY_SESSION", "").strip()
    if mode == "none" or not session:
        update_manifest(directory, {"machine_lease": {"state": "not_requested"}})
        return None, None
    run_id = str(manifest["run_id"])
    lease_id = f"{session}:{run_id}"
    resources = manifest.get("resources") or {"tests": 1}
    estimate = manifest.get("duration_estimate") or {}
    queue_reported = False
    coordinator_error_reported = False
    coordinator_unavailable_since: float | None = None
    while not _stop_requested:
        result = lease_request(
            "acquire",
            lease_id=lease_id,
            session=session,
            run_id=run_id,
            resources=resources,
            repository=str(manifest.get("repository") or "unknown"),
            selectors=[str(value) for value in manifest.get("selectors") or []][:5],
            selector_count=len(manifest.get("selectors") or []),
            estimated_seconds=estimate.get("estimated_seconds"),
            estimated_low_seconds=estimate.get("estimated_low_seconds"),
            estimated_high_seconds=estimate.get("estimated_high_seconds"),
            unknown_selector_count=len(estimate.get("unknown_selectors") or []),
            uncertain_selector_count=len(set(
                (estimate.get("unknown_selectors") or [])
                + (estimate.get("open_ended_selectors") or [])
            )),
        )
        if result.get("ok") and result.get("state") == "granted":
            update_manifest(
                directory,
                {
                    "machine_lease": {
                        "state": "granted",
                        "lease_id": lease_id,
                        "resources": resources,
                        "expires_at": result.get("expires_at"),
                    }
                },
            )
            return lease_id, None
        if result.get("ok") and result.get("state") == "queued":
            if not queue_reported:
                telemetry_request(event="capacity_queued")
                queue_reported = True
            update_manifest(
                directory,
                {
                    "status": "queued",
                    "machine_lease": {
                        "state": "queued",
                        "lease_id": lease_id,
                        "resources": resources,
                        "unavailable": result.get("unavailable"),
                        "queue_position": result.get("queue_position"),
                        "queue_depth": result.get("queue_depth"),
                        "estimated_wait_seconds": result.get("estimated_wait_seconds"),
                        "estimated_wait_low_seconds": result.get("estimated_wait_low_seconds"),
                        "estimated_wait_high_seconds": result.get("estimated_wait_high_seconds"),
                    },
                },
            )
            time.sleep(2)
            continue
        if result.get("unavailable") and mode == "auto":
            if coordinator_unavailable_since is None:
                coordinator_unavailable_since = time.time()
            if not coordinator_error_reported:
                error_request(
                    "admission",
                    "coordinator_unavailable",
                    str(result.get("error") or "dashboard unavailable"),
                    run_id=run_id,
                )
                coordinator_error_reported = True
            if time.time() - coordinator_unavailable_since >= DEFAULT_COORDINATOR_UNAVAILABLE_SECONDS:
                detail = str(result.get("error") or "machine capacity coordinator unavailable")
                error_request("admission", "coordinator_timeout", detail, run_id=run_id)
                update_manifest(
                    directory,
                    {
                        "status": "error",
                        "machine_lease": {
                            "state": "coordinator_unavailable",
                            "lease_id": lease_id,
                            "resources": resources,
                            "reason": detail,
                        },
                        "error": "machine capacity coordinator unavailable; admission stopped",
                    },
                )
                return None, detail
            update_manifest(
                directory,
                {
                    "status": "queued",
                    "machine_lease": {
                        "state": "coordinator_unavailable",
                        "lease_id": lease_id,
                        "resources": resources,
                        "reason": result.get("error", "dashboard unavailable"),
                    },
                },
            )
            time.sleep(2)
            continue
        detail = str(result.get("error") or "machine capacity request failed")
        error_request("admission", "capacity_request", detail, run_id=run_id)
        return None, detail
    # A queued request has no granted lease_id to release in run()'s finally
    # block, so explicitly remove its pending ledger row on cancellation.
    lease_request("release", lease_id=lease_id)
    return None, "stopped while waiting for machine capacity"


def _read_events(events_dir: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for path in sorted(events_dir.glob("events-*.ndjson")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                events.append(value)
    return events


def _progress(events: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Return terminal node count, collected total, and bounded percentage."""
    collected: set[str] = set()
    terminal: set[str] = set()
    for event in events:
        if event.get("kind") == "collection":
            collected.update(str(node) for node in event.get("nodes") or [])
        elif event.get("kind") == "report" and (
            event.get("phase") == "call"
            or (event.get("phase") == "setup" and event.get("outcome") == "failed")
        ):
            nodeid = str(event.get("nodeid") or "")
            if nodeid and event.get("outcome") in {"passed", "failed", "skipped"}:
                terminal.add(nodeid)
    total = max(len(collected), len(terminal))
    percent = int((len(terminal) * 100) / total) if total else 0
    return len(terminal), total, percent


def _execution_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Describe unfinished nodes and the last node pytest touched.

    A live worker can be perfectly healthy while its process remains alive, so
    process liveness alone is not a useful hang signal.  The structured report
    stream gives us a bounded state machine: a node with setup/call activity but
    no terminal call report is the best current suspect.
    """
    collected: set[str] = set()
    terminal: set[str] = set()
    latest: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("kind") == "collection":
            collected.update(str(node) for node in event.get("nodes") or [])
        elif event.get("kind") == "report":
            nodeid = str(event.get("nodeid") or "")
            if not nodeid:
                continue
            latest[nodeid] = event
            if (
                event.get("outcome") in {"passed", "failed", "skipped"}
                and (
                    event.get("phase") == "call"
                    or (event.get("phase") == "setup" and event.get("outcome") == "failed")
                )
            ):
                terminal.add(nodeid)
    total = max(len(collected), len(terminal))
    unfinished = sorted((collected - terminal) or set())
    active = [
        nodeid for nodeid, event in latest.items()
        if nodeid in unfinished and event.get("phase") in {"setup", "call", "teardown"}
    ]
    return {
        "collected": collected,
        "terminal": terminal,
        "total": total,
        "unfinished": unfinished,
        "active": active,
        "current_nodeid": active[-1] if active else (unfinished[0] if unfinished else ""),
    }


def _hang_threshold(nodeid: str, estimates: dict[str, dict[str, Any]]) -> tuple[float, str]:
    """Return an adaptive no-advancement threshold and its evidence label."""
    estimate = estimates.get(nodeid) if nodeid else None
    if estimate:
        expected = max(
            float(estimate.get("maximum_seconds") or 0),
            float(estimate.get("median_seconds") or 0),
        )
        return max(HANG_MINIMUM_SECONDS, expected * HANG_MULTIPLIER), "retained node history"
    return HANG_UNKNOWN_SECONDS, "no retained history for the active node"


def _summarize(events: list[dict[str, Any]]) -> tuple[dict[str, int], list[dict[str, Any]]]:
    reports: dict[tuple[str, str], dict[str, Any]] = {}
    collected: set[str] = set()
    for event in events:
        if event.get("kind") == "collection":
            collected.update(event.get("nodes") or [])
        elif event.get("kind") == "report":
            key = (str(event.get("nodeid", "")), str(event.get("phase", "")))
            reports[key] = event

    failures: list[dict[str, Any]] = []
    passed: set[str] = set()
    skipped: set[str] = set()
    for (nodeid, phase), report in reports.items():
        outcome = report.get("outcome")
        if outcome == "failed":
            longrepr = str(report.get("longrepr") or "")
            message = next(
                (line.strip() for line in reversed(longrepr.splitlines()) if line.strip()),
                "pytest failure",
            )
            failures.append(
                {
                    "nodeid": nodeid,
                    "phase": phase,
                    "message": message[:500],
                    "traceback": longrepr,
                    "stdout": report.get("stdout") or "",
                    "stderr": report.get("stderr") or "",
                }
            )
        elif phase == "call" and outcome == "passed":
            passed.add(nodeid)
        elif outcome == "skipped":
            skipped.add(nodeid)

    failures.sort(key=lambda item: (item["nodeid"], item["phase"]))
    summary = {
        "collected": len(collected),
        "passed": len(passed),
        "failed": sum(1 for item in failures if item["phase"] == "call"),
        "errors": sum(1 for item in failures if item["phase"] != "call"),
        "skipped": len(skipped - passed),
    }
    return summary, failures


def _collection(events: list[dict[str, Any]]) -> list[str]:
    nodes: set[str] = set()
    for event in events:
        if event.get("kind") == "collection":
            nodes.update(str(node) for node in event.get("nodes") or [])
    return sorted(nodes)


def _coverage(events: list[dict[str, Any]]) -> dict[str, Any]:
    tests: dict[str, dict[str, list[int]]] = {}
    files: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("kind") != "line_coverage":
            continue
        nodeid = str(event.get("nodeid") or "")
        event_files = event.get("files") or {}
        if not nodeid or not isinstance(event_files, dict):
            continue
        tests[nodeid] = {}
        for name, raw_lines in event_files.items():
            lines = sorted({int(value) for value in raw_lines if isinstance(value, int)})
            tests[nodeid][str(name)] = lines
            record = files.setdefault(str(name), {"lines": set(), "tests": set()})
            record["lines"].update(lines)
            record["tests"].add(nodeid)
    serialized_files = {
        name: {"lines": sorted(value["lines"]), "tests": sorted(value["tests"])}
        for name, value in sorted(files.items())
    }
    return {"files": serialized_files, "tests": tests}


def _quarantine_nodes(repo: Path) -> set[str]:
    configured = project_config(repo).get("quarantine")
    candidates = []
    if isinstance(configured, str) and configured.strip():
        candidates.append(repo / configured)
    candidates.extend(sorted((repo / "tests").glob("quarantine_baseline_*.txt")))
    for path in candidates:
        try:
            return {
                line.strip()
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            }
        except OSError:
            continue
    return set()


def _classify_failures(directory: Path, repo: Path, failures: list[dict[str, Any]]) -> dict[str, int]:
    known: set[str] = set()
    baseline = read_json(directory.parent.parent / "baseline.json", {})
    if isinstance(baseline, dict):
        known.update(str(value) for value in baseline.get("failures") or [])
    for path in (directory.parent).glob("*/failures.json"):
        if path.parent == directory:
            continue
        previous = read_json(path, [])
        if isinstance(previous, list):
            known.update(str(item.get("nodeid")) for item in previous if item.get("nodeid"))
    quarantine = _quarantine_nodes(repo)
    counts = {"new_failures": 0, "known_failures": 0, "quarantined_failures": 0}
    for failure in failures:
        nodeid = str(failure.get("nodeid") or "")
        base = nodeid.split("[")[0]
        if nodeid in quarantine or base in quarantine:
            classification = "quarantined"
        elif nodeid in known:
            classification = "known"
        else:
            classification = "new"
        failure["classification"] = classification
        counts[f"{classification}_failures"] += 1
    return counts


MAX_HISTORY_NODES = 200
MAX_NOTIFIED_VERDICTS = 5


def _run_context(manifest: dict[str, Any]) -> dict[str, Any]:
    git = manifest.get("git") if isinstance(manifest.get("git"), dict) else {}
    return {
        "session": os.environ.get("AUTONOMY_SESSION", "local")[:200],
        "commit": str(git.get("commit") or ""),
        "base_commit": str(git.get("base_commit") or ""),
        "base_ref": str(git.get("base_ref") or ""),
        "base_tip": str(git.get("base_tip") or ""),
        "dirty": git.get("dirty") is not False,
    }


def _history_verdicts(
    repo: Path,
    manifest: dict[str, Any],
    failures: list[dict[str, Any]],
    summary: dict[str, int],
) -> dict[str, Any]:
    """Classify each failure against organization history (see verdicts.py)
    and fold the verdicts into the new/known counts. Best effort: without
    the dashboard the local classification stands."""
    nodeids = list(dict.fromkeys(
        str(failure.get("nodeid") or "") for failure in failures if failure.get("nodeid")
    ))[:MAX_HISTORY_NODES]
    if not nodeids:
        return {"state": "no_failures"}
    result = duration_request(
        "failure_history",
        repository=str(manifest.get("repository") or repo.name),
        nodeids=nodeids,
        exclude_run_id=str(manifest.get("run_id") or ""),
    )
    if not result.get("ok") or not isinstance(result.get("nodes"), dict):
        return {"state": "unavailable", "detail": str(result.get("error") or "")[:500]}
    counts = classify_failures(
        failures,
        result["nodes"],
        _run_context(manifest),
        lambda ancestor, descendant: is_ancestor(repo, ancestor, descendant),
    )
    for failure in failures:
        verdict = (failure.get("history") or {}).get("verdict")
        if failure.get("classification") == "new" and verdict in KNOWN_VERDICTS:
            failure["classification"] = "known"
            summary["new_failures"] -= 1
            summary["known_failures"] += 1
    return {"state": "classified", "verdicts": counts}


def _verdict_lines(failures: list[dict[str, Any]]) -> str:
    classified = [failure for failure in failures if failure.get("history")]
    if not classified:
        return ""
    order = {"yours": 0, "behind": 1, "last_passed": 2, "no_history": 3,
             "failing_elsewhere": 4, "flaky": 5, "fails_on_master": 6}
    classified.sort(key=lambda failure: order.get(failure["history"]["verdict"], 9))
    counts: dict[str, int] = {}
    for failure in classified:
        counts[failure["history"]["verdict"]] = counts.get(failure["history"]["verdict"], 0) + 1
    lines = [f"History: {summary_line(counts)}."]
    for failure in classified[:MAX_NOTIFIED_VERDICTS]:
        nodeid = str(failure.get("nodeid") or "")
        if len(nodeid) > 160:
            nodeid = "…" + nodeid[-159:]
        lines.append(f"- {nodeid}: {failure['history']['text']}")
    if len(classified) > MAX_NOTIFIED_VERDICTS:
        lines.append(f"- {len(classified) - MAX_NOTIFIED_VERDICTS} more in `agent-test failures`.")
    lines.append(
        "This history is the master check: do not re-run these on master or in a clone. "
        "Fix every failure, known or not."
    )
    return "\n".join(lines)


def _notification_text(
    run_id: str,
    status: str,
    summary: dict[str, int],
    duration: float,
    failures: list[dict[str, Any]] | None = None,
) -> str:
    if status == "collected":
        return (
            f"Agent Test {run_id} collected {summary['collected']} test nodes in {duration:.1f}s. "
            f"Inspect them with `agent-test inventory {run_id}`."
        )
    if status == "passed":
        return (
            f"Agent Test {run_id} passed: {summary['passed']} passed in {duration:.1f}s. "
            "Temporary evidence is available; no verification rerun is needed."
        )
    if status == "failed":
        total = summary["failed"] + summary["errors"]
        text = (
            f"Agent Test {run_id} failed: {total} failure(s), {summary['passed']} passed "
            f"in {duration:.1f}s. Full traces are available temporarily. Next: "
            f"`agent-test failures {run_id}`. Do not rerun unchanged."
        )
        verdicts = _verdict_lines(failures or [])
        return f"{text}\n{verdicts}" if verdicts else text
    return (
        f"Agent Test {run_id} ended with status {status}; no passing result was recorded. "
        f"Inspect with `agent-test show {run_id}`."
    )


def _dashboard_notify(session: str, run_id: str, status: str, text: str) -> tuple[bool, str]:
    base = dashboard_base()
    payload = json.dumps(
        {
            "tmux_session": session,
            "notification_id": f"agent-test:{run_id}",
            "kind": "agent-test",
            "status": status,
            "summary": text,
        }
    ).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("CROSSTALK_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{base}/api/session/notify",
        data=payload,
        headers=headers,
        method="POST",
    )
    context = ssl._create_unverified_context() if base.startswith("https://") else None
    try:
        with urllib.request.urlopen(request, timeout=10, context=context) as response:
            body = response.read().decode(errors="replace")
            return response.status < 300, body[:1000]
    except (OSError, urllib.error.URLError) as exc:
        return False, str(exc)[:1000]


def _notify(directory: Path, manifest: dict[str, Any], text: str) -> None:
    mode = str(manifest.get("notify") or "auto")
    session = os.environ.get("AUTONOMY_SESSION", "").strip()
    if mode == "none":
        update_manifest(directory, {"notification": {"state": "not_requested", "text": text}})
        return
    if mode == "auto" and session:
        delivered, detail = _dashboard_notify(
            session,
            str(manifest["run_id"]),
            str(manifest.get("status") or "complete"),
            text,
        )
        if delivered:
            update_manifest(
                directory,
                {"notification": {"state": "delivered", "transport": "dashboard", "text": text, "detail": detail}},
            )
            return
    auto_available = bool(session and os.environ.get("CROSSTALK_TOKEN") and shutil.which("graph"))
    if mode == "auto" and not auto_available:
        update_manifest(directory, {"notification": {"state": "unavailable", "text": text}})
        return
    if not session or not shutil.which("graph"):
        update_manifest(directory, {"notification": {"state": "unavailable", "text": text}})
        return
    try:
        result = subprocess.run(
            ["graph", "crosstalk", "send", session, text],
            capture_output=True,
            text=True,
            timeout=30,
        )
        state = "delivered" if result.returncode == 0 else "failed"
        detail = (result.stderr or result.stdout).strip()[:1000]
    except (OSError, subprocess.SubprocessError) as exc:
        state = "failed"
        detail = str(exc)
    update_manifest(
        directory,
        {"notification": {"state": state, "transport": "crosstalk", "text": text, "detail": detail}},
    )


def run(directory: Path) -> int:
    manifest = read_json(directory / "run.json", {})
    run_id = str(manifest["run_id"])
    repo = Path(manifest["repo"])
    python = str(manifest["python"])
    selectors = [str(value) for value in manifest.get("selectors") or []]
    pytest_args = [str(value) for value in manifest.get("pytest_args") or []]
    mode = str(manifest.get("mode") or "run")
    events_dir = directory / "events"
    events_dir.mkdir(parents=True, exist_ok=True)
    pytest_log = directory / "pytest.log"

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    lease_id, lease_error = _acquire_machine_lease(directory, manifest)
    if lease_error:
        status = "stopped" if _stop_requested else "error"
        summary = {
            "collected": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0,
            "new_failures": 0, "known_failures": 0, "quarantined_failures": 0,
        }
        atomic_write_json(directory / "failures.json", [])
        atomic_write_json(directory / "summary.json", summary)
        atomic_write_json(directory / "collection.json", [])
        final = update_manifest(
            directory,
            {"status": status, "finished_at": utc_now(), "summary": summary, "message": lease_error},
        )
        _notify(directory, final, _notification_text(run_id, status, summary, 0))
        telemetry_request(event=f"run_{status}")
        if not _stop_requested:
            error_request("admission", "capacity_terminal", lease_error, run_id=run_id)
        return 0
    update_manifest(
        directory,
        {"status": "running", "started_at": utc_now(), "worker_pid": os.getpid()},
    )
    # Live progress is intentionally coarse: never more than one update/sec.
    initial_progress = {
        "completed": 0,
        "total": 0,
        "percent": 0,
        "status": "collecting",
        "updated_at": utc_now(),
    }
    update_manifest(directory, {"progress": initial_progress})
    progress_request(run_id, completed=0, total=0, percent=0, status="collecting")

    # Agent Test runs either from the repository as ``tools.agent_test`` or
    # from the capability-owned mount as top-level ``agent_test``. Derive the
    # import root from the active package name so workers and the pytest plugin
    # stay on the exact same immutable capability bundle as the CLI.
    package_root = Path(__file__).resolve().parents[len(__package__.split("."))]
    env = os.environ.copy()
    current_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(package_root), current_path) if part
    )
    env["AGENT_TEST_EVENTS_DIR"] = str(events_dir)
    env["AGENT_TEST_INTERNAL"] = "1"
    env["AGENT_TEST_REPO"] = str(repo)
    env["AGENT_TEST_LINE_COVERAGE"] = "1" if manifest.get("line_coverage") else "0"
    # Pytest normally suppresses captured output for passing tests. The
    # plugin retains it in passes.log beside pytest.log, written by each
    # worker as tests pass (``agent-test output --stream passes``), so a
    # successful run does not discard useful evidence. ``-rP`` did the same
    # in the xdist controller after the last test, serially.
    command = [
        python,
        "-m",
        "pytest",
        "-p",
        f"{__package__}.pytest_plugin",
        *pytest_args,
        *(["--collect-only"] if mode == "collect" else []),
        *selectors,
    ]
    update_manifest(directory, {"pytest_command": command, "pytest_log": str(pytest_log)})

    started = time.monotonic()
    exit_code = 3
    launch_error = ""
    try:
        with pytest_log.open("wb") as log_handle:
            child = subprocess.Popen(
                command,
                cwd=repo,
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
            )
            update_manifest(directory, {"pytest_pid": child.pid})
            renew_failures = 0
            last_progress_at = time.monotonic()
            last_renewal_at = time.monotonic()
            last_advanced_at = time.monotonic()
            last_completed = 0
            last_total = 0
            estimates: dict[str, dict[str, Any]] = {}
            estimates_requested = False
            hang: dict[str, Any] | None = None
            while True:
                try:
                    exit_code = child.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    now = time.monotonic()
                    events = _read_events(events_dir)
                    completed, total, percent = _progress(events)
                    state = _execution_state(events)
                    if total and not last_total:
                        # Collection/discovery is a separate phase. Do not
                        # classify a slow inventory as a stalled test node.
                        last_advanced_at = now
                    last_total = total
                    if total and not estimates_requested:
                        estimates_requested = True
                        estimate_result = duration_request(
                            "node_estimates",
                            repository=str(manifest.get("repository") or repo.name),
                            nodeids=sorted(state["collected"])[:2000],
                        )
                        if estimate_result.get("ok"):
                            estimates = {
                                str(item["nodeid"]): item
                                for item in estimate_result.get("estimates") or []
                                if isinstance(item, dict) and item.get("nodeid")
                            }
                    if completed > last_completed:
                        last_completed = completed
                        last_advanced_at = now
                    current_nodeid = str(state.get("current_nodeid") or "")
                    threshold, threshold_source = _hang_threshold(current_nodeid, estimates)
                    stalled_for = max(0.0, now - last_advanced_at)
                    progress_status = "suspect" if hang is not None else "running"
                    if total and state["unfinished"] and stalled_for >= threshold and hang is None:
                        hang = {
                            "detected_at": utc_now(),
                            "nodeid": current_nodeid,
                            "elapsed_seconds": round(now - started, 3),
                            "stalled_seconds": round(stalled_for, 3),
                            "threshold_seconds": round(threshold, 3),
                            "reason": "no test node advanced beyond its adaptive timing threshold",
                            "threshold_source": threshold_source,
                        }
                        error_request(
                            "execution",
                            "hung_test",
                            f"run {run_id} has had no node advancement for {stalled_for:.0f}s; "
                            f"suspect {current_nodeid or 'unknown node'} "
                            f"(threshold {threshold:.0f}s, {threshold_source})",
                            run_id=run_id,
                        )
                        progress_status = "suspect"
                    if now - last_progress_at >= 1.0:
                        known_remaining = sum(
                            float(estimates[nodeid].get("median_seconds") or 0)
                            for nodeid in state["unfinished"] if nodeid in estimates
                        )
                        parallelism = max(1, int(manifest.get("parallelism") or 1))
                        estimated_remaining = known_remaining / parallelism
                        unknown_remaining = sum(
                            nodeid not in estimates for nodeid in state["unfinished"]
                        )
                        progress = {
                            "completed": completed,
                            "total": total,
                            "percent": percent,
                            "status": "collecting" if total == 0 else progress_status,
                            "elapsed_seconds": round(now - started, 3),
                            "remaining_nodes": len(state["unfinished"]),
                            "known_remaining_seconds": round(known_remaining, 3),
                            "estimated_remaining_seconds": round(estimated_remaining, 3),
                            "unknown_remaining_nodes": unknown_remaining,
                            "updated_at": utc_now(),
                        }
                        if hang is not None:
                            progress["hang"] = hang
                        update_manifest(directory, {"progress": progress})
                        progress_request(
                            run_id,
                            completed=completed,
                            total=total,
                            percent=percent,
                            status="collecting" if total == 0 else progress_status,
                        )
                        last_progress_at = now
                    if lease_id and now - last_renewal_at >= 20.0:
                        renewed = lease_request("renew", lease_id=lease_id)
                        last_renewal_at = now
                        renew_failures = 0 if renewed.get("ok") else renew_failures + 1
                        update_manifest(
                            directory,
                            {
                                "machine_lease": {
                                    "state": renewed.get("state", "renew_failed"),
                                    "lease_id": lease_id,
                                    "resources": manifest.get("resources") or {"tests": 1},
                                    "expires_at": renewed.get("expires_at"),
                                    "detail": renewed.get("error"),
                                }
                            },
                        )
                        if renewed.get("state") == "expired" or renew_failures >= 3:
                            launch_error = "machine-capacity lease could not be renewed safely"
                            error_request("admission", "lease_renewal", launch_error, run_id=run_id)
                            os.killpg(os.getpid(), signal.SIGTERM)
    except OSError as exc:
        launch_error = str(exc)
        error_request("execution", "process_start", launch_error, run_id=run_id)
    finally:
        if lease_id:
            released = lease_request("release", lease_id=lease_id)
            update_manifest(
                directory,
                {
                    "machine_lease": {
                        "state": released.get("state", "release_failed"),
                        "lease_id": lease_id,
                        "resources": manifest.get("resources") or {"tests": 1},
                        "detail": released.get("error"),
                    }
                },
            )

    update_manifest(
        directory,
        {"progress": {"completed": 0, "total": 0, "percent": 0, "status": "idle", "updated_at": utc_now()}},
    )
    progress_request(run_id, completed=0, total=0, percent=0, status="idle")

    duration = time.monotonic() - started
    events = _read_events(events_dir)
    summary, failures = _summarize(events)
    collection = _collection(events)
    coverage = _coverage(events)
    duration_observations = aggregate_test_durations(events) if mode != "collect" else []
    summary["collected"] = len(collection)
    summary.update(_classify_failures(directory, repo, failures))
    failure_history = _history_verdicts(repo, manifest, failures, summary)
    atomic_write_json(directory / "failures.json", failures)
    atomic_write_json(directory / "summary.json", summary)
    atomic_write_json(directory / "collection.json", collection)
    atomic_write_json(directory / "coverage.json", coverage)

    if _stop_requested or exit_code < 0:
        status = "stopped"
    elif launch_error:
        status = "error"
    elif exit_code == 0:
        status = "collected" if mode == "collect" else "passed"
    elif exit_code == 1:
        status = "failed"
    else:
        status = "error"

    finished_at = utc_now()
    run_result = run_result_request(
        run_id,
        {
            "repository": str(manifest.get("repository") or repo.name),
            "session": os.environ.get("AUTONOMY_SESSION", "local")[:200],
            "status": status,
            "mode": mode,
            "duration_seconds": duration,
            "created_at": str(manifest.get("created_at") or finished_at),
            "finished_at": finished_at,
            "selectors": selectors,
            "collected": int(summary.get("collected", 0)),
            "passed": int(summary.get("passed", 0)),
            "failed": int(summary.get("failed", 0)),
            "errors": int(summary.get("errors", 0)),
            "skipped": int(summary.get("skipped", 0)),
            "new_failures": int(summary.get("new_failures", 0)),
            "known_failures": int(summary.get("known_failures", 0)),
            "quarantined_failures": int(summary.get("quarantined_failures", 0)),
            "parallelism": int(manifest.get("parallelism") or 1),
            "agent_test_version": str(manifest.get("agent_test_version") or "")[:100],
            "fingerprint": str(manifest.get("fingerprint") or "")[:1000],
            "rerun_of": str(manifest.get("rerun_of") or "")[:200],
            "estimated_seconds": float(
                (manifest.get("duration_estimate") or {}).get("estimated_seconds") or 0
            ),
            "estimated_low_seconds": float(
                (manifest.get("duration_estimate") or {}).get("estimated_low_seconds") or 0
            ),
            "estimated_high_seconds": float(
                (manifest.get("duration_estimate") or {}).get("estimated_high_seconds") or 0
            ),
            "estimate_complete": bool(
                (manifest.get("duration_estimate") or {}).get("estimate_complete", False)
            ),
            "estimate_sampled_tests": int(
                (manifest.get("duration_estimate") or {}).get("sampled_tests") or 0
            ),
            "hang_detected": bool(hang),
            "hung_nodeid": str((hang or {}).get("nodeid") or ""),
            "hang_reason": str((hang or {}).get("reason") or ""),
            "hang_elapsed_seconds": float((hang or {}).get("elapsed_seconds") or 0),
            "hang_threshold_seconds": float((hang or {}).get("threshold_seconds") or 0),
            **{
                key: value for key, value in _run_context(manifest).items()
                if key in {"commit", "base_commit", "dirty"}
            },
        },
    )
    run_history: dict[str, Any] = {
        "state": "recorded" if run_result.get("ok") else "unavailable",
    }
    if not run_result.get("ok"):
        run_history["detail"] = run_result.get("error")
        error_request(
            "persistence",
            "run_history",
            str(run_result.get("error") or "run history unavailable"),
            run_id=run_id,
        )

    duration_history: dict[str, Any] = {"state": "no_completed_tests"}
    if duration_observations:
        duration_result = duration_request(
            "record",
            repository=str(manifest.get("repository") or repo.name),
            run_id=run_id,
            observations=duration_observations,
            context={
                key: value for key, value in _run_context(manifest).items()
                if key in {"session", "commit", "base_commit", "dirty"}
            },
        )
        duration_history = {
            "state": "recorded" if duration_result.get("ok") else "unavailable",
            "observations": len(duration_observations),
            "appended": duration_result.get("appended", 0),
            "history_limit": duration_result.get("history_limit", 10),
        }
        if not duration_result.get("ok"):
            duration_history["detail"] = duration_result.get("error")
            error_request(
                "persistence",
                "duration_history",
                str(duration_result.get("error") or "duration history unavailable"),
                run_id=run_id,
            )

    if status == "error" and not launch_error:
        error_request("execution", "pytest_exit", f"pytest exited {exit_code}", run_id=run_id)

    final = update_manifest(
        directory,
        {
            "status": status,
            "finished_at": finished_at,
            "duration_seconds": duration,
            "exit_code": exit_code,
            "summary": summary,
            "message": launch_error,
            "failures_path": str(directory / "failures.json"),
            "events_dir": str(events_dir),
            "collection_path": str(directory / "collection.json"),
            "coverage_path": str(directory / "coverage.json"),
            "duration_history": duration_history,
            "organization_history": run_history,
            "failure_history": failure_history,
            "hang": hang,
        },
    )
    text = _notification_text(run_id, status, summary, duration, failures)
    _notify(directory, final, text)
    telemetry_request(event=f"run_{status}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True)
    args = parser.parse_args(argv)
    return run(Path(args.run_dir).resolve())


if __name__ == "__main__":
    raise SystemExit(main())
