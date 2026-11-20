"""Every approval kind that can reach Central has a registered review there
(auto-jhf3a).

Central (static/js/components/central-attention.js) opens an approval only
through a dialog registered in SHARED_REVIEWS (commit signing through its own
COMMIT_SIGN_REVIEW). There is no generic review panel: a kind whose
renderer_id is missing there would show only "This approval can't be shown
here". This test is what keeps that from happening to a real kind: every kind
the production registry enables, or the HTTP bridge claims, must be listed.
"""

from __future__ import annotations

import re
from pathlib import Path

from tools.dashboard import attention_routes

CENTRAL = Path(__file__).resolve().parents[1] / "static/js/components/central-attention.js"


def _central_reviews(source: str) -> set[str]:
    shared = re.search(r"const SHARED_REVIEWS = new Set\(\[(.*?)\]\);", source, re.S)
    commit = re.search(r"const COMMIT_SIGN_REVIEW = '([^']+)';", source)
    assert shared and commit, "central-attention.js no longer declares SHARED_REVIEWS / COMMIT_SIGN_REVIEW"
    return set(re.findall(r"'([^']+)'", shared.group(1))) | {commit.group(1)}


def _missing(reviews: set[str]) -> list[str]:
    runtime = attention_routes.approval_runtime()
    return sorted(
        f"{kind} ({registration.renderer_id})"
        for kind, registration in runtime.approvals.registry.kinds.items()
        if (registration.runtime is not None or runtime.approval_http.claims_kind(kind))
        and registration.renderer_id not in reviews
    )


def test_every_kind_that_reaches_central_has_its_review_registered():
    reviews = _central_reviews(CENTRAL.read_text())
    assert _missing(reviews) == [], (
        "add these renderer ids to SHARED_REVIEWS in central-attention.js "
        "(runbook graph://f0aa5794-fe1)")
    # Negative case in the same run: the check sees one entry removed.
    assert _missing(reviews - {"approval.org_invite.review"}) == [
        "org_invite (approval.org_invite.review)"]
