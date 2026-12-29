"""Of the sets kept in the operator's own store or on this machine, a request
with a session's token changes only what the schema opens to sessions. Of the
sets kept in an organization's store it changes those listed here, and no other.
Asked of the served routes: every such set, every way of changing a row, every
caller."""
import dataclasses
import importlib
import json
import uuid
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv
from tools.graph import ops as graph_ops
from tools.graph import schemas, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas import registry

for _file in sorted((Path(srv.__file__).parent / "plugins").glob("*/entrypoints/schemas.py")):
    importlib.import_module(f"tools.dashboard.plugins.{_file.parts[-3]}.entrypoints.schemas")

KIND = api_auth.ApiPrincipalKind
OWN = api_auth.ApiPrincipal(KIND.ORG_SESSION, subject="auto-p", org="personal")
ALPHA = api_auth.ApiPrincipal(KIND.ORG_SESSION, subject="auto-a", org="alpha")
MEMBER = api_auth.ApiPrincipal(KIND.REMOTE_MEMBER, subject="m", org="alpha", persona_id="m")
SERVICE = api_auth.ApiPrincipal(KIND.EXTERNAL_SERVICE, subject="s")
OPERATOR = api_auth.ApiPrincipal(KIND.OPERATOR_COOKIE, subject="o")
TERMINAL = api_auth.ApiPrincipal(KIND.LOCAL_SESSION, subject="host-1")

#: Every set not kept in an organization's store.
SETS = {s: schemas.declared_home(s) for s in sorted({k.rsplit("#", 1)[0] for k in registry.SCHEMAS})
        if schemas.declared_home(s) != "organization"}
#: Every set kept in an organization's store.
ORG_SETS = {k.rsplit("#", 1)[0] for k, cls in registry.SCHEMAS.items()
            if schemas.declared_home(k.rsplit("#", 1)[0]) == "organization" and ".tests." not in cls.__module__}
#: What a session of the organization writes there through the general routes. A
#: set joins by hand, after a look at what is decided by it. Any other says in
#: its schema who writes it: the dashboard, the operator, or a member with their
#: signature.
OPEN_IN_ITS_ORGANIZATION = {s for names in {
    "how its workspaces are set up": """
        autonomy.capability.contract autonomy.capability.impl autonomy.capability.operation_policy
        autonomy.commit.policy autonomy.org.bootstrap-allowlist autonomy.org.capability.install
        autonomy.org.capability.primer autonomy.org.harness.account autonomy.org.primer autonomy.vault.definition
        autonomy.workspace autonomy.workspace.capability.enable autonomy.workspace.mount
        autonomy.workspace.primer autonomy.workspace.provision
    """,
    "code and its review": """
        autonomy.github.ci-source autonomy.github.credential
        autonomy.source_control.review_state autonomy.workspace.turn_correction
        autonomy.worktree.review_binding dashboard.session.crosstalk.worktree.rebase
        dashboard.session.worktree.rebase_status dashboard.worktree.terminal_fire
    """,
    "what its pages show": """
        autonomy.org.harness-usage dashboard.activity.ask dashboard.activity.ask_refresh
        dashboard.activity.ask_vote dashboard.activity.operator_dismissed dashboard.plugin
        dashboard.plugin-owned-setting dashboard.session.orientation dashboard.surface.presence
        dashboard.agent-actions dashboard.capability.host_install_state dashboard.coordinator
        dashboard.coordinator-bead dashboard.coordinator-canvas dashboard.coordinator-convergent-decision
        dashboard.coordinator-decision dashboard.coordinator-docs dashboard.coordinator-open-followup
        dashboard.coordinator-sprint dashboard.coordinator-thread dashboard.coordinator-tile
        dashboard.mission.item dashboard.nexus.scene dashboard.nexus.tile dashboard.plugin-example.record
        dashboard.presentation.deck dashboard.testing.error dashboard.testing.run dashboard.testing.telemetry
        dashboard.testing.test-observation dashboard.testing.usage dashboard.voice-notes.note
        mission.chat mission.item mission.pillar mission.registry
    """,
    "what its readers check for themselves, or that is said about the organization": """
        autonomy.host.usage autonomy.network.membership-checkpoint autonomy.network.serve-cert autonomy.org autonomy.org.fleet-reachability
        autonomy.org.ledger-event autonomy.org.member-profile autonomy.org.session-presence
        autonomy.org.session-runner autonomy.org.shared-folder autonomy.org.shared-folder-head
        autonomy.org.shared-folder-lease autonomy.org.vault.audited autonomy.org.vault.harness-credential
    """}.values() for s in names.split()}
#: What is open to a session of the operator's own space. A set joins by its
#: schema (``@sessions_may_write``) and here, by hand, after a look at what a
#: session reaches with it.
OPEN = {"autonomy.vault.audited", "dashboard.feature_flags"}
SAYS = "A session can't change this"


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("AUTONOMY_DATA_DIR", str(tmp_path))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    for org in ("alpha", "personal", "machine"):
        GraphDB.create_org_db(org).close()

    class Stamp:
        who = None

        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(api_principal=Stamp.who, api_organization=Stamp.who.org)
            token = graph_ops.set_caller_org(Stamp.who.org)
            try:
                await self.app(scope, receive, send)
            finally:
                graph_ops.reset_caller_org(token)

    app = Starlette(routes=srv.routes, exception_handlers={settings_ops.ProtectedSettingError: srv._protected_setting_handler})
    app.add_middleware(Stamp)
    client = TestClient(app, raise_server_exceptions=False)

    def call(who, method, path, body=None):
        Stamp.who = who
        return client.request(method, path, json=body)
    yield call
    GraphDB.close_all_pooled()


CHANGING = [(r.path, m) for r in srv.routes if getattr(r, "path", "").startswith("/api/graph/setting")
            for m in (r.methods or ()) if m not in ("GET", "HEAD")]


def _store(set_id):
    return "machine" if SETS.get(set_id) == "machine" else "personal"


def _put(set_id, key, payload=None, store=None):
    """A row as if it had always been there."""
    db, row = GraphDB.for_org(store or _store(set_id)), str(uuid.uuid4())
    revision = max((int(k.rsplit("#", 1)[1]) for k in registry.SCHEMAS if k.rsplit("#", 1)[0] == set_id), default=1)
    db.conn.execute("INSERT INTO settings (id, set_id, schema_revision, key, payload) VALUES (?,?,?,?,?)",
                    (row, set_id, revision, key, json.dumps(payload or {"there": 1})))
    db.conn.commit()
    return row, revision


def _rows():
    return [tuple(r) for org in ("personal", "machine", "alpha") for r in GraphDB.for_org(org).conn.execute(
        "SELECT id, set_id, key, payload, deprecated, publication_state, supersedes, excludes FROM settings ORDER BY id")]


def _every_way(ask, who, set_id, key, row, revision):
    for path, method in CHANGING:
        body = {"payload": {}, "state": "raw", "to_state": "canonical", "to_rev": revision, "set_id": set_id,
                "schema_revision": revision, "key": key}
        yield path, method, ask(who, method, path.replace("{id}", row).replace("{set_id}", set_id), body)


def test_there_are_sets_and_ways_to_ask_about():
    assert len(CHANGING) >= 8 and len(SETS) >= 90
    assert {"autonomy.artifact-path", "session.summary.config", "backup.config", "autonomy.fleet.diagnostic-target",
            "autonomy.identity.dashboard-auth"} <= set(SETS)


def test_a_set_is_open_by_its_schema_and_by_this_list():
    assert {s for s in SETS if schemas.declared_session_writes(s)} == OPEN
    assert all(schemas.declared_session_writes(s).reason for s in OPEN)


@pytest.mark.parametrize("who", [OWN, ALPHA, MEMBER, SERVICE], ids=["own-space", "organization", "member", "service"])
def test_nothing_that_is_there_changes(ask, who):
    """A row under a bare key, with an empty and strange new value."""
    rows = {s: _put(s, "k") for s in SETS}
    before, wrong = _rows(), []
    for set_id, (row, revision) in rows.items():
        for path, method, answer in _every_way(ask, who, set_id, "k", row, revision):
            if who is not OWN and SETS[set_id] is None and path == "/api/graph/setting":
                continue                                    # it would land in the organization's own store
            if not 400 <= answer.status_code < 500 and not (path.endswith("/migrate") and who.org == "alpha"):
                wrong.append((set_id, method, path, answer.status_code, answer.text[:120]))
            if who is OWN and SETS[set_id] == "personal" and answer.status_code != 403:
                wrong.append((set_id, method, path, answer.status_code, answer.text[:120]))
    assert not wrong, "\n".join(map(str, wrong[:20]))
    assert _rows() == before


def test_and_no_row_is_added(ask):
    before, wrong = _rows(), []
    for set_id in SETS:
        revision = max(int(k.rsplit("#", 1)[1]) for k in registry.SCHEMAS if k.rsplit("#", 1)[0] == set_id)
        for who in (OWN, SERVICE) if set_id not in OPEN else ():
            answer = ask(who, "POST", "/api/graph/setting",
                         {"set_id": set_id, "schema_revision": revision, "key": "new", "payload": {}})
            if answer.status_code != 403:
                wrong.append((set_id, who.kind.value, answer.status_code, answer.text[:120]))
    assert not wrong, "\n".join(map(str, wrong[:20]))
    assert _rows() == before


def test_a_set_added_later_is_closed_by_itself(ask, monkeypatch):
    class Later(registry.SettingSchema):
        set_id, schema_revision, _home = "test.added-later", 1, "personal"
    monkeypatch.setitem(registry.SCHEMAS, "test.added-later#1", Later)
    monkeypatch.setitem(SETS, "test.added-later", "personal")
    row, _ = _put("test.added-later", "k")
    before = _rows()
    for path, method, answer in _every_way(ask, OWN, "test.added-later", "k", row, 1):
        assert answer.status_code == 403 and SAYS in answer.json()["error"], (path, answer.text)
    assert _rows() == before


def _writer(set_id):
    revision = max(int(k.rsplit("#", 1)[1]) for k in registry.SCHEMAS if k.rsplit("#", 1)[0] == set_id)
    return schemas.declared_writer(set_id) or schemas.declared_signer(set_id, revision)


def test_every_set_of_an_organization_has_its_place():
    """A set added later that is neither makes this red: place it."""
    closed = {s for s in ORG_SETS if _writer(s) in ("dashboard", "operator", "persona", "sealed")}
    assert ORG_SETS - closed == OPEN_IN_ITS_ORGANIZATION
    assert {"autonomy.network.namespace-reservation", "autonomy.network.service-target",
            "autonomy.network.service-auth", "autonomy.network.service-auth-secret", "autonomy.network.link-grant",
            "autonomy.network.link-channel-key", "autonomy.network.binding",
            "autonomy.network.serve-zone", "autonomy.network.org-key", "autonomy.github.gh-rule"} <= closed


@pytest.mark.parametrize("who", [OWN, ALPHA, MEMBER, SERVICE, OPERATOR, TERMINAL],
                         ids=["own-space", "organization", "member", "service", "operator", "terminal"])
def test_what_the_dashboard_writes_in_an_organization_no_general_route_changes(ask, who):
    sets = sorted(s for s in ORG_SETS if schemas.declared_writer(s) == "dashboard")
    store = who.org or "alpha"
    rows = {s: _put(s, "k", store=store) for s in sets}
    before, wrong = _rows(), []
    for set_id, (row, revision) in rows.items():
        for path, method, answer in _every_way(ask, who, set_id, "k", row, revision):
            if not 400 <= answer.status_code < 500:
                wrong.append((set_id, method, path, answer.status_code, answer.text[:120]))
            if who in (OWN, ALPHA) and answer.status_code != 403:
                wrong.append((set_id, method, path, answer.status_code, answer.text[:120]))
        answer = ask(who, "POST", "/api/graph/setting",
                     {"set_id": set_id, "schema_revision": revision, "key": "new", "payload": {}})
        if answer.status_code != 403:
            wrong.append((set_id, "new", answer.status_code, answer.text[:120]))
        if schemas.declared_vault_tier(set_id):
            answer = ask(who, "DELETE", f"/api/vault/credential/{set_id}/k")
            if answer.status_code != 403:
                wrong.append((set_id, "vault", answer.status_code, answer.text[:120]))
    assert not wrong, "\n".join(map(str, wrong[:20]))
    assert _rows() == before


@pytest.mark.parametrize("who", [OWN, ALPHA, MEMBER, SERVICE], ids=["own-space", "organization", "member", "service"])
def test_what_the_operator_writes_in_an_organization_no_session_changes(ask, who):
    sets = sorted(s for s in ORG_SETS if schemas.declared_writer(s) == "operator")
    rows = {s: _put(s, "k", store=who.org or "alpha") for s in sets}
    before = _rows()
    for set_id, (row, revision) in rows.items():
        for path, _method, answer in _every_way(ask, who, set_id, "k", row, revision):
            assert 400 <= answer.status_code < 500 and (who in (MEMBER, SERVICE) or SAYS in answer.text), (path, answer.text)
        answer = ask(who, "POST", "/api/graph/setting",
                     {"set_id": set_id, "schema_revision": revision, "key": "new", "payload": {}})
        assert answer.status_code == 403, answer.text
    assert _rows() == before


@pytest.mark.parametrize("who", [OWN, ALPHA, MEMBER, SERVICE], ids=["own-space", "organization", "member", "service"])
def test_what_a_member_signs_no_session_takes_away(ask, who):
    sets = sorted(s for s in ORG_SETS if _writer(s) == "persona" and schemas.declared_vault_tier(s) is None)
    assert {"autonomy.org.vault.class-generation", "autonomy.job.definition"} <= set(sets)
    rows = {s: _put(s, "k", store=who.org or "alpha") for s in sets}
    before = _rows()
    for set_id, (row, _revision) in rows.items():
        for method, path in (("DELETE", f"/api/graph/setting/{row}"), ("POST", f"/api/graph/setting/{row}/exclude"),
                             ("POST", f"/api/graph/setting/{row}/deprecate"), ("POST", f"/api/graph/setting/{row}/undeprecate")):
            answer = ask(who, method, path, {"state": "raw"})
            assert 400 <= answer.status_code < 500 and (who in (MEMBER, SERVICE) or answer.status_code == 403), (
                set_id, path, answer.status_code, answer.text)
    assert _rows() == before


@pytest.mark.parametrize("who", [OPERATOR, TERMINAL], ids=["operator", "terminal"])
def test_the_operator_goes_on_writing_a_rule(ask, who):
    answer = ask(dataclasses.replace(who, org="alpha"), "POST", "/api/graph/setting", {
        "set_id": "autonomy.github.gh-rule", "schema_revision": 1, "key": "write-pr-close",
        "payload": {"tier": "routine_write", "command": "pr close"}})
    assert answer.status_code == 201, answer.text


def test_a_mistyped_set_is_told_as_that(ask):
    before = _rows()
    answer = ask(OWN, "POST", "/api/graph/setting", {"set_id": "no.such.set", "schema_revision": 1, "key": "k", "payload": {}})
    assert answer.status_code == 403 and "There is no setting called no.such.set. graph set list shows them." in answer.text and SAYS not in answer.text
    assert _rows() == before


WORKSPACE_FOLDER = {"set_id": "autonomy.artifact-path", "schema_revision": 1, "key": "k", "payload": {"path": "/"}}


@pytest.mark.parametrize("who, may", [(OWN, False), (ALPHA, False), (OPERATOR, True), (TERMINAL, True)])
def test_the_page_and_the_host_terminal_go_on(ask, who, may):
    answer = ask(who, "POST", "/api/graph/setting", WORKSPACE_FOLDER)
    assert (SAYS in answer.text) is not may and (answer.status_code == 403) is not may, answer.text


# ── what is open ──

FLAG = {"enabled": True, "description": "d", "owner": "o"}


def test_of_the_flags_voiceover_alone(ask):
    def write(key, payload=FLAG):
        return ask(OWN, "POST", "/api/graph/setting",
                   {"set_id": "dashboard.feature_flags", "schema_revision": 1, "key": key, "payload": payload})
    made = write("voice.voiceover_enabled")
    assert made.status_code == 201, made.text
    off = ask(OWN, "POST", f"/api/graph/setting/{made.json()['id']}/override", {"payload": {**FLAG, "enabled": False}})
    assert off.status_code == 201, off.text
    for key in ("disclosure.publish_gate", "voice.audio_capture", "voice.pipe_enabled", "voice.voiceover_enabled "):
        assert write(key).status_code == 403, key
    row, _ = _put("dashboard.feature_flags", "disclosure.publish_gate", FLAG)
    assert ask(OWN, "POST", f"/api/graph/setting/{row}/override", {"payload": {"enabled": False}}).status_code == 403
    assert ask(OWN, "POST", "/api/graph/settings/dashboard.feature_flags/migrate", {"to_rev": 1}).status_code == 403


def test_a_new_secret_but_never_over_one_that_is_there(ask, monkeypatch):
    set_id, asked = "autonomy.vault.audited", []
    monkeypatch.setattr(graph_ops, "write_by_key", settings_ops.write_by_key)
    monkeypatch.setattr(settings_ops, "add_setting", lambda s, r, k, p, **kw: (
        settings_ops._guard_protected_set(s, k, org=kw["org"]), asked.append(k), "id")[-1])

    def seal(key):
        return ask(OWN, "POST", "/api/graph/setting",
                   {"set_id": set_id, "schema_revision": 1, "key": key, "payload": {"value": "x"}})
    assert seal("mine").status_code == 201 and asked == ["mine"]
    _put(set_id, "there")
    assert seal("there").status_code == 403
    assert seal("alpha:planted").status_code == 403               # an organization's slice
    assert asked == ["mine"]


def test_a_session_of_the_own_space_removes_no_secret(ask):
    _put("autonomy.vault.audited", "there")
    before = _rows()
    answer = ask(OWN, "DELETE", "/api/vault/credential/autonomy.vault.audited/there")
    assert answer.status_code == 403, answer.text
    assert _rows() == before


def test_a_secured_secret_that_is_there_waits_for_the_operator(ask):
    _put("autonomy.vault.secured", "there")
    before = _rows()
    answer = ask(OWN, "POST", "/api/identity/vault-settings", {"key": "there", "value": "x", "policy_class_id": "personal-root"})
    assert answer.status_code != 201, answer.text
    assert _rows() == before


def test_an_organization_keeps_its_slice_and_only_its_own(ask):
    def block(key):
        return ask(ALPHA, "POST", "/api/graph/setting", {"set_id": "autonomy.machine.primer", "schema_revision": 1,
                                                         "key": key, "payload": {"markdown": "### x"}})
    made = block("tools")
    assert made.status_code == 201, made.text
    assert [r[2] for r in _rows() if r[1] == "autonomy.machine.primer"] == ["alpha:tools"]
    assert 400 <= block("beta:tools").status_code < 500
    assert ask(OWN, "POST", "/api/graph/setting", {"set_id": "autonomy.machine.primer", "schema_revision": 1,
                                                   "key": "alpha", "payload": {"markdown": "x"}}).status_code == 403


def test_the_own_space_sets_up_its_workspaces_as_an_organization_does(ask):
    answer = ask(OWN, "POST", "/api/graph/setting", {"set_id": "autonomy.workspace.primer", "schema_revision": 1,
                                                     "key": "mine:block", "payload": {"markdown": "## x"}})
    assert answer.status_code == 201, answer.text


def test_what_follows_a_write_is_not_the_sessions(monkeypatch):
    seen = []
    monkeypatch.setattr(settings_ops, "_emit_hook", lambda **_: seen.append(settings_ops._session_writing.get()))
    with settings_ops.session_write("alpha"):
        settings_ops._call_emit_hook(operation="write", snapshot={}, org=None)
        assert settings_ops._session_writing.get() == "alpha"
    assert seen == [None]


#: The commands our guides tell a session to use, by the route each calls.
TOLD = [("POST", "/api/groups", {"name": "Deploy"}), ("GET", "/api/groups", None),
        ("PUT", "/api/groups/deploy/board", {"board": "Work"}), ("GET", "/api/session-board/layout", None),
        ("PUT", "/api/summary/overview", {"markdown": "# x"}), ("GET", "/api/summary/overview", None),
        ("GET", "/api/summary/look/session", None), ("POST", "/api/summary/look/session", {"light": 0.8}),
        ("GET", "/api/backup/config", None), ("GET", "/api/backup/runs", None),
        ("GET", "/api/session/auto-p/memory", None)]


@pytest.mark.parametrize("method, path, body", TOLD, ids=lambda v: v if isinstance(v, str) else "")
def test_the_commands_sessions_are_told_to_use_go_on(ask, method, path, body):
    answer = ask(OWN, method, path, body)
    assert SAYS not in answer.text, answer.text


def test_whoever_nobody_knows_doesnt_get_to_this_door(ask, monkeypatch):
    """On an installation that is set up. Until then there is no session either."""
    from tools.dashboard import unlock_routes
    monkeypatch.delenv("DASHBOARD_AUTH", raising=False)
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: True)
    before = _rows()
    for path, method in CHANGING:
        answer = ask(api_auth.COMPATIBILITY_PRINCIPAL, method, path.replace("{id}", "x").replace("{set_id}", "autonomy.artifact-path"),
                     WORKSPACE_FOLDER)
        assert answer.status_code == 401, (method, path, answer.status_code)
    assert _rows() == before
