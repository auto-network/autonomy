"""Wrapper for source_shared_turn_number.test.mjs."""
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
NODE_TEST = Path(__file__).with_name("source_shared_turn_number.test.mjs")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_the_session_page_shows_messages_that_share_a_number():
    result = subprocess.run(["node", "--test", str(NODE_TEST)], cwd=REPO_ROOT,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
