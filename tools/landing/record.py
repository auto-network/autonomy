"""The record of each change handed over for landing (auto-6l00j).

Every change to a record runs here, on the one machine that keeps them, under
one lock, which also holds between two dashboard processes: while one takes
over from the other after a landing, both answer. ``landing()`` takes that lock too: whoever lands checks
:func:`missing` and moves master inside it, so a hold that was answered with
success is always seen, and one that comes later is told that it came too late.
"""

from __future__ import annotations

import contextlib
import fcntl
import threading
from datetime import datetime, timezone
from typing import Any, Iterator

from tools.disclosure.verdicts import cleared, not_judged
from tools.graph.schemas.landing import (
    ID_RE,
    LANDING_REQUEST_REVISION,
    LANDING_REQUEST_SET_ID,
)

OPERATOR = "the operator"
_THREADS = threading.RLock()
_held = threading.local()


class Refused(Exception):
    """This may not be done; the text says why, for whoever asked."""


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    from tools.data_paths import DATA_ROOT

    with _THREADS:
        if getattr(_held, "file", None):        # this thread has it already
            yield
            return
        with open(DATA_ROOT / "landing.lock", "a") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            _held.file = file
            try:
                yield
            finally:
                _held.file = None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_all(org: str) -> dict[str, dict]:
    """``{id: record}``, only rows signed by this operator's own dashboards."""
    from tools.dashboard import jobs

    genesis, rows = jobs._read_rows(org, LANDING_REQUEST_SET_ID, "supersedes IS NULL AND excludes IS NULL", ())
    operator = jobs.operator_persona(genesis)
    return {row["key"]: jobs._payload(row) for row, persona, _by_persona in rows
            if operator is not None and persona == operator}


def _write(org: str, request_id: str, record: dict) -> None:
    from tools.graph import settings_ops

    settings_ops.upsert_by_key(LANDING_REQUEST_SET_ID, LANDING_REQUEST_REVISION, request_id, record, org=org)


def _open(org: str, request_id: str) -> dict:
    record = read_all(org).get(request_id) if ID_RE.fullmatch(request_id or "") else None
    if record is None:
        raise Refused(f"there is no landing request {request_id}")
    if record["state"] != "waiting":
        raise Refused(f"too late: it was {record['state']} at {record['ended_at']}")
    return record


# ── what still stops one ────────────────────────────────────────────────────


def missing(record: dict, verdicts: dict[str, dict], reviewers: list[str]) -> list[str]:
    """What still stops *record*, a plain sentence each; empty when it may
    land. *verdicts* are the privacy verdicts by key (disclosure.verdicts.read);
    only the review of one of *reviewers*, or the operator's, clears it, and
    anyone's refusal stops it. Everybody's own latest test report counts, so
    nobody's hides another's failure."""
    out = [f"On hold by {hold['by']}: {hold['why']}" for hold in record.get("holds") or [] if not hold["lifted_at"]]
    latest = {review["by"]: review for review in record.get("reviews") or []}
    refused = [review for review in latest.values() if not review["clear"]]
    out += [f"{review['by']} reviewed it and did not clear it: {review['note']}" for review in refused]
    if not any(review["clear"] and by in (OPERATOR, *reviewers) for by, review in latest.items()):
        out.append("No reviewer has cleared it" if reviewers else "No reviewer has cleared it: none is named yet")
    tests = {report["by"]: report for report in record.get("tests") or []}
    out += [f"{by} reported {report['failed']} failed tests" for by, report in tests.items() if report["failed"]]
    if not any(report["passed"] for report in tests.values()):
        out.append("No test result")
    for commit in record["commits"]:
        verdict = verdicts.get(commit["key"])
        if not_judged(verdict):
            out.append(f"{commit['sha'][:9]} is not checked for private information yet")
        elif not cleared(verdict):
            out.append(f"{commit['sha'][:9]} was stopped by the check for private information")
    return out


# ── what may be done ────────────────────────────────────────────────────────


def request(org: str, by: str, repo: str, commits: list[dict], note: str = "") -> str:
    """Hand *commits* ``[{sha, key, title}]`` over for landing. The same
    commits asked for twice are one request."""
    with _locked():
        keys = [commit["key"] for commit in commits]
        for request_id, record in read_all(org).items():
            if record["state"] == "waiting" and [c["key"] for c in record["commits"]] == keys:
                if record["author"] != by:
                    raise Refused(f"{record['author']} already asked for exactly these commits: {request_id}")
                return request_id
        at = _now()
        request_id = f"{at.replace('-', '').replace(':', '')[:15]}-{commits[-1]['sha'][:10]}"
        _write(org, request_id, {
            "author": by, "repo": repo, "commits": commits, "note": note[:4000], "requested_at": at,
            "state": "waiting", "reviews": [], "holds": [], "tests": [], "landed": [], "ended_at": "",
            "ready_at": "", "stopped_by": []})
        return request_id


def act(org: str, by: str, request_id: str, action: str, body: dict[str, Any]) -> dict:
    """One session, or the operator, does one thing to an open request.
    Returns the record. Raises Refused."""
    text = str(body.get("text") or "").strip()[:4000]
    with _locked():
        record = _open(org, request_id)
        if action == "review":
            if by == record["author"]:
                raise Refused("its author can't review it")
            if not isinstance(body.get("clear"), bool):
                raise Refused("a review says clear or not clear")
            if not body["clear"] and not text:
                raise Refused("say what is wrong with it")
            record["reviews"].append({"by": by, "at": _now(), "clear": body["clear"], "note": text})
        elif action == "hold":
            if not text:
                raise Refused("say why it is on hold")
            record["holds"].append({"by": by, "at": _now(), "why": text, "lifted_by": "", "lifted_at": ""})
        elif action == "lift":
            standing = [hold for hold in record["holds"] if not hold["lifted_at"]]
            mine = [hold for hold in standing if by in (hold["by"], OPERATOR)]
            if not mine:
                raise Refused(f"only {standing[0]['by']} or the operator lifts that hold" if standing
                              else "it is not on hold")
            for hold in mine:
                hold.update(lifted_by=by, lifted_at=_now())
        elif action == "tested":
            counts = [body.get("passed"), body.get("failed")]
            if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts):
                raise Refused("a test result is how many passed and how many failed")
            record["tests"].append({"by": by, "at": _now(), "passed": counts[0], "failed": counts[1], "note": text})
        elif action == "withdraw":
            if by not in (record["author"], OPERATOR):
                raise Refused("only its author or the operator withdraws it")
            record.update(state="withdrawn", ended_at=_now())
        else:
            raise Refused(f"unknown action {action!r}")
        _write(org, request_id, record)
        return record


def compare(records: dict[str, dict]) -> dict[str, int]:
    """Watch mode in numbers. Over what landed: the program would have landed
    it too, or refused. Apart from those, because they compare nothing: what
    reached master in another form. And of those waiting, which it would have
    landed by now."""
    landed = [item for item in records.values() if item["state"] == "landed"]
    return {"same": sum(1 for item in landed if not item["stopped_by"]),
            "refused": sum(1 for item in landed if item["stopped_by"]),
            "unrecognised": sum(1 for item in records.values() if item["state"] == "unrecognised"),
            "would_now": sum(1 for item in records.values() if item["state"] == "waiting" and item["ready_at"])}


def observe(org: str, request_id: str, master: dict[str, str], verdicts: dict[str, dict],
            reviewers: list[str]) -> bool:
    """What watch mode sees of one request: note when nothing stops it, and
    close it when *master* ``{scan key: commit}`` holds all its commits, with
    what still stopped it then. When only their messages are there, the lines
    around the changes moved or the changes did: it is ``unrecognised``.
    Returns whether the record changed."""
    with _locked():
        record = _open(org, request_id)
        stopped = missing(record, verdicts, reviewers)
        landed = [master.get(commit["key"]) for commit in record["commits"]]
        # A scan key is <patch id>.<message hash>; a session's message names its turn.
        messages = {key.partition(".")[2]: sha for key, sha in reversed(master.items())}
        alike = [messages.get(commit["key"].partition(".")[2]) for commit in record["commits"]]
        before = record["ready_at"]
        record["ready_at"] = "" if stopped else before or _now()
        if all(landed):
            record.update(state="landed", landed=landed, ended_at=_now(), stopped_by=stopped)
        elif all(alike):
            record.update(state="unrecognised", landed=alike, ended_at=_now(), stopped_by=stopped)
        elif record["ready_at"] == before:
            return False
        _write(org, request_id, record)
        return True


@contextlib.contextmanager
def landing(org: str, request_id: str) -> Iterator[dict]:
    """The open record, with nothing able to change until the block ends:
    check :func:`missing` and move master inside it, then set ``landed``."""
    with _locked():
        record = _open(org, request_id)
        yield record
        if record["landed"]:
            record.update(state="landed", ended_at=_now())
            _write(org, request_id, record)
