"""What the operator sees and may do when a use stops itself."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agents import dispatch_db, use_gate
from tools.dashboard import api_auth, use_control
from tools.dashboard.plugins.summary import asks, librarian, runtime
from tools.graph import settings_ops
from tools.graph.schemas import use_control as schemas
from tools.graph.schemas.registry import SchemaValidationError

USE = "summary.project-status"
ORG = "autonomy"
OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="autonomy")


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    dispatch_db.init_db()
    settings: dict = {}

    def upsert(set_id, revision, key, payload, *, org):
        assert org == "personal"
        {schemas.USE_STOP_SET_ID: schemas.UseStopV1, schemas.USE_LIMIT_SET_ID: schemas.UseLimitV1}[
            set_id].validate(payload)
        settings[(set_id, key)] = payload
    monkeypatch.setattr(settings_ops, "upsert_by_key", upsert)
    monkeypatch.setattr(settings_ops, "read_set", lambda set_id, **kw: [
        SimpleNamespace(key=k, payload=v) for (s, k), v in settings.items() if s == set_id])
    monkeypatch.setattr(settings_ops, "read_set_key", lambda set_id, key, **kw: (
        {"payload": settings[(set_id, key)]} if (set_id, key) in settings else None))
    monkeypatch.setattr("tools.data_paths.resolve_store", lambda name: tmp_path / name)
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag1")
    monkeypatch.setattr(runtime, "machine_label", lambda: "SJC")
    monkeypatch.setattr(runtime, "orgs_now", lambda: runtime.page_orgs.Orgs(shown=("autonomy",), members=("autonomy",), unattended=("autonomy",)))
    monkeypatch.setattr(use_control, "_wake_queue", lambda: None)
    monkeypatch.setattr(use_control, "_retry_at", 0.0)
    store = runtime.MemoryAskStore()
    sent: list = []
    svc = asks.AskService(store, notify=lambda *a: sent.append(a) or True,
                          deliver=lambda *a: sent.append(a) or True, act=runtime._act_on_answer)
    monkeypatch.setattr(runtime, "_ASKS", svc)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    monkeypatch.setattr(runtime, "page_projects", lambda org: {})
    monkeypatch.setattr(runtime, "seen_book", lambda: SimpleNamespace(all=lambda: {}))
    for org in ("autonomy", "anchore", "personal"):
        settings[(schemas.USE_LIMIT_SET_ID, f"{org}:{USE}")] = {"per_hour": 2, "per_day": 9}
    world = type("World", (), {})()
    world.settings, world.store, world.svc, world.sent = settings, store, svc, sent
    world.cards = lambda: dict(store.rows("autonomy"))
    world.loop = lambda n=3, org=ORG, label="Project status": [
        use_gate.admit(USE, org=org, label=label).allowed for _ in range(n)]
    return world


def _client(principal):
    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})["api_principal"] = principal
            await self.app(scope, receive, send)
    app = Starlette(routes=use_control.routes)
    app.add_middleware(Stamp)
    return TestClient(app)


def test_a_stop_files_one_card_and_one_activity_run(world):
    world.loop(50)
    for _ in range(3):
        use_control.publish_pending()
    (key, row), = world.cards().items()
    assert key.startswith("dashboard@tag1:stopped-") and row["state"] == "shown"
    assert row["ask"] == "\u201cProject status\u201d stopped itself. Keep it stopped?"
    assert "It started 2 times in 1 minute. Its limit is 2 an hour." in row["why"]
    assert len(row["why"]) <= asks.WHY_MAX and row["default"] == "keep"
    conn = dispatch_db._get_conn()
    (out_dir,), = conn.execute("SELECT output_dir FROM dispatch_runs WHERE librarian_type='use_stopped'").fetchall()
    conn.close()
    run = json.load(open(f"{out_dir}/results.json"))
    assert run["outcome"] == "stopped" and run["calls"] == []
    assert world.settings[(schemas.USE_STOP_SET_ID, f"{ORG}:{USE}")]["stopped"] is True
    assert not world.sent                               # no session is written to


def _tokens_page(monkeypatch, on):
    from tools.dashboard import server
    monkeypatch.setattr(server, "_plugin_enabled_map", lambda: {"tokens": on})


def test_the_card_links_to_its_runs_on_the_day_it_stopped(world, monkeypatch):
    _tokens_page(monkeypatch, True)
    world.loop()
    use_control.publish_pending()
    row, = world.cards().values()
    at = int(use_gate.overview()[0]["at"])
    assert row["link"] == {"label": "See what it ran", "href": f"/tokens?work={USE}&at={at}"}
    assert runtime.build_state()["orgs"][0]["topics"][0]["asks"][0]["link"] == row["link"]


def test_no_link_to_a_page_that_is_switched_off(world, monkeypatch):
    _tokens_page(monkeypatch, False)
    world.loop()
    use_control.publish_pending()
    assert not next(iter(world.cards().values())).get("link")


def test_the_card_has_no_session_to_open(world):
    world.loop()
    use_control.publish_pending()
    topic, = runtime.build_state()["orgs"][0]["topics"]
    assert topic["source"] is None and topic["label"] == "Agent spend"
    assert topic["asks"][0]["ref"] is None


def test_let_it_run_again(world):
    world.loop()
    use_control.publish_pending()
    key, = world.cards()
    out = world.svc.answer("autonomy", key, "run", "", "operator")
    # with its time: a taking back names the answer it means by it
    assert out == {"status": "answered", "delivery": "delivered", "at": world.svc.card("autonomy", key)["answer"]["at"]}
    assert world.loop(3) == [True, True, False]         # the same limit still applies
    page = asks.page_ask(world.cards()[key], key)
    assert page["answer"]["work"]["state"] == "done"
    use_control.publish_pending()
    assert len(world.cards()) == 2                      # a second stop is a second card


def test_keeping_it_stopped_and_taking_an_answer_back(world):
    world.loop()
    use_control.publish_pending()
    key, = world.cards()
    world.svc.answer("autonomy", key, "keep", "", "operator")
    assert use_gate.is_stopped(USE, org=ORG)
    world.svc.revert("autonomy", key)
    world.svc.answer("autonomy", key, "run", "", "operator")
    assert not use_gate.is_stopped(USE, org=ORG)
    world.svc.revert("autonomy", key)
    assert use_gate.is_stopped(USE, org=ORG)


def test_an_answer_that_fails_is_tried_again(world, monkeypatch):
    world.loop()
    use_control.publish_pending()
    key, = world.cards()
    real = use_control.resume
    monkeypatch.setattr(use_control, "resume", lambda *a, **k: 1 / 0)
    assert world.svc.answer("autonomy", key, "run", "", "operator")["delivery"] == "waiting"
    assert "not taken effect yet" in asks.shown_work(world.cards()[key])["note"]
    monkeypatch.setattr(use_control, "resume", real)
    monkeypatch.setattr(asks, "DELIVERY_RETRY_S", 0)
    world.svc.tick("autonomy", owner="@tag1:")
    assert not use_gate.is_stopped(USE, org=ORG)


def test_a_stop_that_cannot_be_published_still_holds_and_is_retried(world, monkeypatch):
    world.loop()
    real = settings_ops.upsert_by_key
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda *a, **k: 1 / 0)
    use_control.publish_pending(now=100.0)
    assert use_gate.is_stopped(USE, org=ORG) and len(world.cards()) == 1
    monkeypatch.setattr(settings_ops, "upsert_by_key", real)
    assert use_control.publish_pending(now=130.0) == 0  # waits its minute
    use_control.publish_pending(now=161.0)
    assert world.settings[(schemas.USE_STOP_SET_ID, f"{ORG}:{USE}")]["stopped"] is True
    assert len(world.cards()) == 1


def test_a_session_may_stop_but_not_resume_or_change_a_limit(world):
    world.loop(1)
    c = _client(SESSION)
    assert c.post(f"/api/use/{USE}/stop").json() == {"org": ORG, "use": USE, "stopped": True}
    assert use_gate.is_stopped(USE, org=ORG)
    assert c.post(f"/api/use/{USE}/resume").status_code == 403
    assert c.put(f"/api/use/{USE}/limit", json={"per_hour": 99, "per_day": 99}).status_code == 403
    assert c.get("/api/use").status_code == 403         # it would show every organization's work
    assert use_gate.is_stopped(USE, org=ORG)
    use_control.publish_pending()
    assert not world.cards()                            # a person or session stopped it: no question


def test_the_operator_resumes_changes_a_limit_and_sees_the_counts(world):
    world.loop()
    use_control.publish_pending()
    c = _client(OPERATOR)
    seen, = c.get("/api/use").json()["uses"]
    assert (seen["use"], seen["last_hour"], seen["per_hour"], seen["stopped"]) == (USE, 2, 2, True)
    assert c.put(f"/api/use/{USE}/limit", json={"per_hour": 5, "per_day": 50}).status_code == 200
    assert c.put(f"/api/use/{USE}/limit", json={"per_hour": 0, "per_day": 50}).status_code == 400
    assert c.post(f"/api/use/{USE}/resume").status_code == 200
    assert world.loop(6) == [True] * 5 + [False]
    row, = [r for k, r in world.cards().items()]
    assert row["state"] == "withdrawn"                  # answered elsewhere, so the question goes
    assert c.post("/api/use/no.such/stop").status_code == 404


def test_a_generic_settings_write_is_refused():
    from tools.graph import schemas as registry
    assert registry.declared_writer(schemas.USE_STOP_SET_ID) == "dashboard"
    assert registry.declared_writer(schemas.USE_LIMIT_SET_ID) == "dashboard"
    with pytest.raises(SchemaValidationError):
        schemas.UseLimitV1.validate({"per_hour": True, "per_day": 5})


def test_question_reviews_and_pages_ask_first(world, monkeypatch):
    from tools.dashboard.plugins.summary import activity
    monkeypatch.setattr(use_gate, "limits", lambda org, use, kind: (1, 9))
    reserve = runtime._reserve_review(activity.ReviewBudget(100, stored=lambda org: 0))
    assert reserve("autonomy") == (True, "")
    ok, why = reserve("autonomy")
    assert not ok and "question reviews are stopped" in why

    svc = librarian.SummaryService(librarian.MemoryStore({"min_interval_s": 0, "enabled": True}),
                                   renderers=(librarian.EchoRenderer(), librarian.EchoRenderer()),
                                   admit=librarian._admit_page)
    svc._write_revision("autonomy", "s1", "# One", 1)
    assert svc.render_once("autonomy", "s1")
    svc._write_revision("autonomy", "s1", "# Two", 1)
    assert svc.render_once("autonomy", "s1") == []


# ── what another organization runs stays private ───────────────────────────

SECRET = "Another organization's private action"


def _all_that_sessions_can_read(world, tmp_path) -> str:
    """Autonomy's store, and this machine's run history with its files."""
    conn = dispatch_db._get_conn()
    runs = [list(r) for r in conn.execute("SELECT * FROM dispatch_runs")]
    conn.close()
    files = [p.read_text() for p in (tmp_path / "agent_runs").rglob("*") if p.is_file()]
    return json.dumps([world.cards(), runs, files])


@pytest.mark.parametrize("org", ["anchore", "personal"])
def test_nothing_about_another_organizations_work_is_written_where_autonomy_reads(world, tmp_path, monkeypatch, org):
    _tokens_page(monkeypatch, True)
    world.loop(org=org, label=SECRET)
    use_control.publish_pending()
    (key, row), = world.cards().items()
    assert row["ask"] == use_control.NAMELESS["ask"]
    world.svc.answer("autonomy", key, "run", "", "operator")
    world.svc.revert("autonomy", key)
    written = _all_that_sessions_can_read(world, tmp_path)
    for secret in (SECRET, USE, org, "2 times"):
        assert secret not in written, secret
    assert SECRET in world.settings[(schemas.USE_STOP_SET_ID, f"{org}:{USE}")]["label"]


def test_the_operators_page_names_it_and_the_answer_reaches_it(world, monkeypatch):
    _tokens_page(monkeypatch, True)
    world.loop(org="anchore", label=SECRET)
    use_control.publish_pending()
    ask = runtime.build_state()["orgs"][0]["topics"][0]["asks"][0]
    assert ask["ask"] == f"\u201c{SECRET}\u201d in Anchore stopped itself. Keep it stopped?"
    assert ask["link"]["href"].startswith(f"/tokens?work={USE}&at=")
    assert "It started 2 times" in ask["why"]
    key, = world.cards()
    world.svc.answer("autonomy", key, "run", "", "operator")
    assert not use_gate.is_stopped(USE, org="anchore")
    world.svc.revert("autonomy", key)
    assert use_gate.is_stopped(USE, org="anchore")


def test_the_card_is_answered_from_another_of_the_operators_machines(world, monkeypatch, tmp_path):
    world.loop(org="anchore", label=SECRET)
    use_control.publish_pending()
    key, = world.cards()
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "home.db")     # Home: only the replicated rows
    dispatch_db.init_db()
    assert SECRET in runtime.build_state()["orgs"][0]["topics"][0]["asks"][0]["ask"]
    world.svc.answer("autonomy", key, "run", "", "operator")
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    assert not use_gate.is_stopped(USE, org="anchore")


def test_a_session_reaches_only_its_own_organizations_uses(world):
    world.loop(1, org="anchore")
    c = _client(SESSION)
    never, elsewhere = c.post("/api/use/no.such/stop"), c.post(f"/api/use/{USE}/stop")
    named = c.post(f"/api/use/{USE}/stop?org=anchore")
    assert never.status_code == elsewhere.status_code == named.status_code == 404
    assert never.json() == elsewhere.json() == named.json()     # nothing tells it that the use exists
    assert not use_gate.is_stopped(USE, org="anchore")
    world.loop(1)
    assert c.post(f"/api/use/{USE}/stop?org=anchore").status_code == 404
    assert c.post(f"/api/use/{USE}/stop").json()["org"] == ORG
    assert not use_gate.is_stopped(USE, org="anchore")


def test_the_operator_says_which_when_several_organizations_have_it(world):
    world.loop(1)
    world.loop(1, org="anchore")
    c = _client(OPERATOR)
    unclear = c.post(f"/api/use/{USE}/stop")
    assert unclear.status_code == 409 and unclear.json()["orgs"] == ["anchore", "autonomy"]
    assert c.post(f"/api/use/{USE}/stop?org=anchore").json()["org"] == "anchore"
    assert use_gate.is_stopped(USE, org="anchore") and not use_gate.is_stopped(USE, org=ORG)
