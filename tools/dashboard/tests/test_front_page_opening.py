"""An app that was last on the front page opens on it, and shows nothing else first."""
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["front_page_opening", "app_restore_guard", "front_page_status", "front_page_home"])
def test_in_node(name):
    r = subprocess.run(["node", "--test", str(Path(__file__).with_name(f"{name}.test.mjs"))], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
