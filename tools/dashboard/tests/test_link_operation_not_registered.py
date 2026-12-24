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
    monkeypatch.setattr(links, "_load_binding", lambda _org: (None, "could not read the org's network binding: disk"))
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
