"""The ring around a card's dot: agent-test's own reports light the card of
the session that runs them, and it goes out when the run ends or goes silent."""
import asyncio
import dataclasses

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, live_runs, live_sources, remote_api
from tools.dashboard.plugins.summary import asks, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.dashboard.plugins.testing.entrypoints import api as testing_api

OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")


@pytest.fixture(autouse=True)
def empty(monkeypatch):
    monkeypatch.setattr(live_runs, "_RUNS", {})
    monkeypatch.setattr(runtime, "LIVE_CARDS_S", 0)


def test_a_run_shows_until_it_ends_or_goes_silent():
    live_runs.report("s1", "r1", "tests", now=100)
    live_runs.report("s1", "r1", "tests", done=3, total=12, now=101)
    assert live_runs.current(now=102) == {"s1": {"kind": "tests", "done": 3, "total": 12}}
    assert live_runs.current(now=101 + live_runs.SILENT_S + 1) == {}
    live_runs.report("s1", "r2", "tests", done=1, total=2, now=103)     # the newest run is the one shown
    live_runs.report("s1", "r1", "tests", done=4, total=12, now=104)
    assert live_runs.current(now=104)["s1"]["total"] == 2
    live_runs.ended("s1", "r2")
    assert live_runs.current(now=104)["s1"]["total"] == 12
    live_runs.report("s2", "r9", "tests", now=500)                      # silent runs are dropped, not kept
    assert set(live_runs._RUNS) == {("s2", "r9")}


def test_agent_tests_report_is_kept_only_for_the_session_that_sent_it(monkeypatch):
    who = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s1", org="autonomy")
    monkeypatch.setattr(testing_api, "_scope", lambda request: ("autonomy", None))
    monkeypatch.setattr(testing_api, "principal_from_request", lambda request: who)
    c = TestClient(Starlette(routes=testing_api.routes))

    def send(session, **kw):
        r = c.post("/api/plugins/testing/telemetry", json={"action": "progress", "session": session, "run_id": "r1", **kw})
        assert r.status_code == 200, r.text
    send("s1", completed=5, total=20, percent=25, status="running")
    send("s2", completed=1, total=2, percent=50, status="running")      # claims another session's name
    assert live_runs.current() == {"s1": {"kind": "tests", "done": 5, "total": 20}}
    send("s1", completed=0, total=0, percent=0, status="idle")
    assert live_runs.current() == {}


@pytest.fixture
def page(monkeypatch):
    e = Env()
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(live_sources, "reader", live_sources.Reader())
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: OPERATOR)
    monkeypatch.setattr(remote_api, "resolve", lambda name: {"beta": (remote_api.FLEET, "pub-b"),
                                                             "member": (remote_api.ORG, "x")}.get(name, ("unknown", name)))
    for src in live_sources._SOURCES:                # every ask reads anew
        monkeypatch.setitem(live_sources._SOURCES, src, dataclasses.replace(live_sources._SOURCES[src], cache_s=0))
    for q in ("q1", "q2"):
        e.submit(dict(GOOD, id=q))
    e.svc.tick("autonomy")
    e.live = lambda: TestClient(Starlette(routes=api.routes)).get("/api/summary/live").json()
    e.rings = lambda: {k: (v["kind"], v["done"], v["total"]) for k, v in e.live()["cards"].items()}
    return e


def test_only_a_working_card_lights_and_only_the_one_last_reported_on(page, monkeypatch):
    live_runs.report("s1", "r", "tests", done=1, total=4)
    assert page.live() == {"cards": {}, "working": 0}                   # a question is not work
    for q in ("q1", "q2"):
        page.svc.answer("autonomy", f"s1@tag:{q}", "coord", "", "op")
    assert page.rings() == {}                                           # nor is an answer nobody has begun
    page.svc.progress("autonomy", "s1@tag:q2", step=1)
    monkeypatch.setattr(asks, "now_iso", lambda: "2099-01-01T00:00:00Z")
    page.svc.progress("autonomy", "s1@tag:q1", step=1)
    assert page.rings() == {"s1@tag:q1": ("tests", 1, 4)}
    page.svc.progress("autonomy", "s1@tag:q1", done=True)
    assert set(page.rings()) == {"s1@tag:q2"}
    live_runs.ended("s1", "r")
    assert page.rings() == {}


def test_a_card_can_name_its_source_and_says_what_it_reads(page, monkeypatch):
    rows = {("autonomy", "lean.proof", "p1"): {"payload": {"p": {"done": 12, "goals": 40}}, "updated_at": ""}}
    rows[("autonomy", "lean.proof", "p1")]["updated_at"] = asks.now_iso()
    from tools.graph import settings_ops
    from tools.graph.schemas import registry
    monkeypatch.setattr(registry, "declared_home", lambda s: "organization")
    monkeypatch.setattr(registry, "declared_vault_tier", lambda s: None)
    monkeypatch.setattr(settings_ops, "read_set_key", lambda s, k, org, peers: rows.get((org, s, k)))
    for q in ("q1", "q2"):
        page.svc.answer("autonomy", f"s1@tag:{q}", "coord", "", "op")
    out = page.svc.progress("autonomy", "s1@tag:q1", step=1, live="setting=lean.proof/p1:p.done/p.goals")
    assert (out["live"]["reads"]["done"], out["live"]["reads"]["total"]) == (12, 40) and "live_from" not in out["work"]
    page.svc.progress("autonomy", "s1@tag:q2", step=1)
    live_runs.report("s1", "r", "tests", done=1, total=4)
    assert page.rings() == {"s1@tag:q1": ("work", 12, 40), "s1@tag:q2": ("tests", 1, 4)}
    card = asks.page_ask(page.store.get("autonomy", "s1@tag:q1"), "k")
    assert "live_from" not in card["answer"]["work"]
    out = page.svc.progress("autonomy", "s1@tag:q2", step=1, live="setting=lean.proof/p1:p.finished/p.goals")
    assert "p.finished is not a number" in out["live"]["problem"]               # the one who named it is told
    assert page.rings()["s1@tag:q1"] == ("work", 12, 40)                        # and nobody else pays for it
    page.svc.progress("autonomy", "s1@tag:q1", live="none")
    page.svc.progress("autonomy", "s1@tag:q2", live="none")
    assert page.rings() == {}
    out = page.svc.progress("autonomy", "s1@tag:q1", live="magic=1")
    assert "no live source" in out["live"]["problem"] and out["work"]["state"] == "working"


@pytest.mark.parametrize("answers,lit", [(True, True), (False, False)])
def test_a_session_on_another_machine_is_read_there(page, monkeypatch, answers, lit):
    page.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    page.svc.progress("autonomy", "s1@tag:q1", step=1)
    row = page.store.get("autonomy", "s1@tag:q1")
    page.store.write("autonomy", "s1@tag:q1", dict(row, session_ref="s1@beta"))
    live_runs.report("s1", "r", "tests", done=9, total=10)              # a same-named session here is not it
    assert runtime.live_here() == {}

    async def call_json(target, method, path, timeout=0):
        assert (target, path) == ((remote_api.FLEET, "pub-b"), "/api/summary/live/local")
        if not answers:
            raise OSError("unreachable")
        ring = {"kind": "tests", "done": 2, "total": 8, "label": "Running tests"}
        return 200, {"cards": {"s1@tag:q1": ring, "s1@tag:q2": ring}}, {}     # it may speak only for its own card
    monkeypatch.setattr(remote_api, "call_json", call_json)
    assert page.rings() == ({"s1@tag:q1": ("tests", 2, 8)} if lit else {})


def test_the_local_route_is_open_to_the_fleet_and_closed_to_org_members():
    rule = remote_api.rule_of(api.get_live_local)
    assert rule is not None and rule.kinds == (remote_api.FLEET,)
    member = remote_api.RemoteCaller(kind=remote_api.ORG, machine_pub="other", persona="p", org="autonomy")
    assert asyncio.run(remote_api.enforce(rule, None, member)).status_code == 403


def test_card_lookup_is_not_repeated_on_every_poll(page, monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "LIVE_CARDS_S", 60)
    monkeypatch.setattr(runtime, "_LIVE_CARDS", (float("-inf"), []))
    monkeypatch.setattr(runtime, "live_cards", lambda: calls.append(1) or [])
    for _ in range(4):
        page.live()
    assert len(calls) == 1
