"""The summary sets are written only by the dashboard, and read only when
signed for this dashboard's operator (security re-review, 2026-12-22).

Without this a session could forge an "answered" ask with `graph set add`
(the tick would then deliver its text as the operator's answer), or rewrite
another session's question, options or section title; and a row another
member's machine wrote would be acted on here."""
import pytest

from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints import schemas  # noqa: F401 — registers the sets
from tools.dashboard.plugins.summary.entrypoints.schemas import (
    ASK_SET_ID, GENERATION_SET_ID, OVERVIEW_SET_ID,
)
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 — the signed-organization fixture
from tools.graph import settings_ops
from tools.graph.schemas.registry import declared_writer

ASK = {"session": "s1", "session_ref": "s1@alpha", "ask_id": "q1", "state": "answered", "ask": "Ship it?",
       "options": [], "created_at": "2026-12-22T00:00:00Z", "updated_at": "2026-12-22T00:00:00Z",
       "answer": {"text": "forged", "delivery": "waiting"}}
OVERVIEW = {"session": "s1", "rev": 1, "markdown": "# x", "sha": "x", "at": "2026-12-22T00:00:00Z"}
GEN = {"session": "s1", "gen": 1, "at": "2026-12-22T00:00:00Z", "contract": "c", "mode": "keyframe",
       "outcome": "ok"}


@pytest.mark.parametrize("set_id", [ASK_SET_ID, OVERVIEW_SET_ID, GENERATION_SET_ID])
def test_declared_written_by_dashboard(set_id):
    assert declared_writer(set_id) == "dashboard"


@pytest.mark.parametrize("set_id,row", [(ASK_SET_ID, ASK), (OVERVIEW_SET_ID, OVERVIEW), (GENERATION_SET_ID, GEN)])
def test_a_generic_settings_write_is_refused_every_verb(org, set_id, row):  # noqa: F811
    with settings_ops.generic_write():
        for write in (lambda: settings_ops.upsert_by_key(set_id, 1, "s1@tag:000001", row, org=ORG),
                      lambda: settings_ops.add_setting(set_id, 1, "s1@tag:000001", row, org=ORG),
                      lambda: settings_ops.write_by_key(set_id, 1, "s1@tag:000001", row, org=ORG)):
            with pytest.raises(settings_ops.ProtectedSettingError, match="written only by the dashboard"):
                write()
    assert runtime.own_rows(ORG, set_id) == []


def test_the_dashboards_own_write_is_read_back(org):  # noqa: F811
    store = runtime.SettingsAskStore()
    row = dict(ASK, state="shown", answer={})
    store.write(ORG, "s1@tag:q1", row)
    assert store.get(ORG, "s1@tag:q1")["state"] == "shown"
    assert [k for k, _ in store.rows(ORG, "s1@tag")] == ["s1@tag:q1"]
    assert store.rows(ORG, "s1@ta") == []          # a prefix is a whole subject, not a substring


def test_a_row_another_member_signed_is_never_acted_on(org):  # noqa: F811
    org.signer["as"] = org.other.public_hex
    settings_ops.upsert_by_key(ASK_SET_ID, 1, "s1@tag:q9", ASK, org=ORG)
    org.signer["as"] = org.member.public_hex
    assert runtime.SettingsAskStore().get(ORG, "s1@tag:q9") is None
    assert runtime.own_rows(ORG, ASK_SET_ID) == []


def test_generic_route_refuses_a_session_forging_an_ask_with_the_plugin_enabled(org, monkeypatch):  # noqa: F811
    """The live probe (merge coordinator, 2026-12-22): with the plugin ON, an
    autonomy session's `graph set add session.ask#1 … state answered` was
    accepted. Drive the real route, wrapped as the server wraps it, with the
    plugin enabled and the plugin's schemas loaded the way the loader loads
    them; the write must be refused and nothing stored."""
    import asyncio

    from tools.dashboard import api_auth, server
    from tools.dashboard.plugin_api import loader as plugin_loader

    monkeypatch.setattr(server, "_plugin_enabled_map", lambda: {"summary": True})
    d = next(p for p in plugin_loader.discover() if p.manifest.id == "summary")
    loaded = plugin_loader._resolve_entrypoints(d)
    assert loaded is not None and loaded.schemas
    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org=ORG)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: principal)
    monkeypatch.setattr(api_auth, "organization_scope_from_request", lambda request: ORG)

    class Request:
        headers, query_params, path_params, scope = {}, {}, {}, {"type": "http"}
        state = type("S", (), {"api_principal": principal, "api_organization": ORG})()

        async def json(self):
            return {"set_id": ASK_SET_ID, "schema_revision": 1, "key": "probe:x", "payload": ASK}

    handler = server._generic_settings_write(server.api_graph_setting_create)
    with pytest.raises(settings_ops.ProtectedSettingError):
        asyncio.run(handler(Request()))
    assert runtime.own_rows(ORG, ASK_SET_ID) == []
    from tools.graph import settings_ops as so
    assert so.read_set(ASK_SET_ID, org=ORG, peers=[]).members == []


def test_the_whole_life_of_questions_through_the_routes_and_signed_settings(org, monkeypatch):  # noqa: F811
    """Live bug (2026-12-22): POST /api/summary/ask returned 500 — the row
    carried fields the schema did not declare, and the service tests used an
    in-memory store that did not validate. Here every step goes through the
    real route handlers into Settings (declared-field check, schema
    validation, signing) on a signed organization, and every row is read back:
    ask, review, shown, answer, progress, done, dismiss, revert, returned
    twice then shown, withdraw, handover, adopt."""
    import asyncio
    import json

    from tools.dashboard import api_auth
    from tools.dashboard.plugins.summary import asks, librarian
    from tools.dashboard.plugins.summary.entrypoints import api

    sent = []
    svc = asks.AskService(runtime.SettingsAskStore(), notify=lambda ref, t: sent.append(t) or True,
                          deliver=lambda ref, msg, cid: sent.append(msg) or True, reviewer=None)
    monkeypatch.setattr(runtime, "_ASKS", svc)
    monkeypatch.setattr(runtime, "_SUCCESSION", None)
    monkeypatch.setattr(runtime, "orgs_now", lambda: runtime.page_orgs.Orgs(shown=(ORG,), members=(ORG,), unattended=(ORG,)))
    monkeypatch.setattr(runtime, "bind_loop", lambda loop: None)
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: sent.append(text) or True)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    monkeypatch.setattr(runtime, "session_ended", lambda name: False)
    monkeypatch.setattr(runtime, "session_is_of", lambda org, name: org == ORG and name == "s1")
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(api, "_session_label", lambda session: "Builder")
    who = {"session": "s1"}
    monkeypatch.setattr(api, "_caller_session", lambda request: (who["session"], ORG))
    operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: operator)

    class Req:
        def __init__(self, body=None, **path):
            self.body, self.path_params, self.query_params = body or {}, path, {}

        async def json(self):
            return self.body

    def call(handler, body=None, **path):
        r = asyncio.run(handler(Req(body, **path)))
        return r.status_code, json.loads(r.body)

    def row(ask_id, session="s1"):
        return svc.store.get(ORG, f"{session}@tag:{ask_id}")

    good = {"id": "q1", "section": "Lending rules", "ask": "Should overdue tools block new checkouts?", "why": "Four members have overdue tools.",
            "default": "coord", "look_first": True,
            "options": [{"id": "coord", "label": "Block them",
                         "then": {"title": "Turning the block on", "done": "Overdue tools block checkouts", "steps": ["Tell them", "Check"]}},
                        {"id": "author", "label": "Allow them", "then": {"title": "Leaving checkouts open", "quiet": True}}],
            "detail": [{"type": "text", "id": "t", "title": "Why", "body": ["x"]},
                       {"type": "quotes", "id": "q", "title": "Said", "items": [{"text": "y", "source": "you"}]},
                       {"type": "facts", "id": "f", "title": "Facts", "items": [{"label": "a", "value": "b"}]}],
            "peek": {"label": "Why", "block": "t"}}

    # ask → review → shown
    assert call(api.post_ask, good) == (200, {"status": "review", "ask": "q1"})
    assert row("q1")["state"] == "review" and row("q1")["look_first"] is True
    svc.tick(ORG)
    assert row("q1")["state"] == "shown"
    st = call(api.get_state)[1]
    assert st["orgs"][0]["topics"][0]["asks"][0]["look_first"] is True

    # answer → progress → done → dismiss
    assert call(api.post_answer, {"ask": "s1@tag:q1", "option": "coord"})[1]["delivery"] == "delivered"
    assert row("q1")["answer"]["work"]["state"] == "queued"
    assert call(api.post_progress, {"step": 1, "by": "Builder"}, ask_id="q1")[0] == 200
    assert row("q1")["answer"]["work"]["state"] == "working"
    assert call(api.post_progress, {"done": True}, ask_id="q1")[0] == 200
    assert row("q1")["answer"]["work"]["state"] == "done"
    assert call(api.post_dismiss, {"ask": "s1@tag:q1"})[1]["status"] == "dismissed"
    assert svc.card(ORG, "s1@tag:q1")["dismissed"] is True and "q1" not in [
        a["id"].split(":")[1] for t in call(api.get_state)[1]["orgs"][0]["topics"] for a in t["asks"]]

    # revert (a second question)
    call(api.post_ask, {**good, "id": "q3"})
    svc.tick(ORG)
    call(api.post_answer, {"ask": "s1@tag:q3", "option": "author"})
    assert call(api.post_revert, {"ask": "s1@tag:q3"})[1]["status"] == "reverted"
    assert row("q3")["state"] == "shown" and row("q3")["reverted"][0]["option"] == "author"

    # returned twice, then shown
    bad = {"id": "q2", "ask": "Ok?", "options": []}
    assert call(api.post_ask, bad)[1]["status"] == "returned"
    assert call(api.post_ask, bad)[1]["status"] == "returned"
    assert call(api.post_ask, bad)[1]["status"] == "shown"
    assert row("q2")["state"] == "shown" and row("q2")["returns"] == 2

    # withdraw
    call(api.post_ask, {**good, "id": "q4"})
    assert call(api.post_withdraw, ask_id="q4")[1]["status"] == "withdrawn"
    assert row("q4")["state"] == "withdrawn"

    # handover → adopt (the old session is still running, so only by name)
    call(api.post_ask, {**good, "id": "q5"})
    who["session"] = "s3"
    assert call(api.post_adopt, {"from": "s1"})[0] == 403
    who["session"] = "s1"
    assert call(api.post_handover, {"to": "s2"})[1]["named"] >= 1
    assert dict(runtime.own_rows(ORG, "session.successor"))["s1@tag"]["to"] == "s2"
    who["session"] = "s2"
    assert call(api.post_adopt, {"from": "s1"})[1]["status"] == "ok"
    assert row("q5")["adopted_by"] == "s2" and row("q5")["session_ref"] == "s2@alpha"

    # the successor sees, and reports on, what it adopted (the row keeps s1's key)
    assert "s1:q5" in [a["ask_id"] for a in call(api.get_my_asks)[1]["asks"]]
    who["session"] = "s1"
    svc.tick(ORG)
    call(api.post_answer, {"ask": "s1@tag:q5", "option": "coord"})
    who["session"] = "s2"
    assert call(api.post_progress, {"step": 2}, ask_id="q5")[0] == 200
    assert row("q5")["answer"]["work"]["state"] == "working"
    who["session"] = "s1"                             # no longer its own to report on, withdraw or resend
    assert call(api.post_progress, {"done": True}, ask_id="q5")[0] == 404
    assert call(api.post_withdraw, ask_id="q5")[1]["status"] == "missing" and call(api.post_ask, {**good, "id": "q5"})[0] == 400
    who["session"] = "s2"
    assert call(api.post_progress, {"done": True}, ask_id="s1:q5")[0] == 200
    assert row("q5")["answer"]["work"]["state"] == "done"
    call(api.post_ask, {**good, "id": "q6"})          # s2's own question, then one it adopts and withdraws
    assert call(api.post_withdraw, ask_id="q6")[1]["status"] == "withdrawn"

    # every row read back through the signed reader validates as stored
    from tools.dashboard.plugins.summary.entrypoints.schemas import SessionAskV1
    for _key, payload in runtime.own_rows(ORG, ASK_SET_ID):
        runtime.validate_row(SessionAskV1, payload)


def test_overview_and_generation_rows_validate_in_settings(org, monkeypatch):  # noqa: F811
    """The same field check for session.overview and session.summary.generation:
    the librarian's real writes into signed Settings."""
    from tools.dashboard.plugins.summary import librarian
    from tools.summaryview.renderers import EchoRenderer

    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
    store = librarian.SettingsStore()
    monkeypatch.setattr(store, "config", lambda: {**librarian.config_defaults(), "enabled": True,
                                                  "min_interval_s": 0, "debounce_s": 0})
    svc = librarian.SummaryService(store, renderers=(EchoRenderer(), EchoRenderer()))
    import asyncio
    for md in ("# Doing X\n\n## Plan\n- [ ] a\n", "# Doing X\n\n## Plan\n- [x] a\n"):
        assert asyncio.run(svc.submit(ORG, "s1", md))["status"] == "stored"
        assert svc.render_once(ORG, "s1")
    assert [r["rev"] for r in store.revisions(ORG, "s1")] == [1, 2]
    assert [g["mode"] for g in store.generations(ORG, "s1")] == ["keyframe", "delta"]


@pytest.mark.parametrize("set_id,key,row,field,value", [
    (ASK_SET_ID, "s1@tag:q1", ASK, "ask_id", "q1"),
    (OVERVIEW_SET_ID, "s1@tag:000002", OVERVIEW, "rev", 2),
    (GENERATION_SET_ID, "s1@tag:000003", GEN, "gen", 3),
])
def test_a_field_that_repeats_the_key_can_never_disagree_with_it(org, set_id, key, row, field, value):  # noqa: F811
    wrong = "other" if isinstance(value, str) else 99
    settings_ops.write_by_key(set_id, 1, key, {**row, field: wrong}, org=ORG)
    assert dict(runtime.own_rows(ORG, set_id))[key][field] == value


def test_a_clock_a_little_behind_delays_a_write_and_never_loses_it(monkeypatch):
    from tools.network.fleet_sync.compaction import WatermarkError
    tries = []

    def write(*a, **k):
        tries.append(a)
        if len(tries) < 4:
            raise WatermarkError("write refused before time 5")
    monkeypatch.setattr(settings_ops, "write_by_key", write)
    runtime.write_row("s", 1, "k", {}, org="autonomy")
    assert len(tries) == 4
    monkeypatch.setattr(runtime, "CLOCK_WAIT_S", 0.2)
    monkeypatch.setattr(settings_ops, "write_by_key", lambda *a, **k: (_ for _ in ()).throw(WatermarkError("still")))
    with pytest.raises(WatermarkError):
        runtime.write_row("s", 1, "k", {}, org="autonomy")


def test_who_reviews_unreadable_means_no_model(org, monkeypatch):  # noqa: F811
    """review_on may say that a question's text is not for the default
    provider; "can't be read" must not pass for "never set"."""
    from types import SimpleNamespace

    from tools.dashboard.plugins.summary import librarian, plan_review
    store = librarian.SettingsStore()
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(librarian, "_SERVICE", librarian.SummaryService(store))
    monkeypatch.setattr(librarian, "build_renderer", lambda *a: "openrouter")
    keys = {f"{ORG}:openrouter.api-key": "sk-x"}
    monkeypatch.setattr(librarian, "_credential_fn", lambda name: lambda: keys.get(name))
    assert runtime.reviewer(ORG) == "openrouter"                                    # never set: the default
    settings_ops.write_by_key("session.summary.config", 1, "default", {"review_on": "plan"}, org="personal")
    assert isinstance(runtime.reviewer(ORG), plan_review.PlanRenderer)

    def broken(*a, **k):
        raise OSError("database is locked")
    unusable = settings_ops.SetMembers(members=[], dropped=settings_ops.DropAccounting(beyond_window=1))
    retired = settings_ops.SetMembers(members=[], dropped=settings_ops.DropAccounting(deprecated_filtered=1))
    no_fields = SimpleNamespace(to_dict=lambda: {"default": SimpleNamespace(payload="plan")}, dropped={})
    for read, who in ((broken, None), (lambda *a, **k: unusable, None), (lambda *a, **k: no_fields, None),
                      (lambda *a, **k: retired, "openrouter")):
        monkeypatch.setattr(settings_ops, "read_set", read)
        assert runtime.reviewer(ORG) == who
        assert runtime.reviewer("beta") is None                                     # it has no key: nobody either way
        assert store.config()["review_on"] == "openrouter"                       # everything else goes on with the defaults
