"""A dashboard started for a test leaves the machine's Docker alone."""
import json
import subprocess
import sys


def test_the_browser_broker_is_not_started():
    code = (
        "import json\n"
        "from tools.dashboard.tests import serve_unguarded\n"
        "from tools.dashboard.plugin_api import loader\n"
        "def broker():\n"
        "    plugin = next(p for p in loader.load_all() if p.id == 'browser')\n"
        "    return len(plugin.background())\n"
        "before = broker(); serve_unguarded.prepare()\n"
        "print(json.dumps([before, broker()]))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [1, 0]
