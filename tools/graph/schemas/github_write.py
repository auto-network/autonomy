"""``autonomy.machine.github-write#1`` — THIS machine's record of each gh
command it ran for an approved ``github_write`` request (auto-kwb7h).

The Central approval replicates to every personal machine; only the machine
whose session asked (its frozen ``result_destination_id``) holds the staged
files and runs the command, and this row makes it run once: it is written
``claimed`` before gh is started and completed ``done`` (gh ran; its exit code
and output are kept for the requester) or ``failed`` (gh could not be run)
after. A ``claimed`` row found later means the process stopped mid-way; it
becomes ``unknown`` and is not retried, since the write may have reached
GitHub.

Machine-homed: the row records a side effect of this machine's dashboard.
Key: the Central approval id.
"""
from __future__ import annotations

from .registry import SettingSchema, field, home, keyed_per_entity, publication_band

GITHUB_WRITE_SET_ID = "autonomy.machine.github-write"
GITHUB_WRITE_REVISION = 1
WRITE_STATES = ("claimed", "done", "failed", "unknown")

SYNOPSIS = {
    "summary": (
        "This machine's once-only record of a gh command run for an approved "
        "github_write request: claimed before gh starts, then done (with its exit "
        "code and output), failed or unknown. Machine-homed, keyed by the Central "
        "approval id."
    ),
    "nouns": ["github write", "gh broker approval", "github write journal"],
    "related_set_ids": [
        "autonomy.central.approval-request#1",
        "autonomy.github.gh-rule#1",
    ],
}


@home("machine")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="approval_id")
class GithubWriteV1(SettingSchema):
    """One approved gh command's outcome on this machine."""

    set_id = GITHUB_WRITE_SET_ID
    schema_revision = GITHUB_WRITE_REVISION

    state: str = field(required=True, enum=list(WRITE_STATES),
                       description="claimed (before gh starts) | done | failed | unknown")
    claimed_at: float = field(required=True, description="Epoch seconds the run was claimed.")
    owner_pid: int = field(required=False, description="The claiming process, while it runs.")
    owner_start: str = field(required=False, description="That process's start time.")
    finished_at: float = field(required=False, description="Epoch seconds the outcome was recorded.")
    exit_code: int = field(required=False, description="gh's exit code (done).")
    stdout_b64: str = field(required=False, description="gh's standard output, base64, bounded.")
    stderr: str = field(required=False, description="gh's standard error, bounded.")
    error: str = field(required=False, description="Why gh was not run, or why the outcome is unknown.")
