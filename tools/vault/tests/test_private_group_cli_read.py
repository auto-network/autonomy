"""``graph vault read`` / ``list --org`` reach a secret inside a private group
the caller's dashboard is a member of (B9 auto-cyi5p, coordinator 2026-11-02:
the push procedure and release signing read moved secrets by name).

The CLI runs over a client whose requests go to the dashboard's real vault
routes as the member's own dashboard (``LifecycleOrg.act_as``): an audited
group secret is delivered to the caller's path, a secured one raises the
Central request (``vault_open``'s planner, unchanged), and a non-member is
told exactly what it is told of an absent name.
"""

from __future__ import annotations

import shutil
from types import SimpleNamespace

import pytest

from tools.graph import settings_ops, vault_cmd
from tools.graph.client import GraphHttpError, _translate_http_error
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
)
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg

_SESSION = "host-1102-000000"


def _refused():
    """What the client raises when the dashboard refuses to take a request."""
    return _translate_http_error(400, {"error": "invalid_request"})


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.dashboard import vault_release_delivery, vault_routes
    from tools.dashboard.dao import dashboard_db
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    monkeypatch.setattr(settings_ops, "_vault_key_holder", settings_ops._vault_key_holder)
    # The harness's organization is founded in its ledger, not the machine's org registry.
    monkeypatch.setattr(vault_routes, "operator_named_org_refusal", lambda slug: None)
    # The operator's host terminal: a live host session of this dashboard.
    monkeypatch.setattr(dashboard_db, "get_session",
                        lambda name: {"type": "host", "project": "host"} if name == _SESSION else None)
    delivered = []

    def deliver(row, payload):
        delivered.append((row["request"]["setting"], payload))
        return {"delivery": "session-ramfs", "path": "/run/secrets/" + row["request"]["setting"]["key"]}

    monkeypatch.setattr(vault_release_delivery, "deliver_payload", deliver)
    world = LifecycleOrg(tmp_path, monkeypatch)
    world.delivered = delivered
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


def _routes(kind):
    """The vault routes behind a stand-in for ApiIdentityMiddleware stamping
    one principal of *kind*, naming ORG."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, vault_routes

    principal = api_auth.ApiPrincipal(
        kind, subject=_SESSION,
        org=ORG if kind is api_auth.ApiPrincipalKind.ORG_SESSION else None)

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(
                    api_principal=principal, api_organization=ORG)
            await self.app(scope, receive, send)

    return TestClient(Stamp(Starlette(routes=vault_routes.ROUTES)))


def _cli_client(kind=None):
    """The real HttpClient, its requests sent to the vault routes as *kind*
    (default the operator's host terminal); its organization reads resolve
    through ``settings_ops.read_set`` as /api/graph/settings does."""
    from tools.dashboard.api_auth import ApiPrincipalKind
    from tools.graph.client import HttpClient

    routes = _routes(kind or ApiPrincipalKind.LOCAL_SESSION)
    client = HttpClient("https://dashboard.test")

    def request(method, path, *, body=None, headers=None, **_kw):
        if path == "/api/approvals":
            # What the approvals route answers any request that vault_open's
            # planner refuses; the planner itself is tested below.
            raise _refused()
        response = routes.request(method, path, json=body)
        if response.status_code >= 400:
            raise RuntimeError(response.json().get("error"))
        return response.json()

    client._request = request
    client.read_set = lambda set_id, *, org, **_kw: settings_ops.read_set(set_id, org=org, peers=[])
    return client


def _read(monkeypatch, client, name):
    import argparse

    monkeypatch.setattr(vault_cmd, "get_client", lambda: client)
    parser = argparse.ArgumentParser()
    vault_cmd.attach_vault_subparser(parser.add_subparsers())
    args = parser.parse_args(["vault", "read", name, "--org", ORG])
    args.func(args)


def _crew(org):
    """A charters private {A}; B is in the organization only; A deposits
    an audited secret into the group."""
    a, b = org.admit(), org.admit()
    org.act_as(a)
    charter = org.charter_private(a, "release", [a])
    org.act_as(a)
    org.write_audited("deploy-token", "deploy-value", group=charter.group_id)
    org.act_as(a)
    _unlocked(org)
    return a, b, charter


def _unlocked(org):
    """The acting dashboard's reads and its audiences open with its own key
    cache, as after sign-in."""
    from tools.dashboard import unlock_routes
    from tools.vault.key_holder import register_key_holder

    register_key_holder(org.cache)
    org._monkeypatch.setitem(unlock_routes._VAULT_CACHE, "cache", org.cache)


def test_the_members_terminal_reads_an_audited_group_secret_to_its_path(org, monkeypatch, capsys):
    """The CLI finds the name through the member's audiences and the deliver
    route opens the group's row: the path is printed, the value delivered."""
    _crew(org)
    _read(monkeypatch, _cli_client(), "deploy-token")
    assert capsys.readouterr().out.strip() == "/run/secrets/deploy-token"
    [(setting, payload)] = org.delivered
    assert setting == {"set_id": ORG_VAULT_AUDITED_SET_ID, "key": "deploy-token"}
    assert payload == {"value": "deploy-value"}


def test_the_members_list_shows_the_group_secret_by_name(org, monkeypatch, capsys):
    import argparse

    _crew(org)
    monkeypatch.setattr(vault_cmd, "get_client", _cli_client)
    parser = argparse.ArgumentParser()
    vault_cmd.attach_vault_subparser(parser.add_subparsers())
    args = parser.parse_args(["vault", "list", "--org", ORG])
    args.func(args)
    out = capsys.readouterr().out
    assert "deploy-token" in out and "(group release)" in out
    assert "deploy-value" not in out


def test_a_non_members_terminal_is_told_what_it_is_told_of_an_absent_name(org, monkeypatch, capsys):
    """B's dashboard is not in the group: the CLI and the deliver route both
    answer exactly as for a name nobody holds."""
    _a, b, _charter = _crew(org)
    org.act_as(b)
    _unlocked(org)
    for name in ("deploy-token", "nobodys-token"):
        with pytest.raises(SystemExit):
            _read(monkeypatch, _cli_client(), name)
    errors = capsys.readouterr().err.splitlines()
    assert errors[0].replace("deploy-token", "X") == errors[1].replace("nobodys-token", "X")
    route = _routes(_kind("LOCAL_SESSION"))
    held, absent = (route.post(f"/api/vault/credential/{ORG_VAULT_AUDITED_SET_ID}/{n}/deliver",
                               json={}) for n in ("deploy-token", "nobodys-token"))
    assert held.status_code == absent.status_code == 404
    assert held.json()["error"].replace("deploy-token", "X") == \
        absent.json()["error"].replace("nobodys-token", "X")
    assert org.delivered == []


def test_an_organization_session_is_not_delivered_a_group_secret(org):
    """Ruling Q3: on the member's own dashboard, an organization session's
    deliver of a group secret is refused as for an absent name."""
    _crew(org)
    route = _routes(_kind("ORG_SESSION"))
    held, absent = (route.post(f"/api/vault/credential/{ORG_VAULT_AUDITED_SET_ID}/{n}/deliver",
                               json={}) for n in ("deploy-token", "nobodys-token"))
    assert held.status_code == absent.status_code == 404
    assert held.json()["error"].replace("deploy-token", "X") == \
        absent.json()["error"].replace("nobodys-token", "X")
    assert org.delivered == []


def test_the_same_name_in_the_organization_and_a_group_is_ambiguous(org, monkeypatch, capsys):
    _a, _b, _charter = _crew(org)
    org.write_audited("deploy-token", "org-value")
    with pytest.raises(SystemExit):
        _read(monkeypatch, _cli_client(), "deploy-token")
    assert "more than one audience" in capsys.readouterr().err
    route = _routes(_kind("LOCAL_SESSION"))
    response = route.post(
        f"/api/vault/credential/{ORG_VAULT_AUDITED_SET_ID}/deploy-token/deliver", json={})
    assert response.status_code == 400
    assert org.delivered == []


def test_the_members_secured_group_secret_raises_the_central_request(org, monkeypatch, capsys):
    """A secured group secret is not delivered unattended: the CLI's read
    reaches vault_open, whose planner freezes the group's row for the
    operator's approval in Central (B4 R-e, unchanged)."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    from tools.dashboard import api_auth, vault_open_approvals

    a, _b, charter = _crew(org)
    org.ensure_generation(charter.group_id)
    org.write_secured("cosign-key", "cosign-value", group=charter.group_id)
    org.act_as(a)
    _unlocked(org)
    client = _cli_client()
    frozen = []
    # The Central ceremony's own bootstrap (the member's enrolled root) is not
    # what this test proves; the row and class it freezes are.
    monkeypatch.setattr(vault_open_approvals, "_ceremony_bootstrap", lambda *a: {})

    def request_vault_open(set_id, key, *, org, ttl_seconds=0, **_kw):
        principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION,
                                          subject=_SESSION)
        frozen.append(vault_open_approvals.freeze_request(
            principal, {"set_id": set_id, "key": key}, operator_org=org))
        return {"pending": True, "approval_id": "ap-1", "path": f"/run/secrets/{key}"}

    client.request_vault_open = request_vault_open
    _read(monkeypatch, client, "cosign-key")
    assert "pending" in capsys.readouterr().out
    [(safe, staged)] = frozen
    assert safe["setting"]["key"] == "cosign-key"
    assert safe["setting"]["set_id"] == ORG_VAULT_SECURED_SET_ID
    assert staged["group_id"] == charter.group_id
    assert org.delivered == []


def test_the_audiences_routes_refusal_is_no_group_and_any_other_failure_surfaces():
    """An organization session's /api/orgs/{slug}/audiences is refused (403):
    that refusal is the route's answer that the caller sees no group (ruling
    Q3). Any other failure is not hidden as an empty list."""
    from tools.graph.client import GraphHttpError

    class Failing:
        def __init__(self, exc):
            self.exc = exc

        def org_audiences(self, org):
            raise self.exc

    refused = GraphHttpError("global operator authority required", 403)
    assert vault_cmd._group_secrets(Failing(refused), ORG) == []
    for exc in (GraphHttpError("boom", 500), RuntimeError("connection reset")):
        with pytest.raises(type(exc)):
            vault_cmd._group_secrets(Failing(exc), ORG)


def _kind(name):
    from tools.dashboard.api_auth import ApiPrincipalKind

    return ApiPrincipalKind[name]


class _SessionClient:
    """An organization session's client: no list shows it the group's secret.
    The dashboard takes a request for a name in *asks_for* and refuses every
    other with the one answer it has."""

    def __init__(self, asks_for=()):
        self.asks_for, self.asked = asks_for, []

    def read_set(self, set_id, *, org, **_kw):
        return SimpleNamespace(members=[])

    def org_audiences(self, org):
        raise GraphHttpError("forbidden", 403)

    def deliver_vault_credential(self, *_a, **_kw):
        raise AssertionError("an audited secret of a group is never asked for by name")

    def request_vault_open(self, set_id, key, *, org, ttl_seconds=0, wait_seconds=None):
        self.asked.append((set_id, key, org))
        if key not in self.asks_for:
            raise _refused()
        return {"pending": True, "approval_id": "ap-1", "name": key, "path": f"/run/secrets/{key}"}


def test_a_session_in_the_group_asks_for_its_secured_secret_by_name(monkeypatch, capsys):
    client = _SessionClient(asks_for=("cosign-key",))
    _read(monkeypatch, client, "cosign-key")
    out = capsys.readouterr()
    assert "ap-1" in out.out and "/run/secrets/cosign-key" in out.out and out.err == ""
    assert client.asked == [(ORG_VAULT_SECURED_SET_ID, "cosign-key", ORG)]


def test_every_other_session_is_told_the_same_as_of_a_name_nobody_holds(org, monkeypatch, capsys):
    """The dashboard's own refusal and the command's words are letter for
    letter the same, whether a group holds the name or nobody does."""
    from tools.dashboard import api_auth, vault_open_approvals
    from tools.dashboard.dao import dashboard_db

    _a, _b, charter = _crew(org)
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"type": "container", "project": "outside"})
    monkeypatch.setattr(api_auth, "workspace_group",
                        lambda workspace: charter.group_id if workspace == "inside" else None)
    held = []
    monkeypatch.setattr(vault_open_approvals, "_private_secured",
                        lambda _org, _set, key, *_group: held.append(key))
    session = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=_SESSION, org=ORG)
    said = []
    for name in ("cosign-key", "nobodys-key"):
        with pytest.raises(ValueError) as refused:
            vault_open_approvals.freeze_request(session, {"set_id": ORG_VAULT_SECURED_SET_ID, "key": name})
        said.append(str(refused.value).replace(name, "X"))
        with pytest.raises(SystemExit):
            _read(monkeypatch, _SessionClient(), name)
        said.append(capsys.readouterr().err.replace(name, "X"))
    assert said[:2] == said[2:] and held == []                       # the group was not even looked into
    assert said[1] == "Error: no vault secret named 'X' in the --org vault\n"
