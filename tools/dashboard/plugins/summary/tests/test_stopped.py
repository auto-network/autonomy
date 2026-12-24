"""The front page names the sessions that stopped at work, until they run again or are put away."""
import json
import time

import pytest

from tools.dashboard import session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.summary import runtime, seen
from tools.dashboard.plugins.summary.tests.test_quiet import patient, web  # noqa: F401
from tools.dashboard.plugins.summary.tests.test_setup_left import page  # noqa: F401
from tools.dashboard.tests.test_liveness_sweep import db  # noqa: F401


@pytest.fixture
def here(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "machine_label", lambda: "Here")
    monkeypatch.setattr(runtime, "_SEEN", seen.SeenBook(seen.MemorySeenStore()))
    monkeypatch.setattr(session_presence, "session_org", lambda r: r["project"] if r["project"] != "own" else None)

    def put(name, org="acorn", state="ENDED", ago=60, restart=True, label="Sorting the shed"):
        if not dashboard_db.session_exists(name):
            dashboard_db.insert_session(tmux_name=name, session_type="container", project=org)
        dashboard_db.get_conn().execute("UPDATE tmux_sessions SET state=?, label=?, stopped=? WHERE tmux_name=?",
                                        (state, label, json.dumps({"at": time.time() - ago, "restart": restart}), name))
        dashboard_db.get_conn().commit()
    put.now = lambda org="acorn": runtime.stopped_sessions(org, runtime.seen_book().all())
    return put


def test_each_in_its_own_organization_newest_first(here):
    here("auto-1", ago=90)
    here("auto-2", ago=10, restart=False, label="auto-2")
    here("auto-3", org="own", label="")
    dashboard_db.insert_session(tmux_name="auto-4", session_type="container", project="acorn")
    assert [(x["ref"], x["title"], x["restart"], x["state"]) for x in here.now()] == [("auto-2@Here", "", False, "stopped"), ("auto-1@Here", "Sorting the shed", True, "stopped")]
    assert [x["ref"] for x in here.now("personal")] == ["auto-3@Here"] and here.now("birch") == []


@pytest.mark.parametrize("state,says", [("ENDED", "stopped"), ("LAUNCHING", "starting"), ("STOPPING", "starting"), ("FAILED", "failed"), ("ACTIVE", None)])
def test_how_its_resume_stands(here, state, says):
    """Never shown while it still counts as running."""
    here("auto-1", state=state)
    assert [x["state"] for x in here.now()] == ([says] if says else [])


def test_one_without_a_title_is_told_by_when_it_was_begun(here):
    here("auto-1", label="")
    dashboard_db.get_conn().execute("UPDATE tmux_sessions SET created_at=1798109000.25")
    (x,) = here.now()
    assert (x["title"], x["begun"]) == ("", "2026-12-24T10:43:20.250Z")


def test_put_away_is_for_what_they_saw(here):
    here("auto-1")
    here("auto-2")
    stood = {x["ref"]: x["at"] for x in here.now()}
    assert runtime.put_stopped_away("birch", stood) == 0 and len(here.now()) == 2                       # another organization's page
    assert runtime.put_stopped_away("acorn", {**stood, "auto-2@Here": "2020-01-01T00:00:00.000Z", "auto-9@Here": "x"}) == 1
    assert [x["ref"] for x in here.now()] == ["auto-2@Here"]
    here("auto-1", ago=1)                                                                              # it was resumed, and stopped again
    assert [x["ref"] for x in here.now()] == ["auto-1@Here", "auto-2@Here"]


def test_the_page_is_never_lost_over_it(here):
    here("auto-1")
    dashboard_db.get_conn().execute("UPDATE tmux_sessions SET stopped='{half'")
    assert here.now() == []


def test_the_page_opens_there_unless_a_question_waits(page, monkeypatch):  # noqa: F811
    was, ask = runtime._org_state, []

    def state(org, seen_, now):
        s = was(org, seen_, now)
        if org == "acorn" and ask:
            s["topics"] = [{"id": "desk", "asks": ask}]
        return {**s, **({"stopped": [{"ref": "auto-1@x"}]} if org == "personal" else {})}
    monkeypatch.setattr(runtime, "_org_state", state)
    assert page("acorn", "birch", "personal")[:2] == (["acorn", "birch", "personal"], "personal")
    ask.append({"id": "q"})
    assert page("acorn", "birch", "personal")[1] == "acorn"


def test_the_address_takes_only_what_the_page_showed(web, monkeypatch):  # noqa: F811
    got = []
    monkeypatch.setattr(runtime, "put_stopped_away", lambda org, stood: got.append((org, stood)) or len(stood))
    post = lambda body: web.client.post("/api/summary/stopped/away", json=body)
    assert post({"org": "autonomy", "stood": {"a@x": "t"}}).json() == {"ok": True, "put_away": 1} and got == [("autonomy", {"a@x": "t"})]
    assert post({"org": "elsewhere", "stood": {"a@x": "t"}}).status_code == 404
    for bad in ({}, {"org": "autonomy", "stood": ["a"]}, {"org": "autonomy", "stood": {"a": 1}}, []):
        assert post(bad).status_code == 400
    assert len(got) == 1
