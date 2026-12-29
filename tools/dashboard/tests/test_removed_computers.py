"""A removed computer lets go of the network (tools/dashboard/removed_computers.py).

The personal store, the roster, the browser's signatures (node) and the network's
registry are real. The registry runs in process over ASGI; its hello check is
asked directly, as a connecting computer meets it."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from tools.dashboard import ended_in_organizations, link_serving_supervisor, network_routes
from tools.dashboard import removed_computers as rc
from tools.graph import settings_ops
from tools.graph.schemas import fleet_connection as schema
from tools.network import fleet_roster, machine_boot
from tools.network.fleet_runtime import personal_org_uuid
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.registry.app import create_app
from tools.network.registry.relay import HelloError, _verify_tunnel_hello
from tools.network.registry.store import RegistryStore
from tools.network.relaykit import hello as hello_mod

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")
DRIVER = Path(rc.__file__).parent / "static/js/ceremony/tests/ended-connections-vector.mjs"
KEPT, LOST, THIRD = "11" * 32, "22" * 32, "33" * 32
DAY = 24 * 3600


class Net:
    """One person, their stores as every computer of theirs holds them, and the network."""

    def __init__(self, tmp_path, monkeypatch):
        self.root, self.tmp, self.up = KeyPair.generate(), tmp_path, True
        self.org = personal_org_uuid(self.root.public_hex)
        self.machines = {m: KeyPair.generate() for m in (KEPT, LOST, THIRD)}
        self.registry = RegistryStore(str(tmp_path / "registry.db"))
        app = create_app(str(tmp_path / "registry.db"))

        class Transport(httpx.ASGITransport):
            async def handle_async_request(this, request):
                if not self.up:
                    raise httpx.ConnectError("no network")
                return await super().handle_async_request(request)

        monkeypatch.setattr(network_routes, "_registry_client", lambda url: httpx.AsyncClient(
            transport=Transport(app=app), base_url="http://registry"))
        monkeypatch.setattr(rc, "_registry_url", lambda: "http://registry")
        monkeypatch.setattr(rc, "_root_pub", lambda: self.root.public_hex)
        monkeypatch.setattr(rc, "_accepted", set())
        monkeypatch.setattr(rc, "_slots", None)
        monkeypatch.setattr(rc, "_gone", set())
        monkeypatch.setattr(rc, "_served_organizations", lambda: list(self.organizations))
        monkeypatch.setattr(ended_in_organizations, "untold", lambda machine_id: list(self.untold))
        self.untold = []
        self.organizations = []
        self.slots = []
        monkeypatch.setattr(link_serving_supervisor, "control",
                            lambda *a, **k: {"ok": True, "slots": self.slots})
        monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: self.here)
        self.here = KEPT
        self._register()
        for machine_id, key in self.machines.items():
            fleet_roster.store_entry(fleet_roster.enroll(
                self.root, machine_id=machine_id, machine_pub=key.public_hex, seq=0), org=None)

    def _register(self):
        from tools.network.registry.signing import sign_request

        async def go():
            async with network_routes._registry_client("") as client:
                r = await client.post("/v1/orgs", json=sign_request(
                    self.root, "POST", "/v1/orgs",
                    {"org_uuid": self.org, "root_pub": self.root.public_hex, "recovery_policy": "none"},
                    ts=int(time.time())))
                assert r.status_code == 201, r.text
        asyncio.run(go())

    def cert(self, key, *, days=30, by=None, scope="tunnel:serve"):
        now = int(time.time())
        return issue_cert(by or self.root, key.public_hex, scope=(scope,), org=self.org,
                          subject=Subject("persona", self.root.public_hex),
                          not_before=now - 60, not_after=now + int(days * DAY)).to_json().decode()

    def connects(self, machine_id, *, days=30, record=True):
        """A new certificate on that computer, recorded like at a sign-on."""
        key = KeyPair.generate()
        wire = self.cert(key, days=days)
        if record:
            self.here = machine_id
            rc.record(wire)
            self.here = KEPT
        return key, wire

    def gets_in(self, machine_id, key, wire):
        from tools.network.idkit import DelegationCert

        text = hello_mod.build_tunnel_hello_v2(
            key, DelegationCert.from_json(wire), machine_key=self.machines[machine_id],
            org=self.org, ts=int(time.time()), caps=(),
            machine_hello_domain=hello_mod.SERVING_MACHINE_HELLO_DOMAIN)
        try:
            _verify_tunnel_hello(text, self.org, self.registry, int(time.time()))
            return True
        except HelloError as exc:
            assert "revoked" in str(exc).lower(), exc
            return False

    def sign(self, machine_id):
        """What the browser of the kept computer signs at the removal."""
        fixture = {"personal_root_seed": self.root.private_hex, "root_pub": self.root.public_hex,
                   "machine_id": machine_id, "machine_pub": self.machines[machine_id].public_hex,
                   **rc.connections(machine_id)}
        path = self.tmp / "fixture.json"
        path.write_text(json.dumps(fixture))
        done = subprocess.run(["node", str(DRIVER), str(path)], capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def remove(self, machine_id):
        signed = self.sign(machine_id)
        fleet_roster.store_entry(fleet_roster.RosterEntry.from_dict(signed["kick"]), org=None)
        rc.store_ended(machine_id, signed["ended"])

    def state(self, machine_id=LOST, **kw):
        return next((row["state"] for row in rc.state(**kw) if row["machine_id"] == machine_id), None)


@pytest.fixture
def net(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB, _org_db_path

    GraphDB.close_all_pooled()
    (tmp_path / "orgs").mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB(_org_db_path("personal")).close()
    from tools.network import fleet_tunnel_server

    holder = {}
    monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: holder["net"].root.public_hex)
    net = Net.__new__(Net)
    holder["net"] = net
    net.root = None
    Net.__init__(net, tmp_path, monkeypatch)
    yield net
    GraphDB.close_all_pooled()


def tell():
    return asyncio.run(rc.tell_server())


def test_a_removed_computer_is_shut_out_and_the_others_go_on(net):
    old, new = net.connects(LOST, days=12), net.connects(LOST)      # replaced, and still valid
    kept = net.connects(KEPT)
    assert net.gets_in(LOST, *old) and net.gets_in(LOST, *new)
    net.remove(LOST)
    assert net.state() == rc.RETRYING
    assert tell() and net.state() == rc.ENDED
    assert not net.gets_in(LOST, *old) and not net.gets_in(LOST, *new)
    assert net.gets_in(KEPT, *kept) and net.state(KEPT) is None
    assert rc.state()[0]["organizations"] == []
    net.organizations = ["reading-room"]                    # what the removal doesn't end is said, with its end
    row = rc.state()[0]
    assert row["organizations"] == ["reading-room"] and abs(row["until"] - time.time() - 30 * DAY) < 60
    assert net.state(now=time.time() + 31 * DAY) is None            # nothing of it can run any more


def test_the_proof_beside_an_ended_key_opens_nothing(net):
    key, _ = net.connects(LOST)
    proof = net.sign(LOST)["ended"][0]["cert"]
    from tools.network.idkit import DelegationCert

    with pytest.raises(HelloError, match="scope"):
        _verify_tunnel_hello(hello_mod.build_tunnel_hello_v2(
            key, DelegationCert.from_json(proof), machine_key=net.machines[LOST], org=net.org,
            ts=int(time.time()), caps=(), machine_hello_domain=hello_mod.SERVING_MACHINE_HELLO_DOMAIN),
            net.org, net.registry, int(time.time()))


def test_a_later_certificate_over_the_same_key_stays_out(net):
    key, _ = net.connects(LOST)
    net.remove(LOST)
    tell()
    net.registry.purge_expired_revocations(now=int(time.time()) + 40 * DAY)
    assert not net.gets_in(LOST, key, net.cert(key, days=60))


def test_without_the_network_the_removal_stands_and_is_repeated(net):
    lost = net.connects(LOST)
    net.up = False
    net.remove(LOST)
    assert LOST not in {e.machine_id for e in fleet_roster.current_roster(net.root.public_hex).values()}
    assert not tell() and net.state() == rc.RETRYING and net.gets_in(LOST, *lost)
    net.up = True                               # another computer of theirs, or this one later
    assert tell() and net.state() == rc.ENDED and not net.gets_in(LOST, *lost)


def test_a_third_computer_removes_one_it_never_met(net):
    lost = net.connects(LOST)
    net.here = THIRD
    net.remove(LOST)
    assert tell() and not net.gets_in(LOST, *lost)


def test_nothing_recorded_is_not_said_to_be_ended(net):
    lost = net.connects(LOST, record=False)
    net.remove(LOST)
    assert tell() and net.state() == rc.UNKNOWN and net.gets_in(LOST, *lost)
    # Its record arrives with another computer: now it needs the person once more.
    net.here = LOST
    rc.record(lost[1])
    net.here = KEPT
    assert net.state() == rc.UNSIGNED
    rc.store_ended(LOST, net.sign(LOST)["ended"])
    assert tell() and net.state() == rc.ENDED and not net.gets_in(LOST, *lost)


def test_a_record_that_had_run_out_says_nothing_either(net):
    net.connects(LOST, days=0)
    net.remove(LOST)
    assert net.state() == rc.UNKNOWN


def test_one_the_server_still_names_is_not_ended(net):
    net.connects(LOST)
    net.remove(LOST)
    tell()
    net.slots = [{"machine": net.machines[LOST].public_hex}]
    assert net.state() == rc.CONNECTED


def test_a_list_that_cannot_be_read_does_not_say_that_it_is_gone(net, monkeypatch):
    net.connects(LOST)
    net.remove(LOST)
    tell()
    reads = link_serving_supervisor.control
    monkeypatch.setattr(link_serving_supervisor, "control", lambda *a, **k: 1 / 0)
    assert net.state() == rc.UNKNOWN
    monkeypatch.setattr(link_serving_supervisor, "control", reads)
    monkeypatch.setattr(rc, "_slots", None)
    assert net.state() == rc.ENDED
    monkeypatch.setattr(link_serving_supervisor, "control", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(rc, "_slots", None)
    assert net.state() == rc.ENDED              # it was gone at the last reading


def test_one_that_was_off_at_the_removal_and_comes_back_is_said(net, monkeypatch):
    net.connects(LOST)
    net.remove(LOST)
    tell()
    assert net.state() == rc.ENDED
    net.slots = [{"machine": net.machines[LOST].public_hex}]
    monkeypatch.setattr(rc, "_slots", None)     # the next reading, 30 seconds later
    assert net.state() == rc.CONNECTED
    monkeypatch.setattr(link_serving_supervisor, "control", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(rc, "_slots", None)
    assert net.state() == rc.UNKNOWN


def test_a_refused_end_is_repeated_only_while_a_certificate_could_run(net, monkeypatch):
    net.connects(LOST)
    net.remove(LOST)
    net.registry._conn.execute("DELETE FROM orgs")
    net.registry._conn.commit()
    assert not tell()
    later = time.time() + 31 * DAY
    monkeypatch.setattr(rc.time, "time", lambda: later)
    assert tell()


def test_whoever_was_never_on_the_network_hears_nothing_of_it(net, monkeypatch):
    monkeypatch.setattr(rc, "_registry_url", lambda: None)
    net.remove(LOST)
    assert rc.state() == [] and tell()
    net.untold = ["reading-room"]               # but what an organization doesn't know is said
    [row] = rc.state()
    assert (row["state"], row["untold"], row["organizations"]) == (rc.ENDED, ["reading-room"], [])


def test_a_key_of_another_computer_is_not_ended(net):
    kept = net.connects(KEPT)
    signed = net.sign(KEPT)["ended"]
    assert rc.store_ended(LOST, signed) == 0
    assert tell() and net.gets_in(KEPT, *kept)


def test_only_the_personal_root_can_write_either_row(net):
    stranger, key = KeyPair.generate(), KeyPair.generate()
    with pytest.raises(Exception, match="signature|SignatureError"):
        rc.record(net.cert(key, by=stranger))
    with pytest.raises(Exception, match="something else"):
        rc.record(net.cert(key, scope="serve:dns-01"))
    wire = net.cert(key)
    row = {"machine_id": LOST, "cert": wire}
    schema.check(schema.CONNECTION_CERT_SET_ID, key.public_hex, row, root_pub=net.root.public_hex)
    with pytest.raises(ValueError, match="another key"):
        schema.check(schema.CONNECTION_CERT_SET_ID, "ab" * 32, row, root_pub=net.root.public_hex)
    with pytest.raises(ValueError):
        schema.check(schema.CONNECTION_CERT_SET_ID, key.public_hex, row, root_pub=stranger.public_hex)


def test_a_key_stays_with_the_computer_it_was_first_recorded_for(net, monkeypatch):
    """The computer isn't part of what the root signed, so a record that comes
    again under another one is refused where it arrives."""
    import sqlite3

    from tools.graph.db import _org_db_path
    from tools.network.fleet_sync import materialize

    monkeypatch.setattr(materialize, "_held_personal_root", lambda conn: net.root.public_hex)
    lost, _ = net.connects(LOST)
    kept, _ = net.connects(KEPT)

    def arrives(key, machine_id, wire=None):
        payload = {"machine_id": machine_id,
                   "cert": wire or rc._rows(schema.CONNECTION_CERT_SET_ID)[key.public_hex]["cert"]}
        with sqlite3.connect(_org_db_path("personal")) as conn:
            return materialize._verify_connection_row(conn, {
                "set_id": schema.CONNECTION_CERT_SET_ID, "key": key.public_hex,
                "payload": json.dumps(payload)})

    assert arrives(lost, LOST) is None and arrives(kept, KEPT) is None
    assert arrives(lost, KEPT) == arrives(kept, LOST) == "settings_signature_invalid"
    new = KeyPair.generate()
    assert arrives(new, LOST, net.cert(new)) is None


def test_a_persons_first_computer_can_be_removed_like_any_other(net, monkeypatch):
    """The first one is chosen for the fleet's shared duties before a second joins."""
    from tools.dashboard.fleet_enrollment_routes import _take_over_duties
    from tools.network import fleet_tunnel_server

    def duties(machine_id):
        net.here = machine_id
        now, serves = fleet_tunnel_server.state(), fleet_tunnel_server.tunnel_serving_permitted()[0]
        net.here = KEPT
        # Whoever has the duties, every computer that isn't removed serves.
        assert serves is (machine_id != LOST or machine_id in active())
        return now.allowed, now.selected_machine_id

    def active():
        return {e.machine_id for e in fleet_roster.current_roster(net.root.public_hex).values()}

    fleet_tunnel_server.select(LOST)
    lost = net.connects(LOST)
    assert duties(LOST) == (True, LOST) and duties(KEPT) == (False, LOST)
    net.remove(LOST)
    # Before anybody wrote it down, every computer names the same one, and only one.
    assert [duties(m) for m in (KEPT, THIRD, LOST)] == [(True, KEPT), (False, KEPT), (False, KEPT)]
    net.here = THIRD                            # the one in use writes itself
    _take_over_duties(LOST)
    assert [duties(m) for m in (KEPT, THIRD, LOST)] == [(False, THIRD), (True, THIRD), (False, THIRD)]
    # A late word of the removed one doesn't win.
    monkeypatch.setattr(fleet_tunnel_server, "_stored_selection", lambda: (LOST, None))
    assert [duties(m) for m in (KEPT, THIRD, LOST)] == [(True, KEPT), (False, KEPT), (False, KEPT)]
    assert tell() and net.state() == rc.ENDED and not net.gets_in(LOST, *lost)


def test_the_running_certificate_is_recorded_at_the_start_and_never_in_the_way(net, monkeypatch):
    key = KeyPair.generate()
    monkeypatch.setattr(link_serving_supervisor, "machine_serve_cert_row",
                        lambda org: {"cert": net.cert(key)} if org == net.org else None)
    rc.record_own()
    rc.record_own()
    assert rc.connections(KEPT)["keys"] == [key.public_hex]
    monkeypatch.setattr(settings_ops, "append_once", lambda *a, **k: 1 / 0)
    rc.record_or_log(net.cert(KeyPair.generate()))
