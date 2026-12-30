"""Where a link to a session leads: one rule for a click and a full load
(tools/dashboard/session_address.py, auto-m5prt), and no page that writes a
session address nobody has looked at."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, remote_api, server, session_address, session_presence
from tools.dashboard import session_control_client as scc
from tools.dashboard.tests import remote_loopback as loop

ME, HOME, THIRD = "aa" * 32, "bb" * 32, "cc" * 32
NAMES = {"m-me": "SJC", "m-home": "Home", "m-third": "Third"}


@pytest.fixture
def fleet(monkeypatch):
    """This machine (SJC) and its peers. ``here``/``live`` are name -> live;
    ``there`` is machine -> {name: live}; a machine in ``off`` never answers."""
    state = {"here": {}, "presence": [], "there": {}, "off": set(), "asked": [],
             "designs": {}, "roster": {ME: "m-me", HOME: "m-home"}}
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(ME, "m-me"))
    monkeypatch.setattr(session_presence, "_active_roster", lambda: state["roster"])
    monkeypatch.setattr(session_presence, "_machine_names", lambda: NAMES)
    monkeypatch.setattr(session_presence, "read_presence", lambda: [
        {"tmux_name": n, "machine_pub": m, "machine": NAMES[state["roster"][m]],
         "project": "there-ws", "local": m == ME} for n, m in state["presence"]])
    monkeypatch.setattr(server.dashboard_db, "get_session", lambda n: (
        {"tmux_name": n, "project": "here-ws"} if n in state["here"] else None))
    monkeypatch.setattr(server.dashboard_db, "is_session_live", lambda n: state["here"].get(n, False))
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda r: None)
    monkeypatch.setattr(server, "_session_row_for_id", lambda n: None)
    monkeypatch.setattr(server, "_graph_session_row", lambda n: state.get("graph"))
    monkeypatch.setattr(server, "_load_template", lambda name: "SHELL")

    async def call_json(target, method, path, *a, **kw):
        _kind, pub = target
        state["asked"].append((NAMES[state["roster"][pub]], path))
        if pub in state["off"]:
            return None, None, {"ok": False, "refusal": "unreachable"}
        kind, _, name = path.rpartition("/")
        if kind == "/api/session":
            live = state["there"].get(pub, {}).get(name)
            if live is not None:
                return 200, {"project": "there-ws", "is_live": live}, {"ok": True}
        elif name in state["designs"].get(pub, ()):
            return 200, {"title": "A design", "org": "autonomy"}, {"ok": True}
        return 404, {"error": "not found"}, {"ok": True}

    monkeypatch.setattr(remote_api, "call_json", call_json)
    return state


def _locate(address, **kw):
    return asyncio.run(session_address.locate(address, **kw))


def _get(path):
    status, headers, raw = asyncio.run(loop.http(
        Starlette(routes=[
            Route("/session/{session_id}", server.page_session_view_by_name),
            Route("/session/{project}/{session_id}", server.page_session_view),
            Route("/api/session-address/{address}", server.api_session_address),
            Route("/api/design-address/{id}", server.api_design_address)]), "GET", path))
    return status, headers, raw


def _api(path):
    status, _headers, raw = _get(path)
    assert status == 200
    return json.loads(raw)


def test_a_session_here_is_settled_without_asking_anyone(fleet):
    for live in (True, False):
        fleet["here"] = {"auto-1": live}
        assert [p.href() for p in _locate("auto-1").places] == ["/session/here-ws/auto-1"]
    assert fleet["asked"] == []


def test_a_session_live_elsewhere_is_known_without_asking(fleet):
    fleet["presence"] = [("auto-1", HOME)]
    assert [p.href() for p in _locate("auto-1").places] == [f"/session/there-ws/auto-1@{HOME}"]
    assert fleet["asked"] == []


def test_an_ended_session_opens_on_the_machine_that_has_it(fleet):
    fleet["there"] = {HOME: {"auto-old": False}}
    for address in ("auto-old", "auto-old@Home", f"auto-old@{HOME}"):
        found = _api(f"/api/session-address/{address}")
        assert [p["href"] for p in found["places"]] == [f"/session/there-ws/auto-old@{HOME}"]
        assert found["places"][0]["live"] is False


def test_a_live_session_wins_over_an_ended_one(fleet):
    fleet["here"], fleet["presence"] = {"auto-1": False}, [("auto-1", HOME)]
    assert [p.machine for p in _locate("auto-1").places] == ["Home"]


def test_a_name_on_two_machines_offers_both_and_each_choice_settles(fleet):
    fleet["here"], fleet["presence"] = {"auto-1": True}, [("auto-1", HOME)]
    offered = _api("/api/session-address/auto-1")["places"]
    assert [(p["machine"], p["here"]) for p in offered] == [("SJC", True), ("Home", False)]
    for choice in offered:
        path, _, query = choice["href"].partition("?")
        again = _api(f"/api/session-address/{path.rsplit('/', 1)[1]}" + (f"?{query}" if query else ""))
        assert [p["machine"] for p in again["places"]] == [choice["machine"]]


def test_two_ended_sessions_of_one_name_offer_both(fleet):
    fleet["roster"] = {**fleet["roster"], THIRD: "m-third"}
    fleet["there"] = {HOME: {"auto-old": False}, THIRD: {"auto-old": False}}
    assert {p.machine for p in _locate("auto-old").places} == {"Home", "Third"}


def test_a_machine_that_does_not_answer_is_named(fleet):
    fleet["off"] = {HOME}
    for address in ("auto-old", "auto-old@Home"):
        found = _api(f"/api/session-address/{address}")
        assert found["places"] == [] and found["unanswered"] == ["Home"]


def test_a_session_nobody_has_opens_its_replicated_transcript(fleet):
    fleet["graph"] = {"id": "src-1", "metadata": {}}
    found = _api("/api/session-address/auto-old")
    assert (found["places"], found["unanswered"], found["source"]) == ([], [], "src-1")


def test_this_machines_own_address_is_its_bare_name(fleet):
    fleet["here"] = {"auto-1": False}
    assert [p.address for p in _locate("auto-1@SJC").places] == ["auto-1"]


def test_a_full_load_never_waits_on_another_machine(fleet):
    fleet["there"], fleet["presence"] = {HOME: {"auto-old": False}}, [("auto-1", HOME)]
    for path in ("/session/ws/auto-old", "/session/auto-old", f"/session/ws/auto-old@{HOME}"):
        status, _headers, raw = _get(path)
        assert status == 200 and raw == b"SHELL", path
    for path in ("/session/ws/auto-1", "/session/auto-1", "/session/ws/auto-1@Home"):
        status, headers, _raw = _get(path)
        assert status == 302 and dict(headers)["location"] == f"/session/there-ws/auto-1@{HOME}"
    assert fleet["asked"] == []


def test_an_address_that_names_its_machine_never_opens_a_namesake_here(fleet):
    fleet["here"] = {"auto-1": False}
    assert _locate("auto-1@Home", ask=False).places == []
    status, _headers, raw = _get("/session/ws/auto-1@Home")
    assert (status, raw) == (200, b"SHELL")


def test_a_design_made_elsewhere_names_its_machine(fleet):
    fleet["designs"] = {HOME: {"d-1"}}
    assert [p["machine_pub"] for p in _api("/api/design-address/d-1")["places"]] == [HOME]
    fleet["off"] = {HOME}
    assert _api("/api/design-address/d-1") == {"places": [], "unanswered": ["Home"]}


def test_only_the_operator_may_ask(fleet, monkeypatch):
    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda r: JSONResponse({}, status_code=403))
    for path in ("/api/session-address/auto-1", "/api/design-address/d-1"):
        assert _get(path)[0] == 403
    assert fleet["asked"] == []


# ── every place that writes a session address ───────────────────────────────

DASHBOARD = Path(__file__).resolve().parents[1]
#: A quoted "/session/" (or `/session/${...}`, f"/session/{...}"): an address
#: being written. The app's router asks where each leads, so a bare name is
#: safe in a link; what is checked here is that someone looked: file -> how
#: many it has and what they name.
WRITERS = {
    "attention_routes.py": (1, "a session found on this machine"),
    "plugins/mission/ops.js": (1, "assignees and askers, on any machine"),
    "plugins/mission/page.html": (1, "a pillar's seat, on any machine"),
    "plugins/mission_control/compose.py": (1, "sessions live here"),
    "plugins/mission_control/viewer/bootstrap.js": (1, "participants, on any machine"),
    "plugins/summary/answering.py": (1, "the session that asks to answer the operator, as name@machine"),
    "plugins/summary/page/summary-view.html": (7, "the asker, the session a first sentence started, one that stopped, and a new user's Auto, as name@machine"),
    "plugins/summary/projects.py": (2, "the asker, as name@machine"),
    "plugins/summary/runtime.py": (1, "a session the overview names, as name@machine"),
    "server.py": (2, "an ended session's viewer page; a commit's session, on any machine"),
    "session_address.py": (1, "the rule itself"),
    "session_harness.py": (2, "a CrossTalk sender"),
    "static/js/components/approval-dialog.js": (1, "a session found on this machine"),
    "static/js/lib/session-address.js": (1, "the pages' shared writer"),
    "static/js/lib/session-renderer.js": (1, "a CrossTalk sender, given its machine"),
    "static/js/markdown.js": (1, "a link in a transcript, given its machine"),
    "static/js/pages/bead-detail.js": (1, "a session live here"),
    "static/js/pages/session-viewer.js": (2, "the session on screen"),
    "static/js/pages/sessions-board.js": (1, "a card's own key"),
    "static/js/pages/sessions.js": (1, "a card's own key"),
    "static/js/pages/welcome.js": (1, "the session just started here, when the dashboard does not say whether it runs"),
    "templates/pages/source.html": (2, "a transcript's session, on any machine"),
    "templates/pages/timeline.html": (4, "runs and askers, on any machine"),
    "templates/pages/trace.html": (1, "a run's sender, on any machine"),
    "templates/partials/session-model-picker.html": (1, "the row's own key"),
    "templates/partials/worktree-review-panels.html": (2, "sessions live here"),
}
#: ``!== '/session/' + …`` compares an address; it writes none.
_WRITES = re.compile(r"""(?<!==)['"`]/session/(?:['"`]|\$?\{)""")
_SKIP = ("tests/", "/vendor/", "/node_modules/", "/.build/", "approval-experiment.js", "smoke.py")


def test_every_place_that_writes_a_session_address_is_listed():
    found = {}
    for path in DASHBOARD.rglob("*"):
        rel = path.relative_to(DASHBOARD).as_posix()
        if path.suffix not in (".py", ".js", ".html", ".j2") or path.name.startswith("test_") \
                or any(s in rel for s in _SKIP):
            continue
        n = sum(len(_WRITES.findall(line)) for line in path.read_text(errors="replace").splitlines()
                if ".path" not in line and "Route(" not in line and "startswith(" not in line.lower() and "len(" not in line and "indexOf(" not in line)
        if n:
            found[rel] = n
    assert found == {rel: n for rel, (n, _why) in WRITERS.items()}, (
        "A place that links to a session was added or removed. In JavaScript write it with "
        "SessionAddress.href; name the machine (name@machine) when the page knows it; open it "
        "through navigateTo, which asks where it is. Then list it in WRITERS.")


def test_a_replicated_session_is_found_by_its_container_name(tmp_path, monkeypatch):
    """A session's graph source may record its name only as ``container_name``
    (auto-1222-183756 did)."""
    from tools.graph import ops
    from tools.graph.db import GraphDB
    from tools.graph.models import Source

    path = tmp_path / "graph.db"
    monkeypatch.setenv("GRAPH_DB", str(path))
    db = GraphDB(str(path))
    db.insert_source(Source(type="session", platform="claude", title="t",
                            metadata={"container_name": "auto-old", "session_uuid": "u-1"}))
    db.commit()
    db.close()
    assert ops.get_session("auto-old")["title"] == "t"
    assert ops.get_session("auto-other") is None
