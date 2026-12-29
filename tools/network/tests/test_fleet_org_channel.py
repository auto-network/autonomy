"""Org-scope admission (auto-coea3): the org hello admits a member's
machine by persona certificate, and decides membership from THIS node's own
fold of its organization ledger (``ledger_members``): no membership
checkpoint or proof rider is involved. Admission is mutual; every refusal is
typed. Membership is checked once per connection, at the hello: a removal
folded into the ledger refuses the removed member's next hello, and an open
connection is not checked again (operator decision 2, 2026-11-23). A node
holding no ledger refuses everyone at the hello.
"""

from __future__ import annotations

import json
import time

import pytest

from tools.network import clock

from tools.dashboard.tests.membership_sim._harness import Org, RoleSpec
from tools.network.fleet_org_channel import (
    CLOSE_MEMBERSHIP_STALE, MembershipStaleError,
    OrgFleetAuthenticator,
)
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.relaykit.channel import HandshakeError

ORG = "genesis-" + "ab" * 28


def _cert(persona: KeyPair, machine: KeyPair, org: str = ORG):
    now = int(time.time())
    return issue_cert(
        persona, machine.public_hex, scope=("fleet:sync",), org=org,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 300, not_after=now + 86_400,
    )


class Node:
    """One member machine: its persona, machine key, and its own fold of
    the organization ledger -- ``ledger``, the member persona keys, or None
    when the node holds no ledger. The test mutates it to model events
    folding in."""

    def __init__(self, persona: KeyPair, members, *, org: str = ORG, now=None):
        self.persona = persona
        self.machine = KeyPair.generate()
        self.ledger: set[str] | None = None if members is None else set(members)
        self.auth = OrgFleetAuthenticator(
            self.machine, org=org, persona_cert=_cert(persona, self.machine, org),
            ledger_members=lambda: self.ledger,
            now=now or time.time,
        )


def _handshake(client: Node, server: Node, session: str = "s1"):
    priv, hello = client.auth.build_client_hello(session, peer=server.machine.public_hex)
    peer, _spriv, server_hello, t_server = server.auth.accept_client(hello, session=session)
    assert peer == client.machine.public_hex
    client_eph = json.loads(hello)["eph_pub"]
    _seph, t_client = client.auth.verify_server(
        server_hello, session=session, client_eph=client_eph,
        expected_machine_pub=server.machine.public_hex,
    )
    assert t_server == t_client
    return t_client


@pytest.fixture
def org():
    o = Org.found(org=ORG, roles={"member": RoleSpec(scope_set=("fleet:sync",), requires="self")})
    o.admit("bob", "member")
    return o


def test_two_members_admit_each_other_mutually(org):
    members = list(org.member_pubs())
    alice = Node(org.founder, members)
    bob = Node(org.personas["bob"], members)
    _handshake(alice, bob)
    assert bob.auth.admitted(alice.machine.public_hex).persona_pub == org.founder.public_hex
    assert alice.auth.admitted(bob.machine.public_hex).persona_pub == org.personas["bob"].public_hex
    bob.auth.authorize(alice.machine.public_hex)
    alice.auth.authorize(bob.machine.public_hex)


def test_a_member_in_the_ledger_is_admitted_with_no_checkpoint_state(org):
    """The authenticator is given only its ledger's members: no adopted or
    retained checkpoint, no proof callable. The hello carries no
    membership_proof, and a peer whose persona the ledger lists is admitted
    and served."""
    members = list(org.member_pubs())
    alice = Node(org.founder, members)
    bob = Node(org.personas["bob"], members)
    _priv, hello = alice.auth.build_client_hello("s0", peer=bob.machine.public_hex)
    assert "membership_proof" not in json.loads(hello)
    _peer, _spriv, server_hello, _t = bob.auth.accept_client(hello, session="s0")
    assert "membership_proof" not in json.loads(server_hello)
    alice.auth.verify_server(
        server_hello, session="s0", client_eph=json.loads(hello)["eph_pub"],
        expected_machine_pub=bob.machine.public_hex,
    )
    assert bob.auth.admitted(alice.machine.public_hex).persona_pub == org.founder.public_hex
    bob.auth.authorize(alice.machine.public_hex)
    assert bob.auth.is_member(org.founder.public_hex) is True


def test_a_persona_not_in_the_ledger_is_refused_at_the_hello(org):
    """Refused with MembershipStaleError (close 4417) on either side of the
    hello, and nobody is admitted."""
    members = list(org.member_pubs())
    bob = Node(org.personas["bob"], members)
    outsider = Node(KeyPair.generate(), members)  # holds a ledger; bob's does not list it
    with pytest.raises(MembershipStaleError, match="not a member") as caught:
        _handshake(outsider, bob)
    assert caught.value.close_code == CLOSE_MEMBERSHIP_STALE == 4417
    assert bob.auth.admitted(outsider.machine.public_hex) is None
    assert bob.auth.is_member(outsider.persona.public_hex) is False

    # The client refuses a server whose persona ITS ledger does not list.
    alice = Node(org.founder, [org.founder.public_hex])
    with pytest.raises(MembershipStaleError, match="not a member"):
        _handshake(alice, bob)
    assert alice.auth.admitted(bob.machine.public_hex) is None


def test_removing_a_persona_from_the_ledger_refuses_its_next_hello_not_its_open_connection(org):
    """A removal folded into the ledger refuses the removed member's next
    hello with MembershipStaleError; on a connection admitted before the
    removal, authorize still passes (membership is the hello's)."""
    members = list(org.member_pubs())
    carol = KeyPair.generate()
    members.append(carol.public_hex)
    alice = Node(org.founder, members)
    carol_node = Node(carol, members)
    bob = Node(org.personas["bob"], members)
    _handshake(alice, bob)
    _handshake(carol_node, bob)
    bob.auth.authorize(alice.machine.public_hex)

    bob.ledger.discard(org.founder.public_hex)
    bob.auth.authorize(alice.machine.public_hex)
    bob.auth.authorize(carol_node.machine.public_hex)
    fresh_alice = Node(org.founder, members)
    with pytest.raises(MembershipStaleError, match="not a member"):
        _handshake(fresh_alice, bob)
    assert bob.auth.admitted(fresh_alice.machine.public_hex) is None


def test_a_node_with_no_ledger_refuses_at_the_hello_with_a_handshake_error(org):
    """Nothing to decide membership from: a typed HandshakeError naming "no
    ledger", not the not-a-member refusal; a member list that cannot be
    read at all is refused the same way and nothing else is raised."""
    members = list(org.member_pubs())
    alice = Node(org.founder, members)
    bob = Node(org.personas["bob"], None)
    with pytest.raises(HandshakeError, match="no ledger") as caught:
        _handshake(alice, bob)
    assert not isinstance(caught.value, MembershipStaleError)
    assert bob.auth.admitted(alice.machine.public_hex) is None
    assert bob.auth.is_member(org.founder.public_hex) is None
    assert bob.auth.hello_state()["ledger_members"] is None

    def unreadable():
        raise RuntimeError("the ledger cannot be loaded")

    bob.auth._ledger_members = unreadable
    with pytest.raises(HandshakeError, match="no ledger") as caught:
        _handshake(alice, bob)
    assert not isinstance(caught.value, MembershipStaleError)
    assert bob.auth.is_member(org.founder.public_hex) is None
    assert bob.auth.admitted_addresses() == {}

    # Admitted while it held a ledger; the ledger going away does not touch
    # the open connection, only the next hello.
    bob.auth._ledger_members = lambda: bob.ledger
    bob.ledger = set(members)
    _handshake(alice, bob)
    bob.ledger = None
    bob.auth.authorize(alice.machine.public_hex)
    with pytest.raises(HandshakeError, match="no ledger"):
        _handshake(Node(org.founder, members), bob)


def test_refusals_are_typed_and_name_the_check(org):
    members = list(org.member_pubs())
    bob = Node(org.personas["bob"], members)

    # An outsider whose persona bob's ledger does not list.
    outsider = Node(KeyPair.generate(), members)
    with pytest.raises(MembershipStaleError, match="not a member"):
        _handshake(outsider, bob)

    # A member's cert for ANOTHER organization presented on this one.
    alice_other = Node(org.founder, members, org="genesis-" + "cd" * 28)
    with pytest.raises(HandshakeError, match="another organization"):
        _, hello = alice_other.auth.build_client_hello("s")
        bob.auth.accept_client(hello, session="s")

    # A cert that delegates to a machine other than the one signing.
    alice = Node(org.founder, members)
    stolen = KeyPair.generate()
    alice.auth.persona_cert = _cert(org.founder, stolen)
    with pytest.raises(HandshakeError, match="names another machine"):
        _handshake(alice, bob)

    # A replayed capture: a valid hello whose ts is outside the window.
    stale = Node(org.founder, members, now=lambda: time.time() - clock.MAX_CLOCK_SKEW - 60)
    with pytest.raises(HandshakeError, match="freshness"):
        _handshake(stale, bob)

    # A hello missing a field, and one carrying a field it must not.
    alice = Node(org.founder, members)
    _, hello = alice.auth.build_client_hello("s")
    body = json.loads(hello); body.pop("persona_cert")
    with pytest.raises(HandshakeError, match="must carry exactly"):
        bob.auth.accept_client(json.dumps(body), session="s")
    _, hello = alice.auth.build_client_hello("s")
    body = json.loads(hello); body["membership_proof"] = {"v": 1}
    with pytest.raises(HandshakeError, match="must carry exactly"):
        bob.auth.accept_client(json.dumps(body), session="s")

    # A signed field altered after signing: refused at the machine proof.
    _, hello = alice.auth.build_client_hello("s")
    body = json.loads(hello); body["addresses"] = ["ws://10.9.9.9:1"]
    with pytest.raises(HandshakeError, match="machine proof failed"):
        bob.auth.accept_client(json.dumps(body), session="s")

    # Nobody was admitted by any of these.
    assert bob.auth.admitted(outsider.machine.public_hex) is None
    assert bob.auth.admitted(alice.machine.public_hex) is None


def test_a_replayed_client_hello_is_refused_and_removal_is_typed_at_the_hello() -> None:
    pa, pb = KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    a, b = Node(pa, members), Node(pb, members)
    _priv, hello = b.auth.build_client_hello("s1")
    a.auth.accept_client(hello, session="s1")
    # The same capture again, on the same or a new session id: refused
    # before any other check -- its ephemeral key was seen already.
    for session in ("s1", "s2"):
        with pytest.raises(HandshakeError, match="replayed"):
            a.auth.accept_client(hello, session=session)
    # A fresh hello from the same machine is fine.
    _priv, fresh = b.auth.build_client_hello("s3")
    a.auth.accept_client(fresh, session="s3")
    # A member joining A's ledger changes nothing for b.
    a.ledger.add(KeyPair.generate().public_hex)
    a.auth.authorize(b.machine.public_hex)
    # b removed from A's ledger: its open admission stands; a new hello is
    # refused, typed.
    a.ledger.discard(pb.public_hex)
    a.auth.authorize(b.machine.public_hex)
    with pytest.raises(MembershipStaleError):
        _priv, gone = b.auth.build_client_hello("s4")
        a.auth.accept_client(gone, session="s4")


def test_refusals_and_dial_failures_are_reported_per_peer(org):
    """hello_state: a typed refusal is reported per peer and marks it stuck;
    a failed dial is reported as a dial error, not a refusal; a completed
    hello with that peer clears stuck."""
    members = list(org.member_pubs())
    client = Node(org.founder, members)
    peer = Node(org.personas["bob"], [org.personas["bob"].public_hex])  # does not list the client
    assert client.auth.hello_state()["stuck"] is False
    assert client.auth.hello_state()["ledger_members"] == len(set(members))
    with pytest.raises(HandshakeError) as refusal:
        _handshake(client, peer)
    client.auth.note_refusal(peer.machine.public_hex, ConnectionError("dial failed"))
    assert client.auth.hello_state()["peers"] == {}
    assert client.auth.hello_state()["last_dial_error"]["peer"] == peer.machine.public_hex
    client.auth.note_refusal(peer.machine.public_hex, refusal.value)
    state = client.auth.hello_state()
    assert state["stuck"] is True
    assert "not a member" in state["peers"][peer.machine.public_hex]["last_refused"]["error"]
    peer.ledger.add(org.founder.public_hex)        # the client's admission folds in there
    time.sleep(1.01)                               # completion strictly after the refusal
    _handshake(client, peer)
    state = client.auth.hello_state()
    assert state["stuck"] is False
    assert state["peers"][peer.machine.public_hex]["last_completed"]["peer"] == peer.machine.public_hex


def test_a_rekeyed_old_key_is_refused_and_the_new_key_admitted(org):
    """After a rekey folds into the ledger, the old persona key is no longer
    a member: refused at the hello; the new key is admitted."""
    members = list(org.member_pubs())
    alice_new = KeyPair.generate()
    rekeyed = sorted([m for m in members if m != org.founder.public_hex] + [alice_new.public_hex])
    bob = Node(org.personas["bob"], rekeyed)
    old_alice = Node(org.founder, rekeyed)
    with pytest.raises(MembershipStaleError, match="not a member"):
        _handshake(old_alice, bob)
    new_alice = Node(alice_new, rekeyed)
    _handshake(new_alice, bob)
    bob.auth.authorize(new_alice.machine.public_hex)


def test_an_answer_from_another_machine_is_refused_by_code_and_reported(org):
    """A candidate address of peer A answered by machine B is a
    FleetHandshakeRefused with the code peer-server-unexpected-machine; it
    is reported as a refusal, and the next hello to A completes."""
    from tools.network.fleet_org_channel import REFUSAL_UNEXPECTED_MACHINE
    from tools.network.fleet_sync_channel import FleetHandshakeRefused

    members = list(org.member_pubs())
    client = Node(org.founder, members)
    intended = Node(org.personas["bob"], members)
    other = Node(org.personas["bob"], members)          # a different machine
    session = "s-wrong"
    priv, hello = client.auth.build_client_hello(session, peer=intended.machine.public_hex)
    _peer, _spriv, server_hello, _t = other.auth.accept_client(hello, session=session)
    with pytest.raises(FleetHandshakeRefused, match="unexpected machine") as wrong:
        client.auth.verify_server(
            server_hello, session=session, client_eph=json.loads(hello)["eph_pub"],
            expected_machine_pub=intended.machine.public_hex,
        )
    assert wrong.value.refusal == REFUSAL_UNEXPECTED_MACHINE
    client.auth.note_refusal(intended.machine.public_hex, wrong.value)
    entry = client.auth.hello_state()["peers"][intended.machine.public_hex]
    assert "unexpected machine" in entry["last_refused"]["error"]
    _handshake(client, intended)


def test_ones_own_computers_are_refused_whichever_side_asks(org):
    """They reach each other by the personal route, which asks the roster."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    first, second, friend = Node(ann, members), Node(ann, members), Node(bob, members)
    _priv, hello = second.auth.build_client_hello("s1", peer=first.machine.public_hex)
    with pytest.raises(HandshakeError, match="ORG_CLIENT_HELLO is of this computer's own person"):
        first.auth.accept_client(hello, session="s1")
    assert first.auth.admitted(second.machine.public_hex) is None
    with pytest.raises(HandshakeError, match="not admitted"):
        first.auth.authorize(second.machine.public_hex)
    # The other side as well: an answer from a computer of one's own person.
    first.auth.persona_pub = "0" * 64           # one that lacks this rule
    _priv, hello = second.auth.build_client_hello("s1", peer=first.machine.public_hex)
    _peer, _key, answer, _t = first.auth.accept_client(hello, session="s1")
    with pytest.raises(HandshakeError, match="ORG_SERVER_HELLO is of this computer's own person"):
        second.auth.verify_server(answer, session="s1", client_eph=json.loads(hello)["eph_pub"],
                                  expected_machine_pub=first.machine.public_hex)
    _handshake(friend, second)
