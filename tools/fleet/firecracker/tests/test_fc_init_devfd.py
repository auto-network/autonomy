"""auto-2otuh: the guest has /dev/fd. devtmpfs does not make it (udev does on
a host), so fc_boot links it to /proc/self/fd; process substitution and tools
reading /dev/fd/N need it. The init's own line runs against a directory in
place of /dev."""
import os
import subprocess
from pathlib import Path

COMMON = Path(__file__).resolve().parents[1] / "guest" / "fc-init-common"


def test_fc_boot_links_dev_fd_to_proc_self_fd(tmp_path):
    lines = [line for line in COMMON.read_text().splitlines()
             if line.strip().startswith("ln ") and "/dev/fd" in line]
    assert len(lines) == 1, lines
    dev = tmp_path / "dev"
    dev.mkdir()
    subprocess.run(["sh", "-c", lines[0].replace("/dev/fd", str(dev / "fd"))], check=True)
    assert os.readlink(dev / "fd") == "/proc/self/fd"
    assert sorted(os.listdir(dev / "fd"))                 # resolves to this process's fds
