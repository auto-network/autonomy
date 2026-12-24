"""A computer where nobody has given git a name merges a finished task all the
same, also when the code has moved on meanwhile."""
from __future__ import annotations

import subprocess

import pytest

from agents import dispatcher, git_safe, tasks_rest
from agents import workspace_manager as wm


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """The platform's checkout as an installation has it: no name, a file of its own beside the code."""
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("AUTHOR", "COMMITTER"):
        for what in ("NAME", "EMAIL"):
            monkeypatch.delenv(f"GIT_{name}_{what}", raising=False)
    monkeypatch.delenv("EMAIL", raising=False)
    place = tmp_path / "app"

    def git(*args, name="Maya"):
        said = ["-c", f"user.name={name}", "-c", "user.email=maya@shed.example"] if name else []
        return subprocess.run(["git", *said, *args], cwd=place, check=True, capture_output=True, text=True).stdout.strip()

    def commit(file):
        (place / file).write_text(file)
        git("add", file)
        git("commit", "-q", "-m", file)
    place.mkdir()
    git("init", "-q", "-b", "master")
    commit("first")
    git("checkout", "-q", "-b", "agent/shed-1")
    commit("task")
    git("checkout", "-q", "master")
    commit("meanwhile")
    (place / "VERSION").write_text("1")
    monkeypatch.setattr(wm, "REPO_ROOT", place)
    monkeypatch.setattr(dispatcher, "REPO_ROOT", place)
    monkeypatch.setattr(tasks_rest, "resting", lambda: False)
    git.place = place
    return git


def test_a_finished_task_is_merged_into_code_that_has_moved_on(checkout):
    assert dispatcher.merge_branch("agent/shed-1", "shed-1", "done") == (True, "")
    assert checkout("log", "-1", "--format=%an <%ae> %P").startswith("Autonomy <autonomy@localhost.invalid> ")
    assert (checkout.place / "task").is_file() and (checkout.place / "meanwhile").is_file()
    assert (checkout.place / "VERSION").read_text() == "1" and checkout("stash", "list") == ""


def test_a_name_somebody_gave_the_checkout_stays(checkout):
    git_safe.write_setting(checkout.place, "user.name", "Maya")
    git_safe.write_setting(checkout.place, "user.email", "maya@shed.example")
    assert dispatcher.merge_branch("agent/shed-1", "shed-1", "done")[0]
    assert checkout("log", "-1", "--format=%an <%ae>") == "Maya <maya@shed.example>"


@pytest.mark.parametrize("said,then", [
    ("[user]\n\tname = Maya\n\temail = maya@shed.example\n", "Maya <maya@shed.example>"),
    ("[user]\n\tname = Maya\n", "Maya <autonomy@localhost.invalid>")])
def test_a_name_among_the_users_own_settings_stays(checkout, tmp_path, said, then):
    (tmp_path / ".gitconfig").write_text(said)
    assert dispatcher.merge_branch("agent/shed-1", "shed-1", "done")[0]
    assert checkout("log", "-1", "--format=%an <%ae>") == then
