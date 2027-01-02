"""Publication marks use the same signed Settings store as other review controls."""

import asyncio

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, remote_api
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401
from tools.disclosure import publish_marks as marks
from tools.graph import settings_ops
from tools.graph.schemas.disclosure_mark import REVISION, SET_ID
from tools.landing import record

KEY = "empty." + "a" * 64
BLOB = "b" * 40
REVIEWER = "reviewer@test-machine"


@pytest.fixture
def keeper(org, monkeypatch):
    monkeypatch.setattr(marks.landing, "ORG", ORG)
    monkeypatch.setattr(marks.landing, "_home", lambda: {
        "machine_pub": "keeper", "reviewers": [REVIEWER],
    })
    monkeypatch.setattr(marks.landing, "_local", lambda: ("keeper", "test-machine"))
    return org


def test_only_a_reviewer_sets_and_clears_a_signed_mark(keeper):
    mark = {"key": KEY, "marked": True, "blobs": [BLOB]}
    clear = {"key": KEY, "marked": False, "blobs": []}
    with pytest.raises(record.Refused, match="Only a reviewer"):
        marks._set_mark("author@test-machine", mark)
    with settings_ops.generic_write(), pytest.raises(settings_ops.ProtectedSettingError):
        settings_ops.upsert_by_key(SET_ID, REVISION, KEY, {
            "marked": True, "blobs": [BLOB], "reviewer": REVIEWER,
        }, org=ORG)
    assert marks._set_mark(REVIEWER, mark) == {"marked": True}
    assert marks.local_reader()["marks"] == {KEY: [BLOB]}
    with pytest.raises(record.Refused, match="Only a reviewer"):
        marks._set_mark("author@test-machine", clear)
    assert marks.local_reader()["marks"] == {KEY: [BLOB]}
    assert marks._set_mark(REVIEWER, clear) == {"marked": False}
    assert marks.local_reader()["marks"] == {}


def test_forged_reviewer_identity_in_request_is_ignored(keeper):
    async def actor(scope, receive, send):
        scope.setdefault("state", {})["api_principal"] = api_auth.ApiPrincipal(
            api_auth.ApiPrincipalKind.ORG_SESSION, subject="author", org=ORG)
        await app(scope, receive, send)

    app = Starlette(routes=[Route(marks.MARK_PATH, marks.set_mark, methods=["POST"])])
    with TestClient(actor) as client:
        response = client.post(marks.MARK_PATH, json={
            "key": KEY, "marked": True, "blobs": [BLOB], "by": REVIEWER,
        })
    assert response.status_code in (403, 409)
    assert marks.local_reader()["marks"] == {}


def test_a_follower_uses_the_keeper_and_refuses_if_it_cannot_reach_it(keeper, monkeypatch):
    monkeypatch.setattr(marks.landing, "_local", lambda: ("follower", "another-machine"))
    with pytest.raises(marks.MarksUnavailable):
        marks.local_reader()

    async def query(target, method, path, *, timeout):
        assert (target, method, path) == ((remote_api.FLEET, "keeper"), "GET", marks.STATE_PATH)
        return 200, {"marks": {KEY: [BLOB]}, "reviewers": [REVIEWER]}, None

    monkeypatch.setattr(remote_api, "call_json", query)
    assert asyncio.run(marks._read())["marks"] == {KEY: [BLOB]}

    async def down(*args, **kwargs):
        return 503, None, None

    monkeypatch.setattr(remote_api, "call_json", down)
    with pytest.raises(marks.MarksUnavailable):
        asyncio.run(marks._read())
