"""A new person's commits carry their own name, and an address only where it is
known which one may go out."""
from __future__ import annotations

import io
import json
import subprocess

import pytest

from agents import commit_author
from agents import workspace_manager as wm

GITHUB = "git@github.com:shed/tools.git"


@pytest.fixture
def maya(monkeypatch):
    """Somebody is set up here; GitHub knows the token's account."""
    from agents.capabilities.github import service
    from tools.dashboard import personal_profile
    asked = []

    def urlopen(request, timeout):
        asked.append(request.full_url)
        return io.BytesIO(json.dumps({"id": 4711, "login": "maya-j", "email": "maya@private.example"}).encode())
    monkeypatch.setattr(commit_author, "_known", {})
    monkeypatch.setattr(commit_author, "_asked_in_vain", {})
    monkeypatch.setattr(commit_author.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(personal_profile, "get_effective_profile", lambda: {"display_name": "Maya Johnson"})
    monkeypatch.setattr(service, "github_token_for_owner", lambda owner, *, org: f"token-{owner}-{org}")
    return asked


def test_on_github_it_is_the_address_github_offers_and_not_the_mailbox(maya):
    assert commit_author.of("shed", GITHUB) == ("Maya Johnson", "4711+maya-j@users.noreply.github.com")
    commit_author.of("shed", GITHUB)
    assert len(maya) == 1                                               # asked once


@pytest.mark.parametrize("url", ["/data/workspace-repos/shed/w1", "https://git.example/shed/tools.git"])
def test_anywhere_else_the_address_is_none_and_says_so(maya, url):
    name, email = commit_author.of("shed", url)
    assert (name, email) == ("Maya Johnson", "maya.johnson@localhost.invalid") and commit_author.is_none(email) and maya == []


@pytest.mark.parametrize("answer", [{"id": "x", "login": "maya"}, {"id": 1, "login": "a>b"}, {}, []])
def test_no_token_and_no_sensible_answer_are_no_address(maya, monkeypatch, answer):
    from agents.capabilities.github import service
    monkeypatch.setattr(commit_author.urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(json.dumps(answer).encode()))
    assert commit_author.is_none(commit_author.of("shed", GITHUB)[1])

    def none(owner, *, org):
        raise service.GithubCredentialError("no token", owner=owner)
    monkeypatch.setattr(service, "github_token_for_owner", none)
    assert commit_author.is_none(commit_author.of("shed", GITHUB)[1])


def test_a_github_that_gives_no_answer_is_waited_for_once_in_five_minutes(maya, monkeypatch):
    tried, now, answers = [], [1000.0], commit_author.urllib.request.urlopen

    def silent(*_a, **_k):
        tried.append(1)
        raise TimeoutError
    monkeypatch.setattr(commit_author.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(commit_author.urllib.request, "urlopen", silent)
    for _ in range(3):
        assert commit_author.is_none(commit_author.of("shed", GITHUB)[1])
    assert len(tried) == 1
    monkeypatch.setattr(commit_author.urllib.request, "urlopen", answers)
    now[0] += 301
    assert commit_author.of("shed", GITHUB)[1] == "4711+maya-j@users.noreply.github.com"


@pytest.mark.parametrize("shown,name,address", [
    ("Zoë  Müller", "Zoë Müller", "zoe.muller"), ("李小龙", "李小龙", "somebody"), ("A <b@c>\nD", "A b@c D", "a.b.c.d")])
def test_a_name_as_git_takes_it(maya, monkeypatch, shown, name, address):
    from tools.dashboard import personal_profile
    monkeypatch.setattr(personal_profile, "get_effective_profile", lambda: {"display_name": shown})
    assert commit_author.of("shed", "/here") == (name, address + commit_author.NO_ADDRESS)


def test_without_a_person_nobody_is_named(maya, monkeypatch):
    from tools.dashboard import personal_profile
    monkeypatch.setattr(personal_profile, "get_effective_profile", lambda: None)
    assert commit_author.of("shed", GITHUB) is None


# ── a session's worktree ──────────────────────────────────────────────


@pytest.fixture
def worktree(tmp_path, monkeypatch, maya):
    """A session's folder of a copy where ours lie; *author* is what git uses there."""
    monkeypatch.setattr(wm, "REPOS_DIR", tmp_path / "repos")
    copy = tmp_path / "repos" / "github.com" / "shed" / "tools.git"
    copy.parent.mkdir(parents=True)
    run = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()  # noqa: E731
    run("init", "-q", "-b", "main", str(copy))
    run("-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q", "--allow-empty", "-m", "first", cwd=copy)
    run("worktree", "add", "-q", "-b", "session/s1", str(tmp_path / "s1"), cwd=copy)
    monkeypatch.setattr(wm, "commit_identity", lambda org: None)
    monkeypatch.setattr(wm, "commit_policy_git_config", lambda **_k: ([("autonomy.provenance.trailer", "true")], False))

    def author():
        wm.configure_commit_signing(tmp_path / "s1", repo_slug="shed/tools", org="shed", url=GITHUB)
        run("commit", "-q", "--allow-empty", "-m", "work", cwd=tmp_path / "s1")
        return run("log", "-1", "--format=%an <%ae>", cwd=tmp_path / "s1")
    return copy, author, run


def test_the_first_commit_of_a_new_person_is_theirs(worktree, monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    assert worktree[1]() == "Maya Johnson <4711+maya-j@users.noreply.github.com>"


def test_what_somebody_said_or_the_copy_has_stays(worktree, monkeypatch):
    copy, author, run = worktree
    run("config", "user.name", "Maya at work", cwd=copy)
    run("config", "user.email", "maya@shed.example", cwd=copy)
    assert author() == "Maya at work <maya@shed.example>"
    monkeypatch.setattr(wm, "commit_identity", lambda org: ("M. Johnson", "mj@shed.example"))
    assert author() == "M. Johnson <mj@shed.example>"


def test_the_stand_in_of_a_repository_made_here_gives_way(worktree):
    copy, author, run = worktree
    run("config", "user.name", "Autonomy Workspace", cwd=copy)
    run("config", "user.email", commit_author.STAND_IN, cwd=copy)
    assert author().startswith("Maya Johnson <")


def test_a_vm_sessions_copy_gets_the_same(maya, monkeypatch):
    monkeypatch.setattr(wm, "commit_identity", lambda org: None)
    config = dict(wm.session_commit_setup(repo_slug="shed/tools", repo_name="tools", org="shed", url=GITHUB)["config"])
    assert (config["user.name"], config["user.email"]) == ("Maya Johnson", "4711+maya-j@users.noreply.github.com")
