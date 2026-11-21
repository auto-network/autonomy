"""auto-ozhzm: an org's sync channel reads its ledger through
_SlugSource.open_ledger and _genesis_id. Both opened LedgerStore(path), which
CREATES a missing file, so a round reaching a forgotten org would re-create
data/orgs/<slug>.db as an empty ledger that list_orgs skips and Forget can
no longer find. They now refuse plainly when the file or its orgs row is
missing, and still open an org that exists."""

from __future__ import annotations

import sqlite3

import pytest

from tools import data_paths
from tools.dashboard import org_sync_channels as osc
from tools.graph.db import GraphDB
from tools.network.ledger.store import LedgerStore, OrgLedgerMissing


@pytest.fixture
def orgs_root(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    root.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    data_paths._LEGACY_STORE_CLASSIFICATION.clear()
    yield root
    GraphDB.close_all_pooled()


def test_a_forgotten_orgs_ledger_is_refused_and_never_recreated(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.close_all_pooled()

    with osc._SlugSource("anchore").open_ledger() as store:      # an org that exists
        assert isinstance(store, LedgerStore)

    with pytest.raises(OrgLedgerMissing):
        osc._SlugSource("boatlore").open_ledger()                 # forgotten: no file
    assert osc._genesis_id("boatlore") is None
    assert not (orgs_root / "boatlore.db").exists()

    # A stray ledger-only file (what the old path left behind) is no org.
    with LedgerStore(orgs_root / "stray.db"):
        pass
    with pytest.raises(OrgLedgerMissing, match="not an organization file"):
        osc._SlugSource("stray").open_ledger()
    conn = sqlite3.connect(str(orgs_root / "stray.db"))
    try:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'orgs'").fetchone() is None
    finally:
        conn.close()


def test_an_org_forgotten_in_another_process_drops_from_this_processs_armed_set(orgs_root):
    """auto-xlzsu (SJC-2, 2026-11-21 21:30:50Z): after the connector process's
    sync-path forget of boatlore, the dashboard worker's org_sync_channels
    still held boatlore's certificate and key, so session_presence reconciled
    it every few seconds and failed with GraphDBMissing. disarm() reaches only
    the process it runs in (Home's route forget left another worker listing
    acme-peer for 14 minutes). An org whose file is gone drops from report()
    and provider() in every process; an org that exists stays."""
    GraphDB.create_org_db("anchore").close()
    GraphDB.close_all_pooled()
    with osc._lock:
        for slug in ("boatlore", "anchore"):          # armed; boatlore has no file
            osc._certs[slug] = {"child_pub": "c"}
            osc._keys[slug] = object()
            osc._channels[slug] = object()
    try:
        assert sorted(osc.report()) == ["anchore"]
        assert sorted(osc.provider()()) == ["anchore"]
        assert "boatlore" not in osc._certs and "boatlore" not in osc._keys
        assert not (orgs_root / "boatlore.db").exists()
    finally:
        with osc._lock:
            for slug in ("boatlore", "anchore"):
                osc._certs.pop(slug, None)
                osc._keys.pop(slug, None)
                osc._channels.pop(slug, None)
