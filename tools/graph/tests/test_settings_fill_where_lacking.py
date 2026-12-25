"""Rows of a machine-homed set are listed and filled by the database, many at once."""

from __future__ import annotations

import pytest

from tools.graph import schemas, settings_ops
from tools.graph.schemas.vault_audit import VAULT_AUDIT_REVISION as REV, VAULT_AUDIT_SET_ID as SET

DONE = {"shredded_at": 5, "shred_reason": "expired"}


@pytest.fixture(autouse=True)
def _machine_store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir()
    for key, session in (("a", "one"), ("b", "one"), ("c", "two")):
        settings_ops.upsert_by_key(SET, REV, key, {
            "session": session, "setting_name": "n", "release_mode": "delivered", "delivered_at": 1,
            "container_path": "/c", "host_path": "h"}, org="machine")


def _lacking(**where):
    return sorted(key for key, _ in settings_ops.rows_lacking(SET, REV, "shredded_at", org="machine", where=where))


def _fill(keys, fields=DONE):
    return settings_ops.fill_where_lacking(SET, REV, keys, fields, lacking="shredded_at", org="machine")


def test_only_what_lacks_the_field_is_listed_and_filled_and_the_first_wins():
    assert _lacking() == ["a", "b", "c"] and _lacking(session="one") == ["a", "b"]
    assert _fill(["a", "none"]) == ["a"]
    assert sorted(_fill(["a", "b"], {"shredded_at": 9, "shred_reason": "orphaned"})) == ["b"]
    assert _lacking() == ["c"]
    held = {m.key: m.payload for m in settings_ops.read_owned_set(SET, org="machine").members}
    assert (held["a"]["shredded_at"], held["b"]["shredded_at"]) == (5, 9)
    assert held["a"]["session"] == "one"


def test_a_bunch_is_all_or_nothing_and_no_page_is_told(monkeypatch):
    told = []
    monkeypatch.setattr(settings_ops, "_call_emit_hook", lambda **kw: told.append(kw))
    with pytest.raises(schemas.SchemaValidationError):
        _fill(["a", "b"], {"shredded_at": 5, "shred_reason": "no such reason"})
    assert _lacking() == ["a", "b", "c"]
    assert len(_fill(["a", "b", "c"])) == 3 and told == []


def test_a_set_that_travels_or_is_signed_is_refused():
    for call in (lambda: settings_ops.rows_lacking("autonomy.org", 3, "x", org="autonomy"),
                 lambda: settings_ops.rows_lacking(SET, REV, "shredded_at", org="personal"),
                 lambda: settings_ops.fill_where_lacking("autonomy.org", 3, ["k"], {"x": 1}, lacking="x", org="autonomy"),
                 lambda: _fill(["a"], {"shred_reason": "expired"}),
                 lambda: settings_ops.rows_lacking(SET, REV, "x') OR 1=1 --", org="machine")):
        with pytest.raises(ValueError):
            call()
