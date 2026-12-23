"""GET /api/vault/status answers "locked" from the running dashboard.

Before sign-in a page may learn only whether the vault is locked: no
organizations, delegates, names or counts.
"""

from __future__ import annotations

import pytest

from tools.graph import settings_ops


@pytest.mark.parametrize("identity, warm, locked", [
    (False, False, False),   # a fresh machine has no vault to unlock
    (True, False, True),     # restarted and not unlocked yet
    (True, True, False),     # unlocked in this process
])
def test_locked_reads_identity_and_this_process(test_client, monkeypatch, identity, warm, locked):
    from tools.dashboard import server
    monkeypatch.setattr(server, "_has_personal_identity", lambda: identity)
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: warm)
    r = test_client.get("/api/vault/status")
    assert r.status_code == 200
    assert r.json()["locked"] is locked


def test_unreadable_identity_never_reports_a_cold_vault_open(test_client, monkeypatch):
    from tools.dashboard import server

    def broken():
        raise RuntimeError("substrate hiccup")
    monkeypatch.setattr(server, "_has_personal_identity", broken)
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: False)
    assert test_client.get("/api/vault/status").json()["locked"] is True


def test_answers_before_sign_in_with_nothing_else(test_client, monkeypatch):
    from tools.dashboard import server
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: False)
    test_client.cookies.clear()
    r = test_client.get("/api/vault/status", headers={"Authorization": ""})
    assert r.status_code == 200
    assert set(r.json()) == {"pid", "audited_delegate_warm", "locked"}


def test_locking_again_reads_locked(test_client, monkeypatch):
    """The key is cleared when the operator locks, not only at restart."""
    from tools.dashboard import server
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(settings_ops, "_personal_delegate_audited_key", None)
    settings_ops.set_personal_delegate_audited_key("00" * 32)
    assert test_client.get("/api/vault/status").json()["locked"] is False
    settings_ops.set_personal_delegate_audited_key(None)
    assert test_client.get("/api/vault/status").json()["locked"] is True
