"""Organization-owned Settings contracts for Agent Test history."""
from __future__ import annotations

import math
import re
from typing import Any

from tools.graph.schemas.registry import (
    own_computers_only,
    SchemaValidationError,
    SettingSchema,
    append_only_log,
    field,
    home,
    indexed_payload,
    keyed_per_entity,
    publication_band,
)


RUN_SET_ID = "dashboard.testing.run"
OBSERVATION_SET_ID = "dashboard.testing.test-observation"
TELEMETRY_SET_ID = "dashboard.testing.telemetry"
USAGE_SET_ID = "dashboard.testing.usage"
ERROR_SET_ID = "dashboard.testing.error"
SCHEMA_REVISION = 1
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_RUN_STATUSES = {"passed", "failed", "error", "stopped", "collected"}
_OUTCOMES = {"passed", "failed", "error", "skipped"}

SYNOPSIS = {
    "summary": (
        "Organization-local Agent Test run summaries, bounded per-test "
        "outcome and duration observations, and session usage counters."
    ),
    "nouns": [
        "testing", "agent test", "test run", "test duration",
        "flaky test", "test telemetry",
    ],
    "related_set_ids": [],
}


def _required_text(payload: dict, name: str, maximum: int) -> None:
    value = payload.get(name)
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise SchemaValidationError(
            f"{name} must be a non-empty string no longer than {maximum}"
        )


def _non_negative_number(payload: dict, name: str, maximum: float) -> None:
    value = payload.get(name)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or value > maximum
    ):
        raise SchemaValidationError(f"{name} must be from 0 to {maximum:g}")


_COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})?$")


def _validate_code_state(payload: dict) -> None:
    """``commit``/``base_commit`` are full hex object ids or empty; ``dirty``
    is boolean. Absent fields keep their defaults (rows written before the
    fields existed read as unknown commit, dirty)."""
    for name in ("commit", "base_commit"):
        if name in payload and (
            not isinstance(payload[name], str) or not _COMMIT_RE.fullmatch(payload[name])
        ):
            raise SchemaValidationError(f"{name} must be a full commit id or empty")
    if "dirty" in payload and not isinstance(payload["dirty"], bool):
        raise SchemaValidationError("dirty must be boolean")


@home("organization")
@publication_band(max="raw")
@append_only_log(key="run_id", strict=True)
class AgentTestRunV1(SettingSchema):
    """One immutable completed Agent Test run, keyed by run id."""

    set_id = RUN_SET_ID
    schema_revision = SCHEMA_REVISION

    repository: str = field(required=True, description="Stable credential-free repository identity.")
    session: str = field(required=True, description="Agent session that requested the run.")
    status: str = field(required=True, description="Terminal run status.")
    mode: str = field(required=True, description="Execution mode: run or collect.")
    duration_seconds: float = field(required=True, description="Wall time spent executing the run.")
    created_at: str = field(required=True, description="ISO-8601 run creation time.")
    finished_at: str = field(required=True, description="ISO-8601 terminal time.")
    selectors: list = field(
        required=True,
        element=str,
        description="Explicit selectors requested for this run.",
    )
    collected: int = field(required=True, description="Number of test nodes collected.")
    passed: int = field(required=True, description="Number of test nodes that passed.")
    failed: int = field(required=True, description="Number of call-phase failures.")
    errors: int = field(required=True, description="Number of setup or teardown errors.")
    skipped: int = field(required=True, description="Number of skipped test nodes.")
    new_failures: int = field(default=0, description="Failures not present in retained baselines.")
    known_failures: int = field(default=0, description="Failures seen in prior retained runs.")
    quarantined_failures: int = field(default=0, description="Failures matching the repository quarantine.")
    parallelism: int = field(default=1, description="Configured pytest worker parallelism.")
    agent_test_version: str = field(default="", description="Agent Test version that produced the run.")
    fingerprint: str = field(default="", description="Code and selector fingerprint used for repeat refusal.")
    rerun_of: str = field(default="", description="Prior run whose retained failures selected this run.")
    estimated_seconds: float = field(default=0.0, description="History-based estimate shown before launch.")
    estimated_low_seconds: float = field(default=0.0, description="Observed low estimate for known tests.")
    estimated_high_seconds: float = field(default=0.0, description="Observed high estimate for known tests.")
    estimate_complete: bool = field(default=False, description="Whether every requested test node had timing history.")
    estimate_sampled_tests: int = field(default=0, description="Historical test nodes contributing to the estimate.")
    hang_detected: bool = field(default=False, description="Whether execution exceeded the adaptive no-advancement threshold.")
    hung_nodeid: str = field(default="", description="Most likely node that stopped advancing, when known.")
    hang_reason: str = field(default="", description="Bounded explanation for a recorded hang suspicion.")
    hang_elapsed_seconds: float = field(default=0.0, description="Elapsed execution time when hang suspicion was recorded.")
    hang_threshold_seconds: float = field(default=0.0, description="Adaptive threshold that triggered hang suspicion.")
    commit: str = field(default="", description="HEAD commit the run tested; empty when unknown.")
    base_commit: str = field(default="", description="Merge-base of HEAD with the integration branch.")
    dirty: bool = field(default=True, description="Whether the working tree differed from HEAD, so the run judged uncommitted code.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _required_text(payload, "repository", 1000)
        _required_text(payload, "session", 200)
        _required_text(payload, "status", 32)
        _required_text(payload, "mode", 32)
        _required_text(payload, "created_at", 100)
        _required_text(payload, "finished_at", 100)
        if payload["status"] not in _RUN_STATUSES:
            raise SchemaValidationError("status is not a terminal Agent Test status")
        if payload["mode"] not in {"run", "collect"}:
            raise SchemaValidationError("mode must be run or collect")
        _non_negative_number(payload, "duration_seconds", 7 * 24 * 3600)
        selectors = payload.get("selectors")
        if (
            not isinstance(selectors, list)
            or len(selectors) > 200
            or not all(isinstance(item, str) and item and len(item) <= 4000 for item in selectors)
        ):
            raise SchemaValidationError("selectors must contain at most 200 bounded strings")
        for name in (
            "collected", "passed", "failed", "errors", "skipped",
            "new_failures", "known_failures", "quarantined_failures",
        ):
            value = payload.get(name, 0)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SchemaValidationError(f"{name} must be a non-negative integer")
        parallelism = payload.get("parallelism", 1)
        if isinstance(parallelism, bool) or not isinstance(parallelism, int) or not 1 <= parallelism <= 256:
            raise SchemaValidationError("parallelism must be from 1 to 256")
        for name in ("estimated_seconds", "estimated_low_seconds", "estimated_high_seconds"):
            if name in payload:
                _non_negative_number(payload, name, 7 * 24 * 3600)
        if "estimate_complete" in payload and not isinstance(payload["estimate_complete"], bool):
            raise SchemaValidationError("estimate_complete must be boolean")
        if "hang_detected" in payload and not isinstance(payload["hang_detected"], bool):
            raise SchemaValidationError("hang_detected must be boolean")
        for name in ("hung_nodeid", "hang_reason"):
            if name in payload and (not isinstance(payload[name], str) or len(payload[name]) > 4000):
                raise SchemaValidationError(f"{name} must be a bounded string")
        for name in ("hang_elapsed_seconds", "hang_threshold_seconds"):
            if name in payload:
                _non_negative_number(payload, name, 7 * 24 * 3600)
        _validate_code_state(payload)
        sampled_tests = payload.get("estimate_sampled_tests", 0)
        if isinstance(sampled_tests, bool) or not isinstance(sampled_tests, int) or sampled_tests < 0:
            raise SchemaValidationError("estimate_sampled_tests must be a non-negative integer")


@home("organization")
@publication_band(max="raw")
@append_only_log(strict=True)
@indexed_payload("run_id", "nodeid")
class AgentTestObservationV1(SettingSchema):
    """One immutable test-node outcome and timing observation.

    ``run_id`` is declared indexed: the Tier 2 ``where_payload`` stale-run
    prune selects observations by a finite set of run ids, and ``run_id`` is
    the selective predicate over this append-only set (``repository`` is
    low-cardinality and deliberately not indexed). ``nodeid`` is indexed so
    estimates and pruning read only the nodes they concern — by exact id, or
    by a selector prefix (``settings_ops.PayloadPrefix``) — instead of the
    whole repository (auto-vzujx). ``reconcile_payload_indexes`` installs the
    matching ``(set_id, json_extract(payload,'$.<field>'))`` indexes.
    """

    set_id = OBSERVATION_SET_ID
    schema_revision = SCHEMA_REVISION

    repository: str = field(required=True, description="Stable credential-free repository identity.")
    run_id: str = field(
        required=True,
        references=RUN_SET_ID,
        description="Completed Agent Test run that produced this observation.",
    )
    nodeid: str = field(required=True, description="Fully-qualified pytest node id.")
    duration_seconds: float = field(required=True, description="Setup, call, and teardown time combined.")
    outcome: str = field(required=True, description="Terminal outcome for this test node.")
    recorded_at: float = field(required=True, description="Unix timestamp when the observation was recorded.")
    session: str = field(default="", description="Agent session whose run produced this observation.")
    commit: str = field(default="", description="HEAD commit the run tested; empty when unknown.")
    base_commit: str = field(default="", description="Merge-base of HEAD with the integration branch.")
    dirty: bool = field(default=True, description="Whether the run judged uncommitted code rather than exactly commit.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _validate_code_state(payload)
        if "session" in payload and (
            not isinstance(payload["session"], str) or len(payload["session"]) > 200
        ):
            raise SchemaValidationError("session must be a bounded string")
        _required_text(payload, "repository", 1000)
        _required_text(payload, "run_id", 200)
        _required_text(payload, "nodeid", 4000)
        _non_negative_number(payload, "duration_seconds", 7 * 24 * 3600)
        if payload.get("outcome") not in _OUTCOMES:
            raise SchemaValidationError("outcome is invalid")
        _non_negative_number(payload, "recorded_at", 10**11)


@home("organization")
@publication_band(max="raw")
@own_computers_only
@keyed_per_entity(key_strategy="session_id")
class AgentTestTelemetryV1(SettingSchema):
    """Cumulative bounded Agent Test event counters for one session."""

    set_id = TELEMETRY_SET_ID
    schema_revision = SCHEMA_REVISION

    counts: dict = field(required=True, description="Cumulative event-name to count mapping.")
    last_event: str = field(required=True, description="Most recent event name.")
    last_at: float = field(required=True, description="Unix time of the most recent event.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        counts = payload.get("counts")
        if not isinstance(counts, dict) or len(counts) > 64:
            raise SchemaValidationError("counts must be an object with at most 64 event names")
        for name, count in counts.items():
            if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
                raise SchemaValidationError(f"invalid event name {name!r}")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise SchemaValidationError("event counts must be non-negative integers")
        if not isinstance(payload.get("last_event"), str) or not _NAME_RE.fullmatch(payload["last_event"]):
            raise SchemaValidationError("last_event is invalid")
        _non_negative_number(payload, "last_at", 10**11)


@home("organization")
@publication_band(max="raw")
@own_computers_only
@append_only_log(strict=True)
class AgentTestUsageEventV1(SettingSchema):
    """One immutable, argument-free Agent Test product-usage event."""

    set_id = USAGE_SET_ID
    schema_revision = SCHEMA_REVISION

    session: str = field(required=True, description="Agent session using the feature.")
    event: str = field(required=True, description="Bounded feature or outcome event name.")
    recorded_at: float = field(required=True, description="Unix timestamp of feature use.")
    agent_test_version: str = field(required=True, description="Agent Test client version reporting the event.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _required_text(payload, "session", 200)
        if not isinstance(payload.get("event"), str) or not _NAME_RE.fullmatch(payload["event"]):
            raise SchemaValidationError("event is invalid")
        _non_negative_number(payload, "recorded_at", 10**11)
        version = payload.get("agent_test_version")
        if not isinstance(version, str) or len(version) > 40:
            raise SchemaValidationError("agent_test_version must be a bounded string")


@home("organization")
@publication_band(max="raw")
@own_computers_only
@append_only_log(strict=True)
class AgentTestErrorEventV1(SettingSchema):
    """One bounded operational error; test assertion failures remain run evidence."""

    set_id = ERROR_SET_ID
    schema_revision = SCHEMA_REVISION

    session: str = field(required=True, description="Agent session that encountered the error.")
    run_id: str = field(required=True, description="Associated run id, or an empty string outside a run.")
    phase: str = field(required=True, description="Agent Test workflow phase that could not proceed.")
    category: str = field(required=True, description="Stable machine-readable error classification.")
    message: str = field(required=True, description="Bounded human-readable diagnostic without traceback spam.")
    recorded_at: float = field(required=True, description="Unix timestamp when the error occurred.")
    agent_test_version: str = field(required=True, description="Agent Test client version reporting the error.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        _required_text(payload, "session", 200)
        for name in ("phase", "category"):
            if not isinstance(payload.get(name), str) or not _NAME_RE.fullmatch(payload[name]):
                raise SchemaValidationError(f"{name} is invalid")
        run_id = payload.get("run_id")
        if not isinstance(run_id, str) or len(run_id) > 200:
            raise SchemaValidationError("run_id must be a bounded string")
        _required_text(payload, "message", 1000)
        _non_negative_number(payload, "recorded_at", 10**11)
        version = payload.get("agent_test_version")
        if not isinstance(version, str) or len(version) > 40:
            raise SchemaValidationError("agent_test_version must be a bounded string")
