"""The Network screen's server side: which relay an organization uses and what
that relay answers about its use, asked as this machine's member."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from tools.dashboard import network_routes, org_membership_routes
from tools.network.registry import usage_read
from tools.network.registry.membership_read import MembershipReadError

ORG = "11111111-1111-4111-8111-111111111111"
BINDING = {"registry_url": "https://relay.garden.example", "org_uuid": ORG}
ANSWER = {"today": 86400, "counted_since": 0, "granted": False, "rate_bytes": 8388608,
          "days": [{"day": 86400, "page": 1, "link": 2, "machine": 3}]}


@pytest.fixture
def ask(monkeypatch):
    calls = []
    world = SimpleNamespace(binding=BINDING, signer=("key", "cert", {"v": 1}), reply=ANSWER,
                            refusal=None, calls=calls)

    def read(url, org_uuid, key, cert, *, proof, days, timeout):
        calls.append((url, org_uuid, key, cert, proof, days))
        if isinstance(world.reply, Exception):
            raise world.reply
        return world.reply

    monkeypatch.setattr(usage_read, "read_usage", read)
    monkeypatch.setattr(network_routes, "_first_member", lambda _set, _slug: (
        None if world.binding is None else SimpleNamespace(payload=world.binding)))
    monkeypatch.setattr(network_routes, "_membership_read_signer", lambda _slug: world.signer)
    monkeypatch.setattr(org_membership_routes.api_auth, "require_global_api_authority",
                        lambda _request: world.refusal)
    client = TestClient(Starlette(routes=org_membership_routes.ROUTES))
    world.get = lambda query="": client.get(f"/api/orgs/garden/network-usage{query}")
    return world


def test_the_relays_answer_is_passed_on_with_its_name(ask):
    assert ask.get("?days=7").json() == {
        "state": "ok", "relay": "relay.garden.example", "usage": ANSWER}
    assert ask.calls == [(BINDING["registry_url"], ORG, "key", "cert", {"v": 1}, 7)]


@pytest.mark.parametrize("reply, state", [
    (None, "unknown"), (MembershipReadError(0, "unreachable"), "unreachable"),
    (MembershipReadError(404, "unknown org binding"), "refused")])
def test_a_relay_that_gives_no_numbers_is_still_named_and_never_zero(ask, reply, state):
    ask.reply = reply
    assert ask.get().json() == {"state": state, "relay": "relay.garden.example", "usage": None}


def test_without_a_relay_or_a_way_to_sign_nothing_is_asked(ask):
    ask.signer = None
    assert ask.get().json()["state"] == "unsigned"
    ask.binding = None
    assert ask.get().json() == {"state": "none", "relay": None, "usage": None}
    assert ask.calls == []


@pytest.mark.parametrize("days", ["0", "401", "x"])
def test_a_senseless_number_of_days_is_refused(ask, days):
    assert ask.get(f"?days={days}").status_code == 400 and ask.calls == []


def test_only_the_operator_asks(ask):
    ask.refusal = JSONResponse({"error": "no"}, status_code=403)
    assert ask.get().status_code == 403 and ask.calls == []
