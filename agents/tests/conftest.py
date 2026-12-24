"""Shared fixtures for agents/tests.

Provides a ``shipped_workspaces`` fixture that populates per-org Settings
from the shipped yaml fixture into a tmp ``data/orgs/`` tree so tests
that previously exercised the yaml loader can now exercise the
Settings-backed :mod:`agents.workspace_settings` module with identical
data.

The fixture yaml lives under ``agents/tests/fixtures/`` because
``agents/projects.yaml`` itself was retired in auto-gko4e (all content
now lives in per-org Setting DBs). Tests keep a frozen copy of the
final yaml shape as ground truth for the migration round-trip.

Tests that construct :class:`agents.workspace_settings.WorkspaceV1`
directly do not need this fixture — they bypass the read path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.graph.db import GraphDB
from tools.graph.migrations.migrate_workspaces_yaml import (
    apply_migration as apply_workspaces_migration,
    build_plan as build_workspaces_plan,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SHIPPED_PROJECTS_YAML = (
    REPO_ROOT / "agents" / "tests" / "fixtures" / "shipped_projects.yaml"
)


def populate_workspaces_from_yaml(
    yaml_path: Path,
    orgs_dir: Path,
    *,
    org_slugs: tuple[str, ...] = ("autonomy", "anchore", "personal"),
) -> None:
    """Bootstrap per-org DBs and migrate workspace Settings from *yaml_path*.

    Mirrors the production bootstrap chain (auto-9iq2s + auto-raycq + auto-hhi23)
    for test use. Idempotent — re-invoking is a no-op.
    """
    orgs_dir.mkdir(parents=True, exist_ok=True)
    for slug in org_slugs:
        db_path = orgs_dir / f"{slug}.db"
        if not db_path.exists():
            db = GraphDB.create_org_db(slug, type_="shared", path=db_path)
            db.close()

    plan = build_workspaces_plan(yaml_path, orgs_dir)
    apply_workspaces_migration(plan, log=lambda *_a, **_kw: None)


@pytest.fixture(autouse=True)
def nobody_is_set_up(monkeypatch):
    """Whose name a commit carries is read from the operator's profile
    (agents/commit_author.py); no test reads this checkout's."""
    from tools.dashboard import personal_profile
    monkeypatch.setattr(personal_profile, "get_effective_profile", lambda: None)


@pytest.fixture(autouse=True)
def copies_lie_in_tmp_path(request, monkeypatch):
    """A repository is a copy of ours by its place (workspace_manager.REPOS_DIR);
    here that is the test's own folder, unless the test says otherwise."""
    if "tmp_path" in request.fixturenames:
        from agents import workspace_manager

        monkeypatch.setattr(workspace_manager, "REPOS_DIR", request.getfixturevalue("tmp_path"))


@pytest.fixture(autouse=True)
def own_dispatch_db(tmp_path, monkeypatch):
    """Each test counts its own starts (agents/use_gate.py): starts left by
    earlier tests or runs would otherwise reach the hourly limit."""
    import agents.dispatch_db as dispatch_db
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "own-dispatch.db")


@pytest.fixture
def shipped_workspaces(tmp_path, monkeypatch):
    """Populate Settings from the shipped projects.yaml into a tmp orgs tree.

    Yields the ``data/orgs`` path so tests can introspect if they need to.
    The :envvar:`AUTONOMY_ORGS_DIR` env var is redirected for the test's
    duration so :mod:`tools.graph.ops` reads from this tree.
    """
    orgs_dir = tmp_path / "orgs"
    GraphDB.close_all_pooled()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    populate_workspaces_from_yaml(SHIPPED_PROJECTS_YAML, orgs_dir)
    try:
        yield orgs_dir
    finally:
        GraphDB.close_all_pooled()


@pytest.fixture
def isolated_settings_db(tmp_path, monkeypatch):
    """Point ``GRAPH_DB`` at a fresh empty tmp DB for tests that insert
    Settings directly via :func:`tools.graph.ops.add_setting`.
    """
    db_path = tmp_path / "graph.db"
    GraphDB.close_all_pooled()
    monkeypatch.setenv("GRAPH_DB", str(db_path))
    monkeypatch.delenv("AUTONOMY_ORGS_DIR", raising=False)
    # Open once to materialise the schema.
    db = GraphDB(db_path)
    db.close()
    try:
        yield db_path
    finally:
        GraphDB.close_all_pooled()


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _pin_host_process_topology(monkeypatch):
    """Launcher tests pin the dev-install (host-process) mount shape.

    The suite runs INSIDE a container, so mount_plan.discover_topology() would
    otherwise classify the launcher as containerized (and shell to docker).
    AUTONOMY_CONTAINER=0 makes it return is_host_process without any docker call,
    which is the shape these tests were written against (bead auto-vm8qh)."""
    monkeypatch.setenv("AUTONOMY_CONTAINER", "0")
    from agents import mount_plan
    mount_plan.reset_topology_cache()  # the topology is cached once; don't leak it across tests
    yield
    mount_plan.reset_topology_cache()


@pytest.fixture(autouse=True)
def a_tracker_that_has_every_task(request, monkeypatch, tmp_path_factory):
    """The dispatcher reads a task where it was filed before it starts it, and
    keeps those that ended in a file (agents/finished_tasks.py)."""
    if "dispatch" not in request.module.__name__ and "tasks" not in request.module.__name__ and request.module.__name__.rsplit(".", 1)[-1] not in (
            "test_run_secrets", "test_use_gate", "test_job_secret_path"):
        return
    from agents import finished_tasks
    from tools.dashboard.dao import beads
    monkeypatch.setattr(finished_tasks, "_here", {})
    monkeypatch.setattr(finished_tasks, "_unwritten", False)
    from agents import dispatcher
    monkeypatch.setattr(dispatcher, "FENCE_WAITS_PATH", tmp_path_factory.mktemp("fence") / "waits.json")
    monkeypatch.setattr(finished_tasks, "PATH", tmp_path_factory.mktemp("finished") / "dispatch-finished.json")
    monkeypatch.setattr(beads, "get_bead", lambda bead_id, org=None: {"id": bead_id, "title": bead_id})
