"""autonomy.disclosure.verdict#1 accepts only a coherent verdict (auto-o90p7)."""

from __future__ import annotations

import pytest

from tools.graph.schemas.disclosure_verdict import (
    DISCLOSURE_VERDICT_REVISION,
    DISCLOSURE_VERDICT_SET_ID,
    DisclosureVerdictV1,
)
from tools.graph.schemas.registry import SchemaValidationError, validate_payload

FINDING = {"severity": "MUST-FIX", "category": "C2", "location": "tools/x.py:12",
           "summary": "a client's product name"}


def _payload(**changes):
    return {"verdict": "blocked", "findings": [FINDING], "commit": "a" * 40,
            "session": "auto-0101-000000", "rubric": "2026-10-17",
            "scanned_at": "2026-12-23T01:00:00Z", **changes}


LIFTED = {"by": "auto-r@SJC", "why": "It is made up.", "at": "2026-12-23T02:00:00Z"}
PAST = {"verdict": "blocked", "findings": [FINDING], "rubric": "2026-10-16", "scanned_at": "2026-12-22T01:00:00Z"}


@pytest.mark.parametrize("payload", [
    _payload(),
    _payload(findings=[{**FINDING, "location": "commit message", "severity": "BLOCKER"}]),
    _payload(verdict="clear", findings=[]),
    _payload(verdict="clear", findings=[{**FINDING, "severity": "LOW"}]),
    _payload(verdict="clear", findings=[], earlier=[PAST]),
    _payload(places={"docs/loans.md": "Made up for this test."}),
    _payload(lifted=LIFTED, first={"findings": [], "places": {}}),
    _payload(verdict="clear", findings=[], readers=["one"], needs_two=True, authors=["auto-a"]),
])
def test_accepts(payload):
    validate_payload(DISCLOSURE_VERDICT_SET_ID, DISCLOSURE_VERDICT_REVISION, payload)


@pytest.mark.parametrize("payload", [
    _payload(value="the private value"),
    _payload(findings=[{**FINDING, "value": "the private value"}]),
    _payload(findings=[{k: v for k, v in FINDING.items() if k != "location"}]),
    _payload(findings=[{**FINDING, "location": " "}]),
    _payload(findings=[{**FINDING, "category": "C9"}]),
    _payload(findings=[{**FINDING, "severity": "HIGH"}]),
    _payload(verdict="clear"),
    _payload(findings=[]),
    _payload(findings=[{**FINDING, "severity": "INFO"}]),
    _payload(verdict="unsure"),
    _payload(earlier={}),
    _payload(places=["docs/loans.md"]),
    _payload(needs_two="yes"),
    _payload(authors=[""]),
    _payload(readers="one"),
    _payload(first={"findings": []}),
    _payload(lifted={"by": "auto-r@SJC", "why": "Made up."}),
    _payload(verdict="clear", findings=[], lifted=LIFTED),
    _payload(findings=[{**FINDING, "category": "C1"}], lifted=LIFTED),
    _payload(places={"docs/loans.md": " "}),
    _payload(earlier=[{**PAST, "value": "the private value"}]),
    _payload(earlier=[{**PAST, "findings": [{**FINDING, "value": "the private value"}]}]),
    {k: v for k, v in _payload().items() if k != "commit"},
])
def test_rejects(payload):
    with pytest.raises(SchemaValidationError):
        validate_payload(DISCLOSURE_VERDICT_SET_ID, DISCLOSURE_VERDICT_REVISION, payload)


def test_the_key_is_a_scan_key():
    DisclosureVerdictV1.validate_member_key("a" * 40 + "." + "b" * 64)
    DisclosureVerdictV1.validate_member_key("empty." + "b" * 64)
    with pytest.raises(SchemaValidationError):
        DisclosureVerdictV1.validate_member_key("a" * 40)
