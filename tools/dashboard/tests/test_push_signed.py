"""push-signed (auto-ng9on, auto-q79n2): the local range, the commit policy,
every refusal, lease handling, and the token's containment. The remote is a local bare repository; the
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

TOKEN = "test-token-value-not-a-github-token"
#: The real push URL; World points ``ps.remote_url`` at the bare repository.
REMOTE_URL = ps.remote_url
#: A policy that pushes signed commits and allows replacing a remote branch.
POLICY = {"profile": "test", "push_requirement": "required",
          "signature_requirement": "signoff_and_gpg", "ref_update_permissions": "direct_target_allowed"}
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
    def __init__(self, tmp: Path, monkeypatch, fake: bool = True, slug: str = "acme/app"):
        self.remote = tmp / "remote.git"
        seed = tmp / "seed"
        git(tmp, "init", "-q", "-b", "main", str(seed))
        self.main0 = commit(seed, "BAD base already on the remote")
        git(tmp, "clone", "-q", "--bare", str(seed), str(self.remote))
        monkeypatch.setattr(ps.wm, "REPOS_DIR", tmp / "repos")
        self.clone = tmp / "repos" / "github.com" / f"{slug}.git"
        git(tmp, "clone", "-q", str(self.remote), str(self.clone))
        git(self.clone, "remote", "set-url", "origin", f"https://github.com/{slug}.git")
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
        monkeypatch.setattr(ps, "remote_url", lambda slug: str(self.remote))
        if fake:
            monkeypatch.setattr(commit_verify, "verify_commits", fake_verify)
        self.tokens_asked: list[tuple[str, str]] = []
        self.policy = dict(POLICY)
        self.policies_asked: list[tuple[str, str, str]] = []

    def move_clone(self, place):
        """The clone was made from another address: that is its place."""
        place = self.clone.parents[2] / place
        place.parent.mkdir(parents=True)
        self.clone = self.clone.rename(place)
        git(place, "worktree", "repair", str(self.wt))

    def token_for(self, owner, *, org):
        self.tokens_asked.append((owner, org))
        return TOKEN

    def deploy_token_for(self, owner, *, org):
        self.tokens_asked.append(("deploy", owner, org))
        return TOKEN

    def policy_for(self, session, slug, org):
        self.policies_asked.append((session, slug, org))
        return self.policy

    def push(self, branch, **kw):
        kw.setdefault("org_for", lambda s: "acme-org")
        kw.setdefault("token_for", self.token_for)
        kw.setdefault("policy_for", self.policy_for)
        return ps.push_signed(SESSION, "app", branch, worktrees_dir=self.worktrees, **kw)

    def branch(self, name, *msgs, start="HEAD"):
        git(self.wt, "checkout", "--ignore-other-worktrees", "-q", "-B", name, start)
        return [commit(self.wt, m) for m in msgs]

    def remote_sha(self, branch):
        p = subprocess.run(["git", "-C", str(self.remote), "rev-parse", "--verify", "--quiet",
                            f"refs/heads/{branch}"], capture_output=True, text=True)
        return p.stdout.strip() or None

    def network_calls(self):
        return [argv for argv, _ in self.calls if {"ls-remote", "fetch", "push"} & set(argv)]


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_new_branch_pushes_only_commits_not_on_the_remote(w):
    a, b = w.branch("feat", "one", "two")
    res = w.push("feat")
    assert res["pushed"] and res["remote_sha_before"] is None and res["remote_sha_after"] == b
    # the unsigned base commit is already on origin/main, so it is not checked
    assert [c["sha"] for c in res["commits"]] == [a, b]
    assert w.remote_sha("feat") == b
    assert w.tokens_asked == [("acme", "acme-org")]
    assert w.policies_asked == [(SESSION, "acme/app", "acme-org")]
    assert git(w.clone, "rev-parse", "refs/remotes/origin/feat") == b
    # GitHub is asked once what it has, then pushed to
    asked, pushed = w.network_calls()
    assert "ls-remote" in asked and "push" in pushed


def test_unsigned_commit_is_refused_before_the_push(w):
    a, bad, c = w.branch("feat", "one", "BAD two", "three")
    with pytest.raises(ps.Refused) as e:
        w.push("feat")
    assert len(e.value.reasons) == 1 and bad[:12] in e.value.reasons[0]
    assert "unsigned" in e.value.reasons[0]
    assert not any("push" in call for call in w.network_calls())
    assert w.remote_sha("feat") is None


def test_remote_default_branch_is_refused(w):
    w.branch("main", "signed on main")
    with pytest.raises(ps.Refused, match="default branch"):
        w.push("main")
    # only the default branch is protected: master is an ordinary branch here
    (m,) = w.branch("master", "on master")
    assert w.push("master")["remote_sha_after"] == m
    assert w.remote_sha("main") == w.main0


def test_the_default_branch_is_the_one_github_names(w):
    git(w.remote, "branch", "trunk", w.main0)
    git(w.remote, "symbolic-ref", "HEAD", "refs/heads/trunk")
    git(w.clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    w.branch("trunk", "x")
    with pytest.raises(ps.Refused, match="default branch"):
        w.push("trunk")
    (m,) = w.branch("main", "now an ordinary branch", start=w.main0)
    assert w.push("main")["remote_sha_after"] == m


def test_github_that_names_no_default_branch(w):
    git(w.remote, "symbolic-ref", "HEAD", "refs/heads/gone")
    w.branch("feat", "one")
    with pytest.raises(ps.Refused, match="no default branch"):
        w.push("feat")


def test_a_repository_without_a_branch_on_github(w):
    git(w.remote, "update-ref", "-d", "refs/heads/main")
    w.branch("feat", "one")
    with pytest.raises(ps.Refused, match="no branch on GitHub yet"):
        w.push("feat")
    assert w.remote_sha("feat") is None


def test_what_the_copy_says_is_on_github_takes_no_commit_out_of_the_check(w):
    bad, b = w.branch("feat", "BAD one", "two")
    git(w.clone, "update-ref", "refs/remotes/origin/seen", b)
    with pytest.raises(ps.Refused, match="unsigned"):
        w.push("feat")
    assert w.remote_sha("feat") is None


def test_a_history_the_copy_ends_early_is_no_push(w):
    bad, b = w.branch("feat", "BAD one", "two")
    (w.clone / ".git" / "shallow").write_text(b + "\n")
    with pytest.raises(ps.Refused):
        w.push("feat")
    assert w.remote_sha("feat") is None


def test_a_head_of_github_the_copy_lacks_takes_nothing_away(w):
    other = git(w.remote, "commit-tree", f"{w.main0}^{{tree}}", "-m", "someone else")
    git(w.remote, "update-ref", "refs/heads/other", other)
    (a,) = w.branch("feat", "one")
    assert [c["sha"] for c in w.push("feat")["commits"]] == [a]
    git(w.remote, "update-ref", "refs/heads/feat", other)
    with pytest.raises(ps.Refused, match="run `fetch-origin` first"):
        w.push("feat")


def test_github_that_does_not_answer_is_no_push(w, monkeypatch):
    monkeypatch.setattr(ps, "remote_url", lambda slug: "/nonexistent")
    w.branch("feat", "one")
    with pytest.raises(ps.PushError, match="nothing was pushed"):
        w.push("feat")


def test_policy_that_forbids_pushing_is_a_refusal(w):
    w.policy["push_requirement"] = "forbidden"
    w.branch("feat", "one")
    with pytest.raises(ps.Refused, match=r"commit policy \(test\) forbids pushing"):
        w.push("feat")
    assert w.network_calls() == [] and w.tokens_asked == []


def test_policy_without_gpg_pushes_unverified(w, monkeypatch):
    def never(*a):
        raise AssertionError("verified without a signature requirement")
    monkeypatch.setattr(commit_verify, "verify_commits", never)
    for requirement in ("none", "signoff", "ssh"):
        w.policy["signature_requirement"] = requirement
        (bad,) = w.branch(f"feat-{requirement}", "BAD unsigned")
        res = w.push(f"feat-{requirement}")
        assert res["pushed"] and res["commits"] == [{"sha": bad}]
        assert w.remote_sha(f"feat-{requirement}") == bad


def test_no_registered_key_is_a_refusal(w, monkeypatch):
    def no_key(repo, shas, org):
        raise commit_verify.NoTrustedKey(f"no commit-signing key is registered for {org!r}")
    monkeypatch.setattr(commit_verify, "verify_commits", no_key)
    w.branch("feat", "one")
    with pytest.raises(ps.Refused, match="no commit-signing key"):
        w.push("feat")
    assert not any("push" in call for call in w.network_calls())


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


def test_non_fast_forward_under_signature_is_approval_replaces_with_the_lease(w):
    w.policy["ref_update_permissions"] = "force_with_lease_approval"
    (a,) = w.branch("feat", "one")
    w.push("feat")
    (b,) = w.branch("feat", "rewritten", start=w.main0)
    res = w.push("feat")
    assert res["remote_sha_before"] == a and w.remote_sha("feat") == b
    (push_argv,) = [argv for argv in w.network_calls() if "push" in argv][-1:]
    assert f"--force-with-lease=refs/heads/feat:{a}" in push_argv


def test_fast_forward_only_policy_refuses_the_replace_path(w):
    w.policy["ref_update_permissions"] = "fast_forward_only"
    (a,) = w.branch("feat", "one")
    w.push("feat")
    w.branch("feat", "rewritten", start=w.main0)
    with pytest.raises(ps.Refused, match="fast-forward updates only"):
        w.push("feat")
    assert w.remote_sha("feat") == a
    (b,) = w.branch("feat", "two", start=a)
    assert w.push("feat")["remote_sha_after"] == b


def test_lease_refuses_when_the_remote_moved_since_the_clone_saw_it(w, monkeypatch):
    w.policy["ref_update_permissions"] = "force_with_lease_approval"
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
        w.push("feat")
    assert w.remote_sha("feat") == other


def test_token_only_in_the_environment_never_argv_logs_or_results(w, caplog):
    caplog.set_level(logging.DEBUG)
    w.branch("feat", "one")
    res = w.push("feat")
    basic = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    net = [(argv, env) for argv, env in w.calls if "push" in argv]
    assert net
    for argv, env in w.calls:
        assert not any(TOKEN in a or basic in a for a in argv)
    for argv, env in net:
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
        assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {basic}"
    assert TOKEN not in caplog.text and basic not in caplog.text
    assert TOKEN not in repr(res) and basic not in repr(res)
    assert "push-signed" in caplog.text


def test_an_alias_origin_pushes_to_github(w, monkeypatch):
    """An origin on a github-* ssh-config alias (coordinator ruling P2 = A,
    2026-11-01) pushes to https://github.com/<slug> with the owner's token."""
    w.move_clone("github-autonomy/acme/app.git")
    urls = []

    def bare(slug):
        urls.append(REMOTE_URL(slug))
        return str(w.remote)
    monkeypatch.setattr(ps, "remote_url", bare)
    (a,) = w.branch("feat", "one")

    assert w.push("feat")["remote_sha_after"] == a
    assert urls == ["https://github.com/acme/app.git"] and w.remote_sha("feat") == a
    assert w.tokens_asked == [("acme", "acme-org")]
    [(_, env)] = [(argv, env) for argv, env in w.calls if "push" in argv]
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"


def test_git_errors_are_scrubbed_of_the_token(w, monkeypatch):
    monkeypatch.setattr(ps, "remote_url", lambda slug: f"/nonexistent/{TOKEN}")
    w.branch("feat", "one")
    with pytest.raises(ps.PushError) as e:
        w.push("feat")
    assert TOKEN not in str(e.value) and "***" in str(e.value)


@pytest.mark.skipif(not (shutil.which("sqv") and shutil.which("gpg")), reason="needs sqv and gpg")
def test_real_signatures_gate_the_push(tmp_path, monkeypatch):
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


def test_a_vm_session_pushes_from_the_managed_clone_its_commits_were_imported_into(w, tmp_path):
    """auto-elc3o: a microVM session has no worktree here; its commits are
    imported into the managed clone as session/<name>
    (microvm_worktrees.import_session_branch), and push-signed pushes from
    that clone with every check unchanged."""
    (a,) = w.branch(f"session/{SESSION}", "vm work")
    none = tmp_path / "no-worktrees"
    with pytest.raises(ps.Refused, match="worktree not found"):
        ps.push_signed(SESSION, "app", f"session/{SESSION}", worktrees_dir=none,
                       org_for=lambda s: "acme-org", token_for=w.token_for, policy_for=w.policy_for)
    res = ps.push_signed(SESSION, "app", f"session/{SESSION}", worktrees_dir=none, clone=w.clone,
                         org_for=lambda s: "acme-org", token_for=w.token_for,
                         policy_for=w.policy_for)
    assert res["pushed"] and res["remote_sha_after"] == a and w.remote_sha(f"session/{SESSION}") == a
    w.branch(f"session/{SESSION}", "BAD unsigned in the vm")
    with pytest.raises(ps.Refused, match="unsigned"):
        ps.push_signed(SESSION, "app", f"session/{SESSION}", worktrees_dir=none, clone=w.clone,
                       org_for=lambda s: "acme-org", token_for=w.token_for, policy_for=w.policy_for)


def test_a_commit_without_a_mail_address_stays_here(w):
    w.branch("topic", "good")
    name = {**ENV, "GIT_COMMITTER_EMAIL": "maya@localhost.invalid"}
    sha = commit(w.wt, "work", env=name)
    commit(w.wt, "more")
    with pytest.raises(ps.Refused, match=f"{sha[:12]} has no mail address yet"):
        w.push("topic")
    assert w.remote_sha("topic") is None
