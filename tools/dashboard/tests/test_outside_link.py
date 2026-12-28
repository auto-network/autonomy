"""A link to another website opens Safari from the iPhone home screen app."""

import subprocess
from pathlib import Path

DASH = Path(__file__).resolve().parents[1]


def test_a_tap_goes_to_safari_from_the_home_screen_app_only():
    harness = DASH / "test_lib" / "jsdom" / "outside_link.cjs"
    done = subprocess.run(["node", str(harness)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_dashboard_and_the_front_page_load_it():
    base = (DASH / "templates" / "base.html").read_text()
    assert base.index("js/lib/outside-link.js") < base.index("js/markdown.js")
    assert "js/lib/outside-link.js" in (DASH / "plugins/summary/entrypoints/api.py").read_text()
