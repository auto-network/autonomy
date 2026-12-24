"""fetch-origin (auto-cn88i): the dashboard refreshes the shared clone's origin
tracking refs from GitHub, with the token only in git's environment; and a
session's own git, configured by the launcher, stops at GitHub with a message
naming the command. The remote is a local bare repository standing in for
GitHub; the managed clone's origin URL says github.com."""
from __future__ import annotations

import base64
import logging
import os
import subprocess
from pathlib import Path

import pytest

from agents.capabilities.github.service import GithubCredentialError
from agents.session_launcher import github_redirect_env
from tools.dashboard import fetch_origin as fo
from tools.dashboard import push_signed as ps

TOKEN = "test-token-value-not-a-github-token"
SESSION = "auto-1026-000002"
# A session's own git settings (GIT_CONFIG_COUNT: the GitHub redirect under test) are not the dashboard's.
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
       "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
GITHUB_BIN = Path(__file__).resolve().parents[3] / "agents" / "capabilities" / "github" / "bin"


def git(cwd, *args, env=None) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=True, env=env or ENV).stdout.strip()


class World:
    def __init__(self, tmp: Path, monkeypatch):
        self.remote = tmp / "remote.git"
        self.seed = tmp / "seed"
        git(tmp, "init", "-q", "-b", "main", str(self.seed))
        git(self.seed, "commit", "-q", "--allow-empty", "-m", "base")
        for b in ("keep", "gone"):
            git(self.seed, "branch", b)
        git(tmp, "clone", "-q", "--bare", str(self.seed), str(self.remote))
        git(self.seed, "remote", "add", "origin", str(self.remote))
        monkeypatch.setattr(fo.wm, "REPOS_DIR", tmp / "repos")
        self.clone = tmp / "repos" / "github.com" / "acme" / "app.git"
        git(tmp, "clone", "-q", str(self.remote), str(self.clone))
        git(self.clone, "remote", "set-url", "origin", "https://github.com/acme/app.git")
        self.worktrees = tmp / "worktrees"
        self.wt = self.worktrees / SESSION / f"app-{SESSION}"
        git(self.clone, "worktree", "add", "-q", "-b", f"session/{SESSION}", str(self.wt))
        self.calls: list[tuple[list, dict]] = []
        self.github = str(self.remote)   # where https://github.com/acme/app.git leads
        self.github_url = "git@github.com:acme/app.git"
        real = self.popen = subprocess.Popen  # subprocess.run goes through it too

        def spy(argv, *a, **kw):
            self.calls.append((list(argv), dict(kw.get("env") or {})))
            env = {**(kw.get("env") or ENV), "GIT_CONFIG_GLOBAL": "/dev/null"}
            if env.get("GIT_CONFIG_KEY_0", "").endswith((".extraHeader", "credential.helper")):
                # the dashboard's authenticated git, not a session's
                n = int(env["GIT_CONFIG_COUNT"])
                env[f"GIT_CONFIG_KEY_{n}"] = f"url.{self.github}.insteadOf"
                env[f"GIT_CONFIG_VALUE_{n}"] = self.github_url
                env["GIT_CONFIG_COUNT"] = str(n + 1)
            kw["env"] = env
            return real(argv, *a, **kw)

        monkeypatch.setattr(ps.subprocess, "Popen", spy)
        self.tokens_asked: list[tuple[str, str]] = []

    def move_clone(self, place):
        """The clone was made from another address: that is its place."""
        place = self.clone.parents[2] / place
        place.parent.mkdir(parents=True)
        self.clone = self.clone.rename(place)
        git(place, "worktree", "repair", str(self.wt))

    def token_for(self, owner, *, org):
        self.tokens_asked.append((owner, org))
        return TOKEN

    def fetch(self, **kw):
        kw.setdefault("org_for", lambda s: "acme-org")
        kw.setdefault("token_for", self.token_for)
        return fo.fetch_origin(SESSION, "app", worktrees_dir=self.worktrees, **kw)

    def on_github(self, *args):
        """Change the stand-in GitHub: commit/branch in seed, then push --mirror."""
        git(self.seed, *args)
        git(self.seed, "push", "-q", "--mirror", "origin")

    def remote_branches_seen_by_session(self):
        return set(git(self.wt, "branch", "-r", "--format=%(refname:short)").split())

    def fetches(self):
        return [(argv, env) for argv, env in self.calls if "fetch" in argv]


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_new_moved_and_deleted_branches_reach_the_session(w):
    git(w.seed, "checkout", "-q", "-b", "fresh")
    git(w.seed, "commit", "-q", "--allow-empty", "-m", "fresh work")
    git(w.seed, "checkout", "-q", "keep")
    git(w.seed, "commit", "-q", "--allow-empty", "-m", "moved")
    git(w.seed, "branch", "-D", "gone")
    git(w.seed, "push", "-q", "--mirror", "origin")
    assert "origin/fresh" not in w.remote_branches_seen_by_session()

    res = w.fetch()

    assert res["fetched"] and res["remote"] == "github.com/acme/app"
    seen = w.remote_branches_seen_by_session()
    assert {"origin/fresh", "origin/keep", "origin/main"} <= seen and "origin/gone" not in seen
    assert git(w.wt, "rev-parse", "origin/fresh") == git(w.seed, "rev-parse", "fresh")
    assert git(w.wt, "rev-parse", "origin/keep") == git(w.seed, "rev-parse", "keep")
    assert w.tokens_asked == [("acme", "acme-org")]


def test_the_local_default_branch_follows_github(w):
    """The launch-time fetch path refreshes refs/heads/main too, so a session
    branching from the clone's main after fetch-origin starts from GitHub's."""
    w.on_github("commit", "-q", "--allow-empty", "-m", "landed on main")
    w.fetch()
    assert git(w.clone, "rev-parse", "refs/heads/main") == git(w.seed, "rev-parse", "main")


def test_a_planted_tracking_ref_is_replaced_by_githubs_head(w):
    git(w.wt, "commit", "-q", "--allow-empty", "-m", "session's own")
    git(w.wt, "update-ref", "refs/remotes/origin/keep", "HEAD")
    w.fetch()
    assert git(w.wt, "rev-parse", "origin/keep") == git(w.seed, "rev-parse", "keep")


def test_token_only_in_the_environment_never_argv_logs_or_results(w, caplog):
    caplog.set_level(logging.DEBUG)
    res = w.fetch()
    basic = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    [(argv, env)] = w.fetches()
    assert not any(TOKEN in a or basic in a for a in argv)
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {basic}"
    assert env["GIT_CONFIG_KEY_1"] == "credential.helper" and env["GIT_CONFIG_VALUE_1"] == ""
    assert TOKEN not in repr(res) and basic not in repr(res)
    assert TOKEN not in caplog.text and basic not in caplog.text and "fetch-origin" in caplog.text


def test_git_errors_are_scrubbed_of_the_token(w):
    w.github = f"/nonexistent/{TOKEN}"
    with pytest.raises(fo.FetchError) as e:
        w.fetch()
    assert TOKEN not in str(e.value) and "***" in str(e.value)


def test_an_alias_origin_is_fetched_from_github(w):
    """An origin on a github-* ssh-config alias (coordinator ruling P2 = A,
    2026-11-01) is fetched over https://github.com/ with the owner's token."""
    alias = "git@github-autonomy:acme/app.git"
    w.move_clone("github-autonomy/acme/app.git")
    # git applies insteadOf once, so the stand-in GitHub is reached from the alias URL
    w.github_url = alias
    w.on_github("checkout", "-q", "-b", "fresh")

    res = w.fetch()

    assert res["fetched"] and w.tokens_asked == [("acme", "acme-org")]
    assert "origin/fresh" in w.remote_branches_seen_by_session()
    [(argv, env)] = w.fetches()
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
    # under the dashboard's own env (recorded before the stand-in rule is added;
    # the real Popen, because the other is the spy here) the alias goes to github.com
    real = {**env, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    out, _ = w.popen(["git", "ls-remote", "--get-url", alias], env=real,
                     cwd=w.remote.parent, stdout=subprocess.PIPE, text=True).communicate()
    assert out.strip() == "https://github.com/acme/app.git"


@pytest.mark.parametrize("case", ["no-credential", "no-org", "not-github", "no-worktree"])
def test_refusals_fetch_nothing(w, case):
    kw = {}
    if case == "no-credential":
        def token_for(owner, *, org):
            raise GithubCredentialError(f"no GitHub credential is mapped for {owner!r}", owner=owner)
        kw["token_for"] = token_for
    elif case == "no-org":
        kw["org_for"] = lambda s: None
    elif case == "not-github":
        w.move_clone("gitlab.com/acme/app.git")
    with pytest.raises(fo.Refused) as e:
        if case == "no-worktree":
            fo.fetch_origin("auto-1026-999999", "app", worktrees_dir=w.worktrees,
                            org_for=lambda s: "acme-org", token_for=w.token_for)
        else:
            w.fetch(**kw)
    assert e.value.reasons and w.fetches() == []
    if case == "no-credential":
        assert "acme" in e.value.reasons[0]


def _absent(owner, *, org):
    raise GithubCredentialError(f"no token for {owner!r}", owner=owner, credential="acme-org:github.token",
                                problem="absent")


def test_a_public_repository_is_fetched_without_a_token(w):
    w.on_github("branch", "fresh")
    assert w.fetch(token_for=_absent)["fetched"]
    assert "origin/fresh" in w.remote_branches_seen_by_session()
    [(_argv, env)] = w.fetches()
    assert not any("Authorization" in v for v in env.values())


@pytest.mark.parametrize("git_says, error, words", [
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "Refused", "no token for"),
    ("fatal: unable to access 'https://github.com/': Could not resolve host: github.com", "FetchError", "resolve host"),
])
def test_without_a_token_only_a_wanted_sign_in_names_it(w, monkeypatch, git_says, error, words):
    def git_fails(*a, **kw):
        raise fo.wm.WorkspaceError(git_says)
    monkeypatch.setattr(fo.wm, "_ensure_managed_clone_locked", git_fails)
    with pytest.raises(getattr(fo, error)) as e:
        w.fetch(token_for=_absent)
    assert words in str(getattr(e.value, "reasons", None) or e.value)


REDIRECT = github_redirect_env(("acme/app",))


def _session_git(cwd, *args, path_dir: Path = GITHUB_BIN, trace: bool = False,
                 redirect: dict = REDIRECT):
    """git as a session runs it: the launcher's redirect env, cap-bin on PATH."""
    env = {**ENV, **redirect, "PATH": f"{path_dir}:{os.environ['PATH']}",
           "GIT_TERMINAL_PROMPT": "0", **({"GIT_TRACE": "1"} if trace else {})}
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          env=env, timeout=20)


@pytest.mark.parametrize("url", ["https://github.com/acme/app.git", "https://github.com/acme/app",
                                 "git@github.com:acme/app.git", "git@github.com:acme/app",
                                 "ssh://git@github.com/acme/app.git", "ssh://git@github.com/acme/app"])
@pytest.mark.parametrize("cmd", [("fetch", "origin"), ("pull",), ("push", "origin", "HEAD:x"),
                                 ("ls-remote", "origin")])
def test_session_git_to_the_workspace_repo_fails_naming_the_commands(w, url, cmd):
    git(w.clone, "remote", "set-url", "origin", url)
    p = _session_git(w.wt, *cmd)
    assert p.returncode != 0
    assert "fetch-origin" in p.stderr and "push-signed" in p.stderr
    assert url in p.stderr


@pytest.mark.parametrize("url", ["git@github-autonomy:acme/app.git",
                                 "ssh://git@github-autonomy/acme/app.git"])
def test_session_git_to_an_alias_origin_fails_naming_the_commands(w, url):
    """A github-* ssh-config alias origin is GitHub (coordinator ruling P2 = A,
    2026-11-01): the session's plain git fetch gets the same redirect."""
    git(w.clone, "remote", "set-url", "origin", url)
    p = _session_git(w.wt, "fetch", "origin",
                     redirect=github_redirect_env(("acme/app",), ("github-autonomy",)))
    assert p.returncode != 0
    assert "fetch-origin" in p.stderr and "push-signed" in p.stderr
    assert url in p.stderr


@pytest.mark.parametrize("url", ["https://github.com/git/git", "https://github.com/git/git.git",
                                 "git@github.com:git/git.git", "https://github.com/acme/lib.git"])
def test_other_github_urls_are_not_rewritten(w, url):
    assert _session_git(w.wt, "ls-remote", "--get-url", url).stdout.strip() == url


def test_a_repo_sharing_the_declared_prefix_goes_to_gits_own_https(w):
    """insteadOf matches prefixes: acme/app-other is caught, and the helper
    hands it to git-remote-https unchanged (no network here, so it fails there)."""
    url = "https://github.com/acme/app-other.git"
    p = _session_git(w.wt, "ls-remote", url, trace=True)
    assert "fetch-origin" not in p.stderr
    assert f"git-remote-https {url} {url}" in p.stderr or f"remote-https {url} {url}" in p.stderr


def test_redirect_is_session_environment_only(w):
    """The clone's shared config is untouched: the dashboard's own git, which
    has no redirect env, still fetches the clone's origin."""
    assert subprocess.run(["git", "-C", str(w.clone), "config", "--get-regexp", r"^url\."],
                          capture_output=True, env=ENV).returncode == 1
    git(w.clone, "remote", "set-url", "origin", str(w.remote))
    git(w.clone, "fetch", "-q", "origin")
    # and the same git in the session reaches non-GitHub remotes as before
    assert _session_git(w.wt, "fetch", "-q", "origin").returncode == 0


def test_the_remote_helper_treats_only_github_hosts_as_github(tmp_path):
    """git-remote-autonomy-dashboard matches github.com and github-* ssh aliases
    (P2 = A, 2026-11-01), not any SSH host: a declared slug on another host is
    not given the GitHub message."""
    helper = Path(__file__).resolve().parents[3] / "agents/capabilities/github/bin/git-remote-autonomy-dashboard"
    env = {"PATH": os.environ["PATH"], "AUTONOMY_FETCH_ORIGIN_REPOS": "acme/app"}

    def stderr(url):
        return subprocess.Popen(["bash", str(helper), "origin", url], env=env, cwd=tmp_path,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True).communicate()[1]

    for url in ("git@github.com:acme/app.git", "ssh://git@github-autonomy/acme/app",
                "git@github-autonomy:acme/app.git"):
        assert "fetch-origin" in stderr(url), url
    assert "fetch-origin" not in stderr("git@gitlab.example.com:acme/app.git")
