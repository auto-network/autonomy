"""Audited vault values released to host files: autonomy.host.release rows
(tools/dashboard/host_release.py)."""
import asyncio
import json
import stat

import pytest
from starlette.requests import Request

from tools.dashboard import host_release
from tools.graph import settings_ops
from tools.graph.schemas.host_release import HOST_RELEASE_SET_ID, parse_key
from tools.graph.schemas.registry import SchemaValidationError


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A real personal store for the rows, a stand-in vault, and a keycache."""
    from tools.graph.db import GraphDB

    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("autonomy").close()
    cache = tmp_path / "keycache"
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(cache))
    monkeypatch.setattr("tools.network.storagekit.memory_cache.assert_memory_backed",
                        lambda p: None)
    monkeypatch.setattr(host_release, "_LAST", {})

    class Host:
        keycache = cache
        warm = True
        vault = {"cf.analytics": "cf-read\n", "relay.token": "svc", "relay.key": "sk-x"}

        @staticmethod
        def declare(key, vault_key):
            settings_ops.write_by_key(HOST_RELEASE_SET_ID, 1, key,
                                      {"vault_key": vault_key, "purpose": "test"},
                                      org="personal")

        @staticmethod
        def status():
            return {f"{r['subdir']}:{r['file']}": r for r in host_release.release_status()}

    h = Host()
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: h.warm)
    monkeypatch.setattr(
        settings_ops, "read_set_key",
        lambda set_id, key, *, org, peers=None:
            {"payload": {"value": h.vault[key]}} if key in h.vault else None)
    yield h
    GraphDB.close_all_pooled()


def test_every_row_is_released_0600_in_a_0700_directory(host):
    host.declare("site-analytics:cloudflare-analytics-token", "cf.analytics")
    host.declare("mcp-relay:service-token", "relay.token")
    host.declare("mcp-relay:control-plane-api-key", "relay.key")
    host_release.release_all()
    token = host.keycache / "site-analytics" / "cloudflare-analytics-token"
    assert token.read_text() == "cf-read"
    relay = host.keycache / "mcp-relay"
    assert {f.name: f.read_text() for f in relay.iterdir()} == {
        "service-token": "svc", "control-plane-api-key": "sk-x"}
    for f in (token, *relay.iterdir()):
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
        assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700
    assert {r["status"] for r in host.status().values()} == {"ok"}


def test_a_new_row_needs_only_the_next_unlock(host, monkeypatch):
    """The unlock hook itself releases whatever is declared."""
    from tools.dashboard import unlock_routes
    from tools.dashboard.plugins.backup import credentials

    monkeypatch.setattr(credentials, "release_offsite", lambda: "unconfigured")
    host.vault["fourth"] = "v4"
    host.declare("new-job:token", "fourth")
    assert host.status()["new-job:token"]["status"] == "not-released"
    unlock_routes._release_to_host()
    assert (host.keycache / "new-job" / "token").read_text() == "v4"


def test_one_value_may_be_released_to_two_files(host):
    host.declare("job:a", "relay.token")
    host.declare("job:b", "relay.token")
    host_release.release_all()
    assert (host.keycache / "job" / "a").read_text() == "svc"
    assert (host.keycache / "job" / "b").read_text() == "svc"


def test_a_cold_vault_releases_nothing_and_keeps_what_was_released(host):
    host.declare("mcp-relay:service-token", "relay.token")
    host.warm = False
    host_release.release_all()
    assert not (host.keycache / "mcp-relay").exists()
    row = host.status()["mcp-relay:service-token"]
    assert (row["status"], row["present"]) == ("vault-cold", False)
    host.warm = True
    host_release.release_all()
    host.warm = False
    host_release.release_all()
    row = host.status()["mcp-relay:service-token"]
    assert (row["status"], row["present"]) == ("vault-cold", True)


def test_one_unsealed_value_clears_its_subdirectory_only(host):
    host.declare("mcp-relay:service-token", "relay.token")
    host.declare("mcp-relay:control-plane-api-key", "relay.key")
    host.declare("site-analytics:token", "cf.analytics")
    host_release.release_all()
    del host.vault["relay.key"]
    host_release.release_all()
    assert list((host.keycache / "mcp-relay").iterdir()) == []
    assert (host.keycache / "site-analytics" / "token").exists()
    status = host.status()
    assert status["mcp-relay:service-token"]["status"] == "unsealed"
    assert "relay.key" in status["mcp-relay:service-token"]["detail"]
    assert status["site-analytics:token"]["status"] == "ok"


def test_a_directory_that_is_not_ramfs_gets_nothing(host, monkeypatch):
    def not_ramfs(directory):
        raise RuntimeError("tmpfs swaps to disk")

    monkeypatch.setattr("tools.network.storagekit.memory_cache.assert_memory_backed", not_ramfs)
    host.declare("job:a", "relay.token")
    host_release.release_all()
    assert host.status()["job:a"]["status"] == "release-failed"
    assert not (host.keycache / "job" / "a").exists()


def test_releases_run_one_at_a_time(host, monkeypatch):
    import threading
    import time

    host.declare("job:a", "relay.token")
    inside, overlap = [], []

    def slow(directory, files, *, memory_check=None):
        if inside:
            overlap.append(True)
        inside.append(True)
        time.sleep(0.03)
        inside.pop()

    monkeypatch.setattr(host_release, "write_files", slow)
    threads = [threading.Thread(target=host_release.release_all) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert overlap == [] and host.status()["job:a"]["status"] == "ok"


@pytest.mark.parametrize("key", ["../etc:x", "a:../x", "a:.x", "a/b:c", "a", "a:b:c", ":x", "a:", "a:x\n"])
def test_a_key_that_is_not_two_plain_names_is_refused(host, key):
    with pytest.raises(SchemaValidationError):
        parse_key(key)
    with pytest.raises(SchemaValidationError):
        host.declare(key, "relay.token")


def _request(principal, org, body=None, *, path="/api/graph/setting", params=None):
    payload = json.dumps(body or {}).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request({"type": "http", "method": "POST", "path": path, "headers": [],
                    "query_string": b"", "path_params": params or {},
                    "state": {"api_principal": principal, "api_organization": org}},
                   receive=receive)


def _org_session():
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind

    return ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="auto-x", org="autonomy")


def _operator():
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind

    return ApiPrincipal(ApiPrincipalKind.OPERATOR_COOKIE)


ROW = {"set_id": HOST_RELEASE_SET_ID, "schema_revision": 1, "key": "job:a",
       "payload": {"vault_key": "github.token", "purpose": "x"}}


def test_an_organization_session_cannot_write_a_row(host):
    from tools.dashboard import server

    response = asyncio.run(server.api_graph_setting_create(
        _request(_org_session(), "autonomy", ROW)))
    assert response.status_code == 400, response.body
    assert b"operator's own database" in response.body
    assert host_release.release_rows() == []


@pytest.mark.parametrize("route, body", [
    ("api_graph_setting_override", {"payload": {"vault_key": "github.token"}}),
    ("api_graph_setting_exclude", {}),
    ("api_graph_setting_promote", {"to_state": "curated"}),
    ("api_graph_setting_deprecate", {}),
    ("api_graph_setting_delete", {}),
])
def test_an_organization_session_cannot_change_a_row(host, route, body):
    from tools.dashboard import server

    host.declare("job:a", "relay.token")
    member, = settings_ops.read_owned_set(HOST_RELEASE_SET_ID, org="personal").members
    response = asyncio.run(getattr(server, route)(_request(
        _org_session(), "autonomy", body, params={"id": member.id})))
    assert response.status_code in (400, 403, 404, 409), (route, response.body)
    assert [r["vault_key"] for r in host_release.release_rows()] == ["relay.token"]


def test_the_operator_writes_a_row_from_an_organization_s_page(host):
    from tools.dashboard import server

    response = asyncio.run(server.api_graph_setting_create(
        _request(_operator(), "autonomy", ROW)))
    assert response.status_code == 201, response.body
    assert [r["vault_key"] for r in host_release.release_rows()] == ["github.token"]


def test_the_status_route_needs_operator_authority_and_carries_no_value(host):
    host.declare("mcp-relay:service-token", "relay.token")
    host.vault["relay.token"] = "THE-VALUE"
    host_release.release_all()
    refused = asyncio.run(host_release.get_host_releases(_request(_org_session(), "autonomy")))
    assert refused.status_code == 403
    answer = asyncio.run(host_release.get_host_releases(_request(_operator(), None)))
    assert b"THE-VALUE" not in answer.body
    row, = json.loads(answer.body)["releases"]
    assert row["status"] == "ok" and row["present"] is True
