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

ASK = {"session": "s1", "session_ref": "s1@SJC", "ask_id": "q1", "state": "answered", "ask": "Ship it?",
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
