"""Harness accounts in the vault (graph://5f2f5a49-00d v16 §10.9)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tools.graph import harness_credentials as hv
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.vault import key_holder
from tools.vault.personal_object import derive_delegate_audited_recipient
from tools.vault.store import VaultStore


@pytest.fixture
def warm_vault(tmp_path, monkeypatch):
    """A personal store whose audited vault seals (delegate recipient
    published, as first run does) and opens (delegate key warm, as unlock does)."""
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    db = tmp_path / "personal.db"
    monkeypatch.setattr(key_holder, "_scoped_db", lambda _set_id, _org: db)
    GraphDB(db).close()
    GraphDB.close_all_pooled()
    private_hex, public_hex = derive_delegate_audited_recipient(bytes(range(32)))
    with VaultStore(db) as store:
        store.put_delegate_audited_recipient(public_hex)
    settings_ops.set_vault_sealer(None)
    settings_ops.set_vault_key_holder(None)
    settings_ops.set_personal_delegate_audited_key(private_hex)
    yield db
    GraphDB.close_all_pooled()
    settings_ops.set_personal_delegate_audited_key(None)


def test_keys_are_harness_and_account_and_refuse_bad_ids():
    assert hv.account_key("claude", "org-A") == "claude:org-A"
    assert hv.account_key("claude", "org-A", "setup") == "claude:org-A"
    with pytest.raises(ValueError):
        hv.account_key("claude", "a:b", "setup")
    with pytest.raises(ValueError):
        hv.account_key("claude", "org-A", "nope")
    with pytest.raises(ValueError):
        hv.account_key("gemini", "x", "auth")


def test_write_read_and_change_an_account(warm_vault):
    hv.write_account("claude", "org-A", {
        "setup": "sk-ant-oat01-A", "alias": "gmail", "email": "a@example.com",
        "access": "at-1", "refresh": "rt-1", "expires": "9000",
        "scopes": hv.scopes_text(["user:profile", "user:inference"]),
    })
    acct = hv.read_account("claude", "org-A")
    assert acct is not None and acct.launchable
    assert acct.get("setup") == "sk-ant-oat01-A"
    assert hv.scopes_list(acct.get("scopes")) == ["user:profile", "user:inference"]
    assert acct.expires_ms() == 9000
    # a change replaces the part's row; the new value resolves
    hv.write_account("claude", "org-A", {"access": "at-2", "error": None})
    acct = hv.read_account("claude", "org-A")
    assert acct.get("access") == "at-2"
    assert acct.get("refresh") == "rt-1"
    assert acct.get("error") is None and "error" not in acct.public
    assert [a.id for a in hv.list_accounts("claude")] == ["org-A"]
    assert hv.list_accounts("codex") == []


def _rows(db, key):
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute(
            "SELECT set_id, supersedes FROM settings WHERE key = ? ORDER BY set_id", (key,),
        ).fetchall()
    finally:
        conn.close()


def test_an_account_is_one_public_row_and_one_sealed_credential(warm_vault):
    """auto-raepo: one row per account in each set, keyed <harness>:<id>,
    however many rotations; the secrets only in the vaulted one."""
    for n in range(5):
        hv.write_account("claude", "org-B", {
            "access": f"at-{n}", "refresh": f"rt-{n}", "expires": str(1000 + n),
            "alias": "work",
        })
    assert _rows(warm_vault, "claude:org-B") == [
        ("autonomy.harness.account", None), ("autonomy.vault.harness-credential", None)]
    acct = hv.read_account("claude", "org-B")
    assert (acct.get("access"), acct.get("refresh"), acct.expires_ms()) == ("at-4", "rt-4", 1004)
    assert acct.public["credential_state"] == "ok" and acct.public["alias"] == "work"
    assert not ({"access", "refresh", "setup"} & set(acct.public))


def test_a_rotation_is_one_write_of_the_credential(warm_vault, monkeypatch):
    hv.write_account("claude", "org-R", {"access": "at-0", "refresh": "rt-0", "expires": "1"})
    writes = []
    real = hv._write
    monkeypatch.setattr(hv, "_write", lambda set_id, key, payload, org=None: (
        writes.append(set_id), real(set_id, key, payload, org))[1])
    hv.write_account("claude", "org-R", {"access": "at-1", "refresh": "rt-1", "expires": "2"})
    assert writes.count("autonomy.vault.harness-credential") == 1


def test_a_container_writes_through_the_dashboard_write_route(monkeypatch):
    """In a container the write goes to the dashboard's setting-write route
    (add_setting over HTTP, served by write_by_key), never an override."""
    calls = []

    class Client:
        def add_setting(self, *args, **kwargs):
            calls.append(("add", args, kwargs))
            return "sid"

        def override_setting(self, *args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("a vault value is never overridden")

    monkeypatch.setenv("GRAPH_API", "https://dashboard.example")
    monkeypatch.setattr("tools.graph.client.get_client", lambda: Client())
    assert hv._write("autonomy.vault.harness-credential", "claude:x", {"harness": "claude"}) == "sid"
    assert calls[0][1][0] == "autonomy.vault.harness-credential" and calls[0][1][2] == "claude:x"


def test_rows_hold_no_plaintext(warm_vault):
    hv.write_account("codex", "acct-9", {"id": "id-secret", "access": "at-secret", "refresh": "rt-secret"})
    conn = sqlite3.connect(str(warm_vault))
    try:
        blobs = " ".join(str(r[0]) for r in conn.execute("SELECT payload FROM settings"))
    finally:
        conn.close()
    assert "secret" not in blobs
    assert hv.read_account("codex", "acct-9").launchable


def test_cold_vault_reports_present_but_not_openable(warm_vault):
    hv.write_account("grok", "default", {"auth": '{"t": 1}'})
    settings_ops.set_personal_delegate_audited_key(None)
    accts = hv.list_accounts("grok")
    assert [a.id for a in accts] == ["default"]
    assert accts[0].openable is False
    assert accts[0].get("auth") is None
    # a public write still works cold, and keeps the credential's state
    hv.write_account("grok", "default", {"alias": "work"})
    assert hv.list_accounts("grok")[0].public["credential_state"] == "ok"


def test_setup_token_freshness_is_by_its_expiry():
    now = datetime(2026, 9, 22, tzinfo=timezone.utc)
    fresh = hv.Account("claude", "a", {"setup": "k", "setup_minted_at": (now - timedelta(days=10)).isoformat()})
    stale = hv.Account("claude", "b", {"setup": "k", "setup_minted_at": (now - timedelta(days=400)).isoformat()})
    none = hv.Account("claude", "c", {"access": "x", "refresh": "y"})
    assert fresh.setup_token_fresh(now) and not stale.setup_token_fresh(now) and not none.setup_token_fresh(now)


def test_remove_account_removes_every_row(warm_vault):
    hv.write_account("claude", "org-B", {"setup": "k", "alias": "b"})
    assert hv.remove_account("claude", "org-B") == 2
    assert hv.read_account("claude", "org-B") is None
    assert hv.remove_account("claude", "org-B") == 0


# ── the one-time migration of the pre-vault rows ─────────────


def _insert_plaintext(db, set_id, key, payload, created_at="2026-09-01T00:00:00Z"):
    import json, sqlite3, uuid
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "INSERT INTO settings (id, set_id, schema_revision, key, payload, "
            "publication_state, created_at, updated_at) VALUES (?, ?, 1, ?, ?, 'raw', ?, ?)",
            (str(uuid.uuid4()), set_id, key, json.dumps(payload), created_at, created_at),
        )
        conn.commit()
    finally:
        conn.close()
    GraphDB.close_all_pooled()


def test_migration_seals_pre_vault_rows_and_deprecates_them(warm_vault):
    _insert_plaintext(warm_vault, "dashboard.claude.credentials", "org-A", {
        "alias": "gmail", "organization_name": "Org A", "account_email": "a@example.com",
        "access_token": "at-A", "refresh_token": "rt-A", "expires_at_ms": 9000,
        "scopes": ["user:profile", "user:inference"], "last_refresh_at": "2026-09-10T00:00:00Z",
    })
    _insert_plaintext(warm_vault, "dashboard.claude.setup_tokens", "org-A",
                      {"raw_key": "sk-ant-oat01-A"}, created_at="2026-09-05T00:00:00Z")
    _insert_plaintext(warm_vault, "dashboard.codex.credentials", "acct-9", {
        "auth_mode": "chatgpt", "email": "dev@example.com", "id_token": "id-9",
        "access_token": "ct-9", "refresh_token": "cr-9", "expires_at_ms": 7000,
    })
    counts = hv.migrate_plaintext_accounts()
    assert counts == {"claude": 1, "setup_tokens": 1, "codex": 1, "deprecated": 3,
                      "scrubbed": 3, "failed": 0}
    claude = hv.read_account("claude", "org-A")
    assert claude.get("setup") == "sk-ant-oat01-A"
    assert claude.get("setup_minted_at") == "2026-09-05T00:00:00Z"
    assert claude.get("alias") == "gmail" and claude.get("access") == "at-A"
    assert claude.expires_ms() == 9000 and claude.setup_token_fresh()
    codex = hv.read_account("codex", "acct-9")
    assert codex.launchable and codex.get("email") == "dev@example.com"
    # a second run finds nothing left
    assert hv.migrate_plaintext_accounts() == {"claude": 0, "setup_tokens": 0, "codex": 0,
                                               "deprecated": 0, "scrubbed": 0, "failed": 0}
    from tools.graph import ops
    assert ops.read_set("dashboard.claude.credentials", org="personal", peers=[]).members == []


# ── erasing the migrated rows' secrets (auto-se3e2) ──────────


def _stored(db, set_id):
    import json, sqlite3
    conn = sqlite3.connect(str(db))
    try:
        return [(json.loads(p), d) for p, d in conn.execute(
            "SELECT payload, deprecated FROM settings WHERE set_id = ?", (set_id,))]
    finally:
        conn.close()


def _seed_all(db):
    _insert_plaintext(db, "dashboard.claude.credentials", "org-A", {
        "alias": "gmail", "organization_name": "Org A", "account_email": "a@example.com",
        "access_token": "sec.access.claude", "refresh_token": "sec.refresh.claude", "expires_at_ms": 9000,
    })
    _insert_plaintext(db, "dashboard.claude.setup_tokens", "org-A",
                      {"raw_key": "sec.setup.claude"})
    _insert_plaintext(db, "dashboard.codex.credentials", "acct-9", {
        "email": "dev@example.com", "id_token": "sec.id.codex",
        "access_token": "sec.access.codex", "refresh_token": "sec.refresh.codex", "expires_at_ms": 7000,
    })


def test_a_migrated_row_keeps_no_secret_and_its_diagnosis(warm_vault):
    _seed_all(warm_vault)
    hv.migrate_plaintext_accounts()
    for set_id in ("dashboard.claude.credentials", "dashboard.claude.setup_tokens",
                   "dashboard.codex.credentials"):
        [(payload, deprecated)] = _stored(warm_vault, set_id)
        assert deprecated == 1
        assert not any(payload.get(f) for f in hv.RETIRED_SECRET_FIELDS), payload
    [(claude, _)] = _stored(warm_vault, "dashboard.claude.credentials")
    assert claude == {"alias": "gmail", "organization_name": "Org A",
                      "account_email": "a@example.com", "expires_at_ms": 9000}
    # ... and every account still reads from the vault.
    assert hv.read_account("claude", "org-A").get("refresh") == "sec.refresh.claude"
    assert hv.read_account("claude", "org-A").get("setup") == "sec.setup.claude"
    assert hv.read_account("codex", "acct-9").get("refresh") == "sec.refresh.codex"
    # No plaintext left anywhere in the file, free space included. The
    # secrets contain '.', which no base64url ciphertext does, so a hit is
    # a real copy and never a coincidence.
    wal = warm_vault.with_name(warm_vault.name + "-wal")
    raw = warm_vault.read_bytes() + (wal.read_bytes() if wal.exists() else b"")
    for secret in (b"sec.refresh.claude", b"sec.access.claude", b"sec.setup.claude", b"sec.refresh.codex", b"sec.access.codex", b"sec.id.codex"):
        assert secret not in raw, secret


def test_a_row_whose_vault_write_fails_keeps_its_secrets(warm_vault, monkeypatch):
    _seed_all(warm_vault)
    real = hv.write_account

    def fail_codex(harness, account_id, parts):
        if harness == "codex":
            raise RuntimeError("vault sealer unavailable")
        return real(harness, account_id, parts)

    monkeypatch.setattr(hv, "write_account", fail_codex)
    counts = hv.migrate_plaintext_accounts()
    assert counts["failed"] == 1 and counts["claude"] == 1 and counts["setup_tokens"] == 1
    [(codex, deprecated)] = _stored(warm_vault, "dashboard.codex.credentials")
    assert deprecated == 0
    assert codex["refresh_token"] == "sec.refresh.codex" and codex["access_token"] == "sec.access.codex"
    # The others were migrated and erased regardless.
    [(claude, _)] = _stored(warm_vault, "dashboard.claude.credentials")
    assert "refresh_token" not in claude


def test_rows_migrated_before_the_erasure_are_scrubbed_once_confirmed(warm_vault):
    """A node migrated by the previous code holds deprecated rows with their
    secrets; the next startup erases them, but only once the vault copy is
    confirmed, and a second startup changes nothing."""
    _seed_all(warm_vault)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(hv, "scrub_migrated_secrets", lambda: 0)
        hv.migrate_plaintext_accounts()                 # the old behaviour
    [(before, _)] = _stored(warm_vault, "dashboard.claude.credentials")
    assert before["refresh_token"] == "sec.refresh.claude"

    # Vault copy unconfirmed (cold): nothing is erased.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(hv, "read_account", lambda *a, **k: None)
        assert hv.migrate_plaintext_accounts()["scrubbed"] == 0
    [(still, _)] = _stored(warm_vault, "dashboard.claude.credentials")
    assert still["refresh_token"] == "sec.refresh.claude"

    assert hv.migrate_plaintext_accounts()["scrubbed"] == 3
    snapshot = {s: _stored(warm_vault, s) for s in (
        "dashboard.claude.credentials", "dashboard.claude.setup_tokens",
        "dashboard.codex.credentials")}
    assert hv.migrate_plaintext_accounts() == {"claude": 0, "setup_tokens": 0, "codex": 0,
                                               "deprecated": 0, "scrubbed": 0, "failed": 0}
    assert snapshot == {s: _stored(warm_vault, s) for s in snapshot}


def test_listing_one_harness_opens_only_that_harness_s_credentials(warm_vault, monkeypatch):
    """The read filters by key prefix in the query, so the vault opens no
    other secret -- not another harness's accounts, not an unrelated
    credential -- to list one harness."""
    hv.write_account("claude", "org-A", {"alias": "a", "access": "at-1", "refresh": "rt-1"})
    hv.write_account("codex", "acct-9", {"id": "i", "access": "at-c", "refresh": "rt-c"})
    settings_ops.write_by_key(hv.VAULT_AUDITED_SET_ID, 1, "relay.token",
                              {"value": "unrelated-secret"}, org=None)
    opened = []
    real = settings_ops._unwrap_vault_locator

    def spy(locator, **kw):
        opened.append(kw["key"])
        return real(locator, **kw)

    monkeypatch.setattr(settings_ops, "_unwrap_vault_locator", spy)
    assert [a.id for a in hv.list_accounts("claude")] == ["org-A"]
    assert opened == ["claude:org-A"]


# ── the fold of the per-part vault rows ──────────────────────


def _seal_part(key, value):
    settings_ops.write_by_key(hv.VAULT_AUDITED_SET_ID, 1, key, {"value": value}, org=None)


def test_the_fold_makes_one_record_per_account_and_removes_the_part_rows(warm_vault):
    parts = {"setup": "sk-1", "setup_minted_at": "2026-09-01T00:00:00Z", "access": "at",
             "refresh": "rt", "expires": "9000", "scopes": "a,b", "alias": "max",
             "email": "m@x", "org_name": "Org", "refreshed_at": "-", "error": "-"}
    for part, value in parts.items():
        _seal_part(f"claude.account.org-1.{part}", value)
    for part, value in {"id": "idt", "access": "cat", "refresh": "crt", "expires": "5",
                        "email": "c@x", "refreshed_at": "-", "error": "-"}.items():
        _seal_part(f"codex.account.acct-1.{part}", value)
    _seal_part("relay.token", "unrelated")

    counts = hv.fold_vault_part_rows()
    assert counts == {"accounts": 2, "rows_removed": 18, "cold": 0, "failed": 0}
    left = {m.key for m in settings_ops.read_set(hv.VAULT_AUDITED_SET_ID, org=None, peers=[]).members}
    assert left == {"relay.token"}
    claude = hv.read_account("claude", "org-1")
    assert (claude.get("setup"), claude.get("access"), claude.get("refresh")) == ("sk-1", "at", "rt")
    assert claude.expires_ms() == 9000 and hv.scopes_list(claude.get("scopes")) == ["a", "b"]
    assert claude.public["setup_expires_at"] > claude.public["access_expires_at"]
    assert claude.get("error") is None and claude.public["credential_state"] == "ok"
    codex = hv.read_account("codex", "acct-1")
    assert (codex.get("id"), codex.get("access"), codex.expires_ms()) == ("idt", "cat", 5)
    assert hv.fold_vault_part_rows() == {"accounts": 0, "rows_removed": 0, "cold": 0, "failed": 0}


def test_the_fold_leaves_an_account_it_cannot_open(warm_vault):
    _seal_part("grok.account.default.auth", '{"t": 1}')
    settings_ops.set_personal_delegate_audited_key(None)
    assert hv.fold_vault_part_rows()["cold"] == 1
    assert {m.key for m in settings_ops.read_set(
        hv.VAULT_AUDITED_SET_ID, org=None, peers=[]).members} == {"grok.account.default.auth"}


def _tunnel(monkeypatch, allowed):
    from types import SimpleNamespace

    from tools.network import fleet_tunnel_server
    monkeypatch.setattr(fleet_tunnel_server, "state",
                        lambda: SimpleNamespace(allowed=allowed, reason="test"))


def test_the_fold_runs_only_with_the_vault_open_on_the_tunnel_server(warm_vault, monkeypatch):
    _seal_part("grok.account.default.auth", '{"t": 1}')
    _tunnel(monkeypatch, allowed=False)
    assert hv.fold_where_due() is None            # another machine folds; this one syncs
    _tunnel(monkeypatch, allowed=True)
    settings_ops.set_personal_delegate_audited_key(None)
    assert hv.fold_where_due() is None            # cold: nothing it could open
    settings_ops.set_personal_delegate_audited_key(warm_vault_key())
    assert hv.fold_where_due()["accounts"] == 1
    assert hv.read_account("grok", "default").get("auth") == '{"t": 1}'


def warm_vault_key():
    return derive_delegate_audited_recipient(bytes(range(32)))[0]


def test_unlock_schedules_the_fold(monkeypatch):
    from tools.dashboard import mcp_relay_routes, node_ssh, unlock_routes
    from tools.dashboard.plugins.backup import credentials as backup_credentials

    ran = []
    monkeypatch.setattr(backup_credentials, "release_offsite_in_background", lambda: None)
    monkeypatch.setattr(mcp_relay_routes, "release_relay_credentials", lambda: None)
    monkeypatch.setattr(node_ssh, "release_node_ssh_key", lambda: None)
    monkeypatch.setattr(hv, "fold_where_due", lambda: ran.append(1))
    unlock_routes._schedule_vault_releases()
    import time
    for _ in range(100):
        if ran:
            break
        time.sleep(0.01)
    assert ran == [1]


def test_a_container_change_is_merged_by_the_dashboard_not_read_here(monkeypatch):
    """auto-u0q28 option B: no route returns the sealed credential, so a
    container sends its parts and the dashboard merges them."""
    posted = []

    def post(path, body, org=None):
        posted.append((path, body, org))
        return {"account_id": "org-A", "public": {"alias": "a"}, "openable": True}

    def forbidden(*a, **k):
        raise AssertionError("a container cannot open the credential to merge it")

    monkeypatch.setattr(hv, "signins_via_dashboard", lambda: True)
    monkeypatch.setattr(hv, "_post_dashboard", post)
    monkeypatch.setattr(hv, "read_account", forbidden)
    acct = hv.write_account("claude", "org-A", {"access": "at-2"}, org="acme")
    assert posted == [("/api/harness/account", {"harness": "claude", "account_id": "org-A",
                                                "parts": {"access": "at-2"}, "org": "acme"},
                       "acme")]
    assert acct.public == {"alias": "a"} and acct.secret == {}


def _account_write(principal, body, organization=None):
    import asyncio

    from starlette.requests import Request

    from tools.dashboard import server

    raw = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": "/api/harness/account",
                       "headers": [], "query_string": b"",
                       "state": {"api_principal": principal,
                                 "api_organization": organization}}, receive)
    response = asyncio.run(server.api_harness_account_write(request))
    return response.status_code, json.loads(response.body)


def test_the_dashboard_merges_a_change_and_returns_no_secret(warm_vault, monkeypatch):
    from tools.dashboard import api_auth

    hv.write_account("claude", "org-A", {"alias": "a", "setup": "sk-KEEP",
                                         "setup_minted_at": "2026-09-01T00:00:00Z"})
    monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda r: None)
    session = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1")
    status, body = _account_write(session, {
        "harness": "claude", "account_id": "org-A",
        "parts": {"access": "at-NEW", "refresh": "rt-NEW", "expires": "9999999999999"}})
    assert status == 200, body
    assert "NEW" not in json.dumps(body) and "KEEP" not in json.dumps(body)
    merged = hv.read_account("claude", "org-A")
    assert (merged.get("setup"), merged.get("access")) == ("sk-KEEP", "at-NEW")


def test_an_organization_s_accounts_are_written_only_by_its_sessions_or_the_operator(
        warm_vault, monkeypatch):
    from tools.dashboard import api_auth, vault_routes

    monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda r: None)
    monkeypatch.setattr(vault_routes, "is_operator_terminal", lambda p: False)
    other = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s", org="beta")
    status, _ = _account_write(other, {"harness": "claude", "account_id": "O1",
                                       "parts": {"alias": "x"}, "org": "acme"}, "beta")
    assert status == 403


def test_an_organization_session_cannot_write_the_operator_s_personal_accounts(
        warm_vault, monkeypatch):
    """Validator auto-1031-043648: org null names the personal sets, which an
    organization's session may not change."""
    from tools.dashboard import api_auth

    hv.write_account("claude", "org-A", {"alias": "mine"})
    monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda r: None)
    acme = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s", org="acme")
    status, _ = _account_write(acme, {"harness": "claude", "account_id": "org-A",
                                      "parts": {"alias": "theirs"}, "org": None}, "acme")
    assert status == 403
    assert hv.read_account("claude", "org-A").get("alias") == "mine"
