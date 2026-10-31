"""auto-u0q28 rules 1-2: the deliver route serves every ``@vaulted`` set by
its declared tier and home, never by its name; the value lands in the
caller's ramfs at ``/run/secrets/<set-id>/<key>`` and only the path comes
back. Exercised through the route against a real warm personal store."""

from __future__ import annotations

import json

from tools.dashboard import vault_release_delivery
from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
from tools.dashboard.tests.test_vault_operator_org_verbs import (  # noqa: F401 -- fixture
    CONTAINER,
    _vault_app,
    store,
)
from tools.graph import harness_credentials as hv


def _helper(monkeypatch):
    written = []
    monkeypatch.setattr(vault_release_delivery, "deliver_secret_file",
                        lambda container, filename, data, **_k: written.append(
                            (container, filename, data)))
    return written


def test_a_harness_credential_is_delivered_as_its_document(monkeypatch, store):  # noqa: F811
    hv.write_account("claude", "org-A", {"alias": "a", "access": "at-SECRET",
                                         "refresh": "rt-SECRET", "expires": "9999999999999"})
    written = _helper(monkeypatch)
    client = _vault_app(monkeypatch, CONTAINER, None)
    r = client.post("/api/vault/credential/autonomy.vault.harness-credential/claude:org-A/deliver",
                    json={})
    assert r.status_code == 200, r.text
    assert r.json()["path"] == "/run/secrets/autonomy.vault.harness-credential/claude:org-A"
    assert "SECRET" not in r.text
    [(container, filename, data)] = written
    assert (container, filename) == (CONTAINER.subject,
                                     "autonomy.vault.harness-credential/claude:org-A")
    assert json.loads(data)["access"] == "at-SECRET"


def test_a_set_that_is_not_vaulted_is_refused_by_its_schema(monkeypatch, store):  # noqa: F811
    client = _vault_app(monkeypatch, CONTAINER, None)
    r = client.post("/api/vault/credential/autonomy.harness.account/claude:org-A/deliver",
                    json={})
    assert r.status_code == 400 and "not a vaulted set" in r.json()["error"]


def test_a_secured_set_is_refused_by_its_tier(monkeypatch, store):  # noqa: F811
    client = _vault_app(monkeypatch, CONTAINER, None)
    r = client.post("/api/vault/credential/autonomy.vault.secured/k/deliver", json={})
    assert r.status_code == 400 and "operator ceremony" in r.json()["error"]


def test_a_machine_secret_is_not_delivered_to_an_organization_session(monkeypatch, store):  # noqa: F811
    """Operator decision C: machine-homed secrets go only to sessions with
    operator authority launched on this machine."""
    from tools.dashboard.dao import dashboard_db

    org_session = ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="auto-org", org="acme")
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"type": "container"})
    written = _helper(monkeypatch)
    client = _vault_app(monkeypatch, org_session, "acme")
    r = client.post("/api/vault/credential/autonomy.machine.vault.audited/k/deliver", json={})
    assert r.status_code == 403, r.text
    assert written == []
