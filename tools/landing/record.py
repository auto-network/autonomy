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
import re
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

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


def _today(payload: dict) -> dict:
    """A record as it is kept today. One from before watch mode has a
    ``ready_at``, which the schema no longer knows, and lacks what came since."""
    return {"base": "", "would_land_at": "", "seen_as": [],
            **{name: value for name, value in payload.items() if name != "ready_at"}}


def read_all(org: str) -> dict[str, dict]:
    """``{id: record}``, only rows signed by this operator's own dashboards."""
    from tools.dashboard import jobs

    genesis, rows = jobs._read_rows(org, LANDING_REQUEST_SET_ID, "supersedes IS NULL AND excludes IS NULL", ())
    operator = jobs.operator_persona(genesis)
    return {row["key"]: _today(jobs._payload(row)) for row, persona, _by_persona in rows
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


def missing(record: dict, verdicts: dict[str, dict], reviewers: list[str], at: str = "") -> list[str]:
    """What still stops *record*, a plain sentence each; empty when it may
    land. *verdicts* are the privacy verdicts by key (disclosure.verdicts.read);
    only the review of one of *reviewers*, or the operator's, clears it, and
    anyone's refusal stops it. Everybody's own latest test report counts, so
    nobody's hides another's failure. With *at*, as it was at that moment:
    what was written later does not count."""
    def known(items: list[dict] | None) -> list[dict]:
        return [item for item in items or [] if not at or item["at"] <= at]

    def standing(hold: dict) -> bool:
        return not hold["lifted_at"] or bool(at and hold["lifted_at"] > at)

    out = [f"On hold by {hold['by']}: {hold['why']}" for hold in known(record.get("holds")) if standing(hold)]
    latest = {review["by"]: review for review in known(record.get("reviews"))}
    refused = [review for review in latest.values() if not review["clear"]]
    out += [f"{review['by']} reviewed it and did not clear it: {review['note']}" for review in refused]
    if not any(review["clear"] and by in (OPERATOR, *reviewers) for by, review in latest.items()):
        out.append("No reviewer has cleared it" if reviewers else "No reviewer has cleared it: none is named yet")
    tests = {report["by"]: report for report in known(record.get("tests"))}
    out += [f"{by} reported {report['failed']} failed tests" for by, report in tests.items() if report["failed"]]
    if not any(report["passed"] for report in tests.values()):
        out.append("No test result")
    for commit in record["commits"]:
        verdict = verdicts.get(commit["key"])
        if not_judged(verdict) or (at and verdict["scanned_at"] > at):
            out.append(f"{commit['sha'][:9]} is not checked for private information yet")
        elif not cleared(verdict):
            out.append(f"{commit['sha'][:9]} was stopped by the check for private information")
    return out


def would_land_at(record: dict, verdicts: dict[str, dict], reviewers: list[str]) -> str:
    """The first moment nothing stopped *record*: the program would have
    landed it then, whatever came after. Empty when there was none."""
    moments = {record["requested_at"]}
    for name in ("reviews", "tests", "holds"):
        moments |= {item["at"] for item in record.get(name) or []}
    moments |= {hold["lifted_at"] for hold in record.get("holds") or [] if hold["lifted_at"]}
    moments |= {str((verdicts.get(c["key"]) or {}).get("scanned_at") or "") for c in record["commits"]}
    return next((at for at in sorted(moments) if at >= record["requested_at"]
                 and not missing(record, verdicts, reviewers, at)), "")


def stopped_after(record: dict) -> list[str]:
    """What somebody stopped it with after the program would have landed it:
    each one a landing that should not have happened."""
    since = record["would_land_at"]
    if not since:
        return []
    out = [f"On hold by {hold['by']}: {hold['why']}" for hold in record["holds"] if hold["at"] >= since]
    out += [f"{review['by']} did not clear it: {review['note']}"
            for review in record["reviews"] if not review["clear"] and review["at"] >= since]
    out += [f"{report['by']} reported {report['failed']} failed tests"
            for report in record["tests"] if report["failed"] and report["at"] >= since]
    if record["state"] == "withdrawn":
        out.append("Its request was withdrawn")
    return out


# ── what may be done ────────────────────────────────────────────────────────


def request(org: str, by: str, repo: str, commits: list[dict], note: str = "", base: str = "") -> str:
    """Hand *commits* ``[{sha, key, title}]`` over for landing, while master
    is at *base*. The same commits asked for twice are one request."""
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
            "base": base, "state": "waiting", "reviews": [], "holds": [], "tests": [], "landed": [], "ended_at": "",
            "would_land_at": "", "seen_as": [], "stopped_by": []})
        return request_id


def act(org: str, by: str, request_id: str, action: str, body: dict[str, Any],
        reviewers: list[str] = ()) -> dict:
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
        elif action == "landed":
            # By hand, when it reached master in a form watch mode can't see.
            if by not in (OPERATOR, *reviewers):
                raise Refused("only a named reviewer or the operator closes it by hand")
            shas = body.get("landed")
            if not isinstance(shas, list) or not shas or not all(
                    isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) for sha in shas):
                raise Refused("name the commits it became on master, by full id")
            record.update(state="unrecognised", landed=shas, ended_at=_now())
        elif action == "withdraw":
            if by not in (record["author"], OPERATOR):
                raise Refused("only its author or the operator withdraws it")
            record.update(state="withdrawn", ended_at=_now())
        else:
            raise Refused(f"unknown action {action!r}")
        _write(org, request_id, record)
        return record


#: A request that waits longer than this has probably landed unseen.
LEFT_S = 24 * 3600


def compare(records: dict[str, dict]) -> dict[str, int]:
    """Watch mode in numbers, by the program's own rules. ``too_early`` comes
    first: it would have landed them, and then somebody stopped them. Over the
    rest of what landed: ``same`` or ``refused``. What compares nothing:
    ``unrecognised``, on master in another form, and ``left``, waiting for more
    than a day. ``would_now``: waiting, and it would have landed them."""
    values = list(records.values())
    early = [item for item in values if stopped_after(item)]
    landed = [item for item in values if item["state"] == "landed" and item not in early]
    waiting = [item for item in values if item["state"] == "waiting"]
    now = datetime.strptime(_now(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    old = datetime.fromtimestamp(now.timestamp() - LEFT_S, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"too_early": len(early),
            "same": sum(1 for item in landed if not item["stopped_by"]),
            "refused": sum(1 for item in landed if item["stopped_by"]),
            "unrecognised": sum(1 for item in values if item["state"] == "unrecognised" or (
                item["state"] == "waiting" and item["seen_as"])),
            "left": sum(1 for item in waiting if item["requested_at"] < old and not item["seen_as"]),
            "would_now": sum(1 for item in waiting if item["would_land_at"] and item not in early)}


def observe(org: str, request_id: str, since: list[dict], arrived: Callable[[list[str]], str],
            verdicts: dict[str, dict], reviewers: list[str]) -> bool:
    """What watch mode sees of one request. *since* is ``[{sha, key}]``, oldest
    first: what came onto master after it was made and still stands there;
    *arrived* says when master first had all of some commits. It keeps the
    first moment the program would have landed it, for good, and closes the
    request when all its commits came onto master, with what still stopped it
    at that moment. When only their messages did, the lines around the changes
    moved or the changes did. That is not certain, so the request stays open
    to holds and reviews, with ``seen_as`` beside it, until a person closes
    it. One that ended before any look saw it ready still gets that first
    moment. Returns whether the record changed."""
    with _locked():
        record = read_all(org)[request_id]
        first = record["would_land_at"] or would_land_at(record, verdicts, reviewers)
        if record["state"] != "waiting":
            if record["would_land_at"] or not first or first > record["ended_at"]:
                return False
            record["would_land_at"] = first
            _write(org, request_id, record)
            return True
        by_key = {commit["key"]: commit["sha"] for commit in since}
        # A scan key is <patch id>.<message hash>; a session's message names its turn.
        by_message = {commit["key"].partition(".")[2]: commit["sha"] for commit in since}
        landed = [by_key.get(commit["key"]) for commit in record["commits"]]
        alike = [by_message.get(commit["key"].partition(".")[2]) for commit in record["commits"]]
        seen = alike if all(alike) and not all(landed) else []
        if all(landed):
            at = arrived(landed)
            record.update(state="landed", ended_at=at, landed=landed,
                          stopped_by=missing(record, verdicts, reviewers, at))
            if first > at:                      # ready only after it had landed: that is no landing of the program
                first = record["would_land_at"]
        elif (first, seen) == (record["would_land_at"], record["seen_as"]):
            return False
        record.update(would_land_at=first, seen_as=seen)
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
