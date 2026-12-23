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


# ── /unlock with a valid sign-in ──────────────────────────────────────

@pytest.mark.parametrize("locked, shows", [(True, True), (False, False), (None, False)],
                         ids=["locked", "open", "unreadable"])
def test_a_signed_in_browser_sees_the_card_only_while_locked(test_client, monkeypatch, locked, shows):
    """Only shown, never ending the session; next only through sanitize_next."""
    from tools.dashboard import server, unlock_routes
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: True)
    monkeypatch.setattr(unlock_routes, "session_from_request", lambda request: {"sid": "s"})
    monkeypatch.setattr(server, "_vault_locked_now", lambda: locked)
    r = test_client.get("/unlock?next=//evil.example/x", follow_redirects=False)
    if shows:
        assert r.status_code == 200
        assert 'data-testid="unlock-card"' in r.text
        assert "set-cookie" not in {k.lower() for k in r.headers}
    else:
        assert r.status_code in (302, 307)
        assert r.headers["location"] == "/"


def test_locked_now_is_unknown_when_the_identity_cannot_be_read(monkeypatch):
    from tools.dashboard import server

    def broken():
        raise RuntimeError("substrate hiccup")
    monkeypatch.setattr(server, "_has_personal_identity", broken)
    assert server._vault_locked_now() is None
