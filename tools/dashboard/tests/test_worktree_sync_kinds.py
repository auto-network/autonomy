"""graph worktree sync for every repository kind (auto-fe1rl): the sync-base
route refreshes the managed clone from the repository's own source, chosen
by workspace_manager._worktree_target_repo:

* the platform checkout (REPO_ROOT, "autonomy"): its integration branch;
* an API-managed local backing repository: its default branch, as
  merge_branch_from_clone syncs it;
* a GitHub repository: fetch-origin's refresh with the session's
  organization's token.

Each kind is driven through the real POST /api/worktrees/{s}/{repo}/sync-base
route, for a container session (the clone's branch reaches the source's new
head) and a microVM session (the guest is then sent exactly the commits its
base lacks, through its host's sync-base). The repositories are real; the
GitHub origin is a github.com URL that git rewrites (url.<path>.insteadOf) to
a local bare repository, so the real fetch path runs; only the token lookup,
the worktree monitor's row refresh and the VM's host are the test's.
"""

from __future__ import annotations

import subprocess
from functools import partial
from pathlib import Path

import pytest

from agents import workspace_manager as wm

SESSION = "auto-sync-kind"


def _g(cwd, *args) -> str:
    return subprocess.run(["git", "-c", f"safe.directory={cwd}", "-c", "user.email=t@example.com",
                           "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "file.txt").write_text(text)
    _g(repo, "add", "file.txt")
    _g(repo, "commit", "-q", "-m", text)
    return _g(repo, "rev-parse", "HEAD")


def _push_new_commit(bare: Path, tmp: Path, text: str) -> str:
    work = tmp / f"push-{text}"
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
    head = _commit(work, text)
    _g(work, "push", "-q", "origin", "HEAD:master")
    return head


@pytest.fixture
def kinds(tmp_path, monkeypatch):
    """One source of each kind, its managed clone and a session worktree:
    ``{repo name: (clone, worktree, advance() -> the source's new head)}``."""
    from agents.capabilities.github import service as github_service

    monkeypatch.setattr(wm, "_clone_target_repo_memo", {})
    # The platform checkout.
    platform = tmp_path / "platform"
    platform.mkdir()
    _g(platform, "init", "-q", "-b", "master")
    _commit(platform, "platform v1")
    monkeypatch.setattr(wm, "REPO_ROOT", platform)
    # A local backing repository, where the dashboard keeps them.
    backing_root = tmp_path / "workspace-repos"
    backing = backing_root / "personal" / "notes.git"
    backing.parent.mkdir(parents=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    _g(seed, "init", "-q", "-b", "master")
    _commit(seed, "notes v1")
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(backing)], check=True,
                   capture_output=True)
    monkeypatch.setattr(wm, "LOCAL_WORKSPACE_REPOS_DIR", backing_root)
    # "GitHub": a bare repository a github.com URL is rewritten to.
    upstream = tmp_path / "github" / "app.git"
    upstream.parent.mkdir()
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(upstream)], check=True,
                   capture_output=True)
    github_url = "git@github.com:acme/app.git"
    tokens = []
    monkeypatch.setattr(github_service, "github_token_for_owner",
                        lambda owner, org: tokens.append((owner, org)) or "tok")

    monkeypatch.setattr(wm, "REPOS_DIR", tmp_path / "repos")
    rewrites = tmp_path / "gitconfig"
    rewrites.write_text(f'[url "{upstream}"]\n\tinsteadOf = {github_url}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(rewrites))

    out = {}
    worktrees = tmp_path / "worktrees"
    for name, source, advance in (
            ("autonomy", platform, lambda: _commit(platform, "platform v2")),
            ("notes", backing, lambda: _push_new_commit(backing, tmp_path, "notes v2")),
            ("app", upstream, lambda: _push_new_commit(upstream, tmp_path, "app v2"))):
        clone = tmp_path / "repos" / {"autonomy": f"local{platform}.git", "notes": "local/personal/notes.git.git",
                                      "app": "github.com/acme/app.git"}[name]
        subprocess.run(["git", "clone", "-q", str(source), str(clone)], check=True,
                       capture_output=True)
        if name == "app":
            _g(clone, "remote", "set-url", "origin", github_url)
        worktree = worktrees / SESSION / f"{name}-{SESSION}"
        worktree.parent.mkdir(parents=True, exist_ok=True)
        _g(clone, "worktree", "add", "-q", "-b", f"session/{SESSION}", str(worktree))
        out[name] = (clone, worktree, advance)
    return out, worktrees, tokens


@pytest.fixture
def route(test_client, monkeypatch, kinds):
    """The real sync-base route with the real sync (its worktrees dir the
    test's), the session acting for 'acme-org', and the monitor's row refresh
    answering a row (what follows the sync is not under test here)."""
    from tools.dashboard import server
    from tools.dashboard.tests.test_worktrees import _install_fake_monitor, _row

    _out, worktrees, _tokens = kinds
    monkeypatch.setattr(server, "sync_session_worktree_base",
                        partial(wm.sync_session_worktree_base, worktrees_dir=worktrees))
    from tools.dashboard import worktree_monitor

    # The session acts for acme-org: the container route reads it as server's
    # org_for_session, the VM path from worktree_monitor's.
    monkeypatch.setattr(server, "org_for_session", lambda session: "acme-org")
    monkeypatch.setattr(worktree_monitor, "org_for_session", lambda session: "acme-org")
    _install_fake_monitor(monkeypatch, [_row(SESSION, repo) for repo in ("autonomy", "notes", "app")])

    def post(repo):
        return test_client.post(f"/api/worktrees/{SESSION}/{repo}/sync-base")
    return post


@pytest.mark.parametrize("repo", ["autonomy", "notes", "app"])
def test_a_container_sessions_sync_base_refreshes_the_clone_from_its_own_source(
        kinds, route, repo):
    out, _worktrees, tokens = kinds
    clone, _worktree, advance = out[repo]
    head = advance()
    assert _g(clone, "rev-parse", "refs/heads/master") != head
    resp = route(repo)
    assert resp.status_code == 200, resp.text
    assert _g(clone, "rev-parse", "refs/heads/master") == head
    assert tokens == ([("acme", "acme-org")] if repo == "app" else [])


@pytest.mark.parametrize("problem", ["absent", "locked", "unmapped"])
def test_a_repository_without_a_usable_sign_in_says_so(kinds, route, monkeypatch, problem):
    """GitHub wants a sign-in, and there is none for its owner: a sentence, no error 500."""
    from agents.capabilities.github import service as github_service

    said = "No GitHub sign-in for acme here."

    def none_there(owner, org):
        raise github_service.GithubCredentialError(said, owner=owner, problem=problem)

    def wants_one(*_args, **_kw):
        raise wm.WorkspaceError(f"git fetch failed: {wm._SIGN_IN_WANTED[0]}")
    monkeypatch.setattr(github_service, "github_token_for_owner", none_there)
    monkeypatch.setattr(wm, "_ensure_managed_clone_locked", wants_one)
    resp = route("app")
    assert resp.status_code == 409 and resp.json() == {"error": said}, resp.text


@pytest.mark.parametrize("repo", ["autonomy", "notes", "app"])
def test_a_vm_sessions_sync_base_refreshes_the_clone_and_sends_the_guest_what_it_lacks(
        kinds, route, monkeypatch, repo, tmp_path):
    """The same route for a microVM session (its runtime forward): the clone
    is refreshed from the repository's source, then its host is sent a
    bundle of the base commits the guest's clone lacks."""
    import json

    from tools.dashboard import microvm_worktrees, tmux_route

    out, _worktrees, tokens = kinds
    clone, _worktree, advance = out[repo]
    guest_base = _g(clone, "rev-parse", "refs/heads/master")
    head = advance()
    sent = []

    async def host_call(session, host, method, path, *, body=None, headers=None):
        if path.endswith("/status"):
            return 200, json.dumps({"base_head": guest_base}).encode()
        sent.append((method, path, body))
        return 200, b"{}"

    monkeypatch.setattr(tmux_route, "runtime_host", lambda session: "b4" * 32)
    monkeypatch.setattr(microvm_worktrees, "_host_call", host_call)
    monkeypatch.setattr(microvm_worktrees, "_clone_for", lambda session, name: clone)
    resp = route(repo)
    assert resp.status_code == 200, resp.text
    assert _g(clone, "rev-parse", "refs/heads/master") == head
    [(method, path, bundle)] = sent
    assert (method, path) == ("POST", f"/api/worktrees/{SESSION}/{repo}/sync-base")
    (tmp_path / "base.bundle").write_bytes(bundle)
    heads = _g(clone, "bundle", "list-heads", str(tmp_path / "base.bundle"))
    assert heads.split()[0] == head
    assert tokens == ([("acme", "acme-org")] if repo == "app" else [])


@pytest.mark.parametrize("vm", [False, True])
@pytest.mark.parametrize("org, status", [("own-org", 403), ("other-org", 404)])
def test_another_sessions_sync_base_is_refused_and_fetches_nothing(kinds, route, monkeypatch, vm, org, status):
    """Security review (auto-fe1rl): a session's own bearer naming another
    session is refused, as fetch-origin refuses it: the sync would use that
    session's organization's GitHub token and rewrite its managed clone. A
    session of another organization is not even told that it exists."""
    from tools.dashboard import api_auth, microvm_worktrees, org_identity, tmux_route
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"tmux_name": name})
    monkeypatch.setattr(org_identity, "session_org_slug", lambda row: "own-org")

    out, _worktrees, tokens = kinds
    clone, _worktree, advance = out["app"]
    before = _g(clone, "rev-parse", "refs/heads/master")
    advance()
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-other-session", org=org))
    if vm:
        monkeypatch.setattr(tmux_route, "runtime_host", lambda session: "b4" * 32)
        monkeypatch.setattr(microvm_worktrees, "_host_call",
                            lambda *a, **k: pytest.fail("the host was called"))
    resp = route("app")
    assert resp.status_code == status, resp.text
    assert tokens == [] and _g(clone, "rev-parse", "refs/heads/master") == before


def test_a_vm_sessions_fetch_origin_sends_the_refreshed_origin_branches(
        kinds, route, test_client, monkeypatch, tmp_path):
    """auto-8yrrt: fetch-origin for a microVM session (the route's runtime
    forward) refreshes the managed clone from GitHub with the session's
    organization's token, as for a container, then sends the guest every
    refreshed origin branch (with the refs map) through its host's
    sync-base, and reports the count the guest applied."""
    import json

    from tools.dashboard import microvm_worktrees, tmux_route

    out, _worktrees, tokens = kinds
    clone, _worktree, advance = out["app"]
    guest_base = _g(clone, "rev-parse", "refs/heads/master")
    head = advance()
    sent = []

    async def host_call(session, host, method, path, *, body=None, headers=None):
        if path.endswith("/status"):
            return 200, json.dumps({"base_head": guest_base}).encode()
        sent.append((method, path, body))
        return 200, json.dumps({"branches": 1, "pruned": 0}).encode()   # the guest's answer

    monkeypatch.setattr(tmux_route, "runtime_host", lambda session: "b4" * 32)
    monkeypatch.setattr(microvm_worktrees, "_host_call", host_call)
    monkeypatch.setattr(microvm_worktrees, "_clone_for", lambda session, name: clone)
    resp = test_client.post(f"/api/worktrees/{SESSION}/app/fetch-origin")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"fetched": True, "repo": "app",
                           "remote": "git@github.com:acme/app.git", "branches": 1}
    assert tokens == [("acme", "acme-org")]
    assert _g(clone, "rev-parse", "refs/remotes/origin/master") == head
    [(method, path, bundle)] = sent
    assert (method, path) == ("POST", f"/api/worktrees/{SESSION}/app/sync-base")
    (tmp_path / "origin.bundle").write_bytes(bundle)
    heads = dict(line.split()[::-1] for line in _g(
        clone, "bundle", "list-heads", str(tmp_path / "origin.bundle")).splitlines())
    assert heads["refs/remotes/origin/master"] == head
    assert microvm_worktrees.ORIGIN_REFS in heads


def test_the_fetch_origin_command_names_the_clones_repo_and_sends_no_token_in_a_vm(tmp_path):
    """auto-8yrrt: in a VM clone the origin is the launch bundle, so the
    command takes the repository's name from the clone's
    autonomy.worktree.repo (its commit setup writes it); with no session
    token it sends no Authorization header (the relay names the session)."""
    import http.server
    import json
    import os
    import sys
    import threading

    seen = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"], seen["auth"] = self.path, self.headers.get("Authorization")
            body = json.dumps({"fetched": True, "remote": "git@github.com:acme/app.git",
                               "branches": 1}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    repo = tmp_path / "clone"
    repo.mkdir()
    _g(repo, "init", "-q")
    _g(repo, "remote", "add", "origin", "/workspace/.autonomy-bundle/repos/app.bundle")
    _g(repo, "config", "autonomy.worktree.repo", "app")
    env = {k: v for k, v in os.environ.items() if k != "CROSSTALK_TOKEN"}
    env.update(AUTONOMY_SESSION=SESSION, GRAPH_API=f"http://127.0.0.1:{server.server_port}")
    env.pop("AUTONOMY_DASHBOARD", None)
    tool = Path(__file__).resolve().parents[3] / "agents/capabilities/github/bin/fetch-origin"
    done = subprocess.run([sys.executable, str(tool)], cwd=repo, env=env, capture_output=True,
                          text=True, timeout=30)
    server.shutdown()
    assert done.returncode == 0, done.stderr
    assert seen == {"path": f"/api/worktrees/{SESSION}/app/fetch-origin", "auth": None}
