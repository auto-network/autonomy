"""Only the operator reads it, no answer is never a zero, and nothing about
anybody leaves this computer."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from starlette.responses import JSONResponse

from tools.dashboard.plugins.network_use.entrypoints import api
from tools.network import fleet_reachability

SIGNER = ("https://registry.example/", "org-1", object(), object())


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(api, "_kept", None)
    monkeypatch.setattr(api, "_lock", None)
    monkeypatch.setattr(api, "_certificates",
                        {"asked": None, "issued": [], "after": None, "complete": False})
    monkeypatch.setattr(api.api_auth, "require_global_api_authority", lambda request: None)
    monkeypatch.setattr(api, "_signer", lambda: SIGNER)
    monkeypatch.setattr(api, "_answers", lambda url: True)
    monkeypatch.setattr(api, "_name_server_answers", lambda server: True)
    monkeypatch.setattr(api, "_record_page", lambda after: [])


def ask() -> dict:
    return json.loads(asyncio.run(api.get_network_use(None)).body)


def answering(monkeypatch, status, body=None):
    def totals(url, org, key, cert, *, hours, timeout):
        assert (url, org) == SIGNER[:2] and hours > 0
        reply = httpx.Response(status, json=body or {}, request=httpx.Request("POST", url))
        reply.raise_for_status()
        return reply.json()
    monkeypatch.setattr(fleet_reachability, "network_totals", totals)


def test_nobody_but_the_operator(monkeypatch):
    monkeypatch.setattr(api.api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({}, status_code=403))
    monkeypatch.setattr(api, "_look", lambda: pytest.fail("asked for somebody else"))
    assert asyncio.run(api.get_network_use(None)).status_code == 403


def test_the_registrys_answer_becomes_the_page_and_is_kept_a_minute(monkeypatch):
    answering(monkeypatch, 200, {"now": int(time.time()), "rows": [], "joined": [], "addresses_new_7_days": 2})
    told = ask()
    assert told["state"] == "ok" and told["use"]["people_today"] == 0
    assert told["certificates"]["waiting_at_most"] == 2
    answering(monkeypatch, 500)
    assert ask() == told


@pytest.mark.parametrize("status, state", [
    (404, "not_operator"), (403, "refused"), (401, "refused"), (503, "unreachable")])
def test_no_answer_is_a_state_and_no_number(monkeypatch, status, state):
    answering(monkeypatch, status)
    told = ask()
    assert (told["state"], told["use"]) == (state, None)
    assert told["certificates"]["waiting_at_most"] is None


def test_a_network_that_doesnt_count_people_yet_says_so(monkeypatch):
    answering(monkeypatch, 200, {"now": int(time.time()), "rows": []})
    assert (ask()["state"], ask()["use"]) == ("older", None)


def test_without_a_key_the_registry_isnt_asked(monkeypatch):
    monkeypatch.setattr(api, "_signer", lambda: None)
    monkeypatch.setattr(fleet_reachability, "network_totals", lambda *a, **k: pytest.fail("asked"))
    told = ask()
    assert told["state"] == "signed_out"
    assert "The registry" not in [part["name"] for part in told["parts"]]


def test_a_part_that_doesnt_answer_is_named(monkeypatch):
    answering(monkeypatch, 404)
    monkeypatch.setattr(api, "_answers", lambda url: url != "https://registry.example/healthz")
    assert [p["name"] for p in ask()["parts"] if not p["answers"]] == ["The registry"]


def _certificate(number, issuer="Let's Encrypt"):
    return {"id": str(number), "dns_names": [f"x{number}.example"], "not_before": "2027-01-01T00:00:00Z",
            "issuer": {"friendly_name": issuer}}


def test_the_record_is_read_to_its_end_and_later_only_from_there(monkeypatch):
    asked = []
    pages = {None: [_certificate(1), _certificate(2, "Another")], "2": [_certificate(3)], "3": []}

    def page(after):
        asked.append(after)
        return pages[after]
    monkeypatch.setattr(api, "_record_page", page)
    issued, complete = api._issued()
    assert complete and [one["names"] for one in issued] == [["x1.example"], ["x3.example"]]
    api._issued()
    assert asked == [None, "2", "3"]                    # not again within the half hour
    api._certificates["asked"] -= api.CERTIFICATES_KEEP_S
    api._issued()
    assert asked == [None, "2", "3", "3"]


def test_a_record_that_stops_answering_is_not_complete(monkeypatch):
    def page(after):
        if after:
            raise OSError("429")
        return [_certificate(1)]
    monkeypatch.setattr(api, "_record_page", page)
    issued, complete = api._issued()
    assert len(issued) == 1 and not complete


def test_the_page_knows_every_part_by_its_name(monkeypatch):
    answering(monkeypatch, 404)
    page = (Path(api.__file__).parents[1] / "page.js").read_text()
    for part in ask()["parts"]:
        assert f"'{part['name']}'" in page


def test_a_part_that_cant_be_asked_is_said_as_unknown_and_the_page_stands(monkeypatch):
    def no_library(server):
        raise ModuleNotFoundError("dns")
    answering(monkeypatch, 200, {"now": int(time.time()), "rows": [], "joined": []})
    monkeypatch.setattr(api, "_name_server_answers", no_library)
    told = ask()
    assert told["state"] == "ok"
    assert [part["answers"] for part in told["parts"]] == [True, True, True, None, None]
