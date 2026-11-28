"""Setting schemas owned by the ``scheduler`` plugin.

Designed per How to Write a Setting (graph://d72e25ec-a41), following the
plan of record graph://8ecaf8ed-131 §2 and §4 (its ``workflows.trigger``,
``workflows.arm``, ``workflows.trigger-state`` and ``workflows.run-summary``
sets, narrowed to single-step tasks; decision note in the skill).

SCOPE — a task, its enablement and its runs are the organization's shared
facts: every member sees what is scheduled, who enabled it and what it did,
so those three sets are org-homed. Which slot a host has already fired is a
fact about that host alone (plan §2 row ``trigger-state``: machine-homed on
the ``fire_on`` machine), so fire state never replicates.
CARDINALITY — tens of tasks; one enable row per task; one run row per run,
expiring after seven days (plan §7: a summary per run that expires after
seven days, the operator's "fine").
KEY — the task id the operator and agents hold; runs are
``<task>:<startedUTC>`` so one task's runs are a key-prefix selection,
newest last. Key segments are not repeated in payloads.
PUBLICATION — raw..curated, read ``peers=[]`` (plan §2: nothing federates).

Authority is declared here and enforced by the substrate's signatures,
never by an allowlist: ``scheduler.task`` is delegate-signed, written by
anyone with the org (members, sessions, agents — "agents definitely can
control schedules"). ``scheduler.enable`` is ``@signer("persona")``: only a
member's own persona, signing in their browser inside a root unlock, can
write it (plan §13: arming is the approval), as ``autonomy.job.definition``
is. ``scheduler.run`` and ``scheduler.fire-state`` are signed by the delegate
of the dashboard that ran them and declared ``@written_by("dashboard")``, as
``autonomy.job.run`` is: that delegate also signs the generic Settings
writes of every session the dashboard hosts, so the substrate refuses the
generic write path for these sets and only the engine writes them. Readers
act only on rows whose signature resolves to this dashboard's operator.
"""
from __future__ import annotations

from datetime import timedelta

from tools.dashboard.plugins.scheduler import model
from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    cache,
    field,
    home,
    indexed_payload,
    keyed_per_entity,
    publication_band,
    signer,
    written_by,
)

TASK_SET_ID = "scheduler.task"
ENABLE_SET_ID = "scheduler.enable"
FIRE_STATE_SET_ID = "scheduler.fire-state"
RUN_SET_ID = "scheduler.run"
SCHEMA_REVISION = 1

DEFAULT_MAX_RUNS_PER_HOUR = model.DEFAULT_MAX_RUNS_PER_HOUR


def _check_task_key(cls, key: str) -> None:
    if not model.TASK_ID_RE.match(str(key)):
        raise SchemaValidationError(
            f"{cls.__name__}: a task id is [a-z0-9][a-z0-9-]{{2,63}}; got {key!r}")


@publication_band(min="raw", max="curated")
@home("organization")
@keyed_per_entity(key_strategy="task_id")
class SchedulerTaskV1(SettingSchema):
    """One scheduled task or pipeline: when it runs and what it runs."""

    set_id = TASK_SET_ID
    schema_revision = SCHEMA_REVISION

    title: str = field(required=True, description="What the task is, in a few words")
    summary: str = field(default="", description="One or two sentences: why it runs")
    category: str = field(
        default="general",
        description="A free word the operator groups tasks by (release, "
                    "librarian, maintenance, digest, ...)")
    trigger: dict = field(
        required=True,
        description="When it runs. {kind:'schedule', every_min} | {kind:'schedule', "
                    "days[], at['HH:MM'], tz, grace_min?} makes a scheduled task; "
                    "{kind:'event', event, filter{}} makes a pipeline")
    target: dict = field(
        required=True,
        description="What it runs. {type:'agent_action', action, input?} | "
                    "{type:'job', job:'<workspace>:<name>'}")
    host: str = field(
        default="",
        description="The machine (pub) that fires and runs it; empty means the "
                    "machine of the member who enables it")
    max_runs_per_hour: int = field(
        default=DEFAULT_MAX_RUNS_PER_HOUR,
        description="At most this many runs start in any hour; more are recorded "
                    "'missed: rate limit' (a flood of events never becomes a flood of "
                    "paid runs). 1..600")
    account: str = field(
        default="pool",
        description="agent_action only: 'pool' (the launcher's headroom "
                    "ranking picks the account) or one account id")
    created_by: str = field(default="", description="Stamped by the route")
    created_at: str = field(default="", description="Stamped by the route")
    updated_by: str = field(default="", description="Stamped by the route")
    updated_at: str = field(default="", description="Stamped by the route")

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        _check_task_key(cls, key)

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        try:
            model.validate_task(payload)
        except model.TaskInvalid as exc:
            raise SchemaValidationError(f"{cls.__name__}: {exc}") from exc


_HISTORY_ELEMENT = {
    "act": {"type": "string", "required": True, "description": "enabled | disabled"},
    "by": {"type": "string", "required": True,
           "description": "The human principal: persona or operator subject"},
    "at": {"type": "string", "required": True, "description": "ISO time"},
    "task_sha256": {"type": "string", "description": "The definition enabled"},
    "host": {"type": "string", "description": "The host it was enabled on"},
}


@publication_band(min="raw", max="curated")
@home("organization")
@keyed_per_entity(key_strategy="task_id")
@signer("persona")
class SchedulerEnableV1(SettingSchema):
    """Whether a task runs, and exactly which definition: written only by
    the enable and disable routes. Enabling pins a copy of the definition,
    so a later edit (by an agent, say) never changes what runs unattended
    until a human enables the new one (plan §13.2)."""

    set_id = ENABLE_SET_ID
    schema_revision = SCHEMA_REVISION

    enabled: bool = field(required=True, description="Whether the task fires")
    host: str = field(default="", description="Machine pub that fires it")
    task_sha256: str = field(default="", description="sha256 of the pinned definition")
    pinned: dict = field(default_factory=dict,
                         description="The definition that runs, as enabled")
    enabled_at: str = field(default="", description="When it was last enabled (ISO)")
    fire_after: str = field(
        default="",
        description="No slot at or before this time fires (ISO): enabled_at, plus two "
                    "minutes when the task moved host, so the old host stops before "
                    "the new one starts (a missed slot over a duplicate run)")
    action_sha256: str = field(default="", description="sha256 of action_pin")
    action_pin: dict = field(
        default_factory=dict,
        description="agent_action targets: the agent action as it was when enabled "
                    "(prompt_template, model, workspace, ...). The scheduler runs this "
                    "copy, so editing the action does not change what an enabled task runs")
    history: list = field(default_factory=list, element=_HISTORY_ELEMENT,
                          description="Every enable and disable, oldest first")

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        _check_task_key(cls, key)

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        if payload.get("enabled"):
            if not payload.get("host") or not payload.get("task_sha256") \
                    or not payload.get("enabled_at"):
                raise SchemaValidationError(
                    "SchedulerEnableV1: an enabled task names its host, its "
                    "task_sha256 and enabled_at")
            pinned = payload.get("pinned") or {}
            try:
                model.validate_task(pinned)
            except model.TaskInvalid as exc:
                raise SchemaValidationError(f"SchedulerEnableV1: pinned: {exc}") from exc
            if model.task_sha(pinned) != payload["task_sha256"]:
                raise SchemaValidationError(
                    "SchedulerEnableV1: task_sha256 is not the pinned definition's")


@publication_band(min="raw", max="raw")
@home("machine")
@keyed_per_entity(key_strategy="org:task_id")
@signer("delegate")
@written_by("dashboard")
class SchedulerFireStateV1(SettingSchema):
    """What this host has fired for one task: the last slot (written
    BEFORE the run is created: a lost run self-heals at the next slot, a
    duplicate spends money, plan §1 row 10) and the events already seen."""

    set_id = FIRE_STATE_SET_ID
    schema_revision = SCHEMA_REVISION

    last_slot: str = field(default="", description="Newest slot fired or missed (YYYYmmddTHHMMZ)")
    last_fired_at: str = field(default="", description="ISO time of the last fire")
    seen_events: list = field(default_factory=list, element=str,
                              description="Ids of the newest events already started (≤200)")
    last_run: str = field(default="", description="Key of the newest run row")


_RUN_STEP = {
    "at": {"type": "string", "required": True, "description": "ISO time"},
    "text": {"type": "string", "required": True, "description": "What happened"},
}


@publication_band(min="raw", max="curated")
@home("organization")
@cache(ttl=timedelta(days=7))
@indexed_payload("status")
@keyed_per_entity(key_strategy="task_id:started_at")
@signer("delegate")
@written_by("dashboard")
class SchedulerRunV1(SettingSchema):
    """One run of a task: the audit record. Written when it starts and
    when it ends; at most a few writes per run (plan §7 rule 1)."""

    set_id = RUN_SET_ID
    schema_revision = SCHEMA_REVISION

    run_id: str = field(required=True,
                        description="Deterministic: s-<slot> or e-<event digest>")
    status: str = field(required=True, enum=list(model.RUN_STATUSES),
                        description="running | succeeded | failed | missed | refused")
    trigger: str = field(required=True, description="slot <id> | event <name> <id>")
    host: str = field(default="", description="Machine pub that ran it")
    task_sha256: str = field(default="", description="The pinned definition it ran")
    target: str = field(default="", description="The target in words")
    enabled_by: str = field(default="", description="Who enabled the definition it ran")
    dispatch_run_id: str = field(default="", description="agent_action: the dispatch run")
    job_run: str = field(default="", description="job: the autonomy.job.run key")
    job_holder: str = field(default="", description="job: its container and token name")
    caused_by: list = field(
        default_factory=list, element=str,
        description="The tasks whose runs led to the event that started this run "
                    "(a pipeline is never triggered by its own chain)")
    account: dict = field(default_factory=dict,
                          description="agent_action: the account chosen and why "
                                      "(the launcher's selection record)")
    reason: str = field(default="", description="Why it was missed, refused or failed")
    ended_at: str = field(default="", description="ISO time it ended")
    log: list = field(default_factory=list, element=_RUN_STEP,
                      description="What the scheduler did, in order")

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        task, sep, stamp = str(key).partition(":")
        _check_task_key(cls, task)
        if not sep or len(stamp) != 16 or not stamp.endswith("Z"):
            raise SchemaValidationError(
                f"SchedulerRunV1: a run is keyed <task>:<YYYYmmddTHHMMSSZ>; got {key!r}")

