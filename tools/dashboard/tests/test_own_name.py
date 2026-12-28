"""The person's own name, asked for with the registry's own code behind the
call: free, taken, theirs; published under; and a set-up that goes on when the
network can't be asked."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from tools.dashboard import own_name, registration_choice, remote_access
from tools.dashboard.tests.test_remote_access_publish import (  # noqa: F401
    remote_api,
)
from tools.network.registry import endings, relay
from tools.network.registry.domains import ROOT_DOMAINS
from tools.network.registry.store import RegistryStore

NOW = 1_800_000_000
MAYA, BEN = (str(uuid.uuid5(uuid.NAMESPACE_URL, who)) for who in ("maya", "ben"))
LOCAL = {"Authorization": "Bearer local"}


class Network:
    """The registry's own answers, without the wire."""

    def __init__(self):
        self.store = RegistryStore(":memory:")
        for org in (MAYA, BEN):
            self.store.create_org(org, "ab" * 32, "none", None, now=NOW, expires_at=NOW * 2)
        # Every ending is switched on: what an older network says has tests of its own.
        endings.switch(self.store, ROOT_DOMAINS, True, by_whom="test", reason="they lead here", now=NOW)
        self.up, self.knows, self.can_start = True, True, True
        self.asked = self.started = 0
        self.maya, self.ben = (SimpleNamespace(org=org, caps=("host-lease/1",), name_asks=None)
                               for org in (MAYA, BEN))

    def ask(self, tunnel, op, args):
        run = relay._ctrl_name_op if op.startswith("serve.name.") else relay._ctrl_zone_op
        if op.startswith("serve.name.") and not self.knows:
            return {"ok": False, "error": f"unknown control op: {op!r}"}
        try:
            return {"ok": True, **run(tunnel, op, args, self.store, NOW)}
        except relay._CtrlError as exc:
            return {"ok": False, "error": str(exc)}

    def control(self, org, op, args, **_kw):
        self.asked += 1
        assert org == "personal"
        if not self.up:
            raise RuntimeError("no connector")
        return self.ask(self.maya, op, args)

    def start(self, org):
        self.started += 1
        self.up = self.can_start
        return {"running": self.can_start, "reason": "missing"}


@pytest.fixture
def network(monkeypatch):
    monkeypatch.setenv("AUTONOMY_HOST_NAME", "Studio")
    from tools.dashboard import link_serving_supervisor

    net = Network()
    net.choice = {"registry": True, "choice": "opted_in", "bound": True}
    monkeypatch.setattr(registration_choice, "state", lambda: dict(net.choice))
    monkeypatch.setattr(link_serving_supervisor, "control", net.control)
    monkeypatch.setattr(link_serving_supervisor, "get_supervisor", lambda: net)
    return net


def ask(api, name=None):
    reply = api.client.get("/api/network/remote-access/name", headers=LOCAL,
                           params={} if name is None else {"name": name})
    assert reply.status_code == 200
    return reply.json()


FIRST = {"domain": "serve.auto.network", "domains": list(own_name.BEFORE_ASKING), "suggested": "", "mine": None, "machine": "studio"}
HAS_ONE = remote_access._has_address_with_digits


def an_address_from_before(monkeypatch):
    monkeypatch.setattr(remote_access, "_has_address_with_digits", lambda org: True)


@pytest.fixture
def api(remote_api, network, monkeypatch):  # noqa: F811
    from starlette.routing import Route

    from tools.dashboard import network_routes
    monkeypatch.setattr(remote_access, "_has_address_with_digits", HAS_ONE)      # a new person
    remote_api.app.router.routes.append(
        Route("/api/network/remote-access/name", network_routes.get_remote_access_name, methods=["GET"]))
    return remote_api


def publish(api, **more):
    return api.client.post("/api/network/remote-access/publish", headers=LOCAL,
                           json={"mode": "autonomy", "app_label": "home", **more})


def test_asked_before_anything_is_published_the_connection_comes_up(api, network):
    network.up = False
    assert ask(api) == {**FIRST, "state": "ready", "domains": list(own_name.DOMAINS)}
    assert network.started == 1


def test_what_the_page_hears_about_a_name(api, network):
    network.ask(network.ben, "serve.name.claim", {"name": "corner"})
    said = {name: (a["state"], a["reason"]) for name in
            ("maya12", " Maya12 ", "corner", "c0rner", "maya", "maya_12", "network")
            for a in [ask(api, name)]}
    assert said == {"maya12": ("free", None), " Maya12 ": ("free", None), "corner": ("taken", None),
                    "c0rner": ("refused", "looks_alike"), "maya": ("refused", "short"),
                    "maya_12": ("refused", "letters"), "network": ("refused", "reserved")}
    assert ask(api, "maya12") == {
        "name": "maya12", "domain": "serve.auto.network", "address": "maya12.serve.auto.network",
        "state": "free", "reason": None, "mine": None}


def test_published_under_the_name_and_kept_by_later_calls(api, network):
    row = publish(api, name="maya12").json()["remote_access"]
    assert row["origin"] == "https://home.maya12.serve.auto.network"
    assert ask(api)["mine"] == "maya12"
    assert ask(api, "maya12")["state"] == "yours"
    assert (ask(api, "another")["state"], ask(api, "another")["reason"]) == ("refused", "have_one")
    # Said again, not said at all, and on a computer with another name in front.
    assert publish(api, name="maya12").json()["remote_access"]["origin"] == row["origin"]
    assert publish(api).json()["remote_access"]["reservation_id"] == row["reservation_id"]
    assert publish(api, app_label="laptop").json()["remote_access"]["origin"] \
        == "https://laptop.maya12.serve.auto.network"
    [target] = [t for t in api.service.list_service_targets("personal")
                if t["reservation_id"] == row["reservation_id"]]
    assert (target["kind"], target["access_mode"]) == ("dashboard", "personal")


def test_the_certificate_and_the_passkey_belong_to_the_name(api, network, monkeypatch):
    from tools.dashboard import service_certificate, service_certificate_manager
    from tools.graph import org_ops
    from tools.network.passkey_gate import gate_rp_id

    publish(api, name="maya12")
    monkeypatch.setattr(org_ops, "list_orgs",
                        lambda: [SimpleNamespace(slug="personal", type="personal")])
    assert service_certificate_manager.desired_personas() == {("personal", "maya12.serve.auto.network")}
    assert service_certificate.apex_for_identity("maya12.serve.auto.network") == "maya12.serve.auto.network"
    assert gate_rp_id("home.maya12.serve.auto.network") == "maya12.serve.auto.network"


@pytest.mark.parametrize("name, error", [
    ("corner", "name_taken"), ("c0rner", "name_refused"), ("maya", "name_refused"),
    (7, "name_refused"), ("", "name_refused")])
def test_a_name_that_cannot_be_had_changes_nothing(api, network, name, error):
    network.ask(network.ben, "serve.name.claim", {"name": "corner"})
    refused = publish(api, name=name)
    assert (refused.status_code, refused.json()["error"]) == (409, error)
    assert api.service.list_reservations("personal") == [] and api.remote_access.current() is None


@pytest.mark.parametrize("more", [{}, {"label": "maya"}])
def test_nobody_new_gets_an_address_with_digits(api, network, more, monkeypatch):
    """Also not when the network can't be asked, nor by an older page."""
    for up in (True, False):
        network.up = network.can_start = up
        refused = publish(api, **more)
        assert (refused.status_code, refused.json()["error"]) == (409, "name_needed")
    assert api.service.list_reservations("personal") == [] and api.remote_access.current() is None

    def unreadable(org):
        raise remote_access.LabelCheckUnavailable("busy")
    monkeypatch.setattr(remote_access, "_has_address_with_digits", unreadable)
    assert publish(api, **more).json()["error"] == "name_unavailable"


def test_who_has_such_an_address_keeps_it(api, network, monkeypatch):
    with monkeypatch.context() as before:
        an_address_from_before(before)
        origin = publish(api).json()["remote_access"]["origin"]
    assert origin.startswith("https://home.jeremy-") and origin.endswith(".serve.auto.network")
    assert publish(api).json()["remote_access"]["origin"] == origin


def test_a_bad_computers_name_claims_nothing(api, network):
    assert publish(api, name="maya12", app_label="not a label").status_code == 400
    assert network.store.names_given() == []


@pytest.mark.parametrize("what", ["knows", "can_start"])
def test_a_network_that_cannot_be_asked_or_knows_no_names(api, network, what, monkeypatch):
    monkeypatch.setattr(own_name, "FIRST_WAIT_S", 0.01)
    monkeypatch.setattr(own_name, "TYPING_WAIT_S", 0.01)
    setattr(network, what, False)
    network.up = what == "knows"
    assert ask(api) == {**FIRST, "state": "unknown"}
    assert ask(api, "maya12")["state"] == "unknown"
    refused = publish(api, name="maya12")
    assert (refused.status_code, refused.json()["error"]) == (409, "name_unavailable")
    assert publish(api).json()["error"] == "name_needed"


def test_an_address_from_before_goes_on_beside_the_name(api, network, monkeypatch):
    an_address_from_before(monkeypatch)
    old = publish(api).json()["remote_access"]
    new = publish(api, name="maya12").json()["remote_access"]
    assert old["origin"] != new["origin"] == "https://home.maya12.serve.auto.network"
    assert {r["origin"]: r["state"] for r in api.service.list_reservations("personal")} == {
        old["origin"]: "active", new["origin"]: "active"}


def test_typing_fast_waits_instead_of_saying_unknown(network):
    waits = []
    from tools.network.registry.names import ASKS_BURST

    for n in range(ASKS_BURST):
        own_name._ask("serve.name.check", f"garden{n:02d}", wait_s=4)
    said = own_name._ask("serve.name.check", "garden", wait_s=4, sleep=lambda s: (
        waits.append(s), setattr(network.maya, "name_asks", None)))
    assert said["free"] and waits == [1.0]


def test_only_the_person_asks_and_only_for_the_relay(api, network):
    assert api.client.get("/api/network/remote-access/name").status_code == 401
    assert api.client.post("/api/network/remote-access/publish", headers=LOCAL,
                           json={"mode": "local", "name": "maya12"}).status_code == 400


@pytest.mark.parametrize("choice", [
    {"registry": False, "choice": None, "bound": False},            # the page was only opened
    {"registry": False, "choice": "declined", "bound": False},      # "Only this machine"
    {"registry": False, "choice": "declined", "bound": True},       # registered once, then no
    {"registry": True, "choice": "opted_in", "bound": False},       # yes, but not done yet
])
def test_before_the_persons_yes_nothing_goes_out(api, network, choice, monkeypatch):
    import socket

    def no_network(*_a, **_k):
        raise AssertionError("an address was looked up or a line opened")
    network.choice, network.up = choice, False
    monkeypatch.setattr(own_name, "FIRST_WAIT_S", 60.0)             # it must not wait either
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    assert ask(api) == {**FIRST, "state": "not_asked"}
    said = {name: (a["state"], a["reason"]) for name in ("Maya12", "maya", "maya_12", "network")
            for a in [ask(api, name)]}
    assert said == {"Maya12": ("not_asked", None), "maya": ("refused", "short"),
                    "maya_12": ("refused", "letters"), "network": ("refused", "reserved")}
    billing = [api.client.get("/api/network/remote-access/name", headers=LOCAL,
                              params={"name": "billing", "domain": domain}).json()["state"]
               for domain in ("serve.auto.network", "home.uni.lat")]
    assert billing == ["not_asked", "refused"]
    assert publish(api, name="maya12").json()["error"] == "name_unavailable"
    assert (network.asked, network.started) == (0, 0)


def test_started_again_the_same_computer_chooses_the_same_name(api, network):
    """An unfinished set-up gives its name back and the next person on this
    computer takes it; nobody else can meanwhile."""
    assert own_name.give_back() == "none"
    own_name.claim("maya12")
    assert own_name.give_back(only_ask=True) == "free"
    assert own_name.check("maya12")["state"] == "yours", "asking changes nothing"
    assert own_name.give_back() == "free"

    assert network.ask(network.ben, "serve.name.claim", {"name": "maya12"})["why"] == "taken"
    network.maya = network.ben                       # the new person, the same computer
    assert own_name.check("maya12")["state"] == "free"
    assert own_name.claim("maya12") == "maya12.serve.auto.network"
    assert own_name.check("maya12")["state"] == "yours"


@pytest.mark.parametrize("what", ["down", "old server", "too late"])
def test_starting_again_never_waits_for_the_name(api, network, what, monkeypatch):
    own_name.claim("maya12")
    if what == "down":
        network.up = network.can_start = False
    elif what == "old server":
        network.knows = False
    else:
        network.store._conn.execute("UPDATE serve_zones SET created_at = created_at - 8 * 86400")
    assert own_name.give_back(only_ask=True) == "stays"
    assert own_name.give_back() == "stays"


def test_a_server_that_knows_no_tickets_still_answers_about_that_name(api, network, monkeypatch):
    own_name.claim("maya12")
    own_name.give_back()
    ask = network.ask
    monkeypatch.setattr(network, "ask", lambda tunnel, op, args: (
        {"ok": False, "error": "bad-request"} if "ticket" in args else ask(tunnel, op, args)))
    network.maya = network.ben
    assert own_name.check("maya12")["state"] == "taken"


@pytest.mark.parametrize("first_answer", ["came", "was lost"])
def test_starting_again_a_second_time_keeps_the_ticket_that_fits(api, network, first_answer, monkeypatch):
    """The name was given back, then starting again broke off, or its answer
    never came. The next tap must not make a ticket nobody at the network knows."""
    own_name.claim("maya12")
    if first_answer == "was lost":
        with monkeypatch.context() as while_away:
            while_away.setattr(own_name, "_ask", lambda op, name, **args: (
                network.ask(network.maya, op, {"name": name, "ticket": args["ticket"]}),
                (_ for _ in ()).throw(own_name.NameUnknown("the line is gone")))[0])
            assert own_name.give_back() == "stays"
    else:
        assert own_name.give_back() == "free"
    ticket = own_name._tickets()["maya12"]
    assert own_name.give_back(only_ask=True) == "free"
    assert own_name.give_back() == "free"
    assert own_name._tickets() == {"maya12": ticket}
    network.maya = network.ben
    assert own_name.claim("maya12") == "maya12.serve.auto.network"


def test_who_goes_on_after_all_takes_the_name_back(api, network):
    own_name.claim("maya12")
    assert own_name.give_back() == "free"
    assert own_name.claim("maya12") == "maya12.serve.auto.network"
    assert own_name.check("maya12")["state"] == "yours"


@pytest.mark.parametrize("who, name", [
    ("Maya Chen", "maya-chen"), ("  José  O'Brien ", "jose-obrien"), ("Jürgen Groß", "jurgen-gross"),
    ("Maya", "maya"), ("Алиса", ""), ("...", ""), (None, ""), ("x" * 39 + " y", "x" * 39)])
def test_the_persons_name_is_filled_in_before_anything_is_asked(api, network, who, name):
    network.choice = {"registry": False, "choice": None, "bound": False}
    said = api.client.get("/api/network/remote-access/name", headers=LOCAL,
                          params={} if who is None else {"for": who}).json()
    assert said == {**FIRST, "state": "not_asked", "suggested": name}
    assert network.asked == 0


@pytest.mark.parametrize("on", [own_name.BEFORE_ASKING, ("home.auto.network", "serve.auto.network")])
def test_before_somebody_has_joined_only_the_endings_of_the_release_are_offered(api, network, monkeypatch, on):
    """One line switches an ending on; the first one stands there first."""
    assert set(on) <= set(own_name.DOMAINS)
    monkeypatch.setattr(own_name, "BEFORE_ASKING", on)
    network.choice = {"registry": False, "choice": None, "bound": False}
    said = ask(api)
    assert (said["domain"], said["domains"], said["state"]) == (on[0], list(on), "not_asked") and network.asked == 0
    assert api.client.get("/api/network/remote-access/status", headers=LOCAL).json()["status"]["domains"] == list(on)


def test_the_ending_is_one_that_can_be_had(api, network):
    status = api.client.get("/api/network/remote-access/status", headers=LOCAL).json()["status"]
    assert status["domains"] == list(own_name.BEFORE_ASKING)                              # shown until the network has answered
    assert ask(api)["domains"] == list(own_name.DOMAINS)
    for domain, code in (("serve.auto.network", 200), ("uni.lat", 400), ("cafe.uni.lat", 400), ("", 400)):
        reply = api.client.get("/api/network/remote-access/name", headers=LOCAL,
                               params={"name": "maya12", "domain": domain})
        assert reply.status_code == code
        if code == 400:
            assert reply.json()["error"] == "domain_unknown"
            assert publish(api, name="maya12", domain=domain).json()["error"] == "domain_unknown"
            assert network.store.names_given() == []
    assert publish(api, domain="serve.auto.network").status_code == 400                 # an ending without a name
    assert publish(api, name="maya12", domain="serve.auto.network").json()["remote_access"]["origin"] \
        == "https://home.maya12.serve.auto.network"


def test_a_name_under_a_word_of_the_second_domain(api, network, monkeypatch):
    from tools.dashboard import service_certificate
    from tools.network.passkey_gate import gate_rp_id

    def check(name, domain):
        return api.client.get("/api/network/remote-access/name", headers=LOCAL,
                              params={"name": name, "domain": domain}).json()
    network.ask(network.ben, "serve.name.claim", {"name": "corner", "under": "home.uni.lat"})
    assert check("corner", "home.uni.lat")["state"] == "taken"
    assert check("corner", "host.uni.lat")["state"] == "free"           # another word, another name
    assert check("paypal", "home.uni.lat")["reason"] == "reserved"      # reserved_names.txt
    assert check("maya12", "home.uni.lat")["address"] == "maya12.home.uni.lat"
    row = publish(api, name="maya12", domain="home.uni.lat").json()["remote_access"]
    assert row["origin"] == "https://home.maya12.home.uni.lat"
    # From here on it is theirs everywhere, also where no ending is said.
    said = ask(api)
    assert (said["mine"], said["domain"], said["domains"][0]) == ("maya12", "home.uni.lat", "home.uni.lat")
    assert sorted(said["domains"]) == sorted(own_name.DOMAINS)
    assert check("maya12", "home.uni.lat")["state"] == ask(api, "maya12")["state"] == "yours"
    assert check("maya12", "host.uni.lat")["reason"] == "have_one"
    assert publish(api, name="maya12").json()["remote_access"]["origin"] == row["origin"]
    assert publish(api).json()["remote_access"]["reservation_id"] == row["reservation_id"]
    # A passkey and a certificate reach the person's own part, never the word.
    assert gate_rp_id("home.maya12.home.uni.lat") == "maya12.home.uni.lat"
    assert gate_rp_id("maya12.home.uni.lat") == "maya12.home.uni.lat"
    assert service_certificate._zone_kwargs_for_apex("maya12.home.uni.lat") == {"zone": "maya12.home.uni.lat"}


def test_with_one_name_under_each_domain_the_address_in_use_decides(api, network):
    publish(api, name="maya12", domain="home.uni.lat")
    first = publish(api, name="maya12", domain="serve.auto.network").json()["remote_access"]
    assert first["origin"] == "https://home.maya12.serve.auto.network"
    assert own_name.recorded() == "maya12.serve.auto.network"
    assert publish(api).json()["remote_access"]["origin"] == first["origin"]


def test_a_server_that_knows_only_the_first_ending(api, network, monkeypatch):
    whole = network.ask

    def older(tunnel, op, args):
        if "under" in args:
            return {"ok": False, "error": "bad-request"}
        reply = whole(tunnel, op, args)
        return {k: v for k, v in reply.items() if k not in ("endings", "mine_under")}
    monkeypatch.setattr(network, "ask", older)
    assert ask(api) == {**FIRST, "state": "ready", "domains": ["serve.auto.network"]}
    assert ask(api, "maya12")["state"] == "free"
    assert publish(api, name="maya12", domain="home.uni.lat").json()["error"] == "name_unavailable"
    assert publish(api, name="maya12").json()["remote_access"]["origin"] == "https://home.maya12.serve.auto.network"


def test_an_unfinished_set_ups_name_under_a_word_comes_back(api, network):
    publish(api, name="maya12", domain="home.uni.lat")
    assert own_name.give_back(only_ask=True) == "free"
    assert own_name.give_back() == "free"
    assert list(own_name._tickets()) == ["maya12.home.uni.lat"]
    given = network.ask(network.ben, "serve.name.check", {"name": "maya12", "under": "home.uni.lat"})
    assert given["free"] is False
    assert own_name._try_with_ticket("serve.name.check", "maya12", "home.uni.lat", 4)["free"] is True


@pytest.mark.parametrize("ending", own_name.DOMAINS)
def test_from_the_choice_to_the_gateway_under_every_ending(api, network, ending):
    """What the choice stores is taken by every place that reads it later."""
    from tools.dashboard import service_certificate, service_gateway
    from tools.graph.schemas.serve_zone import validate_zone_value
    from tools.network.passkey_gate import gate_rp_id
    from tools.network.registry.domains import is_managed_domain

    row = publish(api, name="maya12", domain=ending).json()["remote_access"]
    zone, host = f"maya12.{ending}", f"home.maya12.{ending}"
    assert row["origin"] == f"https://{host}"
    assert service_gateway.reservation_hostname("personal", row["reservation_id"]) == host
    assert host in service_gateway.render_caddyfile([], paused_hosts=[host])
    assert validate_zone_value(zone) == zone and is_managed_domain(zone)
    assert gate_rp_id(host) == zone
    if ending != "serve.auto.network":
        assert service_certificate._zone_kwargs_for_apex(zone) == {"zone": zone}


def test_the_page_offers_what_the_network_has_switched_on(network):
    assert own_name.state()["domains"] == list(own_name.DOMAINS)
    endings.switch(network.store, ("uni.lat", "taplink.net"), False, by_whom="test", reason="not yet", now=NOW)
    offered = own_name.state()["domains"]
    assert offered[0] == own_name.DOMAINS[0] and {e.partition(".")[2] for e in offered} == {"auto.network"}
    refused = own_name.check("maya12", "home.uni.lat")
    assert refused["state"] not in ("free", "available") and refused["address"] == "maya12.home.uni.lat"
