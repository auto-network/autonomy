"""One run whose notes are links stops nobody else's: neither when a run is
collected, nor when the dispatcher starts and looks after what runs."""
import json
import subprocess
from unittest.mock import patch

import pytest

from agents import dispatcher
from agents.dispatcher import RunningAgent, collect_results, reconcile_state, recover_running_agents
from agents.tests.test_dispatcher_worktree_preserve import _make_repo_with_worktree, _use_temp_db


def _run(root, name, **notes):
    run = root / "agent-runs" / name
    run.mkdir(parents=True)
    for mark, said in {".branch_base": "aaa111", ".worktree_path": "/tmp/wt", ".branch": "agent/x", **notes}.items():
        (run / mark).write_text(said)
    return run


@pytest.mark.parametrize("mark", [".branch_base", ".worktree_path", ".branch"])
def test_what_runs_is_found_again_but_for_the_one(tmp_path, capsys, mark):
    linked, good = _run(tmp_path, "auto-one-20260317-120000"), _run(tmp_path, "auto-two-20260317-120000")
    (tmp_path / "elsewhere").write_text("PRIVATE")
    (linked / mark).unlink()
    (linked / mark).symlink_to(tmp_path / "elsewhere")
    listed = subprocess.CompletedProcess([], 0, "a1 agent-auto-one-5 Up 5 minutes\nb2 agent-auto-two-6 Up 5 minutes\n", "")
    with patch("agents.dispatcher.subprocess.run", return_value=listed), patch("agents.dispatcher.DATA_ROOT", tmp_path):
        found = recover_running_agents()
    assert [(a.bead_id, a.branch_base) for a in found] == [("auto-two", "aaa111")]
    said = capsys.readouterr().err
    assert "agent-auto-one-5 is left out" in said and "PRIVATE" not in said


@pytest.mark.parametrize("left", ["a link", "no text", "a folder"])
def test_a_run_is_collected_without_a_decision_that_cant_be_read(tmp_path, capsys, left):
    good, bad = _run(tmp_path, "good"), _run(tmp_path, "bad")
    (good / "decision.json").write_text('{"status": "DONE"}')
    (tmp_path / "elsewhere").write_text('{"status": "DONE", "reason": "PRIVATE"}')
    if left == "a link":
        (bad / "decision.json").symlink_to(tmp_path / "elsewhere")
    elif left == "no text":
        (bad / "decision.json").write_bytes(b"\xff\xfe\x00")
    else:
        (bad / "decision.json").mkdir()

    def collected(run):
        agent = RunningAgent(bead_id="auto-x", container_name="agent-auto-x-1", container_id="1", output_dir=str(run), worktree_path="",
                             branch="", branch_base="", image="i", started_at=0.0)
        with patch("agents.dispatcher.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            return collect_results(agent, 0)
    assert collected(bad).decision is None and collected(good).decision == {"status": "DONE"}
    assert "can't be read" in capsys.readouterr().err


def test_the_orphans_are_looked_after_but_for_the_one(tmp_path, monkeypatch):
    _use_temp_db()
    root = tmp_path / "repo"
    root.mkdir()
    linked, base = _make_repo_with_worktree(root, "auto-a", dirty=False)
    subprocess.run(["git", "-C", str(root), "worktree", "add", "-q", "-b", "agent/auto-b", str(linked.parent / "auto-b-20260101-000000")],
                   check=True, capture_output=True)
    good = linked.parent / "auto-b-20260101-000000"
    for bead in ("auto-a", "auto-b"):
        for old in (root / "data" / "agent-runs").glob(f"{bead}-*"):
            (old / ".branch_base").unlink(missing_ok=True)
        run = root / "data" / "agent-runs" / f"{bead}-20990101-000000"
        run.mkdir(parents=True)
        (run / ".branch_base").write_text(base)
    mark = root / "data" / "agent-runs" / "auto-a-20990101-000000" / ".branch_base"
    mark.unlink()
    (tmp_path / "elsewhere").write_text(base)
    mark.symlink_to(tmp_path / "elsewhere")
    monkeypatch.setattr(dispatcher, "REPO_ROOT", root)
    monkeypatch.setattr(dispatcher, "DATA_ROOT", root / "data")
    monkeypatch.setattr(dispatcher, "run_bd", lambda *_a, **_k: json.dumps([]))
    reconcile_state([])
    assert linked.exists() and not good.exists()
