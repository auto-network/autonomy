"""Start the real dashboard for a test that is not about its first set-up.

Nobody has set up a dashboard on a test's empty stores, so one started with
plain uvicorn answers only its code page (tools/dashboard/first_setup.py).
conftest.py switches that off in the test process; a server a test starts is
a process of its own, and is started by this instead, with uvicorn's options:

    python3 -m tools.dashboard.tests.serve_unguarded --fd 7

Nor does it run the browser broker, which works on the machine's own Docker:
it creates the network ``autonomy_leases`` where that is missing, and Chrome
drops every request it has not finished when a network interface appears. In a
fresh container that hit the page the test had just opened (auto-j58aw).
"""

import sys

import uvicorn

from tools.dashboard import first_setup
from tools.dashboard.plugins.browser.entrypoints import background


def prepare() -> None:
    first_setup.active = False
    background.tasks = list      # the loader looks it up when the server is imported


if __name__ == "__main__":
    prepare()
    uvicorn.main(["tools.dashboard.server:app", *sys.argv[1:]])
