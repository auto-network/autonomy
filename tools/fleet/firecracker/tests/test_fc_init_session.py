"""fc-init-session's session-disk step (auto-q4szj S10): a kept session disk
is never reformatted, and a disk that cannot be used fails the start. The
init's own lines, from "# Session disk:" to the mount, run against an image
file in place of /dev/vdb."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

INIT = Path(__file__).resolve().parents[1] / "guest" / "fc-init-session"

pytestmark = pytest.mark.skipif(not shutil.which("mkfs.ext4") or not shutil.which("blkid"),
                                reason="needs e2fsprogs and blkid")


def _disk_step() -> str:
    text = INIT.read_text()
    start = text.index("# Session disk:")
    return text[start:text.index("mkdir -p /session", start)]


def run_step(disk: Path) -> subprocess.CompletedProcess:
    script = ('log() { echo "LOG $*"; }\n'
              'fc_fail() { echo "FAIL $*"; exit 3; }\n'
              + _disk_step().replace("/dev/vdb", str(disk)))
    env = {**os.environ, "PATH": f"/usr/sbin:/sbin:{os.environ['PATH']}"}
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env)


def _sparse(path: Path, mib=64) -> Path:
    with open(path, "wb") as f:
        f.truncate(mib << 20)
    return path


def test_a_new_session_disk_reading_as_zeros_is_formatted(tmp_path):
    disk = _sparse(tmp_path / "new.img")
    r = run_step(disk)
    assert r.returncode == 0 and "LOG session-disk-formatted" in r.stdout, r
    assert "ext4" in subprocess.run(["blkid", "-p", "-o", "value", "-s", "TYPE", str(disk)],
                                    capture_output=True, text=True).stdout


def test_a_kept_session_disk_is_never_reformatted(tmp_path):
    disk = _sparse(tmp_path / "kept.img")
    subprocess.run(["mkfs.ext4", "-q", "-F", "-L", "fcsession", str(disk)], check=True,
                   env={**os.environ, "PATH": f"/usr/sbin:/sbin:{os.environ['PATH']}"})
    before = subprocess.run(["blkid", "-p", "-o", "value", "-s", "UUID", str(disk)],
                            capture_output=True, text=True).stdout
    r = run_step(disk)
    assert r.returncode == 0 and "formatted" not in r.stdout, r
    assert subprocess.run(["blkid", "-p", "-o", "value", "-s", "UUID", str(disk)],
                          capture_output=True, text=True).stdout == before


def test_a_disk_with_data_but_no_readable_filesystem_fails_the_start(tmp_path):
    disk = _sparse(tmp_path / "damaged.img")
    with open(disk, "r+b") as f:
        f.write(os.urandom(4096))            # data, and no filesystem blkid recognises
    head = disk.read_bytes()[:4096]
    r = run_step(disk)
    assert r.returncode == 3 and "FAIL the session disk holds data" in r.stdout, r
    assert disk.read_bytes()[:4096] == head  # untouched
