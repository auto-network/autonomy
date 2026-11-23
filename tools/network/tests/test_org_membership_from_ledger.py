"""The organization hello decides membership from each node's own ledger
(FINAL-DESIGN-and-TASKS §4, tests T3, T4, T7).

Each node is an organization database holding ledger event rows, with the
hello's authenticator ``org_member_channel.authenticator`` over it.

- T3: two members with no checkpoint state on either side admit each other.
- T4: a persona not in the receiver's ledger is refused at the hello,
  including one whose removal is in the ledger but in no adopted checkpoint.
- T7: an admission written by another process is admitted at this process's
  next hello with neither process restarted; a rebuild of the member list
  that overlaps a ledger write does not leave the old list in use.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tools.dashboard.tests.membership_sim._harness import Org, RoleSpec
from tools.network import org_member_channel
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.ledger import LedgerStore
from tools.network.ledger import membership_commitment as mc
from tools.network.ledger import settings_bridge
from tools.network.relaykit.channel import HandshakeError

ORG = "genesis-" + "ab" * 28
_REPO = Path(__file__).resolve().parents[3]


def _cert(persona: KeyPair, machine: KeyPair):
    now = int(time.time())
    return issue_cert(
        persona, machine.public_hex, scope=("fleet:sync",), org=ORG,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 300, not_after=now + 86_400,
    )


def _write(path: Path, events) -> None:
    for event in sorted(events, key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count)):
        settings_bridge.write_event(path, event.event_id, event.to_json().decode("utf-8"))


class Node:
    """One member machine over its own organization database. *history* is
    the adopted checkpoint records it carries (none: no checkpoint state)."""

    def __init__(self, tmp: Path, name: str, persona: KeyPair, events, history=None):
        self.key = name
        self.persona = persona
        self.machine = KeyPair.generate()
        self.path = tmp / name / "alpha.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_path = str(self.path)
        _write(self.path, events)
        self._history = dict(history or {})
        self.auth = org_member_channel.authenticator(
            self.machine, _cert(persona, self.machine), self)

    def history(self) -> dict:
        return dict(self._history)

    def open_ledger(self):
        return LedgerStore(self.ledger_path)


def _handshake(client: Node, server: Node, session: str = "s1") -> None:
    _priv, hello = client.auth.build_client_hello(session, peer=server.machine.public_hex)
    _peer, _spriv, server_hello, _t = server.auth.accept_client(hello, session=session)
    client.auth.verify_server(
        server_hello, session=session, client_eph=json.loads(hello)["eph_pub"],
        expected_machine_pub=server.machine.public_hex)


def _org():
    org = Org.found(org=ORG, roles={"member": RoleSpec(scope_set=("fleet:sync",), requires="self")})
    org.admit("bob", "member")
    return org


def _record(org: Org, seq: int = 1) -> dict:
    return {"seq": seq, "members_root": mc.compute_root(org.member_pubs()),
            "ledger_head": org.sim.ledger.heads()[0]}


def _new_events(org: Org, before: set):
    return [org.sim.ledger.get(i) for i in org.sim.ledger.all_ids() - before]


def test_t3_two_members_with_no_checkpoint_state_admit_each_other(tmp_path):
    org = _org()
    events = list(org.sim.ledger.events())
    alice = Node(tmp_path, "alice", org.founder, events)
    bob = Node(tmp_path, "bob", org.personas["bob"], events)
    assert alice.history() == {} and bob.history() == {}
    _handshake(alice, bob)
    assert bob.auth.admitted(alice.machine.public_hex).persona_pub == org.founder.public_hex
    assert alice.auth.admitted(bob.machine.public_hex).persona_pub == org.personas["bob"].public_hex


def test_t4_a_persona_not_in_the_receivers_ledger_is_refused_at_the_hello(tmp_path):
    org = _org()
    carol = org.admit("carol", "member")
    checkpointed = _record(org)                # an adopted checkpoint listing carol
    events_with_carol = list(org.sim.ledger.events())
    org.remove_member(carol)                   # her removal: in the ledger, in no checkpoint
    assert carol.public_hex not in org.member_pubs()
    history = {1: checkpointed}
    bob = Node(tmp_path, "bob", org.personas["bob"], org.sim.ledger.events(), history)
    # Carol's own node has not folded her removal and holds the checkpoint.
    carol_node = Node(tmp_path, "carol", carol, events_with_carol, history)
    with pytest.raises(HandshakeError):
        _handshake(carol_node, bob)
    assert bob.auth.admitted(carol_node.machine.public_hex) is None

    # A persona the ledger never admitted, with a valid certificate.
    stranger = Node(tmp_path, "stranger", KeyPair.generate(), events_with_carol, history)
    with pytest.raises(HandshakeError):
        _handshake(stranger, bob)
    assert bob.auth.admitted(stranger.machine.public_hex) is None


_WRITER = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from tools.network.ledger import settings_bridge
path, rows = sys.argv[2], json.load(open(sys.argv[3]))
for event_id, wire in rows:
    settings_bridge.write_event(path, event_id, wire)
"""


def test_t7_an_admission_written_by_another_process_is_admitted_at_the_next_hello(tmp_path):
    org = _org()
    alice = Node(tmp_path, "alice", org.founder, org.sim.ledger.events())
    before = set(org.sim.ledger.all_ids())
    carol = org.admit("carol", "member")
    new = sorted(_new_events(org, before), key=lambda e: (e.hlc.ts, e.hlc.count))
    carol_node = Node(tmp_path, "carol", carol, org.sim.ledger.events())

    with pytest.raises(HandshakeError, match="not a member"):
        _handshake(carol_node, alice, "s1")      # alice's list is built, without carol

    rows = tmp_path / "rows.json"
    rows.write_text(json.dumps([[e.event_id, e.to_json().decode("utf-8")] for e in new]))
    subprocess.run([sys.executable, "-c", _WRITER, str(_REPO), str(alice.path), str(rows)],
                   check=True, cwd=str(tmp_path), timeout=120)

    _handshake(carol_node, alice, "s2")          # same process, same authenticator
    assert alice.auth.admitted(carol_node.machine.public_hex).persona_pub == carol.public_hex


def test_t7_a_rebuild_overlapping_a_ledger_write_does_not_leave_the_old_list_in_use(tmp_path, monkeypatch):
    from tools.network.ledger import store as store_mod

    org = _org()
    alice = Node(tmp_path, "alice", org.founder, org.sim.ledger.events())
    before = set(org.sim.ledger.all_ids())
    carol = org.admit("carol", "member")
    new = _new_events(org, before)
    carol_node = Node(tmp_path, "carol", carol, org.sim.ledger.events())

    read, may_finish = threading.Event(), threading.Event()
    real = store_mod.ledger_from_wires

    def slow_load(wires, **kwargs):
        ledger = real(wires, **kwargs)
        if not read.is_set():                    # only the first rebuild pauses
            read.set()
            may_finish.wait(30)
        return ledger

    monkeypatch.setattr(store_mod, "ledger_from_wires", slow_load)
    rebuild = threading.Thread(target=alice.auth.is_member, args=(carol.public_hex,))
    rebuild.start()                              # reads the events (no carol), then pauses
    assert read.wait(30)
    _write(alice.path, new)                      # the write lands during the rebuild
    may_finish.set()                             # the rebuild stores its (older) result
    rebuild.join(30)

    assert alice.auth.is_member(carol.public_hex) is True
    _handshake(carol_node, alice)
    assert alice.auth.admitted(carol_node.machine.public_hex).persona_pub == carol.public_hex


def test_concurrent_callers_after_a_ledger_write_rebuild_the_member_list_once(tmp_path, monkeypatch):
    from tools.network.ledger import store as store_mod

    org = _org()
    alice = Node(tmp_path, "alice", org.founder, org.sim.ledger.events())
    assert org.personas["bob"].public_hex in alice.auth.members()     # cached
    before = set(org.sim.ledger.all_ids())
    carol = org.admit("carol", "member")
    _write(alice.path, _new_events(org, before))                      # depth changes

    rebuilds = []
    real = store_mod.ledger_from_wires

    def counting(wires, **kwargs):
        rebuilds.append(1)
        time.sleep(0.2)                          # a rebuild long enough to overlap
        return real(wires, **kwargs)

    monkeypatch.setattr(store_mod, "ledger_from_wires", counting)
    start = threading.Barrier(8)
    results, errors = [], []

    def caller():
        try:
            start.wait(10)
            results.append(org_member_channel.member_list(alice.path))
        except Exception as exc:                 # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=caller) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert len(rebuilds) == 1
    assert len(results) == 8 and all(carol.public_hex in r for r in results)
