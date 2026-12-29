"""The host image's build check, run in-process against the real app: the
Dockerfile's ``RUN python3 -m tools.fleet.hostsvc.smoke`` is where a change
to the session routes' caller scope would otherwise first fail (it did:
dd29c9345 made them org-only and no host image built after it)."""

import subprocess
import sys

from tools.fleet.hostsvc import smoke


def test_the_image_smoke_check_passes_against_the_real_session_app(capsys):
    assert smoke.main() == 0, capsys.readouterr().err


def test_a_host_takes_in_a_members_row_without_the_dashboards_packages():
    """Its image has no yaml, which the plugins' declarations need."""
    said = subprocess.run([sys.executable, "-c", """
import sys, tempfile
sys.modules["yaml"] = None
from tools.fleet.hostsvc import smoke
with tempfile.TemporaryDirectory() as tmp:
    print(smoke.takes_from_a_member(tmp))
"""], capture_output=True, text=True)
    assert said.stdout.split() == ["1"], said.stderr
