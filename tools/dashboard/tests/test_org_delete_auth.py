"""Authorization contract for destructive organization deletion."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, server
from tools.graph import org_ops


COOKIE = "test_dashboard_session"


def _authenticate_bearer(request):
    identities = {
        "Bearer org-a": ("agent-a", "org-a"),
        "Bearer local": ("host-local", None),
    }
    identity = identities.get(request.headers.get("authorization", ""))
    if identity is not None:
        return identity, None
    return None, JSONResponse({"error": "invalid bearer"}, status_code=401)


def _verify_cookie(value):
    return {"sid": "browser-1"} if value == "valid-cookie" else None


@pytest.fixture
def delete_client(monkeypatch):
    calls = []

    def remove_org(slug, *, force=False, everywhere=False):
        calls.append((slug, force) + (("everywhere",) if everywhere else ()))
        return SimpleNamespace(to_dict=lambda: {"deleted": slug, "force": force})

    monkeypatch.setattr(org_ops, "remove_org", remove_org)
    # Hermetic gate: the no-credential case asserts 401, which
    # require_global_api_authority returns only when the human gate is enforced
    # (otherwise it stands down for the fail-open recovery window). This fixture
    # builds its own app — no test_app — so pin the enforced state rather than
    # depend on ambient personal.db enrollment, which leaks in via the
    # process-global AUTONOMY_ORGS_DIR and made the no-cred assertion flaky.
    from tools.dashboard import unlock_routes
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    app = Starlette(
        routes=[
            Route(
                "/api/orgs/{slug}",
                server.api_orgs_delete,
                methods=["DELETE"],
            ),
        ],
        middleware=[
            Middleware(
                api_auth.ApiIdentityMiddleware,
                authenticate_bearer=_authenticate_bearer,
                verify_cookie=_verify_cookie,
                cookie_name=COOKIE,
            ),
        ],
    )
    with TestClient(app) as client:
        yield client, calls


@pytest.mark.parametrize(
    ("headers", "cookies", "status"),
    [
        ({}, {}, 401),
        ({"Authorization": "Bearer org-a"}, {}, 403),
        (
            {
                "Authorization": "Bearer org-a",
                "X-Graph-Org": "personal",
            },
            {COOKIE: "valid-cookie"},
            403,
        ),
    ],
)
def test_non_global_callers_are_refused_before_deletion(
    delete_client, headers, cookies, status,
):
    client, calls = delete_client
    response = client.delete(
        "/api/orgs/never-delete-this",
        headers=headers,
        cookies=cookies,
        params={"force": "1"},
    )

    assert response.status_code == status
    assert calls == []


@pytest.mark.parametrize(
    ("headers", "cookies"),
    [
        ({"X-Graph-Org": "another-org"}, {COOKIE: "valid-cookie"}),
        (
            {
                "Authorization": "Bearer local",
                "X-Graph-Org": "another-org",
            },
            {},
        ),
    ],
)
def test_global_callers_preserve_organization_deletion(
    delete_client, headers, cookies,
):
    client, calls = delete_client
    response = client.delete(
        "/api/orgs/test-org",
        headers=headers,
        cookies=cookies,
        params={"force": "1"},
    )

    assert response.status_code == 200
    assert response.json() == {"deleted": "test-org", "force": True}
    assert calls == [("test-org", True)]


def test_forget_refuses_while_the_orgs_channel_is_armed_unless_forced(delete_client, monkeypatch):
    """auto-epr2e: removing an org whose sync channel this dashboard holds
    leaves the channel running on a deleted organization. Only the dashboard
    knows, so the refusal is here, typed; force overrides it, and
    ``everywhere`` reaches remove_org."""
    from tools.dashboard import org_sync_channels

    client, calls = delete_client
    monkeypatch.setattr(org_sync_channels, "armed", lambda slug: slug == "boatlore", raising=False)
    local = {"Authorization": "Bearer local"}

    refused = client.delete("/api/orgs/boatlore", headers=local)
    assert refused.status_code == 409
    assert refused.json()["refusal"] == "org-channel-armed"
    assert calls == []

    assert client.delete("/api/orgs/acme-peer", headers=local,
                         params={"everywhere": "1"}).status_code == 200
    assert client.delete("/api/orgs/boatlore", headers=local,
                         params={"force": "1"}).status_code == 200
    assert calls == [("acme-peer", False, "everywhere"), ("boatlore", True)]
