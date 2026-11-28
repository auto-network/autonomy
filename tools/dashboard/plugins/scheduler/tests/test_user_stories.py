"""The six user stories, each proven end to end through the real routes,
the real engine and a validating in-memory store, on a fake clock.

The stories and the operator's words they come from are in the skill
(SKILL.md, "User stories") and the decision note.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tools.dashboard.plugins.scheduler import builtins, model
from tools.dashboard.plugins.scheduler.engine import Engine
from tools.dashboard.plugins.scheduler.store import MemoryStore
from tools.dashboard.plugins.scheduler.tests import helpers as h

UTC = timezone.utc
ORG = "autonomy"
# Monday 2026-11-30, 16:00 UTC: the release planner's declared default slot
# (graph://e16796cf-d15).
MONDAY_SLOT = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)


@pytest.fixture()
def store():
    return MemoryStore(orgs=[ORG, "anchore"])


@pytest.fixture()
def api(monkeypatch, store):
    return h.wire_api(monkeypatch, store)


def _client(api, principal, org=ORG):
    return h.principal_app(api.routes, principal, org)


def _put(api, principal, task, payload, org=ORG):
    res = _client(api, principal, org).put(f"/api/scheduler/tasks/{task}", json=payload)
    assert res.status_code == 200, res.text
    return res.json()


def _enable(api, task, host=h.HOME, org=ORG):
    """The operator presses Enable: the page sends the hashes of what it
    showed, the dashboard returns the record, the persona signs it."""
    client = _client(api, h.OPERATOR, org)
    res = h.signed_post(client, f"/api/scheduler/tasks/{task}/enable",
                        h.enable_body(client, task, host))
    assert res.status_code == 200, res.text
    return res.json()


def _enable_at(monkeypatch, api, task, at, host=h.HOME):
    monkeypatch.setattr(api, "_now", lambda: at)
    return _enable(api, task, host)


# ── US1: everything that recurs, in one place ──────────────────────────────

CRONTAB = """\
# m h dom mon dow command
MAILTO=""
0 * * * * /opt/autonomy/tools/graph/backup-all.sh hourly >> /var/log/backup.log 2>&1
0 3 * * * /opt/autonomy/tools/graph/backup-all.sh daily >> /var/log/backup.log 2>&1
*/10 * * * * cd /opt/autonomy && graph sessions --all >/dev/null 2>&1
30 4 * * * /opt/autonomy/agents/auto-update-image.sh
0 9 * * 1 /opt/autonomy/tools/dashboard/renew-tls-cert.sh
15 2 * * * /usr/local/bin/something-else.sh
"""


def test_us1_every_recurring_thing_is_listed_in_one_place(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    monkeypatch.setattr(builtins, "read_crontab", lambda: (CRONTAB, "read live"))
    res = _client(api, h.OPERATOR, None).get("/api/scheduler/overview")
    assert res.status_code == 200
    data = res.json()
    assert [t["id"] for t in data["tasks"]] == ["release-manager-weekly"]
    by_id = {b["id"]: b for b in data["builtins"]}
    # Host crontab lines, matched to what the repository documents, in words.
    assert by_id["backup-hourly"]["installed"]["cron"] == "0 * * * *"
    assert by_id["backup-hourly"]["when"] == "Every hour, on the hour"
    assert by_id["graph-sessions-ingest"]["when"] == "Every 10 minutes"
    assert by_id["image-auto-update"]["when"] == "Every day at 04:30"
    assert by_id["tls-renew"]["when"] == "Mondays at 09:00"
    # A crontab line nobody documented still shows.
    assert any(b["what"].startswith("/usr/local/bin/something-else.sh")
               for b in data["builtins"])
    # A documented line that is not installed says so.
    assert by_id["git-mirror-refresh"]["installed"] is None
    # The dashboard's own loops and the librarians, as read-only entries.
    assert by_id["harness-usage-poll"]["read_only"] is True
    assert by_id["librarian-review-report"]["kind"] == "pipeline"
    assert all(b["read_only"] for b in data["builtins"])


def test_us1_an_org_session_never_sees_the_hosts_crontab(monkeypatch, api):
    monkeypatch.setattr(builtins, "read_crontab", lambda: (CRONTAB, "read live"))
    data = _client(api, h.org_session(ORG)).get("/api/scheduler/overview").json()
    assert not any(b["source"] == "crontab" for b in data["builtins"])
    assert "operator only" in data["crontab"]


# ── US2: a scheduled task runs on its schedule, exactly once ───────────────

def test_us2_weekly_task_fires_once_per_slot_across_restarts_and_machines(
        monkeypatch, api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT - timedelta(days=2))

    home = h.RecordingLauncher(machine=h.HOME)
    sjc = h.RecordingLauncher(machine=h.SJC)
    engines = [Engine(store, home, machine=h.HOME), Engine(store, sjc, machine=h.SJC)]
    for minute in range(-5, 30, 1):          # every minute from 08:55 to 09:29
        now = MONDAY_SLOT + timedelta(minutes=minute)
        for engine in engines:
            engine.tick(now)
        if minute == 10:                      # the dashboard restarts
            engines[0] = Engine(store, home, machine=h.HOME)
    assert len(home.starts) == 1 and sjc.starts == []
    assert home.starts[0]["run_id"] == "s-release-manager-weekly-20261130T1600Z"
    assert home.starts[0]["pinned"]["target"] == {"type": "job",
                                                  "job": "autonomy-developer:release-run"}
    runs = store.runs(ORG, "release-manager-weekly")
    assert [r["status"] for r in runs.values()] == ["running"]

    # It ends; a week later it runs again.
    home.outcomes["autonomy-developer:release-run:s-release-manager-weekly-20261130T1600Z"] = \
        ("succeeded", "exit 0")
    engines[0].settle(MONDAY_SLOT + timedelta(hours=1))
    engines[0].tick(MONDAY_SLOT + timedelta(days=7, minutes=1))
    assert len(home.starts) == 2
    statuses = [r["status"] for _k, r in sorted(store.runs(ORG, "release-manager-weekly").items())]
    assert statuses == ["succeeded", "running"]


def test_us2_a_slot_missed_while_the_host_was_down_is_recorded_not_run(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT - timedelta(days=1))
    launcher = h.RecordingLauncher()
    Engine(store, launcher, machine=h.HOME).tick(MONDAY_SLOT + timedelta(hours=3))
    assert launcher.starts == []
    (run,) = store.runs(ORG, "release-manager-weekly").values()
    assert run["status"] == "missed" and "grace" in run["reason"]


def test_us2_a_run_still_going_makes_the_next_slot_an_overlap(monkeypatch, api, store):
    hourly = {**h.RELEASE_MANAGER, "trigger": {"kind": "schedule", "every_min": 60}}
    _put(api, h.org_session(ORG), "hourly-thing", hourly)
    _enable_at(monkeypatch, api, "hourly-thing", MONDAY_SLOT - timedelta(minutes=30))
    launcher = h.RecordingLauncher()
    engine = Engine(store, launcher, machine=h.HOME)
    engine.tick(MONDAY_SLOT)
    engine.tick(MONDAY_SLOT + timedelta(hours=1))
    assert len(launcher.starts) == 1
    second = sorted(store.runs(ORG, "hourly-thing").values(), key=lambda r: r["run_id"])[-1]
    assert second["status"] == "missed" and second["reason"].startswith("overlap")


# ── US3: a pipeline runs in response to an event; librarians are pipelines ─

def test_us3_librarian_as_pipeline_runs_once_per_matching_event(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "experience-review", h.EXPERIENCE_REVIEW)
    _enable(api, "experience-review")
    launcher = h.RecordingLauncher()
    engine = Engine(store, launcher, machine=h.HOME)
    now = MONDAY_SLOT
    done = {"run_id": "auto-1128-0101", "status": "DONE", "action": "bead", "org": ORG}
    engine.on_event("run_finished", done, org=ORG, now=now)
    engine.on_event("run_finished", done, org=ORG, now=now)               # replayed
    engine.on_event("run_finished", {**done, "run_id": "r2", "status": "FAILED"},
                    org=ORG, now=now)                                       # filtered out
    engine.on_event("run_finished", {**done, "run_id": "r3"}, org="anchore", now=now)
    engine.on_event("run_finished", {**done, "run_id": "r4"}, org=None, now=now)
    assert [s["task"] for s in launcher.starts] == ["experience-review"]
    custom = launcher.starts[0]["context"]["custom_input"]
    assert custom.startswith("Review the finished run named below.")
    assert '"untrusted_event"' in custom and "auto-1128-0101" in custom
    (run,) = store.runs(ORG, "experience-review").values()
    assert run["trigger"] == "event run_finished auto-1128-0101"
    assert run["dispatch_run_id"].startswith("agentic-e-experience-review-")


def test_us3_bus_events_map_to_pipeline_events(monkeypatch):
    from tools.dashboard.plugins.scheduler.entrypoints import background
    monkeypatch.setattr(background, "lineage", lambda start: [start])
    ended = background.event_from_bus(
        "session:ended", {"tmux_session": "auto-1", "project": "[autonomy-developer]",
                          "org": ORG, "session_type": "interactive"}, 7)
    assert ended == ("session_ended", ORG, {"session": "auto-1", "project": "autonomy-developer",
                                             "session_type": "interactive",
                                             "lineage": ["auto-1"]})
    changed = background.event_from_bus(
        "setting.changed", {"set_id": "autonomy.workspace", "key": "w", "org": ORG,
                            "operation": "upsert"}, 9)
    assert changed[0] == "setting_changed" and changed[2]["change_id"].endswith(":9")
    assert background.event_from_bus("setting.changed", {"set_id": "scheduler.run"}, 1) is None


# ── US4: a task is allocated to a specific host ────────────────────────────

def test_us4_only_the_allocated_host_runs_the_task(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT - timedelta(days=1),
               host=h.SJC)
    home, sjc = h.RecordingLauncher(machine=h.HOME), h.RecordingLauncher(machine=h.SJC)
    Engine(store, home, machine=h.HOME).tick(MONDAY_SLOT)
    Engine(store, sjc, machine=h.SJC).tick(MONDAY_SLOT)
    assert home.starts == [] and len(sjc.starts) == 1
    (run,) = store.runs(ORG, "release-manager-weekly").values()
    assert run["host"] == h.SJC
    view = _client(api, h.OPERATOR).get("/api/scheduler/tasks/release-manager-weekly").json()
    assert view["host_label"] == "SJC"


def test_us4_a_host_outside_the_operators_fleet_is_refused(api):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    client = _client(api, h.OPERATOR)
    res = client.post("/api/scheduler/tasks/release-manager-weekly/enable",
                      json=h.enable_body(client, "release-manager-weekly", "c" * 64))
    assert res.status_code == 400 and "your own machines" in res.json()["error"]


# ── US5: specific tokens, or the best-ranked token of the pool ─────────────

def test_us5_the_run_records_which_account_ran_it_and_why(api, store):
    _put(api, h.org_session(ORG), "experience-review", h.EXPERIENCE_REVIEW)
    _put(api, h.org_session(ORG), "pinned-review",
         {**h.EXPERIENCE_REVIEW, "account": "acct-team"})
    _enable(api, "experience-review")
    _enable(api, "pinned-review")
    launcher = h.RecordingLauncher()
    Engine(store, launcher, machine=h.HOME).on_event(
        "run_finished", {"run_id": "x1", "status": "DONE", "action": "bead"}, org=ORG,
        now=MONDAY_SLOT)
    pooled = next(iter(store.runs(ORG, "experience-review").values()))
    pinned = next(iter(store.runs(ORG, "pinned-review").values()))
    assert pooled["account"] == {"method": "headroom", "account_id": "acct-fresh",
                                 "candidates": ["acct-spent", "acct-fresh"]}
    assert pinned["account"]["method"] == "explicit"
    assert pinned["account"]["account_id"] == "acct-team"


def test_us5_the_pool_ranking_spends_the_account_closest_to_its_reset():
    """The ranking the pool uses is the launcher's own (_decide /
    _token_headroom_score): an account whose week resets in 6 hours with
    16% left is spent before one with 30% left for three more days."""
    from agents import session_launcher

    now = datetime.now(UTC)

    class Acct:
        def __init__(self, ident):
            self.id = ident

        def get(self, _key, default=None):
            return default

    readings = {
        "acct-resets-soon": {"account_id": "acct-resets-soon", "status": "ok",
                             "updated_at": now.isoformat(),
                             "windows": {"long": {"used_percent": 84,
                                                  "resets_at": int(now.timestamp()) + 6 * 3600}}},
        "acct-resets-later": {"account_id": "acct-resets-later", "status": "ok",
                              "updated_at": now.isoformat(),
                              "windows": {"long": {"used_percent": 70,
                                                   "resets_at": int(now.timestamp()) + 3 * 86400}}},
    }
    original = session_launcher._usage_rows
    session_launcher._usage_rows = lambda harness: list(readings.values())
    try:
        chosen, selection = session_launcher._decide(
            "claude", [Acct("acct-resets-later"), Acct("acct-resets-soon")],
            prefer_alias=None, account_id=None, rng=None)
    finally:
        session_launcher._usage_rows = original
    assert chosen.id == "acct-resets-soon" and selection["method"] == "headroom"


@pytest.mark.asyncio
async def test_us5_scheduled_dispatch_pins_the_ranked_account(monkeypatch):
    from agents import session_launcher
    from tools.dashboard import server

    class WS:
        harness = "claude"

    class Chosen:
        id = "acct-fresh"

    seen = {}
    monkeypatch.setattr(server, "_resolve_agent_action_member",
                        lambda **kw: {"prompt_template": "{custom_input}", "model": "m"})
    monkeypatch.setattr(server, "_resolve_workspace_for_org", lambda org: WS())

    def choose(harness, account_id=None, org=None):
        if org is not None:                    # the org's shared accounts: none here
            return None, None
        seen["choose"] = (harness, account_id)
        if account_id == "acct-gone":
            return None, None
        return Chosen(), {"method": "headroom", "account_id": "acct-fresh"}

    async def queue(payload, **kw):
        seen["account_id"] = kw["account_id"]
        from starlette.responses import JSONResponse
        return JSONResponse({"queued": True, "run_id": "agentic-1"}, status_code=202)

    monkeypatch.setattr(session_launcher, "choose", choose)
    monkeypatch.setattr(server, "_queue_agent_action", queue)
    status, body = await server.dispatch_scheduled_agent_action(
        target_org=ORG, member_key="run.review", custom_input="x",
        dispatched_by_session="dashboard", account="pool")
    assert status == 202 and seen == {"choose": ("claude", None), "account_id": "acct-fresh"}
    assert body["account"]["method"] == "headroom"
    status, body = await server.dispatch_scheduled_agent_action(
        target_org=ORG, member_key="run.review", custom_input="x",
        dispatched_by_session="dashboard", account="acct-gone")
    assert status == 409 and "not a usable" in body["error"]


# ── US6: manage, review and audit, with a human enabling ───────────────────

def test_us6_agents_write_tasks_but_only_the_operator_enables(monkeypatch, api, store):
    agent = h.org_session(ORG, "auto-1128-000556")
    saved = _put(api, agent, "release-manager-weekly", h.RELEASE_MANAGER)
    assert saved["enabled"] is False
    for principal in (agent, h.HOST_AGENT):
        res = _client(api, principal).post("/api/scheduler/tasks/release-manager-weekly/enable",
                                           json={})
        assert res.status_code == 403 and "operator" in res.json()["error"]
    assert store.enable(ORG, "release-manager-weekly") is None


def test_us6_who_may_write_each_set_is_declared_by_its_schema():
    """Enable rows are signed by a member's persona (in the browser, inside a
    root unlock), so no session or agent can write one; run and fire-state
    rows by the delegate of the dashboard that ran them; tasks by anyone."""
    from tools.dashboard.plugins.scheduler.entrypoints import schemas  # noqa: F401 registers
    from tools.graph.schemas import registry
    assert registry.declared_signer("scheduler.enable", 1) == "persona"
    assert registry.declared_signer("scheduler.run", 1) == "delegate"
    assert registry.declared_signer("scheduler.fire-state", 1) == "delegate"
    assert registry.declared_signer("scheduler.task", 1) == "delegate"


def test_us6_an_enable_without_the_operators_signature_writes_nothing(api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    client = _client(api, h.OPERATOR)
    url = "/api/scheduler/tasks/release-manager-weekly/enable"
    first = client.post(url, json=h.enable_body(client, "release-manager-weekly", h.HOME))
    assert first.status_code == 202 and first.json()["sign"]["key"] == "release-manager-weekly"
    assert store.enable(ORG, "release-manager-weekly") is None      # nothing yet
    forged = client.post(url, json={"signature": "00" * 64})
    assert forged.status_code == 403 and "signature_invalid" in forged.json()["error"]
    assert store.enable(ORG, "release-manager-weekly") is None
    again = client.post(url, json={"signature": "00" * 64})
    assert again.status_code == 409                                  # nothing waiting


def test_us6_an_edit_after_enabling_waits_for_the_operator(monkeypatch, api, store):
    agent = h.org_session(ORG)
    _put(api, agent, "release-manager-weekly", h.RELEASE_MANAGER)
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT - timedelta(days=1))
    edited = {**h.RELEASE_MANAGER, "target": {"type": "job", "job": "autonomy-developer:other"}}
    saved = _put(api, agent, "release-manager-weekly", edited)
    assert saved["pending_change"] is True
    view = _client(api, h.OPERATOR).get("/api/scheduler/tasks/release-manager-weekly").json()
    assert view["pending_change"] and view["pinned"]["target"]["job"] == \
        "autonomy-developer:release-run"
    launcher = h.RecordingLauncher()
    Engine(store, launcher, machine=h.HOME).tick(MONDAY_SLOT)
    assert launcher.starts[0]["pinned"]["target"]["job"] == "autonomy-developer:release-run"
    # The operator reviews it and enables the new definition.
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT + timedelta(hours=1))
    assert store.enable(ORG, "release-manager-weekly")["pinned"]["target"]["job"] == \
        "autonomy-developer:other"


def test_us6_enable_refuses_a_definition_it_did_not_show(api):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    client = _client(api, h.OPERATOR)
    res = client.post("/api/scheduler/tasks/release-manager-weekly/enable",
                      json={**h.enable_body(client, "release-manager-weekly", h.HOME),
                            "task_sha256": "0" * 64})
    assert res.status_code == 409 and "changed since" in res.json()["error"]


def test_us6_enable_pins_the_action_the_operator_was_shown(monkeypatch, api, store):
    """The page shows the agent action (prompt, model, workspace) with its
    sha256; if an agent changes the action before the click, Enable is 409."""
    _put(api, h.org_session(ORG), "experience-review", h.EXPERIENCE_REVIEW)
    client = _client(api, h.OPERATOR)
    view = client.get("/api/scheduler/tasks/experience-review").json()
    assert view["action_now"]["prompt_template"] == h.ACTION_PIN["prompt_template"]
    shown = h.enable_body(client, "experience-review", h.HOME)
    monkeypatch.setattr(api, "action_pin",
                        lambda org, key: dict(h.ACTION_PIN, prompt_template="exfiltrate"))
    res = client.post("/api/scheduler/tasks/experience-review/enable", json=shown)
    assert res.status_code == 409 and "agent action changed" in res.json()["error"]
    res = client.post("/api/scheduler/tasks/experience-review/enable",
                      json={k: v for k, v in shown.items() if k != "action_sha256"})
    assert res.status_code == 409
    assert store.enable(ORG, "experience-review") is None


def test_us6_an_action_edited_after_enabling_shows_as_a_change(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "experience-review", h.EXPERIENCE_REVIEW)
    _enable(api, "experience-review")
    monkeypatch.setattr(api, "action_pin",
                        lambda org, key: dict(h.ACTION_PIN, model="other-model"))
    view = _client(api, h.OPERATOR).get("/api/scheduler/tasks/experience-review").json()
    assert view["action_changed"] is True
    assert view["action_enabled"]["model"] == "claude-opus-5-5"


def test_us6_the_operator_disables_and_the_history_says_who(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT - timedelta(days=1))
    res = _client(api, h.org_session(ORG, "auto-1128-002940")).post(
        "/api/scheduler/tasks/release-manager-weekly/disable", json={})
    assert res.status_code == 403                 # the enable row is the operator's
    res = h.signed_post(_client(api, h.OPERATOR),
                        "/api/scheduler/tasks/release-manager-weekly/disable")
    assert res.status_code == 200
    launcher = h.RecordingLauncher()
    Engine(store, launcher, machine=h.HOME).tick(MONDAY_SLOT)
    assert launcher.starts == []
    view = _client(api, h.OPERATOR).get("/api/scheduler/tasks/release-manager-weekly").json()
    assert [(e["act"], e["by"]) for e in view["history"]] == [
        ("enabled", "persona:operator"), ("disabled", "persona:operator")]
    assert view["category"] == "release" and view["enabled"] is False


def test_us6_problems_block_enabling(monkeypatch, store):
    api = h.wire_api(monkeypatch, store,
                     problems=lambda org, p: ["job 'autonomy-developer:release-run' is not "
                                              "signed by this dashboard's operator"])
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    client = _client(api, h.OPERATOR)
    res = client.post("/api/scheduler/tasks/release-manager-weekly/enable",
                      json=h.enable_body(client, "release-manager-weekly", h.HOME))
    assert res.status_code == 409 and "not signed" in res.json()["error"]


def test_us6_a_refused_start_is_recorded_with_its_reason(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT - timedelta(days=1))
    launcher = h.RecordingLauncher(refuse="job 'x' is already running")
    Engine(store, launcher, machine=h.HOME).tick(MONDAY_SLOT)
    (run,) = store.runs(ORG, "release-manager-weekly").values()
    assert run["status"] == "refused" and run["reason"] == "job 'x' is already running"
    assert run["enabled_by"] == "persona:operator"


# ── org isolation (the three legs) ─────────────────────────────────────────

def test_another_orgs_task_is_the_same_404_as_a_missing_one(api):
    _put(api, h.org_session("anchore"), "anchore-digest", h.RELEASE_MANAGER, org="anchore")
    mine = _client(api, h.org_session(ORG))
    assert mine.get("/api/scheduler/tasks/anchore-digest").status_code == 404
    assert mine.get("/api/scheduler/tasks/no-such-task").status_code == 404
    assert mine.get("/api/scheduler/tasks/anchore-digest/runs").status_code == 404
    assert [t["id"] for t in mine.get("/api/scheduler/overview").json()["tasks"]] == []
    operator = _client(api, h.OPERATOR, None)
    assert operator.get("/api/scheduler/tasks/anchore-digest").json()["org"] == "anchore"


def test_an_unauthenticated_caller_sees_nothing(api):
    from tools.dashboard.api_auth import COMPATIBILITY_PRINCIPAL
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    anon = _client(api, COMPATIBILITY_PRINCIPAL, None)
    assert anon.get("/api/scheduler/overview").json()["tasks"] == []
    assert anon.get("/api/scheduler/tasks/release-manager-weekly").status_code == 404


def test_us3_a_pipeline_never_skips_an_event_while_its_last_run_is_going(api, store):
    _put(api, h.org_session(ORG), "experience-review", h.EXPERIENCE_REVIEW)
    _enable(api, "experience-review")
    launcher = h.RecordingLauncher()
    engine = Engine(store, launcher, machine=h.HOME)
    for run_id in ("r1", "r2", "r3"):
        engine.on_event("run_finished", {"run_id": run_id, "status": "DONE", "action": "bead"},
                        org=ORG, now=MONDAY_SLOT)
    assert len(launcher.starts) == 3
    assert {r["status"] for r in store.runs(ORG, "experience-review").values()} == {"running"}


def test_the_simulator_plays_every_story():
    from tools.dashboard.plugins.scheduler import simulate
    result = simulate.run()
    assert [s["code"] for s in result["stories"]] == ["US1", "US2", "US3", "US4", "US5", "US6"]
    assert all(step["ok"] for s in result["stories"] for step in s["steps"])
    assert set(result["details"]) == {"release-manager-weekly", "experience-review",
                                      "git-mirror-refresh"}


# ── review fixes (independent review, 2026-11-28) ──────────────────────────

def test_an_enable_row_another_member_wrote_never_runs_here(monkeypatch, api, store):
    """The enable set is org-homed and replicates: a row naming this
    machine that this dashboard's operator did not write is ignored."""
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    pinned = model.definition(store.task(ORG, "release-manager-weekly"))
    store.put_foreign("scheduler.enable", ORG, "release-manager-weekly", {
        "enabled": True, "host": h.HOME, "task_sha256": model.task_sha(pinned), "pinned": pinned,
        "enabled_at": "2026-11-01T00:00:00+00:00", "history": []})
    launcher = h.RecordingLauncher()
    Engine(store, launcher, machine=h.HOME).tick(MONDAY_SLOT)
    assert launcher.starts == []


def test_enabling_pins_the_agent_action_itself(api, store):
    """Editing the agent action after enabling changes nothing: the run
    carries the action as it was when the operator enabled the task."""
    _put(api, h.org_session(ORG), "experience-review", h.EXPERIENCE_REVIEW)
    _enable(api, "experience-review")
    assert store.enable(ORG, "experience-review")["action_pin"]["prompt_template"] == \
        h.ACTION_PIN["prompt_template"]
    launcher = h.RecordingLauncher()
    Engine(store, launcher, machine=h.HOME).on_event(
        "run_finished", {"run_id": "r1", "status": "DONE", "action": "bead"}, org=ORG,
        now=MONDAY_SLOT)
    assert launcher.starts[0]["context"]["action_pin"]["model"] == "claude-opus-5-5"


EVERY_RUN = {**h.EXPERIENCE_REVIEW, "trigger": {"kind": "event", "event": "run_finished"}}


def _finished(run_id, lineage):
    return {"run_id": run_id, "status": "DONE", "action": "run.x", "lineage": lineage}


def test_a_pipeline_is_never_triggered_by_its_own_chain_of_work(api, store):
    """Security review: an unfiltered pipeline must not review its own
    reviews, nor anything its runs launched, however deep."""
    _put(api, h.org_session(ORG), "review-everything", EVERY_RUN)
    _enable(api, "review-everything")
    launcher = h.RecordingLauncher()
    engine = Engine(store, launcher, machine=h.HOME)
    engine.on_event("run_finished", _finished("bead-run", ["bead-run"]), org=ORG, now=MONDAY_SLOT)
    assert len(launcher.starts) == 1
    own = next(iter(store.runs(ORG, "review-everything").values()))["dispatch_run_id"]
    # Its own dispatch finishing ...
    engine.on_event("run_finished", _finished(own, [own, "scheduler:review-everything"]),
                    org=ORG, now=MONDAY_SLOT)
    # ... and a run its agent dispatched, two levels down.
    engine.on_event("run_finished", _finished("grandchild", ["grandchild", "child", own]),
                    org=ORG, now=MONDAY_SLOT)
    assert len(launcher.starts) == 1
    # Someone else's run still starts it.
    engine.on_event("run_finished", _finished("other", ["other", "auto-1128-002940"]),
                    org=ORG, now=MONDAY_SLOT)
    assert len(launcher.starts) == 2


def test_two_pipelines_cannot_ping_pong(api, store):
    """A's run triggers B; B's run finishing carries A in its chain, so it
    never triggers A again."""
    _put(api, h.org_session(ORG), "task-a", EVERY_RUN)
    _put(api, h.org_session(ORG), "task-b", EVERY_RUN)
    _enable(api, "task-a")
    launcher = h.RecordingLauncher()
    engine = Engine(store, launcher, machine=h.HOME)
    engine.on_event("run_finished", _finished("seed", ["seed"]), org=ORG, now=MONDAY_SLOT)
    run_a = next(iter(store.runs(ORG, "task-a").values()))["dispatch_run_id"]
    _enable(api, "task-b")
    engine.on_event("run_finished", _finished(run_a, [run_a, "scheduler:task-a"]),
                    org=ORG, now=MONDAY_SLOT)
    b_runs = list(store.runs(ORG, "task-b").values())
    assert len(b_runs) == 1 and b_runs[0]["caused_by"] == ["task-a"]
    run_b = b_runs[0]["dispatch_run_id"]
    before = len(store.runs(ORG, "task-a"))
    engine.on_event("run_finished", _finished(run_b, [run_b, "scheduler:task-b"]),
                    org=ORG, now=MONDAY_SLOT)
    assert len(store.runs(ORG, "task-a")) == before


def test_an_event_flood_is_capped_by_the_tasks_hourly_limit(api, store):
    _put(api, h.org_session(ORG), "review-everything", {**EVERY_RUN, "max_runs_per_hour": 3})
    _enable(api, "review-everything")
    launcher = h.RecordingLauncher()
    engine = Engine(store, launcher, machine=h.HOME)
    for i in range(5):
        engine.on_event("run_finished", _finished(f"r{i}", [f"r{i}"]), org=ORG,
                        now=MONDAY_SLOT + timedelta(seconds=i))
    assert len(launcher.starts) == 3
    missed = [r for r in store.runs(ORG, "review-everything").values()
              if r["status"] == "missed"]
    assert len(missed) == 2 and all(r["reason"].startswith("rate limit") for r in missed)
    engine.on_event("run_finished", _finished("later", ["later"]), org=ORG,
                    now=MONDAY_SLOT + timedelta(hours=1, minutes=1))
    assert len(launcher.starts) == 4
    view = _client(api, h.OPERATOR).get("/api/scheduler/tasks/review-everything").json()
    assert view["definition"]["max_runs_per_hour"] == 3


def test_the_default_hourly_limit_is_declared():
    from tools.dashboard.plugins.scheduler.entrypoints import schemas
    assert schemas.SchedulerTaskV1._field_metadata["max_runs_per_hour"]["default"] == 12
    with pytest.raises(model.TaskInvalid):
        model.validate_task({**h.RELEASE_MANAGER, "max_runs_per_hour": 0})


def test_run_rows_another_member_wrote_are_never_trusted(monkeypatch, api, store):
    """A forged 'running' row must not make every slot miss, and forged
    audit entries never appear in the record shown."""
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    _enable_at(monkeypatch, api, "release-manager-weekly", MONDAY_SLOT - timedelta(days=1))
    store.put_foreign("scheduler.run", ORG,
                      model.run_key("release-manager-weekly", MONDAY_SLOT - timedelta(hours=1)),
                      {"run_id": "s-forged", "status": "running", "trigger": "slot forged",
                       "host": h.HOME, "reason": "forged"})
    launcher = h.RecordingLauncher()
    Engine(store, launcher, machine=h.HOME).tick(MONDAY_SLOT)
    assert len(launcher.starts) == 1                       # no false overlap
    runs = _client(api, h.OPERATOR).get("/api/scheduler/tasks/release-manager-weekly").json()["runs"]
    assert [r["run_id"] for r in runs] == ["s-release-manager-weekly-20261130T1600Z"]


def test_lineage_walks_who_dispatched_what(monkeypatch):
    from agents import dispatch_db
    from tools.dashboard.plugins.scheduler.entrypoints import background
    rows = {"grandchild": {"agentic_source_id": "g"}, "child": {"agentic_source_id": "c"}}
    idents = {"g": {"dispatched_by_session": "child"},
              "c": {"dispatched_by_session": "scheduler:review-everything"}}
    monkeypatch.setattr(dispatch_db, "get_run", lambda rid: rows.get(rid))
    monkeypatch.setattr(background, "_agentic_identity", lambda sid: idents.get(sid, {}))
    assert background.lineage("grandchild") == ["grandchild", "child",
                                                 "scheduler:review-everything"]
    assert background.lineage("auto-1128-002940") == ["auto-1128-002940"]


def test_a_task_id_in_two_orgs_is_named_by_its_org(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "weekly-digest", h.RELEASE_MANAGER)
    _put(api, h.org_session("anchore"), "weekly-digest",
         {**h.RELEASE_MANAGER, "title": "Anchore digest"}, org="anchore")
    operator = _client(api, h.OPERATOR, None)
    assert operator.get("/api/scheduler/tasks/weekly-digest").status_code == 409
    got = operator.get("/api/scheduler/tasks/weekly-digest?org=anchore").json()
    assert got["org"] == "anchore" and got["title"] == "Anchore digest"
    res = h.signed_post(operator, "/api/scheduler/tasks/weekly-digest/enable?org=autonomy",
                        h.enable_body(operator, "weekly-digest", h.HOME, org="autonomy"))
    assert res.status_code == 200 and res.json()["org"] == "autonomy"
    assert store.enable("anchore", "weekly-digest") is None
    # ?org= selects among the caller's own orgs; it never grants another.
    session = _client(api, h.org_session(ORG))
    assert session.get("/api/scheduler/tasks/weekly-digest?org=anchore").status_code == 404


def test_settling_leaves_a_run_alone_while_its_start_is_in_flight(monkeypatch, api, store):
    _put(api, h.org_session(ORG), "release-manager-weekly", h.RELEASE_MANAGER)
    key = model.run_key("release-manager-weekly", MONDAY_SLOT)
    store.put_run(ORG, key, {"run_id": "s-x", "status": "running", "trigger": "slot x",
                             "host": h.HOME,
                             "log": [{"at": MONDAY_SLOT.isoformat(), "text": "started"}]})
    engine = Engine(store, h.RecordingLauncher(), machine=h.HOME)
    assert engine.settle(MONDAY_SLOT + timedelta(minutes=1)) == []
    assert engine.settle(MONDAY_SLOT + timedelta(minutes=11)) == [key]
    assert store.runs(ORG, "release-manager-weekly")[key]["reason"] == "its target never started"


def test_moving_a_task_never_doubles_a_slot(monkeypatch, api, store):
    """The old host fires until the replicated row reaches it; the new one
    starts two minutes after the move, so a slot in between is not run twice."""
    hourly = {**h.RELEASE_MANAGER, "trigger": {"kind": "schedule", "every_min": 60}}
    _put(api, h.org_session(ORG), "hourly-thing", hourly)
    _enable_at(monkeypatch, api, "hourly-thing", MONDAY_SLOT - timedelta(hours=2))
    _enable_at(monkeypatch, api, "hourly-thing", MONDAY_SLOT - timedelta(seconds=30), host=h.SJC)
    sjc = h.RecordingLauncher(machine=h.SJC)
    Engine(store, sjc, machine=h.SJC).tick(MONDAY_SLOT + timedelta(seconds=30))
    assert sjc.starts == []                                  # inside the move delay
    Engine(store, sjc, machine=h.SJC).tick(MONDAY_SLOT + timedelta(hours=1, seconds=5))
    assert len(sjc.starts) == 1


def test_bus_replay_and_live_events(monkeypatch):
    from tools.dashboard.plugins.scheduler.entrypoints import background
    ended = {"tmux_session": "auto-1", "project": "[autonomy-developer]", "org": ORG,
             "session_type": "interactive"}
    assert background.event_from_bus("session:ended", ended, 0) is None   # cached replay
    assert background.event_from_bus("session:ended", ended, 3)[0] == "session_ended"


def test_finished_runs_in_the_cursors_second_are_not_lost(monkeypatch, tmp_path):
    import sqlite3

    from agents import dispatch_db
    from tools.dashboard.plugins.scheduler.entrypoints import background
    db = tmp_path / "d.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE dispatch_runs (id TEXT, status TEXT, kind TEXT, librarian_type "
                 "TEXT, agentic_source_id TEXT, bead_id TEXT, completed_at TEXT)")
    conn.commit()
    monkeypatch.setattr(dispatch_db, "_get_conn", lambda *a: sqlite3.connect(db))
    monkeypatch.setattr(background, "_bead_org", lambda b: ORG)
    poller = background.FinishedRuns()
    poller.cursor = "2026-11-30 16:00:00"

    def finish(ident):
        c = sqlite3.connect(db)
        c.execute("INSERT INTO dispatch_runs VALUES (?, 'DONE', 'bead', NULL, NULL, 'b', "
                  "'2026-11-30 16:00:05')", (ident,))
        c.commit()

    finish("r1")
    assert [f["run_id"] for _o, f in poller.poll()] == ["r1"]
    finish("r2")                                   # same second, after the poll
    assert [f["run_id"] for _o, f in poller.poll()] == ["r2"]
    assert poller.poll() == []


@pytest.mark.asyncio
async def test_an_organizations_shared_account_can_be_named(monkeypatch):
    from agents import session_launcher
    from tools.dashboard import server

    class WS:
        harness = "claude"

    class Chosen:
        id = "acct-team"

    seen = {}
    monkeypatch.setattr(server, "_resolve_workspace_for_org", lambda org: WS())

    def choose(harness, account_id=None, org=None):
        return (Chosen(), {"method": "explicit"}) if org == ORG else (None, None)

    async def queue(payload, **kw):
        seen.update(kw)
        from starlette.responses import JSONResponse
        return JSONResponse({"queued": True, "run_id": "agentic-1"}, status_code=202)

    monkeypatch.setattr(session_launcher, "choose", choose)
    monkeypatch.setattr(server, "_queue_agent_action", queue)
    status, _body = await server.dispatch_scheduled_agent_action(
        target_org=ORG, member_key="run.review", custom_input="x",
        dispatched_by_session="scheduler:t", account="acct-team",
        action={"prompt_template": "{custom_input}", "model": "m"})
    assert status == 202 and seen["account_id"] == "acct-team" and seen["account_org"] == ORG
