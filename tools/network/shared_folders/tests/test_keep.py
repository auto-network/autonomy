"""Which shared folders a machine keeps: those declared by workspaces whose
sessions ran on it (graph://0fba493b-78d rule 8, R26)."""
from __future__ import annotations

from types import SimpleNamespace

from tools.graph.schemas.registry import validate_payload
from tools.network.shared_folders import keep

DAY = 24 * 3600


class FakeStore:
    def __init__(self):
        self.rows = {}   # (set_id, org, key) -> payload
        self.writes = 0

    def read_set_key(self, set_id, key, *, org, peers):
        payload = self.rows.get((set_id, org, key))
        return {"payload": payload} if payload is not None else None

    def upsert(self, set_id, revision, key, payload, *, org):
        validate_payload(set_id, revision, payload)
        self.rows[(set_id, org, key)] = payload
        self.writes += 1

    def read_set(self, set_id, *, org, peers, target_revision=None):
        return SimpleNamespace(members=[
            SimpleNamespace(key=k, payload=p)
            for (s, o, k), p in sorted(self.rows.items()) if s == set_id and o == org
        ])


def _record(store, org, ws, now):
    return keep.record_workspace_run(org, ws, now=now, read_key=store.read_set_key,
                                     upsert=store.upsert)


def test_a_launch_records_the_workspace_at_most_once_a_day():
    store = FakeStore()
    assert _record(store, "autonomy", "librarian", 1000)
    assert not _record(store, "autonomy", "librarian", 1000 + DAY - 1)
    assert _record(store, "autonomy", "librarian", 1000 + DAY)
    assert store.writes == 2
    assert store.rows[(keep.RUN_SET_ID, "machine", "autonomy:librarian")] == {
        "first_run_at": 1000, "last_run_at": 1000 + DAY}


def test_recording_never_fails_a_launch():
    def broken(*_a, **_kw):
        raise RuntimeError("no machine store")
    assert keep.record_workspace_run("autonomy", "librarian", read_key=broken,
                                     upsert=broken) is False
    assert keep.record_workspace_run("", "librarian") is False


def _mount(store, org, key, **payload):
    store.rows[(keep.MOUNT_SET_ID, org, key)] = payload


def test_kept_folders_are_those_of_workspaces_that_ran_here():
    store = FakeStore()
    shared = {"container_path": "/shared/x", "kind": "dir", "mode": "ro",
              "visibility": "organization"}
    _mount(store, "autonomy", "librarian:db", **shared, shared_folder="librarian-db")
    _mount(store, "autonomy", "home-page:db", **shared, shared_folder="librarian-db")
    _mount(store, "autonomy", "home-page:data", **shared, shared_folder="home-data")
    _mount(store, "autonomy", "librarian:plain", container_path="/x", kind="dir")
    _mount(store, "anchore", "scanner:feeds", **shared, shared_folder="feeds")

    assert keep.kept_folders(read_set=store.read_set) == {}   # nothing ran here yet

    _record(store, "autonomy", "librarian", 1000)
    kept = keep.kept_folders(read_set=store.read_set)
    assert set(kept) == {("autonomy", "librarian-db")}
    assert kept[("autonomy", "librarian-db")].mounts == ("librarian:db",)

    _record(store, "autonomy", "home-page", 1000)
    kept = keep.kept_folders(read_set=store.read_set)
    assert set(kept) == {("autonomy", "librarian-db"), ("autonomy", "home-data")}
    # One folder, declared by two workspaces, is kept once.
    assert kept[("autonomy", "librarian-db")].mounts == ("home-page:db", "librarian:db")


def test_an_unreadable_org_does_not_stop_the_others():
    store = FakeStore()
    _record(store, "autonomy", "librarian", 1000)
    _record(store, "gone", "w", 1000)
    store.rows[(keep.MOUNT_SET_ID, "autonomy", "librarian:db")] = {
        "shared_folder": "librarian-db"}
    real = store.read_set

    def read_set(set_id, *, org, **kw):
        if org == "gone":
            raise RuntimeError("no database for this org here")
        return real(set_id, org=org, **kw)

    assert set(keep.kept_folders(read_set=read_set)) == {("autonomy", "librarian-db")}
