"""Blocking an organization: at once, for everything it does here, with a plain
word, and completely undone by taking it back."""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from tools.network.idkit import KeyPair
from tools.network.registry import admin
from tools.network.registry.blocks import BLOCKED_WORD, close_blocked
from tools.network.registry.store import RegistryStore
from tools.network.registry.tests.conftest import (
    NOW, ORG, ORG_NONE, mint_link, open_tunnel, register, signed,
)
from tools.network.relaykit.close_codes import CLOSE_ORG_BLOCKED, MEANINGS


def _block(app, blocked=True, org=ORG):
    return app.state.store.set_org_block(
        org, blocked, by_whom="the operator", reason="a test", now=NOW)


def _hello_reply(client, clock, root):
    try:
        with open_tunnel(client, clock, root):
            return "connected"
    except AssertionError as exc:
        return str(exc)


def test_a_blocked_organization_is_refused_everywhere_with_the_plain_word(
        client, app, clock, root):
    register(client, clock, root)
    token = mint_link(client, clock, root)["token"]
    assert client.get(f"/v1/links/{token}/envelope").status_code == 200
    assert _block(app)

    renew = signed(client, "POST", f"/v1/orgs/{ORG}/renew", root, {}, clock)
    assert renew.status_code == 403 and renew.json()["detail"] == BLOCKED_WORD
    assert client.get(f"/v1/links/{token}/envelope").status_code == 404
    assert client.get(f"/l/{token}").status_code == 404
    with client.websocket_connect(f"/v1/links/{token}/channel") as viewer:
        with pytest.raises(WebSocketDisconnect) as closed:
            viewer.receive_bytes()
    assert closed.value.code == CLOSE_ORG_BLOCKED and closed.value.reason == BLOCKED_WORD
    assert BLOCKED_WORD in _hello_reply(client, clock, root)

    # Taken back: everything is as it was, the same link included.
    assert _block(app, False)
    assert client.get(f"/v1/links/{token}/envelope").status_code == 200
    assert signed(client, "POST", f"/v1/orgs/{ORG}/renew", root, {}, clock).status_code == 200
    assert _hello_reply(client, clock, root) == "connected"


def test_the_same_root_key_cannot_register_beside_the_block(client, app, clock, root):
    register(client, clock, root)
    _block(app)
    payload = {"root_pub": root.public_hex, "recovery_policy": "none"}
    for org in (ORG, ORG_NONE):
        reply = signed(client, "POST", "/v1/orgs", root, {"org_uuid": org, **payload}, clock)
        assert reply.status_code == 403 and reply.json()["detail"] == BLOCKED_WORD
    other = KeyPair.generate()
    register(client, clock, other, org_uuid=ORG_NONE)


class _Tunnel:
    def __init__(self, org):
        self.org, self.ws, self.closed, self.viewers = org, self, None, None

    async def close(self, code, reason=""):
        self.closed = (code, reason)

    async def close_all_viewers(self, code, reason=""):
        self.viewers = code


class _Hub:
    def __init__(self, *tunnels):
        self.live = list(tunnels)

    def tunnels_for(self, org):
        return [t for t in self.live if t.org == org]

    def unregister(self, tunnel):
        self.live.remove(tunnel)


def test_open_connections_end_and_only_the_blocked_ones(app, client, clock, root):
    register(client, clock, root)
    _block(app)
    mine, second, other = _Tunnel(ORG), _Tunnel(ORG), _Tunnel(ORG_NONE)
    hub = _Hub(mine, second, other)
    assert asyncio.run(close_blocked(hub, app.state.store)) == 2
    assert mine.closed == second.closed == (CLOSE_ORG_BLOCKED, BLOCKED_WORD)
    assert mine.viewers == CLOSE_ORG_BLOCKED
    assert hub.live == [other] and other.closed is None
    assert asyncio.run(close_blocked(hub, app.state.store)) == 0


def test_the_word_has_a_meaning_for_whoever_reads_the_code():
    assert "blocked" in MEANINGS[CLOSE_ORG_BLOCKED].name
    # A close frame carries at most 123 bytes of reason.
    assert len(BLOCKED_WORD.encode()) <= 123


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "registry.db"
    store = RegistryStore(str(path))
    store.claim_org(ORG, "ab" * 32, "none", None, now=NOW, expires_at=NOW + 1000)
    store.close()
    monkeypatch.setattr(admin.os, "geteuid", lambda: path.stat().st_uid)
    monkeypatch.delenv("AUTONOMY_SESSION", raising=False)
    return path


def _admin(path, *args):
    return admin.main(["--db", str(path), "block", *args])


WHO = ("--by", "the operator", "--why", "sent spam")


def test_the_command_records_who_and_why_and_a_restart_keeps_it(database, capsys):
    assert _admin(database, "set", ORG, *WHO) == 0
    assert _admin(database, "set", ORG, *WHO) == 2               # already so
    assert RegistryStore(str(database)).org_is_blocked(ORG)      # another process
    assert _admin(database, "remove", ORG, "--by", "the operator", "--why", "settled") == 0
    assert not RegistryStore(str(database)).org_is_blocked(ORG)
    capsys.readouterr()
    assert _admin(database, "log") == 0
    log = json.loads(capsys.readouterr().out)["log"]
    assert [(e["action"], e["by_whom"], e["reason"]) for e in log] == [
        ("block", "the operator", "sent spam"), ("unblock", "the operator", "settled")]


def test_the_command_refuses_without_a_reason_an_unknown_one_and_a_session(
        database, monkeypatch, capsys):
    assert _admin(database, "set", ORG, "--by", "the operator", "--why", " ") == 2
    assert _admin(database, "set", ORG_NONE, *WHO) == 2
    monkeypatch.setenv("AUTONOMY_SESSION", "auto-1")
    assert _admin(database, "set", ORG, *WHO) == 2
    assert "operator's own act" in capsys.readouterr().err
    assert _admin(database, "list") == 0
    assert not RegistryStore(str(database)).org_is_blocked(ORG)


def test_a_restored_backup_keeps_the_block(database, tmp_path):
    from tools.network.registry.deploy.registry_snapshot import snapshot

    assert _admin(database, "set", ORG, *WHO) == 0
    copy = tmp_path / "copy.db"
    snapshot(database, copy, tmp_path / "manifest.json")
    assert RegistryStore(str(copy)).org_is_blocked(ORG)
