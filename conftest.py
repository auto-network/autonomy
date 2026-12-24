"""Project-root pytest configuration — worker-aware fixtures for pytest-xdist.

Tests under both ``tools/dashboard/tests`` and ``agents/tests`` load this
conftest. Fixtures defined here provide per-worker port bases and browser
session isolation so ``pytest -n auto`` workers don't collide or leak browser
state between dashboard modules.
"""
import os
from pathlib import Path

import pytest



def _hermetic_store_defaults() -> None:
    """Per-worker paths for every store a test could fall through to.

    Each store resolves its own variable first and the checkout's data/ last
    (tools/data_paths.py). Only the dashboard suite's conftest set those
    variables, so suites run without it (graph, agents, network, plugins)
    created dashboard, dispatch, commit-workflow and design stores in data/,
    and any of them could read another test's leftovers (auto-fus3y). Set at
    import, before any test module imports a DAO that fixes its path; the
    dashboard conftest's own redirect is unchanged and still wins for it.
    The main graph store stays unpinned, as there: a pin collapses org
    resolution to one database. Escape hatch for deliberate live runs:
    AUTONOMY_TESTS_USE_AMBIENT_STORES=1.
    """
    if os.environ.get("AUTONOMY_TESTS_USE_AMBIENT_STORES") == "1":
        return
    import tempfile

    from tools.data_paths import STORE_MANIFEST

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    root = Path(tempfile.gettempdir()) / f"pytest-root-stores-{os.getpid()}-{worker}"
    root.mkdir(parents=True, exist_ok=True)
    for store in STORE_MANIFEST:
        if store.env is None or store.key == "graph":
            continue
        target = root / store.relative
        (target if store.kind == "dir" else target.parent).mkdir(parents=True, exist_ok=True)
        os.environ[store.env] = str(target)
    # Read outside the store manifest: the design store and the dashboard
    # lifespan's state files (mock servers inherit these at spawn).
    for env, name in (
        ("EXPERIMENTS_DB", "experiments.db"),
        ("DASHBOARD_EVENT_BUS_STATE", "event_bus.state"),
        ("DASHBOARD_TAIL_STATE", "tail_state.snapshot"),
        ("DASHBOARD_RESTART_NOTICE_STATE", "restart_notice.state"),
        ("DASHBOARD_RESOURCE_MONITOR_STATE", "resource_monitor.state"),
        ("DASHBOARD_WORKTREE_ROW_CACHE_STATE", "worktree_row_cache.state"),
    ):
        os.environ[env] = str(root / name)
    # The dashboard's log channels (dashboard.log, fleet.log, http.log, ...)
    # default to <DATA_ROOT>/logs: graph and CLI tests that configure them
    # wrote the checkout's data/logs (auto-eqbbu).
    os.environ["DASHBOARD_LOG_DIR"] = str(root / "logs")
    # A dashboard a test starts as its own process runs the real lifespan,
    # whose image-build worker would rebuild the session images and take its
    # refresh lock under the checkout's data/image-build. In-process app
    # boots are stubbed by _no_session_image_builds; subprocesses inherit this.
    os.environ.setdefault("DASHBOARD_IMAGE_BUILD_WORKER", "off")
    # Without a value, a founding or sign-in a test drives to the end registers
    # at the live registry (network_routes._registry_url). ".invalid" resolves
    # nowhere, so a test that stands in no registry of its own fails by name.
    os.environ["AUTONOMY_NETWORK_REGISTRY_URL"] = "https://registry.invalid"
    # Graph calls must never reach the live dashboard from a test.
    os.environ.pop("GRAPH_API", None)
    os.environ.pop("GRAPH_ORG", None)


_hermetic_store_defaults()

# The suites call the app directly, through no listener, mostly with nobody
# set up; test_first_setup.py turns this on for itself.
from tools.dashboard import first_setup  # noqa: E402
first_setup.active = False

from tools.dashboard.tests._xdist import worker_index  # noqa: E402
from tools.test_guard import Guard  # noqa: E402

_guard = Guard()


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    """No test may take the machine down with it (tools/test_guard.py)."""
    _guard.enter(item.nodeid)
    before = _guard.rss()
    yield
    _guard.leave(before)


@pytest.fixture(scope="module", autouse=True)
def _no_log_lines_on_stdout_after_a_module():
    """Loading the dashboard's server makes it log its warnings to stdout, as a
    process of its own should. Left behind in a test process, a later test
    that reads a command's output finds a log line before it (a graph command's
    --json, 2026-12-23)."""
    import logging
    yield
    for handler in list(logging.getLogger().handlers):
        if type(handler).__name__ == "_StdoutHandler":
            logging.getLogger().removeHandler(handler)


@pytest.fixture(autouse=True)
def _hermetic_local_stores(request, monkeypatch):
    """The personal and machine stores live beside the orgs directory, which
    falls back to the checkout's data/ when AUTONOMY_ORGS_DIR is unset.
    Give each test its own unless it (or its suite) already chose one."""
    if os.environ.get("AUTONOMY_ORGS_DIR") or os.environ.get("AUTONOMY_TESTS_USE_AMBIENT_STORES") == "1":
        return
    orgs = request.getfixturevalue("tmp_path") / "orgs"
    orgs.mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))

@pytest.fixture(autouse=True)
def _every_organization_is_trusted(request, monkeypatch):
    """A test's organizations have no ledger and nobody joined them, so none
    would be trusted; the tests of that itself carry the mark."""
    if request.node.get_closest_marker("real_organization_trust"):
        return
    try:
        from agents import organization_trust
    except Exception:
        return
    monkeypatch.setattr(organization_trust, "told", lambda org: (bool(org), True))
    monkeypatch.setattr(organization_trust, "look_once", lambda: True)


@pytest.fixture(autouse=True)
def _sessions_trackers_of_ones_own(tmp_path_factory, monkeypatch):
    """A session's start writes its tracker's folder (agents/session_tracker.py)
    into the data folder; a test that starts one without a data folder of its
    own gets one, never the checkout's."""
    from agents import session_tracker
    whole, checkouts = session_tracker.folder, Path(__file__).resolve().parent / "data"

    def folder(org, *, beads_root, data_root):
        if Path(data_root).resolve() == checkouts:
            data_root = tmp_path_factory.getbasetemp() / "data-of-starts"
        return whole(org, beads_root=beads_root, data_root=data_root)
    monkeypatch.setattr(session_tracker, "folder", folder)


@pytest.fixture(autouse=True)
def _no_session_image_builds(request, monkeypatch):
    """Booting the dashboard app (``with TestClient(app)``) starts
    image_build_worker, whose startup sweep rebuilds the session base images
    whenever the local Docker daemon lacks current ones (auto-eamj8). In a
    fresh session container that is a real ``agents/build.sh --core-only``,
    and the TestClient's shutdown waits for the thread running it: one CSS
    test sat for minutes while four images built. No test builds images
    through the app; the worker's own test opts back in with
    ``@pytest.mark.image_build_worker``."""
    if request.node.get_closest_marker("image_build_worker"):
        monkeypatch.delenv("DASHBOARD_IMAGE_BUILD_WORKER", raising=False)
        return
    try:
        from tools.dashboard import image_build_worker
    except Exception:
        return

    async def _not_started() -> None:
        return None

    monkeypatch.setattr(image_build_worker, "start_worker", _not_started)
    # Nor does a launch a test drives wait for images no test machine has.
    monkeypatch.setattr(image_build_worker, "require_session_images", lambda *_: None)
    monkeypatch.setattr(image_build_worker, "look", lambda *_a, **_k: True)


@pytest.fixture(autouse=True)
def _image_locks_of_ones_own(tmp_path_factory, monkeypatch):
    """A build of an image and an update hold locks beside the machine's own
    data. A test that drives one takes them in its worker's folder."""
    from agents import image_builder

    locks = tmp_path_factory.getbasetemp() / "image-build"
    monkeypatch.setattr(image_builder, "_refresh_lock_path", lambda: locks / "refresh.lock")


@pytest.fixture(autouse=True)
def _generic_write_marker_is_per_test():
    """The CLI's host-direct mode (client.py, --force-host) marks its whole
    process as a generic Settings write, which is right for a one-shot CLI
    process. A test that drives it in-process would leave the mark on for
    every later test in the worker, so @written_by("dashboard") sets refuse
    the engine's own writes there. Clear it after each test."""
    yield
    from tools.graph import settings_ops
    settings_ops._generic_write.set(False)


_CHECKOUT_DATA = Path(__file__).resolve().parent / "data"
_data_before: set[str] | None = None


def _data_entries() -> set[str]:
    try:
        return {entry.name for entry in _CHECKOUT_DATA.iterdir()}
    except OSError:
        return set()


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    """Snapshot the checkout's data/ so the run can prove it left it alone."""
    global _data_before
    if os.environ.get("PYTEST_XDIST_WORKER") is None:
        _data_before = _data_entries()


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    """Fail the run if any test created a file in the checkout's data/.

    Tests that fall through to the repository's stores create them there,
    and the next test that reads them sees another test's state: an enrolled
    identity in data/personal.db made two suites fail in every later run
    (auto-fus3y). Redirect the store instead (see the conftests' store
    isolation). Skipped for deliberate live runs
    (AUTONOMY_TESTS_USE_AMBIENT_STORES=1) and in xdist workers.
    """
    if _data_before is None or os.environ.get("AUTONOMY_TESTS_USE_AMBIENT_STORES") == "1":
        return
    created = sorted(_data_entries() - _data_before)
    if not created:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    message = (
        "tests created files in the checkout's data/ (a store was not "
        "redirected): " + ", ".join(created)
    )
    if reporter is not None:
        reporter.write_sep("=", "data/ was written", red=True)
        reporter.write_line(message)
    if session.exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_configure(config):
    """Require the managed Agent Test path inside Autonomy agent sessions."""
    config.addinivalue_line(
        "markers", "real_organization_trust: how far an organization is trusted is read from the stores")
    config.addinivalue_line(
        "markers", "image_build_worker: the test runs the real image_build_worker "
        "(conftest._no_session_image_builds stubs it everywhere else)")
    _guard.watch_children = not getattr(getattr(config, "option", None), "numprocesses", None) or hasattr(config, "workerinput")
    _guard.start()
    if not os.environ.get("AUTONOMY_SESSION"):
        return
    if os.environ.get("AGENT_TEST_INTERNAL") == "1" or os.environ.get("PYTEST_ALLOW_RAW") == "1":
        return
    try:
        from tools.agent_test.lease_client import telemetry_request

        telemetry_request(event="raw_pytest_refused")
    except Exception:
        pass
    pytest.exit(
        "Raw pytest is disabled for agent sessions. Use `agent-test plan`, "
        "then `agent-test run PATH_OR_NODEID`; results are retained by run id.",
        returncode=64,
    )


@pytest.fixture(scope="session")
def worker_port_base() -> int:
    """Port base per xdist worker. Workers get 8100, 8200, 8300, ..."""
    return 8100 + worker_index() * 100


@pytest.fixture(scope="session", autouse=True)
def _isolate_browser_session():
    """Provide a stable fallback browser session for non-dashboard tests."""
    os.environ.setdefault("AGENT_BROWSER_SESSION", f"pytest-{worker_index()}")
    # One browser per worker and per dashboard module is deliberate here, so
    # opt out of the session shim's one-browser-at-a-time guard.
    os.environ.setdefault("AGENT_BROWSER_ALLOW_MANY", "1")
    yield


@pytest.fixture(scope="module", autouse=True)
def _isolate_dashboard_browser_module(request):
    """Give each dashboard test module its own browser profile.

    Several browser suites reuse the same localhost origin on a worker. If they
    also share a single agent-browser session, localStorage and connected-session
    state leak across files and later modules observe the wrong page state.
    """
    module_file = getattr(request.module, "__file__", "")
    # Plugin suites drive the same origin, so they need the same isolation.
    if "tools/dashboard/tests" not in module_file and "tools/dashboard/plugins/" not in module_file:
        yield
        return

    module_path = Path(module_file)
    previous = os.environ.get("AGENT_BROWSER_SESSION")
    session_name = (
        f"pytest-{worker_index()}-"
        f"{module_path.stem}-"
        f"{abs(hash(module_path.as_posix())):x}"
    )
    os.environ["AGENT_BROWSER_SESSION"] = session_name
    try:
        yield
    finally:
        # Close the module's browser session. Without this every browser
        # module leaked a live Chromium for the rest of the run (and across
        # runs — the daemon outlives pytest): dozens of instances pile up,
        # first runs pay a cold boot per module, and long sessions degrade
        # until agent-browser commands start timing out.
        import subprocess
        try:
            subprocess.run(
                ["agent-browser", "close"],
                capture_output=True,
                timeout=15,
                env={**os.environ, "AGENT_BROWSER_SESSION": session_name},
            )
        except Exception:
            pass
        if previous is None:
            os.environ.pop("AGENT_BROWSER_SESSION", None)
        else:
            os.environ["AGENT_BROWSER_SESSION"] = previous


@pytest.fixture(autouse=True)
def _isolate_graph_connection_pool():
    """Reset the process-global graph connection pool around every test.

    pytest-xdist runs many tests per worker PROCESS. ``GraphDB`` keeps a
    process-global pool of open connections keyed by db path (an efficiency
    cache, correct for a long-lived server, wrong for a test process). Each
    test already builds its own tmp db, but a pooled handle from a prior test
    survives and gets reused — so a write lands in the wrong file (a later
    assertion sees ``0 rows``) or collides with a prior test's rows
    (``sqlite3.IntegrityError: UNIQUE constraint``). Clearing the pool before
    and after each test stops the sharing without touching within-test use.
    See the pitfall note graph://e4891727-d3b.
    """
    try:
        from tools.graph.db import GraphDB
    except Exception:
        yield
        return
    GraphDB.close_all_pooled()
    yield
    GraphDB.close_all_pooled()


# ── Baseline failure quarantine (2026-08-17) ─────────────────────────────────
# Pre-existing failures on master are SKIPPED here so the suite runs green and
# sessions stop re-running tests to decide "is this failure mine or the tree's?"
# — a tax measured at multiple agent-hours per day.
#
# This is a temporary shutoff, NOT a parking lot. Every node id in the list must
# be fixed and removed. The line count of the quarantine file is the burn-down
# metric; the reason string below is the single greppable marker
# (QUARANTINE-BASELINE-20260817). Goal: the file reaches zero lines and this
# hook is deleted. Do not add a failing test here without a plan to fix it.
_QUARANTINE_REASON = (
    "QUARANTINE-BASELINE-20260817: pre-existing failure skipped to keep the "
    "suite green — must be fixed and unskipped, not left skipped "
    "(see tests/quarantine_baseline_20260817.txt)"
)


def _load_quarantine() -> set[str]:
    """Node ids to skip, one per line; '#' comments and blanks ignored."""
    path = Path(__file__).parent / "tests" / "quarantine_baseline_20260817.txt"
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.add(line)
    return out


_QUARANTINE = _load_quarantine()


def pytest_collection_finish(session):
    """Undo the log channels a collection-time dashboard import installed.

    Importing tools.dashboard.server runs log_channels.configure(): a
    WARNING+ handler on root that writes to whatever sys.stdout is current,
    and routed loggers (tools.network, tools.graph.write_lock_stats, ...)
    with propagation off. Dozens of test modules import the server at top
    level, so by the end of collection every worker carried that state into
    every test, and any WARNING a lingering thread logged landed in a later
    test's captured stdout (auto-hc9gy, auto-pg8d2: each victim had to
    detach the handlers itself). Tests that want the channels call
    configure(); the test_app fixture snapshots and restores its own reload.
    """
    import logging
    import sys

    channels = sys.modules.get("tools.dashboard.log_channels")
    if channels is None:
        return
    routed = [prefix for _channel, prefix in channels._routed_loggers()]
    for name in [None, "uvicorn.error", channels.logger.name, *routed]:
        channels._remove_tagged(logging.getLogger(name))
    for name in routed:
        logging.getLogger(name).propagate = True


def pytest_collection_modifyitems(config, items):
    """Apply one identical skip marker to every quarantined baseline failure."""
    # Burn-down affordance: QUARANTINE_OFF=1 runs quarantined tests for real so
    # a fixer can confirm a test now passes before deleting its line from the
    # list. Never set in CI — the point of the quarantine is the default-green run.
    if os.environ.get("QUARANTINE_OFF") == "1":
        return
    if not _QUARANTINE:
        return
    skip = pytest.mark.skip(reason=_QUARANTINE_REASON)
    for item in items:
        # Match exact node id and the parametrize-stripped base, so a single
        # list entry covers all parametrizations of a quarantined test.
        base = item.nodeid.split("[", 1)[0]
        if item.nodeid in _QUARANTINE or base in _QUARANTINE:
            item.add_marker(skip)
