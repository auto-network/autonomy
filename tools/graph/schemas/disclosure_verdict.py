"""``autonomy.disclosure.verdict#1`` — what a disclosure scan found in one change
(auto-o90p7; design graph://af863e80-ae6 §9.2).

Keyed by ``tools.disclosure.scan_key``: the change's diff and message, not its
commit id, so the verdict survives the cherry-pick that lands it and lapses
when the change is edited. A rescan of the same content replaces the row.

Only the dashboard writes it, for the scanner job that calls it
(tools/disclosure/verdicts.py): a session that could write one could clear its
own commit.

A finding names the class of the value and where it is, never the value: the
row replicates to every machine of the organization.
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

DISCLOSURE_VERDICT_SET_ID = "autonomy.disclosure.verdict"
DISCLOSURE_VERDICT_REVISION = 1

VERDICTS = ("clear", "blocked")
SEVERITIES = ("BLOCKER", "MUST-FIX", "LOW", "INFO")
#: The severities that block: a verdict is ``blocked`` exactly when one is present.
BLOCKING = frozenset({"BLOCKER", "MUST-FIX"})
CATEGORIES = tuple(f"C{n}" for n in range(1, 9))
KEY_RE = re.compile(r"(?:[0-9a-f]{40}|empty)\.[0-9a-f]{64}")
_FINDING_FIELDS = frozenset({"severity", "category", "location", "summary"})

SYNOPSIS = {
    "summary": (
        "The disclosure scan's verdict on one change, keyed by its diff and "
        "message: clear or blocked, with each finding's severity, category and "
        "location, never the private value itself."
    ),
    "nouns": ["disclosure", "disclosure scan", "verdict", "public repository"],
    "related_set_ids": [],
}


@home("organization")
@publication_band(min="raw", max="raw")
@keyed_per_entity(key_strategy="disclosure_scan_key")
@written_by("dashboard")
@signer("delegate")
class DisclosureVerdictV1(SettingSchema):
    """The verdict of one disclosure scan."""

    set_id = DISCLOSURE_VERDICT_SET_ID
    schema_revision = DISCLOSURE_VERDICT_REVISION

    verdict: str = field(required=True, description="clear, or blocked when a finding is BLOCKER or MUST-FIX.")
    findings: list = field(
        required=True,
        description=(
            "[{severity: BLOCKER|MUST-FIX|LOW|INFO, category: C1..C8, location: "
            "'<path>:<line>' or 'commit message', summary: the class of the value, never the value}]."
        ),
    )
    commit: str = field(required=True, description="The commit that was scanned; for people, never a lookup key.")
    session: str = field(required=True, description="The session that is told what was found.")
    rubric: str = field(required=True, description="The version of the rules it was judged by, e.g. 2026-12-23.3.")
    scanned_at: str = field(required=True, description="ISO-8601, UTC.")
    places: dict = field(default=None, description=(
        "{commit message, path or path:line: one sentence}, for the message and each document, sample, long text "
        "and run of figures the change adds: could it be "
        "copied from something real, and what speaks for or against it. Never the value."))
    readers: list = field(default=None, description="The scanner jobs that judged it by these rules, by container name.")
    needs_two: bool = field(default=None, description=(
        "True when the change adds to a document or a sample: it is published only when two readers have read it."))
    authors: list = field(default=None, description=(
        "The sessions that wrote the change, by its own trailers. None of them lifts its stop."))
    first: dict = field(default=None, description=(
        "{findings, places} of the first of two readers: how often one alone misses is counted by it."))
    lifted: dict = field(default=None, description=(
        "{by, why, at}: a reviewer or the operator read what stopped it, and it is a false alarm. Only of a blocked "
        "verdict, and never of one that found a key or a password (C1)."))
    earlier: list = field(default=None, description=(
        "The verdicts on this change under older rules, oldest first: "
        "[{verdict, findings, rubric, scanned_at}]. Absent when there were none."))

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if not KEY_RE.fullmatch(str(key)):
            raise SchemaValidationError(
                f"{cls.__name__}: key is tools.disclosure.scan_key's <patch id>.<message sha-256>; got {key!r}")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            raise SchemaValidationError(f"{cls.__name__}: payload must be a dict")
        verdict, findings = payload.get("verdict"), payload.get("findings")
        if verdict not in VERDICTS:
            raise SchemaValidationError(f"{cls.__name__}: 'verdict' must be one of {list(VERDICTS)}")
        if not isinstance(findings, list):
            raise SchemaValidationError(f"{cls.__name__}: 'findings' must be a list")
        for finding in findings:
            cls._validate_finding(finding)
        places = payload.get("places")
        if places is not None and not (isinstance(places, dict) and all(
                isinstance(text, str) and text.strip() for pair in places.items() for text in pair)):
            raise SchemaValidationError(f"{cls.__name__}: 'places' is {{place: sentence}}")
        for name in ("readers", "authors"):
            names = payload.get(name)
            if names is not None and not (isinstance(names, list) and all(isinstance(n, str) and n for n in names)):
                raise SchemaValidationError(f"{cls.__name__}: {name!r} is a list of names")
        if payload.get("needs_two") not in (None, True):
            raise SchemaValidationError(f"{cls.__name__}: 'needs_two' is true or absent")
        first = payload.get("first")
        if first is not None:
            if not isinstance(first, dict) or set(first) != {"findings", "places"} \
                    or not isinstance(first["findings"], list) or not isinstance(first["places"], dict):
                raise SchemaValidationError(f"{cls.__name__}: 'first' is {{findings, places}}")
            for finding in first["findings"]:
                cls._validate_finding(finding)
        lifted = payload.get("lifted")
        if lifted is not None and (
                not isinstance(lifted, dict) or set(lifted) != {"by", "why", "at"}
                or not all(isinstance(text, str) and text.strip() for text in lifted.values())
                or verdict != "blocked" or any(finding["category"] == "C1" for finding in findings)):
            raise SchemaValidationError(
                f"{cls.__name__}: 'lifted' is {{by, why, at}} of a blocked verdict without a C1 finding")
        earlier = payload.get("earlier")
        if earlier is not None and not isinstance(earlier, list):
            raise SchemaValidationError(f"{cls.__name__}: 'earlier' must be a list")
        for past in earlier or []:
            if not isinstance(past, dict) or set(past) != {"verdict", "findings", "rubric", "scanned_at"} \
                    or not isinstance(past["findings"], list):
                raise SchemaValidationError(f"{cls.__name__}: an earlier verdict is {{verdict, findings, rubric, scanned_at}}")
            for finding in past["findings"]:
                cls._validate_finding(finding)
        blocking = any(finding["severity"] in BLOCKING for finding in findings)
        if (verdict == "blocked") != blocking:
            raise SchemaValidationError(
                f"{cls.__name__}: 'verdict' is blocked exactly when a finding is BLOCKER or MUST-FIX")

    @classmethod
    def _validate_finding(cls, finding: Any) -> None:
        if not isinstance(finding, dict) or set(finding) != _FINDING_FIELDS:
            raise SchemaValidationError(
                f"{cls.__name__}: a finding has exactly {sorted(_FINDING_FIELDS)}")
        if finding["severity"] not in SEVERITIES or finding["category"] not in CATEGORIES:
            raise SchemaValidationError(
                f"{cls.__name__}: a finding's severity is one of {list(SEVERITIES)}, "
                f"its category one of {list(CATEGORIES)}")
        if not all(isinstance(finding[name], str) and finding[name].strip()
                   for name in ("location", "summary")):
            raise SchemaValidationError(f"{cls.__name__}: a finding needs a location and a summary")
