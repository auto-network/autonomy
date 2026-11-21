"""auto-2rqvu (Home, 2026-11-21 21:24:55Z): a forgotten organization's file
came back as an empty store and no log line named what made it. GraphDB and
LedgerStore both create a missing file on open; an open that creates a file
in the organizations directory now logs it with the process and the calling
frame, once, so the next one names itself. Opening an existing file, or a
file outside that directory, logs nothing."""

from __future__ import annotations

import logging
import os

from tools.graph.db import GraphDB
from tools.network.ledger.store import LedgerStore


def _created(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("created ")]


def test_an_open_that_creates_an_org_file_names_its_process_and_caller(tmp_path, monkeypatch, caplog):
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    with caplog.at_level(logging.WARNING):
        GraphDB(orgs / "acme-peer.db").close()
        LedgerStore(orgs / "boatlore.db").close()
        GraphDB(orgs / "acme-peer.db").close()            # exists now: nothing
        LedgerStore(tmp_path / "elsewhere.db").close()   # not an org file: nothing
    lines = _created(caplog)
    assert len(lines) == 2, lines
    for line, name in zip(lines, ("acme-peer.db", "boatlore.db")):
        assert name in line and f"pid={os.getpid()}" in line, line
        assert "test_org_file_created_log.py" in line, line
        assert "in test_an_open_that_creates_an_org_file_names_its_process_and_caller" in line, line
