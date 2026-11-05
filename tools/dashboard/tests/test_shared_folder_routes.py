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
