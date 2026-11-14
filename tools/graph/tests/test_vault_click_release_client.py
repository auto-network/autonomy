"""auto-r2lpw.20: an audited read the dashboard answers with a pending
approval (a dashboard-only secret) is awaited as a secured release is, and a
decline is reported as declined; an audited read delivered at once is
returned as before."""

from __future__ import annotations

import pytest

from tools.graph import client as client_mod
from tools.graph.client import HttpClient

SET = "autonomy.vault.audited"
RECEIPT = {"delivery": "session-ramfs", "path": "/run/secrets/github.token"}


def _client(monkeypatch, replies):
    calls = []
    c = HttpClient("https://dashboard.test")

    def request(method, path, **kwargs):
        calls.append((method, path))
        return replies.pop(0)

    monkeypatch.setattr(c, "_request", request)
    monkeypatch.setattr(client_mod, "_settings_headers", lambda org: {})
    return c, calls


def test_a_pending_release_is_awaited_and_returns_the_receipt(monkeypatch):
    c, calls = _client(monkeypatch, [
        {"pending": True, "approval_id": "a1", "name": "github.token",
         "path": "/run/secrets/github.token"},
        {"result": None},
        {"result": {"approved": True, "execution": {"ok": True, "receipt": RECEIPT}}},
    ])
    assert c.deliver_vault_credential(SET, "github.token", org=None, wait_seconds=30) == RECEIPT
    assert [m for m, _p in calls] == ["POST", "GET", "GET"]
    assert calls[1][1] == "/api/approvals/a1"


def test_a_declined_release_says_declined(monkeypatch):
    c, _calls = _client(monkeypatch, [
        {"pending": True, "approval_id": "a1", "name": "github.token",
         "path": "/run/secrets/github.token"},
        {"result": {"approved": False, "outcome": "declined"}},
    ])
    with pytest.raises(PermissionError, match="declined"):
        c.deliver_vault_credential(SET, "github.token", org=None, wait_seconds=30)


def test_without_a_wait_the_pending_receipt_is_returned(monkeypatch):
    pending = {"pending": True, "approval_id": "a1", "name": "github.token",
               "path": "/run/secrets/github.token"}
    c, calls = _client(monkeypatch, [dict(pending)])
    assert c.deliver_vault_credential(SET, "github.token", org=None, wait_seconds=0) == pending
    assert len(calls) == 1


def test_an_immediate_delivery_is_returned_unchanged(monkeypatch):
    c, calls = _client(monkeypatch, [dict(RECEIPT)])
    assert c.deliver_vault_credential(SET, "github.token", org=None) == RECEIPT
    assert len(calls) == 1
