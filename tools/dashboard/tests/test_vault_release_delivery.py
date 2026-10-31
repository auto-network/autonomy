"""The vault-open plaintext lands only in the session's PRIVATE ramfs.

The delivered artifact is the VALUE in its final shape — raw credential
bytes at ``/run/secrets/<credential-name>`` inside the requesting
container's own mount namespace — never an envelope, never a shared host
path. The ledger commits before the helper runs.
"""

from __future__ import annotations

import json

import pytest

from tools.dashboard import vault_release_delivery as delivery
from tools.dashboard.dao import vault_audit


@pytest.fixture(autouse=True)
def _machine_store(tmp_path, monkeypatch):
    """Release audit rows are machine-homed Settings; isolate via the data root."""
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)


@pytest.fixture
def helper(monkeypatch):
    """Capture the in-container write; the real one needs a live container."""
    calls: list[tuple] = []

    def fake_deliver(container, filename, data, **_kw):
        calls.append((container, filename, data, vault_audit.get("release-1")))
        return f"/run/secrets/{filename}"

    monkeypatch.setattr(delivery, "deliver_secret_file", fake_deliver)
    return calls


def _row(ttl_seconds=0, key="mac.ssh"):
    return {
        "id": "release-1",
        "session": "auto-requester",
        "request": {
            "target": f"autonomy.vault.secured/{key}",
            "ttl_seconds": ttl_seconds,
            "setting": {
                "set_id": "autonomy.vault.secured",
                "key": key,
            },
        },
    }


def test_record_first_then_private_write_returns_only_receipt(helper):
    secret = "private-material-must-not-enter-receipt"
    receipt = delivery.deliver_payload(_row(), {"value": secret}, now=100.0)

    assert receipt == {
        "release_id": "release-1",
        "delivery": "session-ramfs",
        "path": "/run/secrets/autonomy.vault.secured/mac.ssh",
        "ttl_seconds": 0,
    }
    (container, filename, data, record_at_write) = helper[0]
    assert container == "auto-requester"
    assert filename == "autonomy.vault.secured/mac.ssh"
    # RAW bytes, byte-identical to the sealed value — no envelope.
    assert data == secret.encode()
    # The durable record committed BEFORE the helper ran.
    assert record_at_write is not None
    record = vault_audit.get("release-1")
    assert record["container_path"] == "/run/secrets/autonomy.vault.secured/mac.ssh"
    # No host path exists — the locator names the container namespace.
    assert record["host_path"].startswith("container-ns:auto-requester:")
    # Default TTL 0 = full container lifespan: no deadline.
    assert record["expires_at"] is None
    assert secret not in json.dumps(record)
    assert secret not in json.dumps(receipt)


def test_org_derived_key_delivers_under_its_bare_credential_name(helper):
    receipt = delivery.deliver_payload(
        _row(key="blindhash:fleet-ssh-key"), {"value": "KEY BYTES"}, now=100.0,
    )
    assert receipt["path"] == "/run/secrets/autonomy.vault.secured/fleet-ssh-key"
    assert helper[0][1] == "autonomy.vault.secured/fleet-ssh-key"


def test_structured_payload_without_single_value_is_refused(helper):
    """A one-field schema delivers that field; a payload without it is
    refused before anything is recorded."""
    with pytest.raises(delivery.VaultDeliveryError, match="'value'"):
        delivery.deliver_payload(
            _row(), {"private_key": "no", "port": 22}, now=100.0,
        )
    assert helper == []
    assert vault_audit.get("release-1") is None


def test_absent_ttl_defaults_to_lifespan(helper):
    row = _row()
    del row["request"]["ttl_seconds"]
    receipt = delivery.deliver_payload(row, {"value": "v"}, now=100.0)
    assert receipt["ttl_seconds"] == 0
    assert vault_audit.get("release-1")["expires_at"] is None


def test_positive_ttl_sets_a_deadline_from_delivery(helper):
    receipt = delivery.deliver_payload(_row(ttl_seconds=90), {"value": "v"}, now=100.0)
    assert receipt["ttl_seconds"] == 90
    record = vault_audit.get("release-1")
    assert record["expires_at"] == record["delivered_at"] + 90 * 1000


def test_negative_ttl_is_refused(helper):
    with pytest.raises(delivery.VaultDeliveryError, match="ttl_seconds"):
        delivery.deliver_payload(_row(ttl_seconds=-1), {"value": "v"}, now=100.0)
    assert helper == []
    assert vault_audit.get("release-1") is None


def test_helper_failure_closes_the_ledger_as_delivery_failed(monkeypatch):
    from agents.secret_ramfs import ProvisionError

    def refuse(container, filename, data, **_kw):
        raise ProvisionError("container not running")

    monkeypatch.setattr(delivery, "deliver_secret_file", refuse)
    with pytest.raises(delivery.VaultDeliveryError, match="not running"):
        delivery.deliver_payload(_row(), {"value": "v"}, now=100.0)
    record = vault_audit.get("release-1")
    assert record["shred_reason"] == "delivery_failed"


def test_unsafe_session_or_release_names_are_refused(helper):
    bad = _row()
    bad["session"] = "../escape"
    with pytest.raises(delivery.VaultDeliveryError, match="unsafe session"):
        delivery.deliver_payload(bad, {"value": "v"}, now=100.0)
    assert helper == []


def test_one_delivery_writes_exactly_one_vault_audit_row(helper):
    """auto-njfhs acceptance: a vault read writes one ``autonomy.vault.audit``
    row in the machine store, and the old set id is not registered at all
    (no compatibility alias)."""
    from tools.graph import schemas, settings_ops
    from tools.graph.schemas.vault_audit import VAULT_AUDIT_SET_ID

    assert VAULT_AUDIT_SET_ID == "autonomy.vault.audit"
    delivery.deliver_payload(_row(), {"value": "v"}, now=100.0)
    rows = settings_ops.read_owned_set(VAULT_AUDIT_SET_ID, org="machine").members
    assert [m.key for m in rows] == ["release-1"]
    assert schemas.get_schema("autonomy.vault.release-lease", 1) is None


def test_a_browser_capability_release_is_held_for_the_session_never_delivered_to_it(
        helper, tmp_path, monkeypatch):
    from tools.dashboard.plugins.browser import grants

    monkeypatch.setattr(grants, "ROOT", tmp_path / "grants")
    receipt = delivery.deliver_to_capability(_row(key="STOREADDR"), {"value": "ab" * 32},
                                             "browser", now=100.0)
    assert receipt == {"release_id": "release-1", "delivery": "capability",
                       "path": "capability:browser", "ttl_seconds": 0}
    assert helper == []  # nothing entered the session's ramfs
    assert grants.held("auto-requester", "STOREADDR") == "ab" * 32
    held = tmp_path / "grants" / "auto-requester" / "STOREADDR"
    assert oct(held.stat().st_mode & 0o777) == "0o600"
    record = vault_audit.get("release-1")
    assert record["host_path"] == "capability:browser:auto-requester:STOREADDR"
    assert "ab" * 32 not in json.dumps(record)
    with pytest.raises(delivery.VaultDeliveryError):
        delivery.deliver_to_capability(_row(), {"value": "x"}, "mailbox")


def _set_row(set_id, key):
    return {"id": "release-1", "session": "auto-requester",
            "request": {"ttl_seconds": 0, "setting": {"set_id": set_id, "key": key}}}


def test_a_one_field_schema_delivers_that_field_whatever_its_name(helper):
    """Operator decision A: service-auth-secret declares only client_secret."""
    receipt = delivery.deliver_payload(
        _set_row("autonomy.network.service-auth-secret", "acme.oidc"),
        {"client_secret": "CS-1"}, now=100.0)
    assert receipt["path"] == "/run/secrets/autonomy.network.service-auth-secret/acme.oidc"
    assert helper[0][2] == b"CS-1"


def test_a_schema_with_no_single_field_delivers_the_document_as_json(helper):
    """Operator decision A: a harness credential is a document; its key keeps
    the harness prefix, which is part of the key, not an org namespace."""
    payload = {"harness": "claude", "access": "at", "refresh": "rt"}
    receipt = delivery.deliver_payload(
        _set_row("autonomy.vault.harness-credential", "claude:org-A"), payload, now=100.0)
    assert receipt["path"] == "/run/secrets/autonomy.vault.harness-credential/claude:org-A"
    assert json.loads(helper[0][2]) == payload
