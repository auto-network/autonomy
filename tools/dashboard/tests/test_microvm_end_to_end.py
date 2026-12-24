"""S1 (auto-c08ol): a VM session launched from Home's real code reaches a
signed-in harness in a checkout of its repository, through the REAL host
service and the REAL guest agent (microvm_harness). Every earlier test faked
the other side, which is how three defects passed every gate: /vm without
guest_pub, no secrets route on the host, and a repository bundle nothing
cloned. Each of them fails this test.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard.tests import microvm_harness as mh
from tools.dashboard.tests import remote_loopback
from tools.fleet.hostsvc.tests.test_session_api import (  # noqa: F401 - fixture
    ORG, PERSONA, FakeMeasures, keys,
)

pytestmark = pytest.mark.skipif(not mh.can_mount_ramfs(),
                                reason="the guest mounts its secrets ramfs: needs root or "
                                       "user namespaces")

NAME = "auto-1120-070000"
SIZE = {"vcpu": 16, "mem_mib": 16384}
TRANSCRIPT = "-workspace-repo/0199cc00-0000-7000-8000-000000000001.jsonl"
SIGNIN = b'{"claudeAiOauth": {"accessToken": "sk-ant-oat-test"}}'


def _git(cwd, *args):
    return subprocess.run(["git", "-c", f"safe.directory={cwd}", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def world(test_app, keys, monkeypatch, tmp_path):  # noqa: F811
    from agents import primer_renderer, secret_ramfs, session_launcher, workspace_settings
    from tools.dashboard import (microvm_launch, microvm_launch_repo, org_sync_channels,
                                 server, session_presence)
    from tools.fleet.hostsvc import guest_link, session_api

    serving, cert = keys
    # ── Home: this dashboard, the operator signed in, the host on its roster ──
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(mh.HOME_PUB, mh.HOME_ID))
    monkeypatch.setattr(session_presence, "_active_roster",
                        lambda: {mh.HOME_PUB: mh.HOME_ID, mh.HOST_PUB: mh.HOST_ID})
    monkeypatch.setattr(session_presence, "_machine_names",
                        lambda: {mh.HOME_ID: "Home", mh.HOST_ID: "SJC-3"})
    from tools.dashboard.tests.parity_sim import ParitySim
    ParitySim._signed_in(monkeypatch)
    monkeypatch.setattr(org_sync_channels, "provider", lambda: lambda: {
        "autonomy": SimpleNamespace(machine_key=serving, persona_cert=cert)})
    data = tmp_path / "data"
    (data / ".beads" / "orgs" / "autonomy").mkdir(parents=True)
    (data / ".beads" / "orgs" / "autonomy" / "metadata.json").write_text("{}")
    monkeypatch.setattr(session_launcher, "DATA_ROOT", data)
    monkeypatch.setattr(server, "DATA_ROOT", data)
    monkeypatch.setattr(server, "AGENT_RUNS_DIR", data / "agent-runs")
    snapshot = tmp_path / "snapshot"
    (snapshot / "data" / "uploads").mkdir(parents=True)
    monkeypatch.setattr(session_launcher, "_ensure_platform_snapshot", lambda: str(snapshot))
    monkeypatch.setattr(primer_renderer, "render_workspace_primer",
                        lambda proj, where=None, microvm=False, first_session=True: "# primer\n")
    monkeypatch.setattr(workspace_settings, "materialize_startup_script",
                        lambda proj, run_dir: None)

    # ── the host service, its VMs real guest agents ──────────────────────────
    connector = guest_link.UnixDirConnector({})
    # Unix socket paths are bounded (108 bytes): the VMs live under a short
    # directory, not pytest's deep tmp_path.
    import shutil
    import tempfile

    vms = Path(tempfile.mkdtemp(prefix="s1-", dir="/tmp"))
    life = mh.guest_life(vms, connector)
    vm = life.guest(NAME)
    vm.prepare()
    host_app = session_api.build(
        life, host_machine_pub=mh.HOST_PUB, connector=connector,
        state_dir=str(tmp_path / "hoststate"), measures=FakeMeasures(),
        guest_bundle=str(vm.dirs["output"] / ".uploads" / "launch-bundle.tar"),
        guest_output=str(vm.dirs["output"]))
    calls: list = []
    mh.install_wire(monkeypatch, test_app, host_app, calls, genesis=ORG,
                    home_persona=PERSONA, home_serving=serving.public_hex)

    # ── the workspace: a repository, a Claude account, a harness probe ───────
    managed = tmp_path / "managed"
    managed.mkdir()
    _git(managed, "init", "-q", "-b", "master")
    _git(managed, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "base")
    mount = vm.dirs["bundle"] / "workspace" / "repo"
    proj = SimpleNamespace(mounts={}, 
        id="autonomy-developer", graph_project="autonomy", harness="claude",
        image="autonomy/autonomy-developer", default_tags=(), env={}, env_from_host=(),
        model=None, needs_nested_docker=False, session_runtime=None,
        working_dir=str(mount), capabilities=(), vault_links=(), audience=None, repos=())
    monkeypatch.setattr(workspace_settings, "get_workspace",
                        lambda name, org=None: proj if name == proj.id else (_ for _ in ()).throw(KeyError(name)))

    def add_repository(project, *, session, org, host_folders=None, resume=False):
        def add(tar):
            entry = microvm_launch_repo.bundle_repo(managed, tar, "repos/autonomy.bundle")
            # Read-only, detached at the base: a writable checkout is bound
            # from the session disk, which needs root (auto-9wc9v; covered by
            # the guest agent's root tests and the SJC-3 cycles).
            entry.update(mount=str(mount), writable=False, session_branch=None)
            return {"repos": [entry]}
        return add

    monkeypatch.setattr(microvm_launch, "_add_repository", add_repository)
    monkeypatch.setattr(microvm_launch, "_where", lambda host, org=None, launched_by="local": {
        "machine": "Home", "machine_pub": mh.HOME_PUB, "home_machine": "Home",
        "home_machine_pub": mh.HOME_PUB, "launched_by": "local", "remote": False,
        "placement": "a Firecracker microVM on the host SJC-3"})
    signin = session_launcher.CLAUDE_BUNDLE_FILENAME
    monkeypatch.setattr(session_launcher, "choose_launch_signins", lambda harness, account_id=None, account_org=None: (
        "acct-1", [signin], {"account_id": "acct-1", "method": "test"}))
    monkeypatch.setattr(session_launcher, "open_launch_signins",
                        lambda harness, account_id, account_org=None: {signin: SIGNIN})
    # The guest's ramfs and its home are directories here: the harness argv
    # prefix waits for the sign-in where the guest writes it.
    credentials = vm.dirs["home"] / ".claude" / ".credentials.json"
    monkeypatch.setattr(secret_ramfs, "SESSION_SECRET_DST", str(vm.dirs["secrets"]))
    monkeypatch.setitem(session_launcher.SIGNIN_CONTAINER_PATHS, signin, str(credentials))
    probe = vm.dirs["output"] / "probe.txt"
    transcript = vm.dirs["transcripts"] / TRANSCRIPT
    real_prepare = session_launcher.prepare_launch

    def prepare_launch(**kw):
        prep = real_prepare(**kw)
        # The harness: what a signed-in Claude in its checkout would see.
        prep.command = ["sh", "-c",
                        f'{{ echo "signin=$(cat {credentials})"; '
                        f'echo "branch=$(git -c safe.directory=$PWD rev-parse --abbrev-ref HEAD)"; '
                        f'echo "cwd=$PWD"; }} > {probe}; '
                        f'mkdir -p {transcript.parent}; echo \'{{"type":"user"}}\' > {transcript}; '
                        'exec sh']
        return prep

    monkeypatch.setattr(session_launcher, "prepare_launch", prepare_launch)
    try:
        yield SimpleNamespace(app=test_app, host_app=host_app, life=life, vm=vm, calls=calls,
                              probe=probe, mount=mount, managed=managed, data=data)
    finally:
        life.halt_all()
        shutil.rmtree(vms, ignore_errors=True)


async def _until(check, timeout=30.0, every=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if every is not None:
            await every()
        if check():
            return True
        await asyncio.sleep(0.1)
    return False


def test_a_launch_reaches_a_signed_in_harness_in_its_checkout(world):
    from tools.dashboard import microvm_launch, microvm_lifecycle, microvm_transcript
    from tools.dashboard.dao import dashboard_db

    async def run():
        status, data, record = await microvm_launch.launch_on_host(
            None, {"session": NAME, "project": "autonomy-developer",
                   "operation_id": "0f" * 16},
            {"org": mh.SLUG, "persona_pub": mh.HOST_PERSONA, "machine_pub": mh.HOST_PUB}, SIZE)
        assert status == 202, (status, data, record)
        # Home's own lifecycle: each reconcile reads /vm (guest_pub included)
        # and, once the guest is up, seals and delivers the held sign-in.
        assert await _until(lambda: world.probe.exists(),
                            every=lambda: microvm_lifecycle.reconcile(NAME)), \
            f"the harness never ran; calls: {world.calls[-8:]}"
        receiver = microvm_transcript.TranscriptReceiver(world.data / "agent-runs",
                                                        poll_s=0.1)
        receiver.start()
        try:
            run_dir = microvm_launch._run_dir(NAME)
            copied = run_dir / "sessions" / TRANSCRIPT
            assert await _until(lambda: copied.exists() and copied.read_bytes()
                                == b'{"type":"user"}\n'), "the transcript was not copied home"
        finally:
            await receiver.stop()
        # The shared output is read through Home's own route, forwarded.
        status, _h, out = await remote_loopback.http(
            world.app, "GET", f"/api/session/{NAME}/output/probe.txt")
        return status, out

    status, out = asyncio.run(run())
    probe = dict(line.split("=", 1) for line in world.probe.read_text().splitlines())
    assert probe["signin"] == SIGNIN.decode()                     # sealed, delivered, linked
    assert probe["branch"] == "HEAD"                              # cloned, detached at the base
    assert probe["cwd"] == str(world.mount)
    assert _git(world.mount, "rev-parse", "HEAD") == _git(world.managed, "rev-parse", "HEAD")
    assert status == 200 and out == world.probe.read_bytes()
    row = dashboard_db.get_session(NAME)
    assert row["backend"] == "microvm" and row["host_machine_pub"] == mh.HOST_PUB
    assert dashboard_db.get_session_placement(NAME)["host_persona_pub"] == mh.HOST_PERSONA
    assert row["state"] == "LAUNCHING" and row["startup_state"] == "harness_starting"
    paths = {p for _m, _meth, p in world.calls}
    for route in ("/api/session/create", f"/api/session/{NAME}/vm",
                  f"/api/session/{NAME}/secrets", f"/api/session/{NAME}/transcript",
                  f"/api/session/{NAME}/output/probe.txt"):
        assert route in paths, route
