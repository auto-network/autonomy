"""An organization that comes from another computer isn't complete at once. The two lists of its workspaces say so until it is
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
from tools.network import fleet_roster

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


def test_the_first_moments_on_a_second_computer(came, monkeypatch):
    """The store is made before anything is in it, and the founding comes with the copy: "none" is untrue from the first second."""
    came(None)
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {"a": 1, "b": 2})
    assert org_first_copy.incomplete(ORG) is False                      # something is here: founded on this computer
    with closing(sqlite3.connect(_org_db_path(ORG))) as conn:
        conn.execute("DELETE FROM settings")
        conn.execute("DELETE FROM sources")
        conn.commit()
        assert org_first_copy.incomplete(ORG) is True
        monkeypatch.setattr(session_presence, "_active_roster", lambda: {"a": 1})
        assert org_first_copy.incomplete(ORG) is False                  # their only computer: nothing is on its way
        monkeypatch.setattr(session_presence, "_active_roster", lambda: {"a": 1, "b": 2})
        conn.execute("INSERT INTO sources(id,type,title,metadata,created_at,ingested_at) VALUES('s','note','t','{}','2026','2026')")
        conn.execute("CREATE TABLE IF NOT EXISTS fleet_sync_bootstrap(singleton INTEGER PRIMARY KEY, phase TEXT, frontier TEXT)")
        conn.execute("INSERT INTO fleet_sync_bootstrap VALUES(1, 'sweeping', '{}')")
        conn.commit()
        assert org_first_copy.incomplete(ORG) is True                   # the first rows are here, the founding isn't yet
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


def test_it_is_said_until_the_copy_has_ended_not_until_the_first_workspace(came, monkeypatch):
    """Seen on a second computer: a workspace was here after 17 seconds, the copy ended after 154. In between nothing may read as all there is."""
    from agents import workspace_readiness
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"))
    monkeypatch.setattr(workspace_readiness, "org_readiness", lambda org: [workspace_readiness.WorkspaceReadiness(workspace_id="desk", org=org, name="Desk")])
    pulled(received=1000)
    with TestClient(server.app) as client:
        health = client.get(f"/api/orgs/{ORG}/workspaces/health").json()
        assert [w["id"] for w in health["workspaces"]] == ["desk"] and health["incomplete"]
        assert org_first_copy.arriving() == [ORG]                       # the menu is given it too, whatever is in it already
        pulled(success=True)
        assert "incomplete" not in client.get(f"/api/orgs/{ORG}/workspaces/health").json() and org_first_copy.arriving() == []


def test_an_organizations_session_is_told_nothing_of_it(came, monkeypatch):
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s1", org=ORG))
    with TestClient(server.app) as client:
        assert "incomplete" not in client.get("/api/projects").json()


def test_the_menu_in_node():
    r = subprocess.run(["node", "--test", str(Path(__file__).with_name("test_sessions_incomplete_org.js"))], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


# ── how far it is ─────────────────────────────────────────────────────────


@pytest.fixture
def looks(monkeypatch):
    monkeypatch.setattr(org_first_copy, "_looks", {})
    return lambda size, now: org_first_copy._look("o", size, now)


def test_the_speed_is_that_of_the_last_minute_and_never_guessed(looks):
    assert looks(1000, 0) == {"bytes": 1000, "quiet_s": 0, "rate": None}
    assert looks(1500, 5)["rate"] is None                               # too short a look to say
    assert looks(3000, 10)["rate"] == 200
    for second in range(15, 100, 5):
        said = looks(3000 + (second - 10) * 50, second)
    assert said["rate"] == 50                                           # the faster start is more than a minute ago
    for second in range(100, 500, 5):
        said = looks(7250, second)
    assert said["rate"] is None and said["quiet_s"] == 400              # nothing comes: no zero, but since when


def test_a_store_that_shrinks_or_was_not_looked_at_starts_anew(looks):
    looks(5000, 0)
    looks(9000, 20)
    assert looks(4000, 25) == {"bytes": 4000, "quiet_s": 5, "rate": None}
    assert looks(4600, 40)["rate"] == 40
    assert looks(9_000_000, 4000)["rate"] is None                       # the page was closed for an hour
    # It stood still all the time in between: said as long as it is.
    assert looks(9_000_000, 5000)["quiet_s"] == 1000


def test_what_is_here_is_read_from_outside_while_somebody_writes(came):
    before = org_first_copy.progress(now=100)[0]
    assert before["org"] == ORG and before["bytes"] > 0 and before["rate"] is None
    with closing(sqlite3.connect(_org_db_path(ORG))) as conn:
        conn.execute("CREATE TABLE arriving(x)")
        conn.executemany("INSERT INTO arriving VALUES(?)", [("n" * 2000,)] * 300)
        conn.commit()
        after = org_first_copy.progress(now=120)[0]                     # the writer is still connected
    assert after["bytes"] - before["bytes"] > 500_000 and after["rate"] == (after["bytes"] - before["bytes"]) / 20
    pulled(success=True)
    assert org_first_copy.progress(now=130) == []


@pytest.fixture
def share(monkeypatch):
    """What a page is told at *now* while *here* of 1000 rows are here."""
    monkeypatch.setattr(org_first_copy, "_rows", {})
    monkeypatch.setattr(org_first_copy, "_in_background", lambda count, *args: count(*args))

    def at(now, here):
        monkeypatch.setattr(org_first_copy, "_counts", lambda org: None if here is None else {"total": 1000, "here": here})
        return org_first_copy._share("o", now)
    return at


def test_the_share_never_goes_back_nor_reaches_the_end_before_it_is_through(share):
    assert share(0, None) == {"share": None, "left_s": None}            # an older computer sends: no total, no share
    assert [share(20 * n, here)["share"] for n, here in enumerate((0, 9, 10, 555, 420, 999, 1000, 4000), 1)] == [0, 0, 1, 55, 55, 99, 99, 99]


def test_the_time_left_is_said_only_after_a_steady_while(share):
    assert [share(t, 2 * t)["left_s"] for t in (0, 15, 30, 45, 60)] == [None, None, None, (1000 - 90) / 2, (1000 - 120) / 2]
    # Much faster all at once: nothing is said until that is steady too.
    said = [share(t, 120 + 10 * (t - 60))["left_s"] for t in (75, 90, 105, 120)]
    assert None in said and said[-1] == (1000 - 720) / 10
    # It stops: no time left, and the share stays.
    assert [share(t, 720) for t in (135, 150, 165, 180)][-1] == {"share": 72, "left_s": None}
    # The page was closed: an old look says nothing of now.
    assert share(3600, 730) == {"share": 73, "left_s": None}


def test_rows_are_counted_seldom_and_no_page_waits_for_it(monkeypatch):
    started, counted = [], []
    monkeypatch.setattr(org_first_copy, "_rows", {})
    monkeypatch.setattr(org_first_copy, "_counts", lambda org: counted.append(org) or {"total": 100, "here": 40})
    monkeypatch.setattr(org_first_copy, "_in_background", lambda count, *args: started.append((count, args)))
    for now in range(0, 30, 5):                                         # one count that takes long
        assert org_first_copy._share("o", now)["share"] is None
    assert len(started) == 1 and counted == []
    started[0][0](*started[0][1])                                       # begun at 0, through now
    assert [org_first_copy._share("o", now)["share"] for now in (1, 5, 14)] == [40] * 3 and len(started) == 1
    assert org_first_copy._share("o", 16)["share"] == 40 and len(started) == 2
    org_first_copy._share("another", 16)
    assert len(started) == 3


def test_the_total_is_read_from_the_store_and_attachments_are_named_apart(came, monkeypatch):
    monkeypatch.setattr(org_first_copy, "_rows", {})
    monkeypatch.setattr(org_first_copy, "_in_background", lambda count, *args: count(*args))
    from tools.network.fleet_sync.sweep_receive import count_live_rows

    with closing(sqlite3.connect(_org_db_path(ORG))) as conn, conn:
        here = count_live_rows(conn)
        assert org_first_copy.progress(now=100)[0]["share"] is None
        conn.execute("CREATE TABLE IF NOT EXISTS fleet_sync_state(singleton INTEGER PRIMARY KEY)")
        conn.execute("ALTER TABLE fleet_sync_state ADD COLUMN first_copy_total INTEGER")
        conn.execute("DELETE FROM fleet_sync_state")
        conn.execute("INSERT INTO fleet_sync_state(singleton, first_copy_total) VALUES(1, ?)", (here * 4,))
        conn.execute("CREATE TABLE IF NOT EXISTS fleet_sync_quarantine(address BLOB PRIMARY KEY, reason TEXT)")
        conn.execute("INSERT INTO fleet_sync_quarantine(address, reason) VALUES(x'01', 'attachment_bytes_unavailable')")
    assert here and org_first_copy.progress(now=120)[0]["share"] == 25
    assert org_first_copy.attachments_to_come() == []                   # the copy first
    pulled(success=True)
    assert org_first_copy.progress(now=140) == [] and org_first_copy.attachments_to_come() == [{"org": ORG, "attachments": 1}]


def test_the_line_in_node():
    r = subprocess.run(["node", "--test", str(Path(__file__).with_name("test_first_copy_line.js"))], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("computers,certificate,still,says", [
    ({"a": 1}, False, False, True),                                     # nothing can come: said at once
    ("never joined others", False, False, True),
    ("can't be told", False, False, False),                             # there may be another one
    ("can't be told", False, True, True),
    ({"a": 1}, True, False, False),
    ({"a": 1, "b": 2}, False, False, False),                            # their other computer may be sending it
    ({"a": 1, "b": 2}, False, True, True)])
def test_somebody_who_left_before_joining_was_through_reads_what_is_left(came, monkeypatch, computers, certificate, still, says):
    from tools.dashboard import org_sync_channels

    monkeypatch.setattr(org_first_copy, "_looks", {})
    monkeypatch.setattr(session_presence, "_active_roster", lambda: computers if isinstance(computers, dict) else None)
    monkeypatch.setattr(fleet_roster, "load_entries", lambda **kw: ["an entry"] if computers == "can't be told" else [])
    monkeypatch.setattr(org_sync_channels, "without_certificate", lambda: [] if certificate else [ORG])
    row = org_first_copy.progress(now=100)[0]
    if still:
        row = org_first_copy.progress(now=500)[0]
    assert row["one_step"] is says
