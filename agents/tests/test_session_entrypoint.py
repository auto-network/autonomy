"""The session entrypoint (agents/session-entrypoint.sh), run as the shell it is."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ENTRYPOINT = Path(__file__).resolve().parents[1] / "session-entrypoint.sh"
PID_FILES = "/var/run/docker.pid /var/run/docker/containerd/containerd.pid"


def _run(tmp_path, *, dockerd: bool, sudo_rc: int = 0):
    """Run the entrypoint with a recording ``sudo``; returns (stdout, log)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "log"
    log.touch()
    tools = {"sudo": f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\nexit {sudo_rc}\n'}
    if dockerd:
        tools["dockerd"] = "#!/bin/sh\n"
    for name, body in tools.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    # Only the shell's own tools besides the stand-ins, so a dockerd of the
    # machine running this test is never found.
    for name in ("bash", "mv", "echo"):
        os.symlink(f"/bin/{name}", bin_dir / name)
    # This test may itself run in a session: its /startup.sh and its output
    # folder must not be touched.
    script = tmp_path / "entrypoint.sh"
    script.write_text(ENTRYPOINT.read_text()
                      .replace("/startup.sh", f"{tmp_path}/no-startup.sh")
                      .replace("/workspace/output", f"{tmp_path}/no-output"))
    out = subprocess.run(
        ["/bin/bash", str(script), "echo", "harness"], capture_output=True, text=True,
        env={"PATH": str(bin_dir), "HOME": str(tmp_path)}, timeout=30, cwd=tmp_path)
    assert out.returncode == 0, out.stderr
    return out.stdout, log.read_text()


def test_a_restarted_session_drops_dockerds_old_pid_files(tmp_path):
    """With the old file left, dockerd refused to start after a restart."""
    out, log = _run(tmp_path, dockerd=True)
    assert log == f"-n rm -f {PID_FILES}\n"
    assert out.endswith("harness\n")


def test_an_image_without_docker_removes_nothing(tmp_path):
    out, log = _run(tmp_path, dockerd=False)
    assert log == ""
    assert out.endswith("harness\n")


def test_a_failed_removal_does_not_stop_the_session(tmp_path):
    out, _log = _run(tmp_path, dockerd=True, sudo_rc=1)
    assert out.endswith("harness\n")
