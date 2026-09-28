"""The sign-key route resolves the organization from the commit being signed.

The operator's browser carries no organization -- it owns them all, and the
cookie that proves that says nothing about which. The organization comes from
the pending commit_sign Central approval the operator is reviewing (named by
its attention item): server-owned, frozen from the requesting session's
record, and not a selector the browser can aim elsewhere. Once the review is
over -- signed, declined, expired -- the encrypted key is no longer served.

Any of the operator's machines serves it, wherever the session runs. A machine
that holds no key for the organization asks the session's machine for it.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tools.dashboard import approvals_routes as ar
from tools.dashboard import attention_routes
from tools.dashboard.commit_sign_central import CommitSignError
from tools.graph import settings_ops


class _Req:
    def __init__(self, qp=None):
        self.query_params = qp or {}
        self.headers = {}
        self.method = "GET"
        self.scope = {}


class _Desk:
    def __init__(self, outcome, machine=""):
        self.outcome = outcome
        self.machine = machine
        self.asked = []

    def session_machine(self, attention_id):
        return self.machine

    def sign_key_org(self, attention_id):
        self.asked.append(attention_id)
        if isinstance(self.outcome, str) and self.outcome.startswith("!"):
            raise CommitSignError(self.outcome[1:])
        return self.outcome


@pytest.fixture(autouse=True)
def _authorized(monkeypatch):
    monkeypatch.setattr(ar.api_auth, "require_global_api_authority",
                        lambda request: None)


def _desk(monkeypatch, outcome, machine=""):
    desk = _Desk(outcome, machine)
    monkeypatch.setattr(attention_routes, "approval_runtime",
                        lambda: SimpleNamespace(commit_sign_desk=desk))
    return desk


def test_the_org_comes_from_the_pending_commit(monkeypatch):
    desk = _desk(monkeypatch, "anchore")
    seen = {}

    def fake_read(set_id, key, *, org, peers):
        seen["key"], seen["org"], seen["peers"] = key, org, peers
        return {"payload": {"armored_private_key": "-----BEGIN PGP PRIVATE KEY BLOCK-----x"}}

    monkeypatch.setattr(settings_ops, "read_set_key", fake_read)
    resp = asyncio.run(ar.get_sign_key(_Req({"attention": "attention-1"})))
    assert resp.status_code == 200
    assert desk.asked == ["attention-1"]
    assert seen == {"key": "anchore", "org": "personal", "peers": []}


@pytest.mark.parametrize("outcome,status,text", [
    ("!not_found", 404, b"no such commit"),
    ("!not_pending", 409, b"no longer waiting"),
])
def test_only_a_pending_commit_serves_the_key(monkeypatch, outcome, status, text):
    _desk(monkeypatch, outcome)
    monkeypatch.setattr(settings_ops, "read_set_key",
                        lambda *a, **k: pytest.fail("the key must not be read"))
    resp = asyncio.run(ar.get_sign_key(_Req({"attention": "attention-1"})))
    assert resp.status_code == status and text in resp.body


def test_a_request_that_names_no_commit_says_so(monkeypatch):
    _desk(monkeypatch, "anchore")
    resp = asyncio.run(ar.get_sign_key(_Req()))
    assert resp.status_code == 400
    assert b"?attention=" in resp.body


def test_a_missing_key_names_the_org_and_where_to_put_it(monkeypatch):
    _desk(monkeypatch, "blindhash")
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: None)
    resp = asyncio.run(ar.get_sign_key(_Req({"attention": "attention-1"})))
    assert resp.status_code == 404
    assert b"blindhash" in resp.body, "the org has to be named to be actionable"


def test_the_browser_cannot_select_an_organization(monkeypatch):
    """?org= is deliberately not honoured, and neither is the old ?approval=."""
    _desk(monkeypatch, "anchore")
    for params in ({"org": "anchore"}, {"approval": "abc"}):
        assert asyncio.run(ar.get_sign_key(_Req(params))).status_code == 400


def test_a_machine_without_the_key_asks_the_sessions_machine(monkeypatch):
    _desk(monkeypatch, "anchore", machine="p" * 64)
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: None)
    monkeypatch.setattr(ar.remote_api, "resolve", lambda named: ("fleet", named))
    forwarded = []

    async def forward(request, target):
        forwarded.append(target)
        return ar.PlainTextResponse("-----BEGIN PGP PRIVATE KEY BLOCK-----there")

    monkeypatch.setattr(ar.remote_api, "forward", forward)
    resp = asyncio.run(ar.get_sign_key(_Req({"attention": "attention-1"})))
    assert resp.status_code == 200 and b"there" in resp.body
    assert forwarded == [("fleet", "p" * 64)]


def test_a_machine_with_the_key_serves_it_whatever_machine_the_session_is_on(monkeypatch):
    _desk(monkeypatch, "anchore", machine="p" * 64)
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: {
        "payload": {"armored_private_key": "-----BEGIN PGP PRIVATE KEY BLOCK-----here"}})
    monkeypatch.setattr(ar.remote_api, "forward",
                        lambda *a, **k: pytest.fail("the key is here; nothing is forwarded"))
    resp = asyncio.run(ar.get_sign_key(_Req({"attention": "attention-1"})))
    assert resp.status_code == 200 and b"here" in resp.body
