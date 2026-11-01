"""auto-r2lpw.12: every vault secret carries ``access`` (dashboard | session |
all; a row without it is ``all``), stored outside the AEAD so a release reads
it without opening the secret. A ``dashboard`` secret is never delivered into
a session, and changing ``access`` needs the member's persona signature in
either store (graph://52d41773-fb9 §5.9, §12 item 1)."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from tools.dashboard import vault_open_approvals, vault_release_delivery, vault_routes
from tools.dashboard.tests.test_vault_credential_share import _client as _share_client
from tools.dashboard.tests.test_vault_credential_share import _org_session, _url
from tools.dashboard.tests.test_vault_operator_org_verbs import (  # noqa: F401 -- fixture
    CONTAINER,
    _vault_app,
    store,
)
from tools.graph import harness_credentials as hv
from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID, VAULT_SECURED_SET_ID
from tools.graph.vault_release import _read_in_process
from tools.network.settingskit.authority import persona_signature_required
from tools.vault import personal_object, storage_object
from tools.vault.errors import VaultError

GH = "github.token"
_IDS = dict(genesis_id="g" * 8, domain_id="d" * 8, object_id="o" * 8,
            revision_id="r" * 8, storage_state_id="s" * 8, tier="audited")


def _write(access, value="ghp_SECRET", key=GH):
    return settings_ops.write_by_key(VAULT_AUDITED_SET_ID, 1, key, {"value": value},
                                     org=None, vault_access=access)


# ── stored outside the AEAD, read without opening ───────────────────────


def test_an_organization_locator_carries_access_and_an_old_one_reads_as_all():
    assert personal_object.row_access(storage_object.build_locator(**_IDS, access="dashboard")) \
        == "dashboard"
    assert personal_object.row_access(storage_object.build_locator(**_IDS)) == "all"
    with pytest.raises(VaultError):
        storage_object.build_locator(**_IDS, access="everyone")


def test_a_personal_row_carries_access_and_reads_it_without_opening(store):  # noqa: F811
    _write("dashboard")
    listed = {m.key: m.vault_access for m in
              settings_ops.read_set(VAULT_AUDITED_SET_ID, org=None, peers=[]).members}
    assert listed[GH] == "dashboard"            # a listing opens nothing
    opened = settings_ops.read_set(VAULT_AUDITED_SET_ID, org=None, peers=[], key_equals=GH)
    assert opened.members[0].payload == {"value": "ghp_SECRET"}   # the row still opens


# ── refused on every path into a session ─────────────────────────────────


def test_the_launcher_does_not_resolve_a_dashboard_secret(monkeypatch, store):  # noqa: F811
    from agents import session_launcher

    # The launcher refuses a cold vault first; personal audited rows open
    # with the warm delegate key, so any registered holder is warm here.
    monkeypatch.setattr(settings_ops, "_vault_key_holder", object())
    _write("dashboard")
    _write("session", value="sk-OK", key="openrouter.key")
    assert session_launcher._resolve_credential(GH) is None
    assert session_launcher._resolve_credential("openrouter.key") == "sk-OK"


def test_in_session_delivery_refuses_a_dashboard_secret(monkeypatch, store):  # noqa: F811
    _write("dashboard")
    written = []
    monkeypatch.setattr(vault_release_delivery, "deliver_secret_file",
                        lambda container, filename, data, **_k: written.append(filename))
    client = _vault_app(monkeypatch, CONTAINER, None)
    r = client.post(f"/api/vault/credential/{VAULT_AUDITED_SET_ID}/{GH}/deliver", json={})
    assert r.status_code == 403, r.text
    assert written == [] and "ghp_SECRET" not in r.text


def test_a_harness_credential_marked_dashboard_does_not_open_for_a_launch(monkeypatch):
    rows = {"autonomy.harness.account": SimpleNamespace(id="p", payload={"harness": "claude"}),
            "autonomy.vault.harness-credential": SimpleNamespace(
                id="c", payload={"harness": "claude", "setup": "SECRET"}, vault_access="dashboard")}
    monkeypatch.setattr(hv, "_read_one", lambda set_id, key, org: rows.get(set_id))
    acct = hv.read_credential("claude", "org-A")
    assert acct.openable is False and not acct.secret


def test_a_secured_release_into_a_session_is_refused_before_any_approval(monkeypatch):
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind

    member = SimpleNamespace(key="ssh.key", vault_access="dashboard", vault_error=None,
                             sealed_content_key={"policy_class_id": "personal-root"})
    monkeypatch.setattr(vault_open_approvals.dashboard_db, "get_session",
                        lambda name: {"project": "autonomy-developer"})
    monkeypatch.setattr(vault_open_approvals, "_setting_route",
                        lambda p, set_id, key, operator_org=None: (key, None))
    monkeypatch.setattr(vault_open_approvals.settings_ops, "read_set",
                        lambda *a, **k: SimpleNamespace(members=[member]))
    principal = ApiPrincipal(ApiPrincipalKind.LOCAL_SESSION, subject="auto-x")
    with pytest.raises(PermissionError, match="not released into sessions"):
        vault_open_approvals.freeze_request(
            principal, {"set_id": VAULT_SECURED_SET_ID, "key": "ssh.key"})


def test_an_in_process_host_read_refuses_a_dashboard_secret():
    member = SimpleNamespace(key=GH, vault_access="dashboard", vault_error=None,
                             payload={"value": "ghp_SECRET"})
    client = SimpleNamespace(read_set=lambda *a, **k: SimpleNamespace(members=[member]))
    with pytest.raises(RuntimeError, match="not released into sessions"):
        _read_in_process(client, VAULT_AUDITED_SET_ID, GH, None, "audited")


def test_sharing_keeps_the_sources_access(monkeypatch):
    member = SimpleNamespace(key="blindhash:gh", payload={"value": "v"}, vault_error=None,
                             stored_revision=1, vault_access="dashboard")
    client = _share_client(monkeypatch, _org_session(), members=[member])
    seen = []
    monkeypatch.setattr(vault_routes.settings_ops, "write_by_key",
                        lambda *a, **k: seen.append(k.get("vault_access")) or "setting-new")
    assert client.post(_url("gh"), json={"to_org": "autonomy"}).status_code == 200
    assert seen == ["dashboard"]


# ── changing access needs the persona ─────────────────────────────────────


def test_replacing_a_secret_with_another_access_is_refused_without_the_persona(store):  # noqa: F811
    _write("all")
    with pytest.raises(settings_ops.SettingsSignerRefused) as info:
        _write("dashboard")
    assert info.value.reason == "signer_tier_persona_required"
    _write("all", value="ghp_ROTATED")          # same access: an ordinary replacement


def _held_conn(held_payload):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE settings (id TEXT, set_id TEXT, key TEXT, payload TEXT, "
                 "supersedes TEXT, excludes TEXT)")
    conn.execute("INSERT INTO settings VALUES ('held', ?, ?, ?, NULL, NULL)",
                 (VAULT_AUDITED_SET_ID, GH, json.dumps(held_payload)))
    return conn


def test_the_one_rule_requires_the_persona_for_an_access_change_in_an_organization_store():
    held = storage_object.build_locator(**_IDS)
    for incoming, needed in ((storage_object.build_locator(**_IDS, access="dashboard"), True),
                             (storage_object.build_locator(**_IDS, access="all"), False)):
        assert persona_signature_required(
            _held_conn(held), organization_store=True, set_id=VAULT_AUDITED_SET_ID,
            schema_revision=1, key=GH, row_id="incoming", stored_payload=incoming) is needed


def test_ingest_asks_the_rule_with_the_incoming_rows_payload():
    from tools.network.fleet_sync import materialize

    held = storage_object.build_locator(**_IDS)
    row = {"set_id": VAULT_AUDITED_SET_ID, "schema_revision": 1, "key": GH, "id": "incoming",
           "payload": json.dumps(storage_object.build_locator(**_IDS, access="dashboard"))}
    assert materialize._persona_signature_required(_held_conn(held), row, True, False) is True
