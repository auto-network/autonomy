"""The home screen's data: the designs of all the operator's computers."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import pytest

from tools.dashboard import remote_api
from tools.dashboard.plugins.design_studio.entrypoints import home
from tools.dashboard.plugins.design_studio.tests.test_api import _operator, _org_session, _req

NOW = 1_798_502_400.0


def series(design_id="d1", **more):
    return {"design_id": design_id, "org": "autonomy", "latest_revision_id": f"{design_id}-r2", "title": design_id.upper(), "status": "pending",
            "kind": "design", "revision_count": 2, "latest_created_at": "2026-12-28 10:00:00", "creator_session_id": f"s-{design_id}",
            "creator_session_label": "", "form_factor": "both", "shared": False, "thumbnail_url": f"/t/{design_id}",
            "phone_url": f"/t/{design_id}?view=phone", **more}


@pytest.fixture
def desk(monkeypatch):
    """This computer: its designs and its session table. No other computer."""
    table = sqlite3.connect(":memory:", check_same_thread=False)
    table.row_factory = sqlite3.Row
    table.execute("CREATE TABLE tmux_sessions (tmux_name TEXT, label TEXT, state TEXT, attention TEXT, last_activity REAL, project TEXT, session_type TEXT)")
    designs: list[dict] = []
    monkeypatch.setattr("tools.dashboard.dao.dashboard_db.get_conn", lambda: table)
    monkeypatch.setattr(home.catalog, "_all_series", lambda: designs)
    monkeypatch.setattr(home, "_others", lambda: ([], {}))
    monkeypatch.setattr(home, "_kept", {})

    def session(name, state="ACTIVE", attention="idle", ago=0.0, label="A session", project="autonomy", kind="container"):
        table.execute("INSERT INTO tmux_sessions VALUES (?, ?, ?, ?, ?, ?, ?)", (name, label, state, attention, NOW - ago, project, kind))

    return designs, session


def ask(principal=None, query=b""):
    got = asyncio.run(home.get_home(_req(principal or _operator(), query_string=query)))
    return got.status_code, json.loads(got.body)


@pytest.mark.parametrize("state, attention, ago, live, working", [
    ("ACTIVE", "thinking", 5000, True, True), ("ACTIVE", "tool_running", 5000, True, True),
    ("ACTIVE", "idle", 300, True, True), ("ACTIVE", "idle", 1200, True, False), (None, "idle", 1200, True, False),
    ("ENDED", "thinking", 10, False, False), ("FAILED", "idle", 10, False, False)])
def test_who_is_at_work(desk, state, attention, ago, live, working):
    designs, session = desk
    designs.append(series())
    session("s-d1", state, attention, ago, "Lending desk")
    assert home.here(NOW)[0]["session"] == {"name": "s-d1", "label": "Lending desk", "live": live, "working": working}


def test_a_design_as_the_page_wants_it(desk):
    designs, _ = desk
    designs += [series(), series("d2", status="dismissed", kind="report", thumbnail_url="", phone_url="", org=None, creator_session_label="Said then"),
                series("d3", phone_url="", creator_session_id="s-d3@elsewhere")]
    first, second, third = home.here(NOW)
    assert first == {"design_id": "d1", "organization": "autonomy", "title": "D1", "kind": "design", "status": "active", "form_factor": "both",
                     "latest_revision_id": "d1-r2", "revision_count": 2, "latest_created_at": "2026-12-28T10:00:00Z", "shared": False, "machine": "",
                     "session": {"name": "s-d1", "label": "s-d1", "live": False, "working": False},
                     "picture": {"wide": "/t/d1", "phone": "/t/d1?view=phone"}}
    assert (second["status"], second["kind"], second["organization"], second["picture"]) == ("archived", "report", "personal", None)
    assert second["session"]["label"] == "Said then"
    assert third["picture"] == {"wide": "/t/d3", "phone": "/t/d3"} and third["session"]["name"] == "s-d3"


def test_the_designs_are_there_when_the_sessions_cannot_be_read(desk, monkeypatch):
    desk[0].append(series())
    monkeypatch.setattr(home, "_sessions", lambda names: 1 / 0)
    assert [d["design_id"] for d in home.here(NOW)] == ["d1"]


def test_more_sessions_than_one_question_holds(desk):
    designs, session = desk
    designs += [series(f"d{n}") for n in range(1100)]
    session("s-d1099", label="The last")
    assert home.here(NOW)[-1]["session"]["label"] == "The last"


def _others(monkeypatch, **answers):
    """Other computers by name: what each answers, or how it fails."""
    asked = []
    machines = [{"machine_pub": f"key-{name}", "label": name} for name in answers]

    async def call_json(target, method, path, **kwargs):
        name = target[1].removeprefix("key-")
        asked.append(name)
        answer = answers[name]
        if answer == "slow":
            await asyncio.sleep(30)
        return answer if isinstance(answer, tuple) else (200, {"designs": answer}, None)

    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(home, "_others", lambda: (machines, {"key-Attic": 1_798_500_000}))
    return asked


def _page(design_id, **more):
    return {"design_id": design_id, "status": "active", "latest_created_at": "2026-12-28T09:00:00Z", "picture": {"wide": "/t/x", "phone": "/t/x?view=phone"}, **more}


def test_the_designs_of_two_computers_each_once(desk, monkeypatch):
    desk[0].extend([series("both"), series("mine")])
    asked = _others(monkeypatch, **{"The Studio": [_page("theirs"), _page("both", latest_created_at="2026-12-28T11:00:00Z"), _page("mine")]})
    status, body = ask()
    found = {d["design_id"]: d for d in body["designs"]}
    assert status == 200 and sorted(found) == ["both", "mine", "theirs"] and body["offline"] == []
    assert found["both"]["machine"] == "The Studio" and found["mine"]["machine"] == ""        # the one with the newest version
    assert found["theirs"]["picture"] == {"wide": "/t/x?_machine=The%20Studio", "phone": "/t/x?view=phone&_machine=The%20Studio"}
    ask()
    assert asked == ["The Studio"]                      # opened twice, asked once
    ask(query=b"fresh=1")
    assert asked == ["The Studio"] * 2


def test_a_computer_that_does_not_answer_is_named_and_does_not_hold_up_the_page(desk, monkeypatch):
    desk[0].append(series())
    monkeypatch.setattr(home, "PEER_TIMEOUT_S", 0.1)
    _others(monkeypatch, Attic="slow", Cellar=(500, None, None), Shed=(None, None, {"refusal": "away"}), Studio=[_page("theirs")])
    began = time.monotonic()
    _, body = ask()
    assert time.monotonic() - began < 4
    assert sorted(d["design_id"] for d in body["designs"]) == ["d1", "theirs"]
    assert body["offline"] == [{"machine": "Attic", "last_seen_at": "2026-12-28T23:20:00Z", "outdated": False},
                               {"machine": "Cellar", "last_seen_at": None, "outdated": False},
                               {"machine": "Shed", "last_seen_at": None, "outdated": False}]


@pytest.mark.parametrize("answer", [(404, {"error": "not found"}, None), (403, {"error": "no"}, None),
                                    (None, None, {"refusal": remote_api.ROUTE_NOT_REMOTE}), (None, None, {"refusal": remote_api.SCOPE_REFUSED})])
def test_a_computer_whose_version_has_no_list_is_not_called_away(desk, monkeypatch, answer):
    desk[0].append(series())
    _others(monkeypatch, Attic=answer)
    _, body = ask()
    assert [d["design_id"] for d in body["designs"]] == ["d1"]
    assert body["offline"] == [{"machine": "Attic", "last_seen_at": "2026-12-28T23:20:00Z", "outdated": True}]


def test_what_was_put_away_on_one_computer_does_not_come_back():
    early, late = "2026-12-28T09:00:00Z", "2026-12-28T11:00:00Z"
    kept, away = _page("d", latest_created_at=early), _page("d", latest_created_at=early, status="archived")
    assert home.merge([[kept], [away]]) == home.merge([[away], [kept]]) == [away]
    newer = _page("d", latest_created_at=late)              # changed again after that: the newest change decides
    assert home.merge([[newer], [away]]) == home.merge([[away], [newer]]) == [newer]


def test_a_session_sees_its_own_organizations_designs_and_nothing_of_others(desk, monkeypatch):
    designs, session = desk
    designs += [series(), series("d2", creator_session_id="terminal", creator_session_label="Private words"),
                series("d3", creator_session_id="gone", creator_session_label="Private words"),
                series("theirs", org="anchore"), series("nobodys", org=None)]
    session("s-d1", label="Lending desk")
    session("terminal", label="Private words", kind="host")
    session("s-theirs", label="Private words", project="anchore")
    asked = _others(monkeypatch, Attic=[_page("elsewhere")], Cellar="slow")
    status, body = ask(_org_session("autonomy"))
    assert status == 200 and [d["design_id"] for d in body["designs"]] == ["d1", "d2", "d3"]
    assert [d["session"]["label"] for d in body["designs"]] == ["Lending desk", "", ""]
    assert asked == [] and body["offline"] == []            # the other computers are not even named
    said = json.dumps(body)
    assert not any(word in said for word in ("Private words", "terminal", "gone", "anchore", "Attic", "Cellar"))
    assert [d["design_id"] for d in ask(_org_session("anchore"))[1]["designs"]] == ["theirs"]


def test_a_session_is_not_told_of_another_persons_session(desk, monkeypatch):
    designs, session = desk
    designs.append(series())
    session("s-d1", label="Private words")
    monkeypatch.setattr(home.session_visibility, "of_another_person", lambda reader, row: True)
    assert "Private words" not in json.dumps(ask(_org_session("autonomy"))[1])


def test_who_is_neither_the_operator_nor_a_session_gets_nothing(desk):
    from tools.dashboard import api_auth

    for kind in (api_auth.ApiPrincipalKind.COMPATIBILITY, api_auth.ApiPrincipalKind.MCP_SERVICE, api_auth.ApiPrincipalKind.EXTERNAL_SERVICE):
        assert ask(api_auth.ApiPrincipal(kind, subject="x"))[0] == 403
    assert asyncio.run(home.get_home_local(_req(_org_session("autonomy")))).status_code == 403


def test_the_page_and_its_routes_are_the_plugins():
    from tools.dashboard.plugins.design_studio.entrypoints import routes

    paths = [route.path for route in routes]
    assert "/api/design-studio/home" in paths and "/api/design-studio/designs" in paths
    assert getattr(home.get_home, "__wrapped__", None) is None          # asked here only; the others answer /home/local
