"""The Spend screen's view state, made from the three answers it joins."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents import use_gate
from tools.dashboard import openrouter_usage
from tools.dashboard.plugins.tokens import running, spend_state
from tools.dashboard.plugins.tokens.entrypoints import api
from tools.dashboard.plugins.tokens.tests.test_api import _kind, _request
from tools.dashboard.plugins.tokens.tests.test_running import _run, world  # noqa: F401

SAMPLE = Path(__file__).parent / "jsdom" / "spend_state.json"
NOW = 1_793_750_400 + 3600.0            # test_api's T0, one hour into its UTC day
READING = {"updated_at": "2026-11-04T00:30:00+00:00", "spend": {
    "usage_daily": 0.57, "usage_monthly": 0.63, "limit": 10.0, "limit_remaining": 9.37, "limit_reset": "monthly",
    "limit_by": "workspace", "resets_at": "2026-12-01T00:00:00.000Z", "balance": 10.48}}
ACCOUNTS = {"a": {"account": "a", "alias": "gmail", "harness": "claude",
                  "reading": {"weekly_used_percent": 15, "weekly_resets_at": int(NOW) + 4 * 86400}},
            "b": {"account": "b", "alias": None, "harness": "codex"}}


@pytest.fixture
def state(world, monkeypatch):  # noqa: F811
    """GET /api/tokens/spend over filled databases, on a fleet of one."""
    _kind("p1", use="session.work", session="s1", out=900)
    _kind("p2", use="bead.review", session="r1", out=100)
    _kind("p3", use=None, session="old", out=0)
    _kind("a1", paid_by="api", use="summary.question-review", cost=0.0005, run="q1")
    _kind("l1", paid_by="local", use="voice.dictation", ms=90_000, run="d1")
    conn = use_gate._connect()
    for i in range(30):
        conn.execute("INSERT INTO use_starts (org, use, kind, started_at, run_id) VALUES ('autonomy', 'bead.review', 'run', ?, ?)",
                     (NOW - 60 - i, str(i)))
    conn.close()
    monkeypatch.setattr(use_gate, "_setting", lambda *a: None)
    monkeypatch.setattr(use_gate.time, "time", lambda: NOW)
    assert not use_gate.admit("bead.review", org="autonomy", kind="run", run_id="over").allowed
    _run("q", NOW - 30, status="QUEUED", kind="agentic", source="bead.review")
    running.report_delays("status", lambda: [{"use": "summary.project-status", "at": NOW + 540}])

    async def machines():
        return [{"machine_pub": "h", "local": True, "label": "Home"}]

    async def approved():
        return ["auto-1", "auto-2"]
    from tools.graph import ops as graph_ops
    monkeypatch.setattr(graph_ops, "get_source", lambda i: {"title": i, "metadata": {"member_key": i}})
    monkeypatch.setattr(graph_ops, "read_set", lambda *a, **kw: SimpleNamespace(members=[
        SimpleNamespace(key="bead.review", payload={"label": "Code review"})]))
    monkeypatch.setattr(api, "principal_from_request", lambda r: SimpleNamespace(global_authority=True))
    monkeypatch.setattr(api, "_machines", machines)
    monkeypatch.setattr(api, "_accounts", lambda: ACCOUNTS)
    monkeypatch.setattr(openrouter_usage, "stored", lambda: READING)
    monkeypatch.setattr(running, "approved", approved)
    return json.loads(asyncio.run(api.get_spend(_request())).body)


def test_each_part_of_the_state_comes_from_its_source(state):
    uses = {(u["paid_by"], u["use"]): u for u in state["uses"]}
    assert uses["plan", "bead.review"]["label"] == "Code review" and uses["plan", "session.work"]["share"] == 0.9
    assert uses["plan", None]["label"] is None
    assert uses["api", "summary.question-review"]["cost_usd"] == 0.0005 and uses["local", "voice.dictation"]["minutes"] == 1.5
    assert state["since"] == 1_793_750_400 and state["at"] == NOW and state["complete"] is True
    assert state["accounts"] == [
        {"alias": "gmail", "harness": "claude", "used_percent": 15, "resets_at": int(NOW) + 4 * 86400},
        {"alias": None, "harness": "codex", "used_percent": None, "resets_at": None}]
    assert (state["openrouter"]["limit"], state["openrouter"]["unexplained"]) == (10.0, 0.57)     # no call names OpenRouter
    assert [(q["state"], q["label"], q["n"]) for q in state["lined"]] == [
        ("stopped", "Code review", 1), ("delayed", "Project status", 1), ("approved", "Building tasks", 2)]


def test_a_control_says_whose_count_it_shows(state):
    control, = state["stopped"]
    assert {k: control[k] for k in ("use", "org", "state", "by", "machine", "per_hour", "last_hour", "at")} == {
        "use": "bead.review", "org": "autonomy", "state": "stopped", "by": "limit", "machine": "Home", "per_hour": 30,
        "last_hour": 30, "at": NOW}
    assert next(u for u in state["uses"] if u["use"] == "bead.review")["controls"] == [control]


def test_the_page_is_tested_on_a_state_this_code_makes(state):
    """jsdom/spend_state.json is what the page test draws. If this fails, the
    state's shape or values changed: delete the file and run this again."""
    if not SAMPLE.exists():
        SAMPLE.write_text(json.dumps(state, indent=1) + "\n")
    assert json.loads(SAMPLE.read_text()) == state


def test_the_state_is_the_operators_only(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "principal_from_request", lambda r: SimpleNamespace(global_authority=False))
    assert asyncio.run(api.get_spend(_request())).status_code == 403


def _joined(*, spend=("h", "s"), runs=("h", "s"), complete=True):
    machines = [("Home", "h"), ("SJC", "s")]
    return spend_state.build(
        {**{k: {"by_use": []} for k in ("plan", "api", "local")}, "accounts": {}, "openrouter": None, "since": 0,
         "machines": [{"machine_pub": p, "reachable": p in spend} for _l, p in machines]},
        {"at": 1, "complete": complete and len(runs) == 2, "running": 1, "hours": [], "lined": [],
         "machines": [{"label": l, "machine_pub": p, "local": p == "h", "reachable": p in runs,
                       "running": 1 if p in runs else None} for l, p in machines]}, [], label_of=str)


def test_a_machine_missing_from_either_answer_is_named_with_the_part():
    assert _joined()["complete"] is True and _joined()["machines"][1] == {"label": "SJC", "running": 1, "missing": []}
    out = _joined(spend=("h",))
    assert out["complete"] is False and out["machines"][1] == {"label": "SJC", "running": 1, "missing": ["spend"]}
    out = _joined(runs=("h",))
    assert out["complete"] is False and out["machines"][1] == {"label": "SJC", "running": None, "missing": ["running"]}
    assert _joined(spend=("h",), runs=("h",))["machines"][1]["missing"] == ["running", "spend"]
    assert _joined(complete=False)["complete"] is False                 # a task tracker, not a machine
