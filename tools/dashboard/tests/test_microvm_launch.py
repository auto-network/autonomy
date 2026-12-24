"""C1's member-dashboard side (auto-is2mz): one launch attempt on one host
issues a grant naming that host, sends the bundle with it, retries a lost
reply with the same grant, and records the session's placement so the
relay (D3) recognises the VM from its first call."""

from __future__ import annotations

import asyncio
import json
import hashlib
import io
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import microvm_launch
from tools.network import session_grant
from tools.network.idkit import KeyPair, Subject, issue_cert

ORG = "genesis-" + "ab" * 28
HOST = "a3" * 32
HOST_PERSONA = "d3" * 32
#: The organization host as fleet_machines.org_hosts gives it (auto-yhsbs.7).
HOST_TARGET = {"org": "autonomy", "persona_pub": HOST_PERSONA, "machine_pub": HOST}
SIZE = {"vcpu": 16, "mem_mib": 16384}
SESSION = "auto-1106-230000"
OP = "0f" * 16


@pytest.fixture
def env(tmp_path, monkeypatch):
    from agents import session_launcher, workspace_settings
    from tools.dashboard import org_sync_channels, remote_api, server
    from tools.dashboard.dao import dashboard_db

    dashboard_db.init_db(tmp_path / "dashboard.db")
    persona, serving = KeyPair.generate(), KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(persona, serving.public_hex, scope=("fleet:sync",), org=ORG,
                      subject=Subject("persona", persona.public_hex),
                      not_before=now - 60, not_after=now + 86_400)
    channel = SimpleNamespace(machine_key=serving, persona_cert=cert)
    channels = {"autonomy": channel}
    monkeypatch.setattr(org_sync_channels, "provider", lambda: lambda: channels)
    proj = SimpleNamespace(mounts={}, id="autonomy-developer", graph_project="autonomy", harness="claude",
                           image="autonomy/autonomy-developer")
    monkeypatch.setattr(workspace_settings, "get_workspace",
                        lambda name: proj if name == proj.id else (_ for _ in ()).throw(KeyError(name)))
    choices = {"result": ("acct-1", ["claude.json"], {"account_id": "acct-1", "method": "test"})}
    def choose_launch_signins(harness, account=None, account_org=None):
        choices.setdefault("calls", []).append((harness, account, account_org))
        return choices["result"]

    monkeypatch.setattr(session_launcher, "choose_launch_signins", choose_launch_signins)
    opens = {"result": {"claude.json": b"sealed-later"}, "calls": []}

    def open_launch_signins(harness, account_id, account_org=None):
        opens["calls"].append((harness, account_id, account_org))
        return opens["result"]

    monkeypatch.setattr(session_launcher, "open_launch_signins", open_launch_signins)
    monkeypatch.setattr(microvm_launch, "_SECRETS", {})
    held = microvm_launch._SECRETS
    monkeypatch.setattr(microvm_launch, "_where", lambda host, org=None, launched_by="local": {
        "machine": "Home", "machine_pub": "b0" * 32, "home_machine": "Home",
        "home_machine_pub": "b0" * 32, "launched_by": launched_by, "remote": False,
        "placement": "a Firecracker microVM on the host SJC-3"})
    built = {}

    def build_bundle(proj_, launch, choice, where, host_folders=None, resume=False):
        built.update(launch=launch, choice=choice, where=where)
        data = b"bundle-for-" + launch["session"].encode()
        return io.BytesIO(data), hashlib.sha256(data).hexdigest(), SimpleNamespace(
            credential_env=["OPENROUTER_API_KEY"],
            vault_payloads={"vault.docker-config": b"{\"auths\": {}}"},
            env=[("LITERAL", "x", False), ("OPENROUTER_API_KEY", "sk-or-1", True)])

    monkeypatch.setattr(microvm_launch, "build_bundle", build_bundle)

    async def register_pending(name, *, session_type, project, harness):
        dashboard_db.upsert_session(name, session_type, project, harness=harness)

    monkeypatch.setattr(server.session_monitor, "register_pending", register_pending)
    replies, calls = [], []

    async def call(target, method, path, *, body=None, headers=None, **kw):
        raw = b"".join([piece async for piece in body])
        launch_doc, bundle = _parts(headers["content-type"], raw)
        # The record is already written when the host is called.
        calls.append({"target": target, "method": method, "path": path, "body": launch_doc,
                      "bundle": bundle, "recorded": dashboard_db.get_session_placement(SESSION),
                      "held": dict(held)})
        status, data, record = replies.pop(0)
        if status is None:
            return record, None
        return ({"v": 1, "ok": True, "result": {"status": status, "headers": {}}},
                _Reply(json.dumps(data).encode()))

    monkeypatch.setattr(remote_api, "call", call)
    return SimpleNamespace(db=dashboard_db, replies=replies, calls=calls, built=built,
                           channels=channels, choices=choices, persona=persona,
                           opens=opens, held=held)


class _Reply:
    def __init__(self, data: bytes):
        self._pieces = [data]

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._pieces:
            raise StopAsyncIteration
        return self._pieces.pop(0), not self._pieces

    async def cancel(self):
        pass


def _parts(content_type: str, raw: bytes):
    """The create body as the dashboard's form parser reads an upload
    (server._parse_form_data: starlette's, or its stdlib fallback):
    (launch JSON, tar)."""
    import threading

    from starlette.requests import Request

    from tools.dashboard import server

    async def read():
        sent = []

        async def receive():
            if sent:
                return {"type": "http.disconnect"}
            sent.append(1)
            return {"type": "http.request", "body": raw, "more_body": False}

        request = Request({"type": "http", "method": "POST", "path": "/api/session/create",
                           "headers": [(b"content-type", content_type.encode())]}, receive)
        form = await server._parse_form_data(request)
        bundle = form.get("bundle")              # a repeat carries none
        return json.loads(form["launch"]), (await bundle.read() if bundle is not None else None)

    out = {}
    # Called from inside the test's event loop (the stubbed call): parse on
    # a thread with its own loop.
    worker = threading.Thread(target=lambda: out.update(r=asyncio.run(read())))
    worker.start()
    worker.join()
    return out["r"]


def _launch(**kw):
    launch = {"session": SESSION, "project": "autonomy-developer", "operation_id": OP, **kw}
    return asyncio.run(microvm_launch.launch_on_host(None, launch, HOST_TARGET, SIZE))


def test_a_launch_sends_a_grant_for_that_host_and_records_the_placement(env):
    env.replies.append((202, {"session": SESSION, "vm_state": "ALLOCATED"}, {"ok": True}))
    status, data, _record = _launch()
    assert (status, data["vm_state"]) == (202, "ALLOCATED")
    (call,) = env.calls
    body = call["body"]
    assert (call["target"], call["method"], call["path"]) == (
        ("org", HOST_TARGET), "POST", "/api/session/create")
    assert (body["session"], body["operation_id"], body["size"]) == (SESSION, OP, SIZE)
    grant = session_grant.verify(body["grant"], host_machine_pub=HOST, check_expiry=True)
    assert (grant["session"], grant["workspace"], grant["size"]) == (SESSION, "autonomy-developer", SIZE)
    # The grant names this dashboard by its serving key in the organization,
    # where the VM's relays go (auto-yhsbs.6).
    assert grant["dashboard_machine_pub"] == env.channels["autonomy"].machine_key.public_hex
    assert "bundle_b64" not in body
    assert call["bundle"] == b"bundle-for-" + SESSION.encode()
    assert hashlib.sha256(call["bundle"]).hexdigest() == body["bundle_sha256"]
    # The record was written before the host was asked, with this grant.
    assert call["recorded"]["grant_id"] == grant["grant_id"]
    row = env.db.get_session_by_grant(grant["grant_id"])
    assert (row["tmux_name"], row["backend"], row["host_machine_pub"],
            row["host_persona_pub"]) == (SESSION, "microvm", HOST, HOST_PERSONA)
    # ... with the disk and machine type a resume names again (E4.1).
    placement = env.db.get_session_placement(SESSION)
    assert (placement["session_disk_id"], placement["microvm_size"]) == (
        grant["disk"]["session_disk_id"], SIZE)
    assert grant["resume_of"] is None                       # a first launch resumes nothing
    # The selection carries the resolved credential env names for D4.
    import json

    stored = json.loads(env.db.get_session(SESSION)["account_selection"])
    assert stored == {"account_id": "acct-1", "method": "test",
                      "credential_env": ["OPENROUTER_API_KEY"]}
    # The chosen account's sign-ins were opened here and handed to D4 in
    # memory before the host was asked.
    assert env.opens["calls"] == [("claude", "acct-1", None)]
    # ... with the vault links the preparation opened: every file the
    # argv prefix waits for (auto-81ddf, container parity).
    assert call["held"] == {SESSION: {"claude.json": b"sealed-later",
                                      "vault.docker-config": b'{"auths": {}}',
                                      "env.OPENROUTER_API_KEY": b"sk-or-1"}}
    # Taken once, by D4 at guest.ready.
    assert microvm_launch.take_launch_secrets(SESSION) == call["held"][SESSION]
    assert microvm_launch.take_launch_secrets(SESSION) is None
    # The sign-ins were named to the bundle (their files, not their content).
    assert env.built["choice"] == {"account_id": "acct-1", "signins": ["claude.json"],
                                   "selection": {"account_id": "acct-1", "method": "test"}}


def test_a_lost_reply_is_asked_again_by_operation_with_no_bundle(env):
    """auto-rmwim: after a lost connection (the first request provably not
    running on) the create is asked again with the same grant and operation,
    launch.repeat set and NO bundle: the host answers what it remembers, or
    the in-flight upload's answer. The bundle is never streamed twice here."""
    env.replies += [(None, None, {"ok": False, "refusal": "reply-lost"}),
                    (202, {"session": SESSION}, {"ok": True})]
    assert _launch()[0] == 202
    first, second = env.calls
    assert second["body"] == {**first["body"], "repeat": True}
    assert first["bundle"] == b"bundle-for-" + SESSION.encode() and not second["bundle"]
    grant_id = first["body"]["grant"]["grant_id"]
    assert env.db.get_session_by_grant(grant_id)["tmux_name"] == SESSION


def test_an_operation_the_host_never_had_is_sent_whole_once(env):
    """The repeat's 409 operation-unknown means the first create never reached
    the host: only then is the bundle sent again, once."""
    env.replies += [(None, None, {"ok": False, "refusal": "handshake-timeout"}),
                    (409, {"refusal": "operation-unknown"}, {"ok": True}),
                    (202, {"session": SESSION}, {"ok": True})]
    assert _launch()[0] == 202
    first, repeat, again = env.calls
    assert repeat["body"].get("repeat") is True and not repeat["bundle"]
    assert again["body"] == first["body"] and again["bundle"] == first["bundle"]


def test_a_reply_timeout_is_not_asked_again(env):
    """auto-rmwim (relaunch #2, 2026-11-20 19:09:33Z): a create whose reply
    timed out may still be uploading its bundle to the host; sending it again
    streamed a second copy that interleaved with the first there. A
    reply-timeout is the launch's answer, never asked again."""
    env.replies += [(None, None, {"ok": False, "refusal": "reply-timeout"}),
                    (202, {"session": SESSION}, {"ok": True})]
    status, _data, record = _launch()
    assert (status, record["refusal"]) == (None, "reply-timeout")
    assert len(env.calls) == 1


def test_a_capability_secret_file_refuses_the_launch_by_name(env):
    """Its plaintext would travel in the bundle (register P4): refused before
    anything is opened, as a carried launch refuses it."""
    from agents import workspace_settings

    proj = workspace_settings.get_workspace("autonomy-developer")
    proj.capabilities = [SimpleNamespace(implementation="acme/jira",
                                         secret_file_bindings={"/etc/jira/token": "/srv/t"})]
    status, data, _ = _launch()
    assert (status, data["refusal"]) == (409, microvm_launch.LAUNCH_REFUSED)
    assert "capability acme/jira: mounts secret files from" in data["error"]
    assert env.calls == [] and env.built == {} and env.opens["calls"] == []


def test_a_host_refusal_comes_back_unchanged(env):
    refusal = (409, {"refusal": "host-at-capacity", "check": "memory", "measured": {"x": 1}},
               {"ok": True})
    env.replies.append(refusal)
    status, data, record = _launch()
    assert (status, data) == refusal[:2] and record["ok"]
    assert len(env.calls) == 1


def test_another_host_gets_a_new_grant_and_the_record_follows_it(env):
    env.replies += [(409, {"refusal": "host-at-capacity"}, {"ok": True}),
                    (202, {"session": SESSION}, {"ok": True})]
    _launch()
    other = "a4" * 32
    asyncio.run(microvm_launch.launch_on_host(None, {
        "session": SESSION, "project": "autonomy-developer", "operation_id": "1f" * 16},
        {**HOST_TARGET, "machine_pub": other}, SIZE))
    first, second = (c["body"]["grant"] for c in env.calls)
    assert first["grant_id"] != second["grant_id"] and second["host_machine_pub"] == other
    assert env.db.get_session_by_grant(first["grant_id"]) is None
    assert env.db.get_session_by_grant(second["grant_id"])["host_machine_pub"] == other


def test_no_serving_key_for_the_organization_refuses_before_any_call(env):
    env.channels.clear()
    status, data, _ = _launch()
    assert (status, data["refusal"], data["at"]) == (503, microvm_launch.NOT_SERVING, "local")
    assert env.calls == []


def test_an_account_that_cannot_launch_refuses_before_any_call(env):
    env.choices["result"] = "no launchable claude account"
    status, data, _ = _launch()
    assert (status, data["refusal"], data["error"]) == (
        409, microvm_launch.LAUNCH_REFUSED, "no launchable claude account")
    assert env.calls == []


def test_an_unknown_project_refuses_before_any_call(env):
    status, data, _ = _launch(project="nope")
    assert (status, data["refusal"]) == (400, microvm_launch.UNKNOWN_PROJECT)
    assert env.calls == []


def test_the_bundle_is_the_workspace_launch_prepared_for_the_host(tmp_path, monkeypatch):
    """build_bundle through the real prepare_launch and launch_bundle: the
    workspace's primer at its guest path, the machine context naming the
    host, the relay endpoint, and the chosen sign-in awaited, not opened."""
    import io
    import json
    import tarfile

    from agents import primer_renderer, session_launcher, workspace_settings
    from tools.dashboard import server

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    data = tmp_path / "data"
    (data / ".beads" / "orgs" / "autonomy").mkdir(parents=True)
    (data / ".beads" / "orgs" / "autonomy" / "metadata.json").write_text("{}")
    monkeypatch.setattr(session_launcher, "DATA_ROOT", data)
    monkeypatch.setattr(server, "DATA_ROOT", data)
    snapshot = tmp_path / "snapshot"
    (snapshot / "data" / "uploads").mkdir(parents=True)
    monkeypatch.setattr(session_launcher, "_ensure_platform_snapshot", lambda: str(snapshot))
    monkeypatch.setattr(primer_renderer, "render_workspace_primer",
                        lambda proj, where=None, microvm=False, first_session=True: f"# primer on {where['machine']}\n")
    monkeypatch.setattr(workspace_settings, "materialize_startup_script",
                        lambda proj, run_dir: None)
    # The repository hook (E1, lane 4) has its own tests; here it adds nothing.
    monkeypatch.setattr(microvm_launch, "_add_repository", lambda project, **kw: None)

    def opened(*a, **kw):
        raise AssertionError("a microVM launch opens no sign-in")

    monkeypatch.setattr(session_launcher, "_signin_payloads", opened)
    monkeypatch.setattr(session_launcher, "_resolve_credentials", opened)
    monkeypatch.setenv("HOST_PASSTHROUGH", "host-plaintext")
    proj = SimpleNamespace(mounts={}, 
        id="autonomy-developer", graph_project="autonomy", harness="claude",
        image="autonomy/autonomy-developer", default_tags=(), env={"LITERAL": "x"},
        env_from_host=("HOST_PASSTHROUGH",), model=None, needs_nested_docker=False, session_runtime=None,
        working_dir="/workspace/repo", capabilities=(), vault_links=(), audience=None,
        repos=())
    where = {"machine": "Home", "machine_pub": "b0" * 32, "home_machine": "Home",
             "home_machine_pub": "b0" * 32, "launched_by": "local", "remote": False,
             "placement": "a Firecracker microVM on the host SJC-3"}
    signin = session_launcher.CLAUDE_BUNDLE_FILENAME
    choice = {"account_id": "acct-1", "signins": [signin], "selection": None}
    asked = []
    monkeypatch.setattr(microvm_launch.machine_reach, "require", lambda proj, command, sources: asked.append(
        microvm_launch.machine_reach.reach_of(command, sources, proj.env_from_host)))
    bundle_file, sha, prep = microvm_launch.build_bundle(
        proj, {"session": SESSION}, choice, where)
    assert asked == [{"variable:HOST_PASSTHROUGH"}]             # all it gets of this machine
    with bundle_file:
        bundle_file.seek(0)
        bundle = bundle_file.read()
    assert hashlib.sha256(bundle).hexdigest() == sha
    members = {m.name: m for m in tarfile.open(fileobj=io.BytesIO(bundle)).getmembers()}
    tar = tarfile.open(fileobj=io.BytesIO(bundle))
    assert tar.extractfile("home/agent/.claude/CLAUDE.md").read() == b"# primer on Home\n"
    doc = json.loads(tar.extractfile(".autonomy/launch.json").read())
    env = doc["harness"]["env"]
    # auto-2otuh: the launching dashboard's machine, not the host.
    assert (env["AUTONOMY_MACHINE"], env["AUTONOMY_MACHINE_PUB"]) == ("Home", "b0" * 32)
    assert env["GRAPH_API"] == "http://127.0.0.1:8080" and env["LITERAL"] == "x"
    # The env_from_host value travels sealed as env.HOST_PASSTHROUGH, not here.
    assert "HOST_PASSTHROUGH" not in env and b"host-plaintext" not in bundle
    assert prep.credential_env == ["HOST_PASSTHROUGH"]
    assert doc["harness"]["argv"][:-len(prep.command)] == session_launcher.signin_argv_prefix(
        [signin, "env.HOST_PASSTHROUGH"])
    assert doc["harness"]["argv"][-len(prep.command):] == prep.command
    assert "startup.sh" not in members and doc["setup"]["argv"] == []
    # The session's run directory here (its transcript copy) is the one
    # prepared, and a second attempt on another host reuses it.
    assert prep.run_dir == microvm_launch._run_dir(SESSION)


def test_a_repository_that_cannot_be_bundled_refuses_before_any_call(env, monkeypatch):
    def build_bundle(proj_, launch, choice, where, host_folders=None, resume=False):
        raise microvm_launch.RepoRefused("base branch master not found")

    monkeypatch.setattr(microvm_launch, "build_bundle", build_bundle)
    status, data, _ = _launch()
    assert (status, data["refusal"]) == (409, microvm_launch.REPO_REFUSED)
    assert env.calls == []
    # Nothing was recorded either: no host was tried.
    assert env.db.get_session_placement(SESSION) is None


def test_the_hook_s_refusals_become_a_repository_refusal(monkeypatch):
    import sys
    import types

    class RepoBundleError(Exception):
        pass

    def add_base_bundle(tar, project, *, session, org=None, host_folders=None, resume=False):
        if project == "missing":
            raise KeyError(project)
        raise RepoBundleError("no such branch")

    import tools.dashboard

    fake = types.SimpleNamespace(add_base_bundle=add_base_bundle)
    # Where the import looks it up: the package attribute (bound once the
    # real module was imported) and sys.modules.
    monkeypatch.setitem(sys.modules, "tools.dashboard.microvm_launch_repo", fake)
    monkeypatch.setattr(tools.dashboard, "microvm_launch_repo", fake, raising=False)
    for project in ("missing", "autonomy-developer"):
        with pytest.raises(microvm_launch.RepoRefused):
            microvm_launch._add_repository(project, session=SESSION, org="autonomy")(None)


def test_the_multipart_body_is_what_a_form_parser_reads_back():
    """The create body through starlette's own form parser (python-multipart),
    as the host's route reads it: the launch JSON and the tar byte for byte,
    across many bundle pieces."""
    tar = bytes(range(256)) * (microvm_launch.BUNDLE_PIECE_BYTES // 128 + 3)
    doc = {"session": SESSION, "grant": {"grant_id": "g"}, "bundle_sha256": "x"}
    content_type, pieces = microvm_launch.multipart(doc, tar)

    async def collect():
        return b"".join([p async for p in pieces()])

    raw = asyncio.run(collect())
    assert _parts(content_type, raw) == (doc, tar)


def test_a_sign_in_that_will_not_open_refuses_before_any_host(env):
    env.opens["result"] = "the Claude account acct-1 could not be opened"
    status, data, _ = _launch()
    assert (status, data["refusal"], data["at"]) == (
        409, microvm_launch.SIGNIN_UNAVAILABLE, "local")
    assert data["error"] == "the Claude account acct-1 could not be opened"
    assert env.calls == [] and env.held == {}
    assert env.db.get_session_placement(SESSION) is None


def test_a_launch_with_no_sign_in_opens_nothing(env):
    env.choices["result"] = (None, [], None)
    env.replies.append((202, {"session": SESSION}, {"ok": True}))
    assert _launch()[0] == 202
    assert env.opens["calls"] == [] and env.held == {SESSION: {
        "vault.docker-config": b'{"auths": {}}', "env.OPENROUTER_API_KEY": b"sk-or-1"}}
    # A launch no host took: discarded; discarding again (or what was never
    # held) does nothing.
    microvm_launch.discard_launch_secrets(SESSION)
    microvm_launch.discard_launch_secrets(SESSION)
    microvm_launch.discard_launch_secrets("auto-never")
    assert microvm_launch.take_launch_secrets(SESSION) is None


def test_an_organization_shared_account_is_chosen_and_opened_from_that_organization(env):
    """auto-81ddf item 2: account_org reaches the choice and the opening of
    the sign-in, which is then held and sealed like a personal one."""
    env.replies.append((202, {"session": SESSION}, {"ok": True}))
    assert _launch(account="acct-1", account_org="widgets-ng")[0] == 202
    assert env.choices["calls"][-1] == ("claude", "acct-1", "widgets-ng")
    assert env.opens["calls"][-1] == ("claude", "acct-1", "widgets-ng")
    assert env.held[SESSION]["claude.json"] == b"sealed-later"


def test_the_create_is_the_upload_phase_until_the_hosts_202_however_long_delivery_takes(
        env, monkeypatch):
    """auto-typ0k (relaunch #2, 2026-11-20 19:13:29Z): Home's reaper failed
    auto-1120-141008 for "no transition for 187s in phase
    preparing_workspace" while SJC-4 was still receiving its ≥389 MB bundle.
    The host reported ALLOCATED as the upload began.

    Through launch_on_host and the real multipart body, over a transport
    shaped like Home's: the local connector takes the whole body at once
    into an unbounded queue (so nothing on Home sees the host receive), the
    bytes reach the host at ~1.7 MiB/s, and the host answers 202 after
    delivery. Throughout delivery (here 389 MB, ~218 s) the row stays in
    uploading_workspace and the reaper never fails it, though the host's
    ALLOCATED arrives at once; the 202 moves it to preparing_workspace."""
    from unittest.mock import AsyncMock

    from tools.dashboard import microvm_lifecycle, remote_api, server
    from tools.dashboard import resource_monitor as rm
    from tools.dashboard import session_monitor as sm
    from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

    monkeypatch.setattr(STATE_AUTHORITY, "_on_transition", None)
    monitor = sm.SessionMonitor()
    monitor._event_bus = AsyncMock()
    monitor._final_graph_catchup = AsyncMock()
    monkeypatch.setattr(rm.resource_monitor, "on_session_dead", AsyncMock())
    monkeypatch.setattr(sm, "cleanup_session_worktrees", lambda name, **kw: None)

    async def register_pending(name, *, session_type, project, harness):
        # As the real one seeds a launch: LAUNCHING at requesting.
        env.db.insert_session(tmux_name=name, session_type=session_type, project=project,
                              state="LAUNCHING")
        STATE_AUTHORITY.transition(name, "LAUNCHING", phase="requesting", cause="test")

    monkeypatch.setattr(server.session_monitor, "register_pending", register_pending)
    data = b"x" * (microvm_launch.BUNDLE_PIECE_BYTES * 3 + 7)

    def build_bundle(proj_, launch, choice, where, host_folders=None, resume=False):
        return io.BytesIO(data), hashlib.sha256(data).hexdigest(), SimpleNamespace(
            credential_env=[], vault_payloads={}, env=[])

    monkeypatch.setattr(microvm_launch, "build_bundle", build_bundle)
    delivered_bytes = 389 * 1024 * 1024                  # what the host must receive
    rate = 1.7 * 1024 * 1024                             # bytes per second
    seen = []

    async def call(target, method, path, *, body=None, headers=None, **kw):
        queued = [piece async for piece in body]         # the connector takes it all, now
        assert queued
        await asyncio.to_thread(microvm_lifecycle.apply_event, HOST, "vm.state",
                                {"s": SESSION, "state": "ALLOCATED"})
        start = time.time()
        for t in range(0, int(delivered_bytes / rate) + 1, 20):     # delivery, simulated
            await monitor._sweep_tmux_liveness([env.db.get_session(SESSION)], start + t)
            row = env.db.get_session(SESSION)
            seen.append((row["state"], row["startup_state"]))
        return ({"v": 1, "ok": True, "result": {"status": 202, "headers": {}}},
                _Reply(json.dumps({"session": SESSION, "vm_state": "ALLOCATED"}).encode()))

    monkeypatch.setattr(remote_api, "call", call)
    status, _data, _record = _launch()
    assert status == 202
    assert len(seen) > 10 and set(seen) == {("LAUNCHING", "uploading_workspace")}
    assert env.db.get_session(SESSION)["startup_state"] == "preparing_workspace"



def test_the_recorded_host_is_the_placement_not_the_machine_context(env, monkeypatch):
    """auto-2otuh validator: the machine context names the launching dashboard
    ("Home" in the fixture), so the session's recorded host comes from the
    placement, the host's label in its organization, never from it."""
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(fleet_machines, "host_label",
                        lambda org, pub: "SJC-3" if (org, pub) == ("autonomy", HOST) else None)
    env.replies.append((202, {"session": SESSION, "vm_state": "ALLOCATED"}, {"ok": True}))
    status, _data, _record = _launch()
    assert status == 202
    placed = env.db.get_session_placement(SESSION)
    assert (placed["host"], placed["host_machine_pub"]) == ("SJC-3", HOST)


def test_a_vm_sessions_machine_context_is_the_launching_dashboards(monkeypatch):
    """auto-2otuh: a microVM session's machine context names the machine of
    the dashboard that launched it, not the VM's host. The context a VM launch
    renders its primer and AUTONOMY_MACHINE* from names this dashboard's
    machine, launched here, and the host only in one placement
    line, by its organization's label."""
    from tools.dashboard import fleet_machines, session_presence

    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine("b0" * 32, "m-home"))
    monkeypatch.setattr(fleet_machines, "label_for", lambda pub: {"b0" * 32: "Home"}.get(pub, pub[:12]))
    monkeypatch.setattr(fleet_machines, "host_label",
                        lambda org, pub: "Rack-7" if (org, pub) == ("autonomy", HOST) else None)
    where = microvm_launch._where(HOST, "autonomy")
    assert where == {"machine": "Home", "machine_pub": "b0" * 32, "home_machine": "Home",
                     "home_machine_pub": "b0" * 32, "launched_by": "local", "remote": False,
                     "placement": "a Firecracker microVM on the host Rack-7"}
    assert "placement" not in microvm_launch._where("c9" * 32, "autonomy")   # no label, no line


def test_the_create_carries_the_workspaces_shared_folders(env, monkeypatch):
    """auto-xdfmq (graph://e76eed17-f80 §8.2): the create names each
    shared_folder mount the workspace declares, by the organization's
    genesis and the folder id, at its container path and working path, so
    the host attaches its image and mounts it before the bundle is applied.
    A mount that is not a shared folder is not among them."""
    from agents import workspace_settings
    from tools.dashboard import member_message_client
    from tools.graph.schemas.mount import WorkspaceMountV3

    proj = workspace_settings.get_workspace("autonomy-developer")
    folder = "0123456789abcdef0123456789abcdef"
    proj.mounts = {
        "autonomy-developer:docs": SimpleNamespace(payload=WorkspaceMountV3(
            container_path="/workspace/docs", kind="dir", mode="ro",
            visibility="organization", shared_folder=folder)),
        "autonomy-developer:licence": SimpleNamespace(payload=WorkspaceMountV3(
            container_path="/opt/licence", kind="file")),
    }
    monkeypatch.setattr(member_message_client, "genesis_of",
                        lambda slug: ORG if slug == "autonomy" else None)
    env.replies.append((202, {"session": SESSION, "vm_state": "ALLOCATED"}, {"ok": True}))
    assert _launch()[0] == 202
    (call,) = env.calls
    assert call["body"]["folders"] == [{"org": ORG, "folder_id": folder,
                                        "path": "/workspace/docs",
                                        "working_path": "/workspace/docs-work"}]


def test_the_create_attaches_its_repositorys_mirror_with_no_mount_row(env, monkeypatch):
    """Operator, 2026-11-30: a mirror is the organization's folder's fact
    (autonomy.org.shared-folder#2 git_mirror), so a workspace whose
    repositories include the mirrored one gets the folder attached at the
    mirror path with no mount row of its own; a workspace that mounts the
    folder itself gets it once, at its own path."""
    from agents import workspace_settings
    from tools.dashboard import member_message_client, microvm_launch_repo
    from tools.graph.schemas.mount import WorkspaceMountV5

    proj = workspace_settings.get_workspace("autonomy-developer")
    proj.mounts = {}
    proj.repos = [SimpleNamespace(url="git@github-autonomy:auto-network/autonomy.git")]
    proj.graph_project = "autonomy"
    monkeypatch.setattr(member_message_client, "genesis_of",
                        lambda slug: ORG if slug == "autonomy" else None)
    monkeypatch.setattr(microvm_launch_repo, "mirror_shares",
                        lambda org: {"autonomy": ("autonomy-git", "/opt/shared/autonomy-git")})
    assert microvm_launch.folder_plan(proj) == [
        {"org": ORG, "folder_id": "autonomy-git", "path": "/opt/shared/autonomy-git",
         "working_path": "/opt/shared/autonomy-git-work"}]
    proj.mounts = {"autonomy-developer:git": SimpleNamespace(payload=WorkspaceMountV5(
        container_path="/srv/git", kind="dir", mode="ro", visibility="organization",
        shared_folder="autonomy-git"))}
    assert [(f["folder_id"], f["path"]) for f in microvm_launch.folder_plan(proj)] == [
        ("autonomy-git", "/srv/git")]


def test_a_workspace_without_shared_folders_creates_with_none(env):
    env.replies.append((202, {"session": SESSION, "vm_state": "ALLOCATED"}, {"ok": True}))
    assert _launch()[0] == 202
    assert "folders" not in env.calls[0]["body"]


def test_a_github_alias_repository_gets_the_containers_redirect_in_a_vm(tmp_path, monkeypatch):
    """auto-8yrrt (e), validator: build_bundle passes the workspace's github-*
    alias hosts as a container launch does (server._run_project_session_start),
    so the VM's harness env redirects the alias's SSH URL to the helper too."""
    import io
    import json
    import tarfile

    from agents import primer_renderer, session_launcher, workspace_settings
    from tools.dashboard import server

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    data = tmp_path / "data"
    (data / ".beads" / "orgs" / "autonomy").mkdir(parents=True)
    (data / ".beads" / "orgs" / "autonomy" / "metadata.json").write_text("{}")
    monkeypatch.setattr(session_launcher, "DATA_ROOT", data)
    monkeypatch.setattr(server, "DATA_ROOT", data)
    snapshot = tmp_path / "snapshot"
    (snapshot / "data" / "uploads").mkdir(parents=True)
    monkeypatch.setattr(session_launcher, "_ensure_platform_snapshot", lambda: str(snapshot))
    monkeypatch.setattr(primer_renderer, "render_workspace_primer",
                        lambda proj, where=None, microvm=False, first_session=True: "# primer\n")
    monkeypatch.setattr(workspace_settings, "materialize_startup_script", lambda proj, run_dir: None)
    monkeypatch.setattr(microvm_launch, "_add_repository", lambda project, **kw: None)
    # Which owners have a credential is fetch_origin_repos' own test's.
    monkeypatch.setattr(session_launcher, "fetch_origin_repos",
                        lambda repos, org: tuple(r.repo for r in repos))
    repo = SimpleNamespace(host="github-autonomy", repo="auto-network/autonomy",
                           url="git@github-autonomy:auto-network/autonomy.git",
                           mount="/workspace/repo", writable=True)
    proj = SimpleNamespace(
        mounts={}, id="autonomy-developer", graph_project="autonomy", harness="claude",
        image="autonomy/autonomy-developer", default_tags=(), env={}, env_from_host=(),
        model=None, needs_nested_docker=False, session_runtime=None,
        working_dir="/workspace/repo", capabilities=(), vault_links=(), audience=None,
        repos=(repo,))
    where = {"machine": "Home", "machine_pub": "b0" * 32, "home_machine": "Home",
             "home_machine_pub": "b0" * 32, "launched_by": "local", "remote": False}
    choice = {"account_id": "acct-1", "signins": [], "selection": None}
    bundle_file, _sha, _prep = microvm_launch.build_bundle(proj, {"session": SESSION}, choice,
                                                          where)
    with bundle_file:
        bundle_file.seek(0)
        tar = tarfile.open(fileobj=io.BytesIO(bundle_file.read()))
    env = json.loads(tar.extractfile(".autonomy/launch.json").read())["harness"]["env"]
    redirected = {env[k] for k in env if k.startswith("GIT_CONFIG_VALUE_")}
    assert "git@github-autonomy:auto-network/autonomy" in redirected
    assert env["AUTONOMY_FETCH_ORIGIN_REPOS"] == "auto-network/autonomy"


def test_a_sessions_microvm_child_is_recorded_as_launched_by_it(env):
    """auto-ugz4x: as a container child of a session, a microVM child records
    launched_by session:<parent> (the machine context and the row)."""
    env.replies.append((202, {"session": SESSION, "vm_state": "ALLOCATED"}, {"ok": True}))
    status, _data, _record = _launch(launched_by="session:auto-parent")
    assert status == 202
    assert env.db.get_session(SESSION)["launched_by"] == "session:auto-parent"
    assert env.built["where"]["launched_by"] == "session:auto-parent"
