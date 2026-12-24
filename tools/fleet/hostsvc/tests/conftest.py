import pytest

"""Host-service tests import the dashboard's server (D3's real relay receiver
in test_relay), whose import configures log files and whose paths write run
directories: point them at per-worker temporary directories, as the
dashboard's own tests do (tools/dashboard/tests/conftest.py)."""

import os
import tempfile
from pathlib import Path


def _isolate_repo_data_writes():
    worker = os.environ.get("PYTEST_XDIST_WORKER", "master")
    for env, name in (("DASHBOARD_TRACE_DIR", "session-traces"),
                      ("DASHBOARD_AGENT_RUNS_DIR", "agent-runs"),
                      ("DASHBOARD_LOG_DIR", "logs")):
        if os.environ.get(env):
            continue
        tmp = Path(tempfile.gettempdir()) / f"pytest-hostsvc-{name}-{os.getpid()}-{worker}"
        tmp.mkdir(parents=True, exist_ok=True)
        os.environ[env] = str(tmp)


_isolate_repo_data_writes()


@pytest.fixture(autouse=True)
def copies_lie_in_tmp_path(request, monkeypatch):
    """A repository is a copy of ours by its place (workspace_manager.REPOS_DIR);
    here that is the test's own folder."""
    if "tmp_path" in request.fixturenames:
        from agents import workspace_manager

        monkeypatch.setattr(workspace_manager, "REPOS_DIR", request.getfixturevalue("tmp_path"))
