"""A failing run answers "is this mine?" from history instead of a rerun."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools.agent_test.environment import git_context, is_ancestor
from tools.agent_test.timing import repository_identity
from tools.agent_test import timing
from tools.agent_test.verdicts import classify, classify_failures, summary_line

NOW = 1_800_000_000.0
MASTER_OLD, MASTER, BRANCH, NEWER, OTHER = ("a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40)
# Ancestry of a small graph: MASTER_OLD -> MASTER -> BRANCH (this session),
# MASTER -> NEWER (master tip the branch lacks); OTHER is someone's branch.
_EDGES = {
    MASTER_OLD: {MASTER_OLD, MASTER, BRANCH, NEWER},
    MASTER: {MASTER, BRANCH, NEWER},
    BRANCH: {BRANCH},
    NEWER: {NEWER},
    OTHER: {OTHER},
}


def ancestor(a: str, b: str) -> bool | None:
    return b in _EDGES[a] if a in _EDGES else None


CONTEXT = {
    "session": "auto-me", "commit": BRANCH, "base_commit": MASTER,
    "base_ref": "master", "base_tip": NEWER, "dirty": True,
}


def obs(outcome, *, commit="", dirty=False, session="auto-other", ago=3600.0, base=""):
    return {
        "outcome": outcome, "commit": commit, "base_commit": base, "dirty": dirty,
        "session": session, "recorded_at": NOW - ago, "run_id": "r", "duration_seconds": 1.0,
    }


def verdict(history, context=CONTEXT):
    return classify(history, context, ancestor, now=NOW)


def test_fails_on_master_names_the_commit_and_session():
    result = verdict([obs("failed", commit=MASTER, session="auto-x", ago=7200)])
    assert result["verdict"] == "fails_on_master"
    assert MASTER[:10] in result["text"] and "auto-x" in result["text"] and "2h" in result["text"]


def test_a_pass_on_master_the_branch_contains_makes_it_yours():
    assert verdict([obs("passed", commit=MASTER)])["verdict"] == "yours"


def test_a_pass_on_newer_master_says_sync():
    result = verdict([obs("passed", commit=NEWER), obs("failed", commit=MASTER, ago=9000)])
    assert result["verdict"] == "behind"
    assert "graph worktree sync" in result["text"]


def test_newest_master_result_wins():
    history = [obs("failed", commit=NEWER, ago=60), obs("passed", commit=MASTER, ago=9000)]
    assert verdict(history)["verdict"] == "fails_on_master"


def test_same_commit_passing_and_failing_is_flaky():
    history = [obs("passed", commit=OTHER), obs("failed", commit=OTHER, ago=7200)]
    assert verdict(history)["verdict"] == "flaky"


def test_this_clean_run_failing_where_it_passed_before_is_flaky():
    clean = CONTEXT | {"dirty": False}
    assert verdict([obs("passed", commit=BRANCH, session="auto-me")], clean)["verdict"] == "flaky"


def test_testing_master_itself_is_a_master_failure():
    on_master = CONTEXT | {"commit": MASTER, "dirty": False}
    assert verdict([], on_master)["verdict"] == "fails_on_master"


def test_a_commit_unknown_locally_counts_as_master_when_it_was_its_own_base():
    unknown = "f" * 40
    result = verdict([obs("failed", commit=unknown, base=unknown)])
    assert result["verdict"] == "fails_on_master"


def test_dirty_results_are_not_commit_evidence():
    history = [obs("passed", commit=MASTER, dirty=True, ago=60)]
    assert verdict(history)["verdict"] == "last_passed"
    assert "uncommitted code" in verdict(history)["text"]


def test_failures_in_other_sessions_today():
    history = [
        obs("failed", commit=OTHER, session="auto-b", ago=600),
        obs("failed", dirty=True, session="auto-c", ago=1200),
        obs("failed", dirty=True, session="auto-d", ago=200_000),
    ]
    result = verdict(history)
    assert result["verdict"] == "failing_elsewhere"
    assert "2 other session(s)" in result["text"] and "auto-b" in result["text"]


def test_own_failures_are_not_elsewhere():
    history = [obs("failed", dirty=True, session="auto-me")]
    assert verdict(history)["verdict"] == "no_history"


def test_no_history():
    assert verdict([])["verdict"] == "no_history"


def test_classify_failures_attaches_history_and_counts():
    failures = [{"nodeid": "t::a"}, {"nodeid": "t::b"}, {"nodeid": "t::unqueried"}]
    histories = {"t::a": [obs("failed", commit=MASTER)], "t::b": [obs("passed", commit=MASTER)]}
    counts = classify_failures(failures, histories, CONTEXT, ancestor, now=NOW)
    assert counts == {"fails_on_master": 1, "yours": 1}
    assert failures[0]["history"]["verdict"] == "fails_on_master"
    assert "history" not in failures[2]
    assert summary_line(counts) == "1 passed on master code this branch contains; 1 also fail on master"


# --- git: code state and repository identity -------------------------------

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def upstream(tmp_path: Path) -> Path:
    repo = tmp_path / "upstream"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "remote.origin.url", "git@github.test:acme/widget.git")
    (repo / "a.py").write_text("A = 1\n")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m", "one")
    return repo


def test_git_context_records_head_base_and_dirtiness(upstream: Path):
    master = _git(upstream, "rev-parse", "HEAD")
    _git(upstream, "checkout", "-q", "-b", "feature")
    (upstream / "a.py").write_text("A = 2\n")
    _git(upstream, "commit", "-q", "-am", "two")
    context = git_context(upstream)
    assert context["commit"] == _git(upstream, "rev-parse", "HEAD")
    assert context["base_commit"] == master and context["base_ref"] == "master"
    assert context["dirty"] is False
    (upstream / "new.py").write_text("")
    assert git_context(upstream)["dirty"] is True
    assert is_ancestor(upstream, master, context["commit"]) is True
    assert is_ancestor(upstream, "f" * 40, master) is None


def test_clones_share_the_repository_identity(upstream: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(timing, "HOME_REPOSITORIES", (upstream,))
    assert repository_identity(upstream) == "github.test/acme/widget"
    clone = tmp_path / "master-check"
    subprocess.run(["git", "clone", "-q", str(upstream), str(clone)], check=True)
    assert repository_identity(clone) == "github.test/acme/widget"
    orphan = tmp_path / "orphan"
    orphan.mkdir()
    _git(orphan, "init", "-q")
    _git(orphan, "fetch", "-q", str(upstream), "master")
    _git(orphan, "checkout", "-q", "FETCH_HEAD")
    assert repository_identity(orphan) == "github.test/acme/widget"
    monkeypatch.setattr(timing, "HOME_REPOSITORIES", ())
    assert repository_identity(orphan).startswith("root:")


# --- worker: verdicts reach the counts and the notification ---------------

def test_worker_folds_verdicts_into_counts_and_notification(monkeypatch, tmp_path: Path):
    from tools.agent_test import worker

    requests = []

    def fake_request(action, **payload):
        requests.append((action, payload))
        return {"ok": True, "nodes": {
            "t::master": [obs("failed", commit=MASTER, session="auto-x")],
            "t::mine": [obs("passed", commit=MASTER)],
        }}

    monkeypatch.setattr(worker, "duration_request", fake_request)
    monkeypatch.setattr(worker, "is_ancestor", lambda _repo, a, b: ancestor(a, b))
    monkeypatch.setenv("AUTONOMY_SESSION", "auto-me")
    manifest = {
        "run_id": "at-1", "repository": "github.test/acme/widget",
        "git": {k: CONTEXT[k] for k in ("commit", "base_commit", "base_ref", "base_tip", "dirty")},
    }
    failures = [
        {"nodeid": "t::master", "classification": "new"},
        {"nodeid": "t::mine", "classification": "new"},
    ]
    summary = {"failed": 2, "errors": 0, "passed": 0, "new_failures": 2, "known_failures": 0}
    state = worker._history_verdicts(tmp_path, manifest, failures, summary)
    assert requests == [("failure_history", {
        "repository": "github.test/acme/widget",
        "nodeids": ["t::master", "t::mine"], "exclude_run_id": "at-1",
    })]
    assert state == {"state": "classified", "verdicts": {"fails_on_master": 1, "yours": 1}}
    assert summary["new_failures"] == 1 and summary["known_failures"] == 1
    assert [f["classification"] for f in failures] == ["known", "new"]
    text = worker._notification_text("at-1", "failed", summary, 1.0, failures)
    assert text.index("t::mine") < text.index("t::master")  # yours first
    assert "do not re-run these on master" in text


def test_worker_without_history_keeps_the_local_classification(monkeypatch, tmp_path: Path):
    from tools.agent_test import worker

    monkeypatch.setattr(worker, "duration_request", lambda *_a, **_k: {"ok": False, "error": "down"})
    failures = [{"nodeid": "t::a", "classification": "new"}]
    summary = {"failed": 1, "errors": 0, "passed": 0, "new_failures": 1, "known_failures": 0}
    state = worker._history_verdicts(tmp_path, {"run_id": "r"}, failures, summary)
    assert state["state"] == "unavailable" and summary["new_failures"] == 1
    assert "History:" not in worker._notification_text("r", "failed", summary, 1.0, failures)
