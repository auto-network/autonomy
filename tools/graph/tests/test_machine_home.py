"""``@home("machine")`` — this computer, and nowhere else.

The operator's own store follows them across every machine they own. Some
values cannot: where a binary landed on this box, what version is installed
here, what was verified here. Carried to a second machine those are not merely
useless, they are believed — a recorded path to a program that host does not
have, trusted instead of probed, so the setup step that would have said
"install it" is skipped and the failure surfaces somewhere else entirely.

A machine store is a separate database, which is what lets a fleet sync ignore
it wholesale rather than inspecting rows and coupling replication to the schema
registry. Publication state is untouched by any of this: it governs who may
READ across a boundary, and it keeps meaning exactly that.
"""
from __future__ import annotations

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    org_writeback_namespace,
    unregister_schema,
)


@pytest.fixture(scope="module")
def schemas():
    @home("machine")
    @keyed_per_entity(key_strategy="harness_name")
    class OnThisBox(SettingSchema):
        set_id = "probe.home.machine"
        schema_revision = 1
        path: str = field(required=True, description="where it is on this box")

    @home("personal")
    @keyed_per_entity(key_strategy="org_slug")
    class Mine(SettingSchema):
        set_id = "probe.home.mine-not-machine"
        schema_revision = 1
        v: str = field(required=True, description="value")

    # One machine database holding every organization's rows, the key the
    # only boundary between them -- the machine primer's shape.
    @home("machine")
    @keyed_per_entity(key_strategy="org_slug[:block_name]")
    @org_writeback_namespace(suffix="block_name")
    class PerOrgOnThisBox(SettingSchema):
        set_id = "probe.home.machine-per-org"
        schema_revision = 1
        v: str = field(required=True, description="value")

    probes = (OnThisBox, Mine, PerOrgOnThisBox)
    yield probes
    # Defining a SettingSchema registers it in the process-global registry,
    # and this module-scoped fixture runs before the conftest's per-test
    # snapshot, so that restore keeps them. Left registered, a later module
    # on the worker walking every schema (test_host_paths_declare_readiness)
    # found probe.home.machine.path declaring no readiness check.
    for probe in probes:
        unregister_schema(probe.set_id, probe.schema_revision)


@pytest.fixture
def orgs(tmp_path, monkeypatch, schemas):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    GraphDB.create_org_db("acme").close()
    yield tmp_path / "orgs"
    GraphDB.close_all_pooled()


def test_a_machine_setting_lives_in_its_own_database(orgs):
    settings_ops.add_setting(
        "probe.home.machine", 1, "claude",
        {"path": "/home/j/.local/bin/claude"}, org="machine")

    assert (orgs.parent / "machine.db").exists(), (
        "a separate file is what lets a fleet sync skip it wholesale")
    row = settings_ops.read_set_key(
        "probe.home.machine", "claude", org="machine", peers=[])
    assert row["payload"]["path"] == "/home/j/.local/bin/claude"


def test_nobody_provisions_the_machine_store_first(orgs):
    """Like the operator's own store, it comes into being where it is used."""
    assert not (orgs.parent / "machine.db").exists()
    settings_ops.add_setting(
        "probe.home.machine", 1, "codex", {"path": "/usr/bin/codex"},
        org="machine")
    assert (orgs.parent / "machine.db").exists()


@pytest.mark.parametrize("org", ["acme", "personal"])
def test_a_machine_setting_is_refused_anywhere_that_travels(orgs, org):
    """Every other store either follows the operator or reaches an org."""
    with pytest.raises(SchemaValidationError, match="never leaves it"):
        settings_ops.add_setting(
            "probe.home.machine", 1, "claude", {"path": "/p"}, org=org)


def test_an_unnamed_write_routes_by_the_machine_declaration(orgs):
    """A pinned home IS the destination: absence of an org routes there
    rather than refusing — placement comes from the schema, and the caller
    only ever had permission to decide, not placement."""
    settings_ops.add_setting(
        "probe.home.machine", 1, "claude", {"path": "/p"}, org=None)
    assert (orgs.parent / "machine.db").exists()


def test_the_machine_store_takes_nothing_that_should_travel(orgs):
    """The other direction: a value that must reach other machines cannot be
    parked here, where it would silently stop existing for them."""
    with pytest.raises(SchemaValidationError, match="does not live in this machine"):
        settings_ops.add_setting(
            "probe.home.mine-not-machine", 1, "acme", {"v": "x"}, org="machine")


def test_it_needs_no_machine_in_its_key(orgs):
    """The database IS the machine, so repeating it would be the duplication
    every other home already refuses."""
    settings_ops.add_setting(
        "probe.home.machine", 1, "claude", {"path": "/a"}, org="machine")

    members = settings_ops.read_set("probe.home.machine", org="machine", peers=[])
    assert [m.key for m in members.members] == ["claude"]


def test_publication_state_is_untouched_by_any_of_this(orgs):
    """Machine scope is a fact about WHERE a row lives, not who may read it.

    The two axes stay separate: a machine row can carry any state, and the
    state means what it always meant.
    """
    for state in ("raw", "curated", "published", "canonical"):
        settings_ops.upsert_by_key(
            "probe.home.machine", 1, f"h-{state}", {"path": f"/{state}"},
            org="machine", state=state)

    members = settings_ops.read_set("probe.home.machine", org="machine", peers=[])
    assert {m.state for m in members.members} == {
        "raw", "curated", "published", "canonical"}


# ── An organization's slice of a machine-homed set ──────────────────────
#
# A machine-homed set is one database for every organization on the box, so
# its KEY is the only boundary between them. @org_writeback_namespace declares
# the org-owned slice: an organization caller supplies the suffix and the
# generic write path files it under the bearer's own prefix, in the machine
# store -- exactly as it already did for the personal-homed vault sets.


def _machine_keys(set_id):
    return sorted(m.key for m in settings_ops.read_set(
        set_id, org="machine", peers=[]).members)


def test_an_org_write_lands_under_its_own_prefix_in_the_machine_store(orgs):
    sid = settings_ops.write_by_key(
        "probe.home.machine-per-org", 1, "merges", {"v": "acme text"},
        org="acme")

    assert (orgs.parent / "machine.db").exists()
    assert _machine_keys("probe.home.machine-per-org") == ["acme:merges"]
    row = settings_ops.read_set_key(
        "probe.home.machine-per-org", "acme:merges", org="machine", peers=[])
    assert row["id"] == sid and row["payload"]["v"] == "acme text"
    # Nothing reached the organization's own, replicating database.
    import sqlite3
    conn = sqlite3.connect(str(orgs / "acme.db"))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM settings WHERE set_id = ?",
            ("probe.home.machine-per-org",)).fetchone()[0] == 0
    finally:
        conn.close()


def test_add_setting_derives_the_same_key_as_write_by_key(orgs):
    """The audited-seal shape: a direct add_setting from an organization lands
    where write_by_key would, so the two entry points never disagree."""
    settings_ops.add_setting(
        "probe.home.machine-per-org", 1, "mounts", {"v": "x"}, org="acme")
    assert _machine_keys("probe.home.machine-per-org") == ["acme:mounts"]


@pytest.mark.parametrize("named", ["other:merges", "acme:merges", ":merges"])
def test_an_org_cannot_name_a_prefix_so_another_orgs_block_is_out_of_reach(
    orgs, named,
):
    """The suffix is all an organization supplies; a key carrying a prefix --
    another org's, or even its own -- is refused before anything is written,
    so ``other:merges`` cannot be written from ``acme``."""
    with pytest.raises(ValueError, match="derives the organization namespace"):
        settings_ops.write_by_key(
            "probe.home.machine-per-org", 1, named, {"v": "x"}, org="acme")
    assert _machine_keys("probe.home.machine-per-org") == []


def test_an_org_cannot_reach_another_orgs_bare_key(orgs):
    """The bare ``<org>`` row is outside every organization's writable slice:
    from ``acme`` a write keyed ``other`` is acme's OWN block ``acme:other``,
    never the row keyed ``other``."""
    settings_ops.write_by_key(
        "probe.home.machine-per-org", 1, "other", {"v": "x"}, org="acme")
    assert _machine_keys("probe.home.machine-per-org") == ["acme:other"]


@pytest.mark.parametrize("org", [None, "machine"])
def test_the_operator_writes_any_key_of_the_machine_store(orgs, org):
    """The operator's seat (scopeless, or naming the machine store) is not
    namespaced: bare org keys and any org's blocks, as before."""
    for key in ("acme", "acme:merges", "other", "other:merges"):
        settings_ops.write_by_key(
            "probe.home.machine-per-org", 1, key, {"v": key}, org=org)
    assert _machine_keys("probe.home.machine-per-org") == [
        "acme", "acme:merges", "other", "other:merges"]


def test_a_machine_set_without_a_declared_slice_takes_no_org_write(orgs):
    """probe.home.machine declares no @org_writeback_namespace, so there is no
    key an organization may own in it; the write is refused loudly, not
    routed to the machine store under the key it named."""
    with pytest.raises(SchemaValidationError, match="never leaves it"):
        settings_ops.write_by_key(
            "probe.home.machine", 1, "claude", {"path": "/p"}, org="acme")
    assert not (orgs.parent / "machine.db").exists()
