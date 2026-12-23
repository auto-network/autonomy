"""The organization's overview: the summary of its summaries. Nothing from
another organization, no line without a source, no time the job made up, and
the aim is the operator's own sentence."""
import json

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, server  # server first: its import resets the process's signer
from tools.dashboard.plugins.summary import overview, projects, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.entrypoints.schemas import SummaryOverviewV1
from tools.dashboard.plugins.summary.tests.test_projects import World, ask_env
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (the signed-organization fixture)

KEY = "s1@tag:q1"
REF = [{"kind": "ask", "ref": KEY}]
STORY = ("The desk now refuses a checkout while a tool is overdue, and shows which tool it is. A volunteer can still allow one "
         "more day. What remains is telling everyone who works the desk on Saturdays.")
RAW = {"where": {"text": "The desk stops overdue tools; the volunteers are next.", "refs": REF},
       "done": [{"text": "Overdue tools can't be borrowed again", "topic": "p-lending", "detail": STORY, "refs": REF}],
       "now": [{"text": "Telling the volunteers", "topic": "p-lending", "detail": STORY, "refs": REF}], "next": []}
PROJECTS = {"lending": {"name": "Lending rules", "members": [{"session": "s1@pub"}], "status_at": "2026-12-22T21:00:00Z",
                        "status": {"where": "The block is on.", "changed": [], "next": [], "risks": []}}}


@pytest.fixture
def world(monkeypatch):
    e = ask_env(monkeypatch)
    w = World()
    w.save_schema = SummaryOverviewV1
    w.given = {"fp": "f1"}

    def check(raw, *, org, asks, sessions):
        return overview.check(raw, org=org, asks={KEY}, sessions={"s1"}, topics=lambda: {"p-lending"},
                              changed=lambda: {KEY: "2026-12-22T20:00:00Z"})
    w.over = overview.OverviewService(
        load=w.load, save=w.save, mode=lambda: w.on, groups=lambda: [], org_of=lambda o, s: None,
        inputs=lambda o, k, r: ({"landed_commits": []}, w.given["fp"]), launch=w.launch, run_state=lambda r: w.state,
        owner=lambda: w.mine, check=check, clock=lambda: w.now)
    w.e = e
    return w


def test_one_record_per_organization_and_a_run_like_a_projects(world):
    w = world
    w.on = "manual"
    w.over.tick("autonomy")
    assert set(w.rows) == {"overview"} and not w.launched              # manual: only when asked
    assert w.over.start("autonomy", "overview", asked=True) == (True, "job-1")
    assert w.over.post("autonomy", "s1", RAW, asks=set())[0] == 403
    assert w.over.post("autonomy", "job-1", RAW, asks=set()) == (200, {"ok": True, "dropped": []})
    w.now += 86_400
    assert w.over.start("autonomy", "overview")[1] == "no change since the last status"
    out = overview.for_page(json.loads(w.rows["overview"]), aim="", run=None)
    assert out["where"].startswith("The desk stops") and out["done"][0]["topic"] == "p-lending"
    assert out["done"][0]["at"] == "2026-12-22T20:00:00Z" and "at" not in w.launched[0]


def chk(raw, **kw):
    kw = {"org": "autonomy", "asks": {KEY}, "sessions": {"s1"}, "topics": lambda: {"p-lending"}, "changed": lambda: {}, **kw}
    return overview.check(raw, **kw)


def test_lines_are_bounded_sourced_and_point_only_at_real_sections():
    line = {"detail": STORY, "text": "Members can now see a tool's whole history on one page, with photos", "refs": REF}
    out, dropped = chk({**RAW, "done": [{**line, "topic": "p-secret"}] * 9, "now": [{"text": "It is all live."}, "x"], "next": "no"})
    assert len(out["done"]) == 5 and all(len(x["text"]) <= 60 and x["topic"] is None for x in out["done"])
    assert out["now"] == [] and out["next"] == [] and len(dropped) == 2 and "It is all live." in dropped[0]


def test_a_finished_lines_time_comes_from_its_source_and_newest_is_first():
    times = {"a" * 40: "2026-12-22T10:00:00Z", "b" * 40: "2026-12-22T12:00:00Z"}
    out, _ = chk({**RAW, "done": [{"text": t, "detail": STORY, "at": "2030-01-01T00:00:00Z", "refs": [{"kind": "commit", "ref": c * 40}]}
                                  for t, c in (("Older", "a"), ("Newer", "b"))]},
                 resolve=lambda kind, ref, **kw: ("commit", "/x"), when=lambda kind, ref, ch: times.get(ref, ""))
    assert [(x["text"], x["at"][11:13]) for x in out["done"]] == [("Newer", "12"), ("Older", "10")]


def test_a_commits_time_is_read_from_the_repository():
    import subprocess
    head = subprocess.run(["git", "-C", str(projects.REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    at = overview.when("commit", head, {})
    assert at.endswith("Z") and at[:2] == "20" and overview.when("commit", "f" * 40, {}) == "" and overview.when("commit", "--all", {}) == ""


def mat(e, rec=None, records=PROJECTS, commits=({"commit": "abc", "session": "s1", "at": "", "subject": "x"},), sessions=(), aim="", plan=None):
    return overview.material("autonomy", rec or {}, records=records, rows=e.store.rows("autonomy"), commits=list(commits),
                             sessions=list(sessions), aim=aim, plan=plan)


def test_what_the_job_is_given_and_what_counts_as_a_change(world):
    e = world.e
    given, fp = mat(e, aim="A tool library anyone can run")
    assert given["what_it_is_for"] == "A tool library anyone can run" and given["projects"][0]["where"] == "The block is on."
    assert given["landed_commits"][0]["done_in"] == given["questions"][0]["topic"] == "p-lending"
    written = {"status": {"where": "x"}, "status_at": "2026-12-22T22:00:00Z", "runs": [{"at": 1}], "last_commit": "abc"}
    assert mat(e, written)[1] == fp == mat(e, written, commits=())[1]           # its own run, and time passing
    assert mat(e, sessions=[{"session": "s9", "title": "New"}])[1] == fp        # who happens to be live
    assert mat(e, plan={"text": "Open by June", "parts": []})[1] == fp
    assert mat(e, records={"lending": {**PROJECTS["lending"], "status_at": "2026-12-22T23:00:00Z"}})[1] != fp
    assert mat(e, commits=({"commit": "new", "session": "s1", "at": "", "subject": "x"},))[1] != fp


def test_landed_commits_alone_are_enough_for_a_first_overview(world):
    empty = type("E", (), {"store": type("S", (), {"rows": staticmethod(lambda org: [])})})
    assert mat(empty, records={})[1] and mat(empty, records={}, commits=())[1] == ""


def test_the_aim_is_the_operators_and_a_job_cannot_write_it(world, monkeypatch):
    from types import SimpleNamespace
    w = world
    out, _ = chk({**RAW, "aim": "World domination"})
    assert "aim" not in out
    cfg = {"aims": {"autonomy": {"text": " A tool library  anyone can run ", "said": "2026-12-01"}}}
    monkeypatch.setattr(runtime.librarian, "service", lambda: SimpleNamespace(store=SimpleNamespace(config=lambda: cfg)))
    assert runtime.aim_of("autonomy") == "A tool library anyone can run" and runtime.aim_of("other") == ""
    assert overview.for_page(None, aim=runtime.aim_of("autonomy"), run=None)["aim"] and overview.for_page(None, aim="", run=None) is None
    assert w.launched == []


def test_the_page_and_the_routes(world, monkeypatch):
    w = world
    w.on = "manual"
    monkeypatch.setattr(runtime, "_OVERVIEW", w.over)
    monkeypatch.setattr(runtime, "_FINGERPRINTS", {})
    monkeypatch.setattr(runtime, "aim_of", lambda org: "A tool library anyone can run")
    monkeypatch.setattr(runtime, "status_owner_target", lambda: None)
    w.over.tick("autonomy")
    o = runtime.build_state()["orgs"][0]["overview"]
    assert o == {"where": "", "aim": "A tool library anyone can run", "at": None, "now": [], "waiting": [], "done": [], "next": [],
                 "run": {"state": "idle", "why": ""}}
    monkeypatch.setattr(api, "MOCK", False)
    who = {"s": "s1"}
    monkeypatch.setattr(api, "_caller_session", lambda request: (who["s"], "autonomy"))
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"))
    c = TestClient(Starlette(routes=api.routes))
    assert c.post("/api/summary/project/run", json={"project": "@overview"}).json() == {"started": True, "reason": ""}
    assert runtime.build_state()["orgs"][0]["overview"]["run"]["state"] == "writing"
    assert c.post("/api/summary/overview/status", json=RAW).status_code == 403
    who["s"] = "job-1"
    assert c.post("/api/summary/overview/status", json=RAW).status_code == 200
    o = runtime.build_state()["orgs"][0]["overview"]
    assert o["now"][0]["text"] == "Telling the volunteers" and o["run"]["why"]
    assert c.post("/api/summary/project/reset", json={"project": "@overview"}).status_code == 200
    w.on = "off"                                # nobody here has it written; what is there can still be read
    o = runtime.build_state()["orgs"][0]["overview"]
    assert o["now"][0]["text"] == "Telling the volunteers" and "run" not in o


def test_only_this_organizations_commits_and_sessions_are_read(org, monkeypatch):  # noqa: F811
    from tools.dashboard.plugins.summary import asks as asks_mod
    from tools.graph import settings_ops
    settings_ops.write_by_key("autonomy.org.session-presence", 1, f"{'e' * 64}:s1", {
        "persona_pub": "f" * 64, "label": "Desk check", "state": "ACTIVE", "since": 1}, org=ORG)
    assert runtime.own_rows(ORG, "autonomy.org.session-presence")
    monkeypatch.setattr(server, "_org_operator_persona", lambda o: "persona-here")
    monkeypatch.setattr(runtime, "aim_of", lambda o: "")
    monkeypatch.setattr(runtime, "_LIVE_SESSIONS", {})
    monkeypatch.setattr(runtime, "_ASKS", asks_mod.AskService(runtime.SettingsAskStore(), notify=lambda *a: True,
                                                              deliver=lambda *a: True))
    monkeypatch.setattr(projects.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "".join(
        c * 40 + f"\x1f2026-12-22T21:00:00+00:00\x1f{t}\x1fautonomy://{who}/s1/1\x1e\n"
        for c, t, who in (("a", "Ours", "persona-here"), ("b", "Theirs", "persona-elsewhere")))}))
    given, fp = runtime._overview_inputs(ORG, "overview", {})
    assert [c["subject"] for c in given["landed_commits"]] == ["Ours"] and fp
    assert given["live_sessions"] == [{"session": "s1", "title": "Desk check", "working": None, "done_in": None}]
    assert given["goal"] is None
    monkeypatch.setattr(server, "_org_operator_persona", lambda o: None)          # unknown: nobody's commits, not everybody's
    assert runtime._overview_inputs(ORG, "overview", {})[0]["landed_commits"] == []
    runtime._overview_save(ORG, "overview", {"name": ORG})
    assert runtime._overview_load(ORG)["overview"]["name"] == ORG


def test_the_prompt_renders_with_the_real_renderer():
    text = server._render_agent_action_prompt(overview.ACTION["prompt_template"], page_context={}, dispatched_by_session="",
                                              member_key=overview.USE, custom_input='{"a": 1}')
    assert '{"a": 1}' in text and '{"kind": "commit"' in text and "{{" not in text and "overview/status" in text


@pytest.mark.parametrize("detail,why", [(None, "has no detail"), ("Short.", "under 120"),
                                        ("See /graph/abc-1 for all of it. " + STORY, "contains a path"),
                                        ("Fixed in auto-abc12. " + STORY, "contains a bead id")])
def test_a_line_stands_without_its_paragraph_and_the_job_is_told(detail, why):
    out, dropped = chk({**RAW, "now": [{"text": "Telling the volunteers", "detail": detail, "refs": REF}]})
    assert out["now"][0]["text"] and "detail" not in out["now"][0] and why in " ".join(dropped)
    out, _ = chk({**RAW, "now": [{"text": "Telling the volunteers", "detail": STORY * 4, "refs": REF}]})
    assert len(out["now"][0]["detail"]) <= 400


def test_the_session_behind_a_line_is_found_by_code_never_by_the_job(monkeypatch):
    monkeypatch.setattr(overview, "provenance", lambda ref: ("persona-here", "s7") if ref[0] == "a" else ("persona-else", "s8"))
    who = lambda k, r: overview.who_did(k, r, {KEY: "s1"}, "persona-here")  # noqa: E731
    assert [who("ask", KEY), who("commit", "a" * 40), who("commit", "b" * 40), who("session", "s9@SJC"), who("note", "x")] == [
        "s1", "s7", "", "s9", ""]
    assert overview.who_did("commit", "b" * 40, {}, "") == ""                    # no persona known: nobody
    out, _ = chk({**RAW, "session": "evil", "now": [{"text": "Telling them", "detail": STORY, "session": {"ref": "evil@x"},
                                                    "by": ["evil"], "refs": REF}]}, who=who)
    assert out["now"][0]["by"] == ["s1"] and "session" not in out["now"][0]
    page = overview.for_page({"status": out, "status_at": "x"}, aim="", run=None,
                             session_of=lambda names: {"ref": names[0] + "@SJC", "label": "Desk check"})
    assert page["now"][0]["session"] == {"ref": "s1@SJC", "label": "Desk check"} and "by" not in page["now"][0]
    assert "session" not in overview.for_page({"status": out}, aim="", run=None)["now"][0]


def test_the_session_to_talk_to_is_live_or_its_successor(monkeypatch):
    live = [{"session": "s2", "title": "Lending desk", "ref": "s2@SJC"}, {"session": "s3", "title": "auto-1222-000003", "ref": "s3@Home"},
            {"session": "s4", "title": "No machine", "ref": ""}]
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: live)
    rows = [("k", {"session": "s1", "successor": "s1b"}), ("k2", {"session": "s1b", "adopted_by": "s2"}),
            ("k3", {"session": "x", "successor": "y"}), ("k4", {"session": "y", "successor": "x"})]
    monkeypatch.setattr(runtime, "_SUCCESSION", None)
    monkeypatch.setattr(runtime, "MOCK", True)                                   # no rows of session.successor
    ask = lambda *names: runtime.session_to_ask("autonomy", list(names), rows)  # noqa: E731
    assert ask("s1") == {"ref": "s2@SJC", "label": "Lending desk"}               # handed over twice
    assert ask("gone", "s3") == {"ref": "s3@Home", "label": "the session that did this"}     # never an id
    assert ask("gone") is None and ask("s4") is None and ask("x") is None and ask() is None


# ── what the first real run got wrong (2026-12-22) ──────────────────────

S = "auto-1222-00000%d"


def ln(text, kind="session", ref=S % 1):
    return {"text": text, "detail": STORY, "refs": [{"kind": kind, "ref": ref}]}


def test_under_way_is_only_what_somebody_works_on():
    """Open sessions that waited for hours were called work in progress."""
    raw = {**RAW, "now": [ln("Repairing the scales"), ln("The spring sale", ref=S % 2), ln("Photos of each tool", ref=S % 3), ln("The new desk", ref=S % 4)],
           "waiting": [ln("Prices for members", "ask", KEY), ln("The van", ref=S % 3)], "next": [ln("Opening on Sundays", ref=S % 3)]}
    out, dropped = chk(raw, sessions={S % 1, S % 2, S % 3, S % 4}, who=lambda k, r: r if k == "session" else "",
                       idle=lambda s: s in (S % 2, S % 3),                             # s4: not known, so not called idle
                       asking=lambda k, r: KEY if r in (S % 2, KEY) else "")
    got = {k: [x["text"] for x in out[k]] for k in overview.LISTS}
    assert got["now"] == ["Repairing the scales", "The new desk"]
    assert got["waiting"] == ["The spring sale", "Prices for members"] and {x["ask"] for x in out["waiting"]} == {KEY}
    assert got["next"] == ["Photos of each tool", "Opening on Sundays"]
    assert not any("ask" in x for k in ("now", "done", "next") for x in out[k])
    assert len(dropped) == 3 and any("The van" in d and "no open question" in d for d in dropped)


def test_a_moved_line_never_overfills_a_list():
    raw = {**RAW, "now": [ln(f"Idle {i}") for i in range(4)], "next": [ln(f"Next {i}") for i in range(3)]}
    out, dropped = chk(raw, sessions={S % 1}, who=lambda k, r: r, idle=lambda s: True)
    assert out["now"] == [] and [x["text"] for x in out["next"]] == ["Idle 0", "Idle 1", "Idle 2"]
    assert {d.split("\u201d")[0].split("\u201c")[1] for d in dropped if "left out" in d} == {"Idle 3", "Next 0", "Next 1", "Next 2"}


def test_the_goal_and_its_parts_come_from_the_setting_and_the_tracker(monkeypatch):
    from types import SimpleNamespace

    from tools.dashboard.dao import beads
    epic = {"labels": ["org:autonomy"], "children": [{"title": "Lending desk", "status": "closed", "issue_type": "task", "description": "a  b", "labels": ["org:autonomy"]},
                         {"title": "Sunday opening", "status": "in_progress", "labels": "org:autonomy,x"},
                         {"id": "auto-van", "title": "Van", "status": "open", "labels": ["org:autonomy"]},
                         {"title": "No label", "status": "open"}, {"title": "Someone else's", "status": "open", "labels": ["org:other"]}]}
    cfg = {"aims": {"autonomy": {"text": "x", "goal": {"text": " Open by  June ", "epic": "t-1"}}, "plain": {"text": "x"}}}
    monkeypatch.setattr(runtime.librarian, "service", lambda: SimpleNamespace(store=SimpleNamespace(config=lambda: cfg)))
    asked = []
    monkeypatch.setattr(beads, "get_bead", lambda i, org=None: asked.append((i, org)) or epic)
    plan = runtime.plan_of("autonomy")
    assert plan["text"] == "Open by June" and (plan["finished"], plan["of"]) == (1, 3) and asked == [("t-1", "autonomy")]
    assert [(p["part"], p["state"]) for p in plan["parts"]] == [
        ("Lending desk", "finished"), ("Sunday opening", "someone is on it"), ("Van", "not finished")]
    assert plan["parts"][2]["ref"] == "auto-van"                 # what nobody started has nothing else to cite
    out, _ = chk({**RAW, "next": [ln("A van that brings tools", "bead", "auto-van")]},
                 resolve=lambda kind, ref, **kw: ("See the task", f"/bead/{ref}") if ref == "auto-van" else ("See the question", "/summary"))
    assert out["next"][0]["refs"][0]["href"] == "/bead/auto-van"
    epic["labels"] = ["org:other"]
    assert runtime.plan_of("autonomy")["parts"] == []
    assert runtime.plan_of("plain") is None and runtime.plan_of("nobody") is None

    def away(*_a, **_k):
        raise OSError("tracker away")
    monkeypatch.setattr(beads, "get_bead", away)
    assert runtime.plan_of("autonomy") == {"text": "Open by June", "parts": [], "finished": 0, "of": 0}


def test_activity_is_read_on_every_machine_and_only_of_our_sessions(monkeypatch):
    from types import SimpleNamespace

    from tools.dashboard.dao import dashboard_db
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [{"session": s, "title": s, "ref": ""} for s in ("here", "there", "silent")])
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [{"tmux_name": "here", "last_activity": 50.0}, {"tmux_name": "theirs", "last_activity": 99.0}])
    monkeypatch.setattr(server, "_remote_subscriptions", SimpleNamespace(latest=lambda: {
        "there@pub": {"last_activity": 70.0}, "silent@pub": {}, "secret@pub": {"last_activity": 9.0}}))
    assert runtime.last_activity("autonomy") == {"here": 50.0, "there": 70.0}
    now = __import__("time").time()                             # a 25-minute test run writes nothing meanwhile
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [{"tmux_name": "here", "last_activity": 50.0, "activity_state": "tool_running"}])
    monkeypatch.setattr(server, "_remote_subscriptions", SimpleNamespace(latest=lambda: {
        "there@pub": {"last_activity": 70.0, "activity": "thinking"}, "silent@pub": {"last_activity": 60.0, "activity": "idle"}}))
    got = runtime.last_activity("autonomy")
    assert got["here"] >= now and got["there"] >= now and got["silent"] == 60.0
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: 1 / 0)
    assert runtime.last_activity("autonomy") == {}


def test_how_many_are_at_work_is_said_only_when_it_is_known(monkeypatch):
    import time
    now = time.time()
    live = [{"session": s, "title": s, "ref": f"{s}@SJC"} for s in ("busy", "just", "quiet", "unknown")]
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: live)
    monkeypatch.setattr(runtime, "last_activity", lambda org: {"busy": now, "just": now - 500, "quiet": now - 700})
    monkeypatch.setattr(runtime, "_present_sessions", lambda org: {(s, "m") for s in ("busy", "just", "quiet", "unknown", "ended")})
    at_work = runtime.working_sessions("autonomy")
    assert [at_work(x) for x in (["busy", "just", "quiet"], ["quiet"], ["quiet", "ended"], ["ended"])] == [2, 0, 0, 0]
    assert at_work(["busy", "unknown"]) == 1                      # at least one, for certain
    assert [at_work(x) for x in (["quiet", "unknown"], ["host-1016-223939"], [])] == [None] * 3     # may well be at work; never a 0
    live.clear()                                                  # presence couldn't be read
    assert runtime.working_sessions("autonomy")(["ended"]) is None
    monkeypatch.setattr(runtime, "last_activity", lambda org: 1 / 0)
    assert runtime.working_sessions("autonomy")(["busy"]) is None


def test_ended_is_idle_unless_somebody_carries_on(monkeypatch):
    import time
    live = [{"session": s, "title": s, "ref": f"{s}@SJC"} for s in ("busy", "quiet", "unknown", "heir")]
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: live)
    monkeypatch.setattr(runtime, "last_activity", lambda org: {"busy": time.time(), "quiet": time.time() - 9e3, "heir": time.time()})
    monkeypatch.setattr(runtime, "session_to_ask", lambda org, names, rows: {"ref": "heir@SJC"} if names == ["old"] else None)
    monkeypatch.setattr(runtime, "_present_sessions", lambda org: {(s, "m") for s in ("busy", "quiet", "unknown", "heir", "ended", "old")})
    idle = runtime.idle_sessions("autonomy", [], 1200)
    assert [idle(s) for s in ("busy", "quiet", "unknown", "ended", "old")] == [False, True, False, True, False]
    assert not idle("host-1016-223939")                         # personal, so never listed here; it may be running
    live.clear()                                                # presence couldn't be read: nobody is called idle
    assert not runtime.idle_sessions("autonomy", [], 1200)("ended")


def test_the_real_check_knows_who_is_idle_and_what_is_open(world, monkeypatch):
    import time

    from tools.dashboard.plugins.summary import asks as asks_mod
    rows = [(KEY, {"session": S % 1, "session_ref": S % 1 + "@SJC", "state": "shown", "ask": "Which price?", "updated_at": "2026-12-22T20:00:00Z"})]
    monkeypatch.setattr(runtime, "ask_service", lambda: type("A", (), {"view": staticmethod(lambda org: rows)}))
    monkeypatch.setattr(runtime, "_live_sessions", lambda org: [{"session": s, "title": s} for s in (S % 1, S % 2, S % 3)])
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [{"session": S % i, "title": "x", "ref": S % i + "@SJC"} for i in (1, 2, 3)])
    monkeypatch.setattr(runtime, "_present_sessions", lambda org: set())
    monkeypatch.setattr(runtime, "_projects_load", lambda org: {})
    monkeypatch.setattr(server, "_org_operator_persona", lambda org: "p")
    old, new = time.time() - 3 * 3600, time.time() - 60
    monkeypatch.setattr(runtime, "last_activity", lambda org: {S % 1: old, S % 2: old, S % 3: new})
    out, _ = runtime._check_overview({**RAW, "done": [], "now": [ln("Prices"), ln("Photos", ref=S % 2), ln("Scales", ref=S % 3)]},
                                     org="autonomy", asks={KEY}, sessions=set())
    assert [[x["text"] for x in out[k]] for k in ("now", "waiting", "next")] == [["Scales"], ["Prices"], ["Photos"]]
    assert out["waiting"][0]["ask"] == KEY and asks_mod.card_state(rows[0][1]) == "ask"


def test_a_link_that_only_searches_is_not_shown():
    out, _ = chk({**RAW, "done": [{**ln("Checked in"), "refs": [{"kind": "commit", "ref": "a" * 40}, {"kind": "ask", "ref": KEY}]}]},
                 resolve=lambda kind, ref, **kw: ("See the change", "/search?q=a") if kind == "commit" else ("See the question", "/summary"))
    page = overview.for_page({"status": out}, aim="", run=None)
    assert [r["href"] for r in page["done"][0]["refs"]] == ["/summary"] and len(out["done"][0]["refs"]) == 2


def test_the_prompt_asks_for_the_goal_and_not_for_the_newest_change():
    t = overview.ACTION["prompt_template"]
    assert "where the goal stands" in t and "Never retell one change" in t and '"waiting": []' in t and "done_in" in t


def test_a_session_link_carries_its_title_once_and_not_the_one_you_write_to(monkeypatch):
    live = [{"session": "auto-1222-000001", "title": "Lending desk", "ref": "auto-1222-000001@SJC"},
            {"session": "auto-1222-000002", "title": "auto-1222-000002", "ref": "auto-1222-000002@Home"}]
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: live)
    at = lambda n: {"label": "Open the session", "href": f"/session/auto-1222-00000{n}"}  # noqa: E731
    lines = [{"text": "a", "refs": [at(1), at(1), {"label": "See the task", "href": "/bead/x"}]}, {"text": "b", "refs": [at(2), at(3)]}, {"text": "c"}]
    runtime.name_links("autonomy", lines)
    assert lines[0]["refs"] == [{"label": "Lending desk", "href": "/session/auto-1222-000001@SJC"}, {"label": "See the task", "href": "/bead/x"}]
    assert [r["label"] for r in lines[1]["refs"]] == ["The session that did this"] * 2 and lines[2]["refs"] == []     # never an id
    assert lines[1]["refs"][1]["href"] == "/session/auto-1222-000003"                                                 # ended: still reachable
    runtime.name_links("autonomy", lines, "auto-1222-000001@SJC")
    assert [r["label"] for r in lines[0]["refs"]] == ["See the task"]
