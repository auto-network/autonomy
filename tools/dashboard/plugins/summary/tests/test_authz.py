"""The summary page speaks as the operator: only the operator's signed-in
browser may answer, message, revert, dismiss or read its state. A session's
own bearer is refused, even in the same organization."""
import asyncio
import json

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard.plugins.summary import messages, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_asks import Env, GOOD

OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s1", org="autonomy")
HOST = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1")


def client(principal, monkeypatch):
    e = Env()
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: True)
    monkeypatch.setattr(runtime, "_MESSAGES", messages.MessageService(runtime.MemorySetStore("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"), deliver=lambda *x: True))
    monkeypatch.setattr(api, "MOCK", False)

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})["api_principal"] = principal
            await self.app(scope, receive, send)
    app = Starlette(routes=api.routes)
    app.add_middleware(Stamp)
    e.submit(GOOD)
    e.svc.tick("autonomy")
    return TestClient(app), e


OPERATOR_ROUTES = [
    ("POST", "/api/summary/answer", {"ask": "s1@tag:q1", "option": "coord"}),
    ("POST", "/api/summary/message", {"to": {"ref": "s1@alpha"}, "text": "hi"}),
    ("POST", "/api/summary/message/dismiss", {"id": "msg:s1@tag:0"}),
    ("POST", "/api/summary/message/putback", {"id": "msg:s1@tag:0"}),
    ("POST", "/api/summary/message/cancel", {"id": "msg:s1@tag:0"}),
    ("POST", "/api/summary/revert", {"ask": "s1@tag:q1"}),
    ("POST", "/api/summary/dismiss", {"ask": "s1@tag:q1"}),
    ("POST", "/api/summary/putback", {"ask": "s1@tag:q1"}),
    ("POST", "/api/summary/good", {"ask": "s1@tag:q1", "on": True}),
    ("POST", "/api/summary/better", {"ask": "s1@tag:q1"}),
    ("POST", "/api/summary/seen", {"ask": "s1@tag:q1", "at": "2026-12-22T21:00:00Z"}),
    ("POST", "/api/summary/project/run", {"project": "p"}),
    ("POST", "/api/summary/project/run/local", {"project": "p"}),
    ("POST", "/api/summary/project/reset", {"project": "p"}),
    ("POST", "/api/summary/look", {"voice": "warm"}),
    ("GET", "/api/summary/document/n1", None),
    ("POST", "/api/summary/document/n1/attend", {}),
    ("POST", "/api/summary/document/speech", {"aloud": True}),
    ("POST", "/api/summary/document/n1/say", {"start": 0, "end": 1, "version": 1, "text": "x"}),
    ("GET", "/api/summary/live", None),
    ("GET", "/api/summary/live/local", None),
    ("GET", "/api/summary/state", None),
]


@pytest.mark.parametrize("method,path,body", OPERATOR_ROUTES)
@pytest.mark.parametrize("who", [SESSION, HOST])
def test_session_bearers_are_refused(monkeypatch, who, method, path, body):
    c, e = client(who, monkeypatch)
    r = c.request(method, path, json=body)
    assert r.status_code == 403, r.text
    assert e.store.get("autonomy", "s1@tag:q1")["state"] == "shown"


def test_operator_passes(monkeypatch):
    c, e = client(OPERATOR, monkeypatch)
    assert c.get("/api/summary/state").status_code == 200
    assert c.post("/api/summary/message", json={"to": {"ref": "s1@alpha"}, "text": "hi"}).status_code == 200
    r = c.post("/api/summary/answer", json={"ask": "s1@tag:q1", "option": "coord"})
    assert r.status_code == 200 and r.json()["delivery"] == "delivered"
    assert c.post("/api/summary/revert", json={"ask": "s1@tag:q1"}).status_code == 200
    assert c.post("/api/summary/dismiss", json={"ask": "s1@tag:q1"}).status_code == 200


def test_message_only_to_a_session_on_the_page(monkeypatch):
    c, _ = client(OPERATOR, monkeypatch)
    r = c.post("/api/summary/message", json={"to": {"ref": "somebody-else@beta"}, "text": "hi"})
    assert r.status_code == 404


def test_ask_refused_outside_the_page_organizations(monkeypatch):
    c, _ = client(SESSION, monkeypatch)
    monkeypatch.setattr(api, "_caller_session", lambda request: ("s9", "otherorg"))
    r = c.post("/api/summary/ask", json=GOOD)
    assert r.status_code == 403 and "Central" in r.json()["error"]
