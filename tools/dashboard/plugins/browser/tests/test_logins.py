"""The sealed sign-in store's helpers and the capability's grant holder."""

from __future__ import annotations

import pytest

from tools.dashboard.plugins.browser import grants, logins


def test_origins_are_canonical_https_only():
    assert logins.canonical_origin("https://www.eversource.com/login?x=1") == "https://www.eversource.com:443"
    assert logins.canonical_origin("https://login.example.com:8443") == "https://login.example.com:8443"
    # a bare host name means https, as the lease agent's exact_origin defines
    assert logins.canonical_origin("www.eversource.com") == "https://www.eversource.com:443"
    for bad in ("http://www.eversource.com", "javascript:alert(1)", ""):
        assert logins.canonical_origin(bad) is None


def test_the_allowlist_names_org_and_workspace():
    record = {"workspaces": ["personal/personal-finance"]}
    assert logins.allowed(record, "personal", "personal-finance")
    assert not logins.allowed(record, "autonomy", "personal-finance")
    assert not logins.allowed({"workspaces": "personal/personal-finance"}, "personal", "personal-finance")
    assert not logins.allowed(None, "personal", "personal-finance")


def test_the_password_row_name_is_opaque_and_starts_with_a_letter():
    class Store:
        def blind_index(self, origin):
            return "-tag_x.-blindindex_"
    assert logins.password_name(Store(), "https://a.example:443") == "k-blindindex_"


def test_without_a_held_release_the_store_asks_for_one(monkeypatch, tmp_path):
    monkeypatch.setattr(grants, "ROOT", tmp_path)
    monkeypatch.setattr(logins, "store_address", lambda: "STOREADDR")
    monkeypatch.setattr(logins, "ensure_sealed_index", lambda address: False)
    with pytest.raises(logins.GrantNeeded) as raised:
        logins.open_store("auto-finance")
    assert raised.value.address == "STOREADDR"
    grants.deliver("auto-finance", "STOREADDR", "11" * 32)
    store = logins.open_store("auto-finance")
    assert store._backend._sealed_index == bytes.fromhex("11" * 32)
    # another session's release is not this session's
    with pytest.raises(logins.GrantNeeded):
        logins.open_store("auto-other")


def test_grants_refuse_path_tricks_and_forget_cleanly(monkeypatch, tmp_path):
    monkeypatch.setattr(grants, "ROOT", tmp_path)
    for session, name in (("../etc", "x"), ("auto-a", "../../x"), ("auto-a", ""), ("", "x")):
        with pytest.raises(ValueError):
            grants.deliver(session, name, "v")
    grants.deliver("auto-a", "STOREADDR", "v")
    assert oct((tmp_path / "auto-a").stat().st_mode & 0o777) == "0o700"
    grants.forget("auto-a", "STOREADDR")
    assert grants.held("auto-a", "STOREADDR") is None and not (tmp_path / "auto-a").exists()


def test_the_record_digest_is_the_full_sha256():
    record = {"function": "form-fill-submit", "args": {}, "workspaces": ["personal/x"]}
    assert len(logins.record_digest("https://a.example:443", record)) == 64
