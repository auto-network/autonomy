"""Failure evidence survives retention and carries its code state.

The newest-ten-per-node window used to push a failure out after ten later
passes anywhere, and the repository-wide observation cap deleted it with its
run; 96% of recorded failures were gone within a day, so sessions re-ran
failures on master to ask whether they were real. These pin that a node keeps
its recent failures and clean passes per commit, that observations carry the
session and commit that produced them, and that ``failure_history`` returns
them for the failing run to classify itself.
"""
from __future__ import annotations

import pytest

from tools.dashboard.plugins.testing.entrypoints import store
from tools.dashboard.plugins.testing.entrypoints.schemas import (
    OBSERVATION_SET_ID,
    _validate_code_state,
)
from tools.dashboard.plugins.testing.tests.test_where_payload_pushdown import (
    REPO_A, _run, org,  # noqa: F401  (org is a fixture)
)
from tools.graph import settings_ops
from tools.graph.schemas.registry import SchemaValidationError

NODE = "tests/test_widget.py::test_widget"
C1 = "1" * 40
C2 = "2" * 40


class Clock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start

    def __call__(self) -> float:
        self.now += 1
        return self.now


@pytest.fixture
def clock(monkeypatch):
    value = Clock()
    monkeypatch.setattr(store.time, "time", value)
    return value


def _record(org, run_id, outcome, *, commit="", dirty=True, session="auto-a"):
    result = store.record_observations(
        org, REPO_A, run_id,
        [{"nodeid": NODE, "duration_seconds": 1.0, "outcome": outcome}],
        {"session": session, "commit": commit, "base_commit": commit, "dirty": dirty},
    )
    assert result["ok"], result
    return result


def _node_rows(org):
    return [
        member.payload
        for member in settings_ops.read_owned_set(OBSERVATION_SET_ID, org=org).members
        if member.payload["nodeid"] == NODE
    ]


def test_observations_carry_session_and_code_state(org, clock):
    _record(org, "r-1", "failed", commit=C1, dirty=False, session="auto-x")
    (row,) = _node_rows(org)
    assert row["session"] == "auto-x"
    assert row["commit"] == C1 and row["base_commit"] == C1
    assert row["dirty"] is False


def test_a_failure_outlives_ten_later_passes(org, clock):
    _record(org, "fail", "failed", commit=C1, dirty=False)
    for index in range(15):
        _record(org, f"pass-{index}", "passed")
    rows = _node_rows(org)
    assert [row for row in rows if row["outcome"] == "failed"]
    assert len(rows) == store.MAX_OBSERVATIONS_PER_TEST + 1


def test_a_failure_older_than_the_window_is_pruned(org, clock):
    _record(org, "fail", "failed")
    clock.now += store.FAILURE_RETENTION_SECONDS + 10
    for index in range(12):
        _record(org, f"pass-{index}", "passed")
    assert not [row for row in _node_rows(org) if row["outcome"] == "failed"]


def test_one_clean_pass_per_commit_is_kept(org, clock):
    _record(org, "clean-c1", "passed", commit=C1, dirty=False)
    _record(org, "clean-c2", "passed", commit=C2, dirty=False)
    _record(org, "clean-c2-again", "passed", commit=C2, dirty=False)
    for index in range(12):
        _record(org, f"dirty-{index}", "passed")
    kept = {row["run_id"] for row in _node_rows(org)}
    assert {"clean-c1", "clean-c2-again"} <= kept
    assert "clean-c2" not in kept


def test_repository_cap_keeps_recent_failures(org, clock, monkeypatch):
    monkeypatch.setattr(store, "MAX_OBSERVATIONS_PER_REPOSITORY", 1)
    store.record_run(org, "old", _run(REPO_A, status="failed", seq=0))
    _record(org, "old", "failed")
    store.record_observations(
        org, REPO_A, "old",
        [{"nodeid": "tests/other.py::t", "duration_seconds": 1.0, "outcome": "passed"}],
    )
    store.record_run(org, "new", _run(REPO_A, seq=1))
    store.record_run(org, "newer", _run(REPO_A, seq=2))
    remaining = {
        (member.payload["run_id"], member.payload["nodeid"])
        for member in settings_ops.read_owned_set(OBSERVATION_SET_ID, org=org).members
    }
    assert ("old", NODE) in remaining
    assert ("old", "tests/other.py::t") not in remaining


def test_failure_history_returns_code_state_newest_first(org, clock):
    _record(org, "r-1", "passed", commit=C1, dirty=False, session="auto-a")
    _record(org, "r-2", "failed", commit=C2, dirty=False, session="auto-b")
    _record(org, "mine", "failed", session="auto-me")
    result = store.failure_history(org, REPO_A, [NODE, "tests/none.py::t"], exclude_run_id="mine")
    assert result["ok"]
    history = result["nodes"][NODE]
    assert [item["run_id"] for item in history] == ["r-2", "r-1"]
    assert history[0] | {"recorded_at": 0} == {
        "run_id": "r-2", "outcome": "failed", "recorded_at": 0, "duration_seconds": 1.0,
        "session": "auto-b", "commit": C2, "base_commit": C2, "dirty": False,
    }
    assert result["nodes"]["tests/none.py::t"] == []


def test_failure_history_is_bounded(org):
    too_many = [f"tests/t.py::t{index}" for index in range(store.MAX_FAILURE_HISTORY_NODES + 1)]
    assert not store.failure_history(org, REPO_A, too_many)["ok"]


def test_rows_written_before_code_state_read_as_dirty(org, clock):
    store.record_observations(
        org, REPO_A, "legacy",
        [{"nodeid": NODE, "duration_seconds": 1.0, "outcome": "failed"}],
    )
    (item,) = store.failure_history(org, REPO_A, [NODE])["nodes"][NODE]
    assert item["dirty"] is True and item["commit"] == "" and item["session"] == ""


def test_code_state_fields_are_validated():
    with pytest.raises(SchemaValidationError):
        _validate_code_state({"commit": "not-a-sha"})
    with pytest.raises(SchemaValidationError):
        _validate_code_state({"dirty": "yes"})
    _validate_code_state({"commit": C1, "base_commit": "", "dirty": False})
