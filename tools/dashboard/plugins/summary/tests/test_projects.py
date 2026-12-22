"""Projects and the status librarian: it never starts when unsure, only the
job started for a project may write its status, no line without a reference
that resolves, and its own work never causes its next run."""
import json

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard.plugins.summary import asks, projects, runtime, seen, status_limits
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.entrypoints.schemas import PROJECT_SET_ID, SummaryProjectV1
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (the signed-organization fixture)

REF = [{"kind": "ask", "ref": "s1@tag:q1"}]
STATUS = {"where": {"text": "The desk blocks overdue tools; volunteers are next.", "refs": REF},
          "changed": [{"text": "The block is on at the desk.", "refs": REF}],
          "next": [{"text": "Tell the volunteers on Saturday.", "refs": REF}], "risks": []}


class World:
    """A StatusService over a store that validates like Settings."""

    def __init__(self):
        self.rows, self.now, self.on, self.mine, self.broken = {}, 1_800_000_000.0, "on", True, ""
        self.launched, self.limits_hit, self.state, self.print = [], [], "RUNNING", "f1"
        self.groups = [{"slug": "lending", "name": "Lending rules", "members": [{"session": "s1@pub"}]}]
        self.svc = projects.StatusService(
            load=self.load, save=self.save, mode=lambda: self.on, groups=lambda: self.groups,
            org_of=lambda org, s: "autonomy" if s.startswith("s") else "other",
            inputs=lambda org, k, r: ({"project": k}, self.print), launch=self.launch,
            run_state=lambda run: self.state, owner=lambda: self.mine,
            on_limit=lambda *a: self.limits_hit.append(a), clock=lambda: self.now)

    def load(self, org):
        if "read" in self.broken:
            raise OSError("database is locked")
        return {k: json.loads(v) for k, v in self.rows.items()}

    def save(self, org, key, rec):
        if "write" in self.broken:
            raise OSError("disk full")
        if "lost" in self.broken:
            return
        runtime.validate_row(SummaryProjectV1, rec)
        self.rows[key] = json.dumps(rec)

    def launch(self, org, text):
        if "launch" in self.broken:
            raise RuntimeError("no workspace")
        self.launched.append(text)
        return f"job-{len(self.launched)}"

    def rec(self):
        return json.loads(self.rows["lending"])

    def post(self, caller="job-1", raw=STATUS):
        return self.svc.post("autonomy", caller, raw, asks={"s1@tag:q1"})


@pytest.fixture
def w():
    return World()


def test_a_run_from_change_to_status(w):
    w.svc.tick("autonomy")
    assert len(w.launched) == 1 and w.rec()["status_run"]["state"] == "open"
    w.svc.tick("autonomy")
    assert len(w.launched) == 1                                  # one at a time
    assert w.post() == (200, {"ok": True, "dropped": []})
    r = w.rec()
    assert r["status"]["where"].startswith("The desk blocks") and r["status_at"] and r["fingerprint"] == "f1"
    assert r["status_run"]["state"] == "done" and r["runs"][-1]["outcome"] == "ok"
    w.now += 86_400
    w.svc.tick("autonomy")
    assert len(w.launched) == 1                                  # nothing changed: no run
    w.print = "f2"
    w.svc.tick("autonomy")
    assert len(w.launched) == 2


@pytest.mark.parametrize("why", ["off", "not the owner", "manual", "read", "write", "lost", "nothing done yet"])
def test_nothing_starts_when_switched_off_or_unsure(w, why):
    w.on = "manual"
    w.svc.tick("autonomy")                                       # the project exists; nothing has run
    assert "lending" in w.rows and not w.launched
    w.on = "on"
    if why in ("off", "manual"):
        w.on = why
    elif why == "not the owner":
        w.mine = False
    elif why == "nothing done yet":
        w.print = ""
    else:
        w.broken = why                                           # "lost": the write reports success but is not there
    try:
        w.svc.tick("autonomy")
    except OSError:
        assert why == "read"
    assert w.launched == []


def test_manual_mode_runs_only_when_asked_and_within_the_limits(w):
    w.on = "manual"
    w.svc.tick("autonomy")
    assert w.svc.start("autonomy", "lending") == (True, "job-1")
    w.post()
    w.print = "f2"
    ok, reason = w.svc.start("autonomy", "lending")
    assert not ok and "15 minutes" in reason
    assert w.svc.start("autonomy", "nope")[0] is False


def test_the_daily_cap_is_reported_once(w):
    for i in range(status_limits.PER_PROJECT_PER_DAY + 3):
        w.print = f"f{i}"
        w.svc.tick("autonomy")
        if len(w.launched) == i + 1:
            assert w.post(caller=f"job-{i + 1}")[0] == 200
        w.now += status_limits.FLOOR_S
    assert len(w.launched) == status_limits.PER_PROJECT_PER_DAY
    assert w.limits_hit == [("autonomy", "Lending rules", "8 runs today for this project")]


@pytest.mark.parametrize("how", ["ended", "silent", "could not start"])
def test_three_failures_stop_it_until_the_operator_resets(w, how):
    for i in range(5):
        if how == "could not start":
            w.broken = "launch"
        w.state = "RUNNING"
        w.svc.tick("autonomy")
        if how == "ended":
            w.state = "DONE"
        elif how == "silent":
            w.svc.settle("autonomy", "lending")                  # seen running: its 30 minutes start here
            w.now += projects.RUN_TIMEOUT_S + 1
        w.svc.settle("autonomy", "lending")
        w.now += status_limits.FLOOR_S + 1
    r = w.rec()
    assert r["failures"] == 3 and len(r["runs"]) == 3
    page = projects.page_status(r)
    assert page["note"] == "The last three tries failed." and page["where"] == page["note"]
    w.broken = ""
    assert w.svc.reset("autonomy", "lending") and w.svc.start("autonomy", "lending")[0]


def test_only_the_job_started_for_the_project_may_write(w):
    w.svc.tick("autonomy")
    for who in ("s1", "s1@pub", "job-2", "", None):
        assert w.post(caller=who)[0] == 403
    assert "status_at" not in w.rec() or not w.rec()["status_at"]
    assert w.post()[0] == 200
    assert w.post()[0] == 200 and w.post()[0] == 200             # it may correct itself, a bounded number of times
    assert w.post()[0] == 409
    assert len([r for r in w.rec()["runs"]]) == 1
    w.now += status_limits.FLOOR_S
    w.print = "f2"
    w.svc.tick("autonomy")
    assert w.post(caller="job-1")[0] == 403                      # the last job's time is over
    w.svc.settle("autonomy", "lending")
    w.now += projects.RUN_TIMEOUT_S + 1
    assert w.post(caller="job-2")[0] == 409


def test_lines_need_a_reference_that_resolves(w):
    w.svc.tick("autonomy")
    raw = {**STATUS, "changed": [{"text": "It is live everywhere.", "refs": [{"kind": "commit", "ref": "deadbeefdeadbeef"}]},
                                 {"text": "No source at all."}, {"text": "Real. " * 30, "refs": REF}],
           "risks": "not a list", "decided": [{"text": "made up", "refs": REF}]}
    status, out = w.post(raw=raw)
    assert status == 200 and len(out["dropped"]) == 2 and "It is live everywhere" in out["dropped"][0]
    s = w.rec()["status"]
    assert len(s["changed"]) == 1 and len(s["changed"][0]["text"]) <= 90 and s["changed"][0]["text"].endswith("\u2026")
    assert s["risks"] == [] and "decided" not in s
    assert s["where_refs"] == [{"label": "question", "href": "/summary"}]     # built here, no ids shown


def test_a_status_without_a_sound_first_line_changes_nothing(w):
    w.svc.tick("autonomy")
    assert w.post(raw={**STATUS, "where": "Everything is done."})[0] == 400
    assert w.post(raw=["x"])[0] == 400
    assert not w.rec().get("status") and w.rec()["status_run"]["state"] == "open"
    assert w.post()[0] == 200


def test_members_stay_after_the_board_forgets_them_and_other_orgs_never_join(w):
    w.on = "manual"
    w.groups[0]["members"] += [{"session": "x9@pub"}]
    w.svc.tick("autonomy")
    w.groups[0]["members"] = [{"session": "s2@pub"}]
    w.svc.tick("autonomy")
    assert projects.member_names(w.rec()) == {"s1", "s2"}
    w.groups = [{"slug": "else", "name": "Else", "members": [{"session": "x9@pub"}]}]
    w.svc.tick("autonomy")
    assert set(w.rows) == {"lending"}


def test_a_job_waiting_for_a_slot_is_not_late_and_may_still_write(w):
    w.state = "QUEUED"
    w.svc.tick("autonomy")
    w.now += 3 * projects.RUN_TIMEOUT_S
    w.svc.tick("autonomy")
    assert w.rec()["status_run"]["state"] == "open" and not w.rec().get("failures") and len(w.launched) == 1
    w.state = "RUNNING"
    w.svc.settle("autonomy", "lending")
    w.now += projects.RUN_TIMEOUT_S - 60
    w.svc.settle("autonomy", "lending")
    assert w.post()[0] == 200


def test_the_page_says_why_a_status_cannot_be_asked_for(w):
    w.on = "manual"
    w.svc.tick("autonomy")

    def info(fp=None):
        return w.svc.run_info(w.load("autonomy"), "lending", w.print if fp is None else fp)
    assert info() == {"state": "idle", "why": ""}
    assert info("")["why"] == "Its sessions have nothing to report yet"
    w.svc.start("autonomy", "lending", asked=True)
    assert info() == {"state": "writing", "why": ""}
    w.post()
    assert info()["why"] == "Nothing has changed since it was written"
    w.print = "f2"
    w.now += 6 * 60
    assert info()["why"] == "Written 6 minutes ago"
    before = dict(w.rows)
    w.now += status_limits.FLOOR_S
    assert info()["why"] == "" and w.rows == before               # asking what is possible counts nothing


def test_asking_for_a_status_restarts_a_stopped_project(w):
    w.on = "manual"
    w.svc.tick("autonomy")
    w.rows["lending"] = json.dumps({**w.rec(), "failures": 3, "stopped": {"at": 1, "reason": "3 failed runs in a row"}})
    assert w.svc.run_info(w.load("autonomy"), "lending", "f1")["why"] == ""
    assert w.svc.start("autonomy", "lending")[0] is False
    assert w.svc.start("autonomy", "lending", asked=True)[0] is True and not w.rec().get("stopped")


def test_an_ask_on_another_machine_is_passed_to_the_one_that_writes(monkeypatch, w):
    from tools.dashboard import remote_api
    monkeypatch.setattr(runtime, "_STATUS", w.svc)
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"))
    monkeypatch.setattr(runtime, "status_owner_target", lambda: (remote_api.FLEET, "pub-b"))
    seen_calls, up = [], [True]

    async def call_json(target, method, path, body, timeout=0):
        seen_calls.append((target, method, path, body))
        return (200, {"started": True, "reason": ""}, {}) if up[0] else (None, None, {"refusal": "unreachable"})
    monkeypatch.setattr(remote_api, "call_json", call_json)
    c = TestClient(Starlette(routes=api.routes))
    assert c.post("/api/summary/project/run", json={"project": "lending"}).json() == {"started": True, "reason": ""}
    assert seen_calls == [((remote_api.FLEET, "pub-b"), "POST", "/api/summary/project/run/local", {"project": "lending"})]
    assert w.launched == []                                       # never here as well
    up[0] = False
    assert "isn't answering" in c.post("/api/summary/project/run", json={"project": "lending"}).json()["reason"]
    rule = remote_api.rule_of(api.post_project_run_local)
    assert rule is not None and rule.kinds == (remote_api.FLEET,)


def ask_env(monkeypatch):
    e = Env()
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_SEEN", seen.SeenBook(seen.MemorySeenStore()))
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    e.submit(GOOD)
    e.svc.tick("autonomy")
    return e


def test_the_fingerprint_follows_the_sessions_work_and_nothing_the_job_does(monkeypatch):
    e = ask_env(monkeypatch)
    rec = {"name": "Lending rules", "members": [{"session": "s1@pub"}]}

    def mat(rec=rec, commits=(), overviews=None, seen_at=None):
        return projects.material("autonomy", "lending", rec, rows=e.store.rows("autonomy"), commits=list(commits),
                                 overviews=overviews or {}, seen_at=seen_at)
    given, first = mat()
    assert given["questions"][0]["ref"] == "s1@tag:q1" and given["questions"][0]["state"] == "ask"
    after = {**rec, "status": {"where": "x"}, "status_at": "2026-12-22T22:00:00Z", "runs": [{"at": 1}],
             "status_run": {"id": "job-1"}}
    assert mat(after)[1] == first and mat(seen_at="2026-12-22T22:00:00Z")[1] == first
    assert mat(commits=[{"commit": "abc"}])[1] != first
    assert mat(overviews={"s1": {"rev": 2, "markdown": "x"}})[1] != first
    e.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    assert mat()[1] != first
    nobody = {"name": "Empty", "members": [{"session": "s7@pub"}]}
    assert mat(nobody)[1] == ""


def test_time_passing_is_not_a_change(monkeypatch):
    """Study coordinator's proof: a commit ageing out of the window changed the
    fingerprint, so a quiet project would have run. The newest ages out too."""
    e = ask_env(monkeypatch)
    rec = {"name": "Lending rules", "members": [{"session": "s1@pub"}]}

    def fp(*commits, **more):
        return projects.material("autonomy", "lending", {**rec, **more}, rows=e.store.rows("autonomy"),
                                 commits=[{"commit": c} for c in commits], overviews={}, seen_at=None)[1]
    assert fp("new", "old") == fp("new")
    assert fp("new") == fp(last_commit="new")                     # even the newest left the window
    assert fp("newer", "new", last_commit="new") != fp("new")


def test_a_quiet_week_starts_nothing(w):
    w.svc.inputs = lambda org, k, r: ({"landed_commits": [{"commit": "abc"}]}, "f1")
    w.svc.tick("autonomy")
    assert w.rec()["last_commit"] == "abc"


def test_commits_are_matched_by_the_session_in_their_provenance(monkeypatch):
    out = ("a" * 40 + "\x1f2026-12-22T21:00:00+00:00\x1fOurs\x1fautonomy://persona/s1/12\x1e\n"
           + "b" * 40 + "\x1f2026-12-22T21:00:00+00:00\x1fTheirs\x1fautonomy://persona/s10/3\x1e\n"
           + "c" * 40 + "\x1f2026-12-22T21:00:00+00:00\x1fUnsigned s1\x1f\x1e\n")
    monkeypatch.setattr(projects.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": out}))
    assert [c["subject"] for c in projects.landed_commits({"s1"})] == ["Ours"]


def test_the_prompt_renders_with_the_real_renderer():
    from tools.dashboard import server
    given = json.dumps({"project": "Lending {rules}"})
    text = server._render_agent_action_prompt(projects.ACTION["prompt_template"], page_context={},
                                              dispatched_by_session="", member_key=projects.USE, custom_input=given)
    assert given in text and '{"kind": "commit"' in text and "{{" not in text


def test_unattended_needs_the_shared_start_limits(monkeypatch):
    import importlib.util
    from types import SimpleNamespace
    cfg = {"status_mode": "on"}
    monkeypatch.setattr(runtime.librarian, "service", lambda: SimpleNamespace(store=SimpleNamespace(config=lambda: cfg)))
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert runtime.status_mode() == "manual"
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    assert runtime.status_mode() == "on"
    cfg.clear()
    assert runtime.status_mode() == "off"


@pytest.fixture
def page(monkeypatch, w):
    e = ask_env(monkeypatch)
    monkeypatch.setattr(runtime, "_STATUS", w.svc)
    w.on = "manual"
    e.topics = lambda: runtime.build_state()["orgs"][0]["topics"]
    return e


def test_the_page_groups_by_project_with_its_status_first_seen_like_a_card(page, w):
    e = page
    e.svc.submit("autonomy", "s2", "s2@beta", "B", dict(GOOD, id="q2", section="Other"), subject="s2@tag")
    e.svc.submit("autonomy", "z3", "z3@beta", "B", dict(GOOD, id="q3", section="Alone"), subject="z3@tag")
    e.svc.tick("autonomy")
    assert len(e.topics()) == 3                                   # no projects yet: a section per session
    w.groups[0]["members"].append({"session": "s2@pub"})
    w.svc.tick("autonomy")
    t = {x["label"]: x for x in e.topics()}
    assert set(t) == {"Lending rules", "Alone"} and len(t["Lending rules"]["asks"]) == 2
    first = t["Lending rules"]["status"]                          # nothing written yet: the card can offer the first
    assert first["where"] == "" and first["at"] is None and first["run"] == {"state": "idle", "why": ""}
    assert t["Lending rules"]["now"] == "2 questions in this project."
    assert w.svc.start("autonomy", "lending")[0] and w.post()[0] == 200
    s = next(x for x in e.topics() if x["label"] == "Lending rules")
    assert s["id"] == "p-lending" and s["status"]["where"].startswith("The desk") and s["status"]["seen_at"] is None
    assert runtime.mark_seen("status:p-lending", "2999-01-01T00:00:00Z")
    assert e.topics()[0]["status"]["seen_at"] == s["status"]["at"]
    assert runtime.mark_seen("status:p-nope", "2999-01-01T00:00:00Z") is False
    w.on = "off"
    assert len(e.topics()) == 3                                   # one switch brings the old page back


def test_a_card_of_the_dashboards_own_has_no_session_and_breaks_nothing(page, w, monkeypatch):
    w.svc.tick("autonomy")
    real = asks.page_ask
    monkeypatch.setattr(asks, "page_ask", lambda row, key: {**real(row, key), "ref": None})
    t = page.topics()[0]
    assert t["asks"][0]["ref"] is None and t["source"]["ref"].startswith("s1@")     # the project's own session
    monkeypatch.setattr(api, "MOCK", True)
    monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: True)
    c = TestClient(Starlette(routes=api.routes))
    assert c.post("/api/summary/message", json={"to": {"ref": "nobody@x"}, "text": "hi"}).status_code == 404


def test_decided_without_you_comes_from_the_questions(page, w):
    row = page.store.get("autonomy", "s1@tag:q1")
    page.store.write("autonomy", "s1@tag:q1", dict(row, state="decided", decided={
        "option": "coord", "label": "Block them", "at": asks.now_iso(), "by": "librarian"}))
    w.svc.tick("autonomy")
    w.svc.start("autonomy", "lending")
    w.post()
    d = page.topics()[0]["status"]["decided"]
    assert [x["text"] for x in d] == ["Block them: " + GOOD["ask"]] and d[0]["refs"][0]["label"] == "session"


def test_the_route_refuses_an_ordinary_session_and_takes_the_job(page, w, monkeypatch):
    w.svc.tick("autonomy")
    w.svc.start("autonomy", "lending")
    who = {"s": "s1"}
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(api, "_caller_session", lambda request: (who["s"], "autonomy"))
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"))
    c = TestClient(Starlette(routes=api.routes))
    assert c.post("/api/summary/project/status", json=STATUS).status_code == 403
    who["s"] = "job-1"
    assert c.post("/api/summary/project/status", json=STATUS).status_code == 200
    monkeypatch.setattr(runtime, "status_owner_target", lambda: None)
    r = c.post("/api/summary/project/run", json={"project": "lending"})
    assert r.json() == {"started": False, "reason": "no change since the last status"}
    assert c.post("/api/summary/project/reset", json={"project": "lending"}).status_code == 200


def test_records_live_signed_in_settings_and_unreadable_is_not_empty(org, monkeypatch):  # noqa: F811
    from tools.graph.schemas.registry import declared_writer
    assert declared_writer(PROJECT_SET_ID) == "dashboard"
    w = World()
    svc = projects.StatusService(
        load=runtime._projects_load, save=runtime._projects_save, mode=lambda: "on", groups=lambda: w.groups,
        org_of=lambda o, s: o, inputs=lambda o, k, r: ({}, "f1"), launch=w.launch, run_state=lambda r: "RUNNING",
        owner=lambda: True, clock=lambda: w.now)
    svc.tick(ORG)
    assert runtime._projects_load(ORG)["lending"]["status_run"]["id"] == "job-1"
    assert svc.post(ORG, "job-1", STATUS, asks={"s1@tag:q1"})[0] == 200
    assert runtime._projects_load(ORG)["lending"]["status"]["where"]
    from tools.dashboard import jobs
    monkeypatch.setattr(jobs, "_read_rows", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        runtime._projects_load(ORG)
    monkeypatch.undo()
