"""Runs one of these scripts in Chromium, one at a time: agent-browser refuses
a second browser beside the first, and tests run on several workers."""
import fcntl
import subprocess
import tempfile
from pathlib import Path

from tools.test_guard import waiting


def run(name: str) -> str:
    with open(Path(tempfile.gettempdir()) / "front-page-browser-tests.lock", "w") as lock:
        with waiting():                 # standing in line isn't the test running
            fcntl.flock(lock, fcntl.LOCK_EX)
        r = subprocess.run(["node", str(Path(__file__).parent / f"{name}.cjs")], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout
