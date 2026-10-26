"""push-signed (auto-ng9on): range computation, every refusal, lease handling,
and the token's containment. The remote is a local bare repository; the
managed clone's origin URL says github.com, and ``remote_url`` is pointed at
the bare repository so git really pushes."""
from __future__ import annotations

import base64
import logging
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agents.capabilities.github.service import GithubCredentialError
from tools.dashboard import commit_verify
from tools.dashboard import push_signed as ps

TOKEN = "ghp_TESTTOKENtesttokenTESTTOKENtesttoken12"
SESSION = "auto-1026-000001"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
       "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args, env=None) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=True, env=env or ENV).stdout.strip()


def commit(repo, msg, env=None) -> str:
    git(repo, "commit", "-q", "--allow-empty", "-m", msg, env=env)
    return git(repo, "rev-parse", "HEAD")


def fake_verify(repo, shas, org):
    """A commit whose subject contains BAD is unsigned; every other one verifies."""
    out = []
    for sha in shas:
        ok = "BAD" not in git(repo, "log", "-1", "--format=%s", sha)
        out.append({"sha": sha, "ok": ok, "reason": "ok" if ok else "unsigned",
                    "signer_fingerprint": "F" * 40 if ok else None})
    return out


class World:
    def __init__(self, tmp: Path, monkeypatch, fake: bool = True):
        self.remote = tmp / "remote.git"
        seed = tmp / "seed"
        git(tmp, "init", "-q", "-b", "main", str(seed))
        self.main0 = commit(seed, "BAD base already on the remote")
        git(tmp, "clone", "-q", "--bare", str(seed), str(self.remote))
        self.clone = tmp / "repos" / "app"
        git(tmp, "clone", "-q", str(self.remote), str(self.clone))
        git(self.clone, "remote", "set-url", "origin", "https://github.com/acme/app.git")
        self.worktrees = tmp / "worktrees"
        self.wt = self.worktrees / SESSION / f"app-{SESSION}"
        git(self.clone, "worktree", "add", "-q", "-b", f"session/{SESSION}", str(self.wt))
        self.calls: list[tuple[list, dict]] = []
        real_run = subprocess.run

        def spy(argv, *a, **kw):
            self.calls.append((list(argv), dict(kw.get("env") or {})))
            kw["env"] = {**(kw.get("env") or ENV), "GIT_CONFIG_GLOBAL": "/dev/null"}
            return real_run(argv, *a, **kw)

        monkeypatch.setattr(ps.subprocess, "run", spy)
        monkeypatch.setattr(ps, "remote_url", lambda host, slug: str(self.remote))
        if fake:
            monkeypatch.setattr(commit_verify, "verify_commits", fake_verify)
        self.tokens_asked: list[tuple[str, str]] = []

    def token_for(self, owner, *, org):
        self.tokens_asked.append((owner, org))
        return TOKEN

    def push(self, branch, expect=None, **kw):
        kw.setdefault("org_for", lambda s: "acme-org")
        kw.setdefault("token_for", self.token_for)
        return ps.push_signed(SESSION, "app", branch, expect, worktrees_dir=self.worktrees, **kw)

    def branch(self, name, *msgs, start="HEAD"):
        git(self.wt, "checkout", "-q", "-B", name, start)
        return [commit(self.wt, m) for m in msgs]

    def remote_sha(self, branch):
        p = subprocess.run(["git", "-C", str(self.remote), "rev-parse", "--verify", "--quiet",
                            f"refs/heads/{branch}"], capture_output=True, text=True)
        return p.stdout.strip() or None

    def network_calls(self):
        return [argv for argv, _ in self.calls if {"ls-remote", "fetch", "push"} & set(argv)]


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.delenv(ps.PROTECTED_ENV, raising=False)
    return World(tmp_path, monkeypatch)


def test_new_branch_pushes_only_commits_not_on_the_remote(w):
    a, b = w.branch("feat", "one", "two")
    res = w.push("feat")
    assert res["pushed"] and res["remote_sha_before"] is None and res["remote_sha_after"] == b
    # the unsigned base commit is already on origin/main, so it is not checked
    assert [c["sha"] for c in res["commits"]] == [a, b]
    assert w.remote_sha("feat") == b
    assert w.tokens_asked == [("acme", "acme-org")]
    assert git(w.clone, "rev-parse", "refs/remotes/origin/feat") == b


def test_unsigned_commit_is_refused_before_any_network_call(w):
    a, bad, c = w.branch("feat", "one", "BAD two", "three")
    with pytest.raises(ps.Refused) as e:
        w.push("feat")
    assert len(e.value.reasons) == 1 and bad[:12] in e.value.reasons[0]
    assert "unsigned" in e.value.reasons[0]
    assert w.network_calls() == [] and w.tokens_asked == []
    assert w.remote_sha("feat") is None


def test_default_and_protected_branches_are_refused_before_network(w, monkeypatch):
    w.branch("main", "signed on main")
    with pytest.raises(ps.Refused, match="default branch"):
        w.push("main")
    monkeypatch.setenv(ps.PROTECTED_ENV, "release/*")
    w.branch("release/1.0", "x")
    with pytest.raises(ps.Refused, match="protected branch"):
        w.push("release/1.0")
    assert w.network_calls() == []


def test_remote_default_branch_is_refused_even_when_the_clone_does_not_know_it(w):
    git(w.remote, "symbolic-ref", "HEAD", "refs/heads/trunk")
    git(w.remote, "update-ref", "refs/heads/trunk", w.main0)
    w.branch("trunk", "x")
    with pytest.raises(ps.Refused, match="default branch"):
        w.push("trunk")
    assert [a for a in w.network_calls() if "push" in a] == []


def test_no_registered_key_is_a_refusal(w, monkeypatch):
    def no_key(repo, shas, org):
        raise commit_verify.NoTrustedKey(f"no commit-signing key is registered for {org!r}")
    monkeypatch.setattr(commit_verify, "verify_commits", no_key)
    w.branch("feat", "one")
    with pytest.raises(ps.Refused, match="no commit-signing key"):
        w.push("feat")
    assert w.network_calls() == []


def test_missing_credential_is_a_refusal_before_network(w):
    def none(owner, *, org):
        raise GithubCredentialError(f"no GitHub credential is mapped for {owner!r}", owner=owner)
    w.branch("feat", "one")
    with pytest.raises(ps.Refused, match="no GitHub credential"):
        w.push("feat", token_for=none)
    assert w.network_calls() == []


def test_unknown_org_and_bad_input_are_refused(w):
    w.branch("feat", "one")
    with pytest.raises(ps.Refused, match="organization"):
        w.push("feat", org_for=lambda s: None)
    for bad in ("-f", "a..b", "nope"):
        with pytest.raises(ps.Refused):
            w.push(bad)
    with pytest.raises(ps.Refused, match="worktree not found"):
        ps.push_signed("auto-other", "app", "feat", worktrees_dir=w.worktrees)
    assert w.network_calls() == []


def test_fast_forward_update_checks_only_the_new_commits(w):
    (a,) = w.branch("feat", "one")
    w.push("feat")
    (b,) = [commit(w.wt, "two")]
    res = w.push("feat")
    assert res["remote_sha_before"] == a and res["remote_sha_after"] == b
    assert [c["sha"] for c in res["commits"]] == [b]


def test_stale_tracking_ref_does_not_hide_commits(w):
    """origin/feat claims a commit the remote never had: after reading the
    remote, that commit is in range again and is verified (and refused)."""
    bad, good = w.branch("feat", "BAD one", "two")
    git(w.clone, "update-ref", "refs/remotes/origin/feat", good)
    with pytest.raises(ps.Refused) as e:
        w.push("feat")
    assert bad[:12] in e.value.reasons[0]
    assert [a for a in w.network_calls() if "push" in a] == []
    assert w.remote_sha("feat") is None


def test_forged_tracking_ref_does_not_clear_an_unsigned_commit(w):
    """The clone is writable by the session: a ref it plants under
    refs/remotes/origin/ must not make an unsigned commit count as on GitHub."""
    (bad,) = w.branch("feat", "BAD unsigned")
    (good,) = [commit(w.wt, "signed on top")]
    git(w.clone, "update-ref", "refs/remotes/origin/forged", bad)
    with pytest.raises(ps.Refused) as e:
        w.push("feat")
    assert len(e.value.reasons) == 1 and bad[:12] in e.value.reasons[0]
    assert [a for a in w.network_calls() if "push" in a] == []
    assert w.remote_sha("feat") is None


def test_commits_on_any_remote_head_are_already_on_github(w, tmp_path):
    """An unsigned commit GitHub already has on another branch (a colleague's)
    is not the session's to sign; a remote head the clone has not seen yet is
    fetched so its SHA can be excluded."""
    other = tmp_path / "colleague"
    git(tmp_path, "clone", "-q", str(w.remote), str(other))
    theirs = commit(other, "BAD colleague's work")
    git(other, "push", "-q", "origin", "HEAD:refs/heads/colleague")
    git(w.clone, "fetch", "-q", str(w.remote),        # the clone's launch-time fetch
        "+refs/heads/*:refs/remotes/origin/*")
    commit(other, "BAD pushed later, unseen here")
    git(other, "push", "-q", "origin", "HEAD:refs/heads/late")
    (mine,) = w.branch("feat", "mine", start=theirs)
    res = w.push("feat")
    assert [c["sha"] for c in res["commits"]] == [mine]
    assert any("+refs/heads/*:refs/push-signed/heads/*" in a for a in w.network_calls())


def test_non_fast_forward_needs_the_current_remote_commit(w):
    (a,) = w.branch("feat", "one")
    w.push("feat")
    (b,) = w.branch("feat", "rewritten", start=w.main0)
    with pytest.raises(ps.Refused, match="non-fast-forward") as e:
        w.push("feat")
    assert f"--expect {a}" in e.value.reasons[0]
    with pytest.raises(ps.Refused, match="not the expected"):
        w.push("feat", expect=b)
    assert w.remote_sha("feat") == a
    res = w.push("feat", expect=a[:12])
    assert res["remote_sha_before"] == a and w.remote_sha("feat") == b
    (push_argv,) = [argv for argv in w.network_calls() if "push" in argv][-1:]
    assert f"--force-with-lease=refs/heads/feat:{a}" in push_argv


def test_expect_on_absent_remote_branch_is_refused(w):
    (a,) = w.branch("feat", "one")
    with pytest.raises(ps.Refused, match="absent"):
        w.push("feat", expect=a)


def test_lease_refuses_when_the_remote_moves_during_the_push(w, monkeypatch):
    (a,) = w.branch("feat", "one")
    w.push("feat")
    (b,) = w.branch("feat", "rewritten", start=w.main0)
    other = git(w.remote, "commit-tree", f"{w.main0}^{{tree}}", "-p", a, "-m", "someone else")
    real = ps._git

    def racing(repo, *args, **kw):
        if args and args[0] == "push":
            git(w.remote, "update-ref", "refs/heads/feat", other)
        return real(repo, *args, **kw)
    monkeypatch.setattr(ps, "_git", racing)
    with pytest.raises(ps.PushError):
        w.push("feat", expect=a)
    assert w.remote_sha("feat") == other


def test_token_only_in_the_environment_never_argv_logs_or_results(w, caplog):
    caplog.set_level(logging.DEBUG)
    w.branch("feat", "one")
    res = w.push("feat")
    basic = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    net = [(argv, env) for argv, env in w.calls if {"ls-remote", "fetch", "push"} & set(argv)]
    assert net
    for argv, env in w.calls:
        assert not any(TOKEN in a or basic in a for a in argv)
    for argv, env in net:
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
        assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {basic}"
    assert TOKEN not in caplog.text and basic not in caplog.text
    assert TOKEN not in repr(res) and basic not in repr(res)
    assert "push-signed" in caplog.text


def test_git_errors_are_scrubbed_of_the_token(w, monkeypatch):
    monkeypatch.setattr(ps, "remote_url", lambda host, slug: f"/nonexistent/{TOKEN}")
    w.branch("feat", "one")
    with pytest.raises(ps.PushError) as e:
        w.push("feat")
    assert TOKEN not in str(e.value) and "***" in str(e.value)


@pytest.mark.skipif(not (shutil.which("sqv") and shutil.which("gpg")), reason="needs sqv and gpg")
def test_real_signatures_gate_the_push(tmp_path, monkeypatch):
    monkeypatch.delenv(ps.PROTECTED_ENV, raising=False)
    w = World(tmp_path, monkeypatch, fake=False)
    home = tmp_path / "gnupg"
    home.mkdir(mode=0o700)
    genv = {**ENV, "GNUPGHOME": str(home)}
    gpg = ["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", ""]
    subprocess.run([*gpg, "--quick-gen-key", "t <t@example.test>", "ed25519", "sign", "never"],
                   env=genv, check=True, capture_output=True)
    key = subprocess.run([*gpg, "--armor", "--export-secret-keys"], env=genv, check=True,
                         capture_output=True, text=True).stdout
    monkeypatch.setattr(commit_verify, "trusted_key", lambda org: key)
    git(w.wt, "checkout", "-q", "-b", "feat")
    git(w.wt, "-c", "user.signingkey=t@example.test", "commit", "-q", "-S", "--allow-empty",
        "-m", "signed", env=genv)
    signed = git(w.wt, "rev-parse", "HEAD")
    res = w.push("feat")
    assert [c["sha"] for c in res["commits"]] == [signed] and res["commits"][0]["ok"]
    unsigned = commit(w.wt, "unsigned")
    with pytest.raises(ps.Refused) as e:
        w.push("feat")
    assert unsigned[:12] in e.value.reasons[0] and "unsigned" in e.value.reasons[0]
    assert w.remote_sha("feat") == signed
