"""The shared-folder rows (graph://0fba493b-78d v5 "Synchronization and the
folder service") and the mount field that declares a workspace uses one."""
from __future__ import annotations

import pytest

import tools.graph.schemas  # noqa: F401 — registers every set
from tools.graph.schemas.registry import (
    SchemaValidationError,
    declared_home,
    validate_payload,
)
from tools.graph.schemas.shared_folder import (
    SHARED_FOLDER_HEAD_SET_ID,
    SHARED_FOLDER_SET_ID,
    valid_folder_id,
)

FOLDER = {"name": "Librarian database"}
HEAD = {
    "generation": 5,
    "manifest_sha256": "a" * 64,
    "committed_at": 1_793_900_000,
    "delta_sha256": "d" * 64,
    "delta_bytes": 1_234_567,
    "folder_bytes": 1_120_000_000,
}
MOUNT = {
    "container_path": "/shared/librarian",
    "kind": "dir",
    "mode": "ro",
    "visibility": "organization",
    "shared_folder": "librarian-db",
}


def _refused(set_id, revision, payload):
    with pytest.raises(SchemaValidationError):
        validate_payload(set_id, revision, payload)


def test_both_sets_live_in_the_organization_so_the_sync_loop_carries_them():
    assert declared_home(SHARED_FOLDER_SET_ID) == "organization"
    assert declared_home(SHARED_FOLDER_HEAD_SET_ID) == "organization"


def test_a_folder_row_and_a_head_row_validate():
    validate_payload(SHARED_FOLDER_SET_ID, 1, FOLDER)
    validate_payload(SHARED_FOLDER_SET_ID, 1, {**FOLDER, "description": "the librarian's SQLite"})
    validate_payload(SHARED_FOLDER_HEAD_SET_ID, 1, HEAD)
    validate_payload(SHARED_FOLDER_HEAD_SET_ID, 1, {**HEAD, "generation": 1, "folder_bytes": 0})


@pytest.mark.parametrize("change", [
    {"name": ""},
    {"name": "x" * 61},
    {"owner": "someone"},                      # a field the design does not have
])
def test_a_folder_row_refuses(change):
    _refused(SHARED_FOLDER_SET_ID, 1, {**FOLDER, **change})


@pytest.mark.parametrize("change", [
    {"generation": 0},
    {"generation": True},
    {"generation": "5"},
    {"delta_bytes": -1},
    {"folder_bytes": -1},
    {"manifest_sha256": "A" * 64},
    {"manifest_sha256": "a" * 63},
    {"delta_sha256": "x"},
    {"parent": 4},                             # a field the design does not have
])
def test_a_head_row_refuses(change):
    _refused(SHARED_FOLDER_HEAD_SET_ID, 1, {**HEAD, **change})


def test_a_head_row_needs_every_field_the_service_acts_on():
    for name in HEAD:
        _refused(SHARED_FOLDER_HEAD_SET_ID, 1, {k: v for k, v in HEAD.items() if k != name})


def test_folder_ids():
    assert valid_folder_id("librarian-db")
    assert valid_folder_id("a")
    for bad in ("", "Lib", "-lib", "a/b", "a" * 65, None, 7):
        assert not valid_folder_id(bad)


def test_a_mount_names_the_shared_folder_it_is_the_read_path_of():
    validate_payload("autonomy.workspace.mount", 3, MOUNT)


@pytest.mark.parametrize("change", [
    {"mode": "rw"},               # the writable path is the lease holder's alone
    {"subpath": "librarian"},     # the folder service owns where the copy sits
    {"kind": "file"},
    {"visibility": "machine"},
    {"shared_folder": "Not An Id"},
])
def test_a_shared_folder_mount_refuses(change):
    _refused("autonomy.workspace.mount", 3, {**MOUNT, **change})


def test_existing_mount_rows_are_unchanged_by_the_new_field():
    validate_payload("autonomy.workspace.mount", 3, {
        "container_path": "/data/x", "kind": "dir", "subpath": "x", "mode": "rw",
    })
    validate_payload("autonomy.workspace.mount", 3, {
        "container_path": "/data/y", "kind": "file",
    })
