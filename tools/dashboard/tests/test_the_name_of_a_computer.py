"""What a request calls the computer it comes from."""

import socket

import pytest

from tools.dashboard import vault_open_central as voc


@pytest.fixture(autouse=True)
def container(monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "41d36c6fc256")


def test_a_computer_nobody_has_named_says_so_and_no_id(monkeypatch):
    monkeypatch.setattr(voc, "_given_name", lambda: "")
    assert voc.this_machine_label() == voc.as_shown(voc.this_machine_itself()) == "an unnamed computer"
    assert voc.this_machine_itself() == "41d36c6fc256"          # what an address and a comparison need


@pytest.mark.parametrize("name", ["Loft", "41d36c6fc256"])
def test_a_given_name_stands_as_it_is(monkeypatch, name):
    monkeypatch.setattr(voc, "_given_name", lambda: name)
    assert voc.this_machine_label() == voc.this_machine_itself() == voc.as_shown(name) == name


def test_a_name_that_cannot_be_read_is_none(monkeypatch):
    from tools.network import machine_boot

    def busy(**_kw):
        raise OSError("busy")
    monkeypatch.setattr(machine_boot, "machine_id", busy)
    assert voc.this_machine_label() == "an unnamed computer"


def test_the_signing_request_shows_no_id(monkeypatch):
    """Every request takes its name from the same place."""
    import inspect

    from tools.dashboard import (commit_sign_central, external_service_approvals, github_write_central, jira_central,
                                 link_approval_central, mcp_crosstalk_central, passkey_gate_central,
                                 serve_publish_central, visitor_approvals)
    for module in (commit_sign_central, external_service_approvals, github_write_central, jira_central, link_approval_central,
                   mcp_crosstalk_central, passkey_gate_central, serve_publish_central, visitor_approvals):
        assert module.this_machine_label is voc.this_machine_label, module.__name__
        assert "gethostname" not in inspect.getsource(module), module.__name__
