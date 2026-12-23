"""A bead finished on a machine that follows dev is not merged there, because
the next update would remove the merge: it waits for the merge coordinator,
neither failed nor merged (auto-16gvd). Real repository; bd is recorded."""

from __future__ import annotations

import subprocess

import pytest

from agents import dispatch_db, dispatcher
from tools.dashboard import software_update

BEAD, BRANCH = "auto-wait1", "agent/auto-wait1"


def _git(repo, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def finished(tmp_path, monkeypatch):
    """A platform checkout, a finished bead's branch, and the bd calls made."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", BRANCH)
    (repo / "work.txt").write_text("work\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "work")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "master")

    calls: list[list[str]] = []
    monkeypatch.setattr(dispatcher, "REPO_ROOT", repo)
    monkeypatch.setattr(dispatcher, "run_bd", lambda args, *a, **k: calls.append(list(args)) or "")
    monkeypatch.setattr(dispatcher, "_retry_bd", lambda args, *a, **k: calls.append(list(args)) or "")
    monkeypatch.setattr(dispatcher, "_maybe_restart_dispatcher", lambda *_a: None)
    posts: list[tuple[list[str], str]] = []
    monkeypatch.setattr(dispatcher, "_post_dispatch_nag", lambda targets, message, **_k: (
        posts.append((targets, message)) or {"delivered": ["host-1@Home"]}))
    monkeypatch.setattr(dispatcher, "_test_posts", posts, raising=False)
    result = dispatcher.DispatchResult(
        bead_id=BEAD, exit_code=0, decision={"status": "DONE", "reason": "built it"},
        commit_hash=head, branch=BRANCH)
    return repo, head, calls, result


def test_on_dev_the_bead_waits_and_nothing_moves(finished, monkeypatch):
    repo, head, calls, result = finished
    monkeypatch.setattr(software_update, "_track_branch", lambda: "dev")
    before = _git(repo, "rev-parse", "master")

    assert dispatcher.process_decision(result) == dispatcher.AWAITING_LANDING

    assert _git(repo, "rev-parse", "master") == before
    assert _git(repo, "rev-parse", BRANCH) == head
    notes = " ".join(a for c in calls if "--append-notes" in c for a in c)
    assert "Waiting for the merge coordinator on Home" in notes
    assert BRANCH in notes and head in notes
    assert "merged:" not in notes and "Failed:" not in notes and "Blocked:" not in notes
    assert ["update", BEAD, "-s", "open"] in calls
    assert not any(c[0] == "close" for c in calls)
    assert ["update", BEAD, "--remove-label", "readiness:approved"] in calls
    assert "could be reached" not in notes
    [(targets, message)] = dispatcher._test_posts
    assert targets == ["role:merge-coordinator"]
    assert BEAD in message and BRANCH in message and head in message


@pytest.mark.parametrize("reply", [None, {"delivered": [], "offline": ["role:merge-coordinator"]}])
def test_the_bead_says_when_no_coordinator_was_told(finished, monkeypatch, reply):
    _repo, _head, calls, result = finished
    monkeypatch.setattr(software_update, "_track_branch", lambda: "dev")
    monkeypatch.setattr(dispatcher, "_post_dispatch_nag", lambda *_a, **_k: reply)

    assert dispatcher.process_decision(result) == dispatcher.AWAITING_LANDING

    notes = " ".join(a for c in calls if "--append-notes" in c for a in c)
    assert "No merge coordinator could be reached" in notes


def test_on_master_the_bead_is_merged_as_before(finished, monkeypatch):
    repo, head, calls, result = finished
    monkeypatch.setattr(software_update, "_track_branch", lambda: "master")

    assert dispatcher.process_decision(result) == "DONE"

    assert _git(repo, "merge-base", "--is-ancestor", head, "master") == ""
    assert any(c[0] == "close" for c in calls)
    assert dispatcher._test_posts == []


def test_a_waiting_run_is_not_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    dispatch_db.init_db()
    for run, status, at in (("r1", "FAILED", 1000), ("r2", dispatcher.AWAITING_LANDING, 2000)):
        dispatch_db.insert_run(
            run_id=run, bead_id=BEAD, started_at=at, completed_at=at + 1, status=status,
            reason="", decision=None, commit_hash="", branch=BRANCH, branch_base="",
            image="", container_name="", exit_code=0, output_dir="")

    assert dispatch_db.get_consecutive_failures(BEAD) == (0, 0)
    assert dispatcher._bead_preserve_retry_count(BEAD) == 0


def test_a_waiting_run_does_not_pause_the_dispatcher(finished, monkeypatch):
    *_rest, result = finished
    monkeypatch.setattr(dispatcher, "_consecutive_merge_failures", 0)
    dispatcher._update_merge_failure_counter(dispatcher.AWAITING_LANDING, result)
    assert dispatcher._consecutive_merge_failures == 0
