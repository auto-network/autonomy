"""Whether a repository is public is GitHub's to say, before a token is asked
for (seen 2026-12-24: a new computer was told to add one for a public one)."""

from __future__ import annotations

import subprocess
import threading
import time

from pathlib import Path

import pytest

from agents import public_repos, workspace_manager as wm

REAL_ASK = public_repos._ask_github


@pytest.fixture(autouse=True)
def nothing_known(monkeypatch):
    monkeypatch.setattr(public_repos, "_answers", {})
    monkeypatch.setattr(public_repos, "_asked", {})


def _github(monkeypatch, **says):
    """GitHub's answers by the repository's name; the questions it got."""
    asked = []

    def answer(slug):
        asked.append(slug)
        return says.get(slug.split("/")[1])
    monkeypatch.setattr(public_repos, "_ask_github", answer)
    return asked


def test_an_answer_holds_for_an_hour_and_none_is_asked_again(monkeypatch):
    asked = _github(monkeypatch, open=True, closed=False)
    every = {"library/open": True, "library/closed": False, "library/silent": None}
    assert public_repos.ask(every, within=2) == public_repos.ask(every, within=2) == every
    assert sorted(asked) == ["library/closed", "library/open", "library/silent", "library/silent"]
    monkeypatch.setattr(public_repos, "HOLDS_S", 0)
    public_repos.ask(["library/open"], within=2)
    assert asked.count("library/open") == 2


def test_the_page_does_not_wait_for_a_slow_one_and_has_it_next_time(monkeypatch):
    go, asked = threading.Event(), []
    monkeypatch.setattr(public_repos, "_ask_github", lambda slug: asked.append(slug) or go.wait(5))
    began = time.monotonic()
    assert public_repos.ask(["library/slow"], within=0.05) == {"library/slow": None}
    assert public_repos.ask(["library/slow"], within=0.05) == {"library/slow": None}
    assert time.monotonic() - began < 2
    go.set()
    assert public_repos.ask(["library/slow"], within=2) == {"library/slow": True} and asked == ["library/slow"]


def test_what_is_no_repository_is_never_asked(monkeypatch):
    asked = _github(monkeypatch)
    odd = ["--upload-pack=x/y", "library", "library/a/b", "li brary/x", "@evil.example/x", "library/x\n", ""]
    assert set(public_repos.ask(odd, within=1).values()) == {None} and asked == []


@pytest.mark.parametrize("git_says, public", [
    (None, True),
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", False),
    ("fatal: unable to access 'https://github.com/': Could not resolve host: github.com", None),
])
def test_github_is_asked_with_no_sign_in_of_this_computer(monkeypatch, git_says, public):
    calls = []

    def git(args, **kw):
        calls.append((args, kw))
        if git_says:
            raise wm.WorkspaceError(git_says)
        return ""
    monkeypatch.setattr(wm, "_run_git", git)
    assert REAL_ASK("library/widgets") is public
    [(args, kw)] = calls
    assert args == ["ls-remote", "https://github.com/library/widgets.git", "HEAD"]
    assert kw["env"] == wm._no_sign_in_env()


def test_a_start_tells_what_it_saw(monkeypatch, tmp_path):
    """So the page is right at once after it, whatever was held before."""
    from agents.tests.test_workspace_manager import MAPPED, PRIVATE, _library

    _library(monkeypatch, rows=MAPPED)
    _github(monkeypatch)
    url, says = "git@github.com:library/widgets.git", [PRIVATE]

    def git(args, **kw):
        if args[0] == "clone" and says[0]:
            raise wm.WorkspaceError(says[0])
        if args[0] == "clone":
            subprocess.run(["git", "init", "-q", args[-1]], check=True)
        return ""
    monkeypatch.setattr(wm, "_run_git", git)
    public_repos.saw("library/widgets", True)
    with pytest.raises(wm.SecretNeeded):
        wm.ensure_managed_clone(url, repos_dir=tmp_path, org="library")
    assert public_repos.ask(["library/widgets"], within=0) == {"library/widgets": False}
    says[0] = None
    wm.ensure_managed_clone(url, repos_dir=tmp_path, org="library")
    assert public_repos.ask(["library/widgets"], within=0) == {"library/widgets": True}
