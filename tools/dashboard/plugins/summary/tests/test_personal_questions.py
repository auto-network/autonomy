"""Questions in the operator's own space, which has no ledger to judge a
signature by. What the dashboard wrote there is read back; what keeps a
session's hands off is @written_by("dashboard") on the set."""
import sqlite3

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints import schemas
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 — the signed-organization fixture
from tools.graph import ops, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.org_session_presence import ORG_SESSION_PRESENCE_SET_ID
from tools.graph.schemas.registry import declared_home, declared_writer

ASK_SET_ID = schemas.ASK_SET_ID
KIND = api_auth.ApiPrincipalKind
KEY = "s1@tag:q1"
ROW = {"session": "s1", "session_ref": "s1@alpha", "ask_id": "q1", "state": "shown", "ask": "Ship it?", "options": [],
       "created_at": "2026-03-01T00:00:00Z", "updated_at": "2026-03-01T00:00:00Z", "answer": {}}
FORGED = {**ROW, "state": "answered", "answer": {"text": "forged", "delivery": "waiting"}}


def _stored():
    conn = sqlite3.connect(settings_ops._db_path("personal"))
    try:
        return conn.execute("SELECT * FROM settings WHERE set_id=? ORDER BY rowid", (ASK_SET_ID,)).fetchall()
    finally:
        conn.close()


def test_a_question_is_read_back_and_stays_in_its_own_space(org):  # noqa: F811
    store = runtime.SettingsAskStore()
    store.write("personal", KEY, ROW)
    assert store.get("personal", KEY)["ask"] == "Ship it?"
    assert [k for k, _ in store.rows("personal")] == [k for k, _ in store.current("personal")] == [KEY]
    assert store.rows(ORG) == [] and store.get(ORG, KEY) is None
    store.write(ORG, KEY, {**ROW, "ask": "Theirs?"})
    assert store.get("personal", KEY)["ask"] == "Ship it?" and store.get(ORG, KEY)["ask"] == "Theirs?"


WHO = {"a session of an organization": (KIND.ORG_SESSION, "auto-1", ORG), "a personal session": (KIND.ORG_SESSION, "auto-2", "personal"),
       "a host terminal": (KIND.LOCAL_SESSION, "host-1", None), "another member": (KIND.REMOTE_MEMBER, "persona", ORG)}


@pytest.mark.parametrize("who", list(WHO))
def test_no_settings_route_writes_a_question_there(org, who):  # noqa: F811
    """Every route that changes a Setting, on the stored question and beside it."""
    from tools.dashboard import server
    runtime.SettingsAskStore().write("personal", KEY, ROW)
    before = _stored()
    row_id = settings_ops.read_set(ASK_SET_ID, org="personal", peers=[]).members[0].id
    kind, subject, of = WHO[who]
    principal = api_auth.ApiPrincipal(kind, subject=subject, org=of)

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            scope.setdefault("state", {}).update(api_principal=principal, api_organization=asked)
            token = ops.set_caller_org(asked)
            try:
                await self.app(scope, receive, send)
            finally:
                ops.reset_caller_org(token)
    writes = [r for r in server.routes if isinstance(r, Route) and r.path.startswith("/api/graph/set") and set(r.methods or ()) & {"POST", "PUT", "PATCH", "DELETE"}]
    assert len(writes) >= 8
    body = {"set_id": ASK_SET_ID, "schema_revision": 1, "key": KEY, "payload": FORGED, "org": "personal", "state": "raw", "to_state": "curated",
            "to_rev": 1, "successor_id": None}
    refused = {}
    # A host terminal may name the space it means; a session's token says it.
    for asked in ({of} if of else {None, "personal"}):
        app = Starlette(routes=[Route(r.path, r.endpoint, methods=list(r.methods)) for r in writes])
        app.add_middleware(Stamp)
        client = TestClient(app)
        for r in writes:
            method = next(iter(set(r.methods) - {"GET", "HEAD"}))
            for key in (KEY, "s9@tag:new"):
                try:
                    got = client.request(method, r.path.replace("{id}", row_id).replace("{set_id}", ASK_SET_ID).replace("{key}", key),
                                         json={**body, "key": key})
                    said = "dashboard only" if "written only by the dashboard" in got.text else (got.status_code, got.text[:200])
                except settings_ops.ProtectedSettingError as exc:       # the server answers 403 to it
                    said = "dashboard only" if "written only by the dashboard" in str(exc) else str(exc)
                refused.setdefault(r.path, set()).add(said)
    assert _stored() == before, refused
    (key, row), = runtime.own_rows("personal", ASK_SET_ID)          # with the schema's defaults beside it
    assert key == KEY and row == {**row, **ROW, "ask_id": "q1"}
    # An organization's session doesn't find the row by its id, or hears that it is another's.
    elsewhere = lambda v: of == ORG and (v[0] == 404 or v[0] == 409 and "act in origin org" in v[1])
    why = {path: {v if v == "dashboard only" or not elsewhere(v) else "not theirs" for v in said} for path, said in refused.items()}
    assert why["/api/graph/setting"] == {"dashboard only"}
    assert not {p: v for p, v in why.items() if not v <= {"dashboard only", "not theirs"}}


def test_a_signed_row_there_is_not_ours(org):  # noqa: F811
    runtime.SettingsAskStore().write("personal", KEY, ROW)
    conn = sqlite3.connect(settings_ops._db_path("personal"))
    conn.execute("UPDATE settings SET signature='ab', signing_key='cd', signed_at='2026-03-01T00:00:00Z', terminal_persona='ef' WHERE set_id=?", (ASK_SET_ID,))
    conn.commit()
    conn.close()
    GraphDB.close_all_pooled()
    assert runtime.own_rows("personal", ASK_SET_ID) == []


def test_an_organization_without_a_ledger_gets_no_such_rule(org, tmp_path):  # noqa: F811
    GraphDB.create_org_db("unfounded", root=tmp_path / "orgs").close()
    with pytest.raises(settings_ops.SettingsUnsigned):
        runtime.SettingsAskStore().write("unfounded", KEY, ROW)
    settings_ops.write_by_key(ASK_SET_ID, 1, KEY, ROW, org="unfounded")         # as it could have come there before
    assert settings_ops.read_set(ASK_SET_ID, org="unfounded", peers=[]).members
    assert runtime.own_rows("unfounded", ASK_SET_ID) == []
    with pytest.raises(Exception, match="ledger"):
        runtime.own_rows("unfounded", ASK_SET_ID, strict=True)


def test_only_sets_the_dashboard_alone_writes_are_read_there(org):  # noqa: F811
    assert declared_writer(ORG_SESSION_PRESENCE_SET_ID) is None
    with pytest.raises(RuntimeError, match="written by the dashboard alone"):
        runtime.own_rows("personal", ORG_SESSION_PRESENCE_SET_ID, strict=True)
    ours = [v for k, v in vars(schemas).items() if k.endswith("_SET_ID") and declared_home(v) == "organization"]
    assert len(ours) >= 12 and all(declared_writer(s) == "dashboard" for s in ours)


@pytest.mark.parametrize("strict", [True, False])
def test_not_knowing_who_the_operator_is_there_is_never_no_cards(org, monkeypatch, strict):  # noqa: F811
    from tools.dashboard import jobs
    runtime.SettingsAskStore().write(ORG, KEY, ROW)

    def busy(genesis):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(jobs, "operator_persona", busy)
    with pytest.raises(sqlite3.OperationalError):
        runtime.own_rows(ORG, ASK_SET_ID, strict=strict)
