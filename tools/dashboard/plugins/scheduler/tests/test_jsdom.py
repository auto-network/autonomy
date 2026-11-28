"""jsdom acceptance for the /scheduler page, rendered from the
simulator's output (the six user stories, played through the real routes
and engine). Skips cleanly when node or jsdom is unavailable."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_HARNESS = Path(__file__).parent / "jsdom" / "scheduler_page.cjs"


def test_scheduler_page_renders_the_simulated_stories(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    from tools.dashboard.plugins.scheduler import simulate
    sim = tmp_path / "sim.json"
    sim.write_text(json.dumps(simulate.run(), default=str))
    proc = subprocess.run([node, str(_HARNESS), str(sim)], capture_output=True, text=True,
                          timeout=120)
    combined = (proc.stdout or "") + (proc.stderr or "")
    if "Cannot find module 'jsdom'" in combined:
        pytest.skip("jsdom not resolvable")
    assert proc.returncode == 0, f"scheduler_page failed:\n{combined}"
    assert "PASS scheduler_page" in proc.stdout, combined
