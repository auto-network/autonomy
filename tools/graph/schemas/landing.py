"""``autonomy.landing.request#1`` and ``autonomy.landing.home#1``: each change
handed over for landing, and the one machine that keeps these records
(tools/landing/record.py; the operator's sketch graph://b741f332-a61).

A request is one row, written by one machine, so a hold and the merge it must
stop are never two copies that have not met. The privacy verdict is not in it:
it is read where it is (``autonomy.disclosure.verdict``), by each commit's key.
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

LANDING_REQUEST_SET_ID = "autonomy.landing.request"
LANDING_REQUEST_REVISION = 1
LANDING_HOME_SET_ID = "autonomy.landing.home"
LANDING_HOME_REVISION = 1

#: ``unrecognised``: a person closed it, because it reached master in a form
#: that is not the changes it names; watch mode never closes one as that.
STATES = ("waiting", "landed", "unrecognised", "withdrawn")
ID_RE = re.compile(r"\d{8}T\d{6}-[0-9a-f]{10}")

SYNOPSIS = {
    "summary": (
        "A change handed over for landing: who asked, its commits, its reviews, "
        "holds and test results, and where it landed."
    ),
    "nouns": ["landing", "landing request", "hold", "review", "finished code"],
    "related_set_ids": ["autonomy.disclosure.verdict#1"],
}

_ITEMS = {
    "commits": {"sha", "key", "title"},
    "reviews": {"by", "at", "clear", "note"},
    "holds": {"by", "at", "why", "lifted_by", "lifted_at"},
    "tests": {"by", "at", "passed", "failed", "note"},
}


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="request_id")
@written_by("dashboard")
@signer("delegate")
class LandingRequestV1(SettingSchema):
    """One change handed over for landing."""

    set_id = LANDING_REQUEST_SET_ID
    schema_revision = LANDING_REQUEST_REVISION

    author: str = field(required=True, description="The session that wrote it, name@machine.")
    repo: str = field(required=True, description="The repository's name.")
    commits: list = field(required=True, description="[{sha, key, title}], oldest first; key names the change.")
    note: str = field(default="", description="What the author says about it.")
    requested_at: str = field(required=True, description="ISO-8601, UTC.")
    base: str = field(default="", description="Master when it was asked for: only what came onto it since can be its landing.")
    state: str = field(required=True, description="waiting, landed, unrecognised or withdrawn.")
    reviews: list = field(default_factory=list, description="[{by, at, clear, note}], oldest first.")
    holds: list = field(default_factory=list, description="[{by, at, why, lifted_by, lifted_at}].")
    tests: list = field(default_factory=list, description="[{by, at, passed, failed, note}]: what a session reported.")
    landed: list = field(default_factory=list, description="The commits it became on master.")
    ended_at: str = field(default="", description="When it landed, or was seen on master, or was withdrawn.")
    would_land_at: str = field(default="", description=(
        "The first moment nothing stopped it. The program would have landed it then; kept whatever came after."))
    seen_as: list = field(default_factory=list,
                          description="Commits on master with its messages, but not its changes. It stays open.")
    stopped_by: list = field(default_factory=list,
                             description="What still stopped it when it landed; empty: the program would have too.")

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if not ID_RE.fullmatch(str(key)):
            raise SchemaValidationError(f"{cls.__name__}: not a request id: {key!r}")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if payload.get("state") not in STATES:
            raise SchemaValidationError(f"{cls.__name__}: 'state' must be one of {list(STATES)}")
        if not payload.get("commits"):
            raise SchemaValidationError(f"{cls.__name__}: a request names at least one commit")
        for name, fields in _ITEMS.items():
            for item in payload.get(name) or []:
                if not isinstance(item, dict) or set(item) != fields:
                    raise SchemaValidationError(f"{cls.__name__}: each of {name!r} has exactly {sorted(fields)}")


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="org_slug")
@written_by("dashboard")
class LandingHomeV1(SettingSchema):
    """The machine that lands an organization's code and keeps its requests,
    and whose review counts. Set by the operator's authority on that machine
    (``graph landing home``); no machine takes the role by itself."""

    set_id = LANDING_HOME_SET_ID
    schema_revision = LANDING_HOME_REVISION

    machine_pub: str = field(required=True, description="That machine's roster key.")
    reviewers: list = field(default_factory=list,
                            description="The sessions whose review counts, name@machine. The operator's always does.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not all(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+@[^@\s]+", name)
                   for name in payload.get("reviewers") or []):
            raise SchemaValidationError(f"{cls.__name__}: reviewers are sessions, name@machine")
