"""Schema: ``autonomy.github.ci-source#1``.

Where the dashboard reads one repository's CI results (auto-f8tm8). A
fine-grained GitHub token cannot read check runs (GitHub offers no Checks
permission for one; graph://9451355b-790), so ``gh pr checks``, its
``--watch`` and the dashboard's pull-request tracking read every source the
organization's credentials can read, merged by the pull request's head commit
(tools/dashboard/ci_checks.py):

- ``statuses``: GitHub commit statuses (the token's ``statuses`` permission);
- ``actions``: GitHub Actions workflow runs and their jobs (``actions``);
- ``circleci``: CircleCI's own API, with the read-only CircleCI token in the
  organization's audited vault entry ``<org>:circleci.token``, opened by the
  dashboard and never released to the session;
- ``check_runs``: GitHub check runs, for a credential that can read them.

A repository with no row reads ``statuses`` and ``actions``.

Organization-homed, keyed by the repository as ``owner/name`` in lower case.
The row chooses sources only, never a credential: the CircleCI entry is
fixed, so a row a session writes can change what is shown and nothing else.
"""

from __future__ import annotations

import re

from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)


SET_ID = "autonomy.github.ci-source"
SCHEMA_REVISION = 1
SOURCES = ("statuses", "actions", "circleci", "check_runs")
DEFAULT_SOURCES = ("statuses", "actions")
#: The audited vault entry, in the row's organization, the CircleCI source reads.
CIRCLECI_ENTRY = "circleci.token"


SYNOPSIS = {
    "summary": (
        "Which CI sources the dashboard reads for one GitHub repository's "
        "checks: commit statuses, Actions, CircleCI (with the organization's "
        "circleci.token vault entry) or check runs."
    ),
    "nouns": [
        "ci source", "gh pr checks", "circleci", "github actions",
        "commit statuses", "check runs",
    ],
    "related_set_ids": [
        "autonomy.github.credential#1",
        "autonomy.vault.audited#1",
    ],
}

_KEY_RE = re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+")


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="repository")
class GithubCiSourceV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    sources: list[str] = field(
        required=True,
        description=(
            "The sources to read, from ``statuses``, ``actions``, "
            "``circleci`` and ``check_runs``."
        ),
    )

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if not _KEY_RE.fullmatch(key or ""):
            raise SchemaValidationError(
                f"{cls.__name__}: the key is the repository as owner/name in "
                f"lower case, got {key!r}")

    @classmethod
    def validate(cls, payload) -> None:
        super().validate(payload)
        extra = sorted(set(payload) - {"sources"})
        if extra:
            # Above all a credential: the row must never choose a secret.
            raise SchemaValidationError(
                f"{cls.__name__}: unknown field(s) {extra}; the row names "
                "sources only")
        sources = payload.get("sources") or []
        unknown = [s for s in sources if s not in SOURCES]
        if not sources or unknown:
            raise SchemaValidationError(
                f"{cls.__name__}: sources names one or more of {', '.join(SOURCES)}"
                + (f"; unknown: {', '.join(map(str, unknown))}" if unknown else ""))
