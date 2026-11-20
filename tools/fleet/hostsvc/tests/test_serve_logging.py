"""auto-byylv: on SJC-3 (2026-11-20) 'serving organization' never printed.
It is an info line, and serve configured no logging, so only warnings
reached the container's log. This runs serve in a fresh process, as the
container does, with no handlers inherited from the test runner."""

import subprocess
import sys

SCRIPT = r"""
import sys, types
from tools.fleet.hostsvc import __main__ as main, identity, org_serving

real_ensure = identity.ensure
identity.ensure = lambda directory=None: real_ensure(sys.argv[1])
main.subprocess = types.SimpleNamespace(
    run=lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr=""))

async def serving(life, host):
    # What HostOrgServing._launch logs for an armed organization.
    org_serving.logger.info("hostsvc: serving organization %s", "org-under-test")
    return 0

main.serve_organizations = serving

class Life:
    def status(self):
        return []

sys.exit(main.serve(Life()))
"""


def test_serve_prints_the_info_lines_of_an_armed_organization(tmp_path):
    done = subprocess.run([sys.executable, "-c", SCRIPT, str(tmp_path / "identity")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "hostsvc: serving organization org-under-test" in done.stderr, done.stderr[-2000:]
