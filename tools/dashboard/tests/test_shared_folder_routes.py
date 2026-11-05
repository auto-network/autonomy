"""POST /api/orgs/{slug}/shared-folders/{folder_id}/resume: the one route
the Shared mounts screen and `graph folder resume` call."""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, shared_folder_routes
from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
from tools.network.shared_folders import service as service_mod


class FakeService:
    def __init__(self):
        self.calls = []

    def resume(self, org, folder_id):
        self.calls.append((org, folder_id))
        return {"local": {"state": "behind", "generation": 3}, "resumed": True}


@pytest.fixture
def client(monkeypatch):
    principal = {"value": ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="auto-x",
                                       org="autonomy")}
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: principal["value"])
    fake = FakeService()
    service_mod.install_dashboard_service(fake)
    app = Starlette(routes=shared_folder_routes.ROUTES)
    try:
        yield TestClient(app), principal, fake
    finally:
        service_mod.install_dashboard_service(None)


URL = "/api/orgs/autonomy/shared-folders/librarian-db/resume"


def test_a_session_of_the_org_resumes_and_gets_the_folders_local_status(client):
    http, _principal, fake = client
    reply = http.post(URL)
    assert reply.status_code == 200
    assert reply.json() == {"local": {"state": "behind", "generation": 3}, "resumed": True}
    assert fake.calls == [("autonomy", "librarian-db")]


def test_a_session_of_another_org_is_refused(client):
    http, principal, fake = client
    principal["value"] = ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="auto-y", org="anchore")
    reply = http.post(URL)
    assert reply.status_code == 403 and reply.json() == {"error": "wrong_org"}
    assert fake.calls == []


def test_the_operator_may_resume_in_any_org(client, monkeypatch):
    http, principal, fake = client
    operator = ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="op", org=None)
    monkeypatch.setattr(ApiPrincipal, "global_authority", property(lambda self: self is operator))
    principal["value"] = operator
    assert http.post("/api/orgs/anchore/shared-folders/feeds/resume").status_code == 200
    assert fake.calls == [("anchore", "feeds")]


def test_a_bad_folder_id_and_a_machine_without_the_service(client):
    http, _principal, fake = client
    assert http.post("/api/orgs/autonomy/shared-folders/Not%20An%20Id/resume").json() == \
        {"error": "invalid_folder_id"}
    service_mod.install_dashboard_service(None)
    reply = http.post(URL)
    assert reply.status_code == 503 and reply.json() == {"error": "service_not_running"}


def test_the_dashboard_serves_the_route():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "server.py").read_text()
    assert "*shared_folder_routes.ROUTES," in source


class FakeToggle(FakeService):
    async def disable(self, org, folder_id):
        self.calls.append(("disable", org, folder_id))
        return {"local": {"state": "disabled", "generation": 0}, "changed": True}

    async def enable(self, org, folder_id):
        self.calls.append(("enable", org, folder_id))
        return {"local": {"state": "behind", "generation": 0}, "changed": True}


ENABLED = "/api/orgs/autonomy/shared-folders/librarian-db/enabled"


@pytest.fixture
def operator_client(monkeypatch):
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    fake = FakeToggle()
    service_mod.install_dashboard_service(fake)
    try:
        yield TestClient(Starlette(routes=shared_folder_routes.ROUTES)), fake
    finally:
        service_mod.install_dashboard_service(None)


def test_the_operator_disables_and_enables_a_folder_on_this_machine(operator_client):
    http, fake = operator_client
    off = http.put(ENABLED, json={"enabled": False})
    assert off.status_code == 200 and off.json()["local"]["state"] == "disabled"
    on = http.put(ENABLED, json={"enabled": True})
    assert on.status_code == 200 and on.json() == {
        "local": {"state": "behind", "generation": 0}, "changed": True}
    assert fake.calls == [("disable", "autonomy", "librarian-db"),
                          ("enable", "autonomy", "librarian-db")]


@pytest.mark.parametrize("body", [None, {}, {"enabled": "no"}, {"enabled": True, "x": 1}])
def test_the_toggle_needs_exactly_enabled(operator_client, body):
    http, fake = operator_client
    reply = http.put(ENABLED, json=body) if body is not None else http.put(ENABLED, content=b"x")
    assert reply.status_code == 400 and reply.json() == {"error": "enabled_required"}
    assert fake.calls == []


def test_a_session_may_not_disable_a_folder(monkeypatch):
    """Disabling deletes data on the machine: operator authority only."""
    from starlette.responses import JSONResponse

    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({"error": "operator_only"}, status_code=403))
    fake = FakeToggle()
    service_mod.install_dashboard_service(fake)
    try:
        http = TestClient(Starlette(routes=shared_folder_routes.ROUTES))
        assert http.put(ENABLED, json={"enabled": False}).status_code == 403
        assert fake.calls == []
    finally:
        service_mod.install_dashboard_service(None)
