"""jsdom acceptance for the /tokens fragment (same convention as the backup
and mission plugins): a self-contained .cjs harness driven from here; skips
cleanly when node or jsdom is unavailable."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_HARNESS = Path(__file__).parent / "jsdom" / "tokens_page.cjs"


def test_tokens_page_fragment():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    proc = subprocess.run([node, str(_HARNESS)], capture_output=True, text=True, timeout=120)
    combined = (proc.stdout or "") + (proc.stderr or "")
    if "MODULE_NOT_FOUND" in combined or "Cannot find module 'jsdom'" in combined:
        pytest.skip("jsdom not resolvable")
    assert proc.returncode == 0, f"tokens_page failed:\n{combined}"
    assert "PASS tokens_page" in proc.stdout, combined
