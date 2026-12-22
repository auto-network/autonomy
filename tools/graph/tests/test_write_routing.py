"""Per-org write routing — every ``ops.*`` write lands in ``org``'s DB.

Covers auto-txg5.3: activates the ``org`` parameter that earlier
beads plumbed through ``ops.*``. Routing cascade (see module docstring
in ``tools.graph.ops``):

  1. Explicit ``org=`` kwarg
  3. Scopeless default → ``personal``

``GRAPH_DB`` env var still wins above all of the above (test pinning).

Also covers:

* ``settings_ops`` writes honour the same cascade.
* Session ingest routes per ``.session_meta.json.graph_org`` (legacy
  ``graph_project`` field accepted for pre-rename sessions), defaulting
  to ``personal.db`` for sessions with no org context.
* ``session_launcher`` bakes ``graph_org`` into session meta and exports
  no scope variable into the container env — the token is the scope.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from tools.graph import db as graph_db_mod
from tools.graph import ops, settings_ops, schemas
from tools.graph.db import GraphDB, resolve_caller_db_path
from tools.graph.ingest import _open_db_for_session, session_target_org


# ── Fixtures ────────────────────────────────────────────────────────────


@pytest.fixture
def orgs_root(tmp_path, monkeypatch):
    """Pin ``AUTONOMY_ORGS_DIR`` to tmp, unset ``GRAPH_DB``.

    Every write-routing test must clear ``GRAPH_DB`` because the dispatch
    container exports it; tests inherit that env in CI otherwise.
    so nothing touches
    the real ``data/graph.db``.
    """
    root = tmp_path / "orgs"
    legacy = tmp_path / "legacy.db"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    return root


def _count_sources(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
    finally:
        conn.close()


def _count_settings(db_path: Path) -> int:
    """Count Settings rows excluding the registered-schema meta-Settings.

    ``autonomy.schema`` / ``autonomy.schema.synopsis`` rows are materialized
    by the dashboard startup flush (auto-06ziz), not on connection open, so
    they are normally absent in these fixtures — but they're not what the
    routing tests care about, so filter them out defensively to keep the
    assertion targeting the row under test.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM settings "
            "WHERE set_id NOT IN ('autonomy.schema', 'autonomy.schema.synopsis')"
        ).fetchone()[0]
    finally:
        conn.close()


def _seed_note_source(db: GraphDB, *, title: str) -> str:
    from tools.graph.models import Source
    src = Source(
        type="note", platform="local", title=title, file_path=f"note:{title.replace(' ', '_')}",
        metadata={"tags": [], "author": "test"},
    )
    db.insert_source(src)
    return src.id


# ── Write routing: explicit org lands in that org's DB ──────────


def test_explicit_org_routes_add_tag_to_that_db(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    anchore_db = GraphDB(orgs_root / "anchore.db")
    src_id = _seed_note_source(anchore_db, title="anchore note")
    anchore_db.close()

    ok = ops.add_tag(src_id, "routed", org="anchore")
    assert ok is True

    # Verify the tag actually landed in anchore.db — open and read directly.
    row = sqlite3.connect(str(orgs_root / "anchore.db")).execute(
        "SELECT metadata FROM sources WHERE id = ?", (src_id,),
    ).fetchone()
    assert row is not None
    tags = json.loads(row[0]).get("tags") or []
    assert "routed" in tags


def test_explicit_org_routes_add_comment_to_that_db(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    anchore_db = GraphDB(orgs_root / "anchore.db")
    src_id = _seed_note_source(anchore_db, title="commentable")
    anchore_db.close()

    result = ops.add_comment(src_id, "routed comment", org="anchore")
    assert result["source_id"] == src_id

    # The comment should exist in anchore.db; personal.db should be empty.
    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM note_comments WHERE source_id = ?", (src_id,),
        ).fetchone()[0] == 1
        assert pc.execute(
            "SELECT COUNT(*) FROM note_comments WHERE source_id = ?", (src_id,),
        ).fetchone()[0] == 0
    finally:
        ac.close()
        pc.close()


def test_explicit_org_routes_insert_capture_to_that_db(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    ops.insert_capture("cap-1", "routed capture", org="anchore")

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-1",),
        ).fetchone()[0] == 1
        assert pc.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-1",),
        ).fetchone()[0] == 0
    finally:
        ac.close()
        pc.close()


def test_explicit_org_routes_insert_thread_to_that_db(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    ops.insert_thread("thread-1", "routed thread", org="anchore")

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM threads WHERE id = ?", ("thread-1",),
        ).fetchone()[0] == 1
        assert pc.execute(
            "SELECT COUNT(*) FROM threads WHERE id = ?", ("thread-1",),
        ).fetchone()[0] == 0
    finally:
        ac.close()
        pc.close()


def test_explicit_org_routes_update_tag_description(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    ops.update_tag_description("security", "Security notes", org="anchore")

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        ac_row = ac.execute(
            "SELECT description FROM tags WHERE name = ?", ("security",),
        ).fetchone()
        pc_row = pc.execute(
            "SELECT description FROM tags WHERE name = ?", ("security",),
        ).fetchone()
        assert ac_row is not None and ac_row[0] == "Security notes"
        assert pc_row is None
    finally:
        ac.close()
        pc.close()


def test_explicit_org_beats_graph_org_env(orgs_root, monkeypatch):
    """Explicit kwarg wins over env — API handlers that know the caller
    pin the destination regardless of container env."""
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("autonomy").close()

    monkeypatch.setenv("GRAPH_ORG", "anchore")

    ops.insert_capture("cap-explicit", "explicit wins", org="autonomy")

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    au = sqlite3.connect(str(orgs_root / "autonomy.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-explicit",),
        ).fetchone()[0] == 0
        assert au.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-explicit",),
        ).fetchone()[0] == 1
    finally:
        ac.close()
        au.close()


# ── Scopeless convergence: personal.db catches writes with no org ─────


def test_scopeless_write_lands_in_personal_db(orgs_root):
    """With no org, no GRAPH_ORG, and personal.db present, writes
    land in personal.db (absorbs auto-s45z9)."""
    GraphDB.create_org_db("personal", type_="personal").close()
    # autonomy.db also present so we can prove we don't accidentally pick
    # the legacy default.
    GraphDB.create_org_db("autonomy").close()

    ops.insert_capture("cap-personal", "scopeless default")

    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    au = sqlite3.connect(str(orgs_root / "autonomy.db"))
    try:
        assert pc.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-personal",),
        ).fetchone()[0] == 1
        assert au.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-personal",),
        ).fetchone()[0] == 0
    finally:
        pc.close()
        au.close()


def test_scopeless_write_materializes_personal_before_bootstrap(orgs_root):
    """Pre-bootstrap (personal.db not yet materialised): a scopeless content
    write materializes the personal store and lands there — nothing ever
    resolves to any other file."""
    ops.insert_capture("cap-fresh", "fresh personal")

    personal = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        assert personal.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-fresh",),
        ).fetchone()[0] == 1
    finally:
        personal.close()



def test_graph_db_env_still_wins(orgs_root, tmp_path, monkeypatch):
    """``GRAPH_DB`` env pinning beats every other cascade step.

    Tests rely on this to pin a specific path (see ``test_ops.py``).
    """
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()
    monkeypatch.setenv("GRAPH_ORG", "anchore")
    pinned = tmp_path / "pinned.db"
    monkeypatch.setenv("GRAPH_DB", str(pinned))

    ops.insert_capture("cap-pinned", "env override")

    pc = sqlite3.connect(str(pinned))
    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    try:
        assert pc.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-pinned",),
        ).fetchone()[0] == 1
        assert ac.execute(
            "SELECT COUNT(*) FROM captures WHERE id = ?", ("cap-pinned",),
        ).fetchone()[0] == 0
    finally:
        pc.close()
        ac.close()


# ── Cross-org isolation: writes to org A do not leak into org B ───────


def test_parallel_writes_to_different_orgs_do_not_cross(orgs_root):
    """Interleaved writes with different org land in their own
    DBs — no cross-contamination even when the connection pool is cold
    / warm / mixed."""
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    ops.insert_capture("cap-a-1", "anchore 1", org="anchore")
    ops.insert_capture("cap-aut-1", "autonomy 1", org="autonomy")
    ops.insert_capture("cap-p-1", "personal 1", org="personal")
    ops.insert_capture("cap-a-2", "anchore 2", org="anchore")

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    au = sqlite3.connect(str(orgs_root / "autonomy.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        a_ids = {r[0] for r in ac.execute("SELECT id FROM captures")}
        au_ids = {r[0] for r in au.execute("SELECT id FROM captures")}
        p_ids = {r[0] for r in pc.execute("SELECT id FROM captures")}
        assert a_ids == {"cap-a-1", "cap-a-2"}
        assert au_ids == {"cap-aut-1"}
        assert p_ids == {"cap-p-1"}
    finally:
        ac.close()
        au.close()
        pc.close()


# ── Settings writes route the same way ─────────────────────────────────


@pytest.fixture
def stub_schema():
    """Register a permissive throwaway schema for settings_ops writes."""
    class _StubSchema(schemas.SettingSchema):
        set_id = "test.routing"
        schema_revision = 1

    schemas.register_schema("test.routing", 1, _StubSchema)
    try:
        yield _StubSchema
    finally:
        from tools.graph.schemas.registry import unregister_schema
        unregister_schema("test.routing", 1)


def test_settings_add_setting_routes_by_org(orgs_root, stub_schema):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    sid = settings_ops.add_setting(
        "test.routing", 1, "anchore-thing", {"ok": True},
        org="anchore",
    )

    assert _count_settings(orgs_root / "anchore.db") == 1
    assert _count_settings(orgs_root.parent / "personal.db") == 0

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    try:
        row = ac.execute(
            "SELECT set_id, key FROM settings WHERE id = ?", (sid,),
        ).fetchone()
        assert row is not None
        assert row[0] == "test.routing"
        assert row[1] == "anchore-thing"
    finally:
        ac.close()


def test_settings_scopeless_write_to_unhomed_set_refuses(orgs_root, stub_schema):
    """There is no default scope (operator ruling 2026-08-20, superseding
    auto-txg5.3 for Settings): a set with no pinned home cannot choose an
    organization for the caller, so a write with none named fails closed."""
    GraphDB.create_org_db("personal", type_="personal").close()
    GraphDB.create_org_db("autonomy").close()

    with pytest.raises(schemas.SchemaValidationError, match="no default scope"):
        settings_ops.add_setting(
            "test.routing", 1, "scopeless", {"ok": True},
         org=ops.CALLER_ORG)

    assert _count_settings(orgs_root.parent / "personal.db") == 0
    assert _count_settings(orgs_root / "autonomy.db") == 0


def _write_session_meta(dir_path: Path, meta: dict) -> Path:
    dir_path.mkdir(parents=True, exist_ok=True)
    f = dir_path / ".session_meta.json"
    f.write_text(json.dumps(meta))
    return f


def test_session_target_org_reads_org(tmp_path):
    sessions = tmp_path / "sessions"
    _write_session_meta(sessions, {"org": "anchore", "graph_org": "autonomy"})
    jsonl = sessions / "abc.jsonl"
    jsonl.touch()

    assert session_target_org(jsonl) == "anchore"


def test_session_target_org_ignores_the_retired_legacy_keys(tmp_path):
    """graph_org / graph_project no longer route (auto-5eu2s): a meta holding
    only them resolves to the caller's default."""
    sessions = tmp_path / "sessions"
    _write_session_meta(sessions, {"graph_org": "anchore", "graph_project": "anchore"})
    jsonl = sessions / "abc.jsonl"
    jsonl.touch()

    assert session_target_org(jsonl) is None
    assert session_target_org(jsonl, default="personal") == "personal"


def test_session_target_org_returns_none_when_no_meta(tmp_path):
    """Fail-closed: a session with no meta has no resolvable org.

    Returning None signals to the caller (``_ingest_session_routed``)
    to skip rather than silently route to ``personal.db`` — that
    silent fallback was the source of cross-org duplicates when the
    re-ingest pass couldn't locate the meta on autonomy sessions.
    """
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    jsonl = sessions / "no-meta.jsonl"
    jsonl.touch()

    assert session_target_org(jsonl) is None


def test_session_target_org_returns_none_when_meta_lacks_org_keys(tmp_path):
    sessions = tmp_path / "sessions"
    _write_session_meta(sessions, {"type": "dispatch", "container_name": "x"})
    jsonl = sessions / "abc.jsonl"
    jsonl.touch()

    assert session_target_org(jsonl) is None


def test_session_target_org_explicit_default_still_honoured(tmp_path):
    """Callers that want the legacy ``personal`` fallback can opt in."""
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    jsonl = sessions / "no-meta.jsonl"
    jsonl.touch()

    assert session_target_org(jsonl, default="personal") == "personal"


def test_open_db_for_session_routes_to_graph_org_db(orgs_root, tmp_path):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    sessions = tmp_path / "sessions"
    _write_session_meta(sessions, {"org": "anchore"})
    jsonl = sessions / "s.jsonl"
    jsonl.touch()

    db = _open_db_for_session(jsonl)
    try:
        assert Path(db.db_path) == orgs_root / "anchore.db"
    finally:
        db.close()


def test_open_db_for_session_returns_none_when_no_meta(orgs_root, tmp_path):
    """Fail-closed: no meta → no DB to open.

    The caller (``_ingest_session_routed``) skips the file rather than
    creating a row in the wrong org's DB.
    """
    GraphDB.create_org_db("personal", type_="personal").close()
    GraphDB.create_org_db("autonomy").close()

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    jsonl = sessions / "s.jsonl"
    jsonl.touch()

    assert _open_db_for_session(jsonl) is None


def test_open_db_for_session_refuses_graph_db_pin_conflicting_with_session_org(
    orgs_root, tmp_path, monkeypatch
):
    """auto-23d9m: a ``GRAPH_DB`` pin that contradicts the session's OWN org no
    longer silently wins for per-session routing — it refuses loudly
    (``OrgResolutionConflict``) rather than landing the session's data in the
    wrong DB. Single-DB test routing uses ``AUTONOMY_ORGS_DIR`` (a base root that
    composes the org), not a ``GRAPH_DB`` whole-DB pin over an explicit org.

    Previously this asserted the pin "still wins" — that was the collapse
    behaviour behind the auto-c46me double-mint, now removed."""
    GraphDB.create_org_db("anchore").close()
    pinned = tmp_path / "pinned.db"
    monkeypatch.setenv("GRAPH_DB", str(pinned))

    sessions = tmp_path / "sessions"
    _write_session_meta(sessions, {"org": "anchore"})
    jsonl = sessions / "s.jsonl"
    jsonl.touch()

    with pytest.raises(graph_db_mod.OrgResolutionConflict):
        _open_db_for_session(jsonl)


# ── session_launcher writes the canonical org into session meta ──


def test_session_launcher_writes_only_the_canonical_org_in_meta(tmp_path, monkeypatch):
    """``launch_session()`` writes the caller's ``org`` into
    ``.session_meta.json`` and derives no legacy ``graph_org`` (auto-5eu2s).

    We stub ``_resolve_credentials`` and ``subprocess.run`` so the test
    doesn't need docker; we just inspect the meta file the launcher wrote.
    """
    import agents.session_launcher as launcher

    # Route the run dir into tmp so we can read the meta without a real
    # container. Since the one-DATA_ROOT + mount-reconciliation refactors
    # (auto-dnjn0 / auto-vm8qh) the run-dir base is DASHBOARD_AGENT_RUNS_DIR or
    # DATA_ROOT/agent-runs — REPO_ROOT no longer drives it — and the launcher
    # REFUSES an agent-runs mount that sits under a node root (REPO_ROOT /
    # DATA_ROOT) with no backing volume. tmp_path is under /tmp, outside the
    # node roots, so pointing the env here writes the meta without a refusal.
    # (Do NOT patch REPO_ROOT to tmp_path — that would make tmp_path itself a
    # node root and re-trigger the refusal.)
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "data" / "agent-runs"))
    # A launch for an org provisions that org's bead tracker under
    # DATA_ROOT/.beads/orgs/<org> (session_launcher, ensure_org_beads_dir). The
    # module's DATA_ROOT is the checkout's data/, so this test wrote
    # data/.beads/orgs/anchore/ into the checkout (auto-eqbbu). It is a tmp
    # root here, apart from the agent-runs dir so that dir is not under it.
    real_tracker = launcher.DATA_ROOT / ".beads" / "orgs" / "anchore"
    existed = real_tracker.exists()
    monkeypatch.setattr(launcher, "DATA_ROOT", tmp_path / "node-data")
    monkeypatch.setenv("BEADS_DIR", str(tmp_path / "node-data" / ".beads"))
    # The read-only platform snapshot clones the checkout into
    # workspace_manager's REPOS_DIR, the checkout's data/repos (bound as a
    # default argument at definition, so not redirectable): this test only
    # reads the meta file, and a launch without the snapshot is the
    # launcher's own fallback.
    monkeypatch.setattr(launcher, "_ensure_platform_snapshot", lambda: None)

    # Stub credentials and docker run — we only care about the meta file.
    monkeypatch.setattr(launcher, "_resolve_credentials",
                        lambda: {"type": "token", "token": "x"})
    monkeypatch.setattr(launcher, "_setup_auth_docker_args",
                        lambda creds, run_dir: [])

    import subprocess

    def _fake_run(*a, **kw):
        class R:
            returncode = 0
            stdout = "CONTAINER_ID=test\n"
            stderr = ""
        return R()

    monkeypatch.setattr(subprocess, "run", _fake_run)

    # detach=True still invokes subprocess.run → we stubbed it.
    launcher.launch_session(
        session_type="dispatch",
        name="test-session",
        prompt=None,
        metadata={"org": "anchore", "graph_tags": ["x"], "use": "bead.build"},
        detach=True,
    )

    meta_path = tmp_path / "data" / "agent-runs"
    # Find any subdir and read .session_meta.json
    candidates = list(meta_path.glob("test-session*/sessions/.session_meta.json"))
    assert candidates, f"no session meta written under {meta_path}"
    meta = json.loads(candidates[0].read_text())
    assert meta.get("org") == "anchore"
    assert "graph_org" not in meta
    assert "graph_project" not in meta
    # The tracker went to the tmp root, never the checkout.
    assert (tmp_path / "node-data" / ".beads" / "orgs" / "anchore" / "metadata.json").is_file()
    assert real_tracker.exists() == existed


def test_session_launcher_refuses_legacy_only_org_metadata(tmp_path, monkeypatch):
    """Legacy ``graph_project``/``graph_org`` metadata alone must NOT launch:
    the session token is stamped only from canonical ``metadata['org']``, and
    a container that cannot be org-stamped is refused rather than minted an
    org-less token (agents/session_launcher.py's canonical-metadata rule)."""
    import agents.session_launcher as launcher

    monkeypatch.setattr(launcher, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(launcher, "DATA_ROOT", tmp_path / "node-data")
    monkeypatch.setenv("BEADS_DIR", str(tmp_path / "node-data" / ".beads"))
    monkeypatch.setattr(launcher, "_ensure_platform_snapshot", lambda: None)
    # Keep the refused launch's run dir out of the checkout's data/agent-runs.
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "data" / "agent-runs"))
    monkeypatch.setattr(launcher, "_resolve_credentials",
                        lambda: {"type": "token", "token": "x"})
    monkeypatch.setattr(launcher, "_setup_auth_docker_args",
                        lambda creds, run_dir: [])

    from tools.dashboard.dao import auth_db
    auth_db.init_db(tmp_path / "auth.db")

    calls: list = []

    def _capture_run(cmd, *a, **kw):
        calls.append(cmd)
        class R:
            returncode = 0
            stdout = "CONTAINER_ID=refuse-test\n"
            stderr = ""
        return R()

    import subprocess
    monkeypatch.setattr(subprocess, "run", _capture_run)

    result = launcher.launch_session(
        session_type="dispatch",
        name="legacy-only-session",
        prompt=None,
        metadata={"graph_project": "anchore", "graph_org": "anchore", "use": "bead.build"},
        detach=True,
    )

    assert result is None, "legacy-only metadata must refuse the launch"
    # Pre-refusal git/worktree setup may run; the CONTAINER must not.
    docker_calls = [c for c in calls
                    if c and isinstance(c[0], str) and "docker" in c[0]]
    assert not docker_calls, f"no docker command may run after the refusal: {docker_calls}"


def test_policy_sentinel_resolution_has_no_ambient_source():
    """The sentinel branch of both policy resolvers goes through the one
    caller resolver — explicit, contextvar, or None. Pinned because the
    branch shipped once calling a resolver name that did not exist, and no
    test walked it."""
    from tools.graph import commit_policy, network_policy

    assert network_policy._effective_org_slug(ops.CALLER_ORG) is None
    assert commit_policy._effective_org_slug(ops.CALLER_ORG) is None
    assert commit_policy._effective_org_slug("acme") == "acme"

    token = ops.set_caller_org("beta")
    try:
        assert network_policy._effective_org_slug(ops.CALLER_ORG) == "beta"
    finally:
        ops.reset_caller_org(token)
