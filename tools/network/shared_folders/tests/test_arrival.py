"""A shared folder's head row wakes the folder service in the round it
arrives, by sync or by a local write (graph://0fba493b-78d v6)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.graph.schemas.shared_folder import (
    SHARED_FOLDER_HEAD_SET_ID,
    SHARED_FOLDER_SET_ID,
)
from tools.graph.schemas.shared_folder_lease import LEASE_SET_ID
from tools.network import fleet_sync_scheduler
from tools.network.shared_folders import arrival


@pytest.fixture
def woken():
    received = []
    unregister = arrival.observe(received.append)
    try:
        yield received
    finally:
        unregister()


def _items(*addresses):
    return [SimpleNamespace(mutation=SimpleNamespace(table="settings", address=a))
            for a in addresses]


@pytest.fixture
def sync_round():
    """A fleet-sync round as the scheduler reports it, with the dashboard's
    shared-folder step installed as (part of) the materialization hook."""
    broadcasts = []
    fleet_sync_scheduler.set_settings_materialization_hook(
        lambda addresses=(), gap=False: arrival.on_settings_materialized(
            addresses, gap, broadcast=lambda topic, data: broadcasts.append((topic, data)),
            orgs_holding=lambda set_id, key: ["autonomy"] if key != "both" else ["anchore", "autonomy"],
            synced_orgs=lambda: ["anchore", "autonomy"])
    )
    try:
        yield broadcasts
    finally:
        fleet_sync_scheduler.set_settings_materialization_hook(None)


def test_a_synced_head_row_wakes_the_service_in_the_same_round(woken, sync_round):
    fleet_sync_scheduler._emit_settings_materialized(_items(
        (SHARED_FOLDER_HEAD_SET_ID, 1, "librarian-db"),
        ("autonomy.org.session-presence", 1, "m:auto-x"),
    ))
    assert len(woken) == 1
    assert woken[0].heads == {"librarian-db"}
    assert woken[0].folders == frozenset()
    assert woken[0].gap is False and woken[0].source == "sync"
    assert sync_round == [("setting.changed", {
        "set_id": SHARED_FOLDER_HEAD_SET_ID, "org": "autonomy", "operation": "sync",
        "keys": ["librarian-db"],
    })]


def test_a_synced_folder_row_wakes_it_too(woken, sync_round):
    fleet_sync_scheduler._emit_settings_materialized(_items(
        (SHARED_FOLDER_SET_ID, 1, "a"), (SHARED_FOLDER_HEAD_SET_ID, 1, "b"),
    ))
    assert woken[0].folder_ids == {"a", "b"}
    assert {data["set_id"] for _topic, data in sync_round} == {
        SHARED_FOLDER_SET_ID, SHARED_FOLDER_HEAD_SET_ID}


def test_a_round_without_folder_rows_wakes_nothing(woken, sync_round):
    fleet_sync_scheduler._emit_settings_materialized(_items(
        ("autonomy.org.session-presence", 1, "m:auto-x"),
    ))
    assert woken == [] and sync_round == []


def test_an_overflowing_round_wakes_the_service_to_reread_everything(woken, sync_round):
    fleet_sync_scheduler._emit_settings_materialized(_items(
        *[("test.set", 1, f"key-{i}") for i in range(257)]
    ))
    assert len(woken) == 1 and woken[0].gap is True and woken[0].folder_ids == frozenset()
    # Every set, for every synced organization.
    assert sorted((d["set_id"], d["org"]) for _t, d in sync_round) == sorted(
        (sid, org) for sid in (SHARED_FOLDER_SET_ID, SHARED_FOLDER_HEAD_SET_ID, LEASE_SET_ID)
        for org in ("anchore", "autonomy"))


def test_each_event_names_the_organization_whose_row_arrived(woken, sync_round):
    fleet_sync_scheduler._emit_settings_materialized(_items(
        (SHARED_FOLDER_HEAD_SET_ID, 1, "both"),
        (SHARED_FOLDER_HEAD_SET_ID, 1, "librarian-db"),
    ))
    assert sorted((d["org"], d["keys"]) for _t, d in sync_round) == [
        ("anchore", ["both"]), ("autonomy", ["both", "librarian-db"])]


def test_a_failing_observer_neither_fails_sync_nor_starves_the_others(woken, sync_round):
    unregister = arrival.observe(lambda _a: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        fleet_sync_scheduler._emit_settings_materialized(_items(
            (SHARED_FOLDER_HEAD_SET_ID, 1, "librarian-db"),
        ))
    finally:
        unregister()
    assert len(woken) == 1


def test_a_local_head_write_wakes_the_service(woken):
    assert arrival.on_local_setting_changed("autonomy.org.session-presence", "k") is None
    arrival.on_local_setting_changed(SHARED_FOLDER_HEAD_SET_ID, "librarian-db")
    assert [(a.heads, a.source) for a in woken] == [({"librarian-db"}, "local")]


def test_the_dashboard_installs_both_steps():
    """The two hooks are closures/functions inside server.py's startup; pin
    that each calls its shared-folder step."""
    source = (Path(__file__).resolve().parents[4] / "tools/dashboard/server.py").read_text()
    hook = source[source.index("def _settings_sync_materialized("):
                  source.index("set_settings_materialization_hook(_settings_sync_materialized)")]
    assert "_folder_arrival.on_settings_materialized(" in hook
    emit = source[source.index("def _settings_emit_hook("):
                  source.index("graph_ops.set_emit_hook(_settings_emit_hook)")]
    assert "_folder_arrival.on_local_setting_changed(" in emit


def test_a_folder_row_or_a_disabled_folder_wakes_the_service_to_recompute_what_it_keeps(
        woken, sync_round):
    fleet_sync_scheduler._emit_settings_materialized(_items(
        (SHARED_FOLDER_SET_ID, 1, "new-folder"),
    ))
    assert woken[0].kept_changed and woken[0].folders == {"new-folder"}
    arrival.on_local_setting_changed("autonomy.machine.shared-folder-disabled",
                                     "autonomy:librarian-db")
    assert woken[1].kept_changed and woken[1].source == "local"
    # A mount row no longer decides what this machine keeps.
    fleet_sync_scheduler._emit_settings_materialized(_items(
        ("autonomy.workspace.mount", 3, "librarian:db"),
    ))
    assert len(woken) == 2


def test_a_lease_row_names_its_organization_and_wakes_the_lease_host(woken):
    events = []
    arrival.on_settings_materialized(
        [SimpleNamespace(set_id=LEASE_SET_ID, key="librarian-db")], False,
        broadcast=lambda topic, data: events.append(data),
        orgs_holding=lambda set_id, key: ["autonomy"], synced_orgs=lambda: ["autonomy"])
    assert woken[0].leases == {"librarian-db"} and woken[0].folder_ids == frozenset()
    assert events == [{"set_id": LEASE_SET_ID, "org": "autonomy", "operation": "sync",
                       "keys": ["librarian-db"]}]


def test_a_released_lease_still_reaches_the_folders_organization():
    # The released row is gone, so no organization holds it any more; the
    # event goes to the organizations whose folder it was.
    events = []
    arrival.on_settings_materialized(
        [SimpleNamespace(set_id=LEASE_SET_ID, key="librarian-db")], False,
        broadcast=lambda topic, data: events.append(data),
        orgs_holding=lambda set_id, key: [] if set_id == LEASE_SET_ID else ["autonomy"],
        synced_orgs=lambda: ["autonomy"])
    assert [(e["set_id"], e["org"]) for e in events] == [(LEASE_SET_ID, "autonomy")]
