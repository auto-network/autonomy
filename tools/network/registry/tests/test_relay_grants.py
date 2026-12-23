"""Relay grants: the table, its cache, and the administrator CLI."""

from __future__ import annotations

import json

import pytest

from tools.network.registry import admin
from tools.network.registry.grants import DEFAULT_GRANT, Grant, RelayGrants, check_grant, slots_for
from tools.network.registry.store import RegistryStore
from tools.network.relaykit.fleet_stream_wire import (
    FLEET_STREAM_MAX_WINDOW_BYTES,
    build_fleet_open_ok,
    parse_fleet_ctrl,
)
from tools.network.relaykit.stream_wire import StreamProtocolError

MIB = 1024 * 1024
ORG = "11111111-1111-4111-8111-111111111111"


class _Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_the_cache_rereads_after_refresh_and_keeps_the_table_on_failure():
    table = {"rows": [{"org_uuid": ORG, "window_bytes": 8 * MIB, "window_slots": 512,
                       "shaping_exempt": True}]}
    clock = _Clock()

    def load():
        if table["rows"] is None:
            raise OSError("db gone")
        return list(table["rows"])

    grants = RelayGrants(load, clock=clock, refresh_s=10)
    assert grants.for_org(ORG) == Grant(8 * MIB, 512, True)
    assert grants.shaping_exempt(ORG) and grants.for_org(ORG).priority
    assert grants.for_org("other") == DEFAULT_GRANT and not DEFAULT_GRANT.priority
    table["rows"] = []
    clock.now = 5
    assert grants.for_org(ORG).window_bytes == 8 * MIB      # cached
    clock.now = 11
    assert grants.for_org(ORG) == DEFAULT_GRANT              # re-read: revoked
    table["rows"] = [{"org_uuid": ORG, "window_bytes": 4 * MIB, "window_slots": 256,
                      "shaping_exempt": False}]
    clock.now = 22
    assert grants.for_org(ORG) == Grant(4 * MIB, 256)
    table["rows"] = None
    clock.now = 33
    assert grants.for_org(ORG) == Grant(4 * MIB, 256)        # failed read keeps it


def test_slots_scale_with_the_grant_within_the_protocol():
    assert slots_for(MIB) == 256
    assert slots_for(8 * MIB) == 512
    assert slots_for(16 * MIB) == 1024
    with pytest.raises(ValueError):
        check_grant(FLEET_STREAM_MAX_WINDOW_BYTES + 1)


def test_the_wire_admits_offers_up_to_the_protocol_ceiling():
    nonce = "ab" * 16
    ok = parse_fleet_ctrl(build_fleet_open_ok(nonce=nonce, bytes_=16 * MIB, slots=1024))
    assert ok["window"] == {"bytes": 16 * MIB, "slots": 1024}
    with pytest.raises(StreamProtocolError):
        parse_fleet_ctrl(build_fleet_open_ok(nonce=nonce, bytes_=16 * MIB + 1, slots=1024))


def test_admin_sets_lists_and_removes_a_grant(tmp_path, monkeypatch, capsys):
    path = tmp_path / "registry.db"
    RegistryStore(str(path)).close()
    monkeypatch.setattr(admin.os, "geteuid", lambda: path.stat().st_uid)
    db = ["--db", str(path)]
    assert admin.main(db + ["grant", "set", ORG, "--window-mib", "16",
                            "--shaping-exempt", "--note", "own fleet",
                            "--rate-mib", "128"]) == 0
    (row,) = json.loads(capsys.readouterr().out)["grants"]
    assert row["org_uuid"] == ORG and row["window_bytes"] == 16 * MIB
    assert row["window_slots"] == 1024 and row["shaping_exempt"] is True
    assert row["rate_bytes"] == 128 * MIB
    assert admin.main(db + ["grant", "set", ORG, "--window-mib", "64"]) == 2
    assert admin.main(db + ["grant", "set", ORG, "--window-mib", "8", "--rate-mib", "0"]) == 2
    # Changing the window alone leaves the rate somebody was given.
    assert admin.main(db + ["grant", "set", ORG, "--window-mib", "8"]) == 0
    (row,) = json.loads(capsys.readouterr().out)["grants"]
    assert (row["window_bytes"], row["rate_bytes"]) == (8 * MIB, 128 * MIB)
    assert admin.main(db + ["grant", "list"]) == 0
    assert len(json.loads(capsys.readouterr().out)["grants"]) == 1
    assert admin.main(db + ["grant", "remove", ORG]) == 0
    assert json.loads(capsys.readouterr().out)["grants"] == []
    assert admin.main(db + ["grant", "remove", ORG]) == 2


def test_admin_forwards_a_grant_to_the_registry_host(monkeypatch):
    calls = []
    monkeypatch.setattr(admin.subprocess, "run", lambda cmd, **kw:
                        calls.append(cmd) or type("R", (), {"returncode": 0})())
    assert admin.main(["--target", "root@registry.auto.network", "grant", "set", ORG,
                       "--window-mib", "16"]) == 0
    command = calls[0][-1]
    assert f"grant set {ORG} --window-mib 16" in command
    assert "--target" not in command


def test_a_grant_from_before_rates_gets_the_default_rate(tmp_path):
    import sqlite3

    path = tmp_path / "registry.db"
    RegistryStore(str(path)).close()
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE relay_grants DROP COLUMN rate_bytes")
        conn.execute("INSERT INTO relay_grants VALUES (?, ?, 1024, 1, 'old', 1)", (ORG, 16 * MIB))
    grants = RelayGrants(RegistryStore(str(path)).relay_grants)
    assert grants.for_org(ORG) == Grant(16 * MIB, 1024, True, rate_bytes=64 * MIB)
    assert grants.for_org(ORG).priority
