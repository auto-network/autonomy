"""graph disclosure scan|check: what is asked before anything becomes public."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from tools.disclosure.scan_key import scan_key
from tools.graph import cli, disclosure_cmd

STOP = {"verdict": "blocked", "findings": [
    {"severity": "BLOCKER", "category": "C7", "location": "a.py:1", "summary": "a real report"}]}


def _git(repo, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    shas = []
    for name in "abc":
        (tmp_path / name).write_text("x\n")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", f"add {name}")
        shas.append(_git(tmp_path, "rev-parse", "HEAD"))
    keys = [scan_key(tmp_path, sha) for sha in shas]
    state = SimpleNamespace(shas=shas, keys=keys, verdicts={}, waiting=[], jobs=[])

    def dashboard(method, path, payload=None, *, timeout=15):
        if path == "/api/disclosure/verdicts":
            return {"verdicts": {k: v for k, v in state.verdicts.items() if k in payload["keys"]},
                    "waiting": [k for k in payload["keys"] if k in state.waiting]}
        if path == "/api/disclosure/lift":
            state.verdicts[payload["key"]]["lifted"] = {"by": "auto-r@SJC", "why": payload["why"], "at": "x"}
            return {"lifted": payload["key"], "by": "auto-r@SJC"}
        assert (method, path) == ("POST", "/api/librarians/jobs")
        state.jobs.append(payload)
        return {"job_id": "j"}

    monkeypatch.setattr(cli, "_dashboard_json", dashboard)
    monkeypatch.setattr("agents.capabilities.github.bin.worktree_repo.repo_name", lambda: "autonomy")
    monkeypatch.setenv("AUTONOMY_SESSION", "auto-landing")
    monkeypatch.chdir(tmp_path)
    return state


def _check(*commits) -> int:
    with pytest.raises(SystemExit) as done:
        disclosure_cmd.cmd_check(SimpleNamespace(commits=list(commits)))
    return done.value.code


def test_check_passes_only_when_every_commit_is_clear(world, capsys):
    first, last = world.shas[0], world.shas[2]
    world.verdicts[world.keys[1]] = {"verdict": "clear"}
    assert _check(f"{first}..{last}") == 1
    assert "not judged yet" in capsys.readouterr().out
    world.verdicts[world.keys[2]] = STOP
    assert _check(f"{first}..{last}") == 1
    assert "BLOCKER C7 at a.py:1: a real report" in capsys.readouterr().out
    world.verdicts[world.keys[2]] = {"verdict": "clear"}
    assert _check(f"{first}..{last}") == 0
    assert _check(world.shas[1], last) == 0


def test_nothing_or_nonsense_is_never_clear(world):
    assert _check(f"{world.shas[0]}..{world.shas[0]}") == 2
    assert _check("no-such-commit") == 2
    assert _check("--all") == 2


def test_an_unreadable_answer_is_never_clear(world, monkeypatch):
    monkeypatch.setattr(cli, "_dashboard_json", lambda *_a, **_k: {"error": "down"})
    assert _check(world.shas[0]) == 2


def test_scan_queues_one_job_for_what_is_not_judged_oldest_first(world, capsys):
    world.verdicts[world.keys[1]] = STOP
    disclosure_cmd.cmd_scan(SimpleNamespace(commits=world.shas, author="auto-author"))
    [job] = world.jobs
    assert job["job_type"] == "disclosure_scan"
    assert job["payload"] == {
        "session": "auto-author", "clone_session": "auto-landing", "repo": "autonomy",
        "commits": [{"sha": world.shas[n], "key": world.keys[n]} for n in (0, 2)]}
    assert "2 commit(s) queued for the check, 1 already judged" in capsys.readouterr().out


def test_scan_does_not_queue_again_what_waits_already(world, capsys):
    """The check is asked for each time something is laid on the next version
    (2026-12-24: the same seven commits waited three times)."""
    world.verdicts.update({world.keys[0]: {"verdict": "clear"}, world.keys[1]: {"verdict": "clear", "again": True}})
    world.waiting = world.keys[1:]
    disclosure_cmd.cmd_scan(SimpleNamespace(commits=world.shas, author=None))
    assert world.jobs == []
    assert "0 commit(s) queued for the check, 1 already judged, 2 already waiting for it" in capsys.readouterr().out


def test_scan_of_judged_commits_queues_nothing(world):
    world.verdicts.update({key: {"verdict": "clear"} for key in world.keys})
    disclosure_cmd.cmd_scan(SimpleNamespace(commits=world.shas, author=None))
    assert world.jobs == []


def test_the_commands_are_registered():
    done = subprocess.run(["python3", "-m", "tools.graph", "disclosure", "check", "--help"],
                          cwd=disclosure_cmd.Path(__file__).resolve().parents[3], capture_output=True, text=True)
    assert done.returncode == 0 and "clear verdict" in done.stdout


def test_a_commit_that_waits_for_its_second_reader_is_not_clear(world, capsys):
    half = {"verdict": "clear", "findings": [], "waits_for_second": True}
    world.verdicts.update({world.keys[0]: {**half, "queued": True}, world.keys[1]: {**half, "queued": False},
                           world.keys[2]: {"verdict": "clear", "findings": []}})
    world.waiting = [world.keys[0]]
    assert _check(*world.shas) == 1
    out = capsys.readouterr().out
    assert out.count("not judged yet by its second reader") == 2 and "1 of 3 clear" in out
    disclosure_cmd.cmd_scan(SimpleNamespace(commits=world.shas, author=None))
    [job] = world.jobs                                  # only the one whose job was lost
    assert [c["key"] for c in job["payload"]["commits"]] == [world.keys[1]]


def test_a_lifted_stop_is_clear_and_says_who_lifted_it(world, capsys):
    world.verdicts[world.keys[0]] = {**STOP, "lifted": {"by": "auto-r@SJC", "why": "It is made up.", "at": "x"}}
    assert _check(world.shas[0]) == 0
    assert "a false alarm, says auto-r@SJC: It is made up." in capsys.readouterr().out


def test_lifting_the_stop_of_a_document_asks_its_second_reader(world, capsys):
    world.verdicts.update({world.keys[0]: {**STOP}, world.keys[1]: {
        **STOP, "session": "auto-told", "waits_for_second": True, "queued": False}})
    disclosure_cmd.cmd_lift(SimpleNamespace(commit=world.shas[0], why="It is made up."))
    assert world.jobs == [] and "lifted by auto-r@SJC" in capsys.readouterr().out
    disclosure_cmd.cmd_lift(SimpleNamespace(commit=world.shas[1], why="It is made up."))
    [job] = world.jobs
    assert [c["key"] for c in job["payload"]["commits"]] == [world.keys[1]] and job["payload"]["session"] == "auto-told"


def test_scan_asks_again_for_what_older_rules_judged(world, capsys):
    stopped_today, stopped_before, cleared_before = world.keys
    world.verdicts.update({stopped_today: {**STOP, "again": False}, stopped_before: {**STOP, "again": True},
                           cleared_before: {"verdict": "clear", "again": True}})
    disclosure_cmd.cmd_scan(SimpleNamespace(commits=world.shas, author=None))
    [job] = world.jobs
    assert [c["key"] for c in job["payload"]["commits"]] == [stopped_before, cleared_before]
    assert "2 of those queued were judged by older rules" in capsys.readouterr().out
    assert _check(*world.shas) == 1                     # until it is judged again, it stays stopped
    out = capsys.readouterr().out
    assert out.count("The rules have changed since") == 2 and "cleared, but by older rules" in out and "0 of 3 clear" in out
