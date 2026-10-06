"""A write to a deprecated row revives it, or is refused; it never lands dead.

Readers skip deprecated rows, so a write that rewrites a deprecated row and
leaves it deprecated reports success and changes nothing anyone reads. That
is how a resumed session's presence row stayed unlisted on SJC-2 (2026-10-06):
the session ended, its row was deprecated, the resume upserted the same key,
and the row was rewritten in place still deprecated, every pass, forever.

The rule (operator, 2026-10-06): modifying a deprecated row must not leave it
deprecated. Where the row is ours, the write revives it; where it belongs to
another organization and cannot be revived from here, the write is refused.
"""
from __future__ import annotations

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import SettingSchema, field, keyed_per_entity


@pytest.fixture(scope="module")
def schemas():
    @keyed_per_entity(key_strategy="probe_id")
    class Keyed(SettingSchema):
        set_id = "probe.revive.keyed"
        schema_revision = 1
        a: str = field(required=True, description="a")
        b: str = field(required=False, description="b")

    class Layered(SettingSchema):
        set_id = "probe.revive.layered"
        schema_revision = 1
        a: str = field(required=True, description="a")
        b: str = field(required=False, description="b")

    return Keyed, Layered


@pytest.fixture
def orgs(tmp_path, monkeypatch, schemas):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    for slug in ("acme", "partner"):
        GraphDB.create_org_db(slug).close()
    yield
    GraphDB.close_all_pooled()


def _row(setting_id, org):
    db = settings_ops._open_read(org)
    try:
        row = db.conn.execute(
            "SELECT deprecated, successor_id, payload FROM settings WHERE id = ?",
            (setting_id,),
        ).fetchone()
    finally:
        db.close()
    return dict(row)


def _resolved(set_id, key, org):
    return settings_ops.read_set_key(set_id, key, org=org, peers=[])


def test_an_upsert_to_a_deprecated_row_revives_it(orgs):
    sid = settings_ops.upsert_by_key(
        "probe.revive.keyed", 1, "k", {"a": "ended"}, org="acme")
    settings_ops.deprecate_setting(sid, org="acme")
    assert _resolved("probe.revive.keyed", "k", "acme") is None

    again = settings_ops.upsert_by_key(
        "probe.revive.keyed", 1, "k", {"a": "resumed"}, org="acme")

    assert again == sid, "the row is rewritten in place, as before"
    row = _row(sid, "acme")
    assert row["deprecated"] == 0
    assert row["successor_id"] is None
    assert _resolved("probe.revive.keyed", "k", "acme")["payload"]["a"] == "resumed"


def test_an_upsert_to_a_live_row_is_unchanged(orgs):
    sid = settings_ops.upsert_by_key(
        "probe.revive.keyed", 1, "live", {"a": "1"}, org="acme")
    assert settings_ops.upsert_by_key(
        "probe.revive.keyed", 1, "live", {"a": "2"}, org="acme") == sid
    assert _row(sid, "acme")["deprecated"] == 0
    assert _resolved("probe.revive.keyed", "live", "acme")["payload"]["a"] == "2"


def test_overriding_a_deprecated_row_that_collapses_revives_it(orgs):
    """A one-row-per-key set rewrites the row (through upsert_by_key)."""
    sid = settings_ops.add_setting(
        "probe.revive.keyed", 1, "c", {"a": "1", "b": "old"}, org="acme")
    settings_ops.deprecate_setting(sid, org="acme")

    settings_ops.override_setting(sid, {"b": "new"}, org="acme")

    assert _row(sid, "acme")["deprecated"] == 0
    assert _resolved("probe.revive.keyed", "c", "acme")["payload"] == {
        "a": "1", "b": "new"}


def test_patching_a_deprecated_base_revives_it(orgs):
    """A set that layers patches: the base is revived so the patch resolves."""
    base = settings_ops.add_setting(
        "probe.revive.layered", 1, "p", {"a": "1", "b": "old"}, org="acme")
    settings_ops.deprecate_setting(base, org="acme")

    patch = settings_ops.override_setting(base, {"b": "new"}, org="acme")

    assert patch != base, "this set still layers a patch row"
    assert _row(base, "acme")["deprecated"] == 0
    assert _resolved("probe.revive.layered", "p", "acme")["payload"] == {
        "a": "1", "b": "new"}


def test_a_bad_patch_leaves_the_deprecated_base_alone(orgs):
    base = settings_ops.add_setting(
        "probe.revive.layered", 1, "bad", {"a": "1"}, org="acme")
    settings_ops.deprecate_setting(base, org="acme")

    with pytest.raises(Exception):
        settings_ops.override_setting(base, {"a": None}, org="acme")

    assert _row(base, "acme")["deprecated"] == 1, (
        "a refused write must not revive the row it was refused on")


def test_overriding_a_peers_deprecated_row_is_refused(orgs):
    theirs = settings_ops.upsert_by_key(
        "probe.revive.layered", 1, "shared", {"a": "theirs"},
        org="partner", state="published")
    settings_ops.deprecate_setting(theirs, org="partner")

    with pytest.raises(ValueError, match="deprecated"):
        settings_ops.override_setting(theirs, {"a": "ours"}, org="acme")

    assert _row(theirs, "partner")["deprecated"] == 1
