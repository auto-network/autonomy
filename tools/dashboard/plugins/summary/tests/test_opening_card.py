"""The first card of an organization doesn't repeat what its overview already says."""
import subprocess
from pathlib import Path


def test_the_opening_card_in_chromium():
    script = Path(__file__).parent / "browser" / "opening_card.cjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
