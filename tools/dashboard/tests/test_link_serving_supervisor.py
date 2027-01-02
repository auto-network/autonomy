"""Unit coverage for the serving supervisor's reconciliation logic.

Drives the real ``serve_cert_state`` / grant / binding reads against tmp
stores and real minted certs + key files, but with a FAKE spawn so the
start/stop/idempotence/watchdog decisions are asserted without real
subprocesses. The genuine subprocess-brings-serving-live path is proven
separately in ``test_link_serving_tunnel.py``.

Pinned behaviors (the operator's rule — run iff a valid cert AND a live
grant):

* launches once when a cert + live grant are present, and never double-spawns;
* does not launch with no live grant, an expired cert, a missing key file, or
  a key that does not match the cert;
* stops a running connector when its last grant is revoked;
* the watchdog reconcile relaunches a connector whose process has died.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import link_serving_supervisor as sup

_REPO_ROOT = Path(__file__).resolve().parents[3]
from tools.graph import settings_ops
from tools.dashboard.tests import _serving_vault_kit as vault_kit
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_REVISION,
    NETWORK_BINDING_SET_ID,
    NETWORK_LINK_GRANT_REVISION,
    NETWORK_LINK_GRANT_SET_ID,
)

#: These fixtures mint the CURRENT generation: persona-signed revision 3.
#: A collaborative org's root-signed revision-2 row is no longer "ok" — the
#: relay cannot accept it from a v3 hello — so pinning launch behaviour on one
#: would pin a state the supervisor now deliberately refuses to launch.
#: Revision 2 remains correct for the PERSONAL scope only, and its rules are
#: exercised there.
from tools.graph.schemas.namespace_reservation import (
    NAMESPACE_RESERVATION_REVISION,
    NAMESPACE_RESERVATION_SET_ID,
)
from tools.graph.schemas.service_target import (
    SERVICE_TARGET_REVISION,
    SERVICE_TARGET_SET_ID,
)

ORG = "netorg"
ORG_UUID = "2d4b90cb-0000-4000-8000-000000000000"
ISO = "%Y-%m-%dT%H:%M:%SZ"


class FakeProc:
    def __init__(self):
        self._alive = True
        self._serving = True

    def pid(self):
        return None  # not a real /proc process; never a reap target

    def alive(self):
        return self._alive

    def stop(self):
        self._alive = False

    def serving(self):
        return self._alive and self._serving

    def disconnect(self):
        self._serving = False

    def connect(self):
        self._serving = True

    def die(self):  # simulate a crash for the watchdog test
        self._alive = False


class FakeSpawn:
    def __init__(self):
        self.calls = []
        self.procs = []

    def __call__(self, argv, env, *, log_path=None, ctl_path=None):
        self.calls.append({"argv": argv, "env": env, "log_path": log_path,
                           "ctl_path": ctl_path})
        p = FakeProc()
        self.procs.append(p)
        return p


def test_default_spawn_captures_connector_warnings_in_shared_log(tmp_path):
    """The real supervisor spawn path preserves connector WARNING output."""
    log_path = tmp_path / "serve.log"
    marker = "bounded connector failure marker"
    proc = sup._default_spawn(
        [
            sys.executable,
            "-c",
            f"import logging; logging.warning({marker!r})",
        ],
        dict(os.environ),
        log_path=str(log_path),
    )
    deadline = time.time() + 5
    while proc.alive() and time.time() < deadline:
        time.sleep(0.01)
    assert proc.alive() is False
    assert marker in log_path.read_text()


def test_default_spawn_forces_unbuffered_connector_output(tmp_path):
    log_path = tmp_path / "serve.log"
    proc = sup._default_spawn(
        [
            sys.executable,
            "-c",
            "import sys,time; sys.stdout.write('ready'); time.sleep(0.5)",
        ],
        dict(os.environ),
        log_path=str(log_path),
    )
    deadline = time.time() + 0.4
    while time.time() < deadline and log_path.read_bytes() != b"ready":
        time.sleep(0.01)
    try:
        assert log_path.read_bytes() == b"ready"
    finally:
        proc.stop()


def test_connector_survives_its_parent_death(tmp_path):
    """INVERTED CONTRACT (2026-09-06): a spawned connector must SURVIVE its
    dashboard's death.

    The old PR_SET_PDEATHSIG tie meant every hot reload (fired by every code
    merge) SIGTERMed the serving connector mid-stream — a fleet member pulling
    a bootstrap lost its transfer on every merge and re-pulled from scratch,
    forever. The connector now detaches (start_new_session); orphan protection
    is the successor supervisor's job: adopt a healthy incumbent
    (_adopt_incumbent), reap only the genuinely sick (_reap_strays).
    """
    parent_src = (
        "import os, sys, time\n"
        "from tools.dashboard import link_serving_supervisor as sup\n"
        "proc = sup._default_spawn(\n"
        "    [sys.executable, '-c', 'import time; time.sleep(120)'],\n"
        "    dict(os.environ))\n"
        "print(proc.pid(), flush=True)\n"
        "time.sleep(120)\n"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", parent_src],
        stdout=subprocess.PIPE, cwd=_REPO_ROOT, env=dict(os.environ),
    )
    try:
        child_pid = int(parent.stdout.readline().decode().strip())
        assert _alive(child_pid)
        parent.kill()  # SIGKILL: like a hot reload, no shutdown hook runs
        parent.wait(timeout=10)
        time.sleep(1.0)
        assert _alive(child_pid), (
            "connector died with its parent — a hot reload would sever every "
            "in-flight fleet-sync stream again"
        )
    finally:
        with contextlib.suppress(ProcessLookupError):
            parent.kill()
        with contextlib.suppress(Exception):
            os.kill(child_pid, signal.SIGKILL)


def test_launch_adopts_a_healthy_incumbent_instead_of_reaping(env, monkeypatch):
    """A serving connector from a previous dashboard incarnation is adopted —
    recorded as owned, streams preserved — never killed and relaunched."""
    from tools.dashboard import link_serving_supervisor as sup

    _provision_serve_cert(env)
    state = sup.serve_cert_state(ORG)
    assert state["status"] == "ok", state
    supervisor = sup.ServingSupervisor(spawn=_refusing_spawn)
    incumbent_pid = os.getpid() + 100000  # sentinel; alive() not exercised
    monkeypatch.setattr(sup, "_adopt_connector_credential", lambda *args: True)
    from tools.network import build_version
    monkeypatch.setattr(
        sup, "_probe_ctl_status",
        lambda ctl, *_a: {"ok": True, "serving": True,
                     "boot_commit": build_version.disk_head()},
    )
    monkeypatch.setattr(
        sup, "_iter_connector_pids", lambda org_uuid: iter([incumbent_pid])
    )
    reaped = []
    monkeypatch.setattr(
        supervisor, "_reap_strays", lambda org: reaped.append(org)
    )
    result = supervisor._launch(ORG, state)
    assert result == {"running": True, "reason": "adopted"}
    assert reaped == [], "adoption must preclude the reap"
    handle = supervisor._procs[ORG]
    assert handle.pid() == incumbent_pid
    assert supervisor._credentials[ORG] == (
        state["cert"], state["viewer_cert"], state["child_pub"])
    assert state["viewer_cert"] is None, "revision 3 has no viewer certificate"


def _refusing_spawn(*args, **kwargs):
    raise AssertionError("spawn must not run when an incumbent is adopted")


def test_stale_incumbent_is_replaced_not_adopted(env, monkeypatch):
    """A serving incumbent on an old code generation (boot_commit != disk head,
    or absent = pre-gate connector) must be REPLACED: observed live 2026-09-06,
    a pre-fix connector crashed every fleet stream while answering
    serving=True, and adoption immortalised it."""
    from tools.dashboard import link_serving_supervisor as sup

    _provision_serve_cert(env)
    state = sup.serve_cert_state(ORG)
    assert state["status"] == "ok", state
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)
    monkeypatch.setattr(
        sup, "_probe_ctl_status",
        lambda ctl, *_a: {"ok": True, "serving": True, "boot_commit": "0" * 40},
    )
    reaped = []
    monkeypatch.setattr(
        supervisor, "_reap_strays", lambda org: reaped.append(org)
    )
    result = supervisor._launch(ORG, state)
    assert result == {"running": True, "reason": "launched"}
    assert reaped == [ORG], "stale incumbent must fall through to the reap"
    assert len(spawn.calls) == 1, "a fresh connector must replace it"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def env(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()
    # Orgs-tree hermeticity, no GRAPH_DB pin: the code under test
    # resolves explicit orgs, which a pin silently swallows (73bad14e)
    # and the fail-loud resolver refuses. delenv guards ambient leaks.
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()
    GraphDB.create_org_db(ORG).close()
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    # The serving key is a machine-vault row released into ramfs at launch
    # (graph://67d0aa5f-885 D4): publish the audited recipient, warm the
    # delegate as a sign-on would, stand a temp dir in for the ramfs and the
    # connector working directory.
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(tmp_path / "keycache"))
    (tmp_path / "keycache").mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_NETWORK_KEY_DIR", str(tmp_path / "network"))
    (tmp_path / "network").mkdir(exist_ok=True)
    global _DELEGATE_PRIVATE
    _DELEGATE_PRIVATE = vault_kit.publish_recipient(monkeypatch)
    vault_kit.warm(_DELEGATE_PRIVATE)
    yield tmp_path
    vault_kit.cold()
    GraphDB.close_all_pooled()


_DELEGATE_PRIVATE = None


def _provision_serve_cert(tmp_path, *, ttl=30 * 24 * 3600) -> dict:
    """Mint a real PERSONA-signed tunnel:serve delegate, seal its key into the
    machine vault, and store this machine's serve-cert row + a matching
    binding (graph://67d0aa5f-885 D4, D5)."""
    from tools.network.idkit import KeyPair, Subject, issue_cert

    root = KeyPair.generate()
    persona = KeyPair.generate()
    delegate = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        persona, delegate.public_hex, scope=("tunnel:serve",), org=ORG_UUID,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 300, not_after=now + ttl,
    )
    dns01_cert = issue_cert(
        persona, delegate.public_hex, scope=("serve:dns-01",), org=ORG_UUID,
        subject=cert.subject,
        not_before=cert.not_before, not_after=cert.not_after,
    )
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "auto.network",
        {
            "org_uuid": ORG_UUID,
            "root_pub": root.public_hex,
            "registry_url": "https://auto.network",
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": time.strftime(ISO, time.gmtime(now + ttl)),
        },
        org=ORG,
    )
    vault_kit.store_key(ORG_UUID, delegate.private_hex)
    vault_kit.store_row(
        ORG_UUID, cert=cert.to_json().decode("ascii"), child_pub=delegate.public_hex,
        not_after=cert.not_after, dns01_cert=dns01_cert.to_json().decode("ascii"),
        persona_pub=persona.public_hex,
    )
    return {"root": root, "persona": persona, "delegate": delegate,
            "cert": cert, "viewer_cert": None, "dns01_cert": dns01_cert}


def _put_grant(token="a" * 32, *, meta=None, issued_at=None):
    settings_ops.add_setting(
        NETWORK_LINK_GRANT_SET_ID, NETWORK_LINK_GRANT_REVISION, token,
        {
            "token": token,
            "url": f"https://relay.auto.network/l/{token}",
            "target_uuid": ORG_UUID,  # any uuid; supervisor only checks validity
            "target_type": "present",
            "meta": meta or {},
            "subject": {"kind": "operator", "id": "op-1"},
            "issued_at": issued_at or time.strftime(ISO, time.gmtime()),
        },
        org=ORG,
    )


def _drop_grant(token="a" * 32):
    for m in settings_ops.read_owned_set(NETWORK_LINK_GRANT_SET_ID, org=ORG).members:
        if m.key == token:
            settings_ops.remove_setting(m.id, org=ORG)


def _put_service_publication(*, state="active"):
    reservation_id = "11111111-1111-5111-8111-111111111111"
    now = "2026-09-02T20:00:00.000Z"
    persona_pub = "ab" * 32
    reservation = {
        "persona_pub": persona_pub,
        "persona_label": "persona-" + hashlib.sha256(
            bytes.fromhex(persona_pub)
        ).hexdigest()[:20],
        "app_label": "service",
        "state": state,
        "created_at": now,
        "updated_at": now,
    }
    if state == "released":
        reservation["released_at"] = now
    settings_ops.add_setting(
        NAMESPACE_RESERVATION_SET_ID,
        NAMESPACE_RESERVATION_REVISION,
        reservation_id,
        reservation,
        org=ORG,
    )
    settings_ops.add_setting(
        SERVICE_TARGET_SET_ID,
        SERVICE_TARGET_REVISION,
        reservation_id,
        {
            "machine_id": "cd" * 32,
            "session_id": "auto-test",
            "container_id": "ef" * 32,
            "port": 8000,
            "created_at": now,
            "updated_at": now,
        },
        org=ORG,
    )
    return reservation_id


# ── the run condition ─────────────────────────────────────────


def test_launches_once_with_cert_and_live_grant(env):
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)

    assert s.ensure(ORG) == {"running": True, "reason": "launched"}
    assert len(spawn.calls) == 1
    # idempotent: a second ensure with the proc alive does not respawn
    assert s.ensure(ORG) == {"running": True, "reason": "already-running"}
    assert len(spawn.calls) == 1

    argv = spawn.calls[0]["argv"]
    assert "--relay" in argv and "wss://auto.network" in argv
    assert "--org" in argv and ORG_UUID in argv
    assert "--graph-org" in argv and ORG in argv


def test_no_launch_without_live_grant(env):
    _provision_serve_cert(env)  # cert present, but no grant cached
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.ensure(ORG) == {"running": False, "reason": "no-live-grants"}
    assert spawn.calls == []


@pytest.mark.parametrize("state", ["active", "paused"])
def test_launches_for_bound_service_without_artifact_grant(env, state):
    _provision_serve_cert(env)
    _put_service_publication(state=state)
    spawn = FakeSpawn()

    assert sup.ServingSupervisor(spawn=spawn).ensure(ORG) == {
        "running": True,
        "reason": "launched",
    }
    assert len(spawn.calls) == 1


def test_unbound_or_released_service_does_not_keep_connector_alive(env):
    _provision_serve_cert(env)
    reservation_id = _put_service_publication(state="released")
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)

    assert supervisor.ensure(ORG) == {
        "running": False,
        "reason": "no-live-grants",
    }
    assert spawn.calls == []


def test_no_launch_when_cert_missing(env):
    _put_grant()  # a live grant but no serve-cert provisioned
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.ensure(ORG) == {"running": False, "reason": "missing"}
    assert spawn.calls == []


def test_no_launch_when_cert_expired(env):
    _provision_serve_cert(env, ttl=-10)  # already expired
    _put_grant()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.ensure(ORG) == {"running": False, "reason": "expired"}
    assert spawn.calls == []


def test_no_launch_when_key_is_not_in_the_machine_vault(env):
    _provision_serve_cert(env)
    _put_grant()
    vault_kit.remove_key(ORG_UUID)  # the row names a key the vault does not hold
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.ensure(ORG) == {"running": False, "reason": "key-unvaulted"}
    assert spawn.calls == []


def test_no_launch_when_key_does_not_match_cert(env):
    from tools.network.idkit import KeyPair
    prov = _provision_serve_cert(env)
    _put_grant()
    # A wrong key sealed under the row's own child name.
    vault_kit.store_key(ORG_UUID, KeyPair.generate().private_hex,
                        child_pub=prov["delegate"].public_hex)
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    out = s.ensure(ORG)
    assert out["running"] is False
    assert "does not match" in out["reason"]
    assert spawn.calls == []


def test_no_launch_while_the_vault_cannot_release_the_key(env):
    """A vaulted key the process cannot open yet (the delegate is not warm) is
    a reason to wait, reported verbatim from the vault — never a fault and
    never a guessed cause."""
    _provision_serve_cert(env)
    _put_grant()
    vault_kit.cold()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    out = s.ensure(ORG)
    assert out["running"] is False
    assert "cannot be opened" in out["reason"], out
    assert spawn.calls == []
    # The state itself is still ok: row present, key present, only unopenable.
    assert sup.serve_cert_state(ORG)["status"] == "ok"
    vault_kit.warm(_DELEGATE_PRIVATE)
    assert s.ensure(ORG)["reason"] == "launched"


def test_launch_releases_the_key_into_ramfs_and_keeps_working_files_on_disk(env):
    """graph://67d0aa5f-885 D4 as corrected: --key-file is a mode-0600 ramfs
    release of the vault row; the certificate, control and log files stay in
    the connector working directory; no key file exists there."""
    prov = _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.ensure(ORG)["reason"] == "launched"
    argv = spawn.calls[0]["argv"]
    key_file = argv[argv.index("--key-file") + 1]
    cert_file = argv[argv.index("--cert-file") + 1]
    ctl_file = argv[argv.index("--control-file") + 1]
    assert key_file.startswith(str(env / "keycache" / "serving"))
    assert (os.stat(key_file).st_mode & 0o777) == 0o600
    assert open(key_file).read().strip() == prov["delegate"].private_hex
    assert cert_file.startswith(str(env / "network"))
    assert ctl_file.startswith(str(env / "network"))
    assert spawn.calls[0]["log_path"].startswith(str(env / "network"))
    assert not list((env / "network").glob("*.key")), "no key material on disk"


def test_release_replaces_the_orgs_rotated_out_ramfs_key_and_no_other(env):
    """One serving key per organization: releasing the current key removes the
    release a rotated-out child left in ramfs (dead material: the connector
    reads its key once, at launch) and touches no other organization's."""
    from tools.network.idkit import KeyPair

    delegate = KeyPair.generate()
    vault_key = vault_kit.store_key(ORG_UUID, delegate.private_hex)
    serving_dir = env / "keycache" / "serving"
    serving_dir.mkdir(parents=True)
    rotated_out = serving_dir / f"serve-{ORG_UUID}-{'0' * 64}.key"
    rotated_out.write_text("old")
    other_org = serving_dir / f"serve-{'9' * 8}-{'1' * 64}.key"
    other_org.write_text("theirs")
    state = {"org_uuid": ORG_UUID, "child_pub": delegate.public_hex,
             "vault_key": vault_key,
             "work_base": sup.serving_work_base(ORG_UUID, delegate.public_hex)}

    path, error = sup._release_serving_key(state)

    assert error is None
    assert Path(path) == sup.serving_key_release_path(ORG_UUID, delegate.public_hex)
    assert Path(path).read_text() == delegate.private_hex
    assert (os.stat(path).st_mode & 0o777) == 0o600
    assert not rotated_out.exists()
    assert other_org.read_text() == "theirs"


def test_launch_creates_the_connector_working_directory_on_a_fresh_node(env):
    """A fresh node has no connector working directory: the key writer that
    used to create it as a side effect is gone (graph://67d0aa5f-885 D4), so
    the launch makes it, mode 0700, before the lock and certificate files."""
    import shutil

    _provision_serve_cert(env)
    _put_grant()
    shutil.rmtree(env / "network")
    spawn = FakeSpawn()
    assert sup.ServingSupervisor(spawn=spawn).ensure(ORG)["reason"] == "launched"
    assert (env / "network").is_dir()
    assert (os.stat(env / "network").st_mode & 0o777) == 0o700
    assert not list((env / "network").glob("*.key"))


def test_stops_when_last_grant_revoked(env):
    _provision_serve_cert(env)
    _put_grant()
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.ensure(ORG)["running"] is True
    proc = spawn.procs[0]

    _drop_grant()  # what link_revoke does to the cache
    clock[0] += 60  # past the fresh-tunnel grace, so the watchdog reaps it
    assert s.ensure(ORG) == {"running": False, "reason": "no-live-grants"}
    assert proc.alive() is False  # the connector was stopped


# ── reaping leaked / orphaned connectors ──────────────────────


def _spawn_fake_connector(org_uuid: str):
    """A harmless stand-in for a leaked serving connector: a sleeper whose
    /proc cmdline carries the exact tokens the reaper matches on."""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)",
         sup._CONNECTOR_MODULE, "--org", org_uuid],
    )


def _await_visible(pid: int, org_uuid: str) -> None:
    deadline = time.time() + 5
    while time.time() < deadline:
        if pid in set(sup._iter_connector_pids(org_uuid)):
            return
        time.sleep(0.02)
    raise AssertionError(f"connector pid={pid} never appeared in /proc scan")


def test_iter_connector_pids_matches_by_org(env):
    proc = _spawn_fake_connector(ORG_UUID)
    try:
        _await_visible(proc.pid, ORG_UUID)
        assert proc.pid in set(sup._iter_connector_pids(ORG_UUID))
        # a connector for a different org is not this org's stray
        assert proc.pid not in set(sup._iter_connector_pids("99" * 16))
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_reap_strays_terminates_an_unowned_connector(env):
    _provision_serve_cert(env)  # provisions the binding → org_uuid
    proc = _spawn_fake_connector(ORG_UUID)
    s = sup.ServingSupervisor(spawn=FakeSpawn())
    try:
        _await_visible(proc.pid, ORG_UUID)
        s._reap_strays(ORG)
        proc.wait(timeout=8)
        assert proc.poll() is not None  # the orphan was terminated
    finally:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()


def test_reap_strays_spares_a_connector_this_supervisor_owns(env):
    _provision_serve_cert(env)
    proc = _spawn_fake_connector(ORG_UUID)
    s = sup.ServingSupervisor(spawn=FakeSpawn())
    # Model this pid as the supervisor's own child: the reap must exclude it.
    s._procs[ORG] = SimpleNamespace(pid=lambda: proc.pid, alive=lambda: True)
    try:
        _await_visible(proc.pid, ORG_UUID)
        s._reap_strays(ORG)
        time.sleep(0.4)
        assert proc.poll() is None  # spared
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_launch_reaps_strays_before_spawning(env):
    """Startup with an inherited orphan: the new connector clears the leaked
    generation before it joins the crowd fighting for the relay slot."""
    _provision_serve_cert(env)
    _put_grant()
    stray = _spawn_fake_connector(ORG_UUID)
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    try:
        _await_visible(stray.pid, ORG_UUID)
        assert s.ensure(ORG)["running"] is True
        assert len(spawn.calls) == 1        # our clean connector launched
        stray.wait(timeout=8)
        assert stray.poll() is not None     # the orphan was reaped first
    finally:
        with contextlib.suppress(ProcessLookupError):
            stray.kill()


def test_losing_roster_membership_stops_a_live_connector(env, monkeypatch):
    """The watchdog enforces a changed synced roster on a live child.

    This test previously asserted that a changed SELECTION stopped the
    connector. Under all-machine serving (auto-clune.7) designation alone must
    not stop it — that inversion is asserted in
    `test_a_designation_change_alone_no_longer_stops_a_live_connector`. What
    still holds, and is enforced here, is the stronger condition: a machine
    REMOVED FROM THE ACTIVE ROSTER loses serving on the next reconcile.
    """
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)
    _seed_tunnel_inputs(
        monkeypatch, local="local-machine",
        roster=["local-machine", "other-machine"], selected="local-machine")
    assert supervisor.ensure(ORG)["reason"] == "launched"
    proc = spawn.procs[0]

    _seed_tunnel_inputs(
        monkeypatch, local="local-machine",
        roster=["other-machine"], selected="other-machine")

    assert supervisor.ensure(ORG)["running"] is False
    assert proc.alive() is False
    assert supervisor.running_orgs() == []
    assert len(spawn.calls) == 1


def test_first_publish_cannot_bypass_roster_membership(env, monkeypatch):
    """The no-live-grant start path is gated exactly like reconciliation.

    Designation no longer gates serving (auto-clune.7), so the assertion moves
    to the property this test was actually protecting: a machine that is NOT IN
    THE ACTIVE ROSTER cannot start a connector by taking the first-publish
    path. Real state() is driven to tunnel-server-unassigned, which returns
    before it validates local identity, so the predicate's re-validation is
    what refuses here.
    """
    _provision_serve_cert(env)
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)
    _seed_tunnel_inputs(
        monkeypatch, local="stranger", roster=["a-machine", "b-machine"],
        selected=None)

    assert supervisor.start(ORG)["running"] is False
    assert spawn.calls == []


def test_start_launches_without_a_live_grant(env):
    """First publish: ensure() won't start (no grant yet), but start() must —
    the grant is created BY riding this tunnel, so it cannot pre-exist."""
    _provision_serve_cert(env)  # cert present, NO grant cached
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.ensure(ORG) == {"running": False, "reason": "no-live-grants"}
    assert s.start(ORG) == {"running": True, "reason": "launched"}
    assert len(spawn.calls) == 1
    assert s.start(ORG) == {"running": True, "reason": "already-running"}  # idempotent
    assert len(spawn.calls) == 1


def test_start_refuses_without_a_serve_cert(env):
    spawn = FakeSpawn()  # no serve-cert provisioned
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.start(ORG) == {"running": False, "reason": "missing"}
    assert spawn.calls == []


def test_fresh_tunnel_survives_the_grace_then_is_reaped(env):
    """A just-started tunnel with no grant yet is skipped for one interval, then
    reaped if the publish never cached a grant."""
    _provision_serve_cert(env)
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.start(ORG)["running"] is True
    proc = spawn.procs[0]
    clock[0] += 5  # inside the 20s grace
    assert s.ensure(ORG) == {"running": True, "reason": "fresh-grace"}
    assert proc.alive() is True
    clock[0] += 60  # past the grace, still no grant
    assert s.ensure(ORG) == {"running": False, "reason": "no-live-grants"}
    assert proc.alive() is False


def test_fresh_tunnel_kept_once_its_grant_lands(env):
    """The normal success path: the publish caches its grant within the grace,
    so the tunnel keeps running past the grace with no restart."""
    _provision_serve_cert(env)
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.start(ORG)["running"] is True
    _put_grant()  # the publish round-tripped and cached its grant
    clock[0] += 60  # well past the grace
    assert s.ensure(ORG) == {"running": True, "reason": "already-running"}
    assert spawn.procs[0].alive() is True
    assert len(spawn.calls) == 1  # never respawned


def test_watchdog_reconcile_relaunches_dead_proc(env):
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    s.ensure(ORG)
    assert len(spawn.calls) == 1

    spawn.procs[0].die()          # simulate a crash
    s.ensure_all()                 # what the watchdog thread runs
    assert len(spawn.calls) == 2   # relaunched
    assert s.running_orgs() == [ORG]


def test_watchdog_replaces_alive_child_that_never_serves(env):
    _provision_serve_cert(env)
    _put_grant()
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.ensure(ORG)["reason"] == "launched"
    first = spawn.procs[0]
    first.disconnect()

    clock[0] += sup.CONNECTOR_STARTUP_TIMEOUT_S - 1
    assert s.ensure(ORG) == {"running": True, "reason": "starting"}
    assert len(spawn.calls) == 1

    clock[0] += 2
    assert s.ensure(ORG)["reason"] == "launched"
    assert first.alive() is False
    assert len(spawn.calls) == 2


def test_capacity_wait_survives_the_startup_watchdog(env, monkeypatch):
    clock = [1000.0]
    supervisor = sup.ServingSupervisor(now=lambda: clock[0])
    proc = type("Proc", (), {"_ctl_path": "/fixture/control"})()
    status = {
        "ok": True,
        "serving": False,
        "tunnel": {
            "last_disconnect": {"close_code": sup.CLOSE_RELAY_CAPACITY},
            "next_retry_at": 1060.0,
        },
    }
    monkeypatch.setattr(sup, "_probe_ctl_status", lambda path: status)
    clock[0] = 1045.0
    assert supervisor._live_process_state(ORG, proc) == {
        "running": True, "reason": "relay-at-capacity",
    }
    clock[0] = 1076.0
    assert supervisor._live_process_state(ORG, proc) is None


def test_watchdog_leaves_reconnect_to_child_after_it_has_served(env):
    _provision_serve_cert(env)
    _put_grant()
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.ensure(ORG)["reason"] == "launched"
    proc = spawn.procs[0]

    assert s.ensure(ORG)["reason"] == "already-running"
    proc.disconnect()
    clock[0] += sup.CONNECTOR_STARTUP_TIMEOUT_S * 2
    assert s.ensure(ORG) == {"running": True, "reason": "reconnecting"}
    assert proc.alive() is True
    assert len(spawn.calls) == 1


def test_a_connector_that_served_then_wedged_is_eventually_replaced(env):
    """The gap the reconnect grace used to leave open.

    A child that completes one handshake and then stops serving forever is
    alive, correctly credentialed, and useless. Because it had served, it was
    exempt from the startup deadline and no other path reaped it, so the
    supervisor reported it running indefinitely and a guest reached nothing.
    """
    _provision_serve_cert(env)
    _put_grant()
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.ensure(ORG)["reason"] == "launched"
    wedged = spawn.procs[0]
    assert s.ensure(ORG)["reason"] == "already-running"

    wedged.disconnect()

    # Still inside the window its own reconnect loop owns: left alone.
    clock[0] += sup.CONNECTOR_RECONNECT_TIMEOUT_S - 1
    assert s.ensure(ORG) == {"running": True, "reason": "reconnecting"}
    assert wedged.alive() is True
    assert len(spawn.calls) == 1

    # Past it, the process is wedged rather than reconnecting: replace it.
    clock[0] += 2
    assert s.ensure(ORG)["reason"] == "launched"
    assert wedged.alive() is False
    assert len(spawn.calls) == 2


def test_reconnect_deadline_is_measured_from_last_serving_not_launch(env):
    """A connector serving normally for a long time is never reaped for age.

    Measuring from launch would replace every healthy long-lived connector
    the moment it outlived the deadline, which is the opposite failure.
    """
    _provision_serve_cert(env)
    _put_grant()
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.ensure(ORG)["reason"] == "launched"
    proc = spawn.procs[0]

    for _ in range(5):
        clock[0] += sup.CONNECTOR_RECONNECT_TIMEOUT_S / 2
        assert s.ensure(ORG) == {"running": True, "reason": "already-running"}

    assert proc.alive() is True
    assert len(spawn.calls) == 1, "a serving connector must never be churned"


def test_only_one_dashboard_process_owns_an_org_connector(env):
    """Independent dashboard supervisors share one process-wide file lock.

    A non-owner must neither spawn a competing connector nor remove the
    owner's shared control descriptor.  Once the owner stops, another
    dashboard may acquire ownership normally.
    """
    _provision_serve_cert(env)
    _put_grant()
    first_spawn = FakeSpawn()
    second_spawn = FakeSpawn()
    first = sup.ServingSupervisor(spawn=first_spawn)
    second = sup.ServingSupervisor(spawn=second_spawn)

    assert first.ensure(ORG)["reason"] == "launched"
    assert second.ensure(ORG) == {
        "running": True,
        "reason": "owned-by-other-dashboard",
    }
    assert len(first_spawn.calls) == 1
    assert second_spawn.calls == []

    first.stop_all()
    assert second.ensure(ORG)["reason"] == "launched"
    assert len(second_spawn.calls) == 1
    second.stop_all()


def test_pre_spawn_failure_releases_org_ownership(env, monkeypatch):
    """A failed owner must not prevent another dashboard from taking over."""
    _provision_serve_cert(env)
    _put_grant()
    first = sup.ServingSupervisor(spawn=FakeSpawn())
    second_spawn = FakeSpawn()
    second = sup.ServingSupervisor(spawn=second_spawn)
    original = sup._materialize_cert

    def fail_materialization(*_args, **_kwargs):
        raise OSError("simulated certificate write failure")

    monkeypatch.setattr(sup, "_materialize_cert", fail_materialization)
    with pytest.raises(OSError, match="simulated certificate write failure"):
        first.ensure(ORG)

    monkeypatch.setattr(sup, "_materialize_cert", original)
    assert second.ensure(ORG)["reason"] == "launched"
    assert len(second_spawn.calls) == 1
    second.stop_all()


def test_reprovisioned_credential_restarts_existing_connector(env):
    from tools.network.idkit import KeyPair, Subject, issue_cert

    provisioned = _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    assert s.ensure(ORG)["reason"] == "launched"
    original = spawn.procs[0]

    replacement = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        provisioned["persona"],
        replacement.public_hex,
        scope=("tunnel:serve",),
        org=ORG_UUID,
        subject=Subject("persona", provisioned["persona"].public_hex),
        not_before=now - 10,
        not_after=now + 30 * 24 * 3600,
    )
    vault_kit.store_key(ORG_UUID, replacement.private_hex)
    vault_kit.store_row(
        ORG_UUID, cert=cert.to_json().decode("ascii"), child_pub=replacement.public_hex,
        not_after=cert.not_after, persona_pub=provisioned["persona"].public_hex,
    )

    assert s.ensure(ORG)["reason"] == "launched"
    assert original.alive() is False
    assert len(spawn.calls) == 2


def test_legacy_operator_serve_cert_requires_reprovision(
    env, monkeypatch,
):
    from tools.network.idkit import KeyPair, Subject, issue_cert

    root = KeyPair.generate()
    child = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        root,
        child.public_hex,
        scope=("tunnel:serve",),
        org=ORG_UUID,
        subject=Subject("operator", "legacy-browser"),
        not_before=now - 10,
        not_after=now + 3600,
    )
    row = {
        "cert": cert.to_json().decode("ascii"),
        "root_pub": root.public_hex,
        "not_after": cert.not_after,
        "child_pub": child.public_hex,
        "vault_key": f"serving-key.{ORG_UUID}.{child.public_hex}",
    }
    monkeypatch.setattr(sup, "_binding_org_uuid", lambda org: ORG_UUID)
    monkeypatch.setattr(sup, "machine_serve_cert_row", lambda org_uuid: row)
    monkeypatch.setattr(sup, "serving_key_present", lambda vault_key: True)

    # The PERSONAL scope, because that is where revision 2 still lives: an org
    # no longer reaches these identity rules at all (see the org case below).
    state = sup.serve_cert_state(None)
    assert state["status"] == "identity-invalid"
    assert "reprovision" in state["error"]

    # The same row under an ORG is refused earlier and for a different reason:
    # root-signed is the retired mint, and the relay anchors an org hello at
    # the cert's persona. Not broken — superseded, and repaired by signing in.
    org_state = sup.serve_cert_state(ORG)
    assert org_state["status"] == "legacy-root-signed"
    assert "sign in again" in org_state["error"]


def test_serve_cert_ok_reflects_status(env):
    assert sup.serve_cert_ok(ORG) is False
    _provision_serve_cert(env)
    assert sup.serve_cert_ok(ORG) is True


def test_bootstrap_ensures_and_arms_watchdog(env, monkeypatch):
    """Startup entry discovers, reconciles, and watches the local org."""
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    # bootstrap() uses the process singleton; point it at our fake-spawn one.
    s = sup.ServingSupervisor(spawn=spawn)
    monkeypatch.setattr(sup, "_SINGLETON", s)
    monkeypatch.setattr(sup, "_discover_startup_orgs", lambda: [ORG])

    out = sup.bootstrap()
    assert out is s
    assert len(spawn.calls) == 1          # reconciled → launched
    assert s._watchdog is not None        # watchdog armed
    s.stop_all()
    assert s._watchdog is None            # can be armed again in the same process


def test_startup_org_discovery_covers_every_local_org(env, monkeypatch, tmp_path):
    monkeypatch.setenv("GRAPH_ORG", ORG)  # deliberately inert
    # Phase 1 tests the PINNED branch explicitly (the fixture no longer
    # pins): with GRAPH_DB set, discovery collapses to the pinned database's
    # own scopeless slot — nothing ambient can label or widen it.
    monkeypatch.setenv("GRAPH_DB", str(tmp_path / "pin.db"))
    assert sup._discover_startup_orgs() == ["personal"]

    monkeypatch.delenv("GRAPH_DB")
    # The inventory lists the operator's local stores by name beside the
    # organizations. The personal store is one scope under one name; the
    # machine store is not a serving scope (live 2026-09-15: a scopeless
    # None beside "personal" ran two connectors for one credential).
    monkeypatch.setattr(
        "tools.graph.org_ops.list_orgs",
        lambda: [SimpleNamespace(slug=slug, type=kind) for slug, kind in (
            ("autonomy", "shared"), ("dynbench", "shared"), ("machine", "personal"),
            ("notes-of-others", "followed"), ("personal", "personal"))],
    )
    assert sup._discover_startup_orgs() == ["personal", "autonomy", "dynbench"]


def test_a_scope_is_a_store_name_and_none_is_refused():
    """The personal store has exactly one name here. A caller that still
    spells it ``None`` is refused at the call, not routed to a second
    connector for the same credential."""
    s = sup.ServingSupervisor(spawn=FakeSpawn())
    for call in (s.ensure, s.start, s.restart):
        with pytest.raises(TypeError):
            call(None)
    with pytest.raises(TypeError):
        sup.control(None, "connector-status", {})
    assert s._managed == set()


# ── when a serving credential is due for renewal ──


def _renewal_decision(ttl_days: float) -> dict:
    """What the status route tells the browser about a cert with this much
    life left: the JSON body of GET /api/network/serve-cert."""
    import json as _json

    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import network_routes

    app = Starlette(routes=network_routes.ROUTES)
    # The route refuses a cross-org read; scope the caller to this org, as a
    # signed-in browser would be.
    previous = os.environ.get("GRAPH_ORG")
    os.environ["GRAPH_ORG"] = ORG
    try:
        with TestClient(app) as client:
            resp = client.get(f"/api/network/serve-cert?org={ORG}")
    finally:
        if previous is None:
            os.environ.pop("GRAPH_ORG", None)
        else:
            os.environ["GRAPH_ORG"] = previous
    body = _json.loads(resp.content)
    assert resp.status_code == 200, body
    return body


def test_a_fresh_credential_is_not_reminted_on_every_sign_in(env, tmp_path):
    """A 30-day delegate has 30 days left the moment it is minted, so it must
    sit well clear of the threshold -- otherwise signing in daily would mint a
    new credential every day."""
    _provision_serve_cert(tmp_path, ttl=30 * 24 * 3600)
    decision = _renewal_decision(30)
    assert decision["status"] == "ok"
    assert decision["required"] is False
    assert 29 < decision["days_remaining"] <= 30


def test_a_credential_past_its_first_ten_days_is_renewed(env, tmp_path):
    """Renewing below 20 days of a 30-day life means a fresh credential is
    left alone for its first 10 days and replaced by any sign-in after that --
    at most one mint per 10 days, however often the operator signs in."""
    _provision_serve_cert(tmp_path, ttl=19 * 24 * 3600)
    decision = _renewal_decision(19)
    assert decision["required"] is True
    assert decision["status"] == "ok", (
        "still perfectly usable -- serving must not stop while it is renewed")
    assert 18 < decision["days_remaining"] <= 19


def test_a_credential_days_from_death_is_renewed(env, tmp_path):
    """The case that went unnoticed: valid, so the old check called it 'ok'
    and never re-minted, and it would have expired before anything replaced
    it."""
    _provision_serve_cert(tmp_path, ttl=4 * 24 * 3600)
    decision = _renewal_decision(4)
    assert decision["required"] is True
    assert 3 < decision["days_remaining"] <= 4


def test_serving_probe_is_deterministic_and_never_raises(monkeypatch):
    """The tunnel/serving indicators call ``bool(get_supervisor().serving())``.

    Before this method existed on ServingSupervisor, that call AttributeError'd
    on every request and both consumers swallowed it in a broad ``except`` —
    the flag tray degraded to a dim "Tunnel state is unavailable" tile that
    could never show Down, and the fleet page fell through to a green
    "Serving". (The old test_unlock_state_sync stub gave get_supervisor a fake
    ``serving`` method, so the missing-method bug slipped past every test.)
    serving() must EXIST, return a bool, and never raise: a dead connector
    reads False (Down), a live handshaking one True.
    """
    s = sup.ServingSupervisor()

    # No connector reachable (orphan .ctl descriptor / refused socket) — the
    # exact live-dead state: control raises TunnelUnavailable.
    monkeypatch.setattr(sup, "control", _raise(sup.TunnelUnavailable(
        "no control listener", kind="no-listener")))
    assert s.serving() is False

    # A connector that answers but is not serving -> False.
    monkeypatch.setattr(sup, "control", lambda *_a, **_k: {"ok": True, "serving": False})
    assert s.serving() is False
    # ok False -> False even if it claims serving.
    monkeypatch.setattr(sup, "control", lambda *_a, **_k: {"ok": False, "serving": True})
    assert s.serving() is False
    # Only a live, handshaking connector -> True.
    monkeypatch.setattr(sup, "control", lambda *_a, **_k: {"ok": True, "serving": True})
    assert s.serving() is True

    # Any unexpected probe error is still False, never propagated to callers.
    monkeypatch.setattr(sup, "control", _raise(RuntimeError("unexpected")))
    assert s.serving() is False


def _raise(exc):
    def _fn(*_a, **_k):
        raise exc
    return _fn


def _lame_duck_fixture(env, monkeypatch, *, now=None):
    """Provision + adopt a STALE incumbent that reports one active stream.

    Returns (supervisor, spawn, sleeper, probe) where probe is a mutable
    dict later reconcile passes read active_streams from."""
    from tools.dashboard import link_serving_supervisor as sup

    _provision_serve_cert(env)
    state = sup.serve_cert_state(ORG)
    assert state["status"] == "ok", state
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn, now=now)
    # A real process so _AdoptedProc.alive() holds during later reconciles.
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    from tools.dashboard.connector_key_resolution import register
    register(sleeper.pid, ORG_UUID, ORG, "0" * 40)
    probe = {"ok": True, "serving": True, "boot_commit": "0" * 40,
             "active_streams": 1, "stream_activity_age_s": 1.0}
    # A killed duck's control socket goes silent — mirror that, or the
    # re-launch after replacement would re-adopt the corpse forever.
    monkeypatch.setattr(
        sup, "_probe_ctl_status",
        lambda ctl, *_a: dict(probe) if sleeper.poll() is None else None,
    )
    monkeypatch.setattr(
        sup, "_iter_connector_pids", lambda org_uuid: iter([sleeper.pid])
    )
    reaped = []
    monkeypatch.setattr(
        supervisor, "_reap_strays", lambda org: reaped.append(org)
    )
    # Reconcile gates that are out of scope here: eligible + live grant.
    monkeypatch.setattr(
        sup.ServingSupervisor, "_fleet_eligibility",
        staticmethod(lambda: SimpleNamespace(
            allowed=True, active_machine_count=0, reason="",
            selected_machine_id=None,
        )),
    )
    monkeypatch.setattr(sup, "_has_live_grant", lambda org, now: True)
    # The incumbent is stale against a known disk commit. Unpatched, the
    # head came from git, and a checkout without a resolvable .git (a
    # worktree mounted alone, an exported tree) read as None, meaning
    # "currency unknown", so the duck was adopted rather than drained.
    from tools.network import build_version
    monkeypatch.setattr(build_version, "disk_head", lambda: "d" * 40)
    return supervisor, spawn, sleeper, probe, reaped, state


def test_stale_incumbent_mid_stream_is_adopted_as_lame_duck(env, monkeypatch):
    """A stale-code incumbent WITH an active stream drains instead of dying:
    recycling on every /app commit killed every first-contact fleet transfer
    (~66s generations vs a multi-minute 325MiB pull, live 2026-09-06)."""
    supervisor, spawn, sleeper, _probe, reaped, state = _lame_duck_fixture(
        env, monkeypatch)
    try:
        result = supervisor._launch(ORG, state)
        assert result == {"running": True, "reason": "lame-duck-draining"}
        assert reaped == [], "a draining duck must not be reaped"
        assert spawn.calls == [], "no replacement until the duck drains"
        assert ORG in supervisor._lame_duck_since
    finally:
        sleeper.kill()


def test_lame_duck_is_replaced_once_streams_drain(env, monkeypatch):
    supervisor, spawn, sleeper, probe, _reaped, state = _lame_duck_fixture(
        env, monkeypatch)
    try:
        assert supervisor._launch(ORG, state)["reason"] == "lame-duck-draining"
        assert supervisor.ensure(ORG)["reason"] == "lame-duck-draining"
        probe["active_streams"] = 0
        result = supervisor.ensure(ORG)
        assert result["reason"] == "launched"
        assert len(spawn.calls) == 1, "drained duck must be replaced"
        assert ORG not in supervisor._lame_duck_since
    finally:
        sleeper.kill()


def test_lame_duck_is_replaced_at_the_drain_deadline(env, monkeypatch):
    from tools.dashboard import link_serving_supervisor as sup

    clock = {"t": 1000.0}
    supervisor, spawn, sleeper, _probe, _reaped, state = _lame_duck_fixture(
        env, monkeypatch, now=lambda: clock["t"])
    try:
        assert supervisor._launch(ORG, state)["reason"] == "lame-duck-draining"
        clock["t"] += sup.LAME_DUCK_DRAIN_DEADLINE_S - 1
        assert supervisor.ensure(ORG)["reason"] == "lame-duck-draining"
        clock["t"] += 2
        result = supervisor.ensure(ORG)
        assert result["reason"] == "launched", (
            "streams still active, but the deadline bounds stale serving"
        )
        assert len(spawn.calls) == 1
    finally:
        sleeper.kill()


def _running_connector(env, monkeypatch, *, disk):
    """A launched FakeProc connector under a reconcile that is eligible and
    has a live grant; ``disk`` is a mutable dict the disk-head stub reads."""
    from tools.dashboard import link_serving_supervisor as sup
    from tools.network import build_version

    _provision_serve_cert(env)
    state = sup.serve_cert_state(ORG)
    assert state["status"] == "ok", state
    monkeypatch.setattr(build_version, "disk_head", lambda: disk["head"])
    monkeypatch.setattr(
        sup.ServingSupervisor, "_fleet_eligibility",
        staticmethod(lambda: SimpleNamespace(
            allowed=True, active_machine_count=0, reason="",
            selected_machine_id=None,
        )),
    )
    monkeypatch.setattr(sup, "_has_live_grant", lambda org, now: True)
    monkeypatch.setattr(sup, "_iter_connector_pids", lambda org_uuid: iter([]))
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)
    monkeypatch.setattr(supervisor, "_reap_strays", lambda org: None)
    assert supervisor.ensure(ORG)["reason"] == "launched"
    assert supervisor._boot_commit[ORG] == disk["head"]
    return sup, supervisor, spawn


def test_watchdog_replaces_an_idle_connector_when_the_disk_head_moves(env, monkeypatch):
    """A tools/network-only merge never hot-reloads the dashboard; the
    watchdog itself must notice the code generation moved (2026-09-06)."""
    disk = {"head": "a" * 40}
    sup, supervisor, spawn = _running_connector(env, monkeypatch, disk=disk)
    monkeypatch.setattr(sup, "_probe_ctl_status",
                        lambda ctl, *_a: {"ok": True, "serving": True, "active_streams": 0})
    assert supervisor.ensure(ORG)["reason"] == "already-running"
    assert len(spawn.calls) == 1, "unchanged disk head: leave it alone"
    disk["head"] = "b" * 40
    assert supervisor.ensure(ORG)["reason"] == "launched"
    assert len(spawn.calls) == 2, "moved disk head + idle: replaced"
    assert spawn.procs[0].alive() is False
    assert supervisor._boot_commit[ORG] == "b" * 40


def test_watchdog_lame_ducks_a_streaming_connector_when_the_disk_head_moves(env, monkeypatch):
    disk = {"head": "a" * 40}
    sup, supervisor, spawn = _running_connector(env, monkeypatch, disk=disk)
    probe = {"ok": True, "serving": True, "active_streams": 1,
             "stream_activity_age_s": 1.0}
    monkeypatch.setattr(sup, "_probe_ctl_status", lambda ctl, *_a: dict(probe))
    disk["head"] = "b" * 40
    assert supervisor.ensure(ORG)["reason"] == "lame-duck-draining"
    assert len(spawn.calls) == 1, "mid-stream: drained, not severed"
    assert spawn.procs[0].alive() is True
    probe["active_streams"] = 0
    assert supervisor.ensure(ORG)["reason"] == "launched"
    assert len(spawn.calls) == 2, "drained: replaced on the new generation"


def test_stale_incumbent_with_a_stuck_stream_counter_is_replaced(env, monkeypatch):
    """active_streams=1 with NO recent activity is a leaked counter, not a
    stream (held 5+ min live 2026-09-06): the stale connector is replaced,
    never kept as a lame duck."""
    from tools.dashboard import link_serving_supervisor as sup

    _provision_serve_cert(env)
    state = sup.serve_cert_state(ORG)
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)
    monkeypatch.setattr(
        sup, "_probe_ctl_status",
        lambda ctl, *_a: {"ok": True, "serving": True, "boot_commit": "0" * 40,
                     "active_streams": 1, "stream_activity_age_s": 900.0},
    )
    reaped = []
    monkeypatch.setattr(supervisor, "_reap_strays", lambda org: reaped.append(org))
    assert supervisor._launch(ORG, state)["reason"] == "launched"
    assert reaped == [ORG] and len(spawn.calls) == 1
    assert ORG not in supervisor._lame_duck_since

# -- activation: real predicate, faked inputs (auto-clune.7) -------------------
#
# These drive the REAL fleet_tunnel_server.state() and the REAL
# tunnel_serving_permitted() by faking their INPUTS — roster, local identity,
# stored selection. Patching `_serving_permitted` to return a bool would test
# supervisor branching only and would never exercise the roster re-validation
# that is this change's entire safety property.


def _seed_tunnel_inputs(monkeypatch, *, local, roster, selected, joining=False):
    """Make the real state() reach a chosen designation outcome."""
    from tools.network import fleet_tunnel_server as fts

    entries = tuple(roster)
    monkeypatch.setattr(fts.machine_boot, "machine_id", lambda **k: local)
    monkeypatch.setattr(fts.machine_boot, "is_joining", lambda **k: joining)
    monkeypatch.setattr(fts, "_personal_root_pub", lambda: "aa" * 32)
    monkeypatch.setattr(fts.fleet_roster, "load_entries", lambda **k: entries)
    monkeypatch.setattr(
        fts.fleet_roster, "resolve",
        lambda entries, anchor_root_pub: {
            m: SimpleNamespace(machine_id=m) for m in roster})
    monkeypatch.setattr(fts, "_stored_selection", lambda: (selected, None))


def test_an_active_non_selected_member_may_now_serve(env, monkeypatch):
    """Designation alone no longer withholds serving. Real state() returns
    not-designated here — this machine is rostered but another is selected —
    and the connector launches anyway."""
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    _seed_tunnel_inputs(
        monkeypatch, local="local-machine",
        roster=["local-machine", "other-machine"], selected="other-machine")
    from tools.network import fleet_tunnel_server as fts
    assert fts.state().reason == "not-designated"      # the real gate is exercised
    assert fts.state().allowed is False                # election unchanged

    assert sup.ServingSupervisor(spawn=spawn).ensure(ORG)["running"] is True


def test_a_machine_absent_from_the_roster_still_refuses(env, monkeypatch):
    """NEGATIVE CONTROL, and the property the old test was protecting. With no
    selection assigned, state() returns tunnel-server-unassigned BEFORE it
    validates local identity, so the predicate re-validates roster membership.
    A machine that is not in the active roster must not serve."""
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    _seed_tunnel_inputs(
        monkeypatch, local="stranger", roster=["a-machine", "b-machine"],
        selected=None)

    result = sup.ServingSupervisor(spawn=spawn).ensure(ORG)

    assert result["running"] is False
    # The refusal must name the ACTUAL cause. state() returns
    # tunnel-server-unassigned before it validates membership, so reporting the
    # election's reason here would send an operator looking for a missing
    # assignment when the machine simply is not in the roster.
    assert result["reason"] == "machine-not-rostered"
    assert spawn.calls == []


def test_the_stop_log_names_the_actual_cause(env, monkeypatch, caplog):
    """The RETURN value is read by an API caller; the LOG is what an operator
    reads when asking why a connector is not running. Both must carry the same
    effective reason, or the likelier diagnostic path is the misleading one: a
    machine dropped from the roster would be logged as an assignment problem and
    send the operator after a selection that is not the cause."""
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)
    _seed_tunnel_inputs(
        monkeypatch, local="local-machine",
        roster=["local-machine", "other-machine"], selected="local-machine")
    assert supervisor.ensure(ORG)["running"] is True   # a live proc to stop

    # Dropped from the roster with no selection stored: state() reports
    # tunnel-server-unassigned, the predicate reports machine-not-rostered.
    _seed_tunnel_inputs(
        monkeypatch, local="local-machine", roster=["other-machine"], selected=None)
    with caplog.at_level(logging.WARNING, logger=sup._log.name):
        result = supervisor.ensure(ORG)

    assert result["reason"] == "machine-not-rostered"
    stops = [r.getMessage() for r in caplog.records
             if "stopping serving connector" in r.getMessage()]
    assert stops, "a stop must never be silent"
    assert "machine-not-rostered" in stops[-1]
    assert "tunnel-server-unassigned" not in stops[-1]


def test_a_machine_with_no_durable_identity_still_refuses(env, monkeypatch):
    """The second condition state() had not reached at tunnel-server-unassigned."""
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    _seed_tunnel_inputs(
        monkeypatch, local=None, roster=["a-machine", "b-machine"], selected=None)
    result = sup.ServingSupervisor(spawn=spawn).ensure(ORG)

    assert result["running"] is False
    assert result["reason"] == "machine-identity-missing"
    assert spawn.calls == []


def test_a_machine_mid_join_still_refuses(env, monkeypatch):
    """Preserved negative control: a joining machine fails closed so it never
    serves as a second primary before its roster arrives."""
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    _seed_tunnel_inputs(
        monkeypatch, local="local-machine", roster=[], selected=None, joining=True)

    assert sup.ServingSupervisor(spawn=spawn).ensure(ORG)["running"] is False
    assert spawn.calls == []


def test_a_designation_change_alone_no_longer_stops_a_live_connector(env, monkeypatch):
    """The inverted premise, stated explicitly. The watchdog used to stop a
    connector when the synced selection named another machine; under
    all-machine serving it must not, provided this machine is still rostered."""
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)
    _seed_tunnel_inputs(
        monkeypatch, local="local-machine",
        roster=["local-machine", "other-machine"], selected="local-machine")
    assert supervisor.ensure(ORG)["running"] is True
    proc = spawn.procs[0]

    _seed_tunnel_inputs(
        monkeypatch, local="local-machine",
        roster=["local-machine", "other-machine"], selected="other-machine")

    assert supervisor.ensure(ORG)["running"] is True
    assert proc.alive() is True


# ── launch exits: UNARMED is a named state (graph://1418ca10-588 D2) ────────

def test_launch_exits_before_serving_are_tallied_and_cleared_on_serving(env):
    """Home 2026-09-17: the personal connector exited every 20 s for 30 h
    and each relaunch read as 'starting'. Consecutive launch exits are now a
    tally with a first-exit time, cleared the moment the scope serves."""
    _provision_serve_cert(env)
    _put_grant()
    clock = [1000.0]
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn, now=lambda: clock[0])
    assert s.ensure(ORG)["reason"] == "launched"
    assert s.launch_exit_state(ORG) is None

    for expected in (1, 2, 3):
        proc = spawn.procs[-1]
        proc.disconnect()   # never served
        proc.die()          # exited at launch
        clock[0] += 20
        s.ensure_all()
        state = s.launch_exit_state(ORG)
        assert state["count"] == expected
        assert state["since"] == 1020.0
        assert state["last_exit_at"] == clock[0]
    assert len(spawn.calls) == 4

    spawn.procs[-1].connect()  # the next launch serves
    s.ensure(ORG)
    assert s.launch_exit_state(ORG) is None


def test_a_crash_after_serving_is_not_a_launch_exit(env):
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    s.ensure(ORG)
    s.ensure(ORG)  # observed serving
    spawn.procs[0].die()
    s.ensure_all()
    assert len(spawn.calls) == 2
    assert s.launch_exit_state(ORG) is None


def test_scope_states_names_unarmed_only_with_an_absent_key_file(env, monkeypatch, tmp_path):
    _provision_serve_cert(env)
    _put_grant()
    spawn = FakeSpawn()
    s = sup.ServingSupervisor(spawn=spawn)
    monkeypatch.setattr(sup, "get_supervisor", lambda: s)
    # scope_states asks the authoritative control probe; the fake process
    # has no control socket, so answer from the fake's own serving flag.
    monkeypatch.setattr(s, "serving", lambda scope=sup.PERSONAL_SCOPE: spawn.procs[-1].serving())
    # The binding names the org the credential was provisioned for; the
    # machine-homed serve-cert row is keyed by that org_uuid.
    monkeypatch.setattr(
        sup, "_load_binding",
        lambda org: ({"org_uuid": ORG_UUID, "registry_url": "https://registry.test"}, None),
    )
    keycache = tmp_path / "keycache"
    keycache.mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(keycache))
    s.ensure(ORG)
    for _ in range(2):
        spawn.procs[-1].disconnect(); spawn.procs[-1].die(); s.ensure_all()
    spawn.procs[-1].disconnect()
    row = sup.scope_states([(ORG, ORG)])[0]
    assert row["state"] == "unarmed" and row["launch_exits"]["count"] == 2
    assert row["cache_present"] is False and row["serving"] is False

    (keycache / f"fleet-connector-runtime.{ORG_UUID}.json").write_text("{}")
    row = sup.scope_states([(ORG, ORG)])[0]
    assert row["state"] == "launch-failing" and row["cache_present"] is True

    spawn.procs[-1].connect()
    row = sup.scope_states([(ORG, ORG)])[0]
    assert row["state"] == "serving"


def test_personal_service_publication_keeps_the_personal_connector_serving(monkeypatch):
    """Personal is the default publisher of the dashboard's relay route
    (auto-4urxx): a personal reservation with a bound target is a live
    publication for the connector rule, exactly like an organization's."""
    from tools.dashboard import service_publication

    rows = {"personal": ([{"reservation_id": "r1", "state": "active"}], [{"reservation_id": "r1"}]),
            "idle": ([{"reservation_id": "r2", "state": "active"}], [])}
    monkeypatch.setattr(service_publication, "list_reservations", lambda org: rows[org][0])
    monkeypatch.setattr(service_publication, "list_service_targets", lambda org: rows[org][1])

    assert sup._has_live_service_publication("personal") is True
    assert sup._has_live_service_publication("idle") is False


def test_reconcile_records_and_logs_its_outcome_once_per_change(env, caplog):
    """Windows run 5 (2026-09-27): the personal connector stayed down behind
    a live publication for eight minutes and the log said nothing. Every
    reconcile now records {running, reason}; a change is logged once."""
    _provision_serve_cert(env)
    spawn = FakeSpawn()
    supervisor = sup.ServingSupervisor(spawn=spawn)

    with caplog.at_level("INFO", logger=sup._log.name):
        first = supervisor.ensure(ORG)
        assert first == {"running": False, "reason": "no-live-grants"}
        assert supervisor.last_outcome(ORG) == {
            "running": False, "reason": "no-live-grants",
            "detail": "grant=False publication=False fleet_members=False member=False",
        }
        refusals = [r for r in caplog.records if "reason=no-live-grants" in r.getMessage()]
        assert len(refusals) == 1 and refusals[0].levelname == "WARNING"
        assert f"org={ORG}" in refusals[0].getMessage()
        assert "publication=False" in refusals[0].getMessage()

        supervisor.ensure(ORG)  # same outcome: nothing new in the log
        assert len([r for r in caplog.records if "reason=no-live-grants" in r.getMessage()]) == 1

        _put_service_publication(state="active")
        assert supervisor.ensure(ORG) == {"running": True, "reason": "launched"}
        assert supervisor.last_outcome(ORG) == {"running": True, "reason": "launched"}
        launched = [r for r in caplog.records if "reason=launched" in r.getMessage()]
        assert len(launched) == 1 and launched[0].levelname == "INFO"
    assert supervisor.last_outcome("never-reconciled") is None


# ── replace only when loaded code changed (auto-j6ssc) ──────────────────────


def _fingerprinted(monkeypatch, tmp_path, text="X = 1\n"):
    import hashlib
    from tools.dashboard import connector_code
    monkeypatch.setattr(connector_code, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(connector_code, "_DIGEST_CACHE", {})
    (tmp_path / "loaded.py").write_text(text)
    return [["loaded.py", hashlib.sha256(text.encode()).hexdigest()]]


def test_watchdog_keeps_a_connector_when_the_commit_changed_none_of_its_code(
        env, monkeypatch, tmp_path):
    """A skill-only commit (2026-09-27 16:07Z) must not restart serving."""
    disk = {"head": "a" * 40}
    sup, supervisor, spawn = _running_connector(env, monkeypatch, disk=disk)
    files = _fingerprinted(monkeypatch, tmp_path)
    probes = []

    def probe(ctl, args=None):
        probes.append(args)
        return {"ok": True, "serving": True, "active_streams": 0,
                "code_files": files}
    monkeypatch.setattr(sup, "_probe_ctl_status", probe)
    disk["head"] = "b" * 40
    assert supervisor.ensure(ORG)["reason"] == "already-running"
    assert len(spawn.calls) == 1 and spawn.procs[0].alive() is True
    assert supervisor._boot_commit[ORG] == "b" * 40
    assert {"code_files": True} in probes
    asked = len([a for a in probes if a == {"code_files": True}])
    supervisor.ensure(ORG)
    assert len([a for a in probes if a == {"code_files": True}]) == asked, \
        "verified at this commit: not re-checked every pass"


def test_watchdog_replaces_a_connector_when_code_it_loaded_changed(
        env, monkeypatch, tmp_path):
    disk = {"head": "a" * 40}
    sup, supervisor, spawn = _running_connector(env, monkeypatch, disk=disk)
    files = _fingerprinted(monkeypatch, tmp_path)
    monkeypatch.setattr(sup, "_probe_ctl_status", lambda ctl, *_a: {
        "ok": True, "serving": True, "active_streams": 0, "code_files": files})
    (tmp_path / "loaded.py").write_text("X = 2\n")
    disk["head"] = "b" * 40
    assert supervisor.ensure(ORG)["reason"] == "launched"
    assert len(spawn.calls) == 2 and spawn.procs[0].alive() is False


def test_a_streaming_connector_with_changed_code_still_drains(env, monkeypatch, tmp_path):
    disk = {"head": "a" * 40}
    sup, supervisor, spawn = _running_connector(env, monkeypatch, disk=disk)
    files = _fingerprinted(monkeypatch, tmp_path)
    probe = {"ok": True, "serving": True, "active_streams": 1,
             "stream_activity_age_s": 1.0, "code_files": files}
    monkeypatch.setattr(sup, "_probe_ctl_status", lambda ctl, *_a: dict(probe))
    (tmp_path / "loaded.py").write_text("X = 2\n")
    disk["head"] = "b" * 40
    assert supervisor.ensure(ORG)["reason"] == "lame-duck-draining"
    assert len(spawn.calls) == 1


def test_incumbent_on_an_older_commit_with_unchanged_code_is_adopted(env, monkeypatch, tmp_path):
    """A hot reload after a commit that touched nothing the connector loaded
    adopts it instead of replacing it (auto-j6ssc)."""
    from tools.dashboard import link_serving_supervisor as sup
    from tools.network import build_version

    _provision_serve_cert(env)
    state = sup.serve_cert_state(ORG)
    files = _fingerprinted(monkeypatch, tmp_path)
    monkeypatch.setattr(build_version, "disk_head", lambda: "b" * 40)
    supervisor = sup.ServingSupervisor(spawn=_refusing_spawn)
    monkeypatch.setattr(sup, "_adopt_connector_credential", lambda *args: True)
    monkeypatch.setattr(sup, "_probe_ctl_status", lambda ctl, *_a: {
        "ok": True, "serving": True, "boot_commit": "a" * 40, "code_files": files})
    monkeypatch.setattr(sup, "_iter_connector_pids", lambda org_uuid: iter([os.getpid() + 100000]))
    monkeypatch.setattr(supervisor, "_reap_strays", lambda org: None)
    assert supervisor._launch(ORG, state) == {"running": True, "reason": "adopted"}
    assert supervisor._boot_commit[ORG] == "b" * 40


def test_shutdown_hands_connectors_to_the_next_dashboard(env, monkeypatch):
    """auto-2am2l: the dashboard's shutdown leaves its connector running and
    releases ownership; the successor adopts it and spawns nothing. Stopping
    it here was the second restart of every landing (SJC-2, 2026-09-29)."""
    from tools.network import build_version

    _provision_serve_cert(env)
    _put_grant()
    first_spawn = FakeSpawn()
    first = sup.ServingSupervisor(spawn=first_spawn)
    assert first.ensure(ORG)["reason"] == "launched"
    connector = first_spawn.procs[0]

    first.detach_all()
    assert connector.alive() is True, "shutdown must not terminate the connector"
    assert first.ensure(ORG) == {
        "running": False, "reason": "handed-to-next-dashboard"}
    assert len(first_spawn.calls) == 1, "a detached dashboard spawns nothing"

    monkeypatch.setattr(sup, "_adopt_connector_credential", lambda *args: True)
    monkeypatch.setattr(
        sup, "_probe_ctl_status",
        lambda ctl, *_a: {"ok": True, "serving": True,
                          "boot_commit": build_version.disk_head()},
    )
    monkeypatch.setattr(
        sup, "_iter_connector_pids", lambda org_uuid: iter([os.getpid() + 100000]))
    second = sup.ServingSupervisor(spawn=_refusing_spawn)
    assert second._launch(ORG, sup.serve_cert_state(ORG)) == {
        "running": True, "reason": "adopted"}
    second.stop_all()


def test_detached_dashboard_does_not_retake_ownership(env):
    """A reconcile that runs after the hand-off (the watchdog tick that was
    already waiting on the lock) must not retake the lock: the successor
    would read the org as owned by another dashboard until this one exits."""
    _provision_serve_cert(env)
    _put_grant()
    first = sup.ServingSupervisor(spawn=FakeSpawn())
    assert first.ensure(ORG)["reason"] == "launched"
    first.detach_all()
    first.ensure(ORG)
    assert first._locks == {}
    second_spawn = FakeSpawn()
    second = sup.ServingSupervisor(spawn=second_spawn)
    assert second.ensure(ORG)["reason"] != "owned-by-other-dashboard"
    second.stop_all()


def test_the_connector_log_is_findable_in_the_dashboard_log_dir(tmp_path):
    """Its lines (fleet.session_control requests served) come from the
    connector process and never pass through the dashboard's channels; a
    search of the log dir found none of them."""
    net = tmp_path / "network"
    net.mkdir()
    old = net / "serve-org-old.log"
    new = net / "serve-org-new.log"
    old.write_text("old generation\n")
    new.write_text("session-control served op=tail\n")
    logs = tmp_path / "logs"
    sup._link_connector_log("personal", str(old), logs_dir=logs)
    sup._link_connector_log("personal", str(new), logs_dir=logs)   # relaunch
    link = logs / "connector-personal.log"
    assert link.is_symlink() and not os.path.isabs(os.readlink(link))
    assert link.read_text() == "session-control served op=tail\n"
    assert sorted(p.name for p in logs.iterdir()) == ["connector-personal.log"]


def test_a_log_dir_that_cannot_be_written_never_stops_a_launch(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("")
    sup._link_connector_log("personal", str(tmp_path / "x.log"), logs_dir=blocked / "logs")


# ── control(): the .ctl path is resolved once, not per call (auto-aoty7) ──


class _CtlListener:
    """A loopback control listener answering each line with {"ok": true}
    after *delay* seconds."""

    def __init__(self, delay: float = 0.0):
        import socket as _socket
        import threading

        self.sock = _socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.ops = []
        self.delay = delay
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        import json as _json

        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                if not data:
                    continue
                self.ops.append(_json.loads(data)["op"])
                time.sleep(self.delay)
                with contextlib.suppress(OSError):
                    conn.sendall(b'{"ok": true}\n')

    def close(self):
        import socket as _socket

        # close() alone does not stop a socket another thread is blocked in
        # accept() on: it keeps listening.
        with contextlib.suppress(OSError):
            self.sock.shutdown(_socket.SHUT_RDWR)
        self.sock.close()


def _ctl_scope(tmp_path, monkeypatch, name="w1"):
    import json as _json

    listener = _CtlListener()
    work_base = str(tmp_path / f"{name}.key")
    Path(sup._control_path_for(work_base)).write_text(
        _json.dumps({"port": listener.port, "auth": "a"}))
    resolved = []

    def state(org):
        resolved.append(org)
        return {"status": "ok", "work_base": work_base}

    monkeypatch.setattr(sup, "serve_cert_state", state)
    monkeypatch.setattr(sup, "_ctl_paths", {})
    return listener, work_base, resolved


def test_control_resolves_the_descriptor_path_once(tmp_path, monkeypatch):
    """serve_cert_state (SQLite + the Settings ledger) cost ~125 ms of CPU
    per control call on SJC-2, paid by every session-control poll and reply."""
    listener, _wb, resolved = _ctl_scope(tmp_path, monkeypatch)
    try:
        for _ in range(3):
            assert sup.control("personal", "connector-status", {}) == {"ok": True}
        assert resolved == ["personal"]
        assert listener.ops == ["connector-status"] * 3
    finally:
        listener.close()


def test_a_connector_that_moved_is_found_again_once(tmp_path, monkeypatch):
    import json as _json

    old, _wb, resolved = _ctl_scope(tmp_path, monkeypatch, "old")
    sup.control("personal", "connector-status", {})
    old.close()
    # A new serving key: a new working directory, the old descriptor gone.
    Path(sup._control_path_for(str(tmp_path / "old.key"))).unlink()
    new = _CtlListener()
    new_base = str(tmp_path / "new.key")
    Path(sup._control_path_for(new_base)).write_text(
        _json.dumps({"port": new.port, "auth": "a"}))
    monkeypatch.setattr(sup, "serve_cert_state",
                        lambda org: resolved.append(org) or {"work_base": new_base})
    try:
        assert sup.control("personal", "connector-status", {}) == {"ok": True}
        assert resolved == ["personal", "personal"]
        assert new.ops == ["connector-status"]
    finally:
        new.close()


def test_a_refused_connection_on_the_cached_path_is_resolved_again(tmp_path, monkeypatch):
    import json as _json

    listener, work_base, resolved = _ctl_scope(tmp_path, monkeypatch)
    sup.control("personal", "connector-status", {})
    listener.close()     # the descriptor still names a port nothing listens on
    replacement = _CtlListener()
    moved = []

    def state(org):
        moved.append(org)
        Path(sup._control_path_for(work_base)).write_text(
            _json.dumps({"port": replacement.port, "auth": "a"}))
        return {"work_base": work_base}

    monkeypatch.setattr(sup, "serve_cert_state", state)
    try:
        assert sup.control("personal", "connector-status", {}) == {"ok": True}
        assert moved == ["personal"]
    finally:
        replacement.close()


def test_an_op_that_was_sent_is_never_sent_twice(tmp_path, monkeypatch):
    """A timeout after sending may mean the op ran: no re-resolve, no retry."""
    listener, _wb, resolved = _ctl_scope(tmp_path, monkeypatch)
    sup.control("personal", "connector-status", {})
    listener.delay = 1.0
    try:
        with pytest.raises(sup.TunnelUnavailable) as err:
            sup.control("personal", "session-control-publish", {}, timeout=0.2)
        assert err.value.kind == "unreachable"
        time.sleep(1.2)
        assert listener.ops.count("session-control-publish") == 1
        assert resolved == ["personal"]
    finally:
        listener.close()


def test_a_scope_with_no_delegate_still_says_so(monkeypatch):
    monkeypatch.setattr(sup, "_ctl_paths", {})
    monkeypatch.setattr(sup, "serve_cert_state", lambda org: {"status": "missing"})
    with pytest.raises(sup.TunnelUnavailable) as err:
        sup.control("personal", "connector-status", {})
    assert err.value.kind == "no-delegate"


def test_a_reconcile_failure_is_logged_once_and_its_recovery_once(caplog):
    """bootstrap() and the watchdog swallowed every reconcile exception, so
    Home's connectors stopped being reconciled with nothing in the log
    (2026-10-03). A failure is now logged once per distinct error."""
    import logging
    from tools.dashboard import link_serving_supervisor as lss

    sup = lss.ServingSupervisor.__new__(lss.ServingSupervisor)
    caplog.set_level(logging.WARNING, logger=lss.__name__)
    boom = RuntimeError("boom")
    sup._report_failure("personal", boom)
    sup._report_failure("personal", RuntimeError("boom"))
    sup._report_failure("personal", None)
    sup._report_failure("personal", None)
    messages = [r.getMessage() for r in caplog.records]
    assert messages == ["serving supervisor: reconcile failed for personal",
                        "serving supervisor: personal reconciles again"]
