"""The platform's own git settings, set anew: what is kept, what is laid aside,
and that nothing else changes."""
import subprocess

import pytest

from agents import platform_checkout


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, "/dev/null")
    root = tmp_path / "app"
    root.mkdir()
    _git(root, "init", "-q", "-b", "master")
    for key, value in (("user.name", "A"), ("user.email", "a@example.com"), ("remote.origin.url", "https://example.com/o/r.git"),
                       ("remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"), ("branch.master.remote", "origin")):
        _git(root, "config", key, value)
    (root / "a").write_text("a")
    _git(root, "add", "a")
    _git(root, "commit", "-q", "-m", "a")
    _git(root, "worktree", "add", "-q", "-b", "side", str(tmp_path / "side"))
    (tmp_path / "side").rename(tmp_path / "away")            # git here would call it gone
    return root


def _state(repo):
    return (_git(repo, "for-each-ref"), _git(repo, "status", "--porcelain"), sorted(p.name for p in (repo / ".git" / "worktrees").iterdir()))


def test_what_is_as_it_should_be_stays(repo):
    before = (repo / ".git" / "config").read_bytes()
    assert platform_checkout.set_anew(repo / ".git") is None
    assert (repo / ".git" / "config").read_bytes() == before


def test_what_could_run_a_program_is_laid_aside(repo, tmp_path):
    before, ran = _state(repo), tmp_path / "ran"
    script = tmp_path / "script"
    script.write_text(f"#!/bin/sh\ntouch {ran}\n")
    script.chmod(0o755)
    (tmp_path / "more").write_text(f"[core]\n\tfsmonitor = {script}\n")
    for key, value in (("core.hooksPath", str(tmp_path)), ("core.fsmonitor", str(script)), ("core.sshCommand", str(script)),
                       ("include.path", str(tmp_path / "more")), ("filter.x.smudge", str(script)), ("filter.x.clean", str(script)),
                       ("diff.external", str(script)), ("credential.helper", str(script)), ("alias.status", f"!{script}"),
                       ("remote.other.url", f"ext::{script}"), ("remote.origin.uploadpack", str(script))):
        subprocess.run(["git", "config", "--file", str(repo / ".git" / "config"), key, value], check=True)
    git = repo / ".git"
    (git / "hooks").mkdir(exist_ok=True)
    (git / "hooks" / "post-checkout").symlink_to(script)
    (git / "info").mkdir(exist_ok=True)
    (git / "info" / "attributes").write_text("* filter=x\n")
    aside = platform_checkout.set_anew(git)
    assert {p.name for p in aside.iterdir()} == {"config", "hooks-post-checkout", "info-attributes"}
    left = dict(line.split("=", 1) for line in _git(repo, "config", "--file", str(git / "config"), "--list").splitlines())
    assert left["remote.origin.url"] == "https://example.com/o/r.git" and left["user.email"] == "a@example.com"
    assert not [k for k in left if k.startswith(("include", "filter", "diff", "credential", "alias", "remote.other"))
                or k in ("core.hookspath", "core.fsmonitor", "core.sshcommand", "remote.origin.uploadpack")]
    assert _state(repo) == before
    _git(repo, "checkout", "-q", "-b", "next")
    assert not ran.exists()
    assert platform_checkout.set_anew(git) is None           # and again there is nothing to do


@pytest.mark.parametrize("ends_at", ["copy2", "_config", "replace"])
def test_a_start_that_ends_in_the_middle_is_made_good_by_the_next(repo, monkeypatch, ends_at):
    git = repo / ".git"
    _git(repo, "config", "alias.x", "!true")
    where = {"copy2": platform_checkout.shutil, "_config": platform_checkout, "replace": platform_checkout.os}[ends_at]
    real = getattr(where, ends_at)

    def ends(*args, **kw):
        if ends_at == "_config" and "--add" not in args:
            return real(*args, **kw)
        raise KeyboardInterrupt
    with monkeypatch.context() as during:
        during.setattr(where, ends_at, ends)
        with pytest.raises(KeyboardInterrupt):
            platform_checkout.set_anew(git)
    assert _git(repo, "config", "user.email") == "a@example.com\n"      # git works in between
    monkeypatch.setattr(platform_checkout, "datetime", type("Later", (), {"now": staticmethod(
        lambda tz: __import__("datetime").datetime(2030, 1, 1, tzinfo=tz))}))
    aside = platform_checkout.set_anew(git)
    assert "alias" in (aside / "config").read_text() and "alias" not in (git / "config").read_text()
    assert _git(repo, "config", "user.email") == "a@example.com\n" and not (git / "config.anew").exists()


def test_once_and_only_in_an_installation(repo, tmp_path, monkeypatch):
    from tools import data_paths
    monkeypatch.setattr(data_paths, "DATA_ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(platform_checkout, "set_anew", lambda git: calls.append(git))
    platform_checkout.set_anew_once()
    assert calls == [] and not (tmp_path / platform_checkout.MARKER).exists()
    monkeypatch.setattr(platform_checkout, "INSTALLED_AT", repo)
    monkeypatch.setattr(platform_checkout, "__file__", str(repo / "agents" / "platform_checkout.py"))
    platform_checkout.set_anew_once()
    platform_checkout.set_anew_once()
    assert calls == [repo / ".git"]
