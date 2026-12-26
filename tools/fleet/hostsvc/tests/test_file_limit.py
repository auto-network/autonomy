"""The service takes the open files the system allows it; a refusal stops nothing."""

from __future__ import annotations

import subprocess
import sys

SCRIPT = """
import resource
from tools.fleet.hostsvc import __main__ as service
resource.setrlimit(resource.RLIMIT_NOFILE, (256, 512))
service.raise_file_limit()
print(resource.getrlimit(resource.RLIMIT_NOFILE))
def refuse(*_):
    raise ValueError("no")
resource.setrlimit = refuse
service.raise_file_limit()
"""


def test_the_soft_limit_becomes_the_hard_one_and_is_said():
    out = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=60)
    assert out.stdout.splitlines() == [
        "hostsvc: open files: 256 -> 512", "(512, 512)",
        "hostsvc: open files: 512, not raised to 512: no"], out.stderr
