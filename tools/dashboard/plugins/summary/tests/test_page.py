"""The served page in Chromium (tests/browser)."""
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["sections"])
def test_in_chromium(name):
    script = Path(__file__).parent / "browser" / f"{name}.cjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS" in r.stdout
