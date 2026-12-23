"""The landing record: who may do what, what still stops a change, and that a
hold is placed where code lands or not at all (auto-6l00j)."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, remote_api
from tools.graph import settings_ops
from tools.graph.schemas.landing import LANDING_REQUEST_REVISION, LANDING_REQUEST_SET_ID
from tools.graph.schemas.registry import validate_payload
from tools.disclosure.verdicts import rules_version
from tools.landing import record, routes

KINDS = api_auth.ApiPrincipalKind
KEY = "a" * 40 + "." + "b" * 64
COMMIT = {"sha": "c" * 40, "key": KEY, "title": "a change"}
CLEAR = {KEY: {"verdict": "clear", "rubric": rules_version()}}


def _session(name, org="autonomy"):
    return api_auth.ApiPrincipal(KINDS.ORG_SESSION, subject=name, org=org)


COOKIE = api_auth.ApiPrincipal(KINDS.OPERATOR_COOKIE)


@pytest.fixture
def store(monkeypatch, tmp_path):
    rows: dict[str, dict] = {}

    def upsert(set_id, revision, key, payload, *, org):
        validate_payload(set_id, revision, payload)
        if set_id == LANDING_REQUEST_SET_ID:
            rows[key] = json.loads(json.dumps(payload))

    monkeypatch.setattr(settings_ops, "upsert_by_key", upsert)
    monkeypatch.setattr(record, "read_all", lambda _org: json.loads(json.dumps(rows)))
    monkeypatch.setattr("tools.data_paths.DATA_ROOT", tmp_path)
    monkeypatch.setattr("tools.disclosure.verdicts.read", lambda keys, org: {k: CLEAR[k] for k in keys if k in CLEAR})
    return rows


@pytest.fixture
def web(store, monkeypatch):
    """The real routes on a machine: ``pub`` is its key, ``keeper`` who keeps
    the records, ``far`` what another machine answers."""
    state = SimpleNamespace(caller=_session("auto-author"), pub="home", keeper="home", sent=[],
                            reviewers=["auto-reader@Home", "auto-one@Home", "auto-two@Home"],
                            far=(200, {"id": "x"}, {"ok": True}), scope=None)
    monkeypatch.setattr(routes, "_local", lambda: (state.pub, {"home": "Home", "sjc": "SJC"}[state.pub]))
    monkeypatch.setattr(routes, "_home", lambda: {"machine_pub": state.keeper, "reviewers": state.reviewers}
                        if state.keeper else {})

    async def call_json(target, method, path, body=None, *, query="", acting_org=None, timeout=0):
        state.sent.append((target, method, path, body, query, acting_org))
        return state.far

    monkeypatch.setattr(remote_api, "call_json", call_json)

    class Identity:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})["api_principal"] = state.caller
                if state.scope is not None:
                    scope[remote_api.SCOPE_KEY] = state.scope
            await self.app(scope, receive, send)

    app = Starlette(routes=[
        Route("/api/landing", routes.api_landing_list, methods=["GET"]),
        Route("/api/landing", routes.api_landing_request, methods=["POST"]),
        Route("/api/landing/{request_id}/{action}", routes.api_landing_act, methods=["POST"]),
    ], middleware=[Middleware(Identity)])
    with TestClient(app) as client:
        def post(path, body, caller=None):
            if caller is not None:
                state.caller = caller
            reply = client.post("/api/landing" + path, json=body)
            return reply.status_code, reply.json()

        state.post, state.get = post, lambda: client.get("/api/landing?state=waiting").json()["requests"]
        yield state


def _ask(web, **change):
    return web.post("", {"repo": "autonomy", "commits": [COMMIT], **change}, _session("auto-author"))


def test_a_change_lands_only_with_a_review_tests_and_a_clear_check(web):
    status, item = _ask(web)
    assert status == 200 and item["author"] == "auto-author@Home"
    assert item["missing"] == ["No reviewer has cleared it", "No test result"]
    path = f"/{item['id']}"
    web.post(path + "/tested", {"passed": 9, "failed": 1})
    assert "auto-author@Home reported 1 failed tests" in web.get()[0]["missing"]
    web.post(path + "/tested", {"passed": 10, "failed": 0})
    _s, item = web.post(path + "/review", {"clear": True}, _session("auto-reader"))
    assert item["missing"] == []


def test_a_change_the_check_did_not_clear_does_not_land():
    base = {"holds": [], "reviews": [{"by": "r", "at": "", "clear": True, "note": ""}],
            "tests": [{"by": "a", "at": "", "passed": 1, "failed": 0, "note": ""}], "commits": [COMMIT]}
    assert record.missing(base, CLEAR, ["r"]) == []
    assert "not checked" in record.missing(base, {}, ["r"])[0]
    today = {"rubric": rules_version()}
    assert "stopped by the check" in record.missing(base, {KEY: {"verdict": "blocked", **today}}, ["r"])[0]
    assert "not checked" in record.missing(base, {KEY: {"verdict": "clear", "rubric": "older"}}, ["r"])[0]
    assert "not checked" in record.missing(base, {KEY: {"verdict": "clear", "needs_two": True, "readers": ["one"], **today}}, ["r"])[0]
    assert record.missing(base, {KEY: {"verdict": "blocked", "lifted": {"by": "r"}, **today}}, ["r"]) \
        == record.missing(base, {KEY: {"verdict": "clear", **today}}, ["r"])


def test_only_a_named_reviewer_or_the_operator_clears_it_and_anyone_stops_it(web):
    path = f"/{_ask(web)[1]['id']}"
    _s, item = web.post(path + "/review", {"clear": True}, _session("auto-started-by-the-author"))
    assert "No reviewer has cleared it" in item["missing"]
    _s, item = web.post(path + "/review", {"clear": True}, COOKIE)
    assert "No reviewer has cleared it" not in item["missing"]
    _s, item = web.post(path + "/review", {"clear": False, "text": "look here"}, _session("auto-anyone"))
    assert any("auto-anyone" in why for why in item["missing"])
    web.reviewers = []
    assert "none is named yet" in " ".join(
        record.missing({"commits": [COMMIT], "reviews": [{"by": "x", "clear": True, "note": ""}]}, CLEAR, []))


def test_nobodys_report_hides_anothers_failure(web):
    path = f"/{_ask(web)[1]['id']}"
    web.post(path + "/tested", {"passed": 5, "failed": 2}, _session("auto-coordinator"))
    _s, item = web.post(path + "/tested", {"passed": 9, "failed": 0}, _session("auto-author"))
    assert "auto-coordinator@Home reported 2 failed tests" in item["missing"]
    _s, item = web.post(path + "/tested", {"passed": 7, "failed": 0}, _session("auto-coordinator"))
    assert not any("tests" in why for why in item["missing"])


def test_its_author_cannot_review_it(web):
    _s, item = _ask(web)
    status, body = web.post(f"/{item['id']}/review", {"clear": True})
    assert status == 409 and "author" in body["error"]


def test_one_reviewer_who_did_not_clear_it_stops_it_until_they_do(web):
    path = f"/{_ask(web)[1]['id']}"
    web.post(path + "/review", {"clear": True}, _session("auto-one"))
    _s, item = web.post(path + "/review", {"clear": False, "text": "a real fault"}, _session("auto-two"))
    assert "auto-two@Home reviewed it and did not clear it: a real fault" in item["missing"]
    web.post(path + "/review", {"clear": True}, _session("auto-one"))
    assert any("auto-two" in why for why in web.get()[0]["missing"])
    _s, item = web.post(path + "/review", {"clear": True}, _session("auto-two"))
    assert not any("auto-two" in why for why in item["missing"])


def test_only_who_placed_a_hold_or_the_operator_lifts_it(web):
    path = f"/{_ask(web)[1]['id']}"
    _s, item = web.post(path + "/hold", {"text": "wait for the fix"}, _session("auto-holder"))
    assert item["missing"][0] == "On hold by auto-holder@Home: wait for the fix"
    status, body = web.post(path + "/lift", {}, _session("auto-author"))
    assert status == 409 and "auto-holder@Home or the operator" in body["error"]
    _s, item = web.post(path + "/lift", {}, COOKIE)
    assert not any("On hold" in why for why in item["missing"]) and item["holds"][0]["lifted_by"] == record.OPERATOR
    assert web.post(path + "/hold", {}, _session("auto-holder"))[0] == 409      # a hold says why


def test_the_same_commits_are_one_request_and_changed_ones_another(web, store):
    first = _ask(web)[1]["id"]
    assert _ask(web)[1]["id"] == first and len(store) == 1
    assert web.post("", {"repo": "autonomy", "commits": [COMMIT]}, _session("auto-other"))[0] == 409
    assert _ask(web, commits=[{**COMMIT, "sha": "d" * 40, "key": "e" * 40 + "." + "b" * 64}])[0] == 200
    assert len(store) == 2


def test_after_it_landed_a_hold_is_told_that_it_is_too_late(web, store):
    request_id = _ask(web)[1]["id"]
    with record.landing("autonomy", request_id) as item:
        item["landed"] = ["f" * 40]
    assert store[request_id]["state"] == "landed"
    status, body = web.post(f"/{request_id}/hold", {"text": "stop"}, _session("auto-holder"))
    assert status == 409 and "too late" in body["error"]


def test_a_landing_that_fails_leaves_it_waiting(web, store):
    request_id = _ask(web)[1]["id"]
    with pytest.raises(RuntimeError), record.landing("autonomy", request_id):
        raise RuntimeError("the merge failed")
    assert store[request_id]["state"] == "waiting"


def test_a_hold_waits_for_a_landing_under_way_and_never_slips_into_it(web, store):
    request_id, order = _ask(web)[1]["id"], []

    def hold():
        try:
            record.act("autonomy", "auto-holder@Home", request_id, "hold", {"text": "stop"})
            order.append("held")
        except record.Refused as exc:
            order.append(str(exc)[:8])

    with record.landing("autonomy", request_id) as item:
        other = threading.Thread(target=hold)
        other.start()
        other.join(0.3)
        assert order == []                      # it has no answer yet, so nobody believes it holds
        item["landed"] = ["f" * 40]
    other.join(5)
    assert order == ["too late"]


# ── between machines ────────────────────────────────────────────────────────


def test_another_machine_hands_the_call_over_with_who_it_proved(web, store):
    web.pub = "sjc"
    status, _body = web.post("/20261223T010000-cccccccccc/hold", {"text": "stop", "by": "the operator"},
                             _session("auto-holder"))
    [(target, method, _path, body, _query, acting_org)] = web.sent
    assert status == 200 and (target, method) == ((remote_api.FLEET, "home"), "POST")
    assert body == {"text": "stop", "by": "auto-holder@SJC"} and acting_org == "autonomy"
    assert store == {}


def test_a_hold_that_did_not_arrive_is_not_reported_as_placed(web):
    web.pub, web.far = "sjc", (None, None, {"ok": False, "refusal": "unreachable"})
    status, body = web.post("/20261223T010000-cccccccccc/hold", {"text": "stop"}, _session("auto-holder"))
    assert status == 502 and body["error"].startswith("NOT done")


def test_the_keeping_machine_believes_only_the_operators_own_machines(web):
    request_id = _ask(web)[1]["id"]
    hold = {"text": "stop", "by": "auto-holder@SJC"}
    web.scope = remote_api.RemoteCaller(remote_api.ORG, "xx", persona="p", org="autonomy")
    assert web.post(f"/{request_id}/hold", hold)[0] == 403
    web.scope = remote_api.RemoteCaller(remote_api.FLEET, "sjc", org="autonomy")
    assert web.post(f"/{request_id}/lift", {"by": record.OPERATOR})[0] == 403     # a session's call never speaks for them
    assert web.post(f"/{request_id}/hold", {"text": "stop"})[0] == 403
    status, item = web.post(f"/{request_id}/hold", hold)
    assert status == 200 and item["holds"][0]["by"] == "auto-holder@SJC"


@pytest.mark.parametrize("caller", [_session("auto-x", org="acme"), api_auth.ApiPrincipal(KINDS.ORG_SESSION, org="autonomy")])
def test_others_have_no_say(web, store, caller):
    assert web.post("", {"repo": "autonomy", "commits": [COMMIT]}, caller)[0] == 403 and store == {}


def test_with_no_machine_that_lands_code_nothing_is_recorded(web, store):
    web.keeper = None
    assert _ask(web)[0] == 503 and store == {}


def test_the_landing_machine_is_set_by_the_operators_authority_only(monkeypatch):
    import asyncio

    written, state = [], SimpleNamespace(branch=None, home={})
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda set_id, rev, key, payload, *, org: (
        validate_payload(set_id, rev, payload), written.append(payload)))
    monkeypatch.setattr(routes, "_local", lambda: ("home", "Home"))
    monkeypatch.setattr(routes, "_home", lambda: state.home)
    monkeypatch.setattr("agents.workspace_manager.moving_branch_followed", lambda: state.branch)

    def ask(principal, body):
        monkeypatch.setattr(api_auth, "principal_from_request", lambda _r: principal)

        async def raw():
            return json.dumps(body).encode()

        request = SimpleNamespace(body=raw, method="POST", url=SimpleNamespace(path="/api/landing/home"))
        return asyncio.run(routes.api_landing_home(request)).status_code

    names = {"reviewers": ["auto-reader@SJC"]}
    assert ask(_session("auto-x"), names) == 403
    assert ask(COOKIE, {"reviewers": ["no machine"]}) == 400 and ask(COOKIE, {}) == 400
    state.branch = "dev"
    assert ask(COOKIE, names) == 409
    state.branch, state.home = None, {"machine_pub": "another"}
    assert ask(COOKIE, names) == 409 and written == []
    state.home = {}
    assert ask(COOKIE, names) == 200 and written == [{"machine_pub": "home", "reviewers": ["auto-reader@SJC"]}]


def test_a_session_cannot_write_a_record_as_a_setting():
    with settings_ops.generic_write(), pytest.raises(settings_ops.ProtectedSettingError):
        settings_ops.add_setting(LANDING_REQUEST_SET_ID, LANDING_REQUEST_REVISION, "20261223T010000-cccccccccc", {},
                                 org="autonomy")
