"""An install code given to a computer that already has a person (auto-x7zvh)."""
from __future__ import annotations

import pytest

from tools.graph import settings_ops
from tools.network import fleet_invite, fleet_tunnel_server, machine_boot, unused_code
from tools.network.tests.test_machine_boot import _invite, machine  # noqa: F401 - fixture


@pytest.fixture
def person(machine, monkeypatch):  # noqa: F811
    """Whose computer it is: person(root_pub, name)."""
    def set_(root_pub, name="Ada Park"):
        monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: root_pub)
        monkeypatch.setattr(unused_code, "_name", lambda: name)
    return set_


def test_nothing_is_said_where_the_code_is_used_or_there_is_none(person):
    root, invite = _invite()
    code = fleet_invite.encode(invite)
    person(None)
    assert unused_code.note(code) is None                               # nobody here yet
    person(root.public_hex)
    assert unused_code.note(None) is None and unused_code.note("") is None


def test_one_of_the_same_persons_computers_says_what_to_do_if_it_was_removed(person):
    """Run again or removed elsewhere: it can't tell, so the words fit both,
    and no code to compare is promised."""
    root, invite = _invite()
    person(root.public_hex)
    for code in (fleet_invite.encode(invite), "AUTONOMY_FLEET_INVITE=" + fleet_invite.encode(invite)):
        said = unused_code.note(code)
        assert said.startswith("This computer is already set up as one of your computers. The install code was not used.\nOnly if ")
        assert all(len(line) <= 100 for line in said.splitlines()) and said.endswith("Removing it deletes everything in it.")
    machine_boot.mark_joining(invite)
    assert unused_code.note(fleet_invite.encode(invite)) is None        # its keys are here, and it is still joining


def test_nothing_is_said_while_it_joins(person):
    _root, invite = _invite()
    person("ab" * 32)
    machine_boot.mark_joining(invite)
    assert unused_code.note(fleet_invite.encode(invite)) is None


@pytest.mark.parametrize("readable", [True, False])
def test_a_computer_of_somebody_else_says_so(person, readable):
    code = fleet_invite.encode(_invite()[1]) if readable else "broken"
    person("ab" * 32)
    said = unused_code.note(code)
    assert said.startswith("This computer already belongs to Ada Park. The install code was not used.\n")
    assert all(len(line) <= 100 for line in said.splitlines())
    assert said.endswith("That deletes everything in it.")          # last, where it is read
    person("ab" * 32, "")
    assert unused_code.note(code).startswith("This computer already belongs to somebody. The install code")


def test_the_name_is_that_of_the_identity_and_fit_for_a_terminal(machine, monkeypatch):  # noqa: F811
    from types import SimpleNamespace as Row

    rows = [Row(key="a", payload={"display_name": "Other"}), Row(key="default", payload={"display_name": "Ada\x1b[31m Park\n"})]
    monkeypatch.setattr(settings_ops, "read_owned_set", lambda *a, **kw: Row(members=rows))
    assert unused_code._name() == "Ada[31m Park"
    monkeypatch.setattr(settings_ops, "read_owned_set", lambda *a, **kw: Row(members=[]))
    assert unused_code._name() == ""


def test_the_command_says_it_and_its_answer_tells_the_installers(person, monkeypatch, capsys):
    person("ab" * 32)
    monkeypatch.delenv("AUTONOMY_FLEET_INVITE", raising=False)
    assert unused_code.main() == 1 and capsys.readouterr().out == ""
    monkeypatch.setenv("AUTONOMY_FLEET_INVITE", fleet_invite.encode(_invite()[1]))
    assert unused_code.main() == 0 and "was not used" in capsys.readouterr().out
