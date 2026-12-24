collect_ignore = [
    # Manual-run mock-server bootstrap, not a test module. Its import
    # PERMANENTLY patches SessionMonitor._check_tmux for the worker
    # process, corrupting any module collected after it (seen as
    # test_liveness_sweep failing only in combined parallel runs).
    "test_server.py",
]

"""
Shared test fixtures for dashboard functional tests.

Provides:
- mock_tmux: patches _tmux_session_exists to return True for test sessions
- mock_jsonl: creates a JSONL file with realistic Claude session entries
- test_db: creates a dashboard.db with test sessions pointing to JSONL
- test_app: boots the dashboard app against test data
- test_client: httpx AsyncClient for API tests
- browser: agent-browser helper for UI tests
"""
import asyncio
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import pytest
import httpx

_ISOLATED_TEST_ENVS = (
    "AGENT_BROWSER_SESSION",
    "AUTONOMY_ORGS_DIR",
    "DASHBOARD_AGENT_RUNS_DIR",
    "DASHBOARD_DB",
    # The lifespan's state files: a teardown that deleted one of these
    # (instead of restoring it) sent every later server import on the worker
    # to the checkout's data/ (auto-fus3y).
    "DASHBOARD_EVENT_BUS_STATE",
    "DASHBOARD_TAIL_STATE",
    "DASHBOARD_RESTART_NOTICE_STATE",
    "DASHBOARD_RESOURCE_MONITOR_STATE",
    "DASHBOARD_WORKTREE_ROW_CACHE_STATE",
    "DASHBOARD_MOCK",
    "DASHBOARD_MOCK_EVENTS",
    "DISPATCH_DB",
    "GRAPH_API",
    "GRAPH_DB",
    "GRAPH_ORG",
)


@pytest.fixture(autouse=True)
def copies_lie_in_tmp_path(request, monkeypatch):
    """A repository is a copy of ours by its place (workspace_manager.REPOS_DIR);
    here that is the test's own folder, unless the test says otherwise."""
    if "tmp_path" in request.fixturenames:
        from agents import workspace_manager

        monkeypatch.setattr(workspace_manager, "REPOS_DIR", request.getfixturevalue("tmp_path"))


@pytest.fixture(autouse=True)
def _restore_process_wide_test_state():
    """The app's startup installs the real host-connection check into
    tmux_route (set_host_connected) and never undoes it, so every later test
    in the same worker saw a simulated host as disconnected (session parity,
    remote send/stop, remote sessions: failing on some runs only)."""
    from tools.dashboard import tmux_route

    from tools.dashboard import unlock_routes

    saved = (tmux_route._host_connected, tmux_route._host_unreachable_since)
    # human_auth_enrolled() caches its answer for a few seconds: a test that
    # enrolled an identity left later tests in the worker behind an enforced
    # gate (401 in test_startup_nonblocking and the settings event test).
    unlock_routes.bust_enforce_cache()
    yield
    tmux_route._host_connected, tmux_route._host_unreachable_since = saved
    unlock_routes.bust_enforce_cache()


@pytest.fixture(autouse=True)
def _isolate_restart_state(tmp_path, monkeypatch):
    """Per-test homes for the small hand-off state files the lifespan writes.

    ``_on_shutdown`` persists restart_notice.state / resource_monitor.state /
    worktree_row_cache.state under DATA_ROOT; with no redirect they landed in
    the repo checkout's data/, and the NEXT lifespan test in the same worker
    read the stale restart notice, emitted a ``server:restart`` completion
    (which is deliberately kept out of the replay buffer) and made
    seq != buffer_last_seq assertions flaky. Paths are read at server import,
    so fixtures that reload the server module pick these up.
    """
    import sys as _sys

    server = _sys.modules.get("tools.dashboard.server")
    for env, name, attr in (
        ("DASHBOARD_RESTART_NOTICE_STATE", "restart_notice.state",
         "RESTART_NOTICE_STATE_PATH"),
        ("DASHBOARD_RESOURCE_MONITOR_STATE", "resource_monitor.state",
         "RESOURCE_MONITOR_STATE_PATH"),
        ("DASHBOARD_WORKTREE_ROW_CACHE_STATE", "worktree_row_cache.state",
         "WORKTREE_ROW_CACHE_PATH"),
    ):
        # Always per test: the import-time default is per worker, and a
        # stale restart notice from an earlier test is what this prevents.
        monkeypatch.setenv(env, str(tmp_path / name))
        # A module that imported the server at collection time fixed these
        # paths BEFORE this fixture ran -- at the checkout's real data/. A
        # lifespan then consumed and unlinked the operator's own
        # restart_notice.state (test_volume_contract caught it, auto-pg8d2).
        # Repoint the already-imported module too.
        if server is not None and hasattr(server, attr):
            monkeypatch.setattr(server, attr, Path(os.environ[env]))
    # A lifespan startup REWRITES the dispatcher token, which on a host
    # running tests would rotate the running dispatcher's credential in the
    # real ramfs key cache (auto-es7ja): point it at this test's tmp_path.
    monkeypatch.setenv("AUTONOMY_DISPATCH_TOKEN_FILE", str(tmp_path / "dispatcher" / "token"))


@pytest.fixture(autouse=True)
def _restore_dashboard_env():
    """Restore common dashboard/graph env after each test.

    A number of dashboard suites still mutate ``os.environ`` directly instead
    of routing through ``monkeypatch``. Snapshot after higher-scope fixtures
    have set their test-local values, then restore after the test so later
    files on the same xdist worker do not inherit stray DB, mock, or browser
    settings.
    """
    snapshot = {key: os.environ.get(key) for key in _ISOLATED_TEST_ENVS}
    try:
        yield
    finally:
        store_env_changed = any(
            os.environ.get(key) != snapshot[key]
            for key in ("AUTONOMY_ORGS_DIR", "GRAPH_DB")
        )
        for key, value in snapshot.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if store_env_changed:
            # A test that re-pointed the graph stores leaves pooled
            # connections bound to ITS paths; the next test would read and
            # write through the stale pool instead of its own env.
            from tools.graph.db import GraphDB
            GraphDB.close_all_pooled()


# ── Read-only workspace auto-redirect ──────────────────────────────────
# Sub-session envs that mount /workspace/repo read-only still need DB
# fixtures that init_db() can open for write. Probe for write access and,
# on failure, redirect DISPATCH_DB/DASHBOARD_DB to a per-worker tmp copy.
# Writable envs short-circuit after the probe.
import os as _os
import shutil as _shutil
import tempfile as _tempfile
from pathlib import Path as _Path


def _dashboard_repo_root() -> _Path:
    """Return the checkout root, not the ``tools/`` package directory."""
    return _Path(__file__).resolve().parents[3]


def _configure_writable_dbs_if_readonly():
    repo = _dashboard_repo_root()
    data_dir = repo / "data"
    probe = data_dir / f".pytest-write-probe-{_os.getpid()}"
    try:
        probe.touch()
        probe.unlink()
        return
    except (OSError, PermissionError):
        pass
    worker = _os.environ.get("PYTEST_XDIST_WORKER", "master")
    tmp = _Path(_tempfile.gettempdir()) / f"pytest-dbs-{_os.getpid()}-{worker}"
    tmp.mkdir(parents=True, exist_ok=True)
    for name, env in (("dispatch.db", "DISPATCH_DB"),
                      ("dashboard.db", "DASHBOARD_DB")):
        src = data_dir / name
        dst = tmp / name
        if src.exists() and not dst.exists():
            _shutil.copy(src, dst)
        _os.environ.setdefault(env, str(dst))


_configure_writable_dbs_if_readonly()


# ── Hermetic stores (bead auto-5l5zt) ──────────────────────────────────
# The container's ambient env points GRAPH_API / GRAPH_DB / AUTONOMY_ORGS_DIR
# at the LIVE stores, so any test that touches a store without provisioning
# its own writes real data (the audit caught eager graph-source writes and
# ambient-store reads). Tests therefore get a hermetic per-worker data root
# for EVERY store in tools/data_paths.py::STORE_MANIFEST, and the
# refuse-real-data guard so a store this block ever misses fails loudly by
# name instead of silently touching the repo's data/.
#
# Org isolation is a real per-org TREE (AUTONOMY_ORGS_DIR), never a single
# pinned DB: pinning collapses org resolution to one database and makes
# every org-scope assertion pass regardless of the code under test (the
# manufactured-evidence tautology, methodology note 73bad14e).
#
# Escape hatch for deliberate live-integration runs only:
#   AUTONOMY_TESTS_USE_AMBIENT_STORES=1
def _configure_hermetic_stores():
    if _os.environ.get("AUTONOMY_TESTS_USE_AMBIENT_STORES") == "1":
        return
    from tools.data_paths import STORE_MANIFEST

    worker = _os.environ.get("PYTEST_XDIST_WORKER", "master")
    root = _Path(_tempfile.gettempdir()) / f"pytest-stores-{_os.getpid()}-{worker}"
    root.mkdir(parents=True, exist_ok=True)
    for store in STORE_MANIFEST:
        # The main graph store is deliberately NOT pinned: a GRAPH_DB pin
        # collapses explicit-org settings resolution (the manufactured-
        # evidence tautology, and under the fail-loud resolver every app
        # boot would conflict — the app's own bootstrap writes org rows).
        # Explicit-org ops route to the per-org tree; caller-scope
        # settings route to personal.db inside it; the few tests doing
        # general graph ops provide their own GRAPH_DB and are named
        # loudly by the refuse guard until they do.
        if store.key == "graph":
            continue
        if store.env is None:
            # The local stores (personal/machine) root beside the orgs dir
            # by design and are isolated BY AUTONOMY_ORGS_DIR; a per-worker
            # pin here would share one personal store across every test on
            # the worker.
            continue
        if _os.environ.get(store.env, "").startswith(str(root)):
            continue
        dst = root / store.relative
        if store.kind == "dir":
            dst.mkdir(parents=True, exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
        _os.environ[store.env] = str(dst)
    # The design store reads its own variable, outside the store manifest;
    # without this every app boot created data/experiments.db (auto-fus3y).
    if not _os.environ.get("EXPERIMENTS_DB", "").startswith(str(root)):
        _os.environ["EXPERIMENTS_DB"] = str(root / "experiments.db")
    # The API pointer routes graph writes to the live dashboard; tests never
    # want that (suites that test the HTTP contract boot their own app).
    _os.environ.pop("GRAPH_API", None)
    _os.environ.pop("GRAPH_ORG", None)
    # NOTE: AUTONOMY_REFUSE_REAL_DATA_FALLBACK is deliberately NOT set here.
    # A module-level (import-time) os.environ set is process-global and leaks
    # to graph tests that share this xdist worker — flipping graph's resolver
    # to fail-loud and breaking the ones that legitimately exercise the legacy
    # real-data fallback (RealDataFallbackRefused). It is set per dashboard
    # test instead by the ``_refuse_real_data_fallback`` autouse fixture below,
    # so the fail-loud contract applies to dashboard tests only and restores
    # after each. See tools/dashboard/tests/conftest.py::_refuse_real_data_fallback.


_configure_hermetic_stores()


# ── Default EventBus snapshot redirect ─────────────────────────────────
# Prevent any test that boots the server (TestClient lifespan or uvicorn
# subprocess) from reading or writing the real repo's data/event_bus.state.
# Per-fixture redirects (e.g. test_app, setup_env) override this with a
# tmp_path-scoped value where stricter isolation is needed.
def _set_default_event_bus_state_path():
    # All of the lifespan's state files, not only the EventBus snapshot:
    # mock servers that browser modules start once per module run before
    # the per-test _isolate_restart_state fixture, so they inherit only
    # these defaults, and wrote restart_notice.state and
    # resource_monitor.state into data/ at shutdown (auto-fus3y).
    worker = _os.environ.get("PYTEST_XDIST_WORKER", "master")
    tmp = _Path(_tempfile.gettempdir()) / f"pytest-event-bus-state-{_os.getpid()}-{worker}"
    tmp.mkdir(parents=True, exist_ok=True)
    for env, name in (
        ("DASHBOARD_EVENT_BUS_STATE", "event_bus.state"),
        ("DASHBOARD_TAIL_STATE", "tail_state.snapshot"),
        ("DASHBOARD_RESTART_NOTICE_STATE", "restart_notice.state"),
        ("DASHBOARD_RESOURCE_MONITOR_STATE", "resource_monitor.state"),
        ("DASHBOARD_WORKTREE_ROW_CACHE_STATE", "worktree_row_cache.state"),
    ):
        if not _os.environ.get(env):
            _os.environ[env] = str(tmp / name)


_set_default_event_bus_state_path()


@pytest.fixture(autouse=True)
def _refuse_real_data_fallback(monkeypatch):
    """Dashboard tests must never fall through to the operator's real graph
    data — resolution should raise rather than read data/graph.db. Set that
    fail-loud flag PER TEST via monkeypatch (auto-restored) instead of a
    process-global os.environ set: the latter leaks to graph tests that share
    this xdist worker (or a serial run) and breaks the ones that legitimately
    exercise the legacy real-data fallback. Applies only under this conftest
    (dashboard tests), so graph tests on the same worker are unaffected.
    """
    monkeypatch.setenv("AUTONOMY_REFUSE_REAL_DATA_FALLBACK", "1")


@pytest.fixture(autouse=True)
def _idle_browser_broker_reconciler(monkeypatch):
    """Every app boot activated the browser plugin's lease reconciler, which
    shells out to the real ``docker`` CLI (network inspect/create, container
    list) — about half of each TestClient boot, and it created a real
    ``autonomy_leases`` network on the test machine. No test here exercises
    the reconciler (its own tests live in plugins/browser/tests), so it idles
    the way it already does under DASHBOARD_MOCK."""
    try:
        from tools.dashboard.plugins.browser import reconciler
    except Exception:
        return

    async def _idle():
        await asyncio.Event().wait()

    monkeypatch.setattr(reconciler, "run_forever", _idle)


@pytest.fixture(autouse=True)
def _isolate_schema_registry_global():
    """Snapshot + restore the process-global schema registry around every
    dashboard test.

    ``tools.graph.schemas.registry.SCHEMAS`` / ``UPCONVERTERS`` are mutable
    module-level dicts. Tests that register permissive/stub schemas (directly
    or by importing a plugin's actions module) mutate them in place; without
    cleanup the extra registrations leak to later tests on the same xdist
    worker, which then resolve the wrong validator and fail in a shifting,
    hard-to-reproduce way (e.g. coordinator_board dispatch after a mediator
    test). Restoring here means no dashboard test can leave the registry
    dirty for the next one — including tests in other packages that only
    isolate the registry for themselves.
    """
    from tools.graph.schemas import registry as _reg
    schemas_snap = dict(_reg.SCHEMAS)
    upcon_snap = dict(_reg.UPCONVERTERS)
    try:
        yield
    finally:
        _reg.SCHEMAS.clear()
        _reg.SCHEMAS.update(schemas_snap)
        _reg.UPCONVERTERS.clear()
        _reg.UPCONVERTERS.update(upcon_snap)


@pytest.fixture(autouse=True)
def _isolate_action_registry_global():
    """Snapshot + restore the process-global settings-mediator action registry
    around every dashboard test.

    ``settings_mediator.loop._HANDLERS`` is a module-level dict populated once,
    at import time, by ``@register_action_decorator`` on the action modules
    (surface_actions, notifications_actions, crosstalk/worktree directives, …).
    Several suites call ``settings_mediator.clear_registry()`` in an autouse
    fixture to get a clean registry for their own test, and clear it AGAIN at
    teardown without restoring — which empties ``_HANDLERS`` for good, because
    the decorators do not re-run on an already-imported module. A later test
    that needs a registered handler (e.g. ``test_worktree_directives`` asserting
    the rebase handler is registered) then sees an empty registry and fails in
    a shifting, order-dependent way. Snapshotting here (before those per-file
    fixtures clear) and restoring after means no dashboard test can leave the
    registry empty for the next one, mirroring _isolate_schema_registry_global.
    """
    from tools.dashboard.settings_mediator.loop import _HANDLERS
    snap = {k: list(v) for k, v in _HANDLERS.items()}
    try:
        yield
    finally:
        _HANDLERS.clear()
        _HANDLERS.update({k: list(v) for k, v in snap.items()})


@pytest.fixture(autouse=True)
def _contain_shared_db_reload_leak():
    """Undo cross-test contamination from fixtures that ``importlib.reload``
    the shared ``dashboard_db`` / ``dispatch_db`` singletons to inject a test
    DB path.

    Both modules resolve their DB path at IMPORT time
    (``dashboard_db._DB_PATH = resolve_store("dashboard")``;
    ``dispatch_db.DB_PATH = Path(os.environ["DISPATCH_DB"] ...)``), so tests
    reload them after setting the env to repoint at a tmp DB. Many such
    fixtures pop the env on teardown but never reload the module back, leaving
    the process-global singleton resolved to a now-deleted tmp path. Under
    ``-n 8 --dist loadfile`` that poisons every later test on the same worker
    (they read the stale path and fail) — a shifting, hard-to-reproduce set of
    failures. After each test, if a module's cached path no longer matches what
    the current environment resolves to, reload it back to a clean baseline.

    A test can also open a database of its own (``init_db(tmp_path / ...)``)
    and leave it open with the path unchanged; every later test on the worker
    then reads that test's sessions. What was open before the test is open
    again after it. A database a module's fixture opened stays: it was open
    before.
    """
    import sys as _sys
    _was = getattr(_sys.modules.get("tools.dashboard.dao.dashboard_db"), "_active_path", None)
    yield
    import importlib
    try:
        from tools.data_paths import resolve_store
        from tools.dashboard.dao import dashboard_db as _ddb
        if _ddb._active_path not in (None, _was, _ddb._DB_PATH):
            if _ddb._conn is not None:
                _ddb._conn.close()
            _ddb._conn = _ddb._conn_owner = _ddb._active_path = None    # opened again when it is next asked for
            if _was is not None and _was.exists():
                _ddb.init_db(_was)
        if getattr(_ddb, "_DB_PATH", None) != resolve_store("dashboard"):
            importlib.reload(_ddb)
    except Exception:
        pass
    try:
        from agents import dispatch_db as _disp
        expected = _Path(
            _os.environ.get("DISPATCH_DB", str(_disp.REPO_ROOT / "data" / "dispatch.db"))
        )
        if getattr(_disp, "DB_PATH", None) != expected:
            importlib.reload(_disp)
    except Exception:
        pass


# ── Per-worker agent-browser session fallback ──────────────────────────
# The ROOT conftest.py gives each dashboard test module its own browser
# session (pytest-<worker>-<module>-<hash>) via a module-scoped autouse
# fixture and closes it at module teardown. This import-time default only
# covers the gaps outside any module fixture — collection-time helpers,
# pytest_sessionfinish, and non-dashboard tests — so stray agent-browser
# calls never land on the operator's default daemon session. Subprocess
# calls inherit os.environ, so both layers cover every helper
# (l2b_harness, per-file ab()/ab_raw() wrappers, BrowserHelper).
def _isolate_agent_browser_session():
    # agent-browser installs under nvm's node bin, which non-login shells
    # do not have on PATH — a run launched outside a login shell then
    # errors EVERY browser class at fixture time with FileNotFoundError
    # (measured: 79 of 83 errors in one host run). Wire it up here so
    # the suite works the same from any shell.
    import shutil as _shutil, glob as _glob
    if _shutil.which("agent-browser") is None:
        for _cand in sorted(_glob.glob(
                _os.path.expanduser("~/.nvm/versions/node/*/bin"))):
            if (_os.path.exists(_os.path.join(_cand, "agent-browser"))):
                _os.environ["PATH"] = _cand + _os.pathsep + _os.environ["PATH"]
                break
    if _os.environ.get("AGENT_BROWSER_SESSION"):
        return
    worker = _os.environ.get("PYTEST_XDIST_WORKER", "master")
    _os.environ["AGENT_BROWSER_SESSION"] = f"pytest-{_os.getpid()}-{worker}"
    # Test-session daemons must not outlive the run by the default hour:
    # a day of suite runs accumulated 77 idle daemons (auto-s3him's
    # measured leak), and each consecutive run degraded under the pile —
    # the "late-file load" failures' substrate. Two minutes covers any
    # legitimate between-command gap in a test.
    _os.environ.setdefault("AGENT_BROWSER_IDLE_TIMEOUT_MS", "120000")
    # Parallel per-module browsers are the design; the session shim's guard
    # would otherwise refuse the second module's `open`.
    _os.environ.setdefault("AGENT_BROWSER_ALLOW_MANY", "1")


_isolate_agent_browser_session()


def pytest_sessionfinish(session, exitstatus):
    """Reap this worker's browser daemon at exit (auto-s3him).

    The idle timeout above is the backstop for sessions test code names
    itself; this closes the worker's own session deterministically so
    back-to-back runs start clean instead of inheriting daemons.
    """
    name = _os.environ.get("AGENT_BROWSER_SESSION", "")
    if not name.startswith("pytest-"):
        return
    import subprocess
    try:
        subprocess.run(["agent-browser", "close", "--session", name],
                       capture_output=True, timeout=15)
    except Exception:
        pass  # reaping is best-effort; the idle timeout finishes the job


# ── Repo-data write redirects ──────────────────────────────────────────
# session_trace.py appends launch-phase JSONL under data/session-traces and
# the launch path creates run dirs under data/agent-runs by default; tests
# exercising create/lifecycle would litter the real repo. Point both at
# per-worker tmp dirs (uvicorn subprocesses inherit them). Individual
# fixtures still override DASHBOARD_AGENT_RUNS_DIR where they need to
# assert on run-dir contents.
def _isolate_repo_data_writes():
    worker = _os.environ.get("PYTEST_XDIST_WORKER", "master")
    for env, name in (
        ("DASHBOARD_TRACE_DIR", "session-traces"),
        ("DASHBOARD_AGENT_RUNS_DIR", "agent-runs"),
        # log_channels.configure() runs at server import and would otherwise
        # create data/logs/*.log in the repo checkout.
        ("DASHBOARD_LOG_DIR", "logs"),
    ):
        if _os.environ.get(env):
            continue
        tmp = _Path(_tempfile.gettempdir()) / f"pytest-{name}-{_os.getpid()}-{worker}"
        tmp.mkdir(parents=True, exist_ok=True)
        _os.environ[env] = str(tmp)


_isolate_repo_data_writes()

# The app lifespan (every TestClient(app) in the suite) starts the process's
# perf telemetry: a stack sampler, a telemetry thread, a :9464 metrics
# listener and a gc.callbacks hook, once and for the life of the process.
# In a test worker they outlived the module that started them, logged
# SLOW-GC lines into later tests' captured output, and fed the gc queue
# test_perf_telemetry asserts on. Tests drive perf_telemetry directly; an
# explicit DASHBOARD_PERF_TELEMETRY in the environment still wins.
_os.environ.setdefault("DASHBOARD_PERF_TELEMETRY", "off")


def pytest_sessionfinish(session, exitstatus):
    """Close this worker's namespaced browser session so Chromium
    instances do not accumulate across pytest runs."""
    name = _os.environ.get("AGENT_BROWSER_SESSION", "")
    if name.startswith("pytest-"):
        subprocess.run(["agent-browser", "close"], capture_output=True, timeout=10)


# ── JSONL Fixture ──────────────────────────────────────────────────────

MOCK_ENTRIES = [
    {
        "type": "human",
        "message": {
            "role": "user",
            "content": [{"type": "text", "text": "Hello, can you help me with the session cards?"}]
        },
        "timestamp": "2026-03-24T12:00:00Z"
    },
    {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Sure! Let me look at the session card code."},
                {
                    "type": "tool_use",
                    "id": "tu_001",
                    "name": "Read",
                    "input": {"file_path": "/workspace/repo/tools/dashboard/templates/pages/sessions.html"}
                }
            ]
        },
        "timestamp": "2026-03-24T12:00:05Z"
    },
    {
        "type": "human",
        "message": {
            "role": "user",
            "content": [{
                "type": "tool_result",
                "tool_use_id": "tu_001",
                "content": "<!-- sessions template -->\n<div x-data=\"sessionsPage()\">\n  <h2>Active Sessions</h2>\n</div>"
            }]
        },
        "timestamp": "2026-03-24T12:00:06Z"
    },
    {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "I can see the sessions template. The cards use Alpine.js with the sessionsPage() component."}]
        },
        "timestamp": "2026-03-24T12:00:10Z"
    },
]

MOCK_SESSIONS = [
    {
        "tmux_name": "auto-test-designer",
        "type": "container",
        "project": "autonomy",
        "label": "Test Designer — card redesign",
        "role": "designer",
        "last_message": "Sure! Let me look at the session card code.",
        "entry_count": 4,
        "context_tokens": 250000,
    },
    {
        "tmux_name": "auto-test-validator",
        "type": "container",
        "project": "autonomy",
        "label": "Test Validator",
        "role": "reviewer",
        "last_message": "auto-f4p4 validated PASS. All 8 gaps verified.",
        "entry_count": 200,
        "context_tokens": 100000,
    },
    {
        "tmux_name": "auto-test-coordinator",
        "type": "container",
        "project": "autonomy",
        "label": "Session Coordinator",
        "role": "coordinator",
        "last_message": "Fleet status: 4 active sessions, all working.",
        "entry_count": 1500,
        "context_tokens": 300000,
    },
    {
        "tmux_name": "host-test-host",
        "type": "host",
        "project": "autonomy",
        "label": "Host: merge recovery",
        "role": "",
        "last_message": "Dolt server restarted.",
        "entry_count": 50,
        "context_tokens": 30000,
    },
    {
        "tmux_name": "chatwith-should-be-hidden",
        "type": "container",
        "project": "autonomy",
        "label": "",
        "role": "",
        "last_message": "orphan chatwith session",
        "entry_count": 5,
        "context_tokens": 10000,
    },
]


@pytest.fixture
def mock_jsonl(tmp_path):
    """Create a JSONL file with realistic Claude session entries."""
    jsonl_path = tmp_path / "sessions" / "test-uuid" / "test.jsonl"
    jsonl_path.parent.mkdir(parents=True)
    with open(jsonl_path, "w") as f:
        for entry in MOCK_ENTRIES:
            f.write(json.dumps(entry) + "\n")
    return str(jsonl_path)


@pytest.fixture
def test_db(tmp_path, mock_jsonl):
    """Create a dashboard.db with test sessions."""
    db_path = tmp_path / "dashboard.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""CREATE TABLE IF NOT EXISTS tmux_sessions (
        tmux_name TEXT PRIMARY KEY, session_uuid TEXT, graph_source_id TEXT,
        type TEXT NOT NULL, project TEXT NOT NULL, jsonl_path TEXT,
        bead_id TEXT, created_at REAL NOT NULL, is_live INTEGER DEFAULT 1,
        file_offset INTEGER DEFAULT 0, last_activity REAL,
        last_message TEXT DEFAULT '', entry_count INTEGER DEFAULT 0,
        context_tokens INTEGER DEFAULT 0, label TEXT DEFAULT '',
        topics TEXT DEFAULT '[]', role TEXT DEFAULT '',
        nag_enabled INTEGER DEFAULT 0, nag_interval INTEGER DEFAULT 15,
        nag_message TEXT DEFAULT '', nag_last_sent REAL DEFAULT 0,
        dispatch_nag INTEGER DEFAULT 0,
        resolution_dir TEXT, session_uuids TEXT DEFAULT '[]',
        curr_jsonl_file TEXT
    )""")
    now = time.time()
    for s in MOCK_SESSIONS:
        jsonl = mock_jsonl if s["tmux_name"] == "auto-test-designer" else None
        conn.execute(
            """INSERT INTO tmux_sessions
            (tmux_name, type, project, created_at, is_live, last_message,
             entry_count, context_tokens, label, role, jsonl_path, session_uuid, last_activity)
            VALUES (?,?,?,?,1,?,?,?,?,?,?,?,?)""",
            (s["tmux_name"], s["type"], s["project"], now, s["last_message"],
             s["entry_count"], s["context_tokens"], s["label"], s["role"],
             jsonl, f"uuid-{s['tmux_name']}", now)
        )
    conn.commit()
    conn.close()
    return str(db_path)


@pytest.fixture
def mock_tmux():
    """Patch tmux session existence check so test sessions stay alive."""
    test_sessions = {s["tmux_name"] for s in MOCK_SESSIONS}

    def fake_check_tmux(name):
        return name in test_sessions

    with patch("tools.dashboard.session_monitor.SessionMonitor._check_tmux", staticmethod(fake_check_tmux)):
        yield


@pytest.fixture
def shipped_settings_orgs(test_app, monkeypatch):
    """Populate shipped-workspace Settings into the app's orgs/ dir.

    Dashboard API handlers that render the workspace registry read from
    ``autonomy.workspace#1`` + ``autonomy.org#1`` Settings; tests need
    those populated so ``load_workspaces`` returns the same registry the
    live dashboard shows.

    Depends on ``test_app`` deliberately: ``test_app`` sets
    ``AUTONOMY_ORGS_DIR`` to its own per-test empty orgs dir (to keep the
    sign-in gate fail-open), and if this fixture populated a DIFFERENT
    dir, ``test_app``'s later assignment would clobber it and the
    endpoint would read the empty dir — the whole registry coming back
    empty. Populating into the dir ``test_app`` already established means
    the app reads what we seed.
    """
    import os
    from pathlib import Path
    from tools.graph.db import GraphDB
    from agents.tests.conftest import (
        SHIPPED_PROJECTS_YAML,
        populate_workspaces_from_yaml,
    )

    orgs_dir = Path(os.environ["AUTONOMY_ORGS_DIR"])
    orgs_dir.mkdir(parents=True, exist_ok=True)
    GraphDB.close_all_pooled()
    monkeypatch.delenv("GRAPH_DB", raising=False)
    populate_workspaces_from_yaml(SHIPPED_PROJECTS_YAML, orgs_dir)
    GraphDB.close_all_pooled()
    try:
        yield orgs_dir
    finally:
        GraphDB.close_all_pooled()


@pytest.fixture
def test_app(test_db, mock_tmux, tmp_path):
    """Boot the dashboard app against test data with tmux mocked."""
    os.environ["DASHBOARD_DB"] = test_db
    # Redirect EventBus snapshot path so the TestClient lifespan never
    # reads or writes the real repo's data/event_bus.state.
    os.environ["DASHBOARD_EVENT_BUS_STATE"] = str(tmp_path / "event_bus.state")
    # Hermetic personal scope: the repo checkout carries the operator's real
    # data/orgs/personal.db, whose enrolled identity flips the sign-in gate
    # to enforcing and 401s every gated page these tests fetch. An empty
    # orgs dir keeps the gate in its unenrolled fail-open state; tests that
    # exercise the gate itself enroll their own identity into this dir.
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir(exist_ok=True)
    os.environ["AUTONOMY_ORGS_DIR"] = str(orgs_dir)
    # Reload DAO to pick up new DB path
    import importlib
    from tools.dashboard.dao import dashboard_db as db_mod
    importlib.reload(db_mod)
    # Must reload server after DAO to pick up new connection. Importing the
    # server runs log_channels.configure(), which installs root and routed
    # handlers (one writes WARNING+ to the current sys.stdout); restore the
    # logging state afterwards, or a later test in the same worker that
    # captures stdout reads log lines in its output (auto-hc9gy: the graph
    # harness --json tests under the broad xdist run).
    snapshot = _logging_snapshot()
    from tools.dashboard import server
    importlib.reload(server)
    # The lifespan REWRITES the dispatcher token: keep the live one in the
    # ramfs key cache out of reach (auto-pg8d2, auto-es7ja).
    os.environ["AUTONOMY_DISPATCH_TOKEN_FILE"] = str(tmp_path / "dispatcher" / "token")
    try:
        yield server.app
    finally:
        _logging_restore(snapshot)


def _logging_loggers():
    import logging
    from tools.dashboard import log_channels

    names = [None, "uvicorn.error", log_channels.logger.name]
    names += [prefix for _channel, prefix in log_channels._routed_loggers()]
    return [logging.getLogger(name) for name in dict.fromkeys(names)]


def _logging_snapshot():
    return [(lg, list(lg.handlers), lg.level, lg.propagate) for lg in _logging_loggers()]


def _logging_restore(snapshot):
    for lg, handlers, level, propagate in snapshot:
        for handler in list(lg.handlers):
            if handler not in handlers:
                lg.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
        for handler in handlers:
            if handler not in lg.handlers:
                lg.addHandler(handler)
        lg.setLevel(level)
        lg.propagate = propagate


@pytest.fixture(scope="module", autouse=True)
def _server_not_left_in_mock_mode():
    """Reload the server after a module that left it imported in mock mode.

    server.py binds its DAO and design functions from dao.mock when
    DASHBOARD_MOCK is set at import. Many modules set it, reload the
    server, and restore only the variable, so every later module on the
    worker kept a mock-bound server: test_isolation_design_revisions'
    fixture then called the mock create_design, which takes no org
    (TypeError), and the test passed alone but failed in the full run.
    """
    yield
    import importlib
    import sys

    server = sys.modules.get("tools.dashboard.server")
    if server is None or os.environ.get("DASHBOARD_MOCK"):
        return
    from tools.dashboard.dao import mock

    if getattr(server, "dao_beads", None) is not mock:
        return
    snapshot = _logging_snapshot()
    try:
        importlib.reload(server)
    finally:
        _logging_restore(snapshot)


@pytest.fixture
def test_client(test_app):
    """Sync HTTP client for API testing."""
    from starlette.testclient import TestClient
    with TestClient(test_app) as client:
        yield client


# ── Agent Browser Helper ──────────────────────────────────────────────

class BrowserHelper:
    """Wrapper around agent-browser CLI for UI testing."""

    def __init__(self, base_url):
        self.base_url = base_url
        self._started = False

    def _run(self, *args, timeout=10):
        result = subprocess.run(
            ["agent-browser"] + list(args),
            capture_output=True, text=True, timeout=timeout
        )
        return result.stdout + result.stderr

    def open(self, path):
        url = f"{self.base_url}{path}"
        self._run("open", url, "--ignore-https-errors")
        self._started = True
        return self

    def set_viewport(self, width=390, height=844):
        self._run("set", "viewport", str(width), str(height))
        return self

    def screenshot(self, annotate=False):
        args = ["screenshot"]
        if annotate:
            args.append("--annotate")
        output = self._run(*args)
        # Extract path from output
        for line in output.split("\n"):
            if "/tmp/screenshots/" in line:
                path = line.split("/tmp/screenshots/")[1].split()[0]
                return f"/tmp/screenshots/{path}"
        return None

    def snapshot(self):
        return self._run("snapshot", "-i")

    def click(self, ref):
        return self._run("click", ref)

    def eval_js(self, js):
        return self._run("eval", js)

    def close(self):
        if self._started:
            self._run("close")
            self._started = False


@pytest.fixture
def browser():
    """Agent-browser instance. Tests must start their own server."""
    from tools.dashboard.tests._xdist import worker_test_port
    b = BrowserHelper(f"http://localhost:{worker_test_port(8082)}")
    yield b
    b.close()
