"""A schema's access pattern decides how its rows may be written.

Every schema already states this. ``@singleton`` says latest-write-wins,
``@keyed_per_entity`` says upsert, ``@append_only_log`` says rows are never
overridden. Until it was checked, all three were advice: a set declared
latest-write-wins could be amended with an override, and a log row declared
never-rewritten could be rewritten in place.

The cost of the first is not abstract. Overriding appends a row and every
later read merges the whole chain, so a value changed that way grows a layer
per edit — which is how a workspace comes to resolve through ten rows.

Overriding a row ANOTHER organization owns stays allowed, and is what
overrides are for: you cannot rewrite a row you do not own, and adapting a
shared primitive locally is the intended use.
"""
from __future__ import annotations

import uuid

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import (
    SettingSchema,
    append_only_log,
    field,
    keyed_per_entity,
    singleton,
)


@pytest.fixture(scope="module")
def schemas():
    @singleton(key="default")
    class Replaced(SettingSchema):
        set_id = "probe.pattern.singleton"
        schema_revision = 1
        v: str = field(required=True, description="value")

    @keyed_per_entity(key_strategy="org_slug")
    class PerEntity(SettingSchema):
        set_id = "probe.pattern.per-entity"
        schema_revision = 1
        v: str = field(required=True, description="value")

    @append_only_log(key="uuid_v4")
    class Log(SettingSchema):
        set_id = "probe.pattern.log"
        schema_revision = 1
        v: str = field(required=True, description="value")

    @append_only_log(key="uuid_v4", strict=True)
    class StrictLog(SettingSchema):
        set_id = "probe.pattern.strict-log"
        schema_revision = 1
        v: str = field(required=True, description="value")

    @append_only_log(key="natural", strict=True, permanent=True)
    class PermanentLog(SettingSchema):
        set_id = "probe.pattern.permanent-log"
        schema_revision = 1
        v: str = field(required=True, description="value")

    @append_only_log(key="natural", strict=True)
    class RetainedLog(SettingSchema):
        set_id = "probe.pattern.retained-log"
        schema_revision = 1
        v: str = field(required=True, description="value")

    @singleton(key="default")
    class Undeclared(SettingSchema):
        # Declares a pattern but stands in for the general case below.
        set_id = "probe.pattern.other"
        schema_revision = 1
        v: str = field(required=True, description="value")

    return Replaced, PerEntity, Log, StrictLog, PermanentLog, RetainedLog, Undeclared


@pytest.fixture
def orgs(tmp_path, monkeypatch, schemas):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    for slug in ("acme", "other"):
        GraphDB.create_org_db(slug).close()
    yield
    GraphDB.close_all_pooled()


# ── a replaced row is rewritten, not amended ─────────────────


@pytest.mark.parametrize(
    "set_id", ["probe.pattern.singleton", "probe.pattern.per-entity"])
def test_amending_your_own_replaced_row_rewrites_it(orgs, set_id):
    """The declaration is one row per key, so the amendment lands in it.

    Refusing was the earlier answer and it was the wrong one: the caller
    asked for a value to win, which is what the verb means, and a patch row
    was only ever how that happened to be stored.
    """
    key = "default" if set_id.endswith("singleton") else "acme"
    base = settings_ops.add_setting(set_id, 1, key, {"v": "a"}, org="acme")

    returned = settings_ops.override_setting(base, {"v": "b"}, org="acme")

    layers = settings_ops.layers_for(set_id, key, org="acme")
    assert returned == base
    assert layers["overrides"] == []
    assert layers["base"]["payload"] == {"v": "b"}


def test_rewriting_it_is_what_works(orgs):
    first = settings_ops.upsert_by_key(
        "probe.pattern.singleton", 1, "default", {"v": "a"}, org="acme")
    again = settings_ops.upsert_by_key(
        "probe.pattern.singleton", 1, "default", {"v": "b"}, org="acme")

    assert first == again, "one row, rewritten in place"
    row = settings_ops.read_set_key(
        "probe.pattern.singleton", "default", org="acme", peers=[])
    assert row["payload"]["v"] == "b"


# ── another organization's row is a different matter ─────────


def test_overriding_a_peer_organizations_row_is_allowed(orgs):
    """You cannot rewrite what you do not own; this is why overrides exist."""
    base = settings_ops.add_setting(
        "probe.pattern.singleton", 1, "default", {"v": "a"},
        org="acme", state="canonical")

    sid = settings_ops.override_setting(
        base, {"v": "b"}, org="other", state="canonical")

    assert sid


# ── an append-only row is never rewritten ────────────────────


def test_rewriting_an_append_only_row_is_refused(orgs):
    key = str(uuid.uuid4())
    settings_ops.add_setting("probe.pattern.log", 1, key, {"v": "a"}, org="acme")

    with pytest.raises(ValueError, match="never rewritten"):
        settings_ops.upsert_by_key(
            "probe.pattern.log", 1, key, {"v": "b"}, org="acme")


def test_appending_to_it_is_what_works(orgs):
    for _ in range(3):
        settings_ops.add_setting(
            "probe.pattern.log", 1, str(uuid.uuid4()), {"v": "a"}, org="acme")

    members = settings_ops.read_set("probe.pattern.log", org="acme", peers=[])
    assert len(members.members) == 3


def test_bulk_append_and_raw_prune_preserve_log_contract(orgs):
    entries = [(str(uuid.uuid4()), {"v": value}) for value in ("a", "b", "c")]

    setting_ids = settings_ops.append_log_entries(
        "probe.pattern.log", 1, entries, org="acme"
    )

    assert len(setting_ids) == 3
    members = settings_ops.read_set("probe.pattern.log", org="acme", peers=[])
    assert {member.payload["v"] for member in members} == {"a", "b", "c"}
    assert settings_ops.remove_raw_settings(setting_ids[:2], org="acme") == 2
    survivors = settings_ops.read_set("probe.pattern.log", org="acme", peers=[])
    assert [member.payload["v"] for member in survivors] == ["c"]

    with pytest.raises(ValueError, match="does not declare 'append_only_log'"):
        settings_ops.append_log_entries(
            "probe.pattern.per-entity",
            1,
            [("acme", {"v": "wrong cardinality"})],
            org="acme",
        )


def test_strict_append_only_refuses_override_without_writing_a_layer(orgs):
    key = str(uuid.uuid4())
    base = settings_ops.add_setting(
        "probe.pattern.strict-log", 1, key, {"v": "a"}, org="acme"
    )

    with pytest.raises(ValueError, match="strict append-only"):
        settings_ops.override_setting(base, {"v": "b"}, org="acme")

    layers = settings_ops.layers_for(
        "probe.pattern.strict-log", key, org="acme"
    )
    assert layers["overrides"] == []


def test_strict_append_only_refuses_exclusion_without_writing_a_layer(orgs):
    key = str(uuid.uuid4())
    base = settings_ops.add_setting(
        "probe.pattern.strict-log", 1, key, {"v": "a"}, org="acme"
    )

    with pytest.raises(ValueError, match="strict append-only"):
        settings_ops.exclude_setting(base, org="acme")

    assert settings_ops.layers_for(
        "probe.pattern.strict-log", key, org="acme"
    )["base"] is not None


@pytest.mark.parametrize("operation", ["override", "exclude"])
def test_strict_append_only_refuses_layers_on_peer_owned_target(orgs, operation):
    key = str(uuid.uuid4())
    base = settings_ops.add_setting(
        "probe.pattern.strict-log",
        1,
        key,
        {"v": "a"},
        org="acme",
        state="canonical",
    )

    with pytest.raises(ValueError, match="strict append-only"):
        if operation == "override":
            settings_ops.override_setting(
                base, {"v": "b"}, org="other", state="canonical"
            )
        else:
            settings_ops.exclude_setting(base, org="other", state="canonical")

    assert settings_ops.read_set(
        "probe.pattern.strict-log", org="other"
    ).members[0].payload == {"v": "a"}


def test_strict_append_only_still_allows_append_and_raw_prune(orgs):
    ids = settings_ops.append_log_entries(
        "probe.pattern.strict-log",
        1,
        [(str(uuid.uuid4()), {"v": "a"}), (str(uuid.uuid4()), {"v": "b"})],
        org="acme",
    )

    assert settings_ops.remove_raw_settings(ids[:1], org="acme") == 1
    assert len(settings_ops.read_set(
        "probe.pattern.strict-log", org="acme", peers=[]
    ).members) == 1


# ── a permanent log's rows are never deleted or deprecated ───


_PERMANENT = "probe.pattern.permanent-log"


def _permanent_row(key: str = "entry:1") -> str:
    return settings_ops.append_log_entries(
        _PERMANENT, 1, [(key, {"v": "a"})], org="acme",
    )[0]


def _stored(setting_id: str) -> dict | None:
    db = GraphDB.open_org_db("acme")
    try:
        row = db.conn.execute(
            "SELECT payload, deprecated, updated_at FROM settings WHERE id = ?",
            (setting_id,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        db.close()


@pytest.fixture
def emitted():
    events: list[str] = []
    settings_ops.set_emit_hook(lambda **kw: events.append(kw["operation"]))
    yield events
    settings_ops.set_emit_hook(None)


@pytest.mark.parametrize("operation", [
    "remove", "remove_raw", "remove_by_prefix", "deprecate", "erase",
])
def test_permanent_log_refuses_deletion_and_deprecation(orgs, emitted, operation):
    sid = _permanent_row()
    before = _stored(sid)
    emitted.clear()

    with pytest.raises(settings_ops.PermanentSettingError, match="permanent"):
        if operation == "remove":
            settings_ops.remove_setting(sid, org="acme")
        elif operation == "remove_raw":
            settings_ops.remove_raw_settings([sid], org="acme")
        elif operation == "remove_by_prefix":
            settings_ops.remove_settings_by_key_prefix(
                _PERMANENT, prefix="entry", org="acme")
        elif operation == "deprecate":
            settings_ops.deprecate_setting(sid, org="acme")
        else:
            settings_ops.erase_payload_fields(sid, ["v"], org="acme")

    assert _stored(sid) == before
    assert emitted == []


def test_permanent_refusal_is_a_protected_setting_error(orgs):
    """The HTTP surface maps ProtectedSettingError to 403 in one place."""
    assert issubclass(
        settings_ops.PermanentSettingError, settings_ops.ProtectedSettingError)


def test_a_batch_containing_a_permanent_row_deletes_nothing(orgs):
    ordinary = settings_ops.append_log_entries(
        "probe.pattern.strict-log", 1, [(str(uuid.uuid4()), {"v": "a"})],
        org="acme",
    )[0]
    permanent = _permanent_row()

    with pytest.raises(settings_ops.PermanentSettingError):
        settings_ops.remove_raw_settings([ordinary, permanent], org="acme")

    assert _stored(ordinary) is not None
    assert _stored(permanent) is not None


@pytest.mark.parametrize("operation", ["override", "exclude"])
def test_permanent_strict_log_refuses_layers(orgs, operation):
    sid = _permanent_row()
    with pytest.raises(ValueError, match="strict append-only"):
        if operation == "override":
            settings_ops.override_setting(sid, {"v": "b"}, org="acme")
        else:
            settings_ops.exclude_setting(sid, org="acme")
    layers = settings_ops.layers_for(_PERMANENT, "entry:1", org="acme")
    assert layers["overrides"] == [] and layers["base"] is not None


def test_permanent_log_still_appends(orgs):
    _permanent_row("entry:1")
    _permanent_row("entry:2")
    assert {m.key for m in settings_ops.read_set(
        _PERMANENT, org="acme", peers=[]).members} == {"entry:1", "entry:2"}


@pytest.mark.parametrize("operation", ["remove", "remove_by_prefix", "deprecate"])
def test_a_non_permanent_log_is_still_pruned_for_retention(orgs, operation):
    """Permanence is opt-in: an ordinary (even strict) log keeps its
    retention path."""
    sid = settings_ops.append_log_entries(
        "probe.pattern.retained-log", 1, [("run:1", {"v": "a"})], org="acme",
    )[0]
    if operation == "remove":
        settings_ops.remove_setting(sid, org="acme")
        assert _stored(sid) is None
    elif operation == "remove_by_prefix":
        assert settings_ops.remove_settings_by_key_prefix(
            "probe.pattern.retained-log", prefix="run", org="acme") == 1
        assert _stored(sid) is None
    else:
        settings_ops.deprecate_setting(sid, org="acme")
        assert _stored(sid)["deprecated"] == 1


def test_append_once_is_idempotent_on_a_content_addressed_key(orgs, emitted):
    first = settings_ops.append_once(_PERMANENT, 1, "entry:9", {"v": "a"}, org="acme")
    emitted.clear()
    assert settings_ops.append_once(
        _PERMANENT, 1, "entry:9", {"v": "a"}, org="acme") == first
    assert emitted == []
    assert len(settings_ops.read_set(_PERMANENT, org="acme", peers=[]).members) == 1


def test_append_once_refuses_a_set_that_is_not_a_log(orgs):
    with pytest.raises(ValueError, match="append_only_log"):
        settings_ops.append_once(
            "probe.pattern.per-entity", 1, "acme", {"v": "a"}, org="acme")
