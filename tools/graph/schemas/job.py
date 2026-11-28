"""Jobs: a workspace's deterministic command, started by ``graph job run``
(auto-9grfd, E6.1; design graph://5c028ad6-074 §6.1-6.2).

* ``autonomy.job.definition#1`` — what a job runs: the workspace whose
  mounts, environment and token it gets, and its argv. Signed by the
  operator's persona (``@signer("persona")``): a job may carry
  pre-approvals (the first, ``shared_folder_commit`` above the commit gate,
  scoped to named folders), so a definition nobody signed must never run.
  Keyed ``<workspace>:<name>``.
* ``autonomy.job.run#1`` — one run of a definition, written (and signed, by
  its delegate, unattended: ``@signer("delegate")``) by the dashboard that
  started it; a reader counts only rows whose signer resolves to its own
  operator (tools/dashboard/jobs.py): its holder (the name its container and token carry), its
  state and exit code, and the notes the job appends (its measured
  timings). Keyed ``<definition key>:<started_at>`` (``YYYYmmddTHHMMSSZ``,
  UTC): the start time is the key's, not repeated in the payload.

The holder is ``job-<workspace>-<name>-<YYYYmmddTHHMMSSZ>``: docker refuses
``:`` in a container name, and the container name is the token's session
name. A holder is looked up through a run row's ``holder``, never parsed.
"""

from __future__ import annotations

import re
from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    signer,
    written_by,
)

JOB_DEFINITION_SET_ID = "autonomy.job.definition"
JOB_DEFINITION_REVISION = 1
JOB_RUN_SET_ID = "autonomy.job.run"
JOB_RUN_REVISION = 1

#: A definition's workspace and name: what a docker container name accepts.
NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")
PRE_APPROVAL_TYPES = ("shared_folder_commit",)
RUN_STATES = ("running", "succeeded", "failed")

SYNOPSIS = {
    "summary": (
        "Jobs: a workspace's deterministic command (not an agent) started by "
        "graph job run with that workspace's mounts, environment and token. "
        "A definition is persona-signed and may pre-approve named shared "
        "folders' commits; each run is recorded with its state, exit code "
        "and the timings it notes."
    ),
    "nouns": ["job", "job run", "cron", "pre-approval", "git mirror"],
    "related_set_ids": ["autonomy.workspace#1", "autonomy.workspace.mount#3"],
}


def definition_key(workspace: str, name: str) -> str:
    return f"{workspace}:{name}"


def holder_for(workspace: str, name: str, started_at: str) -> str:
    """The run's holder: its container's name and its token's session name.
    *started_at* is ``YYYYmmddTHHMMSSZ``."""
    return f"job-{workspace}-{name}-{started_at}"


def _split_definition_key(key: str) -> tuple[str, str]:
    workspace, sep, name = str(key).partition(":")
    if not sep or not NAME_RE.fullmatch(workspace) or not NAME_RE.fullmatch(name):
        raise SchemaValidationError(
            f"a job definition is keyed <workspace>:<name>, each [A-Za-z0-9_.-]+; got {key!r}")
    return workspace, name


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="workspace_id:name",
                  key_references={"workspace_id": "autonomy.workspace"})
@signer("persona")
class JobDefinitionV1(SettingSchema):
    """A job: the workspace it runs as and its argv; signed by the operator."""

    set_id = JOB_DEFINITION_SET_ID
    schema_revision = JOB_DEFINITION_REVISION

    workspace: str = field(
        required=True,
        description="The workspace whose mounts, environment and token the job gets.",
    )
    argv: list = field(
        required=True,
        description="The command the job's container runs instead of a harness.",
    )
    pre_approvals: list = field(
        required=False,
        default_factory=list,
        description=(
            "Approvals given in advance, honoured only for this job's runs: "
            "[{type: 'shared_folder_commit', folders: ['<folder_id>', ..]}]."
        ),
    )

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        _split_definition_key(key)

    @classmethod
    def validate_keyed(cls, key: str, payload: Any) -> None:
        workspace, _name = _split_definition_key(key)
        if isinstance(payload, dict) and payload.get("workspace") != workspace:
            raise SchemaValidationError(
                f"{cls.__name__}: the key's workspace {workspace!r} is not the "
                f"payload's {payload.get('workspace')!r}")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if not NAME_RE.fullmatch(str(payload.get("workspace", ""))):
            raise SchemaValidationError(f"{cls.__name__}: 'workspace' must be [A-Za-z0-9_.-]+")
        argv = payload.get("argv")
        if not isinstance(argv, list) or not argv or not all(
                isinstance(a, str) and a for a in argv):
            raise SchemaValidationError(f"{cls.__name__}: 'argv' must be a non-empty list of strings")
        for approval in payload.get("pre_approvals") or []:
            if not isinstance(approval, dict) or approval.get("type") not in PRE_APPROVAL_TYPES:
                raise SchemaValidationError(
                    f"{cls.__name__}: a pre-approval's type must be one of {list(PRE_APPROVAL_TYPES)}")
            folders = approval.get("folders")
            if not isinstance(folders, list) or not folders or not all(
                    isinstance(f, str) and f for f in folders):
                raise SchemaValidationError(
                    f"{cls.__name__}: a pre-approval names a non-empty list of folders")


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="definition_key:started_at")
@written_by("dashboard")
@signer("delegate")
class JobRunV1(SettingSchema):
    """One run of a job definition, written by the dashboard that started it."""

    set_id = JOB_RUN_SET_ID
    schema_revision = JOB_RUN_REVISION

    definition: str = field(required=True, description="The definition's key, <workspace>:<name>.")
    holder: str = field(
        required=True,
        description="job-<workspace>-<name>-<started_at>: the container's and token's name.",
    )
    container: str = field(required=False, description="The container id, once it started.")
    state: str = field(required=True, description="running, succeeded or failed.")
    exit_code: int = field(
        required=False,
        description="The container's exit status, once ended; absent when no container "
                    "exit status was obtained (the run is then failed).")
    ended_at: str = field(required=False, description="YYYYmmddTHHMMSSZ, UTC, once ended.")
    notes: list = field(
        required=False,
        default_factory=list,
        description="What the run reports, in order: its measured timings, a pre-approved commit.",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if payload.get("state") not in RUN_STATES:
            raise SchemaValidationError(f"{cls.__name__}: 'state' must be one of {list(RUN_STATES)}")
