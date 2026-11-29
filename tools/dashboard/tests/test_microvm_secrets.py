"""Sign-ins and vault releases reach a microvm session sealed to its guest's
boot key, through its host's POST /api/session/{s}/secrets
(graph://11b8d0f1-4b0 §2 rows 11-12, §10.1 v9, §11 P4; auto-81ddf, D4).

The host is a fake that answers GET /api/session/{s}/vm with a guest key and
records what is posted to /secrets; the test holds the guest's private key,
so it can prove that each record opens to the right bytes there, and only
there, and that no plaintext crossed.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading

import pytest

from tools.dashboard import microvm_lifecycle, microvm_secrets, remote_api
from tools.dashboard import session_presence, tmux_route, tmux_send
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY
from tools.network.idkit import sealing

HOME_PUB = "a0" * 32
HOST = "f3" * 32


#: The session's host as its organization's fold lists it (auto-yhsbs.7):
#: every call to it is in the organization's scope, never the fleet.
ORG_HOST = {"org": "autonomy", "persona_pub": "d3" * 32, "machine_pub": HOST}


@pytest.fixture(autouse=True)
def _org_host(monkeypatch):
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(fleet_machines, "org_hosts",
                        lambda orgs=None: [{**ORG_HOST, "machine_id": "e3" * 32}])
VM = "auto-vm"


def _guest_key() -> tuple[str, str]:
    return sealing.derive_encapsulation_keypair(os.urandom(32), microvm_secrets.PURPOSE)


class Host:
    """GET /vm and POST /secrets of the host service running VM."""

    def __init__(self, monkeypatch):
        self.priv, self.pub = _guest_key()
        self.posts: list[dict] = []
        self.refuse_next: str | None = None
        self.rotate_on_refusal = False
        monkeypatch.setattr(remote_api, "call_json", self._call)

    async def _call(self, target, method, path, body=None, **kw):
        assert target == (remote_api.ORG, ORG_HOST)
        if (method, path) == ("GET", f"/api/session/{VM}/vm"):
            return 200, {"vm_state": "GUEST_READY", "reason": None, "boot_id": "b1",
                         "guest_pub": self.pub, "setup": {}}, {}
        assert (method, path) == ("POST", f"/api/session/{VM}/secrets"), (method, path)
        self.posts.append(body)
        if self.refuse_next:
            refusal, self.refuse_next = self.refuse_next, None
            if self.rotate_on_refusal:
                self.priv, self.pub = _guest_key()      # the VM rebooted
            return 409, {"error": refusal, "refusal": refusal}, {}
        return 200, {"written": [r["name"] for r in body["records"]]}, {}

    def opened(self, post: dict | None = None) -> dict:
        post = post or self.posts[-1]
        out = {}
        for r in post["records"]:
            out[r["name"]] = sealing.open(base64.b64decode(r["sealed_b64"]), self.priv,
                                          microvm_secrets.PURPOSE)
        return out


@pytest.fixture
def db(tmp_path, monkeypatch):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    monkeypatch.setattr(STATE_AUTHORITY, "_on_transition", None)
    dashboard_db.insert_session(tmux_name=VM, session_type="container", project="autonomy-dev",
                                harness="claude", state="LAUNCHING")
    STATE_AUTHORITY.transition(VM, "LAUNCHING", phase="launching_container", cause="t")
    dashboard_db.set_session_placement(VM, backend="microvm", host="SJC-3",
                                       host_machine_pub=HOST, grant_id="g-1",
        host_persona_pub=ORG_HOST["persona_pub"])
    dashboard_db.set_account_selection(VM, {"harness": "claude", "account_id": "acct-1",
                                            "credential_env": ["OPENROUTER_API_KEY"]})
    yield
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


@pytest.fixture
def dashboard_loop(monkeypatch):
    """The dashboard's own loop, running in its thread, as at startup."""
    loop = asyncio.new_event_loop()
    worker = threading.Thread(target=loop.run_forever, daemon=True)
    worker.start()
    monkeypatch.setattr(tmux_send, "_loop", loop)
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    worker.join(5)
    loop.close()


# ── sealing and delivery ───────────────────────────────────────────────────


def test_records_open_only_with_the_guests_key_and_carry_no_plaintext(db, monkeypatch):
    host = Host(monkeypatch)
    secret = b"sk-ant-oat01-very-secret"
    names = asyncio.run(microvm_secrets.deliver(VM, {"env.CLAUDE_CODE_OAUTH_TOKEN": secret}))
    assert names == ["env.CLAUDE_CODE_OAUTH_TOKEN"]
    [post] = host.posts
    [record] = post["records"]
    from agents.secret_ramfs import SESSION_SECRET_UID
    assert (record["uid"], record["mode"]) == (SESSION_SECRET_UID, 0o600)
    assert secret not in json.dumps(post).encode()
    assert host.opened() == {"env.CLAUDE_CODE_OAUTH_TOKEN": secret}
    other_priv, _ = _guest_key()
    with pytest.raises(sealing.SealingError):
        sealing.open(base64.b64decode(record["sealed_b64"]), other_priv, microvm_secrets.PURPOSE)
    with pytest.raises(sealing.SealingError):
        sealing.open(base64.b64decode(record["sealed_b64"]), host.priv, "another.purpose")


def test_a_changed_guest_key_is_read_again_and_resealed_once(db, monkeypatch):
    host = Host(monkeypatch)
    host.refuse_next, host.rotate_on_refusal = microvm_secrets.GUEST_KEY_CHANGED, True
    asyncio.run(microvm_secrets.deliver(VM, {"a": b"1"}))
    assert len(host.posts) == 2
    assert host.opened(host.posts[1]) == {"a": b"1"}      # under the new key


def test_any_other_refusal_is_an_error(db, monkeypatch):
    host = Host(monkeypatch)
    host.refuse_next = "path-refused"
    with pytest.raises(microvm_secrets.SecretDeliveryError) as err:
        asyncio.run(microvm_secrets.deliver(VM, {"a": b"1"}))
    assert err.value.refusal == "path-refused" and len(host.posts) == 1


def test_a_container_session_is_never_sealed_to(db, monkeypatch):
    Host(monkeypatch)
    dashboard_db.set_session_placement(VM, backend="container")
    with pytest.raises(microvm_secrets.SecretDeliveryError):
        asyncio.run(microvm_secrets.deliver(VM, {"a": b"1"}))


# ── at launch ──────────────────────────────────────────────────────────────


@pytest.fixture
def launch(monkeypatch):
    """Lane 2's launch preparation, as far as D4 sees it: what it opened
    before the create, held for one taker; nothing may be opened here."""
    import sys
    import types

    from agents import session_launcher

    held = {VM: {"env.CLAUDE_CODE_OAUTH_TOKEN": b"oat-token",
                 "env.OPENROUTER_API_KEY": b"or-key"}}
    module = types.ModuleType("tools.dashboard.microvm_launch")
    module.held_launch_secrets = lambda name: dict(held[name]) if name in held else None
    module.discard_launch_secrets = lambda name: held.pop(name, None)
    monkeypatch.setitem(sys.modules, "tools.dashboard.microvm_launch", module)
    import tools.dashboard as pkg
    monkeypatch.setattr(pkg, "microvm_launch", module, raising=False)
    monkeypatch.setattr(session_launcher, "open_launch_signins",
                        lambda *a: pytest.fail("a sign-in was opened at delivery"))
    monkeypatch.setattr(session_launcher, "_resolve_credential",
                        lambda *a, **k: pytest.fail("a credential was resolved at delivery"))
    return held


def test_launch_secrets_are_exactly_what_the_launch_opened_held_until_delivered(
        db, launch, monkeypatch):
    opened = {"env.CLAUDE_CODE_OAUTH_TOKEN": b"oat-token", "env.OPENROUTER_API_KEY": b"or-key"}
    assert microvm_secrets.launch_secrets(VM) == opened
    assert microvm_secrets.launch_secrets(VM) == opened     # still held
    host = Host(monkeypatch)
    asyncio.run(microvm_secrets.deliver_launch_secrets(VM))
    assert host.opened() == opened and launch == {}         # dropped once delivered
    assert microvm_secrets.launch_secrets(VM) == {}


@pytest.mark.asyncio
async def test_guest_ready_delivers_the_launch_secrets_sealed(db, launch, monkeypatch):
    host = Host(monkeypatch)
    await microvm_lifecycle.on_event(HOST, "guest.ready",
                                     {"s": VM, "boot_id": "b1", "guest_pub": host.pub})
    for _ in range(200):
        if host.posts:
            break
        await asyncio.sleep(0.01)
    assert dashboard_db.get_session(VM)["startup_state"] == "setup_running"
    assert host.opened() == {"env.CLAUDE_CODE_OAUTH_TOKEN": b"oat-token",
                             "env.OPENROUTER_API_KEY": b"or-key"}


@pytest.mark.asyncio
async def test_guest_ready_of_a_running_session_delivers_nothing(db, launch, monkeypatch):
    host = Host(monkeypatch)
    STATE_AUTHORITY.set_state(VM, "running")
    await microvm_lifecycle.on_event(HOST, "guest.ready", {"s": VM, "guest_pub": host.pub})
    await asyncio.sleep(0.05)
    assert host.posts == []


async def _until(pred, n=300):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.01)
    return pred()


@pytest.mark.asyncio
async def test_a_missed_guest_ready_is_made_up_by_the_reconcile(db, launch, monkeypatch):
    """I14 (§10.1): the stream was down when the guest said hello; the
    reconcile on reconnect finds it GUEST_READY and delivers what Home
    still holds."""
    host = Host(monkeypatch)
    await microvm_lifecycle.reconcile(VM)
    assert await _until(lambda: host.posts)
    assert host.opened() == {"env.CLAUDE_CODE_OAUTH_TOKEN": b"oat-token",
                             "env.OPENROUTER_API_KEY": b"or-key"}
    assert await _until(lambda: VM not in launch)


@pytest.mark.asyncio
async def test_a_failed_delivery_stays_held_and_the_next_reconcile_delivers(
        db, launch, monkeypatch):
    host = Host(monkeypatch)
    host.refuse_next = "guest-unreachable"
    await microvm_lifecycle.on_event(HOST, "guest.ready", {"s": VM, "guest_pub": host.pub})
    assert await _until(lambda: host.posts and not microvm_lifecycle._delivering)
    assert VM in launch                                    # kept for another try
    await microvm_lifecycle.reconcile(VM)
    assert await _until(lambda: len(host.posts) == 2 and VM not in launch)
    assert host.opened(host.posts[-1])["env.OPENROUTER_API_KEY"] == b"or-key"


@pytest.mark.asyncio
async def test_held_secrets_are_dropped_once_the_row_leaves_launching(db, launch, monkeypatch):
    host = Host(monkeypatch)
    STATE_AUTHORITY.set_state(VM, "running")
    await microvm_lifecycle.on_event(HOST, "guest.ready", {"s": VM, "guest_pub": host.pub})
    await asyncio.sleep(0.05)
    assert host.posts == [] and VM not in launch


# ── mid-session vault releases ─────────────────────────────────────────────


def test_a_vault_release_is_sealed_into_the_vm(db, monkeypatch, dashboard_loop):
    from tools.dashboard import vault_release_delivery
    from tools.dashboard.dao import vault_audit

    host = Host(monkeypatch)
    recorded, shredded = [], []
    monkeypatch.setattr(vault_audit, "record_release", lambda **kw: recorded.append(kw))
    monkeypatch.setattr(vault_audit, "mark_shredded", lambda *a, **k: shredded.append(a))
    monkeypatch.setattr(vault_release_delivery, "deliver_secret_file",
                        lambda *a, **k: pytest.fail("a local nsenter delivery ran"))
    receipt = vault_release_delivery.deliver_payload(
        {"id": "rel-1", "session": VM,
         "request": {"setting": {"set_id": "autonomy.vault.audited", "key": "sjc.ssh"},
                     "ttl_seconds": 0}},
        {"value": "-----BEGIN KEY-----"})
    assert receipt["path"] == "/run/secrets/sjc.ssh"
    assert host.opened() == {"sjc.ssh": b"-----BEGIN KEY-----"}
    assert recorded and not shredded


def test_a_refused_release_is_recorded_as_failed(db, monkeypatch, dashboard_loop):
    from tools.dashboard import vault_release_delivery
    from tools.dashboard.dao import vault_audit

    host = Host(monkeypatch)
    host.refuse_next = "guest-unreachable"
    shredded = []
    monkeypatch.setattr(vault_audit, "record_release", lambda **kw: None)
    monkeypatch.setattr(vault_audit, "mark_shredded",
                        lambda rid, reason, now: shredded.append(reason))
    with pytest.raises(vault_release_delivery.VaultDeliveryError):
        vault_release_delivery.deliver_payload(
            {"id": "rel-2", "session": VM,
             "request": {"setting": {"set_id": "autonomy.vault.audited", "key": "k"}}},
            {"value": "v"})
    assert shredded == ["delivery_failed"]


def test_an_expired_release_is_destroyed_in_the_vm(db, monkeypatch, dashboard_loop):
    from tools.dashboard import vault_release_sweeper

    host = Host(monkeypatch)
    vault_release_sweeper._destroy_delivered(
        {"id": "rel-1", "session": VM, "host_path": f"container-ns:{VM}:/run/secrets/sjc.ssh",
         "container_path": "/run/secrets/sjc.ssh"})
    assert host.posts == [{"records": [{"name": "sjc.ssh", "destroy": True}]}]


def test_a_live_microvm_session_counts_as_live_for_the_sweeper(db, monkeypatch):
    import subprocess

    from tools.dashboard import server

    class Ok:
        returncode, stdout, stderr = 0, "auto-local\n", ""

    monkeypatch.setattr(tmux_route, "list_sessions_result", lambda **kw: Ok())
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: Ok())
    assert VM in server._live_session_names_or_none()
    STATE_AUTHORITY.transition(VM, "FAILED", cause="t", reason="x")
    assert VM not in server._live_session_names_or_none()
    assert subprocess is not None
