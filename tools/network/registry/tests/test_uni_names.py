"""Names under our ten words and three domains: a name directly under a domain is
given to nobody, and what stands there today goes on as it is."""

from __future__ import annotations

import pytest

from tools.graph.schemas.serve_zone import validate_zone_value
from tools.network.registry import admin, domains, endings, names, relay
from tools.network.registry.store import RegistryStore
from tools.network.registry.dns_server import DnsService

from .test_dns01_ops import _ctrl
from .test_dns_responder import RELAY_IP, ask
from .test_names import CAPS, TICKET, ben, maya, publish  # noqa: F401
from .test_serve_zones import _state

HOME, HOST = "home.uni.lat", "host.uni.lat"


def _all_on(store):
    endings.switch(store, domains.ROOT_DOMAINS, True, by_whom="test", reason="they lead here", now=1)


@pytest.fixture
def words(app):
    _all_on(app.state.store)


def name(ws, op, name, under=None, **more):
    return _ctrl(ws, f"serve.name.{op}", {"name": name, **({"under": under} if under else {}), **more})


@pytest.mark.usefixtures("words")
def test_a_free_name_under_a_word_is_a_whole_address(app, maya, ben):
    with maya.connected() as mine, ben.connected() as his:
        got = name(mine, "claim", "maya12", HOME)
        assert (got["free"], got["mine"], got["mine_under"], got["zone"]) == (
            True, "maya12", HOME, "maya12.home.uni.lat")
        zone = got["zone"]
        assert _ctrl(mine, "serve.zone.claim", {"zone": zone, "binding_kind": "registry"})["ok"]
        assert publish(mine, zone)["ok"]
        assert not publish(his, zone, "other")["ok"]
        assert name(his, "claim", "maya12", HOME)["why"] == "taken"
        assert name(his, "claim", "mayal2", HOME)["why"] == "lookalike"
        # The same name under another word, and under the first domain, is another's.
        assert name(his, "claim", "maya12", HOST)["free"] is True
    assert app.state.store.active_serve_zones() == {
        "maya12.home.uni.lat": maya.org, "maya12.host.uni.lat": ben.org}


@pytest.mark.usefixtures("words")
def test_one_under_each_domain_not_under_each_word(maya):
    with maya.connected() as mine:
        assert name(mine, "claim", "maya12")["free"] is True
        assert name(mine, "claim", "maya12", HOME)["free"] is True
        assert name(mine, "claim", "maya12", HOST)["why"] == "have_one"
        assert name(mine, "claim", "other1")["why"] == "have_one"
        assert [name(mine, "check", "maya12", u)["mine_under"] for u in (None, HOME, HOST)] == [
            domains.BASE_DOMAIN, HOME, HOME]


def test_the_same_ten_words_under_all_three_domains():
    assert len(domains.NAME_DOMAINS) == len(set(domains.NAME_DOMAINS)) == 30
    assert domains.NAME_DOMAINS[0] == domains.BASE_DOMAIN == "serve.auto.network"
    assert set(domains.NAME_DOMAINS) == {
        f"{word}.{root}" for root in ("auto.network", "uni.lat", "taplink.net")
        for word in "home serve host hub base run build make live share".split()}


@pytest.mark.usefixtures("words")
@pytest.mark.parametrize("ending", [e for e in domains.NAME_DOMAINS if e.partition(".")[2] != "uni.lat"
                                    and e != domains.BASE_DOMAIN])
def test_a_name_under_the_other_two_domains_too(app, maya, ben, ending):
    with maya.connected() as mine, ben.connected() as his:
        zone = name(mine, "claim", "maya12", ending)["zone"]
        assert zone == f"maya12.{ending}" and publish(mine, zone)["ok"]
        assert name(his, "claim", "maya12", ending)["why"] == "taken"
        # One for each domain: under auto.network serve counts as well.
        other = ("serve." if not ending.startswith("serve.") else "home.") + domains.root_of(ending)
        assert name(mine, "claim", "robin12", other)["why"] == "have_one"
        assert name(mine, "claim", "maya12", HOME)["free"] is True


def test_what_stands_at_the_two_domains_beside_the_words_is_not_ours_to_answer(app):
    """An organization keeps its own domain at taplink.net, and the website, the
    mail and the relay stay with the name servers they have."""
    assert validate_zone_value("autonomy.taplink.net") == "autonomy.taplink.net"
    state = _state(domains.PLATFORM_ZONES, {})
    for elsewhere in ("taplink.net", "api.taplink.net", "auto.network", "relay.auto.network", "mail.auto.network"):
        assert ask(state, elsewhere, "A")["rcode"] == 5
    for ending in ("home.auto.network", "live.taplink.net"):
        assert ask(state, f"home.maya12.{ending}", "A")["answers"][0][3] == RELAY_IP
        assert {a[3] for a in ask(state, ending, "NS")["answers"]} == {
            "ns1.auto.network.", "ns2.auto.network."}
        assert "v=spf1 -all" in str(ask(state, ending, "TXT")["answers"])


@pytest.mark.parametrize("under", ["uni.lat", "bank.uni.lat", "auto.network", "relay.auto.network", "taplink.net",
                                   "autonomy.taplink.net", "", None, 7,
                                   "maya12.home.uni.lat", "HOME.uni.lat"])
def test_nothing_is_given_directly_under_the_domain_or_under_other_words(app, maya, under):
    with maya.connected() as mine:
        assert _ctrl(mine, "serve.name.claim", {"name": "maya12", "under": under})["ok"] is False
    assert app.state.store.names_given() == []


@pytest.mark.parametrize("zone", ["maya12.uni.lat", "home.uni.lat", "uni.lat", "a.maya12.home.uni.lat",
                                  "home.auto.network", "maya.auto.network", "home.taplink.net", "a.maya12.live.taplink.net"])
def test_nobody_brings_such_a_domain_along_as_their_own(client, maya, zone):
    with maya.connected() as mine:
        for kind in ("registry", "ns-token", "parent-txt"):
            assert _ctrl(mine, "serve.zone.claim", {"zone": zone, "binding_kind": kind})["ok"] is False
    with pytest.raises(Exception):
        validate_zone_value(zone)
    assert not domains.is_managed_domain(zone)


@pytest.mark.parametrize("wanted,why", [
    ("billing", "reserved"), ("bi11ing", "reserved"), ("paypa1", "reserved"),
    ("web-mail", "reserved"), ("taxoffice", "reserved"), ("autonomy-help", "reserved"),
    ("maya", "too_short"), ("student", None), ("garden", None), ("jeremy", None),
])
def test_what_would_be_taken_for_something_else_is_reserved(wanted, why):
    assert names.own_rule(wanted, HOME) == why


def test_the_list_counts_everywhere_but_under_the_first_ending():
    for ending in domains.NAME_DOMAINS[1:]:
        assert names.own_rule("microsoft", ending) == "reserved"
    assert names.own_rule("microsoft") is None


def test_the_list_is_well_formed_and_nothing_stands_twice():
    text = names.Path(names.__file__).with_name("reserved_names.txt").read_text()
    words = [w for line in text.splitlines() for w in line.partition("#")[0].split()]
    assert len(words) == len(set(words)) > 500
    assert all(names._NAME.fullmatch(word) for word in words)


@pytest.mark.usefixtures("words")
def test_an_unfinished_set_ups_name_comes_back_and_only_its_own_page_ends(app, maya, ben):
    with maya.connected() as old:
        zone = name(old, "claim", "maya12", HOME)["zone"]
        assert publish(old, zone)["ok"]
        assert name(old, "give-back", "maya12", HOME, ticket=TICKET)["given_back"] is True
        assert app.state.store.get_host_ownership(relay.zone_reservation_id(zone, "dashboard")) is None
    with ben.connected() as new:
        assert name(new, "claim", "maya12", HOME)["why"] == "taken"
        assert name(new, "claim", "maya12", HOME, ticket=TICKET)["free"] is True


@pytest.mark.usefixtures("words")
def test_giving_one_name_back_leaves_the_page_under_the_other(app, maya):
    with maya.connected() as mine:
        first = name(mine, "claim", "maya12")["zone"]
        name(mine, "claim", "maya12", HOME)
        assert publish(mine, first)["ok"]
        assert name(mine, "give-back", "maya12", HOME, ticket=TICKET)["given_back"] is True
        assert app.state.store.get_host_ownership(relay.zone_reservation_id(first, "dashboard"))


def test_the_name_servers_answer_for_the_whole_domain(app):
    state = _state([*domains.PLATFORM_ZONES, "maya12.home.uni.lat"],
                   {"_acme-challenge.maya12.home.uni.lat.": ["proof"]})
    for host in ("uni.lat", "home.uni.lat", "dashboard.maya12.home.uni.lat"):
        assert ask(state, host, "A")["answers"][0][3] == RELAY_IP
    assert {a[3] for a in ask(state, "uni.lat", "NS")["answers"]} == {
        "ns1.auto.network.", "ns2.auto.network."}
    below = ask(state, "home.uni.lat", "NS")
    assert below["rcode"] == 0 and below["answers"] == []
    assert "proof" in str(ask(state, "_acme-challenge.maya12.home.uni.lat", "TXT")["answers"])
    # It sends no mail, and says so.
    assert "v=spf1 -all" in str(ask(state, "uni.lat", "TXT")["answers"])
    assert "p=reject" in str(ask(state, "_dmarc.uni.lat", "TXT")["answers"])
    assert ask(state, "uni.lat", "AAAA")["answers"] == []
    from tools.network.registry.tests import test_dns_differential as strict
    for host in ("uni.lat", "home.uni.lat", "maya12.home.uni.lat"):
        [none] = strict.ask(state, host, "MX").answer
        assert [(mx.preference, str(mx.exchange)) for mx in none] == [(0, ".")]
    assert strict.ask(state, "maya12.serve.auto.network", "MX").answer == []


def test_all_are_answered_before_the_registry_was_ever_reached():
    service = DnsService(relay_ip=RELAY_IP, node_id="n1", registry_url="http://127.0.0.1:1")
    assert service.state.zones() == domains.PLATFORM_ZONES


def test_the_administrator_gives_out_the_same_kind_and_no_other(app, maya):
    store = app.state.store
    assert domains.reserve_domain(store, "firstorg.host.uni.lat", maya.org, now=1)["state"] == "active"
    for wrong in ("firstorg.uni.lat", "a.b.host.uni.lat"):
        with pytest.raises(ValueError):
            domains.reserve_domain(store, wrong, maya.org, now=1)


# ------------------------------------------------- which endings are given out

def test_an_ending_is_offered_and_given_out_only_once_it_is_on(app, maya, ben):
    store = app.state.store
    with maya.connected() as mine, ben.connected() as his:
        assert name(mine, "check", "maya12")["endings"] == [domains.BASE_DOMAIN]
        for op in ("check", "claim"):
            refused = name(mine, op, "maya12", HOME)
            assert (refused["ok"], refused["error"]) == (False, "bad-request")
        assert store.get_serve_zone("maya12." + HOME) is None
        endings.switch(store, [HOME], True, by_whom="Ben", reason="tried", now=1)
        got = name(mine, "claim", "maya12", HOME)
        assert got["free"] is True and got["endings"] == [domains.BASE_DOMAIN, HOME]
        # Off again: nobody new, and whoever has a name there keeps it.
        endings.switch(store, ["uni.lat"], False, by_whom="Ben", reason="a break", now=2)
        kept = name(mine, "check", "maya12", HOME)
        assert (kept["mine_under"], kept["endings"]) == (HOME, [domains.BASE_DOMAIN, HOME])
        assert name(his, "check", "benjam")["endings"] == [domains.BASE_DOMAIN]
        assert _ctrl(mine, "serve.zone.claim", {"zone": "maya12." + HOME, "binding_kind": "registry"})["ok"]
        assert publish(mine, "maya12." + HOME)["ok"]
        assert name(his, "claim", "benjam", HOME)["error"] == "bad-request"


def test_the_administrator_switches_a_word_or_a_whole_domain(tmp_path, capsys):
    path = tmp_path / "registry.db"
    RegistryStore(str(path)).close()

    def run(*args):
        code = admin.main(["--db", str(path), "endings", *args])
        return code, capsys.readouterr()
    who = ("--by", "Maya", "--why", "an address opened")
    assert run("show")[1].out == '{"names_are_given_under": ["serve.auto.network"]}\n'
    assert run("on", "uni.lat", "home.auto.network", *who)[0] == 0
    store = RegistryStore(str(path))
    assert set(endings.given_out(store)) == {
        domains.BASE_DOMAIN, "home.auto.network", *domains.words_of("uni.lat")}
    assert endings.given_out(store)[0] == domains.BASE_DOMAIN
    for wrong in (("on", "uni.lat"), ("off", domains.BASE_DOMAIN), ("on", "shop.uni.lat"),
                  ("on", "example.com"), ("off", "taplink.net")):
        assert run(*wrong, *who)[0] == 2
    assert run("off", "auto.network", *who)[0] == 0
    assert endings.given_out(store) == (domains.BASE_DOMAIN, *domains.words_of("uni.lat"))
    store.close()
