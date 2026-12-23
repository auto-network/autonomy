"""What the app does by itself is an icon beside the front page's status."""
import subprocess
from pathlib import Path


def test_notices_in_chromium():
    script = Path(__file__).parent / "client" / "front_notices.cjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS front notices" in r.stdout
