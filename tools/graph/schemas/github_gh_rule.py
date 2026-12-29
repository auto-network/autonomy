"""Schema: ``autonomy.github.gh-rule#1``.

One rule of the classifier the dashboard's gh broker applies to a ``gh``
command a session forwards (auto-l3j2q; tiers auto-tga0o, design
graph://96a69f45-524). A rule names the command shape and its tier:

- ``read``: runs host-side with the member's token, scoped to the session
  workspace's repositories;
- ``routine_write`` / ``gated_write``: pull-request writes that run directly,
  and consequential writes that wait for the member's approval (auto-kwb7h;
  refused until it lands);
- ``refuse``: never served (credential and local-auth commands).

The rules shipped in code (``tools/dashboard/gh_broker.SEED_RULES``, from the
auto-tga0o inventory) are the defaults; a row of this set in the session's
organization with the same key replaces that rule, and a row with a new key
adds one. A command no rule matches is a gated write.

Organization-homed: an organization decides how its members' sessions may use
GitHub.
"""

from __future__ import annotations

from typing import Literal

from .registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    written_by,
)


SET_ID = "autonomy.github.gh-rule"
SCHEMA_REVISION = 1


SYNOPSIS = {
    "summary": (
        "One rule of the gh broker's classifier: a gh command shape (a "
        "subcommand, or a gh api method and route, or a GraphQL mutation) "
        "and its tier: read, routine_write, gated_write or refuse."
    ),
    "nouns": [
        "gh broker", "gh rule", "gh classifier", "github command tier",
        "gh api route",
    ],
    "related_set_ids": [
        "autonomy.github.credential#1",
    ],
}


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="rule_id")
@written_by("operator")
class GithubGhRuleV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    tier: Literal["read", "routine_write", "gated_write", "refuse"] = field(
        required=True,
        description="What the broker does with a matching command.",
    )
    command: str = field(
        required=True,
        description=(
            "The gh subcommand path, for example ``pr view`` or ``auth``, or "
            "``api`` for a ``gh api`` route."
        ),
    )
    flags: list[str] = field(
        required=False,
        description=(
            "When set, the rule matches only a command carrying one of these "
            "flags (``--approve``); such a rule wins over one without flags."
        ),
    )
    method: str = field(
        required=False,
        description=(
            "``gh api`` only: the HTTP method (``GET``, ``POST``, ...), or "
            "``*`` for any. The method is gh's: GET unless -X names one or a "
            "field or --input makes it POST."
        ),
    )
    path: str = field(
        required=False,
        description=(
            "``gh api`` only: a regular expression matched against the whole "
            "route, without the leading slash or the query, for example "
            "``repos/[^/]+/[^/]+/pulls/\\d+``. ``graphql`` matches the "
            "GraphQL endpoint."
        ),
    )
    mutation: str = field(
        required=False,
        description=(
            "``gh api graphql`` only: a mutation field name "
            "(``resolveReviewThread``), or ``*`` for a query with no "
            "mutation. A mutation document is classified by its mutation "
            "fields; one without a rule makes the whole document a gated write."
        ),
    )
    message: str = field(
        required=False,
        description="Shown to the session when the rule refuses the command.",
    )
