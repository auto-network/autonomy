"""A session starts another session of its own organization without operator
authority -- here, or on a runner its organization declared -- always on its
OWN credential, which the server works out from the parent's row (and, on a
runner, from the parent's own container); the body never selects one.
Every other target still needs global operator authority."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agents import secret_ramfs
from agents import session_launcher as sl
from tools.dashboard import api_auth, harness_accounts, org_runners, remote_api
from tools.dashboard import member_message_client as mmc
from tools.dashboard import org_identity
from tools.dashboard import session_control_client as scc
from tools.dashboard import session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.tests import remote_loopback as loop

HERE = session_presence.LocalMachine("b1" * 32, "b2" * 32)
FLEET_PUB = "a1" * 32
PERSONA = "c1" * 32
HOME = "d1" * 32
RUNNER_A = {"org": "alpha", "persona_pub": "e2" * 32, "machine_pub": "e1" * 32}
RUNNER_B = {"org": "beta", "persona_pub": "f2" * 32, "machine_pub": "f1" * 32}
OP_ID = "0f" * 16
PARENT = "auto-parent"
SENTINEL = "SENTINEL-NOT-THE-PARENTS"


def _proj(**kw):
    return SimpleNamespace(**{
        "id": "dev", "graph_project": "alpha", "harness": "claude", "model": None,
        "env": {"GH_TOKEN": "credential:github.token"}, "env_from_host": [],
        "capabilities": (), "vault_links": (), **kw})


WORKSPACES = {
    "alpha": {"dev": _proj(), "dev2": _proj(id="dev2"),
              "cx": _proj(id="cx", harness="codex"),
              "other": _proj(id="other", env={"T": "credential:other.token"}),
              "gx": _proj(id="gx", harness="grok", env={})},
    "beta": {"bonly": _proj(id="bonly", graph_project="beta")},
    "personal": {"pdev": _proj(id="pdev", graph_project="personal")},
}
ORG_OF_PROJECT = {p: org for org, ws in WORKSPACES.items() for p in ws}
# Rows whose slug is not a real organization's: never a parent of anything.
SLUG_OF_PROJECT = {"mach": "machine", "junk": org_identity.UNKNOWN_SLUG}


def _org(slug="alpha", subject=PARENT):
    return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=subject, org=slug)


class _Request:
    """A direct call of the route, as the identity middleware leaves it."""

    def __init__(self, body, principal):
        self._body = body
        self.scope = {}
        self.state = SimpleNamespace(api_principal=principal)
        self.method = "POST"
        self.url = SimpleNamespace(path="/api/session/create")

    async def json(self):
        return self._body


@pytest.fixture
def env(tmp_path, monkeypatch):
    from tools.dashboard import server as srv

    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(srv, "_org_launch_lock", None)
    # Each test counts its own starts (agents/use_gate.py).
    from agents import dispatch_db
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    seen = SimpleNamespace(jobs=[], checks=[], sent=[], reads=[], primers=[], srv=srv)

    def no_get_workspace(_p):
        raise AssertionError("get_workspace searches every organization's workspaces")

    monkeypatch.setattr(srv.workspace_settings, "get_workspace", no_get_workspace)
    monkeypatch.setattr(srv.workspace_settings, "_workspaces_in_org",
                        lambda org, **_: dict(WORKSPACES.get(org, {})))
    monkeypatch.setattr(session_presence, "local_machine", lambda: HERE)
    monkeypatch.setattr(session_presence, "session_org",
                        lambda row: ORG_OF_PROJECT.get(row.get("project")))
    monkeypatch.setattr(org_identity, "session_org_slug",
                        lambda row: SLUG_OF_PROJECT.get(row.get("project"))
                        or ORG_OF_PROJECT.get(row.get("project"), org_identity.UNKNOWN_SLUG))
    monkeypatch.setattr(scc, "resolve_machine",
                        lambda n: {"here": HERE.machine_pub, "sjc-2": FLEET_PUB}.get(n))
    monkeypatch.setattr(remote_api, "_org_runner",
                        lambda n: {"runner-a": RUNNER_A, "runner-b": RUNNER_B,
                                   "runner-here": {**RUNNER_A,
                                                   "machine_pub": HERE.machine_pub}}.get(n))
    monkeypatch.setattr(org_runners, "offered_here", lambda org: org == "alpha")

    def check_account(*args):
        seen.checks.append(args)

    monkeypatch.setattr(harness_accounts, "check_account", check_account)
    monkeypatch.setattr(srv.session_trace, "trace", lambda *a, **k: None)

    async def register_pending(name, *, session_type, project, harness):
        dashboard_db.upsert_session(name, session_type, project, harness=harness)

    monkeypatch.setattr(srv.session_monitor, "register_pending", register_pending)
    monkeypatch.setattr(srv._SESSION_LIFECYCLE_WORKER, "try_enqueue",
                        lambda job: seen.jobs.append(job) or True)

    async def org_request(target, op, payload, *, timeout=15.0, request_body=None):
        seen.sent.append((target, json.loads(request_body)))
        return await loop.streamed_json(202, {"tmux_name": "auto-on-runner"})

    async def fleet_request(*_a, **_k):
        raise AssertionError("a session's launch reached a fleet machine")

    monkeypatch.setattr(mmc, "request_streamed", org_request)
    monkeypatch.setattr(scc, "request_streamed", fleet_request)

    def read_secret_file(container, filename, *, uid=1000, timeout=10):
        seen.reads.append((container, filename, uid))
        return RAMFS.get((container, filename))

    monkeypatch.setattr(secret_ramfs, "read_secret_file", read_secret_file)
    yield seen
    dashboard_db._conn.close()
    dashboard_db._conn = None


RAMFS: dict = {}


@pytest.fixture
def ramfs():
    RAMFS.clear()
    RAMFS.update({(PARENT, "env.GH_TOKEN"): b"ghp_PARENT",
                  (PARENT, "vault.x"): b"vx_PARENT",
                  (PARENT, sl.CLAUDE_BUNDLE_FILENAME): b'{"parent": true}'})
    yield RAMFS
    RAMFS.clear()


@pytest.fixture
def no_vault(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("the runner's vault or account picker was used")

    for name in ("_resolve_credentials", "_resolve_credentials_via_substrate",
                 "_resolve_credential", "_pick_account", "_signin_payloads"):
        monkeypatch.setattr(sl, name, forbidden)


def _parent(project="dev", harness="claude", selection=None, owner=None, state=None):
    dashboard_db.upsert_session(PARENT, "container", project, harness=harness)
    if selection is not None:
        dashboard_db.set_account_selection(PARENT, selection)
    if owner:
        dashboard_db.set_launch_provenance(PARENT, launched_by=f"persona:{owner}",
                                           home_machine=HOME, launch_op_id="ab" * 16,
                                           owner_persona=owner)
    if state:
        dashboard_db.get_conn().execute(
            "UPDATE tmux_sessions SET state = ? WHERE tmux_name = ?", (state, PARENT))
        dashboard_db.get_conn().commit()


VAULT = {"method": "auto", "account_id": "A1", "source": "personal", "harness": "claude"}
CARRIED = {"method": "carried"}


def _carried_parent(**kw):
    _parent(selection=kw.pop("selection", CARRIED), owner=PERSONA, **kw)
    WORKSPACES["alpha"]["dev"].vault_links = (
        SimpleNamespace(key="vault-x-key", vault="x", path="/p"),)


@pytest.fixture(autouse=True)
def _reset_dev():
    yield
    WORKSPACES["alpha"]["dev"].vault_links = ()


def _post(env, body, principal=None):
    response = asyncio.run(env.srv.api_session_create(
        _Request(body, principal or _org())))
    return response.status_code, json.loads(response.body)


# ── authorization ──────────────────────────────────────────────────────────


def test_a_session_launches_its_own_orgs_workspace_here_without_operator_authority(
        env, monkeypatch):
    def forbidden(_request):
        raise AssertionError("operator authority was required")

    monkeypatch.setattr(api_auth, "require_global_api_authority", forbidden)
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "dev2"})
    assert status == 202 and len(env.jobs) == 1
    row = dashboard_db.get_session(data["tmux_name"])
    assert row["launched_by"] == f"session:{PARENT}" and row["owner_persona"] is None
    assert row["home_machine"] == HERE.machine_pub and len(row["launch_op_id"]) == 32
    assert env.jobs[0].config["workspace_org"] == "alpha"


def test_another_organizations_workspace_is_unavailable(env):
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "bonly"})
    assert (status, data["refusal"]) == (404, "workspace-unavailable") and env.jobs == []


@pytest.mark.parametrize("body", [{"type": "host"}, {"type": "container"}, {}])
def test_host_and_generic_sessions_need_operator_authority(env, body):
    _parent(selection=VAULT)
    status, data = _post(env, body)
    assert status == 403 and data["error"] == "global operator authority required"
    assert env.jobs == []


@pytest.mark.parametrize("setup, principal", [
    (lambda: None, _org()),                                   # no row
    (lambda: _parent(project="bonly", selection=VAULT), _org()),  # row in beta
    (lambda: _parent(selection=VAULT, state="ENDED"), _org()),
    (lambda: _parent(selection=VAULT), _org("beta")),         # token org differs
    (lambda: _parent(project="mach", selection=VAULT), _org("machine")),
    (lambda: _parent(project="junk", selection=VAULT), _org("unknown")),
])
def test_an_unknown_parent_is_refused(env, setup, principal):
    setup()
    status, data = _post(env, {"project": "dev"}, principal)
    assert (status, data["refusal"]) == (403, "parent-unknown") and env.jobs == []


def test_a_personal_org_session_launches_its_own_workspace_here(env, monkeypatch):
    """A personal-org session's token says org="personal"; its own row must
    match it, while the workspace and credential-pin rules still apply."""
    def forbidden(_request):
        raise AssertionError("operator authority was required")

    monkeypatch.setattr(api_auth, "require_global_api_authority", forbidden)
    _parent(project="pdev", selection=VAULT)
    status, data = _post(env, {"project": "pdev"}, _org("personal"))
    assert status == 202, data
    assert env.jobs[0].config["account"] == "A1"
    status, data = _post(env, {"project": "dev"}, _org("personal"))
    assert (status, data["refusal"]) == (404, "workspace-unavailable")
    status, data = _post(env, {"project": "pdev", "account": "B"}, _org("personal"))
    assert (status, data["refusal"]) == (403, "credential-not-selectable")
    assert len(env.jobs) == 1


def test_a_runner_of_the_sessions_own_org_needs_no_operator_authority(env, monkeypatch):
    def forbidden(_request):
        raise AssertionError("operator authority was required")

    monkeypatch.setattr(api_auth, "require_global_api_authority", forbidden)
    monkeypatch.setattr(env.srv, "_member_launch_credentials",
                        lambda *_a: {"credentials": {}, "env": {}, "signins": {}})
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "dev", "machine": "runner-a"})
    assert status == 202 and data["tmux_name"] == "auto-on-runner"
    assert [target for target, _ in env.sent] == [RUNNER_A]


@pytest.mark.parametrize("machine", ["runner-b", "sjc-2", "nowhere"])
def test_another_orgs_runner_a_fleet_machine_or_an_unknown_name_need_authority(
        env, machine):
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "dev", "machine": machine})
    assert status == 403 and data["error"] == "global operator authority required"
    assert env.sent == [] and env.jobs == []


@pytest.mark.parametrize("machine", ["here", "runner-here"])
def test_naming_this_machine_launches_here(env, machine):
    _parent(selection=VAULT)
    status, _ = _post(env, {"project": "dev", "machine": machine})
    assert status == 202 and len(env.jobs) == 1 and env.sent == []


def test_the_create_route_does_not_forward_an_org_bound_caller_by_header():
    from tools.dashboard import server

    assert remote_api.rule_of(server.api_session_create).org_bound_forward is False


# ── the child runs on the parent's own credential ──────────────────────────


@pytest.mark.parametrize("source, account_org", [("personal", None), ("alpha", "alpha")])
def test_a_vault_parents_child_reopens_exactly_its_account(env, source, account_org):
    _parent(selection={**VAULT, "source": source})
    status, _ = _post(env, {"project": "dev"})
    assert status == 202
    config = env.jobs[0].config
    assert config["account"] == "A1" and config.get("account_org") == account_org
    assert env.checks == [("claude", "A1", account_org)]


@pytest.mark.parametrize("extra", [
    {"account": "B"}, {"account_org": "alpha"}, {"alias": "x"},
    {"credentials": {"credentials": {"github.token": SENTINEL}}}])
def test_a_body_never_selects_a_credential(env, extra):
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "dev", **extra})
    assert (status, data["refusal"]) == (403, "credential-not-selectable")
    assert env.jobs == [] and env.checks == []


@pytest.mark.parametrize("body", [{"project": "cx"}, {"project": "dev", "harness": "codex"}])
def test_a_child_of_another_harness_uses_that_harness_normal_selection(env, body):
    """A Claude session starts a Codex session (the swarm's validators): the
    child carries no pinned account, so the launcher selects a codex account
    from this machine's vault as for any launch."""
    _parent(selection=VAULT)
    status, _ = _post(env, body)
    assert status == 202
    config = env.jobs[0].config
    assert "account" not in config and "account_org" not in config
    assert env.checks == []


@pytest.mark.parametrize("selection", [None, {"method": "environment"}])
def test_an_unrecorded_parent_account_is_refused_not_picked(env, monkeypatch, selection):
    def picker(*_a, **_k):
        raise AssertionError("the account picker ran")

    monkeypatch.setattr(sl, "choose", picker)
    _parent(selection=selection)
    status, data = _post(env, {"project": "dev"})
    assert (status, data["refusal"]) == (409, "parent-credential-unknown") and env.jobs == []


def test_a_vault_parents_runner_child_carries_exactly_its_account(env, monkeypatch):
    picked = []
    monkeypatch.setattr(sl, "_resolve_credential", lambda key, **_: {"github.token": "ghp_H"}[key])

    def substrate(prefer_alias=None, account_id=None):
        picked.append(account_id)
        return {"type": "token", "token": "sk-A1"}

    monkeypatch.setattr(sl, "_resolve_credentials_via_substrate", substrate)
    _parent(selection=VAULT)
    status, _ = _post(env, {"project": "dev", "machine": "runner-a"})
    assert status == 202 and picked == ["A1"] and env.checks == [("claude", "A1")]
    (_target, launch), = env.sent
    assert "account" not in launch and "account_org" not in launch
    assert launch["credentials"]["env"] == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-A1"}


def test_a_carried_parents_child_carries_what_the_parent_holds(
        env, ramfs, no_vault):
    _carried_parent()
    status, data = _post(env, {"project": "dev2", "model": "claude-opus-5-5"})
    assert status == 202, data
    carried = env.jobs[0].config["carried"]
    # dev2 does not name vault link x; the carry still holds only parent values.
    assert carried.credentials == {"github.token": "ghp_PARENT", "vault-x-key": "vx_PARENT"}
    assert carried.signins == {sl.CLAUDE_BUNDLE_FILENAME: b'{"parent": true}'}
    assert {(c, uid) for c, _f, uid in env.reads} == {(PARENT, 1000)}
    row = dashboard_db.get_session(data["tmux_name"])
    assert (row["owner_persona"], row["home_machine"]) == (PERSONA, HOME)
    assert row["launched_by"] == f"persona:{PERSONA}"


def test_a_carried_parent_cannot_grow_a_key_it_never_held(env, ramfs, no_vault):
    _carried_parent()
    status, data = _post(env, {"project": "other"})
    assert (status, data["refusal"]) == (403, "credential-refused") and env.jobs == []


def test_a_carried_parent_cannot_substitute_a_credential(env, ramfs, no_vault):
    _carried_parent()
    status, data = _post(env, {"project": "dev", "credentials": {
        "credentials": {"github.token": SENTINEL}}})
    assert (status, data["refusal"]) == (403, "credential-not-selectable")
    assert env.jobs == [] and SENTINEL not in repr(env.jobs)


def test_a_carried_parent_without_a_codex_sign_in_cannot_launch_codex(
        env, ramfs, no_vault):
    _carried_parent()
    status, data = _post(env, {"project": "cx"})
    assert (status, data["refusal"]) == (403, "credential-refused") and env.jobs == []


def test_a_carried_xai_grok_parents_key_satisfies_a_grok_child(env, ramfs, no_vault):
    """An xai-mode grok parent holds its key as env.XAI_API_KEY and no
    grok-auth.json; that key is read back and carried to the child."""
    RAMFS.clear()
    RAMFS[(PARENT, f"env.{sl.GROK_API_KEY_ENV}")] = b"xai-PARENT"
    _parent(project="gx", harness="grok", selection=CARRIED, owner=PERSONA)
    carried = env.srv._parent_carried(dashboard_db.get_session(PARENT), "alpha")
    assert carried.credentials == {sl.GROK_VAULT_KEY: "xai-PARENT"}
    status, data = _post(env, {"project": "gx"})
    assert status == 202, data
    assert env.jobs[0].config["carried"].credentials[sl.GROK_VAULT_KEY] == "xai-PARENT"


def test_a_carried_parent_launches_only_on_its_own_runner(env, ramfs, no_vault):
    _carried_parent()
    status, data = _post(env, {"project": "dev", "machine": "runner-a"})
    assert (status, data["refusal"]) == (409, "carried-session-launches-here-only")
    assert env.sent == [] and env.jobs == []


def test_a_withdrawn_offer_stops_a_carried_parents_children(env, ramfs, no_vault,
                                                            monkeypatch):
    monkeypatch.setattr(org_runners, "offered_here", lambda org: False)
    _carried_parent()
    status, data = _post(env, {"project": "dev"})
    assert (status, data["refusal"]) == (403, "runner-not-offered") and env.jobs == []


def test_a_carried_parent_on_the_orgs_shared_account_keeps_it(env, ramfs, no_vault):
    _carried_parent(selection={"method": "carried", "account_id": "O1", "source": "alpha"})
    status, _ = _post(env, {"project": "dev"})
    assert status == 202
    config = env.jobs[0].config
    assert (config["account"], config["account_org"]) == ("O1", "alpha")
    assert env.checks == [("claude", "O1", "alpha")]


# ── primer and idempotency ─────────────────────────────────────────────────


@pytest.fixture
def graph(env, monkeypatch):
    def read(graph_id, *, max_chars=50000, org=None):
        env.primers.append((graph_id, org))
        notes = {("own1234", "alpha"): "own note"}
        text = notes.get((graph_id, org))
        return {"source": {"title": "T"}, "entries": [{"content": text}]} if text else None

    monkeypatch.setattr(env.srv.graph_ops, "read_source_full", read)


@pytest.mark.parametrize("primer", ["graph://beta-note-1234", "beta-n"])
def test_a_primer_outside_the_sessions_org_is_refused(env, graph, primer):
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "dev", "primer": primer})
    assert (status, data["refusal"]) == (400, "primer-unresolved") and env.jobs == []
    assert [org for _id, org in env.primers] == ["alpha"]


def test_an_own_org_primer_travels_as_text(env, graph, monkeypatch):
    _parent(selection=VAULT)
    status, _ = _post(env, {"project": "dev", "primer": "graph://own1234"})
    assert status == 202
    config = env.jobs[0].config
    assert config["primer_text"] == "# T\n\nown note" and config["primer_url"] is None
    monkeypatch.setattr(env.srv, "_member_launch_credentials",
                        lambda *_a: {"credentials": {}, "env": {}, "signins": {}})
    status, _ = _post(env, {"project": "dev", "machine": "runner-a",
                            "primer": "graph://own1234"})
    assert status == 202 and env.primers[-1] == ("own1234", "alpha")
    (_target, launch), = env.sent
    assert launch["primer_text"] == "# T\n\nown note" and "primer" not in launch


def test_a_carried_parents_retry_returns_the_same_child(env, ramfs, no_vault):
    _carried_parent()
    first = _post(env, {"project": "dev", "operation_id": OP_ID})
    again = _post(env, {"project": "dev", "operation_id": OP_ID})
    assert first[0] == again[0] == 202 and len(env.jobs) == 1
    assert again[1]["tmux_name"] == first[1]["tmux_name"] and again[1]["repeated"] is True
    status, data = _post(env, {"project": "dev", "operation_id": "nope"})
    assert (status, data["refusal"]) == (400, "bad-operation-id")


def test_the_carry_reads_back_only_the_parents_files(env, ramfs, no_vault):
    RAMFS[(PARENT, "env.CLAUDE_CODE_OAUTH_TOKEN")] = b"sk-P"
    _carried_parent()
    carried = env.srv._parent_carried(dashboard_db.get_session(PARENT), "alpha")
    assert carried.env == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-P"}
    assert "ghp_PARENT" not in repr(carried)
    assert {f for _c, f, _u in env.reads} == {
        "env.GH_TOKEN", "vault.x", "env.CLAUDE_CODE_OAUTH_TOKEN", "env.XAI_API_KEY",
        sl.CLAUDE_BUNDLE_FILENAME, sl.CODEX_AUTH_FILENAME, sl.GROK_AUTH_FILENAME}


def test_an_unreadable_parent_credential_refuses(env, ramfs, no_vault, monkeypatch):
    def refused(*_a, **_k):
        raise secret_ramfs.ProvisionError("not a regular file")

    monkeypatch.setattr(secret_ramfs, "read_secret_file", refused)
    _carried_parent()
    status, data = _post(env, {"project": "dev"})
    assert (status, data["refusal"]) == (403, "credential-refused") and env.jobs == []


def test_operator_callers_are_unchanged(env, monkeypatch):
    """An operator's create never reaches the session-caller path: it may name
    an account, and no parent row is consulted."""
    monkeypatch.setattr(env.srv.workspace_settings, "get_workspace", lambda p: _proj())
    request = _Request({"project": "dev", "account": "B"},
                       api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE))
    response = asyncio.run(env.srv.api_session_create(request))
    assert response.status_code == 202 and env.jobs[0].config["account"] == "B"


# ── a microVM child, under the container branch's rules (auto-ugz4x) ───────

VM_SIZE = {"vcpu": 16, "mem_mib": 16384}


@pytest.fixture
def placed(monkeypatch):
    """microvm_placement.place, as the session-caller branch calls it: what it
    was given, answering as a placement that a host took."""
    from tools.dashboard import microvm_placement

    calls = []

    async def place(request, launch, size, host=None):
        calls.append({"launch": launch, "size": size, "host": host})
        return 202, {"tmux_name": "auto-vm-child", "backend": "microvm", "pending": True}

    monkeypatch.setattr(microvm_placement, "place", place)
    return calls


def test_a_session_launches_a_microvm_session_of_its_own_org_on_its_own_account(
        env, monkeypatch, placed):
    """The operator's rule: a session may start another one of its own
    organization without the operator's approval. A session's
    own bearer places a microVM session as it starts a container one: its
    organization's workspace, the parent's vault account (worked out here),
    no operator authority, and the child recorded as the parent's."""
    def forbidden(_request):
        raise AssertionError("operator authority was required")

    monkeypatch.setattr(api_auth, "require_global_api_authority", forbidden)
    _parent(selection={**VAULT, "source": "alpha"})
    status, data = _post(env, {"project": "dev", "backend": "microvm", "size": VM_SIZE})
    assert (status, data["backend"]) == (202, "microvm") and env.jobs == []
    (call,) = placed
    assert call["size"] == VM_SIZE and call["host"] is None
    assert call["launch"] == {"project": "dev", "org": "alpha", "account": "A1",
                              "account_org": "alpha", "launched_by": f"session:{PARENT}"}


# ── a private group's workspace: the operator's, and the group's own sessions' ──

GROUP = "group-7"
WAYS = {"here": {}, "a runner": {"machine": "runner-a"},
        "a microvm": {"backend": "microvm", "size": {"vcpu": 16, "mem_mib": 16384}}}


@pytest.fixture
def group(env, monkeypatch):
    """alpha's dashboard also holds a group's two workspaces, and one of
    another group."""
    held = {**WORKSPACES["alpha"], "grp": _proj(id="grp", audience=GROUP),
            "grp2": _proj(id="grp2", audience=GROUP), "theirs": _proj(id="theirs", audience="group-8")}
    monkeypatch.setattr(env.srv.workspace_settings, "_workspaces_in_org",
                        lambda org, **_: held if org == "alpha" else {})
    monkeypatch.setattr(env.srv.workspace_settings, "load_workspaces", lambda: held)
    monkeypatch.setattr(env.srv.workspace_settings, "get_workspace", lambda wid, org=None: held[wid])
    monkeypatch.setitem(ORG_OF_PROJECT, "grp", "alpha")

    def opened(*_a, **_k):
        raise AssertionError("a credential was opened")

    monkeypatch.setattr(env.srv, "_member_launch_credentials", opened)
    return held


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("parent, asked", [("dev", "grp"), ("grp", "theirs")])
def test_a_session_from_outside_is_answered_as_for_a_name_that_does_not_exist(
        env, group, placed, way, parent, asked):
    _parent(project=parent, selection=VAULT)
    refused = _post(env, {"project": asked, **WAYS[way]})
    invented = _post(env, {"project": "no-such", **WAYS[way]})
    assert refused[0] == invented[0] == 404
    assert json.dumps(refused[1]).replace(asked, "no-such") == json.dumps(invented[1])
    assert env.jobs == [] and env.sent == [] and placed == []


@pytest.mark.parametrize("way", ["here", "a microvm"])
def test_a_session_of_the_group_starts_another_of_its_workspaces(env, group, placed, way):
    _parent(project="grp", selection=VAULT)
    assert _post(env, {"project": "grp2", **WAYS[way]})[0] == 202
    assert len(env.jobs) + len(placed) == 1


def test_a_session_of_the_group_still_starts_the_organizations(env, group):
    _parent(project="grp", selection=VAULT)
    assert _post(env, {"project": "dev2"})[0] == 202 and len(env.jobs) == 1


def test_the_operator_starts_a_groups_workspace(env, group, monkeypatch):
    monkeypatch.setattr(env.srv.workspace_settings, "get_workspace", lambda p: group[p])
    operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE)
    assert _post(env, {"project": "grp"}, operator)[0] == 202 and len(env.jobs) == 1


# ── starting a session of such a workspace again ───────────────────────────


OLD = "auto-of-the-group"


def _again(env, how, principal):
    """The session OLD of workspace grp, restarted, resumed or retried."""
    request = _Request({}, principal)
    request.path_params = {"tmux_name": OLD}
    route = {"restart": env.srv.api_session_restart, "resume": env.srv.api_session_resume_named,
             "retry": env.srv.api_session_retry,
             "vm restart": lambda r: env.srv._vm_restart(r, None),
             "vm resume": lambda r: env.srv._vm_resume(r, None)}[how]
    response = asyncio.run(getattr(route, "__wrapped__", route)(request))
    return response.status_code, json.loads(response.body)


AGAIN = ["restart", "resume", "retry", "vm restart", "vm resume"]


@pytest.mark.parametrize("how", AGAIN)
def test_a_session_from_outside_does_not_start_it_again(env, group, monkeypatch, how):
    _parent(project="dev", selection=VAULT)
    unknown = _again(env, how, _org())
    dashboard_db.upsert_session(OLD, "container", "grp", harness="claude")
    assert _again(env, how, _org()) == unknown and unknown[0] == 404
    assert env.jobs == []


@pytest.mark.parametrize("how", AGAIN)
@pytest.mark.parametrize("who", ["the operator", "the group"])
def test_the_operator_and_the_groups_sessions_are_not_told_it_is_unknown(env, group, monkeypatch, how, who):
    _parent(project="grp", selection=VAULT)
    dashboard_db.upsert_session(OLD, "container", "grp", harness="claude")
    monkeypatch.setattr(env.srv, "_build_session_relaunch_config", lambda *_a, **_k: (None, "past the check"))
    monkeypatch.setattr(env.srv, "_enqueue_vm_job",
                        lambda *_a, **_k: env.srv.JSONResponse({"error": "past the check"}, status_code=409))
    principal = (_org() if who == "the group" else
                 api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE))
    assert _again(env, how, principal)[0] != 404


def test_a_microvm_child_of_another_orgs_workspace_is_unavailable(env, placed):
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "bonly", "backend": "microvm", "size": VM_SIZE})
    assert (status, data["refusal"]) == (404, scc.WORKSPACE_UNAVAILABLE) and placed == []


@pytest.mark.parametrize("extra", [{"account": "B"}, {"account_org": "alpha"}])
def test_a_microvm_childs_body_never_selects_a_credential(env, placed, extra):
    _parent(selection=VAULT)
    status, data = _post(env, {"project": "dev", "backend": "microvm", "size": VM_SIZE, **extra})
    assert (status, data["refusal"]) == (403, "credential-not-selectable") and placed == []


def test_a_microvm_child_carries_the_primer_read_in_the_sessions_org(env, placed, monkeypatch):
    monkeypatch.setattr(env.srv, "_resolve_primer_sync",
                        lambda ref, org=None: f"primer of {ref} in {org}")
    _parent(selection=VAULT)
    status, _ = _post(env, {"project": "dev", "backend": "microvm", "size": VM_SIZE,
                            "primer": "graph://abc"})
    assert status == 202 and placed[0]["launch"]["primer_text"] == "primer of graph://abc in alpha"


def test_a_microvm_child_names_a_machine_type_never_a_machine(env, placed):
    _parent(selection=VAULT)
    status, _ = _post(env, {"project": "dev", "backend": "microvm", "size": VM_SIZE,
                            "machine": "here"})
    assert status == 400 and placed == []


def test_placement_reads_the_launchs_workspace_in_its_own_organization(monkeypatch):
    """A session's launch names its organization; placement and the launch
    read the workspace there, never by searching every organization."""
    from agents import workspace_settings
    from tools.dashboard import microvm_launch, microvm_placement

    asked = []

    def get_workspace(project, *, org=None):
        asked.append((project, org))
        raise KeyError(project)

    monkeypatch.setattr(workspace_settings, "get_workspace", get_workspace)
    status, data = asyncio.run(microvm_placement.place(
        None, {"project": "dev", "org": "alpha"}, VM_SIZE))
    assert (status, data["refusal"]) == (400, "unknown-project")
    status, data, _ = asyncio.run(microvm_launch.launch_on_host(
        None, {"project": "dev", "org": "alpha", "session": "auto-x"},
        {"org": "alpha", "machine_pub": "f3" * 32}, VM_SIZE))
    assert asked == [("dev", "alpha"), ("dev", "alpha")]


def test_a_session_does_not_choose_its_microvm_childs_host(env, placed):
    """Home's ruling on auto-ugz4x: a container child cannot choose where it
    runs beyond the caller's own rules, and neither can a microVM child; a
    host in the body never reaches placement."""
    _parent(selection=VAULT)
    status, _ = _post(env, {"project": "dev", "backend": "microvm", "size": VM_SIZE,
                            "host": "f3" * 32})
    assert status == 202 and placed[0]["host"] is None


# ── how often a session may start sessions ─────────────────────────────────


def test_sessions_that_keep_starting_sessions_are_stopped(env, monkeypatch):
    from agents import use_gate
    _parent(selection=VAULT)
    monkeypatch.setattr(use_gate, "limits", lambda org, use, kind: (2, 99))
    assert [_post(env, {"project": "dev"})[0] < 300 for _ in range(2)] == [True, True]
    for body in ({"project": "dev"}, {"project": "dev", "machine": "runner-a"}):
        status, data = _post(env, body)
        assert status == 429 and data["refusal"] == "use-stopped"
        assert "Its limit is 2 an hour." in data["error"]
    assert len(env.jobs) == 2 and not env.sent
