"""A finished task whose work this computer can't merge: said once, kept, and
never done again. A conflict with other work is still tried again. Real git."""
import subprocess

import pytest

from agents import dispatcher as disp
from agents import workspace_manager


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """The platform's checkout as an installation has it, with a finished task
    on a branch and other work on master since."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo,
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(name, text):
        (repo / name).write_text(text)
        git("add", name)
        git("commit", "-qm", f"{name} {text}")
    repo = tmp_path / "app"
    repo.mkdir()
    git("init", "-q", "-b", "master")
    commit("shared", "start")
    git("checkout", "-q", "-b", "agent/auto-1")
    commit("work", "mine")
    commit("shared", "mine")
    git("checkout", "-q", "master")
    (repo / "VERSION").write_text("1")
    for module in (disp, workspace_manager):
        monkeypatch.setattr(module, "REPO_ROOT", repo)
    monkeypatch.setattr(disp.tasks_rest, "resting", lambda: False)
    monkeypatch.setattr(disp, "moving_branch_followed", lambda: None)
    monkeypatch.setattr(disp, "_consecutive_merge_failures", 0)
    monkeypatch.setattr(disp, "_maybe_restart_dispatcher", lambda *_a: None)
    said, released = [], []
    monkeypatch.setattr(disp, "run_bd", lambda args, **_k: said.append(args) or "")
    monkeypatch.setattr(disp, "release_bead", lambda *a: released.append(a) or True)

    def end():
        result = disp.DispatchResult("auto-1", 0, {"status": "DONE", "reason": "done"}, commit_hash=git("rev-parse", "agent/auto-1"),
                                     branch="agent/auto-1")
        status = disp.process_decision(result)
        disp._update_merge_failure_counter(status, result)
        return status, released[-1][2], result
    end.git, end.commit, end.repo, end.said, end.released = git, commit, repo, said, released
    return end


@pytest.mark.parametrize("why", ["a file in the way", "git fails"])
def test_what_this_computer_cannot_merge_is_kept_and_said_once(checkout, monkeypatch, why):
    if why == "git fails":
        checkout.commit("other", "theirs")
        (checkout.repo / ".git/hooks").mkdir(exist_ok=True)
        real = disp._git_here
        monkeypatch.setattr(disp, "_git_here", lambda args, **k: subprocess.CompletedProcess(args, 128, "", "No space left on device")
                            if args[0] == "merge" and "--abort" not in args else real(args, **k))
    else:
        (checkout.repo / "work").write_text("somebody's own")
    before = checkout.git("rev-parse", "master")
    status, reason, result = checkout()
    assert status == "BLOCKED" and result.not_merged_here and "The work is finished" in reason and "agent/auto-1" in reason
    assert ("No space left" in reason) is (why == "git fails")
    assert len(checkout.released) == 1 and "merge" not in str(checkout.said).lower()      # release_bead says it
    assert checkout.git("rev-parse", "master") == before and checkout.git("rev-parse", "agent/auto-1") == result.commit_hash
    assert why == "git fails" or (checkout.repo / "work").read_text() == "somebody's own"
    assert disp._consecutive_merge_failures == 1             # three in a row still stop the queue


def test_a_conflict_with_other_work_is_tried_again(checkout):
    checkout.commit("shared", "theirs")
    status, reason, result = checkout()
    assert status == "MERGE_FAILED" and "Merge conflict" in reason and "shared" in reason and not result.not_merged_here
    assert checkout.git("status", "--porcelain") == "?? VERSION"


def test_a_file_of_the_installation_is_not_somebodys_change(checkout, capsys):
    status, _reason, _r = checkout()
    assert status == "DONE" and "stash" not in capsys.readouterr().out and (checkout.repo / "VERSION").exists()


def test_a_change_somebody_made_is_there_again_after_the_merge(checkout):
    checkout.commit("mine too", "a")
    (checkout.repo / "mine too").write_text("changed")
    status, _reason, _r = checkout()
    assert status == "DONE" and (checkout.repo / "mine too").read_text() == "changed" and (checkout.repo / "work").exists()
