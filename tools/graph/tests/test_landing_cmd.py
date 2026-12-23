"""What ``graph landing`` sends for what is typed, wherever the words stand."""
from __future__ import annotations

import argparse

import pytest

from tools.graph import landing_cmd


@pytest.fixture
def typed(monkeypatch):
    sent = []
    monkeypatch.setattr(landing_cmd, "_call", lambda method, path, body=None: sent.append((path, body)) or {})
    monkeypatch.setattr(landing_cmd, "_show", lambda *_a: None)

    def run(*words):
        parser = argparse.ArgumentParser()
        landing_cmd.register(parser.add_subparsers())
        args = parser.parse_args(["landing", *words])
        args.func(args)
        [(path, body)] = sent
        return path, body
    return run


@pytest.mark.parametrize("words", [("--clear", "read in full"), ("read in full", "--clear"),
                                   ("--clear", "read", "in", "full"), ("read", "--clear", "in full")])
def test_a_clearance_takes_its_words_before_or_after(typed, words):
    assert typed("review", "r1", *words) == ("/api/landing/r1/review", {"clear": True, "text": "read in full"})


@pytest.mark.parametrize("words", [("--not-clear", "it leaks"), ("it leaks", "--not-clear")])
def test_a_refusal_keeps_its_reason(typed, words):
    assert typed("review", "r1", *words) == ("/api/landing/r1/review", {"clear": False, "text": "it leaks"})


def test_a_clearance_needs_no_words_and_a_refusal_does(typed):
    with pytest.raises(SystemExit, match="Say what is wrong"):
        typed("review", "r1", "--not-clear")
    assert typed("review", "r1", "--clear")[1] == {"clear": True, "text": ""}


@pytest.mark.parametrize("words", [("--clear", "--not-clear"), ()])
def test_a_review_says_one_of_the_two(typed, words):
    with pytest.raises(SystemExit):
        typed("review", "r1", *words)


@pytest.mark.parametrize("words", [("wide pass", "--passed", "5", "--failed", "1"),
                                   ("--passed", "5", "--failed", "1", "--note", "wide", "pass")])
def test_a_test_report_says_which(typed, words):
    assert typed("tested", "r1", *words) == ("/api/landing/r1/tested", {"passed": 5, "failed": 1, "text": "wide pass"})


@pytest.fixture
def handed_in(typed, tmp_path, monkeypatch):
    """The note of a request for the commits that change these files, each
    named in order; a name twice puts it back as it was. ``pick`` chooses."""
    import subprocess

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t", "-c",
                               "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "before")
    monkeypatch.chdir(tmp_path)

    def run(*paths, pick=slice(None), repo="autonomy"):
        monkeypatch.setattr("agents.capabilities.github.bin.worktree_repo.repo_name", lambda: repo)
        shas = []
        for path in paths:
            file = tmp_path / path
            if file.exists():
                file.unlink()
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("x\n")
            git("add", "-A")
            git("commit", "-q", "-m", path)
            shas.append(git("rev-parse", "HEAD"))
        return typed("request", *shas[pick], "--note", "please read")[1]["note"].splitlines()
    return run


ALL = ("What it restarts: full restart of every service, but not of the terminals while a session is at work"
       " (because of docker-compose.yml)")


def test_a_request_says_first_what_it_restarts(handed_in):
    assert handed_in("README.md", "docker-compose.yml", "tools/dashboard/x.py") == [ALL, "please read"]


def test_what_one_commit_brings_and_a_later_one_takes_out_does_not_count(handed_in):
    """As the updater sees it: before against after (2026-12-23, seven commits)."""
    assert handed_in("docker-compose.yml", "tools/dashboard/x.py", "docker-compose.yml")[0] == "What it restarts: hand-over"


def test_of_commits_that_do_not_follow_one_another_it_says_at_most(handed_in):
    assert handed_in("docker-compose.yml", "tools/dashboard/x.py", "README.md", pick=slice(None, None, 2))[0] == (
        ALL.replace("restarts: ", "restarts: at most: "))


def test_another_repository_gets_no_such_line(handed_in):
    assert handed_in("docker-compose.yml", repo="website") == ["please read"]


def test_the_list_shows_it_too(capsys):
    item = {"id": "r1", "state": "waiting", "author": "a", "commits": [], "landed": [], "missing": [],
            "reviews": [], "tests": [], "note": "What it restarts: hand-over\nplease read"}
    landing_cmd._show(item)
    assert "What it restarts: hand-over" in (said := capsys.readouterr().out) and "please read" not in said
    landing_cmd._show({**item, "note": "an old one"})
    assert "an old one" not in capsys.readouterr().out
