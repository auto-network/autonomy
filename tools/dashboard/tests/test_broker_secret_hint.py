"""What a broker without its secret tells whoever asked: a command that works
as it stands. It is run here word for word, the person answers it in Central,
and the broker is configured."""

from __future__ import annotations

import argparse
import shlex
import sys
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agents.capabilities.jira.backend import api as jira
from agents.capabilities.mailbox.backend import api as mailbox
from tools.dashboard import api_auth, approvals_routes, vault_routes
from tools.dashboard.dao import dashboard_db
from tools.dashboard.tests import _serving_vault_kit as vault_kit
from tools.dashboard.tests.test_vault_seal_central import (  # noqa: F401 - fixtures
    _actor,
    _deposit_client,
    _org_principal,
    central_runtime,
    personal_store,
)
from tools.graph import client as graph_client
from tools.graph import ops, vault_cmd
from tools.vault.deposit_hint import deposit_command
from tools.vault.personal_object import derive_delegate_audited_recipient

HOST = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1")


@pytest.fixture(params=["session", "host terminal"])
def terminal(request, central_runtime, monkeypatch):  # noqa: F811
    """Where the command is typed: ``run(command)`` is the real ``graph vault``
    command, its client and the dashboard's own route."""
    principal = _org_principal() if request.param == "session" else HOST
    monkeypatch.setattr(api_auth, "principal_from_request", lambda _request: principal)
    monkeypatch.setattr(api_auth, "organization_scope_from_request",
                        lambda request: request.headers.get("x-graph-org") or principal.org)
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"type": "host"} if name == HOST.subject else None)
    monkeypatch.setattr(vault_routes, "operator_named_org_refusal", lambda _slug: None)
    dashboard = TestClient(Starlette(routes=approvals_routes.ROUTES), base_url="https://localhost:8080")

    def through(_self, method, path, *, body=None, headers=None, **_kwargs):
        answer = dashboard.request(method, path, json=body, headers=headers)
        assert answer.status_code < 300, answer.text
        return answer.json()

    monkeypatch.setattr(graph_client.HttpClient, "_request", through)
    monkeypatch.setattr(vault_cmd, "get_client", lambda: graph_client.HttpClient("https://localhost:8080"))

    def run(command: str) -> None:
        words = shlex.split(command)
        assert words[0] == "graph"
        parser = argparse.ArgumentParser()
        vault_cmd.attach_vault_subparser(parser.add_subparsers())
        args = parser.parse_args(words[1:])
        args.func(args)

    yield run
    vault_kit.cold()


def _answer_in_central(approvals, monkeypatch, value: str) -> None:
    (status,) = [s for s in approvals.list_statuses() if s.state == "open"]
    approval_id = status.request.approval_id
    deposited = _deposit_client(monkeypatch).post(f"/api/vault/deposit/{approval_id}", json={"value": value})
    assert deposited.status_code == 201, deposited.text
    approvals.decide(approval_id, _actor(), outcome="granted", decision={"setting_id": deposited.json()["setting_id"]})


def _install(monkeypatch, contract: str, config: dict) -> None:
    read_set = ops.read_set
    row = SimpleNamespace(payload={"contract": contract, "broker_config": config})
    monkeypatch.setattr(ops, "read_set", lambda set_id, **kw: SimpleNamespace(members=[row])
                        if set_id == "autonomy.org.capability.install" else read_set(set_id, **kw))


@pytest.mark.parametrize("broker", ["mailbox", "jira"])
def test_the_hints_own_command_leads_to_a_broker_that_works(terminal, central_runtime, monkeypatch, broker):  # noqa: F811
    approvals, _bridge, _world = central_runtime
    for name in ("MAILBOX_IMAP_HOST", "MAILBOX_USERNAME", "MAILBOX_PASSWORD_FILE", "JIRA_BASE_URL", "JIRA_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(sys.modules, "agents.machine_reach", SimpleNamespace(mailbox_may=lambda _org, _servers: True))
    if broker == "mailbox":
        _install(monkeypatch, "mailbox", {"imap_host": "imap.example.com", "username": "bot@example.com"})
        resolve, error, secret = mailbox.MailboxConfig.resolve, mailbox.MailboxError, "password"
    else:
        _install(monkeypatch, "issue_tracker", {"base_url": "https://acme.atlassian.net", "email": "bot@example.com"})
        resolve, error, secret = jira.JiraConfig.resolve, jira.JiraError, "token"

    with pytest.raises(error) as missing:
        resolve("autonomy")
    said = str(missing.value)
    assert said.endswith(")")
    terminal(said[said.index("graph vault "):-1])
    _answer_in_central(approvals, monkeypatch, "typed in Central")
    with pytest.raises(error, match="vault is locked"):     # it is there; the person signs in once
        resolve("autonomy")
    vault_kit.warm(derive_delegate_audited_recipient(bytes(range(32)))[0])     # publish_recipient's
    assert getattr(resolve("autonomy"), secret) == "typed in Central"


def test_an_account_that_isnt_a_plain_name_stays_out_of_the_command():
    plain = deposit_command("mailbox_password", "acme", "The mailbox password", "bot+1@example.com")
    assert shlex.split(plain)[-1] == "The mailbox password of bot+1@example.com"
    for account in ("", "a b", "x'; true '", "$(true)", "a\nb", "a" * 101):
        assert shlex.split(deposit_command("mailbox_password", "acme", "The mailbox password", account)) == [
            "graph", "vault", "request", "mailbox_password", "--org", "acme", "--tier", "audited",
            "--description", "The mailbox password"]
