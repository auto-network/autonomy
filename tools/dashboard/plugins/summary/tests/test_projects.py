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
STATUS = {"about": "Overdue tools kept leaving with people who had not brought the last one back. The desk now asks for it first, and a volunteer can "
                   "still allow one more day when there is a reason.",
          "where": {"text": "The desk blocks overdue tools; volunteers are next.", "refs": REF},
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


def test_the_hard_stop_is_reported_once(w):
    w.on = "manual"
    w.svc.tick("autonomy")                                       # the project is there
    w.on = "on"
    for i in range(status_limits.PER_PROJECT_PER_DAY + 3):       # only somebody who asks every 15 minutes gets there
        w.print = f"f{i}"
        w.svc.start("autonomy", "lending", asked=True)
        if len(w.launched) == i + 1:
            assert w.post(caller=f"job-{i + 1}")[0] == 200
        w.now += status_limits.FLOOR_S
    assert len(w.launched) == status_limits.PER_PROJECT_PER_DAY
    assert w.limits_hit == [("autonomy", "Lending rules", "40 runs in 24 hours for this project")]


def test_after_eight_runs_it_goes_on_more_slowly_and_the_operator_need_not_wait_longer(w):
    w.on = "manual"
    w.svc.tick("autonomy")                                       # the project is there
    w.on = "on"
    def one(i, **asked):
        w.print = f"f{i}"
        w.svc.start("autonomy", "lending", **asked)
        ran = len(w.launched) == i + 1
        if ran:
            assert w.post(caller=f"job-{i + 1}")[0] == 200
        return ran
    for i in range(8):
        assert one(i)
        w.now += status_limits.FLOOR_S
    began = w.now - status_limits.FLOOR_S
    assert not one(8) and w.svc.delayed() == [{"use": projects.USE, "at": began + 30 * 60}]
    assert w.svc.run_info({"lending": w.rec()}, "lending", "f8") == {"state": "idle", "why": "", "until": projects.iso(began + 30 * 60)}   # it can be asked for
    assert "until" not in w.svc.run_info({"lending": w.rec()}, "lending", "f7")         # nothing changed: none is coming
    w.on = "manual"
    assert "until" not in w.svc.run_info({"lending": w.rec()}, "lending", "f8")
    w.on = "on"
    assert one(8, asked=True)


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
    assert projects.page_status(r) is None                       # three failed tries and never a status: no card says so
    page = projects.page_status({**r, "status": {"where": "The desk is ready."}, "status_at": "2026-12-22T10:00:00Z"})
    assert page["note"] == "The last three tries failed." and page["where"] == "The desk is ready."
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
    assert s["where_refs"] == [{"label": "See the question", "href": "/summary"}]     # built here, no ids shown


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


@pytest.fixture
def trackers(monkeypatch):
    """``trackers(own)``: two organizations with a tracker each, or sharing one."""
    import sqlite3
    from tools import data_paths
    from tools.dashboard import beads_home
    from tools.dashboard.dao import beads
    rows = {"alpha": {"alpha-abc1": ["org:alpha", "urgent"], "alpha-abc2": []}, "beta": {"beta-abc1": ["org:beta"]}}

    class Cursor:
        def __init__(self, db): self.db = db
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, args): self.got = self.db.execute(sql.replace("%s", "?"), args).fetchall()
        def fetchall(self): return [dict(r) for r in self.got]

    def database(tasks):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.executescript("CREATE TABLE issues (id, status); CREATE TABLE labels (issue_id, label)")
        for i, labels in tasks.items():
            db.execute("INSERT INTO issues VALUES (?, 'open')", (i,))
            db.executemany("INSERT INTO labels VALUES (?, ?)", [(i, x) for x in labels])
        return type("Conn", (), {"cursor": lambda self: Cursor(db)})()

    def use(own):
        shared = database({k: v for t in rows.values() for k, v in t.items()})
        each = {org: database(t) for org, t in rows.items()}
        monkeypatch.setattr(data_paths, "org_beads_dir", lambda org: "dir" if own else None)
        monkeypatch.setattr(beads, "_get_conn", lambda org=None: each[org] if own else shared)
        monkeypatch.setattr(beads_home, "elsewhere", lambda org: None)
    return use


@pytest.mark.parametrize("own_tracker", [True, False])
def test_a_task_is_looked_up_in_its_own_organization(trackers, own_tracker):
    """In its own tracker; in a shared one only its label says whose it is."""
    from tools.dashboard.dao import beads
    trackers(own_tracker)
    found = lambda ref, org: projects._resolver("bead", ref, org=org, asks=set(), sessions=set()) is not None
    assert found("alpha-abc1", "alpha") and found("beta-abc1", "beta")
    assert not found("beta-abc1", "alpha") and not found("alpha-abc1", "beta")
    assert found("alpha-abc2", "alpha") is own_tracker
    # The same for a task a session links ("You asked for").
    assert beads.get_bead_statuses(["alpha-abc1", "beta-abc1"], org="alpha") == {"alpha-abc1": "open"}


def test_a_task_that_cannot_be_read_is_not_a_task_that_does_not_exist(monkeypatch):
    """Both lines are left out, each with its own reason; a second reference
    that resolves keeps the line."""
    reads, away = [], [True]

    def read(org, ids):
        reads.append(ids)
        if away[0]:
            raise RuntimeError("the machine that holds the tasks did not say")
        return {}
    monkeypatch.setattr(runtime, "_read_task_statuses", read)
    line = lambda text, *refs: {"text": text, "refs": [{"kind": k, "ref": r} for k, r in refs]}
    check = lambda *lines: projects.check_status({"next": list(lines)}, org="autonomy", asks={"a1"}, sessions=set())
    out, dropped = check(line("Away", ("bead", "auto-away1")), line("Also", ("bead", "auto-away2")),
                         line("Kept", ("bead", "auto-away1"), ("ask", "a1")))
    assert [x["text"] for x in out["next"]] == ["Kept"]
    for name in ("Away", "Also"):
        assert "can't be read just now" in next(d for d in dropped if name in d)
    assert len(reads) == 1                                      # not waited for again, line after line
    away[0] = False
    _out, dropped = check(line("No such", ("bead", "auto-none1")))
    assert "no reference that resolves" in next(d for d in dropped if "No such" in d)


def test_commits_are_matched_by_the_session_in_their_provenance(monkeypatch):
    out = ("a" * 40 + "\x1f2026-12-22T21:00:00+00:00\x1fOurs\x1fautonomy://persona/s1/12\x1e\n"
           + "b" * 40 + "\x1f2026-12-22T21:00:00+00:00\x1fTheirs\x1fautonomy://persona/s10/3\x1e\n"
           + "c" * 40 + "\x1f2026-12-22T21:00:00+00:00\x1fUnsigned s1\x1f\x1e\n"
           + "d" * 40 + "\x1f2026-12-22T21:00:00+00:00\x1fAnother organization's s1\x1fautonomy://persona2/s1/4\x1e\n")
    monkeypatch.setattr(projects.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": out}))
    assert [c["subject"] for c in projects.landed_commits({"persona"}, {"s1"})] == ["Ours"]
    assert projects.landed_commits(set(), {"s1"}) == []          # who the operator is there isn't known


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


def test_a_link_that_only_opens_a_search_is_not_shown():
    see, find = {"label": "See the question", "href": "/summary"}, {"label": "See the change", "href": "/search?q=abc"}
    page = projects.page_status({"status": {"where": "Ready.", "changed": [{"text": "On at the desk.", "refs": [find, see]}, {"text": "Fixed.", "refs": [find]}]}})
    assert [x["refs"] for x in page["changed"]] == [[see], []] and page["next"] == []


def test_the_page_groups_by_project_with_its_status_first_seen_like_a_card(page, w):
    e = page
    e.svc.submit("autonomy", "s2", "s2@beta", "B", dict(GOOD, id="q2", section="Lending"), subject="s2@tag")
    e.svc.submit("autonomy", "z3", "z3@beta", "B", dict(GOOD, id="q3", section="Alone"), subject="z3@tag")
    e.svc.tick("autonomy")
    assert len(e.topics()) == 3                                   # no projects yet: a section per session
    w.groups[0]["members"].append({"session": "s2@pub"})
    w.svc.tick("autonomy")
    t = {x["label"]: x for x in e.topics()}
    assert set(t) == {"Lending rules", "Alone"} and len(t["Lending rules"]["asks"]) == 2
    first = t["Lending rules"]                                    # nothing written yet: no card, only that one can be asked for
    assert "status" not in first and first["run"] == {"state": "idle", "why": ""}
    assert t["Lending rules"]["now"] == ""                        # its marks say how many there are
    assert w.svc.start("autonomy", "lending")[0] and w.post()[0] == 200
    s = next(x for x in e.topics() if x["label"] == "Lending rules")
    assert s["run"]["state"] == "idle" and s["id"] == "p-lending" and s["status"]["where"].startswith("The desk") and s["status"]["seen_at"] is None
    assert runtime.mark_seen("status:p-lending", "2999-01-01T00:00:00Z")
    assert e.topics()[0]["status"]["seen_at"] == s["status"]["at"]
    assert runtime.mark_seen("status:p-nope", "2999-01-01T00:00:00Z") is False
    w.on = "off"                                # written before it was switched off, or by somebody else: still shown, and nobody is asked to write it
    t = e.topics()[0]
    assert t["id"] == "p-lending" and t["status"]["where"].startswith("The desk") and "run" not in t


def test_a_project_with_nothing_on_it_is_quiet_and_comes_last(page, w):
    w.groups.insert(0, {"slug": "attic", "name": "Attic", "members": [{"session": "s9@pub"}]})
    w.svc.tick("autonomy")
    ts = page.topics()
    assert [t["label"] for t in ts] == ["Lending rules", "Attic"]
    assert ts[1]["asks"] == [] and "status" not in ts[1] and ts[1]["now"] == "" and ts[1]["run"]["state"] == "idle"
    assert w.svc.start("autonomy", "attic")[0]                   # being written: still not a card
    assert "status" not in page.topics()[1] and page.topics()[1]["run"]["state"] == "writing"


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
        "option": "coord", "label": "Block them", "at": asks.now_iso(), "by": "librarian", "reason": "It can be undone."}))
    w.svc.tick("autonomy")
    w.svc.start("autonomy", "lending")
    w.post()
    d = page.topics()[0]["status"]["decided"]
    assert [x["text"] for x in d] == [GOOD["ask"] + " Block them. It can be undone."] and d[0]["refs"] == []     # its session is the one the card's box writes to


def test_every_question_decided_without_them_can_be_found_and_dismissed(page, monkeypatch):
    """In a section without a status, or whose status they put away, and for
    sessions in no section, which share one (OD-149)."""
    row = page.store.get("autonomy", "s1@tag:q1")
    monkeypatch.setattr(runtime, "RECEIPT_DAYS", 36500)
    monkeypatch.setattr(runtime, "_SEEN", None)
    monkeypatch.setattr(api, "MOCK", True)
    monkeypatch.setattr(runtime, "page_projects", lambda org: {"lending": {"name": "Lending desk", "members": [{"session": "s1@x", "last_seen": 1}]}})
    monkeypatch.setattr(runtime, "run_info", lambda *a: None)
    http = TestClient(Starlette(routes=api.routes))

    def decide(session, n, name):
        page.store.write("autonomy", f"{session}@tag:{name}", dict(row, session=session, session_ref=f"{session}@alpha", ask_id=name, ask=f"Question {name}?", state="decided",
                         decided={"option": "coord", "label": "Block them", "at": f"2026-12-22T20:{n:02d}:00Z", "by": "librarian", "reason": "It can be undone."}))

    def cards():
        return {t["title"]: t["status"] for t in page.topics() if t.get("status")}

    def dismiss(title):
        t = next(t for t in page.topics() if t["title"] == title)
        assert http.post("/api/summary/dismiss", json={"ask": "status:" + t["id"], "at": t["status"]["at"]}).status_code == 200
    for n in range(5):
        decide("s1", n, f"d{n}")
    decide("loner", 9, "alone"), decide("another", 8, "too")
    name = "Lending desk"
    assert set(cards()) == {name, "Other work"}
    assert cards()[name]["where"] == "5 questions were decided without you"
    assert [x["text"] for x in cards()[name]["decided"]] == [f"Question d{n}? Block them. It can be undone." for n in (4, 3, 2, 1, 0)]
    assert [x["text"][:14] for x in cards()["Other work"]["decided"]] == ["Question alone", "Question too? "]
    assert all(c["seen_at"] == c["at"] for c in cards().values())                       # nothing glows for it
    dismiss(name), dismiss("Other work")
    assert cards() == {}
    decide("s1", 30, "later")
    assert [x["text"][:15] for x in cards()[name]["decided"]] == ["Question later?"]


def test_what_is_decided_after_a_status_was_dismissed_shows_without_it(page, w, monkeypatch):
    monkeypatch.setattr(runtime, "_SEEN", None)
    w.svc.tick("autonomy")
    w.svc.start("autonomy", "lending")
    w.post()
    [t] = [t for t in page.topics() if t.get("status")]
    assert runtime.dismiss_status("status:" + t["id"], t["status"]["at"]) and not [t for t in page.topics() if t.get("status")]
    row = page.store.get("autonomy", "s1@tag:q1")
    page.store.write("autonomy", "s1@tag:q1", dict(row, state="decided", decided={"option": "coord", "label": "Block them", "at": "2999-01-01T00:00:00Z", "by": "librarian"}))
    [t] = [t for t in page.topics() if t.get("status")]
    assert t["status"]["where"] == "1 question was decided without you" and t["status"]["changed"] == []
    assert runtime.dismiss_status("status:" + t["id"], t["status"]["at"]) and not [t for t in page.topics() if t.get("status")]


def test_a_dismissed_question_is_never_told_as_a_decision():
    """To the two jobs that write about the work it says what happened, and
    gives them nothing they could take for an answer."""
    from tools.dashboard.plugins.summary import overview
    e = Env()
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.svc.dismiss("autonomy", "s1@tag:q1", GOOD["ask"], "op")
    rows, rec = e.svc.view("autonomy"), {"name": "Desk", "members": [{"session": "s1@x", "last_seen": 1}]}
    given, _ = projects.material("autonomy", "desk", rec, rows=rows, commits=[], overviews={}, seen_at=None)
    [q] = given["questions"]
    assert q["state"] == asks.DISMISSED_STATE and (q["answer"], q["work"], q["steps"], q["last_update"]) == ("", "", [], {})
    assert "Dismissed" not in json.dumps(given) and "decided without" not in json.dumps(given)
    for action in (projects.ACTION, overview.ACTION):
        assert "never report it as a decision" in action["prompt_template"]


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


@pytest.fixture
def fleet(org, monkeypatch):  # noqa: F811
    """Two machines, "here" and "there", and a signed organization store."""
    from tools.dashboard import session_board_settings, session_presence
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.plugins.summary import asks as asks_mod
    here, there, id_there = "a" * 64, "b" * 64, "c" * 64
    monkeypatch.setattr(session_board_settings, "_local_pub", lambda: here)
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {here: "d" * 64, there: id_there})
    local = {}
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: local.get(name))
    monkeypatch.setattr(session_presence, "session_org", lambda row: row["org"])
    monkeypatch.setattr(runtime, "_PRESENT", {})
    monkeypatch.setattr(runtime, "PRESENCE_S", 0)
    store = runtime.SettingsAskStore()
    monkeypatch.setattr(runtime, "_ASKS", asks_mod.AskService(store, notify=lambda *a: True, deliver=lambda *a: True))
    f = type("F", (), dict(here=here, there=there, id_there=id_there, local=local, store=store))

    def present(name, machine_id=id_there):
        from tools.graph import settings_ops
        settings_ops.write_by_key("autonomy.org.session-presence", 1, f"{'e' * 64}:{name}", {
            "persona_pub": "f" * 64, "machine_id": machine_id, "state": "ACTIVE", "since": 1}, org=ORG)
    f.present = staticmethod(present)
    return f


def test_a_session_on_another_machine_that_never_asked_is_a_member(fleet):
    member = f"auto-1222-215645@{fleet.there}"
    assert runtime._member_org(ORG, member) is None              # unknown is not a member
    fleet.present("auto-1222-215645")
    assert runtime._member_org(ORG, member) == ORG


def test_a_name_alone_never_makes_a_member(fleet):
    fleet.present("auto-1222-000001")
    assert runtime._member_org(ORG, f"auto-1222-000001@{'9' * 64}") is None        # no machine of ours
    fleet.present("auto-1222-000002", machine_id="7" * 64)
    assert runtime._member_org(ORG, f"auto-1222-000002@{fleet.there}") is None     # same name, another machine
    fleet.local["auto-1222-000003"] = {"org": "anchore"}
    fleet.present("auto-1222-000003")
    assert runtime._member_org(ORG, f"auto-1222-000003@{fleet.here}") == "anchore"  # here, our own record decides
    assert runtime._member_org(ORG, f"auto-1222-000004@{fleet.here}") is None


def test_presence_signed_by_another_member_does_not_count(fleet, monkeypatch):
    from tools.dashboard import jobs
    fleet.present("auto-1222-215645")
    monkeypatch.setattr(jobs, "operator_persona", lambda genesis: "0" * 64)
    assert runtime._member_org(ORG, f"auto-1222-215645@{fleet.there}") is None


def test_a_question_it_asked_there_makes_a_member_too(fleet):
    row = {"session": "s1", "session_ref": "s1@beta", "ask_id": "q", "state": "shown", "ask": "Ship it?",
           "options": [], "created_at": "2026-12-22T00:00:00Z", "updated_at": "2026-12-22T00:00:00Z"}
    fleet.store.write(ORG, f"s1@{fleet.id_there[:12]}:q", row)
    assert runtime._member_org(ORG, f"s1@{fleet.there}") == ORG
    fleet.store.write(ORG, "s2@another-tag:q", dict(row, session="s2"))
    assert runtime._member_org(ORG, f"s2@{fleet.there}") is None


def test_the_whole_tick_with_the_real_stores_writes_a_project(fleet, monkeypatch):
    """Live gap (2026-12-22): "manual" was set, groups existed, and no project
    was ever written. Everything here is real but the election and the clock."""
    from tools.dashboard import session_board_settings
    from tools.dashboard.plugins.summary import librarian
    from tools.graph import settings_ops
    monkeypatch.setattr(librarian, "_SERVICE", librarian.SummaryService(librarian.SettingsStore()))
    monkeypatch.setattr(runtime, "_STATUS", None)
    monkeypatch.setattr(runtime, "_is_status_owner", lambda: True)
    settings_ops.write_by_key("session.summary.config", 1, "default", {"status_mode": "manual"}, org="personal")
    session_board_settings.upsert_group("front-page", {"name": "Front page"})
    fleet.present("auto-1222-213216")
    session_board_settings.set_session_group(f"auto-1222-213216@{fleet.there}", "front-page")
    assert runtime.status_mode() == "manual"
    runtime.status_service().tick(ORG)
    rec = runtime._projects_load(ORG)["front-page"]
    assert rec["name"] == "Front page" and projects.member_names(rec) == {"auto-1222-213216"}


def test_a_machine_that_stands_down_says_why_once(monkeypatch, caplog):
    from types import SimpleNamespace

    from tools.network import fleet_tunnel_server
    st = SimpleNamespace(allowed=False, reason="tunnel-server-unassigned")
    monkeypatch.setattr(runtime, "_OWNER_SAID", None)
    monkeypatch.setattr(fleet_tunnel_server, "state", lambda: st)
    assert [runtime._is_status_owner() for _ in range(3)] == [False] * 3
    assert [r.message for r in caplog.records].count(
        "summary: this machine does not write project status cards (tunnel-server-unassigned)") == 1
    st.allowed, st.reason = True, "selected"
    assert runtime._is_status_owner() is True and "writes" in caplog.records[-1].message


def test_a_status_held_back_says_when_it_will_start(w):
    w.svc.tick("autonomy")
    assert w.post()[0] == 200
    began = w.now
    w.print = "f2"
    w.now += 60
    assert w.svc.start("autonomy", "lending", asked=True)[0] is False and w.svc.delayed() == []   # nothing starts by itself
    w.svc.tick("autonomy")
    assert w.svc.delayed() == [{"use": projects.USE, "at": began + status_limits.FLOOR_S}]
    w.now = began + status_limits.FLOOR_S
    w.svc.tick("autonomy")
    assert len(w.launched) == 2 and w.svc.delayed() == []


def test_a_status_has_a_light_paragraph_or_says_why_not():
    good = "Members can borrow again since the scales were repaired on Tuesday. The desk still writes returns by hand, so a queue forms on Saturdays until the scanner is back."
    raw = {"where": {"text": "Borrowing works again.", "refs": [{"kind": "ask", "ref": "k"}]}, "about": good}
    one = lambda r: projects.check_status(r, org="autonomy", asks={"k"}, sessions=set())  # noqa: E731
    out, dropped = one(raw)
    assert out["about"] == good and dropped == [] and projects.page_status({"status": out})["about"] == good
    for bad in (None, "Short.", good + " See /graph/abc-1."):
        out, dropped = one({**raw, "about": bad})
        assert out["where"] and "about" not in out and len(dropped) == 1 and dropped[0].startswith("about: left out, it ")
        assert "about" not in projects.page_status({"status": out})
    assert "about" in projects.ACTION["prompt_template"]


def test_a_dismissed_status_comes_back_only_with_something_new():
    """It is written anew many times a day, mostly in other words (OD-135)."""
    c = lambda n: [{"label": "See the change", "href": f"/search?q={n}"}, {"label": "Open the session", "href": "/session/s1@A"}]  # noqa: E731
    s = [{"label": "Open the session", "href": "/session/s1@A"}]
    first = {"where": "The desk is open.", "changed": [{"text": "The scales are repaired", "refs": c("aa")}], "next": [],
             "risks": [{"text": "The spare key has not been found yet", "refs": s}]}
    a = projects.with_since(first, {}, "2026-01-01T10:00:00Z")
    away = "2026-01-01T11:00:00Z"
    assert projects.is_away(a, away) and not projects.is_away(a, "") and not projects.is_away(a, "2026-01-01T09:00:00Z")
    reworded = {"where": "Borrowing works.", "changed": [{"text": "You can weigh things at the desk again", "refs": c("aa")}],
                "next": [{"text": "A new lamp", "refs": c("zz")}], "risks": [{"text": "The spare key still has not been found", "refs": s}]}
    b = projects.with_since(reworded, a, "2026-01-01T12:00:00Z")
    assert projects.is_away(b, away) and b["changed"][0]["since"] == "2026-01-01T10:00:00Z"
    for more in ({"changed": reworded["changed"] + [{"text": "The door has a new lock", "refs": c("bb")}]},
                 {"risks": reworded["risks"] + [{"text": "Rain comes in above the workbench", "refs": s}]}):
        assert not projects.is_away(projects.with_since({**reworded, **more}, b, "2026-01-01T13:00:00Z"), away)
    # a status stored before lines had "since": the same line again is not new
    again = projects.with_since(reworded, first, "2026-01-01T12:00:00Z", "2026-01-01T10:00:00Z")
    assert again["changed"][0]["since"] == "2026-01-01T10:00:00Z" and projects.is_away(again, away)
    page = projects.page_status({"status": b, "status_at": "x"})
    assert not any("since" in x for k in projects.LISTS for x in page[k])


def test_the_operator_dismisses_a_status_and_its_section_is_quiet(page, w, monkeypatch):
    w.svc.tick("autonomy")
    w.svc.start("autonomy", "lending")
    w.post()
    key = page.topics()[0]["id"].replace("p-", "status:p-", 1)
    monkeypatch.setattr(api, "MOCK", True)
    c = TestClient(Starlette(routes=api.routes))
    shown = page.topics()[0]["status"]
    assert shown and "last" not in page.topics()[0]
    assert c.post("/api/summary/dismiss", json={"ask": key}).json() == {"ok": True, "undo_s": asks.UNDO_S}
    assert not page.topics()[0].get("status") and runtime.seen_book().all()[runtime.section_mark(runtime.STATUS_AWAY + "lending", "autonomy")]
    last = page.topics()[0]["last"]                              # an empty section can still say where it stood
    assert last["where"] == shown["where"] and last["at"] == shown["at"] and "seen_at" not in last
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [])
    for says in (3, 0, None):
        monkeypatch.setattr(runtime, "working_sessions", lambda org, says=says: lambda names: says if names == {"s1"} else 9)
        assert page.topics()[0].get("working") == says
    monkeypatch.setattr(runtime, "MOCK", True)
    assert c.post("/api/summary/dismiss", json={"ask": "status:p-nothing"}).status_code == 404
    # the mark is the time of the status they were shown, never a later one they haven't seen
    at = w.rec()["status_at"]
    monkeypatch.setattr(runtime, "_SEEN", None, raising=False)
    book = runtime.seen_book()
    marked = []
    monkeypatch.setattr(book, "put_away", lambda marks, n="": marked.extend(marks.values()))
    for sent in ("2020-01-01T00:00:00Z", "2999-01-01T00:00:00Z", ""):
        c.post("/api/summary/dismiss", json={"ask": key, "at": sent})
    assert marked == ["2020-01-01T00:00:00Z", at, at]
    monkeypatch.undo()
    runtime.flush_seen()
    assert not page.topics()[0].get("status")                   # the mark is not swept away with the old ones
