"""Start the real dashboard for a test that is not about its first set-up.

Nobody has set up a dashboard on a test's empty stores, so one started with
plain uvicorn answers only its code page (tools/dashboard/first_setup.py).
conftest.py switches that off in the test process; a server a test starts is
a process of its own, and is started by this instead, with uvicorn's options:

    python3 -m tools.dashboard.tests.serve_unguarded --fd 7
"""

import sys

import uvicorn

from tools.dashboard import first_setup

if __name__ == "__main__":
    first_setup.active = False
    uvicorn.main(["tools.dashboard.server:app", *sys.argv[1:]])
