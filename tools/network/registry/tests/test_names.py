"""A name of one's own: the first who asks has it, one for each person,
nothing that reads like another's, and addresses that exist go on."""

from __future__ import annotations

import contextlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tools.network.fleet_runtime import personal_org_uuid
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.registry import domains, names, relay
from tools.network.registry.store import RegistryStore
from tools.network.relaykit import hello as hello_mod

from .conftest import DAY, NOW, ORG, register
from .test_dns01_ops import _ctrl
from .test_dns_responder import RELAY_IP, ask
from .test_serve_zones import _state

CAPS = ("host-lease/1", "tls-stream/1", "dns-01/1")


class Person:
    def __init__(self, client, clock):
        self.client, self.clock, self.root = client, clock, KeyPair.generate()
        self.org = personal_org_uuid(self.root.public_hex)
        assert register(client, clock, self.root, org_uuid=self.org).status_code == 201

    @contextlib.contextmanager
    def connected(self, org=None, caps=CAPS):
        serve, org = KeyPair.generate(), org or self.org
        cert = issue_cert(self.root, serve.public_hex, scope=("tunnel:serve",), org=org,
                          subject=Subject("persona", self.root.public_hex),
                          not_before=NOW - 100, not_after=NOW + 30 * DAY)
        with self.client.websocket_connect(f"/t/{org}") as ws:
            ws.send_text(hello_mod.build_tunnel_hello_v2(
                serve, cert, machine_key=KeyPair.generate(), org=org, ts=self.clock.now, caps=caps,
                machine_hello_domain=hello_mod.SERVING_MACHINE_HELLO_DOMAIN))
            assert ws.receive_json()["ok"] is True
            yield ws


@pytest.fixture
def maya(client, clock):
    return Person(client, clock)


@pytest.fixture
def ben(client, clock):
    return Person(client, clock)


def claim(ws, name):
    return _ctrl(ws, "serve.name.claim", {"name": name})


def check(ws, name):
    return _ctrl(ws, "serve.name.check", {"name": name})


def test_a_free_name_becomes_the_first_ones_and_carries_a_page(app, client, maya, ben):
    with maya.connected() as mine, ben.connected() as his:
        assert check(mine, "maya12") | {"id": 0} == {
            "ok": True, "id": 0, "name": "maya12", "free": True, "why": None, "mine": None,
            "mine_under": None, "zone": "maya12.serve.auto.network", "endings": list(domains.NAME_DOMAINS)}
        assert app.state.store.names_given() == []             # asking gives nothing out
        got = claim(mine, "maya12")
        assert (got["free"], got["mine"], got["zone"]) == (True, "maya12", "maya12.serve.auto.network")
        assert [check(his, "maya12")[k] for k in ("free", "why", "mine")] == [False, "taken", None]
        assert claim(his, "maya12")["why"] == "taken"
        zone = got["zone"]
        host = {"host": f"home.{zone}", "reservation": relay.zone_reservation_id(zone, "home")}
        assert not _ctrl(his, "host-register", host)["ok"]
        assert not _ctrl(his, "serve.zone.claim", {"zone": zone, "binding_kind": "registry"})["ok"]
        assert _ctrl(mine, "serve.zone.claim", {"zone": zone, "binding_kind": "registry"})["ok"]
        assert _ctrl(mine, "host-register", host)["ok"]
    feed = client.get("/v1/dns/zone-state").json()
    answer = ask(_state(["serve.auto.network", *feed["zones"]]), f"home.{zone}", "A")
    assert answer["answers"][0][3] == RELAY_IP


def test_one_name_for_each_person_and_asking_again_gives_the_same(maya):
    with maya.connected() as ws:
        assert claim(ws, "maya12")["free"] and claim(ws, "maya12")["free"]
        for op in (check, claim):
            other = op(ws, "another")
            assert (other["free"], other["why"], other["mine"]) == (False, "have_one", "maya12")
        # Switched off it stays theirs, and is on again when they ask for it.
        assert _ctrl(ws, "serve.zone.release", {"zone": "maya12.serve.auto.network"})["ok"]
        assert claim(ws, "another")["why"] == "have_one"
        assert claim(ws, "maya12")["free"]
        assert _ctrl(ws, "serve.zone.claim",
                     {"zone": "maya12.serve.auto.network", "binding_kind": "registry"})["ok"]


@pytest.mark.parametrize("name, why", [
    ("maya", "too_short"), ("maya1", "too_short"), ("", "invalid"), ("Maya12", "invalid"),
    ("maya_12", "invalid"), ("maya.12", "invalid"), ("-maya12", "invalid"), ("maya12-", "invalid"),
    ("xn--maya12", "invalid"), ("m" * 41, "invalid"), ("maya-" + "a1" * 10, "invalid"),
    ("müller", "invalid"), (None, "invalid"), (7, "invalid"), (["maya12"], "invalid"),
    ("network", "reserved"), ("reg1stry", "reserved"), ("dashb0ard", "reserved"), ("my-autonomy", "reserved"),
])
def test_what_no_name_may_be(app, maya, name, why):
    with maya.connected() as ws:
        assert check(ws, name)["why"] == why and claim(ws, name)["why"] == why
    assert app.state.store.names_given() == []


def test_a_name_that_reads_like_one_given_out_is_refused(maya, ben):
    with maya.connected() as mine, ben.connected() as his:
        assert claim(mine, "corner")["free"]
        for name in ("c0rner", "cor-ner", "c-o-r-n-e-r"):
            assert check(his, name)["why"] == "lookalike", name
        assert claim(his, "c0rner")["why"] == "lookalike"
        assert claim(his, "cornet")["free"]


def test_only_a_person_over_their_own_connection(app, client, clock, root, maya):
    register(client, clock, root)
    club = Person.__new__(Person)
    club.client, club.clock, club.root, club.org = client, clock, root, ORG
    with club.connected() as ws:
        assert not claim(ws, "garden-club")["ok"]
    with maya.connected(caps=("dns-01/1",)) as ws:
        assert not claim(ws, "maya12")["ok"]
    with maya.connected() as ws:
        for args in ({}, {"name": "maya12", "org": ORG}, None):
            assert not _ctrl(ws, "serve.name.claim", args)["ok"]
    assert app.state.store.names_given() == []


def test_of_two_at_the_same_moment_one_has_it(tmp_path):
    path = str(tmp_path / "registry.db")
    people = [str(uuid.uuid5(uuid.NAMESPACE_URL, who)) for who in ("maya", "ben")]
    stores = [RegistryStore(path) for _ in people]
    for turn in range(20):
        barrier, name = Barrier(2), f"garden{turn:02d}x"

        def ask_for(pair):
            store, org = pair
            barrier.wait()
            return store.claim_name(
                names.domain_of(name), org=org, now=NOW,
                refusal=lambda given: "taken" if any(n == names.domain_of(name) for n, *_ in given) else None)
        with ThreadPoolExecutor(2) as pool:
            assert sorted(map(str, pool.map(ask_for, zip(stores, people)))) == ["None", "taken"]
    for store in stores:
        store.close()


def test_what_the_administrator_gave_out_counts_and_nothing_is_taken_over(app, maya, ben):
    store = app.state.store
    domains.reserve_domain(store, "garden.serve.auto.network", maya.org, now=NOW)
    before = store.get_serve_zone("garden.serve.auto.network")
    with ben.connected() as his, maya.connected() as mine:
        assert claim(his, "garden")["why"] == "taken"
        assert claim(mine, "maya12")["why"] == "have_one"
    assert store.get_serve_zone("garden.serve.auto.network") == before


def test_an_address_with_the_digits_of_a_key_goes_on_beside_it(app, client, maya):
    old = f"maya-{relay.persona_label_suffix(maya.root.public_hex)}"
    host = f"home.{old}.serve.auto.network"
    key = str(uuid.uuid5(relay.RESERVATION_NAMESPACE, f"{maya.root.public_hex}\0home"))
    with maya.connected() as ws:
        assert _ctrl(ws, "host-register", {"host": host, "reservation": key})["ok"]
        zone = claim(ws, "maya12")["zone"]
        assert _ctrl(ws, "host-register", {
            "host": f"home.{zone}", "reservation": relay.zone_reservation_id(zone, "home")})["ok"]
        routes = app.state.host_routes
        assert routes.route(host) is routes.route(f"home.{zone}") is not None


def test_a_name_somebody_else_switched_off_does_not_come_back_by_asking(app, maya, ben):
    zone = "maya12.serve.auto.network"
    with maya.connected() as mine, ben.connected() as his:
        assert claim(mine, "maya12")["free"]
        app.state.store.set_serve_zone_state(zone, "closed", now=NOW)
        assert check(mine, "maya12")["why"] == claim(mine, "maya12")["why"] == "taken"
        assert app.state.store.get_serve_zone(zone)["state"] == "closed"
        # Given up by its owner it is theirs again, and nobody else's, ever.
        app.state.store.set_serve_zone_state(zone, "active", now=NOW)
        assert _ctrl(mine, "serve.zone.release", {"zone": zone})["ok"]
        assert claim(his, "maya12")["why"] == "taken"
        assert claim(mine, "maya12")["free"]


def test_nobody_reads_out_the_names_by_asking_fast(maya, ben):
    with maya.connected() as ws, ben.connected() as other:
        replies = [check(ws, f"garden{n:03d}") for n in range(names.ASKS_BURST + 5)]
        assert all(r["ok"] for r in replies[:names.ASKS_BURST])
        assert [r.get("error") for r in replies[-3:]] == ["too-fast"] * 3
        assert check(other, "garden")["ok"]


TICKET, OTHER_TICKET = "ab" * 32, "cd" * 32


def give_back(ws, name, **args):
    return _ctrl(ws, "serve.name.give-back", {"name": name, **args})


def publish(ws, zone, app="dashboard"):
    return _ctrl(ws, "host-register", {"reservation": relay.zone_reservation_id(zone, app),
                                       "host": f"{app}.{zone}"})


def test_an_unfinished_set_ups_name_comes_back_to_the_same_computer(app, client, clock, maya, ben):
    """The key is lost; the computer's connection still speaks for the person
    who is gone. The next person on that computer takes the name again."""
    with maya.connected() as old:
        zone = claim(old, "maya12")["zone"]
        assert publish(old, zone)["ok"] is True
        clock.now += 6 * DAY
        asked = give_back(old, "maya12")
        assert (asked["can"], asked["given_back"]) == (True, False)
        assert claim(old, "maya12")["free"] is True                 # asking changed nothing
        assert give_back(old, "maya12", ticket=TICKET)["given_back"] is True
        # Nothing answers under it any more, and its row of the address is gone.
        assert app.state.store.get_host_ownership(relay.zone_reservation_id(zone, "dashboard")) is None
    with ben.connected() as new:
        assert check(new, "maya12")["why"] == "taken"               # without the ticket
        assert _ctrl(new, "serve.name.claim", {"name": "maya12", "ticket": OTHER_TICKET})["why"] == "taken"
        assert _ctrl(new, "serve.name.check", {"name": "maya12", "ticket": TICKET})["free"] is True
        got = _ctrl(new, "serve.name.claim", {"name": "maya12", "ticket": TICKET})
        assert (got["free"], got["mine"]) == (True, "maya12")
        assert publish(new, zone)["ok"] is True
    assert app.state.store.names_given() == [("maya12.serve.auto.network", ben.org, "active")]


def test_for_others_a_name_given_back_is_free_when_its_certificates_have_run_out(app, maya, ben):
    def given_back_ago(seconds):
        app.state.store._conn.execute(
            "UPDATE serve_zones SET updated_at = ? WHERE state = 'given-back'", (NOW - seconds,))
        app.state.store._conn.commit()

    with maya.connected() as old, ben.connected() as new:
        claim(old, "maya12")
        give_back(old, "maya12", ticket=TICKET)
        given_back_ago(90 * DAY)
        assert claim(new, "maya12")["why"] == "taken"
        assert claim(new, "rnaya12")["why"] == "lookalike"          # its likeness neither
        given_back_ago(90 * DAY + 1)
        assert claim(new, "maya12")["free"] is True
    assert app.state.store.names_given() == [("maya12.serve.auto.network", ben.org, "active")]


def test_giving_back_twice_with_the_same_ticket_is_the_same_yes(app, clock, maya):
    """The first answer was lost, or starting again broke off after it."""
    with maya.connected() as mine:
        claim(mine, "maya12")
        assert give_back(mine, "maya12", ticket=TICKET)["given_back"] is True
        assert give_back(mine, "maya12")["why"] == "given_back"
        other = give_back(mine, "maya12", ticket=OTHER_TICKET)
        assert (other["given_back"], other["why"]) == (False, "given_back")
        clock.now += 8 * DAY
        assert give_back(mine, "maya12", ticket=TICKET)["given_back"] is True
    row = app.state.store.get_serve_zone("maya12.serve.auto.network")
    assert (row["state"], row["updated_at"]) == ("given-back", NOW), "the 90 days begin once"


def test_a_ticket_counts_for_its_own_name_only(app, maya, ben):
    """Else one person could give back name after name, each locked for 90 days."""
    def with_ticket(ws, op, name):
        return _ctrl(ws, op, {"name": name, "ticket": TICKET})

    with maya.connected() as mine, ben.connected() as his:
        claim(mine, "maya12")
        give_back(mine, "maya12", ticket=TICKET)
        for op in ("serve.name.check", "serve.name.claim"):
            assert with_ticket(mine, op, "garden-robin")["why"] == "have_one"
        # Whoever begins anew on that computer may want another name.
        assert with_ticket(his, "serve.name.claim", "garden-robin")["free"] is True
    assert sorted(app.state.store.names_given()) == [
        ("garden-robin.serve.auto.network", ben.org, "active"), ("maya12.serve.auto.network", maya.org, "given-back")]


def test_who_gave_it_back_and_goes_on_after_all_takes_it_again(app, clock, maya):
    with maya.connected() as mine:
        zone = claim(mine, "maya12")["zone"]
        clock.now += 3 * DAY
        give_back(mine, "maya12", ticket=TICKET)
        assert check(mine, "maya12")["mine"] is None
        assert claim(mine, "maya12")["free"] is False                # not without the ticket
        assert publish(mine, zone)["ok"] is False
        got = _ctrl(mine, "serve.name.claim", {"name": "maya12", "ticket": TICKET})
        assert (got["free"], got["mine"]) == (True, "maya12")
        assert publish(mine, zone)["ok"] is True
        clock.now += 5 * DAY
        assert give_back(mine, "maya12")["why"] == "too_late", "its first week goes on"
    row = app.state.store.get_serve_zone(zone)
    assert (row["state"], row["binding_value"]) == ("active", maya.org)


def test_a_name_older_than_a_week_or_somebody_elses_stays(app, clock, maya, ben):
    with maya.connected() as mine, ben.connected() as his:
        claim(mine, "maya12")
        assert give_back(his, "maya12", ticket=TICKET)["why"] == "not_yours"
        clock.now += 7 * DAY
        late = give_back(mine, "maya12", ticket=TICKET)
        assert (late["given_back"], late["why"]) == (False, "too_late")
    assert app.state.store.names_given() == [("maya12.serve.auto.network", maya.org, "active")]


def test_a_name_in_use_stays(app, maya):
    """More than the one dashboard under it: a page of theirs is published."""
    with maya.connected() as mine:
        zone = claim(mine, "maya12")["zone"]
        assert publish(mine, zone)["ok"] and publish(mine, zone, "photos")["ok"]
        assert give_back(mine, "maya12")["why"] == "in_use"
        assert give_back(mine, "maya12", ticket=TICKET)["why"] == "in_use"
    assert len(app.state.store.names_given()) == 1


def test_a_shared_link_keeps_the_name(app, maya):
    with maya.connected() as mine:
        claim(mine, "maya12")
        app.state.store._conn.execute(
            "INSERT INTO links (token, org_uuid, target_uuid, target_type, meta, created_at, subject_kind)"
            " VALUES ('t', ?, 'n', 'note', '{}', ?, 'org')", (maya.org, NOW))
        app.state.store._conn.commit()
        assert give_back(mine, "maya12", ticket=TICKET)["why"] == "in_use"


@pytest.mark.parametrize("ticket", ["", "ab", 7, None, "AB" * 32])
def test_a_ticket_that_is_none_is_refused(maya, ticket):
    with maya.connected() as mine:
        claim(mine, "maya12")
        for op in ("serve.name.give-back", "serve.name.claim"):
            assert _ctrl(mine, op, {"name": "maya12", "ticket": ticket})["error"] == "bad-request"
