"""``shared_folder_commit``: the operator reviews what the host measured,
never what the request claims (graph://0fba493b-78d v8, requirement 3)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import shared_folder_commit_central as central
from tools.dashboard import shared_folder_host
from tools.dashboard.approval_kind_registry import PRODUCTION_APPROVAL_REGISTRY
from tools.dashboard.approval_service import ApprovalRequestRefused
from tools.dashboard.shared_folder_host import COMMIT_APPROVAL_BYTES, Holding, Prepared

ORG, FID, SESSION = "autonomy", "librarian-db", "auto-1"


def _context():
    return SimpleNamespace(approval_id="ap-1", requester_ref={"label": f"{SESSION} · Home"},
                           requester_principal_kind="org_session", requester_org=ORG)


@pytest.fixture
def held(monkeypatch):
    holding = Holding(ORG, FID, SESSION, state="held", base="1" * 64, base_generation=4)
    holding.commit = Prepared("c-1", "1" * 64, "2" * 64, Path("/d"), "3" * 64,
                              COMMIT_APPROVAL_BYTES + 1, 9_000_000_000, ["graph.db"], [], False, 0.0)
    host = SimpleNamespace(holding=lambda o, f, s: holding if (o, f, s) == (ORG, FID, SESSION) else None)
    monkeypatch.setattr(shared_folder_host, "_host", host)
    monkeypatch.setattr(central, "_requesting_session", lambda context: SESSION)
    return holding


def test_the_kind_is_registered_for_sessions_with_operator_authority():
    registration = PRODUCTION_APPROVAL_REGISTRY.kinds[central.KIND]
    assert registration.requester_policy.value == "session_principal"
    assert registration.authority_requirement.value == "operator_session"
    assert registration.renderer_id == central.RENDERER_ID


def test_the_plan_freezes_the_hosts_measurement(held):
    plan = central._planner(_context(), {"commit_id": "c-1", "folder": FID, "org_slug": ORG})
    assert plan.request["commit_bytes"] == COMMIT_APPROVAL_BYTES + 1
    assert plan.request["limit_bytes"] == COMMIT_APPROVAL_BYTES
    assert plan.request["parent_generation"] == 4 and plan.request["new_generation"] == 5
    assert plan.request["files"] == ["graph.db"] and plan.request["session"] == SESSION
    assert plan.safe_review["folder"] == FID


@pytest.mark.parametrize("body", [
    {"commit_id": "c-1", "folder": FID, "commit_bytes": 5},      # a size is not the body's to give
    {"commit_id": "c-other", "folder": FID},
    {"commit_id": "c-1", "folder": "another-folder"},
])
def test_the_plan_refuses_anything_but_a_prepared_commit_of_this_session(held, body):
    with pytest.raises(ApprovalRequestRefused):
        central._planner(_context(), body)


def test_a_commit_within_the_limit_is_not_put_to_the_operator(held):
    held.commit.delta_bytes = COMMIT_APPROVAL_BYTES
    with pytest.raises(ApprovalRequestRefused, match="within the limit"):
        central._planner(_context(), {"commit_id": "c-1", "folder": FID})


def test_decisions_carry_nothing():
    assert central._validate_decision(None, {}, {}, True) == {}
    with pytest.raises(ValueError):
        central._validate_decision(None, {}, {"x": 1}, True)
