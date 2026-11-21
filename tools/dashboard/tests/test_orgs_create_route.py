"""POST /api/orgs — the org-SHELL route contract (auto-jdba4, I1).

The route creates the organization shell and nothing else. It takes no
passphrase: the org root is generated and the founding batch signed in the
operator's browser, then folded by ``POST /api/network/ledger/found``. The
enumeration guard in ``test_i1_no_passphrase_ingress.py`` holds the wire rule
for every route; these tests hold this route's behaviour.
"""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.graph import org_ops


@pytest.fixture
def client(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB
    from tools.dashboard import server

    GraphDB.close_all_pooled()
    # Orgs-tree hermeticity, no GRAPH_DB pin: shell creation writes to the
    # created org's OWN db, which a pin would contradict and the fail-loud
    # resolver refuses. delenv guards ambient leaks.
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db(
        "personal", type_="personal", path=orgs / "personal.db"
    ).close()
    app = Starlette(routes=[Route("/api/orgs", server.api_orgs_create, methods=["POST"])])
    with TestClient(app) as c:
        yield c
    GraphDB.close_all_pooled()


def test_missing_slug_is_400(client):
    r = client.post("/api/orgs", json={})
    assert r.status_code == 400
    assert "slug" in r.json()["error"]


def test_creating_a_shell_needs_no_passphrase(client):
    """The whole point of auto-jdba4: founding no longer costs a password."""
    r = client.post("/api/orgs", json={"slug": "acme"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["org"]["slug"] == "acme"
    # The stable orgs.id the browser must bind into genesis (D21).
    assert body["org"]["id"]
    # The shell is explicitly NOT founded -- the browser does that next.
    assert body["founded"] is False
    assert any(o.slug == "acme" for o in org_ops.list_orgs())


def test_no_identity_needs_to_be_enrolled_server_side(client):
    """No personal identity exists in this fixture, and the shell still creates.

    The personal root is the browser's business now; the server has no reason
    to consult it, which is exactly why it no longer holds the passphrase.
    """
    assert client.post("/api/orgs", json={"slug": "shellonly"}).status_code == 201


def test_a_passphrase_in_the_body_is_never_used(client):
    """A stale client sending the old field must not get the old behaviour.

    It is not an error -- the field is simply not part of the contract -- but
    nothing may decrypt with it, and the result is the same inert shell.
    """
    r = client.post(
        "/api/orgs", json={"slug": "acme", "personal_password": "anything-at-all"}
    )
    assert r.status_code == 201, r.text
    assert r.json()["founded"] is False


def test_an_unfounded_shell_is_a_retryable_target(client):
    """The two-call window (auto-jdba4): a failed founding strands nothing."""
    first = client.post("/api/orgs", json={"slug": "acme"})
    assert first.status_code == 201
    # The browser's founding call failed / the tab closed. Try again.
    again = client.post("/api/orgs", json={"slug": "acme"})
    assert again.status_code == 201, again.text
    # Same organization, same stable id -- so a genesis signed against the
    # first response is still valid against this one.
    assert again.json()["org"]["id"] == first.json()["org"]["id"]


def test_invalid_slug_is_400(client):
    assert client.post("/api/orgs", json={"slug": "Not A Slug"}).status_code == 400


def test_typed_name_resolves_after_create_even_if_resolved_before(client):
    """Windows walkthrough, 2026-09-26: the Welcome tile showed the slug
    ``windows-test-org`` for an org typed as "Windows Test Org". The Welcome
    page polls the org list before the org exists, which caches "no
    override"; the shell route writes the identity row outside the Settings
    API, so nothing dropped that cache. The route now invalidates it."""
    from agents import workspace_settings
    from tools.dashboard.org_identity import resolve_org_identity

    workspace_settings.invalidate_caches()
    assert resolve_org_identity("windows-test-org")["name"] == "windows-test-org"
    r = client.post("/api/orgs", json={
        "slug": "windows-test-org", "type": "shared",
        "identity": {"name": "Windows Test Org", "color": "#6C63FF", "type": "shared"},
    })
    assert r.status_code == 201, r.text
    assert resolve_org_identity("windows-test-org")["name"] == "Windows Test Org"


ORG_ID = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"


class _Desk:
    """The org_create desk's founding check, as a stub: the approval
    semantics are tested in test_org_create_central.py."""

    def __init__(self, refusal=None):
        self.refusal, self.calls = refusal, []

    def authorize_founding(self, *args):
        from tools.dashboard.org_create_central import OrgCreateRefused
        self.calls.append(args)
        if self.refusal:
            raise OrgCreateRefused(self.refusal)


@pytest.fixture
def desk(monkeypatch):
    from types import SimpleNamespace
    from tools.dashboard import attention_routes

    stub = _Desk()
    monkeypatch.setattr(attention_routes, "approval_runtime",
                        lambda: SimpleNamespace(org_create_desk=stub))
    return stub


def test_an_approved_founding_gets_the_frozen_id(client, desk):
    """createOrganization passes the id and approval an org_create Grant froze."""
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": ORG_ID,
                                       "approval_id": "central-abc"})
    assert r.status_code == 201, r.text
    assert r.json()["org"]["id"] == ORG_ID
    assert org_ops.get_org("ember").id == ORG_ID
    assert desk.calls == [("central-abc", "ember", ORG_ID, "shared", None)]


def test_an_id_without_an_approval_granted_here_creates_nothing(client, desk):
    desk.refusal = "this organization is founded on another machine"
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": ORG_ID,
                                       "approval_id": "central-abc"})
    assert r.status_code == 409
    assert "another machine" in r.json()["error"]
    assert org_ops.get_org("ember") is None


def test_malformed_org_id_is_400(client, desk):
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": "not-a-uuid",
                                       "approval_id": "central-abc"})
    assert r.status_code == 400
    assert org_ops.get_org("ember") is None


def test_org_id_conflicting_with_an_existing_store_is_409(client, desk):
    assert client.post("/api/orgs", json={"slug": "ember"}).status_code == 201
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": ORG_ID,
                                       "approval_id": "central-abc"})
    assert r.status_code == 409


# ── a browser-minted id (auto-awyxd D1) ──────────────────────────────
#
# Founding goes to the registry before anything is stored, so the id must
# exist before the store does. Onboarding and Welcome mint it in the browser;
# the route accepts it without an approval only when it is well-formed and no
# other local organization, live or forgotten, uses it. Central is unchanged.

MINTED_ID = "5b0c4a7e-2d1f-4c3a-9e8b-7a6f5e4d3c2b"


def test_a_browser_minted_id_creates_the_shell_under_it(client):
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": MINTED_ID})
    assert r.status_code == 201, r.text
    assert r.json()["org"]["id"] == MINTED_ID
    assert org_ops.get_org("ember").id == MINTED_ID


def test_a_malformed_minted_id_is_400_and_creates_nothing(client):
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": "not-a-uuid"})
    assert r.status_code == 400
    assert org_ops.get_org("ember") is None


def test_a_minted_id_another_local_org_uses_is_409(client):
    assert client.post("/api/orgs", json={"slug": "first", "org_id": MINTED_ID}).status_code == 201
    r = client.post("/api/orgs", json={"slug": "second", "org_id": MINTED_ID})
    assert r.status_code == 409
    assert org_ops.get_org("second") is None


def test_a_minted_id_a_forgotten_copy_carries_is_409(client):
    assert client.post("/api/orgs", json={"slug": "first", "org_id": MINTED_ID}).status_code == 201
    org_ops.remove_org("first", force=True)
    assert org_ops.get_org("first") is None
    r = client.post("/api/orgs", json={"slug": "second", "org_id": MINTED_ID})
    assert r.status_code == 409
    assert org_ops.get_org("second") is None


def test_the_same_slug_and_minted_id_is_the_retry_of_an_unfounded_shell(client):
    """A resumed founding (D2) re-sends the same slug and id."""
    assert client.post("/api/orgs", json={"slug": "ember", "org_id": MINTED_ID}).status_code == 201
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": MINTED_ID})
    assert r.status_code == 201, r.text
    assert r.json()["org"]["id"] == MINTED_ID


def test_an_approval_id_still_goes_through_the_desk(client, desk):
    desk.refusal = "the organization approval is not granted"
    r = client.post("/api/orgs", json={"slug": "ember", "org_id": MINTED_ID,
                                       "approval_id": "central-abc"})
    assert r.status_code == 409
    assert desk.calls
