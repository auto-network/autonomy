"""The scheduler simulator: plays the six user stories against the real
routes, the real engine and a validating in-memory store, on a fake
clock, and writes what the page would show (``--out``) so the page can be
rendered from it (the jsdom test, the mock-dashboard screenshots).

    python3 -m tools.dashboard.plugins.scheduler.simulate --out /tmp/sim.json

Every step asserts what it claims; a failed step exits non-zero naming it.
Nothing here touches a real store, dispatches an agent or runs a job.

The read-only "already running elsewhere" entries use the crontab the
merge coordinator reported for Home (backup-all hourly and daily, graph
sessions --all every 10 min, auto-update-image.sh 04:30, renew-tls-cert.sh
Mondays); the live page reads the machine's own crontab instead.
"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from unittest import mock

from tools.dashboard.plugins.scheduler import builtins, machines
from tools.dashboard.plugins.scheduler.engine import Engine
from tools.dashboard.plugins.scheduler.store import MemoryStore
from tools.dashboard.plugins.scheduler.tests import helpers as h

UTC = timezone.utc
ORG = "autonomy"
#: Monday 2026-11-23, 16:00 UTC (the release planner's declared default,
#: graph://e16796cf-d15): the last full week, so the page's "ago" and
#: "next" read naturally today.
MONDAY_SLOT = datetime(2026, 11, 23, 16, 0, tzinfo=UTC)

HOME_CRONTAB = """\
0 * * * * /opt/autonomy/tools/graph/backup-all.sh hourly >> /opt/autonomy/data/logs/backup.log 2>&1
0 3 * * * /opt/autonomy/tools/graph/backup-all.sh daily >> /opt/autonomy/data/logs/backup.log 2>&1
*/10 * * * * cd /opt/autonomy && graph sessions --all >/dev/null 2>&1
30 4 * * * /opt/autonomy/agents/auto-update-image.sh >> /opt/autonomy/data/logs/image.log 2>&1
0 3 * * 1 /opt/autonomy/tools/dashboard/renew-tls-cert.sh >> /opt/autonomy/data/logs/tls.log 2>&1
"""

GIT_MIRROR = {
    "title": "Git mirror refresh",
    "summary": "Refreshes the host-held git mirror folder (auto-7hn16), replacing its cron line.",
    "category": "git",
    "trigger": {"kind": "schedule", "every_min": 360},
    "target": {"type": "job", "job": "autonomy-developer:git-mirror"},
}


class Story:
    def __init__(self, code: str, title: str, quote: str, test: str):
        self.code, self.title, self.quote, self.test = code, title, quote, test
        self.steps: list[dict] = []

    def check(self, what: str, ok: bool, seen=None) -> None:
        self.steps.append({"what": what, "ok": bool(ok), "seen": seen})
        if not ok:
            raise AssertionError(f"{self.code}: {what} (saw {seen!r})")


class Clock:
    def __init__(self, at: datetime):
        self.at = at


def run() -> dict:
    store = MemoryStore(orgs=[ORG])
    clock = Clock(MONDAY_SLOT - timedelta(days=3))
    from tools.dashboard.plugins.scheduler.entrypoints import api

    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(api, "_store", store))
        stack.enter_context(mock.patch.object(api, "_now", lambda: clock.at))
        stack.enter_context(mock.patch.object(machines, "fleet",
                                              lambda: [dict(m) for m in h.FLEET]))
        stack.enter_context(mock.patch.object(machines, "local_pub", lambda: h.HOME))
        stack.enter_context(mock.patch.object(api, "identity", h._identity))
        stack.enter_context(mock.patch.object(api, "action_pin",
                                              lambda org, key: dict(h.ACTION_PIN, label=key)))
        stack.enter_context(mock.patch.object(builtins, "read_crontab",
                                              lambda: (HOME_CRONTAB, "as the coordinator reported "
                                                       "Home's crontab (simulated)")))
        unsigned = "job 'autonomy-developer:git-mirror' is not signed by this dashboard's operator"
        stack.enter_context(mock.patch.object(
            api, "problems",
            lambda org, p: [unsigned] if (p.get("target") or {}).get("job", "").endswith(
                ":git-mirror") else []))
        return _stories(api, store, clock)


def _client(api, principal, org=ORG):
    return h.principal_app(api.routes, principal, org)


def _stories(api, store, clock) -> dict:
    agent = h.org_session(ORG, "auto-1128-000556")
    operator = _client(api, h.OPERATOR)
    home = h.RecordingLauncher(machine=h.HOME)
    sjc = h.RecordingLauncher(machine=h.SJC)
    stories: list[Story] = []

    # US6 first: agents write, only the operator enables.
    us6 = Story("US6", "Agents manage tasks; only the operator enables them; all of it is audited",
                "agents definitely can control schedules. it would be nice if they needed "
                "approval to make their additions or updates or edits",
                "test_user_stories.py::test_us6_*")
    for task, payload in (("release-manager-weekly", h.RELEASE_MANAGER),
                          ("experience-review", h.EXPERIENCE_REVIEW),
                          ("git-mirror-refresh", GIT_MIRROR)):
        res = _client(api, agent).put(f"/api/scheduler/tasks/{task}", json=payload)
        us6.check(f"the release-manager session writes {task}", res.status_code == 200,
                  res.status_code)
    res = _client(api, agent).post("/api/scheduler/tasks/release-manager-weekly/enable", json={})
    us6.check("the session's enable is refused (403)", res.status_code == 403, res.status_code)
    res = operator.post("/api/scheduler/tasks/git-mirror-refresh/enable",
                        json=h.enable_body(operator, "git-mirror-refresh", h.HOME))
    us6.check("enabling an unsigned job is refused, with the reason",
              res.status_code == 409 and "not signed" in res.json()["error"], res.json())
    for task, host in (("release-manager-weekly", h.HOME), ("experience-review", h.HOME)):
        res = h.signed_post(operator, f"/api/scheduler/tasks/{task}/enable",
                            h.enable_body(operator, task, host))
        us6.check(f"the operator enables {task}, signing with their persona",
                  res.status_code == 200, res.json())

    # US2: the weekly release manager runs once at Monday 16:00 UTC.
    us2 = Story("US2", "A scheduled task runs on its schedule, exactly once",
                "a scheduled task is something that runs on a recurring schedule ... "
                "they only get dispatched once",
                "test_user_stories.py::test_us2_*")
    engines = [Engine(store, home, machine=h.HOME), Engine(store, sjc, machine=h.SJC)]
    for minute in range(-3, 15):
        clock.at = MONDAY_SLOT + timedelta(minutes=minute)
        for engine in engines:
            engine.tick(clock.at)
        if minute == 5:
            engines[0] = Engine(store, home, machine=h.HOME)   # a restart
    us2.check("Home started graph release run's job once at 16:00 UTC, across a restart",
              len(home.starts) == 1 and home.starts[0]["run_id"].endswith("20261123T1600Z"),
              [s["run_id"] for s in home.starts])
    us2.check("SJC, also running the engine, started nothing", sjc.starts == [], sjc.starts)
    home.outcomes[f"autonomy-developer:release-run:{home.starts[0]['run_id']}"] = \
        ("succeeded", "exit 0: release session auto-1123-170004 started")
    clock.at = MONDAY_SLOT + timedelta(minutes=16)
    engines[0].settle(clock.at)

    # US3: the experience reviewer as a pipeline.
    us3 = Story("US3", "A pipeline runs when its event happens; librarians are pipelines",
                "a pipeline is something that runs in response to some event ... "
                "librarians are really just a form of pipeline",
                "test_user_stories.py::test_us3_*")
    finished = [("auto-1123-1702", "DONE"), ("auto-1123-1702", "DONE"), ("auto-1123-1715", "FAILED"),
                ("auto-1123-1731", "DONE")]
    for i, (run_id, status) in enumerate(finished):
        clock.at = MONDAY_SLOT + timedelta(minutes=20 + 5 * i)
        engines[0].on_event("run_finished", {"run_id": run_id, "status": status,
                                             "action": "bead", "org": ORG,
                                             "lineage": [run_id]},
                            org=ORG, now=clock.at)
    reviews = [s for s in home.starts if s["task"] == "experience-review"]
    us3.check("two DONE runs gave two reviews; the replay and the FAILED run gave none",
              len(reviews) == 2, [s["run_id"] for s in reviews])
    own = f"agentic-{reviews[0]['run_id']}"
    engines[0].on_event("run_finished", {"run_id": own, "status": "DONE", "action": "bead",
                                         "lineage": [own, "scheduler:experience-review"]},
                        org=ORG, now=clock.at)
    us3.check("its own review finishing does not start another (no loops)",
              len([s for s in home.starts if s["task"] == "experience-review"]) == 2,
              len(home.starts))
    for s in reviews:
        home.outcomes[f"agentic-{s['run_id']}"] = ("succeeded", "DONE")
    clock.at = MONDAY_SLOT + timedelta(minutes=50)
    engines[0].settle(clock.at)

    # US5: which account, and why.
    us5 = Story("US5", "A task runs on a named account, or the pool's best-ranked one",
                "with specific tokens. They could potentially draw from a pool of available "
                "tokens and select the highest-ranked one",
                "test_user_stories.py::test_us5_*")
    runs = store.runs(ORG, "experience-review")
    us5.check("each pipeline run records the account the ranking chose, and why",
              all(r["account"].get("method") == "headroom" for r in runs.values()),
              [r["account"] for r in runs.values()])

    # US4: host allocation — move the release manager to SJC.
    us4 = Story("US4", "A task is allocated to a specific host",
                "those tasks can be allocated to run on specific hosts",
                "test_user_stories.py::test_us4_*")
    res = h.signed_post(operator, "/api/scheduler/tasks/release-manager-weekly/enable",
                        h.enable_body(operator, "release-manager-weekly", h.SJC))
    us4.check("the operator moves the weekly release manager to SJC", res.status_code == 200,
              res.json())
    res = h.signed_post(operator, "/api/scheduler/tasks/release-manager-weekly/enable",
                        h.enable_body(operator, "release-manager-weekly", h.HOME))
    us4.check("and back to Home (a host outside the fleet is refused: tested)",
              res.status_code == 200, res.json())

    # US6 continued: an agent's edit waits for review.
    edited = {**h.RELEASE_MANAGER, "summary": h.RELEASE_MANAGER["summary"]
              + " Now also posts the notes to the release channel.",
              "trigger": {**h.RELEASE_MANAGER["trigger"], "at": ["17:00"]}}
    clock.at = MONDAY_SLOT + timedelta(hours=2)
    res = _client(api, agent).put("/api/scheduler/tasks/release-manager-weekly", json=edited)
    us6.check("an agent's later edit is saved as a change waiting for review",
              res.json().get("pending_change") is True, res.json())

    # US1: everything in one place.
    us1 = Story("US1", "Every recurring task and pipeline is visible in one place",
                "a plugin that manages all scheduled tasks and all pipelines ... how many "
                "different places in the product do we deal with recurring tasks",
                "test_user_stories.py::test_us1_*")
    overview = operator.get("/api/scheduler/overview").json()
    ids = {b["id"] for b in overview["builtins"]}
    us1.check("the scheduler's three tasks are listed", len(overview["tasks"]) == 3,
              [t["id"] for t in overview["tasks"]])
    us1.check("the host crontab lines, dashboard loops and librarians are listed read-only",
              {"backup-hourly", "graph-sessions-ingest", "harness-usage-poll",
               "librarian-review-report"} <= ids and all(b["read_only"] for b in overview["builtins"]),
              sorted(ids))
    stories += [us1, us2, us3, us4, us5, us6]

    details = {t["id"]: operator.get(f"/api/scheduler/tasks/{t['id']}").json()
               for t in overview["tasks"]}
    return {"generated_at": clock.at.isoformat(), "overview": overview, "details": details,
            "stories": [{"code": s.code, "title": s.title, "quote": s.quote, "test": s.test,
                         "steps": s.steps} for s in sorted(stories, key=lambda s: s.code)]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", help="write the result JSON here")
    args = parser.parse_args(argv)
    try:
        result = run()
    except AssertionError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    for story in result["stories"]:
        print(f"{story['code']} {story['title']}")
        for step in story["steps"]:
            print(f"   {'✓' if step['ok'] else '✗'} {step['what']}")
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(result, fh, indent=2, default=str)
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
