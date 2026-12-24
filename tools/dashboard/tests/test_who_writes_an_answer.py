"""An approval's request and its answer are the dashboard's own record: no
settings call writes one, whoever makes it."""
import time

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv
from tools.graph import ops as graph_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.central_attention import APPROVAL_REQUEST_SET_ID, APPROVAL_RESOLUTION_SET_ID

KIND = api_auth.ApiPrincipalKind
ROW = {APPROVAL_RESOLUTION_SET_ID: {"outcome": "granted", "decider_ref": "x", "resolved_at": time.time(), "decision": {}},
       APPROVAL_REQUEST_SET_ID: {}}


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("AUTONOMY_DATA_DIR", str(tmp_path))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    for org in ("alpha", "personal"):
        GraphDB.create_org_db(org).close()

    def call(who, method, path, body):
        class Stamp:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    scope.setdefault("state", {}).update(api_principal=who, api_organization=who.org)
                token = graph_ops.set_caller_org(who.org)
                try:
                    await self.app(scope, receive, send)
                finally:
                    graph_ops.reset_caller_org(token)
        app = Starlette(routes=[r for r in srv.routes if getattr(r, "path", "").startswith("/api/graph/setting")],
                        exception_handlers={srv.settings_ops.ProtectedSettingError: srv._protected_setting_handler})
        app.add_middleware(Stamp)
        return TestClient(app, raise_server_exceptions=False).request(method, path, json=body)
    yield call
    GraphDB.close_all_pooled()


CALLERS = [api_auth.ApiPrincipal(KIND.ORG_SESSION, subject="auto-p", org="personal"),
           api_auth.ApiPrincipal(KIND.LOCAL_SESSION, subject="host-1"), api_auth.ApiPrincipal(KIND.OPERATOR_COOKIE, subject="o")]


@pytest.mark.parametrize("set_id", list(ROW))
@pytest.mark.parametrize("who", CALLERS, ids=lambda w: w.kind.value)
def test_no_settings_call_writes_an_approval(ask, who, set_id):
    answer = ask(who, "POST", "/api/graph/setting", {"set_id": set_id, "schema_revision": 1, "key": "a" * 32, "payload": ROW[set_id]})
    assert answer.status_code == 403 and "dashboard" in answer.json()["error"], answer.text


@pytest.mark.parametrize("who", CALLERS, ids=lambda w: w.kind.value)
def test_nor_changes_one_that_is_there(ask, who):
    """By every settings route that changes a row; one added later is asked too."""
    key = "b" * 32
    row = graph_ops.add_setting(APPROVAL_RESOLUTION_SET_ID, 1, key, {**ROW[APPROVAL_RESOLUTION_SET_ID], "outcome": "declined"}, org="personal", state="raw")
    before = _rows()
    changing = [(r.path, m) for r in srv.routes if getattr(r, "path", "").startswith("/api/graph/setting") for m in (r.methods or ()) if m not in ("GET", "HEAD")]
    assert len(changing) >= 8
    for path, method in changing:
        body = {"payload": {"outcome": "granted"}, "state": "raw", "to_state": "canonical", "to_rev": 1, "set_id": APPROVAL_RESOLUTION_SET_ID,
                "schema_revision": 1, "key": key}
        answer = ask(who, method, path.replace("{id}", str(row)).replace("{set_id}", APPROVAL_RESOLUTION_SET_ID), body)
        assert answer.status_code in (400, 403, 404, 409), (path, method, answer.status_code, answer.text)
        assert _rows() == before, (path, method)


def _rows():
    db = GraphDB.for_org("personal")
    return [tuple(r) for r in db.conn.execute(
        "SELECT id, key, payload, deprecated, publication_state FROM settings WHERE set_id LIKE 'dashboard.approval.%' ORDER BY id")]


def test_the_graph_command_on_the_machine_is_refused_too(ask, monkeypatch):
    import contextvars

    from tools.graph import settings_ops

    def write():
        settings_ops._generic_write.set(True)                       # as graph set marks itself (client.py)
        graph_ops.add_setting(APPROVAL_RESOLUTION_SET_ID, 1, "c" * 32, ROW[APPROVAL_RESOLUTION_SET_ID], org="personal", state="raw")
    with pytest.raises(settings_ops.ProtectedSettingError):
        contextvars.copy_context().run(write)


def test_the_dashboard_itself_writes_it(ask):
    graph_ops.add_setting(APPROVAL_RESOLUTION_SET_ID, 1, "b" * 32, ROW[APPROVAL_RESOLUTION_SET_ID], org="personal", state="raw")
    assert len(_rows()) == 1


@pytest.mark.parametrize("before, outcome", [(5, "granted"), (800, "granted"), (1000, "canceled"), (90000, "canceled")])
def test_an_answer_from_before_the_request_answers_nothing(before, outcome):
    """Two computers' clocks may differ a little; the tap on one counts on the other."""
    from tools.dashboard.approval_service import ApprovalRecord, ApprovalService

    asked = ApprovalRecord("d" * 32, {"created_at": 100000.0})
    answer = ApprovalRecord("d" * 32, {"outcome": "granted", "resolved_at": 100000.0 - before})
    assert ApprovalService._belonging(asked, answer).payload["outcome"] == outcome
    assert ApprovalService._belonging(asked, None) is None


def test_an_answer_without_a_request_is_none(tmp_path):
    from tools.dashboard.approval_kind_registry import build_production_registry
    from tools.dashboard.approval_service import ApprovalService, ApprovalServiceError, InMemoryApprovalStore

    store = InMemoryApprovalStore()
    store._resolutions["e" * 32] = [__import__("types").SimpleNamespace(payload={"outcome": "granted", "resolved_at": time.time(), "decider_ref": "x"})]
    service = ApprovalService(registry=build_production_registry(), store=store)
    with pytest.raises(ApprovalServiceError, match="not_found"):
        service.status("e" * 32)
    assert service.list_statuses() == []
