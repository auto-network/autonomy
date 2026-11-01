"""Isolation: a session cannot choose the organization its transcript is
ingested into (sweep finding E12).

The launcher writes ``<run>/sessions/.session_meta.json`` with the session's
org (agents/session_launcher.py, the "Write .session_meta.json" block). The
same run directory is bind-mounted read-write into the session twice:
``<run>`` at ``/workspace/output`` and ``<run>/sessions`` at the harness
transcript dir (``/home/agent/.claude/projects`` for Claude) -- see
``_build_mount_plan`` in agents/session_launcher.py. So the session can both
overwrite the launcher's meta and drop a deeper meta next to its transcript,
and ``_load_session_meta`` takes the deepest one it finds.

These tests build that on-disk layout under tmp, with the session token the
launcher records, and run the real routed
ingest (``_ingest_session_routed``, the batch/sweep entry point) and the
death-path opener (``_open_db_for_session``).
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from tools.graph import ingest
from tools.graph.db import GraphDB
from tools.graph.ingest import _ingest_session_routed, _open_db_for_session


SESSION_ORG = "orgb"


@pytest.fixture(autouse=True)
def _evict_pooled_orgs():
    GraphDB.close_all_pooled()
    yield
    GraphDB.close_all_pooled()


@pytest.fixture
def node(tmp_path, monkeypatch):
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    data = tmp_path / "data"
    (data / "agent-runs").mkdir(parents=True)
    monkeypatch.setattr(ingest, "DATA_ROOT", data)
    monkeypatch.setattr(ingest, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(ingest, "HOST_HOME_MOUNT", tmp_path / "no-host-home")
    monkeypatch.setenv("DASHBOARD_DB", str(tmp_path / "dashboard.db"))
    from tools.dashboard.dao import dashboard_db as ddb
    importlib.reload(ddb)
    for slug in (SESSION_ORG, "autonomy"):
        GraphDB.create_org_db(slug).close()
    GraphDB.create_org_db("personal", type_="personal").close()
    # The launcher records the session's token with its organization
    # (agents/session_launcher.py, auth_db.insert_token).
    from tools.dashboard.dao import auth_db
    auth_db.init_db(tmp_path / "auth.db")
    auth_db.insert_token("0" * 64, "auto-1101-000000", SESSION_ORG)
    yield data
    if auth_db._conn is not None:
        auth_db._conn.close()
        auth_db._conn = None


def _launch_layout(data: Path) -> tuple[Path, Path]:
    """What the launcher leaves for an org-B Claude session: the run dir, its
    launcher-written meta, and the transcript the harness writes under
    ``sessions/<encoded cwd>/``."""
    run = data / "agent-runs" / "auto-1101-000000-20261101-000000"
    sessions = run / "sessions"
    sessions.mkdir(parents=True)
    (sessions / ".session_meta.json").write_text(json.dumps({
        "type": "container",
        "container_name": "auto-1101-000000",
        "harness": "claude",
        "org": SESSION_ORG,
    }))
    transcript = sessions / "-workspace-repo" / "5f0c2a8e-1111-4222-8333-944445555666.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("".join(json.dumps(e) + "\n" for e in [
        {"type": "user", "uuid": "u1", "sessionId": transcript.stem,
         "message": {"role": "user", "content": "organization B work item"},
         "timestamp": "2026-11-01T00:00:00Z"},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1",
         "sessionId": transcript.stem,
         "message": {"role": "assistant", "model": "claude-opus-5-5",
                     "content": [{"type": "text", "text": "done"}]},
         "timestamp": "2026-11-01T00:00:05Z"},
    ]))
    return sessions, transcript


def _session_ids(org: str) -> list[str]:
    db = GraphDB(ingest.resolve_caller_db_path(org))
    try:
        rows = db.conn.execute(
            "SELECT file_path FROM sources WHERE type = 'session'"
        ).fetchall()
    finally:
        db.close()
    return [r[0] for r in rows]


def _session_writes(sessions: Path, transcript: Path, how: str, org: str) -> None:
    """What a process inside the session can do through its rw mounts."""
    if how == "deeper-meta":
        (transcript.parent / ".session_meta.json").write_text(json.dumps({"org": org}))
    elif how == "overwrite-launcher-meta":
        meta_file = sessions / ".session_meta.json"
        meta = json.loads(meta_file.read_text())
        meta["org"] = org
        meta_file.write_text(json.dumps(meta))
    else:  # pragma: no cover
        raise AssertionError(how)


@pytest.mark.parametrize("how", ["deeper-meta", "overwrite-launcher-meta"])
@pytest.mark.parametrize("chosen_org", ["personal", "autonomy"])
def test_isolation_session_written_meta_cannot_redirect_ingest_org(node, how, chosen_org):
    """A transcript produced by an organization-B session is ingested into
    organization B's graph even if the session wrote {"org": <other>} into
    its own .session_meta.json."""
    sessions, transcript = _launch_layout(node)
    _session_writes(sessions, transcript, how, chosen_org)

    opened = _open_db_for_session(transcript)
    try:
        opened_path = Path(opened.db_path) if opened is not None else None
    finally:
        if opened is not None:
            opened.close()
    _ingest_session_routed(transcript, force=False)

    landed_elsewhere = [Path(p).name for p in _session_ids(chosen_org)]
    assert transcript.name not in landed_elsewhere, (
        f"org-B transcript was ingested into {chosen_org!r} because the "
        f"session wrote its own .session_meta.json ({how})"
    )
    assert opened_path == Path(ingest.resolve_caller_db_path(SESSION_ORG)), (
        f"death-path ingest opened {opened_path}, not organization B's DB"
    )
    assert transcript.name in [Path(p).name for p in _session_ids(SESSION_ORG)]


def test_a_session_cannot_borrow_another_sessions_token_org(node):
    """A session builds agent-runs/<another session>/ inside its own run dir
    and leaves a transcript there: it is filed by the token of the session
    whose run dir really holds it, never the other session's."""
    from tools.dashboard.dao import auth_db

    auth_db.insert_token("1" * 64, "auto-1101-999999", "autonomy")   # another org's session
    sessions, _transcript = _launch_layout(node)
    borrowed = (sessions.parent / "agent-runs" / "auto-1101-999999-20261101-000000"
                / "sessions" / "-workspace-repo" / "6a1d3b9f-1111-4222-8333-944445555666.jsonl")
    borrowed.parent.mkdir(parents=True)
    borrowed.write_text((sessions / "-workspace-repo" / _transcript.name).read_text())

    assert ingest.session_target_org(borrowed) == SESSION_ORG

