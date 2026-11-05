"""The writer's copy in Docker sessions (graph://0fba493b-78d v8,
component 4): what runs in the host's mount namespace, and the hard-linked
lower, with the namespace itself faked."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tools.network.shared_folders.writer import (
    OVERLAY_OPTIONS,
    HostRuntime,
    WriterCopies,
    WriterCopyError,
)

ORG, FID, SESSION = "autonomy", "librarian-db", "auto-1"


class Recorder:
    def __init__(self, fail_on: str | None = None):
        self.scripts: list[str] = []
        self.fail_on = fail_on

    def __call__(self, script, what):
        self.scripts.append(script)
        if self.fail_on and self.fail_on in script:
            raise WriterCopyError(f"{what}: failed")


def _daemon(tmp_path: Path):
    # The daemon sees the node's store under another prefix.
    return lambda p: "/var/lib/docker/volumes/data/_data" + str(p)[len(str(tmp_path)):]


@pytest.fixture
def machine(tmp_path):
    current = tmp_path / ORG / FID / "current"
    (current / "sub").mkdir(parents=True)
    (current / "graph.db").write_bytes(b"x" * 4096)
    (current / "sub" / "notes.txt").write_text("gen 1")
    return current


def test_create_hard_links_the_machine_copy_and_mounts_the_overlay(tmp_path, machine):
    rec = Recorder()
    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=rec,
                                      daemon_frame=_daemon(tmp_path)), root=tmp_path)
    p = copies.create(ORG, FID, SESSION)
    # Lower: the same inodes as the machine copy, no file data copied.
    assert os.stat(p.lower / "graph.db").st_ino == os.stat(machine / "graph.db").st_ino
    assert (p.lower / "sub" / "notes.txt").read_text() == "gen 1"
    assert p.upper.is_dir() and p.overlay_work.is_dir()
    script = rec.scripts[-1]
    prefix = "/var/lib/docker/volumes/data/_data/autonomy/librarian-db"
    assert f"lowerdir={prefix}/lowers/{SESSION}" in script
    assert f"upperdir={prefix}/writers/{SESSION}/upper" in script
    assert OVERLAY_OPTIONS in script
    assert f"{prefix}/work/{SESSION}" in script            # mounted on the working dir
    assert f"chown 1000:1000 {prefix}/writers/{SESSION}/upper" in script
    assert copies.sessions(ORG, FID) == [SESSION]


def test_a_failed_mount_leaves_nothing_behind(tmp_path, machine):
    rec = Recorder(fail_on="mount -t overlay")
    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=rec,
                                      daemon_frame=_daemon(tmp_path)), root=tmp_path)
    with pytest.raises(WriterCopyError):
        copies.create(ORG, FID, SESSION)
    assert "rm -rf" in rec.scripts[-1]


def test_destroy_unmounts_first_then_removes_inside_the_folder_only(tmp_path, machine):
    rec = Recorder()
    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=rec,
                                      daemon_frame=_daemon(tmp_path)), root=tmp_path)
    copies.create(ORG, FID, SESSION)
    copies.destroy(ORG, FID, SESSION)
    script = rec.scripts[-1]
    assert script.index("umount -l") < script.index("rm -rf")
    prefix = "/var/lib/docker/volumes/data/_data/autonomy/librarian-db/"
    removed = script.split("rm -rf ", 1)[1].split()
    assert removed and all(r.startswith(prefix) for r in removed)
    assert f"{prefix}current" not in removed


def test_destroy_of_nothing_runs_nothing(tmp_path):
    rec = Recorder()
    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=rec,
                                      daemon_frame=_daemon(tmp_path)), root=tmp_path)
    copies.destroy(ORG, FID, SESSION)
    assert rec.scripts == []


def test_freeze_and_thaw_remount_read_only_and_back(tmp_path, machine):
    rec = Recorder()
    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=rec,
                                      daemon_frame=_daemon(tmp_path)), root=tmp_path)
    copies.create(ORG, FID, SESSION)
    copies.freeze(ORG, FID, SESSION)
    copies.thaw(ORG, FID, SESSION)
    assert "remount,ro" in rec.scripts[-2] and "remount,rw" in rec.scripts[-1]


def test_a_containerized_node_snapshots_through_a_helper_that_binds_the_overlay(tmp_path, machine):
    seen = {}

    def helper(extra_args, stdin):
        seen["args"], seen["request"] = extra_args, json.loads(stdin)
        return json.dumps({"manifest_sha256": "1" * 64, "delta_path": "/d", "delta_sha256": "2" * 64,
                           "delta_bytes": 7, "folder_bytes": 9, "changed": ["graph.db"],
                           "deleted": []}).encode()

    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=Recorder(),
                                      daemon_frame=_daemon(tmp_path), run_helper=helper),
                          root=tmp_path)
    result = copies.snapshot(ORG, FID, SESSION, parent="3" * 64,
                             index_root=tmp_path / "index", out=tmp_path / "out.delta")
    assert result.delta_bytes == 7 and result.changed == ["graph.db"]
    assert seen["args"] == ["--mount", "type=bind,src=/var/lib/docker/volumes/data/_data/"
                            f"autonomy/librarian-db/work/{SESSION},dst=/writer,readonly"]
    assert seen["request"]["folder"] == "/writer" and seen["request"]["parent"] == "3" * 64


def test_a_helper_failure_is_reported(tmp_path):
    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=Recorder(),
                                      daemon_frame=_daemon(tmp_path),
                                      run_helper=lambda a, s: b'{"error": "DesyncError", "detail": "boom"}'),
                          root=tmp_path)
    with pytest.raises(WriterCopyError, match="DesyncError: boom"):
        copies.snapshot(ORG, FID, SESSION, parent=None, index_root=tmp_path, out=tmp_path / "o")


def test_a_path_with_no_daemon_frame_is_refused(tmp_path, machine):
    copies = WriterCopies(HostRuntime(host_process=False, run_host_script=Recorder(),
                                      daemon_frame=lambda p: None), root=tmp_path)
    with pytest.raises(WriterCopyError, match="daemon"):
        copies.create(ORG, FID, SESSION)
