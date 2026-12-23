"""``branch_fetch``: one granted session fetches other machines' branches, and
nothing more (tools/dashboard/branch_fetch_central.py)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, branch_fetch_central as central, remote_api
from tools.dashboard import session_presence, unlock_routes
from tools.dashboard import session_control_client as scc
from tools.dashboard.approval_kind_registry import PRODUCTION_APPROVAL_REGISTRY
from tools.dashboard.approval_service import ApprovalRequestRefused
from tools.dashboard.dao import dashboard_db

MACHINE, SESSION = "b1" * 32, "auto-1"
PATH = "/api/worktrees/auto-9@Home/autonomy/bundle"


def _org(subject=SESSION, org="autonomy"):
    return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=subject, org=org)


def _status(approval_id="a-1", outcome="granted", kind=central.KIND, **request):
    payload = {"session": SESSION, "org": "autonomy", "repo": "autonomy", **request}
    return SimpleNamespace(
        request=SimpleNamespace(approval_id=approval_id, payload={"kind": kind, "request": payload}),
        resolution=SimpleNamespace(payload={"outcome": outcome}) if outcome else None)


@pytest.fixture
def world(monkeypatch):
    """One granted, live session; what is forwarded is recorded."""
    from tools.dashboard import attention_routes

    state = SimpleNamespace(statuses=[_status()], live={SESSION}, ended=set(), sent=[], principal=_org())
    monkeypatch.setattr(attention_routes, "approval_runtime", lambda: SimpleNamespace(
        approvals=SimpleNamespace(list_statuses=lambda: state.statuses)))
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"is_live": name in state.live})
    monkeypatch.setattr(central, "_taken_back", lambda: state.ended)
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    monkeypatch.setattr(remote_api, "resolve", lambda _machine: (remote_api.FLEET, MACHINE))

    class Pieces:
        left = [b"bundle"]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self.left:
                raise StopAsyncIteration
            return self.left.pop(), True

        async def cancel(self):
            pass

    async def fleet_request(machine, op, body=None, *, timeout=15.0, request_body=None):
        state.sent.append(body)
        pieces = Pieces()
        pieces.left = [b"bundle"]
        return {"ok": True, "result": {"status": 200, "headers": {
            "content-type": "application/octet-stream"}}}, pieces

    monkeypatch.setattr(scc, "request_streamed", fleet_request)
    return state


def _get(world, path=PATH, method="GET"):
    from tools.dashboard import server

    class Identity:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})["api_principal"] = world.principal
            await self.app(scope, receive, send)

    app = Starlette(routes=[
        Route("/api/worktrees/{session}/{repo}/bundle", server.api_worktree_bundle),
        Route("/api/worktrees/{session}/{repo}/publish", server.api_worktree_publish, methods=["POST"]),
        Route("/api/worktrees/branch-fetch/{session}", server.api_branch_fetch_take_back,
              methods=["DELETE"]),
    ], middleware=[Middleware(Identity), Middleware(remote_api.RemoteTargetGuard)])
    with TestClient(app) as client:
        return client.request(method, path)


def test_a_granted_session_fetches_as_its_organization_only(world):
    response = _get(world)
    assert (response.status_code, response.content) == (200, b"bundle")
    [sent] = world.sent
    assert sent["path"] == "/api/worktrees/auto-9/autonomy/bundle"
    assert sent["acting_org"] == "autonomy"     # never the operator's authority


@pytest.mark.parametrize("change", [
    lambda w: w.statuses.clear(),
    lambda w: setattr(w, "statuses", [_status(outcome="declined")]),
    lambda w: setattr(w, "statuses", [_status(outcome=None)]),
    lambda w: setattr(w, "statuses", [_status(kind="dashboard_access")]),
    lambda w: setattr(w, "statuses", [_status(session="auto-2")]),
    lambda w: setattr(w, "statuses", [_status(org="acme")]),
    lambda w: w.live.clear(),
    lambda w: w.ended.add("a-1"),
    lambda w: setattr(w, "principal", _org(subject="auto-2")),
    lambda w: setattr(w, "principal", _org(org="acme")),
], ids=["none", "declined", "open", "another kind", "another session's", "another org's",
        "session ended", "taken back", "another caller", "another org's caller"])
def test_nothing_is_forwarded_without_a_standing_grant(world, change):
    change(world)
    assert _get(world).status_code == 403
    assert world.sent == []


def test_another_repository_is_refused(world):
    assert _get(world, "/api/worktrees/auto-9@Home/other/bundle").status_code == 403
    assert world.sent == []


def test_the_grant_opens_no_other_route(world):
    assert _get(world, "/api/worktrees/auto-9@Home/autonomy/publish", "POST").status_code == 403
    assert world.sent == []


def test_the_operator_still_fetches_without_a_grant(world):
    world.statuses.clear()
    world.principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE)
    assert _get(world).status_code == 200


def test_the_far_machine_serves_only_that_organizations_sessions(world, monkeypatch):
    import asyncio

    from tools.dashboard import server

    monkeypatch.setattr(session_presence, "session_org", lambda _row: "acme")
    rule = server.api_worktree_bundle.__remote__
    request = SimpleNamespace(path_params={"session": "auto-9", "repo": "autonomy"})
    caller = remote_api.RemoteCaller(remote_api.FLEET, machine_pub=MACHINE, org="autonomy")
    assert asyncio.run(remote_api.enforce(rule, request, caller)).status_code == 404
    monkeypatch.setattr(session_presence, "session_org", lambda _row: "autonomy")
    assert asyncio.run(remote_api.enforce(rule, request, caller)) is None


def test_only_the_operator_takes_a_grant_back(world, monkeypatch):
    from tools.graph import settings_ops

    written = []
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda *a, **k: written.append((a, k)))
    assert _get(world, f"/api/worktrees/branch-fetch/{SESSION}", "DELETE").status_code == 403
    assert written == []

    world.principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE)
    response = _get(world, f"/api/worktrees/branch-fetch/{SESSION}", "DELETE")
    assert response.json() == {"ended": 1}
    [(args, kwargs)] = written
    assert args[2] == "a-1" and args[3]["session"] == SESSION and kwargs["org"] == "personal"


def _context(kind="org_session", org="autonomy"):
    return SimpleNamespace(approval_id="ap-1", requester_ref={"label": f"{SESSION} · Home"},
                           requester_principal_kind=kind, requester_org=org)


def test_what_is_granted_comes_from_the_requester_not_the_request(monkeypatch):
    monkeypatch.setattr(central, "_requesting_session", lambda _context: SESSION)
    plan = central._planner(_context(), {})
    assert plan.request == {"session": SESSION, "org": "autonomy", "repo": "autonomy"}
    for body in ({"repo": "other"}, {"session": "auto-2"}, {"org_slug": "acme"}):
        with pytest.raises(ApprovalRequestRefused):
            central._planner(_context(), body)
    with pytest.raises(ApprovalRequestRefused):
        central._planner(_context(kind="local_session", org=None), {})


def test_the_operator_decides_and_the_decision_carries_nothing():
    registration = PRODUCTION_APPROVAL_REGISTRY.kinds[central.KIND]
    assert registration.authority_requirement.value == "operator_session"
    assert registration.renderer_id == central.RENDERER_ID
    assert central._validate_decision(None, {}, {}, True) == {}
    with pytest.raises(ValueError):
        central._validate_decision(None, {}, {"x": 1}, True)


def test_the_operator_sees_whether_a_grant_still_stands(world):
    state = lambda status: (central.operator_result(status) or {}).get("state")  # noqa: E731
    assert state(_status()) == "standing"
    assert state(_status(outcome=None)) is None and state(_status(outcome="declined")) is None
    world.ended.add("a-1")
    assert state(_status()) == "ended"
    world.ended.clear()
    world.live.clear()
    assert state(_status()) == "ended"


def test_a_standing_grant_stays_listed_after_a_week(world, monkeypatch):
    from tools.dashboard import attention_routes

    def item(approval_id, status):
        return SimpleNamespace(status=status, approval_id=approval_id, occurred_at=0.0,
                               registration=SimpleNamespace(kind=status.request.payload["kind"]))

    items = {"a-1": item("a-1", _status("a-1")), "a-2": item("a-2", _status("a-2")),
             "a-3": item("a-3", _status("a-3", kind="email_send"))}
    monkeypatch.setattr(attention_routes, "_runtime", SimpleNamespace(approvals=SimpleNamespace(
        now=lambda: 30 * 86400.0, list_statuses=lambda: list(items))))
    monkeypatch.setattr(attention_routes, "_inbox_item", items.get)
    world.ended.add("a-2")
    assert [i.approval_id for i in attention_routes._inbox_items()] == ["a-1"]
