"""A link asked for where nothing is registered with auto.network is refused
with a reason of its own, so the page can offer to register (auto-wfv8o)."""
import json

import pytest

from tools.dashboard import link_approvals as links
from tools.dashboard import link_operation_routes as routes
from tools.dashboard import link_operations as ops


@pytest.mark.parametrize("org, registerable, says", [
    ("personal", False, "This dashboard is not registered with auto.network yet."),
    ("garden", False, links.NO_BINDING),
    ("garden", True, "In the profile, tap the organization, then \u201cPublish on auto.network\u201d"),
])
def test_nothing_registered_is_a_reason_of_its_own(monkeypatch, org, registerable, says):
    monkeypatch.setattr(links, "_load_binding", lambda _org: (None, links.NO_BINDING))
    monkeypatch.setattr(links, "_is_registerable_on_first_publish", lambda _org: registerable)
    with pytest.raises(ops.LinkOperationError) as refused:
        ops._binding_or_refuse(org)
    answer = routes._refusal(refused.value)
    body = json.loads(answer.body)
    assert answer.status_code == 422 and body["error"] == "not_registered" and says in body["detail"]


def test_the_button_it_names_is_there():
    """Whoever is sent there finds it: the words are the button's own."""
    from pathlib import Path

    sheet = (Path(ops.__file__).parent / "templates/partials/profile-sheet.html").read_text()
    assert "'Publish on auto.network'" in sheet


def test_a_binding_that_cannot_be_read_offers_no_registration(monkeypatch):
    """Registering again would not mend it."""
    monkeypatch.setattr(links, "_load_binding", lambda _org: (None, "could not read the org's network binding"))
    monkeypatch.setattr(links, "_is_registerable_on_first_publish", lambda _org: False)
    with pytest.raises(ops.LinkOperationError) as refused:
        ops._binding_or_refuse("personal")
    assert json.loads(routes._refusal(refused.value).body)["error"] == "invalid_request"


def test_no_row_is_what_the_reason_goes_by(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(links.settings_ops, "read_owned_set", lambda *a, **k: SimpleNamespace(members=[]))
    assert links._load_binding("personal") == (None, links.NO_BINDING)


@pytest.mark.parametrize("choice, refused", [("declined", True), ("opted_in", False), (None, False)])
def test_a_second_computer_is_not_invited_after_a_no(monkeypatch, choice, refused):
    """Registered once, declined since (auto-zind4)."""
    from tools.dashboard import registration_choice

    monkeypatch.setattr(registration_choice, "recorded", lambda: {"choice": choice} if choice else None)
    monkeypatch.setattr(links, "_load_binding", lambda _org: (
        {"org_uuid": "u", "root_pub": "r", "registry_url": "https://registry.test"}, None))
    monkeypatch.setattr(links, "_link_recipient", lambda _request: (None, "past the choice"))
    with pytest.raises(ops.LinkOperationError) as stopped:
        ops.plan("publish", {"org": "personal", "target_type": "fleet:join",
                             "target_uuid": "6b0f6c1e-3a50-4f0e-9d2f-0d2c4c1f8a11"})
    assert (stopped.value.code == ops.NOT_REGISTERED) is refused
    assert stopped.value.detail == (ops.SECOND_COMPUTER_NEEDS_IT if refused else "past the choice")


@pytest.fixture
def ask(monkeypatch, capsys):
    """`graph link` against the dashboard's own route, service and planner:
    what it prints when the request is refused."""
    import io
    import urllib.error
    from types import SimpleNamespace

    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, approvals_routes, attention_routes
    from tools.dashboard import link_approval_central as central
    from tools.dashboard.approval_http_bridge import ApprovalHttpBridge, ApprovalHttpRegistry
    from tools.dashboard.approval_kind_registry import build_production_registry
    from tools.dashboard.approval_service import ApprovalService, InMemoryApprovalStore
    from tools.graph import link_cmd

    here = "h" * 43
    registry = build_production_registry(runtimes={kind: central.build_approval_runtime(
        kind, destination_resolver=lambda: here, machine_label=lambda: "Home") for kind in central.KINDS})
    approvals = ApprovalService(
        registry=registry, store=InMemoryApprovalStore(), personal_root_resolver=lambda: "ab" * 32,
        session_label_resolver=lambda subject: subject)
    desk = central.LinkApprovalDesk(approvals=approvals, destination_resolver=lambda: here)
    bridge = ApprovalHttpBridge(approvals=approvals, registry=ApprovalHttpRegistry(
        approvals=registry, adapters={kind: central.build_http_adapter(kind, desk) for kind in central.KINDS}))
    monkeypatch.setattr(attention_routes, "_runtime", SimpleNamespace(approval_http=bridge))
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-x", org="garden"))
    client = TestClient(Starlette(routes=approvals_routes.ROUTES))

    def over_http(method, path, body=None, **_kw):
        answer = client.request(method, path, json=body)
        if answer.status_code >= 400:
            raise urllib.error.HTTPError(path, answer.status_code, "refused", {}, io.BytesIO(answer.content))
        return answer.json()

    monkeypatch.setattr(link_cmd, "_api_request", over_http)

    def asked(kind="link_publish", **request):
        with pytest.raises(SystemExit):
            link_cmd._post_approval(kind, {"org": "garden", **request})
        return capsys.readouterr().err
    return asked


NOTE = {"target_type": "note", "target_uuid": "6b0f6c1e-3a50-4f0e-9d2f-0d2c4c1f8a11", "meta": {}}


def test_an_assistant_reads_what_to_do_first(ask, monkeypatch):
    monkeypatch.setattr(links, "_resolve_target", lambda *a, **k: {"title": "A note", "error": None})
    monkeypatch.setattr(links, "_load_binding", lambda _org: (None, links.NO_BINDING))
    monkeypatch.setattr(links, "_is_registerable_on_first_publish", lambda _org: True)
    assert ("garden is not registered with auto.network yet. In the profile, tap the organization, then "
            "\u201cPublish on auto.network\u201d; after that the link can be made.") in ask(**NOTE)


def test_it_reads_the_other_reasons_of_ours_as_well(ask, monkeypatch):
    assert "a revoke names an org and a link token" in ask("link_revoke", token="no")
    assert "org:follow meta may carry only label" in ask(target_type="org:follow", meta={"color": 1})
    assert "publishes only in its own organization" in ask(org="acorn", **NOTE)


@pytest.mark.parametrize("where", ["prepare_create", "_binding", "_target", "planner"])
def test_the_text_of_any_other_error_stays_here(ask, monkeypatch, where):
    """It may name a path, or more."""
    def away(*_a, **_k):
        raise ValueError("/srv/private/place")

    if where != "_target":
        monkeypatch.setattr(links, "_resolve_target", lambda *a, **k: {"title": "A note", "error": None})
    if where == "prepare_create":
        monkeypatch.setattr(links, "prepare_create", away)
    elif where == "_binding":
        monkeypatch.setattr(links.settings_ops, "read_owned_set", away)
    elif where == "_target":
        monkeypatch.setattr("tools.graph.ops.read_source_full", away)
    else:
        monkeypatch.setattr(links, "_load_binding", away)
    printed = ask(**NOTE)
    assert "rejected the approval request" in printed and "/srv/private" not in printed
