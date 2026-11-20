"""Answer "is this failure mine?" from organization history, not a rerun.

Sessions that saw a failure used to rebuild master in a clone and run the
test again to learn whether the failure was "real". Every observation now
carries the session and code state that produced it (commit, merge-base,
dirty), so the failing run classifies each failure itself, using local git
for ancestry:

- ``flaky`` — the same committed code both passed and failed.
- ``fails_on_master`` — the newest clean result on integration-branch code
  is a failure (or this run itself tested integration-branch code).
- ``yours`` — the newest clean integration-branch result passed, and this
  branch contains that commit: the branch's own changes are the difference.
- ``behind`` — it passed on integration-branch code this branch does not
  contain: sync before debugging.
- ``failing_elsewhere`` — other sessions saw it fail in the last day, on
  code that is not known to be the integration branch.
- ``last_passed`` / ``no_history`` — the weakest evidence; still yours to fix.

A verdict is evidence, not permission: a failure is fixed whatever it says.
"""

from __future__ import annotations

import time
from typing import Any, Callable

KNOWN_VERDICTS = frozenset({"flaky", "fails_on_master", "failing_elsewhere"})
ELSEWHERE_WINDOW_SECONDS = 24 * 3600
_FAILED = frozenset({"failed", "error"})

Ancestry = Callable[[str, str], "bool | None"]


def age(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 3600:
        return f"{max(1, int(seconds // 60))}m"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.0f}h"
    return f"{seconds / 86400:.0f}d"


def _short(commit: str) -> str:
    return commit[:10]


def _who(observation: dict[str, Any], session: str) -> str:
    other = str(observation.get("session") or "")
    if not other:
        return "an unrecorded session"
    return "this session" if other == session else other


def classify(
    history: list[dict[str, Any]],
    context: dict[str, Any],
    ancestor: Ancestry,
    *,
    now: float | None = None,
) -> dict[str, str]:
    """Classify one failing node from *history* (newest first, excluding
    the current run) and the current run's *context* (``commit``,
    ``base_commit``, ``base_ref``, ``base_tip``, ``dirty``, ``session``)."""
    now = time.time() if now is None else now
    session = str(context.get("session") or "")
    commit = str(context.get("commit") or "")
    dirty = context.get("dirty") is not False
    base_ref = str(context.get("base_ref") or "master")
    base_tip = str(context.get("base_tip") or "")

    def on_master(observation_commit: str, observation_base: str = "") -> bool:
        if not observation_commit:
            return False
        if observation_base and observation_commit == observation_base:
            return True  # that run tested its own integration-branch merge-base
        return bool(base_tip) and ancestor(observation_commit, base_tip) is True

    clean = [
        item for item in history
        if item.get("commit") and item.get("dirty") is False
        and item.get("outcome") in (_FAILED | {"passed"})
    ]

    outcomes: dict[str, set[str]] = {}
    for item in clean:
        outcomes.setdefault(str(item["commit"]), set()).add(
            "failed" if item["outcome"] in _FAILED else "passed"
        )
    if commit and not dirty:
        outcomes.setdefault(commit, set()).add("failed")
    flaky = next((c for c, seen in outcomes.items() if seen == {"failed", "passed"}), "")
    if flaky:
        return {
            "verdict": "flaky",
            "text": (
                f"flaky: passed and failed on the same commit {_short(flaky)}. "
                "Fix the nondeterminism; a rerun proves nothing."
            ),
        }

    if commit and not dirty and on_master(commit, str(context.get("base_commit") or "")):
        return {
            "verdict": "fails_on_master",
            "text": f"fails on {base_ref}: this run tested committed {base_ref} code {_short(commit)}.",
        }

    master = [
        item for item in clean
        if on_master(str(item["commit"]), str(item.get("base_commit") or ""))
    ]
    if master:
        latest = master[0]
        when = age(now - float(latest.get("recorded_at") or now))
        where = f"{base_ref} {_short(str(latest['commit']))} ({_who(latest, session)}, {when} ago)"
        if latest["outcome"] in _FAILED:
            return {"verdict": "fails_on_master", "text": f"also fails on {where}."}
        if commit and ancestor(str(latest["commit"]), commit) is True:
            return {
                "verdict": "yours",
                "text": (
                    f"passed on {where}, which this branch contains: "
                    "this branch's changes are the difference."
                ),
            }
        return {
            "verdict": "behind",
            "text": (
                f"passed on {where}, which this branch does not contain: "
                "run `graph worktree sync` before debugging."
            ),
        }

    elsewhere = [
        item for item in history
        if item.get("outcome") in _FAILED
        and item.get("session") and item.get("session") != session
        and now - float(item.get("recorded_at") or 0) <= ELSEWHERE_WINDOW_SECONDS
    ]
    if elsewhere:
        sessions = {str(item["session"]) for item in elsewhere}
        latest = elsewhere[0]
        return {
            "verdict": "failing_elsewhere",
            "text": (
                f"also failed in {len(sessions)} other session(s) in the last day "
                f"(latest {latest['session']}, {age(now - float(latest['recorded_at']))} ago), "
                f"on code not known to be {base_ref}."
            ),
        }

    passed = next((item for item in history if item.get("outcome") == "passed"), None)
    if passed is not None:
        code = (
            f"commit {_short(str(passed['commit']))}"
            if passed.get("commit") and passed.get("dirty") is False
            else "uncommitted code"
        )
        return {
            "verdict": "last_passed",
            "text": (
                f"last passed {age(now - float(passed.get('recorded_at') or now))} ago "
                f"in {_who(passed, session)} on {code}; no {base_ref} result is retained."
            ),
        }
    return {"verdict": "no_history", "text": "no retained history for this test."}


def classify_failures(
    failures: list[dict[str, Any]],
    histories: dict[str, list[dict[str, Any]]],
    context: dict[str, Any],
    ancestor: Ancestry,
    *,
    now: float | None = None,
) -> dict[str, int]:
    """Attach ``history`` to each failure and return counts per verdict."""
    cache: dict[tuple[str, str], bool | None] = {}

    def cached(a: str, b: str) -> bool | None:
        if (a, b) not in cache:
            cache[(a, b)] = ancestor(a, b)
        return cache[(a, b)]

    counts: dict[str, int] = {}
    for failure in failures:
        nodeid = str(failure.get("nodeid") or "")
        if nodeid not in histories:
            continue
        verdict = classify(histories[nodeid], context, cached, now=now)
        failure["history"] = verdict
        counts[verdict["verdict"]] = counts.get(verdict["verdict"], 0) + 1
    return counts


def summary_line(counts: dict[str, int]) -> str:
    labels = (
        ("yours", "passed on master code this branch contains"),
        ("fails_on_master", "also fail on master"),
        ("flaky", "flaky"),
        ("behind", "pass on newer master"),
        ("failing_elsewhere", "failing in other sessions"),
        ("last_passed", "no master result"),
        ("no_history", "no history"),
    )
    parts = [f"{counts[key]} {label}" for key, label in labels if counts.get(key)]
    return "; ".join(parts)
