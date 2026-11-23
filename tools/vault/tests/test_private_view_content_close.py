"""A read of an organization with a private view closes the connection the
holder opened for it (dashboard fd leak, 2026-11-23).

The holder returns ``view.content_with(scoped)`` when the organization has a
private view. ``_close_vault_key_controls`` closes a control's content store
through its ``close``; the wrapper had none, so every such read left the
scoped DbContentStore's connection open, and the dashboard reached 65,536
descriptors on orgs/autonomy.db in about 12 hours.
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from tools.graph import settings_ops
from tools.vault.db_content_store import DbContentStore
from tools.vault.private_domain import _ContentStores


def test_closing_a_private_view_control_closes_its_scoped_store_only(tmp_path):
    private = DbContentStore(":memory:")
    scoped = DbContentStore(tmp_path / "org.db")
    control = SimpleNamespace(content_store=_ContentStores(private, scoped), holdings=None)

    settings_ops._close_vault_key_controls([control])

    with pytest.raises(sqlite3.ProgrammingError):
        scoped._db.execute("SELECT 1")
    # The private store belongs to the view, which outlives the read.
    assert private._db.execute("SELECT 1").fetchone() == (1,)
    private.close()
