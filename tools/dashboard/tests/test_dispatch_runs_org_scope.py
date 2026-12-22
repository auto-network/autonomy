"""A session sees only its own organization's runs (auto-b4vpt)."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agents import dispatch_db
from tools.dashboard import api_auth
from tools.dashboard import server as srv

OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
HOST = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1")


def _session(org):
    return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=f"auto-{org}", org=org)


ROUTES = {
    "/api/timeline", "/api/timeline/stats", "/api/dispatch/runs", "/api/dispatch/runs/{run_id}/commit-detail",
    "/api/dispatch/trace/{run}", "/api/dispatch/tail/{run}", "/api/dispatch/latest/{run}",
    "/api/dispatch/status", "/api/dispatch/wait/{bead_id}", "/api/dispatch/approved",
}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """One machine with finished runs of alpha and beta, one run of each still
    going, and one run nobody recorded an organization for."""
    db, runs = tmp_path / "dispatch.db", tmp_path / "agent-runs"
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setattr(dispatch_db, "DB_PATH", db)
    monkeypatch.setattr(srv, "DB_PATH", db)
    monkeypatch.setattr(srv.dao_dispatch, "DB_PATH", db, raising=False)
    monkeypatch.setenv("DISPATCH_DB", str(db))
    monkeypatch.setattr(srv, "AGENT_RUNS_DIR", runs)
    dispatch_db.init_db()
    now = time.time()

    def run(name, org, *, bead="", done=True, n=0):
        out = runs / name
        (out / "sessions" / "p").mkdir(parents=True)
        (out / "sessions" / "p" / "t.jsonl").write_text(json.dumps({
            "type": "assistant", "timestamp": "2026-12-22T00:00:00Z",
            "message": {"id": "m", "role": "assistant", "content": [{"type": "text", "text": f"transcript of {name}"}]},
        }) + "\n")
        if org:
            (out / "sessions" / ".session_meta.json").write_text(json.dumps({"org": org}))
        dispatch_db.insert_launch_run(run_id=name, bead_id=bead, started_at=now - 60, branch="", branch_base="",
                                      image="", container_name=f"agent-{name}", output_dir=str(out))
        if done:
            dispatch_db.insert_run(run_id=name, bead_id=bead, started_at=now - 60, completed_at=now - n, status="DONE",
                                   reason=f"verdict of {name}", decision=None, commit_hash="", branch="",
                                   branch_base="", image="", container_name=f"agent-{name}", exit_code=0,
                                   output_dir=str(out))
    for i in range(3):
        run(f"beta-{i}", "beta", n=i)
    run("alpha-0", "alpha", n=9)
    run("alpha-1", "alpha", n=10, bead="auto-aaaa")
    run("nobody-0", None)
    run("alpha-live", "alpha", done=False)
    run("beta-live", "beta", done=False)
    dispatch_db.record_worktree_merge_run(commit_hash="b" * 40, commit_message="merge of beta", branch="b",
                                          branch_base="m", container_name="s", reason="r", org="beta")

    async def cli_json(cmd, *a, empty=None, beads_dir=None, **k):
        seen.append((tuple(cmd[:2]), beads_dir))
        if cmd[1] == "show":
            return [{"id": cmd[2], "labels": ["readiness:approved"]}]
        return []

    async def cli(cmd, *a, **k):
        if "agent-" in " ".join(cmd) and "--filter" in cmd and "name=agent-" in cmd:
            return "\n".join(json.dumps({"name": f"agent-{n}-live"}) for n in ("alpha", "beta")), "", 0
        return "", "", 1
    seen: list = []
    monkeypatch.setattr(srv, "run_cli_json", cli_json)
    monkeypatch.setattr(srv, "run_cli", cli)
    monkeypatch.setattr("tools.data_paths.org_beads_dir", lambda org: f"tracker-{org}" if org else None)
    monkeypatch.setattr(srv.dao_beads, "get_bead_title_priority", lambda ids: {})

    def client(principal):
        class Stamp:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    # What the identity middleware stamps for each caller.
                    scope.setdefault("state", {}).update(
                        api_principal=principal, api_organization=principal.org if principal.org_bound else None)
                await self.app(scope, receive, send)
        app = Starlette(routes=[r for r in srv.routes if getattr(r, "path", None) in ROUTES])
        assert {r.path for r in app.routes} == ROUTES
        app.add_middleware(Stamp)
        return TestClient(app)
    client.trackers = seen
    return client


def _ids(rows):
    return {r.get("run_id") or r.get("dir") or r.get("id") for r in rows}


def test_lists_hold_only_the_callers_organization(machine):
    c = machine(_session("alpha"))
    assert _ids(c.get("/api/timeline").json()) == {"alpha-0", "alpha-1"}
    assert _ids(c.get("/api/dispatch/runs").json()) == {"alpha-0", "alpha-1", "alpha-live"}
    for path in ("/api/timeline", "/api/dispatch/runs", "/api/dispatch/status"):
        body = c.get(path).text
        assert "beta" not in body and "nobody" not in body, path


def test_the_operator_sees_every_run(machine):
    for who in (OPERATOR, HOST):
        c = machine(who)
        assert _ids(c.get("/api/timeline").json()) == {
            "alpha-0", "alpha-1", "beta-0", "beta-1", "beta-2", "nobody-0", "wt-" + "b" * 12}
        assert c.get("/api/dispatch/trace/nobody-0").status_code == 200
        assert len(c.get("/api/dispatch/status").json()["containers"]) == 2


def test_limits_and_counts_describe_only_the_callers_runs(machine):
    c = machine(_session("alpha"))
    # beta's three runs are newer; a limit applied before the filter would return nothing.
    assert len(c.get("/api/timeline?limit=2").json()) == 2
    assert c.get("/api/timeline?limit=2&offset=2").json() == []
    assert c.get("/api/timeline/stats").json()["completed_count"] == 2
    assert machine(_session("gamma")).get("/api/timeline/stats").json()["completed_count"] == 0


@pytest.mark.parametrize("path", [
    "/api/dispatch/trace/{}", "/api/dispatch/tail/{}", "/api/dispatch/latest/{}",
    "/api/dispatch/runs/{}/commit-detail"])
@pytest.mark.parametrize("hidden", ["beta-0", "beta-live", "nobody-0", "wt-bbbbbbbbbbbb"])
def test_another_organizations_run_answers_as_one_that_does_not_exist(machine, path, hidden):
    c = machine(_session("alpha"))
    there, absent = c.get(path.format(hidden)), c.get(path.format("no-such-run"))
    assert (there.status_code, there.content) == (absent.status_code, absent.content)


def test_the_callers_own_run_still_opens(machine):
    c = machine(_session("alpha"))
    assert c.get("/api/dispatch/trace/alpha-0").json()["run"] == "alpha-0"
    assert c.get("/api/dispatch/trace/auto-aaaa").status_code == 200       # by bead
    assert "transcript of alpha-0" in c.get("/api/dispatch/tail/alpha-0").text
    assert "transcript of alpha-0" in c.get("/api/dispatch/latest/alpha-0").text


def test_beads_come_from_the_callers_own_tracker(machine):
    c = machine(_session("alpha"))
    assert c.get("/api/dispatch/wait/auto-aaaa").json()["run"]["id"] == "alpha-1"
    assert c.get("/api/dispatch/approved").status_code == 200
    c.get("/api/dispatch/status")
    assert {tracker for _cmd, tracker in machine.trackers} == {"tracker-alpha"}
    other = machine(_session("beta")).get("/api/dispatch/wait/auto-aaaa").json()
    assert other["state"] == "waiting" and "run" not in other


def test_a_run_cannot_move_itself_to_another_organization(machine, tmp_path):
    out = tmp_path / "agent-runs" / "alpha-live"
    (out / "sessions" / ".session_meta.json").write_text('{"org": "beta"}')
    dispatch_db.insert_run(run_id="alpha-live", bead_id="", started_at=1.0, completed_at=time.time(), status="DONE",
                           reason="", decision=None, commit_hash="", branch="", branch_base="", image="",
                           container_name="", exit_code=0, output_dir=str(out))
    assert dispatch_db.get_run("alpha-live")["org"] == "alpha"


def test_runs_recorded_before_the_column_are_filled_once(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    monkeypatch.setattr(dispatch_db, "DB_PATH", db)
    for name, files in {"launched": ("sessions/.session_meta.json", '{"org": "alpha"}'),
                        "review": ("results.json", '{"org": "beta"}'),
                        "silent": ("results.json", '{"notes": []}'), "broken": ("results.json", "[")}.items():
        path = tmp_path / name / files[0]
        path.parent.mkdir(parents=True)
        path.write_text(files[1])
    dispatch_db.init_db()
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM dispatcher_state")
    conn.execute("ALTER TABLE dispatch_runs DROP COLUMN org")
    conn.executemany("INSERT INTO dispatch_runs (id, output_dir) VALUES (?, ?)",
                     [(n, str(tmp_path / n)) for n in ("launched", "review", "silent", "broken", "gone")])
    conn.commit()
    conn.close()
    dispatch_db.init_db()
    orgs = {r["id"]: r["org"] for r in dispatch_db.list_runs()}
    assert orgs == {"launched": "alpha", "review": "beta", "silent": None, "broken": None, "gone": None}
    reads = []
    monkeypatch.setattr(dispatch_db, "org_of_run_dir", lambda p: reads.append(p))
    dispatch_db.init_db()
    assert reads == []


def test_a_run_recorded_with_a_folder_of_the_host_is_found_here(tmp_path, monkeypatch):
    """Home, 2026-12-22: 1,933 runs named /home/... paths from before the
    dashboard ran in a container, and 699 of them say whose they are."""
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "moved.db")
    monkeypatch.setattr(dispatch_db, "resolve_store", lambda name: tmp_path / name)
    for folder, org in {"run-a-20260801-000000": "alpha", "run-b": "beta"}.items():
        meta = tmp_path / "agent_runs" / folder / "sessions" / ".session_meta.json"
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"org": org}))
    dispatch_db.init_db()
    conn = sqlite3.connect(tmp_path / "moved.db")
    conn.executemany("INSERT INTO dispatch_runs (id, output_dir) VALUES (?, ?)", [
        ("run-a", "/home/someone/data/agent-runs/run-a-20260801-000000"),
        ("run-b", None), ("run-c", "/home/someone/data/agent-runs/run-c"), ("", "")])
    # The first version of the fill has already run here and missed them.
    conn.execute("DELETE FROM dispatcher_state")
    conn.execute("INSERT INTO dispatcher_state (key, value) VALUES ('runs_org_filled', '0')")
    conn.commit()
    conn.close()
    dispatch_db.init_db()
    assert {r["id"]: r["org"] for r in dispatch_db.list_runs()} == {
        "run-a": "alpha", "run-b": "beta", "run-c": None, "": None}


def test_a_session_finds_its_own_agent_action_in_the_run_list(machine):
    dispatch_db.insert_launch_run(run_id="agentic-probe-1", bead_id="", started_at=time.time(), branch="",
                                  branch_base="", image="", container_name="agentic-probe-1", output_dir="",
                                  kind="agentic", status="QUEUED", org="alpha")
    rows = machine(_session("alpha")).get("/api/dispatch/runs").json()
    assert [(r["dir"], r["status"]) for r in rows if r["kind"] == "agentic"] == [("agentic-probe-1", "QUEUED")]
    assert "agentic-probe-1" not in machine(_session("beta")).get("/api/dispatch/runs").text


def test_a_machine_without_the_organizations_tracker_still_answers(machine, monkeypatch):
    """SJC, 2026-12-22: autonomy's tracker is on Home, and `graph dispatch
    status` from a session on SJC failed with 404."""
    monkeypatch.setattr("tools.data_paths.org_beads_dir", lambda org: None)
    c = machine(_session("alpha"))
    status = c.get("/api/dispatch/status")
    assert status.status_code == 200
    assert [r["id"] for r in status.json()["running_runs"]] == ["alpha-live"]
    assert status.json()["claimed"] == status.json()["dispatching"] == []
    approved = c.get("/api/dispatch/approved")
    assert (approved.status_code, approved.json()) == (200, {"waiting": [], "blocked": []})
    assert c.get("/api/dispatch/wait/auto-aaaa").json() == {"error": "bead not found"}
    assert machine.trackers == []            # and never falls back to the shared tracker
    machine(OPERATOR).get("/api/dispatch/status")
    assert {t for _cmd, t in machine.trackers} == {None}   # which is the operator's
