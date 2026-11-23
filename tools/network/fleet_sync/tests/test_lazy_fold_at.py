"""A signed row that is not a secured-layer generation is applied without
re-reading the ledger (P0 run 5: every signed row re-verified every event)."""
from tools.network.fleet_sync import materialize
from tools.network.settingskit import authority


def test_non_generation_row_does_not_build_fold_at(monkeypatch):
    calls = []
    monkeypatch.setattr(authority, "store_fold_at", lambda conn: calls.append(conn) or (lambda heads: None))
    seen = {}

    def refused(fold, **kw):
        seen["fold_at"] = kw["fold_at"]
        return None

    monkeypatch.setattr(authority, "organization_write_refused", refused)
    row = {"set_id": "x.y", "schema_revision": 1, "key": "k", "terminal_persona": "p", "payload": "{}"}
    assert materialize._organization_write_verdict(object(), row, None, None) is None
    assert calls == []                      # nothing built for a non-generation row
    seen["fold_at"](["h"])                  # built on first use
    assert len(calls) == 1
