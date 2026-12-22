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
RAW = {"where": {"text": "The desk stops overdue tools; the volunteers are next.", "refs": REF},
       "done": [{"text": "Overdue tools can't be borrowed again", "topic": "p-lending", "refs": REF}],
       "now": [{"text": "Telling the volunteers", "topic": "p-lending", "refs": REF}], "next": []}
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
    line = {"text": "Members can now see a tool's whole history on one page, with photos", "refs": REF}
    out, dropped = chk({**RAW, "done": [{**line, "topic": "p-secret"}] * 9, "now": [{"text": "It is all live."}, "x"], "next": "no"})
    assert len(out["done"]) == 5 and all(len(x["text"]) <= 60 and x["topic"] is None for x in out["done"])
    assert out["now"] == [] and out["next"] == [] and len(dropped) == 2 and "It is all live." in dropped[0]


def test_a_finished_lines_time_comes_from_its_source_and_newest_is_first():
    times = {"a" * 40: "2026-12-22T10:00:00Z", "b" * 40: "2026-12-22T12:00:00Z"}
    out, _ = chk({**RAW, "done": [{"text": t, "at": "2030-01-01T00:00:00Z", "refs": [{"kind": "commit", "ref": c * 40}]}
                                  for t, c in (("Older", "a"), ("Newer", "b"))]},
                 resolve=lambda kind, ref, **kw: ("commit", "/x"), when=lambda kind, ref, ch: times.get(ref, ""))
    assert [(x["text"], x["at"][11:13]) for x in out["done"]] == [("Newer", "12"), ("Older", "10")]


def test_a_commits_time_is_read_from_the_repository():
    import subprocess
    head = subprocess.run(["git", "-C", str(projects.REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    at = overview.when("commit", head, {})
    assert at.endswith("Z") and at[:2] == "20" and overview.when("commit", "f" * 40, {}) == "" and overview.when("commit", "--all", {}) == ""


def mat(e, rec=None, records=PROJECTS, commits=({"commit": "abc", "session": "s1", "at": "", "subject": "x"},), sessions=(), aim=""):
    return overview.material("autonomy", rec or {}, records=records, rows=e.store.rows("autonomy"), commits=list(commits),
                             sessions=list(sessions), aim=aim)


def test_what_the_job_is_given_and_what_counts_as_a_change(world):
    e = world.e
    given, fp = mat(e, aim="A tool library anyone can run")
    assert given["what_it_is_for"] == "A tool library anyone can run" and given["projects"][0]["where"] == "The block is on."
    assert given["landed_commits"][0]["topic"] == given["questions"][0]["topic"] == "p-lending"
    written = {"status": {"where": "x"}, "status_at": "2026-12-22T22:00:00Z", "runs": [{"at": 1}], "last_commit": "abc"}
    assert mat(e, written)[1] == fp == mat(e, written, commits=())[1]           # its own run, and time passing
    assert mat(e, sessions=[{"session": "s9", "title": "New"}])[1] == fp        # who happens to be live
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
    assert o == {"where": "", "aim": "A tool library anyone can run", "at": None, "now": [], "done": [], "next": [],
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
    w.on = "off"
    assert "overview" not in runtime.build_state()["orgs"][0]


def test_only_this_organizations_commits_and_sessions_are_read(org, monkeypatch):  # noqa: F811
    from tools.dashboard.plugins.summary import asks as asks_mod
    from tools.graph import settings_ops
    settings_ops.write_by_key("autonomy.org.session-presence", 1, f"{'e' * 64}:s1", {
        "persona_pub": "f" * 64, "label": "Desk check", "state": "ACTIVE", "since": 1}, org=ORG)
    assert runtime.own_rows(ORG, "autonomy.org.session-presence")
    monkeypatch.setattr(server, "_org_operator_persona", lambda o: "persona-here")
    monkeypatch.setattr(runtime, "aim_of", lambda o: "")
    monkeypatch.setattr(runtime, "_ASKS", asks_mod.AskService(runtime.SettingsAskStore(), notify=lambda *a: True,
                                                              deliver=lambda *a: True))
    monkeypatch.setattr(projects.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "".join(
        c * 40 + f"\x1f2026-12-22T21:00:00+00:00\x1f{t}\x1fautonomy://{who}/s1/1\x1e\n"
        for c, t, who in (("a", "Ours", "persona-here"), ("b", "Theirs", "persona-elsewhere")))}))
    given, fp = runtime._overview_inputs(ORG, "overview", {})
    assert [c["subject"] for c in given["landed_commits"]] == ["Ours"] and fp
    assert given["live_sessions"] == [{"session": "s1", "title": "Desk check", "topic": None}]
    monkeypatch.setattr(server, "_org_operator_persona", lambda o: None)          # unknown: nobody's commits, not everybody's
    assert runtime._overview_inputs(ORG, "overview", {})[0]["landed_commits"] == []
    runtime._overview_save(ORG, "overview", {"name": ORG})
    assert runtime._overview_load(ORG)["overview"]["name"] == ORG


def test_the_prompt_renders_with_the_real_renderer():
    text = server._render_agent_action_prompt(overview.ACTION["prompt_template"], page_context={}, dispatched_by_session="",
                                              member_key=overview.USE, custom_input='{"a": 1}')
    assert '{"a": 1}' in text and '{"kind": "commit"' in text and "{{" not in text and "overview/status" in text
