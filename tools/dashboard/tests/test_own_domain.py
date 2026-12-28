"""A domain of one's own for the dashboard, against the registry's own code."""

import pytest

from tools.dashboard import own_domain, remote_access
from tools.dashboard.tests.test_own_name import LOCAL, MAYA, api, network, publish  # noqa: F401
from tools.dashboard.tests.test_remote_access_publish import remote_api  # noqa: F401
from tools.network.registry import dns_lookup, relay

DOMAIN = "maya.home.example.com"


@pytest.fixture
def dns(monkeypatch, api):  # noqa: F811
    """The DNS as the registry sees it, and the page's way to ask."""
    from starlette.routing import Route

    from tools.dashboard import network_routes
    there = {}
    monkeypatch.setattr(dns_lookup, "delegation_ns", lambda zone, **_k: there.get(zone, []))
    monkeypatch.setattr(own_domain, "_person", lambda: MAYA)
    api.app.router.routes.append(Route("/api/network/remote-access/own-domain",
                                       network_routes.post_remote_access_own_domain, methods=["POST"]))
    return there


def look(api, domain=DOMAIN):  # noqa: F811
    return api.client.post("/api/network/remote-access/own-domain", headers=LOCAL, json={"domain": domain})


def test_the_records_are_the_ones_the_registry_looks_for(api, dns):  # noqa: F811
    said = look(api).json()
    assert [r["value"] for r in said["records"]] == list(relay.zone_token_names(MAYA))
    assert {(r["type"], r["name"]) for r in said["records"]} == {("NS", DOMAIN)}
    assert said["state"] == "waiting"


def test_found_the_address_stands_under_it_and_stays(api, dns):  # noqa: F811
    dns[DOMAIN] = [r["value"] for r in look(api).json()["records"]]
    assert look(api).json()["state"] == "found"
    row = publish(api, own_domain=DOMAIN).json()["remote_access"]
    assert row["origin"] == f"https://home.{DOMAIN}"
    assert publish(api).json()["remote_access"]["origin"] == f"https://home.{DOMAIN}"


def test_what_one_has_is_never_claimed_again(api, dns, network):  # noqa: F811
    dns[DOMAIN] = list(relay.zone_token_names(MAYA))
    assert look(api).json()["state"] == "found"
    asked = network.asked
    dns.clear()                                          # the DNS doesn't answer just then
    assert look(api).json()["state"] == "found"
    assert publish(api, own_domain=DOMAIN).status_code == 200
    assert network.asked == asked and network.store.get_serve_zone(DOMAIN)["state"] == "active"


def test_after_another_way_in_the_address_under_it_comes_back(api, dns):  # noqa: F811
    dns[DOMAIN] = list(relay.zone_token_names(MAYA))
    publish(api, own_domain=DOMAIN)
    assert api.client.post("/api/network/remote-access/publish", headers=LOCAL, json={"mode": "local"}).status_code == 200
    assert publish(api).json()["remote_access"]["origin"] == f"https://home.{DOMAIN}"


def test_before_the_records_are_there_nothing_is_published(api, dns):  # noqa: F811
    refused = publish(api, own_domain=DOMAIN)
    assert refused.status_code == 409 and refused.json()["error"] == "zone_unverified"
    assert remote_access.current() is None


def test_somebody_elses_records_and_half_of_ones_own_are_not_enough(api, dns):  # noqa: F811
    dns[DOMAIN] = list(relay.zone_token_names("0" * 8 + "-0000-5000-8000-" + "0" * 12))
    assert look(api).json()["state"] == "waiting"
    dns[DOMAIN] = [relay.zone_token_names(MAYA)[0], "ns1.example.net"]
    assert look(api).json()["state"] == "waiting"


def test_nothing_goes_out_before_the_yes(api, dns, network):  # noqa: F811
    network.choice = {"registry": False, "choice": None, "bound": False}
    said = look(api).json()
    assert said["state"] == "not_asked" and len(said["records"]) == 2 and network.asked == 0


@pytest.mark.parametrize("domain", ["example.com", "maya.home.auto.network", "a b.example.com", "", None, 7])
def test_what_cannot_be_ones_own_is_said(api, dns, network, domain):  # noqa: F811
    assert look(api, domain).status_code == 400 and network.asked == 0


def test_a_name_and_an_own_domain_exclude_each_other(api, dns):  # noqa: F811
    assert publish(api, own_domain=DOMAIN, name="maya-chen").status_code == 400
    assert api.client.post("/api/network/remote-access/publish", headers=LOCAL,
                           json={"mode": "local", "own_domain": DOMAIN}).status_code == 400
