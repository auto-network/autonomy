"""Cold-dump review of a non-member's copy of a private group (L2, B7 auto-zatod).

graph://912cc9da-fb3 §4 B7 acceptance: after charter, add, deposits, a
group workspace, a group removal and an organization removal, the review
script (``tools.vault.private_group_review``) finds zero hits in the sync
payload a non-member receives, in the store the real fleet ingest builds
from it, and in a backup of that store; and the non-member's dashboard
routes show nothing of the group. A positive control proves the scanner
sees each kind of token where the group's data would be.
"""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3

import pytest

from tools.graph import settings_ops
from tools.vault import private_group_review as review
from tools.vault.tests.org_vault_harness import LifecycleOrg, run_private_group_review


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_non_members_copy_names_nothing_of_the_group(org, tmp_path):
    result = run_private_group_review(org, tmp_path / "review")
    tokens, replica = result["tokens"], result["replica"]
    assert all(tokens[k] for k in review.KINDS)
    assert result["hits"] == [], [h.__dict__ for h in result["hits"][:10]]
    assert result["api_hits"] == {}
    member = result["member_api_hits"]
    assert {"audiences", "groups", "projects", "primers-workspaces"} <= set(member), member
    organization = result["captures"]["audiences"]["audiences"]
    assert [s["audience"]["kind"] for s in organization] == ["organization"]
    assert [w["id"] for w in organization[0]["workspaces"]] == ["org-workspace"]

    # Positive control: the same scanner finds every token kind where the
    # group's data would sit -- a plain cell, a vault locator (base64url
    # JSON), a ledger wire, a raw hex blob, the payload stream -- so zero
    # hits above is the scanner seeing nothing, not seeing nothing at all.
    scanner = review.Scanner(tokens)
    group_id = next(t for t in tokens["group"] if len(t) == 64)
    locator = "vault:" + base64.urlsafe_b64encode(
        json.dumps({"domain_id": group_id}).encode()).decode().rstrip("=")
    assert ("group", group_id) in scanner.find(locator)
    assert ("group", group_id) in scanner.find(bytes.fromhex(group_id))
    assert ("workspace", "pair-workspace") in scanner.find('{"key": "pair-workspace"}')
    assert ("secret", "pair.wanted") in scanner.find(b"x pair.wanted y")
    seeded = tmp_path / "seeded.db"
    shutil.copy(replica["db"], seeded)
    with sqlite3.connect(seeded) as conn:
        conn.execute("UPDATE settings SET payload = ? WHERE rowid = "
                     "(SELECT min(rowid) FROM settings)", (json.dumps(locator),))
    persona = tokens["persona"][0]
    hits = review.scan_db(seeded, scanner)
    assert any(h.kind == "group" and h.table == "settings" for h in hits)
    assert not any(h.kind == "persona" and h.token == persona and h.column == "signing_key"
                   for h in hits), "authorship columns are roster carriers (Q5)"


def test_the_review_lists_what_it_scans_and_excludes(tmp_path):
    """Every knowledge-graph table is excluded, everything else scanned."""
    from tools.graph.db import GraphDB

    GraphDB.create_org_db("acme", path=tmp_path / "acme.db",
                          org_id="22222222-2222-4222-8222-222222222222").close()
    with sqlite3.connect(tmp_path / "acme.db") as conn:
        scanned, excluded = review.scanned_tables(conn)
    assert {"sources", "thoughts", "nodes", "edges", "note_versions"} <= set(excluded)
    assert {"settings", "keycontrol_grant", "vault_content_objects"} <= set(scanned)
    assert not set(scanned) & review.GRAPH_TABLES
    GraphDB.close_all_pooled()


def test_the_command_exits_one_on_a_hit(tmp_path, capsys):
    db = tmp_path / "x.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE settings (set_id TEXT, key TEXT, payload TEXT)")
        conn.execute("INSERT INTO settings VALUES ('a', 'crew-token', '{}')")
        conn.execute("CREATE TABLE sources (title TEXT)")
        conn.execute("INSERT INTO sources VALUES ('quokka-crew notes')")
    tokens = tmp_path / "tokens.json"
    tokens.write_text(json.dumps({"group": ["quokka-crew"], "secret": ["crew-token"]}))
    assert review.main(["--tokens", str(tokens), "--db", str(db)]) == 1
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(h["table"], h["kind"]) for h in lines[:-1]] == [("settings", "secret")]
    assert lines[-1]["excluded_tables"] == ["sources"]


def test_a_short_token_inside_random_base64_is_no_hit_but_its_stored_name_is():
    """The 2026-11-02 flake: the 4-character group 'pair' occurred by chance
    in a ciphertext's base64. A token shorter than 8 characters is not
    matched inside a base64 run; stored as a value, a key segment or inside
    a decoded run, it is still found; a long token still matches anywhere."""
    scanner = review.Scanner({"group": ["pair"], "workspace": ["crew-workspace"]})
    ciphertext = "AbCdEfGh0123pairXyZw9876QrStUvWx"         # one 32-character base64 run
    assert scanner.find(ciphertext) == []
    assert scanner.find(json.dumps({"name": "pair"})) == [("group", "pair")]
    assert scanner.find("pair:gen-1") == [("group", "pair")]
    encoded = base64.b64encode(json.dumps({"name": "pair"}).encode()).decode()
    assert scanner.find(encoded) == [("group", "pair")]
    assert scanner.find("AbCdEfGh0123crew-workspaceXyZw98") == [("workspace", "crew-workspace")]
