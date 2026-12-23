"""An organization that comes from another computer isn't complete at once; its workspaces come last. The two lists of them say so
(org_first_copy)."""
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from tools.dashboard import api_auth, org_first_copy, server, session_presence
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (the signed-organization fixture)
from tools.graph import org_ops
from tools.graph.db import _org_db_path

ME, SHE = "aa" * 32, "bb" * 32


@pytest.fixture
def came(org, monkeypatch):  # noqa: F811
    """How the person came into the organization, over its real store."""
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: ME)

    def set_(founder):
        monkeypatch.setattr(org_ops, "founding_result", lambda slug, id: founder and SimpleNamespace(genesis_id="g", founder_persona_pub=founder))
    set_(SHE)
    return set_


def pulled(success=False, received=0):
    """What a pull from another computer leaves in the store (SQLiteFleetSyncStore.record_peer, which wants a running synchronization)."""
    with closing(sqlite3.connect(_org_db_path(ORG))) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS fleet_sync_peer_state(machine_public_key TEXT, roster_epoch TEXT, last_success_ns INTEGER, "
                     "bytes_received INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(machine_public_key, roster_epoch))")
        conn.execute("INSERT INTO fleet_sync_peer_state VALUES('cc', 'e1', ?, ?) ON CONFLICT DO UPDATE SET "
                     "last_success_ns=COALESCE(excluded.last_success_ns, last_success_ns), bytes_received=bytes_received+excluded.bytes_received",
                     (time.time_ns() if success else None, received))


def test_joined_and_no_pull_has_ended_yet(came):
    assert org_first_copy.incomplete(ORG) is True                       # nobody was reachable so far
    pulled(received=4_000_000)           # under way, or broken off
    assert org_first_copy.incomplete(ORG) is True
    pulled(success=True)
    assert org_first_copy.incomplete(ORG) is False
    pulled()                                                            # a later one that fails takes nothing back
    assert org_first_copy.incomplete(ORG) is False


@pytest.mark.parametrize("founder,computers,says", [
    (ME, {"a": 1}, False), (ME, {}, False),                             # founded on their only computer: nothing is on its way
    (ME, {"a": 1, "b": 2}, True),                                       # their own second computer
    (ME, None, False), (None, {"a": 1, "b": 2}, False),                 # their computers, or the founding, can't be read
    (SHE, None, True)])
def test_where_it_comes_from(came, monkeypatch, founder, computers, says):
    came(founder)
    monkeypatch.setattr(session_presence, "_active_roster", lambda: computers)
    assert org_first_copy.incomplete(ORG) is (founder == SHE)            # their own, and no pull has begun: the second one may be switched off
    pulled(received=1000)
    assert org_first_copy.incomplete(ORG) is says
    pulled(success=True)
    assert org_first_copy.incomplete(ORG) is False


def test_the_start_menu_and_the_organizations_list_name_it(came, monkeypatch):
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"))
    with TestClient(server.app) as client:
        body = client.get("/api/projects").json()
        assert [o["slug"] for o in body.get("incomplete", [])] == [ORG] and all(p["graph_project"] != ORG for p in body["projects"])
        health = client.get(f"/api/orgs/{ORG}/workspaces/health").json()
        assert health["workspaces"] == [] and health["incomplete"] == body["incomplete"][0]["name"]
        pulled(success=True)
        assert "incomplete" not in client.get("/api/projects").json() and "incomplete" not in client.get(f"/api/orgs/{ORG}/workspaces/health").json()


def test_an_organizations_session_is_told_nothing_of_it(came, monkeypatch):
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s1", org=ORG))
    with TestClient(server.app) as client:
        assert "incomplete" not in client.get("/api/projects").json()


def test_the_menu_in_node():
    r = subprocess.run(["node", "--test", str(Path(__file__).with_name("test_sessions_incomplete_org.js"))], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
