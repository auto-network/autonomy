"""`graph sessions --home --yes` ingests the operator's own transcripts from the
read-only home mount, and nothing else does (auto-4j8hm, graph://89d3c8df-544 §5, driver S8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.graph import ingest
from tools.graph.db import GraphDB
from tools.graph.ingest import catch_up_sweep


HOST_HOME = "/home/operator"


def _claude(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "type": "user", "uuid": "u1",
        "message": {"role": "user", "content": text},
        "timestamp": "2026-05-01T10:00:00Z",
    }) + "\n")


def _codex(path: Path, text: str, cwd: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = "2026-05-01T10:00:00Z"
    meta = {"originator": "codex-tui", "model_provider": "openai", "cli_version": "0.146.0"}
    if cwd is not None:
        meta["cwd"] = cwd
    entries = [
        {"type": "session_meta", "timestamp": ts, "payload": meta},
        {"type": "response_item", "timestamp": ts,
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": text}]}},
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))


@pytest.fixture(autouse=True)
def _evict_pooled_orgs():
    GraphDB.close_all_pooled()
    yield
    GraphDB.close_all_pooled()


@pytest.fixture
def host_home_env(tmp_path, monkeypatch):
    """A node whose operator home is mounted at a temp /host-home holding two
    Claude transcripts and one Codex rollout."""
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("AUTONOMY_HOST_HOME", HOST_HOME)
    (tmp_path / "data" / "agent-runs").mkdir(parents=True)
    monkeypatch.setattr(ingest, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(ingest, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(ingest.Path, "home", lambda: tmp_path / "node-home")
    mount = tmp_path / "host-home"
    monkeypatch.setattr(ingest, "HOST_HOME_MOUNT", mount)
    monkeypatch.setenv("DASHBOARD_DB", str(tmp_path / "dashboard.db"))
    import importlib
    from tools.dashboard.dao import dashboard_db as ddb
    importlib.reload(ddb)

    files = [
        mount / ".claude" / "projects" / "-home-operator-code-a" / "aaaa.jsonl",
        mount / ".claude" / "projects" / "-home-operator-code-b" / "bbbb.jsonl",
        mount / ".codex" / "sessions" / "2026" / "05" / "01" / "rollout-2026-05-01T10-00-00-cccc.jsonl",
    ]
    _claude(files[0], "first claude transcript")
    _claude(files[1], "second claude transcript")
    _codex(files[2], "a codex rollout")
    return mount, files


def _sources(org: str = "personal") -> list[dict]:
    db = GraphDB(ingest.resolve_caller_db_path(org))
    try:
        rows = db.conn.execute(
            "SELECT id, file_path FROM sources WHERE type = 'session'"
        ).fetchall()
    finally:
        db.close()
    return [dict(r) for r in rows]


def test_sweep_ingests_every_host_transcript_under_the_canonical_home(host_home_env):
    mount, files = host_home_env

    result = catch_up_sweep(home=True)

    assert result["scanned"] == 3
    assert [r["status"] for r in result["results"]] == ["ingested"] * 3
    paths = sorted(s["file_path"] for s in _sources())
    assert paths == sorted(
        f"{HOST_HOME}/" + str(f.relative_to(mount)) for f in files
    )


def test_second_sweep_ingests_nothing_new(host_home_env):
    catch_up_sweep(home=True)
    result = catch_up_sweep(home=True)

    assert result["unchanged"] == 3
    assert result["changed"] == 0
    assert len(_sources()) == 3


def test_a_transcript_recorded_by_the_native_path_is_matched(host_home_env):
    """A row the native host path recorded at the host-canonical path is the
    same source, not a duplicate."""
    mount, files = host_home_env
    native = files[0]
    canonical = f"{HOST_HOME}/" + str(native.relative_to(mount))
    db = GraphDB(ingest.resolve_caller_db_path("personal"))
    try:
        first = ingest.ingest_session_file(db, native)
        row = db.conn.execute(
            "SELECT file_path FROM sources WHERE id = ?", (first["source_id"],),
        ).fetchone()
    finally:
        db.close()
    assert row["file_path"] == canonical

    catch_up_sweep(home=True)

    rows = [s for s in _sources() if s["file_path"].endswith("aaaa.jsonl")]
    assert [r["id"] for r in rows] == [first["source_id"]]
    assert len(_sources()) == 3


def test_absent_mount_is_skipped_silently(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "HOST_HOME_MOUNT", tmp_path / "absent")
    monkeypatch.setattr(ingest, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(ingest.Path, "home", lambda: tmp_path / "node-home")
    assert ingest._scan_session_files() == [] and ingest.home_session_files() == {}


# ── a Codex rollout routes by the cwd it recorded (auto-ebcb9) ──


def _rollout(mount: Path, name: str, cwd: str | None) -> Path:
    path = mount / ".codex" / "sessions" / "2026" / "05" / "02" / f"rollout-2026-05-02T10-00-00-{name}.jsonl"
    _codex(path, f"rollout {name}", cwd=cwd)
    return path


@pytest.fixture
def mapped_repo(host_home_env, monkeypatch):
    table = dict(ingest._HOST_PROJECT_TO_ORG)
    table[ingest._encode_project_cwd(f"{HOST_HOME}/workspace/widgets-ng")] = "anchore"
    monkeypatch.setattr(ingest, "_HOST_PROJECT_TO_ORG", table)
    return host_home_env


def test_a_rollout_whose_cwd_maps_to_an_org_ingests_there(mapped_repo):
    mount, _ = mapped_repo
    rollout = _rollout(mount, "dddd", f"{HOST_HOME}/workspace/widgets-ng")

    assert ingest.session_target_org(rollout) == "anchore"
    catch_up_sweep(home=True)
    assert [s["file_path"] for s in _sources("anchore")] == [
        f"{HOST_HOME}/" + str(rollout.relative_to(mount))
    ]
    assert not any(s["file_path"].endswith("dddd.jsonl") for s in _sources())


def test_a_rollout_whose_cwd_is_unmapped_ingests_into_personal(mapped_repo):
    mount, _ = mapped_repo
    rollout = _rollout(mount, "eeee", f"{HOST_HOME}/scratch")
    assert ingest.session_target_org(rollout) == "personal"


def test_a_rollout_without_a_cwd_ingests_into_personal(mapped_repo):
    mount, _ = mapped_repo
    rollout = _rollout(mount, "ffff", None)
    assert ingest.session_target_org(rollout) == "personal"


# ── only when it is asked for ──


def _own_session(tmp_path: Path) -> Path:
    run = tmp_path / "data" / "agent-runs" / "auto-of-this-test-20260501-100000"
    _claude(run / "sessions" / "-w" / "dddd.jsonl", "a session of Autonomy's")
    (run / "sessions" / ".session_meta.json").write_text(json.dumps({"org": "anchore"}))
    return run


def test_the_ordinary_sweep_leaves_the_home_alone(host_home_env, tmp_path):
    _own_session(tmp_path)
    for force in (False, True):
        result = catch_up_sweep(force=force)
        assert result["scanned"] == 1 and _sources() == [] and len(_sources("anchore")) == 1
    assert len(ingest.ingest_all_claude_code()) == 1 and _sources() == []


def test_one_sweep_doesnt_end_what_the_other_looks_after(host_home_env, tmp_path):
    """A file that is gone is not looked at again. That one is only not this sweep's."""
    mount, files = host_home_env
    run = _own_session(tmp_path)
    assert catch_up_sweep(home=True)["changed"] == 3 and catch_up_sweep()["changed"] == 1
    assert catch_up_sweep(home=True)["sealed"] == catch_up_sweep()["sealed"] == 0
    _claude(files[0], "it went on")
    _claude(run / "sessions" / "-w" / "dddd.jsonl", "this one went on too")
    assert catch_up_sweep()["changed"] == 1 and catch_up_sweep(home=True)["changed"] == 1
    files[1].unlink()
    assert catch_up_sweep()["sealed"] == 0 and catch_up_sweep(home=True)["sealed"] == 1


@pytest.mark.parametrize("yes", [False, True])
def test_it_says_what_it_would_take_in_and_waits_for_the_word(mapped_repo, monkeypatch, capsys, yes):
    from types import SimpleNamespace

    from tools.graph import cli
    mount, _ = mapped_repo
    _rollout(mount, "dddd", f"{HOST_HOME}/workspace/widgets-ng")
    monkeypatch.setattr(cli, "get_client", lambda: object())
    cli.cmd_sessions(SimpleNamespace(status=False, session=None, all=False, project=None, home=True, yes=yes, force=False,
                                     db=ingest.resolve_caller_db_path("personal")))
    said = capsys.readouterr().out
    before = said.partition("Nothing has been taken in")[0] if not yes else said.partition("scanned")[0]
    assert f"2 in {HOST_HOME}/.claude/projects" in before and f"2 in {HOST_HOME}/.codex/sessions" in before
    assert "3 go to your own space, which your other computers share" in before and "1 go to anchore" in before
    assert (len(_sources()), len(_sources("anchore"))) == ((3, 1) if yes else (0, 0))
    assert ("Nothing has been taken in" in said) is not yes and ("transcript" in before) is False


def test_a_document_is_named_and_not_opened(host_home_env, tmp_path):
    db = GraphDB(ingest.resolve_caller_db_path("personal"))
    try:
        assert ingest.ingest_document(db, "/nowhere/README.md", "# Of nowhere\n\nit is long enough")["title"] == "Of nowhere"
        native = ingest.ingest_session_file(db, host_home_env[1][0])
        name = db.get_source(native["source_id"])["file_path"]
        assert ingest.ingest_document(db, name, "# Instead of it\n\nlong enough", force=True)["status"] == "skipped"
        assert db.get_source(native["source_id"])["type"] == "session"
    finally:
        db.close()


def test_documents_are_markdown(tmp_path):
    (tmp_path / "a" / "docs").mkdir(parents=True)
    for name in ("a/README.md", "a/docs/x.md", "a/other.md", "a/key"):
        (tmp_path / name).write_text("text enough")
    names = lambda p: [str(f.relative_to(tmp_path)) for f in ingest.documents_at(tmp_path / p)]
    assert names("a") == ["a/README.md", "a/docs/x.md"] and names("a/other.md") == ["a/other.md"]
    for p in ("a/key", "nothing"):
        with pytest.raises(ValueError):
            ingest.documents_at(tmp_path / p)


def test_a_sessions_conversation_is_a_file_of_its_own_run(host_home_env, tmp_path):
    """Whatever it links to. And one that can't be read doesn't stop the others."""
    mount, files = host_home_env
    run = _own_session(tmp_path)
    projects = run / "sessions" / "-w"
    (projects / "linked.jsonl").symlink_to(files[0])
    (projects / "inside.jsonl").symlink_to("dddd.jsonl")
    (run / "sessions" / "folder").symlink_to(files[0].parent)
    (run / "sessions" / "-out").symlink_to(files[1].parent, target_is_directory=True)
    result = catch_up_sweep()
    assert result["scanned"] == 2 and "transcript" not in str(result["results"])
    assert all("host-home" not in s["file_path"] for s in _sources("anchore")) and _sources() == []


def test_a_file_that_becomes_a_link_meanwhile_is_left_out(host_home_env, tmp_path, monkeypatch):
    mount, files = host_home_env
    run = _own_session(tmp_path)
    (run / "sessions" / "-w" / "aaaa.jsonl").write_text((run / "sessions" / "-w" / "dddd.jsonl").read_text())
    find = ingest._scan_session_files

    def then_swapped():
        found = find()
        (run / "sessions" / "-w" / "aaaa.jsonl").unlink()
        (run / "sessions" / "-w" / "aaaa.jsonl").symlink_to(files[0])
        return found
    monkeypatch.setattr(ingest, "_scan_session_files", then_swapped)
    results = catch_up_sweep()["results"]
    assert sorted(r["status"] for r in results) == ["ingested", "skipped"] and len(_sources("anchore")) == 1
