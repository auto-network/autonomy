"""Tests for the combined session-worktree commit-msg hook.

The hook has two self-gated steps: Signed-off-by (policy config) and the
Autonomy-Provenance trailer (session worktree). These tests exercise the
installer's clobber rules and the hook's stamping behavior end-to-end with
real ``git commit`` runs — including the offline degradation path, since a
commit must never be blocked or left unstamped just because the dashboard
is unreachable.
"""

from __future__ import annotations

import os
import subprocess

import pytest

from agents import workspace_manager as wm


def _git(repo, *args, env_overrides=None):
    env = dict(os.environ)
    # The container test env carries real session credentials; strip them so
    # each test opts into exactly the identity it is exercising.
    env.pop("CROSSTALK_TOKEN", None)
    env.pop("AUTONOMY_SESSION", None)
    env.pop("GRAPH_API", None)
    if env_overrides:
        env.update(env_overrides)
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def session_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "session/test-sess-1234")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@local")
    return repo


def _install_hook(repo):
    assert wm._install_commit_msg_hook(repo) is True
    return repo / ".git" / "hooks" / "commit-msg"


def _commit_file(repo, name, message, env_overrides=None):
    (repo / name).write_text(name)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message, env_overrides=env_overrides)
    return _git(repo, "log", "-1", "--pretty=%B")


# ── installer clobber rules ────────────────────────────────────────

def test_install_writes_hook_and_is_idempotent(session_repo):
    hook = _install_hook(session_repo)
    assert wm._COMMIT_MSG_HOOK_MARKER in hook.read_text()
    assert os.access(hook, os.X_OK)
    assert wm._install_commit_msg_hook(session_repo) is True


def test_install_overwrites_legacy_signoff_hook(session_repo):
    hook = session_repo / ".git" / "hooks" / "commit-msg"
    hook.write_text(f"#!/bin/sh\n{wm._LEGACY_SIGNOFF_HOOK_MARKER}\nexit 0\n")
    assert wm._install_commit_msg_hook(session_repo) is True
    assert wm._COMMIT_MSG_HOOK_MARKER in hook.read_text()


def test_install_refuses_foreign_hook(session_repo):
    hook = session_repo / ".git" / "hooks" / "commit-msg"
    foreign = "#!/bin/sh\n# repo-owned hook\nexit 0\n"
    hook.write_text(foreign)
    assert wm._install_commit_msg_hook(session_repo) is False
    assert hook.read_text() == foreign


def test_invalidation_hooks_chain_foreign_hook_and_are_idempotent(session_repo):
    hooks = session_repo / ".git" / "hooks"
    hook = hooks / "post-commit"
    foreign = b"#!/bin/sh\n# repository hook\nexit 7\n"
    hook.write_bytes(foreign)
    hook.chmod(0o755)

    assert wm._install_invalidation_hooks(session_repo, "autonomy") is True
    preserved = hooks / "post-commit.autonomy-preserved"
    assert preserved.read_bytes() == foreign
    first_wrapper = hook.read_bytes()
    assert wm._INVALIDATION_HOOK_MARKER.encode() in first_wrapper

    assert wm._install_invalidation_hooks(session_repo, "autonomy") is True
    assert hook.read_bytes() == first_wrapper
    assert preserved.read_bytes() == foreign
    result = subprocess.run([str(hook)], cwd=session_repo, env={})
    assert result.returncode == 7


def test_invalidation_hook_has_bounded_fire_and_forget_client(session_repo):
    assert wm._install_invalidation_hooks(session_repo, "autonomy") is True
    for name in wm._INVALIDATION_HOOK_NAMES:
        text = (session_repo / ".git" / "hooks" / name).read_text()
        assert "--connect-timeout 0.1" in text
        assert "--max-time 0.25" in text
        assert "--retry 0" in text
        assert f'{{"reason":"{name.replace("-", "_")}"}}' in text
        assert "invalidate" in text
        assert "&)" in text


# ── stamping behavior ──────────────────────────────────────────────

def test_offline_commit_gets_branch_derived_fallback_stamp(session_repo):
    _install_hook(session_repo)
    body = _commit_file(session_repo, "a", "change a")
    assert "Autonomy-Provenance: autonomy://-/test-sess-1234/-" in body


def test_autonomy_session_env_wins_over_branch(session_repo):
    _install_hook(session_repo)
    body = _commit_file(
        session_repo, "a", "change a",
        env_overrides={"AUTONOMY_SESSION": "auto-env-name"},
    )
    assert "Autonomy-Provenance: autonomy://-/auto-env-name/-" in body


def test_amend_does_not_duplicate_trailer(session_repo):
    _install_hook(session_repo)
    _commit_file(session_repo, "a", "change a")
    _git(session_repo, "commit", "-q", "--amend", "--no-edit")
    body = _git(session_repo, "log", "-1", "--pretty=%B")
    assert body.count("Autonomy-Provenance:") == 1


def test_non_session_branch_is_not_stamped(session_repo):
    _install_hook(session_repo)
    _git(session_repo, "checkout", "-q", "-b", "feature/x")
    body = _commit_file(session_repo, "a", "change a")
    assert "Autonomy-Provenance" not in body


def test_signoff_and_provenance_compose(session_repo):
    _install_hook(session_repo)
    _git(session_repo, "config", "autonomy.sign.requireSignoff", "true")
    body = _commit_file(session_repo, "a", "change a")
    assert "Signed-off-by: Test <test@local>" in body
    assert "Autonomy-Provenance: autonomy://-/test-sess-1234/-" in body


def test_dashboard_locator_is_used_when_reachable(session_repo, tmp_path):
    """The hook consumes the dashboard's minted locator verbatim."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/api/provenance-stamp?format=locator"
            if self.headers.get("Authorization") == "Bearer tok123":
                payload = b"autonomy://PERSONAKEY/auto-x/42\n"
            else:
                payload = b"unauthorized"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _install_hook(session_repo)
        body = _commit_file(
            session_repo, "a", "change a",
            env_overrides={
                "CROSSTALK_TOKEN": "tok123",
                "GRAPH_API": f"http://127.0.0.1:{server.server_address[1]}",
            },
        )
        assert "Autonomy-Provenance: autonomy://PERSONAKEY/auto-x/42" in body
    finally:
        server.shutdown()


def test_garbage_dashboard_response_degrades_to_fallback(session_repo):
    """A non-locator response (error page, junk) must never land in a commit."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            payload = b"<html>500 Internal Server Error</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _install_hook(session_repo)
        body = _commit_file(
            session_repo, "a", "change a",
            env_overrides={
                "CROSSTALK_TOKEN": "tok123",
                "GRAPH_API": f"http://127.0.0.1:{server.server_address[1]}",
            },
        )
        assert "Autonomy-Provenance: autonomy://-/test-sess-1234/-" in body
    finally:
        server.shutdown()


def test_policy_can_forbid_the_provenance_trailer(session_repo):
    """Operator, 2026-10-06: "No provenance trailing on Anchore commits." A
    worktree whose policy sets author_policy.provenance_trailer false gets
    autonomy.provenance.trailer=false, and the hook stamps nothing; sign-off
    still applies."""
    _install_hook(session_repo)
    _git(session_repo, "config", "autonomy.provenance.trailer", "false")
    _git(session_repo, "config", "autonomy.sign.requireSignoff", "true")
    body = _commit_file(session_repo, "a", "change a")
    assert "Autonomy-Provenance" not in body
    assert "Signed-off-by: Test <test@local>" in body


# ── per-worktree policy on a shared managed clone (auto-61ii2) ─────

@pytest.fixture
def managed_clone(tmp_path):
    """A bare managed clone with two session worktrees, as workspace setup
    builds them."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "master")
    _git(seed, "-c", "user.name=T", "-c", "user.email=t@l",
         "commit", "-q", "--allow-empty", "-m", "init")
    clone = tmp_path / "clone.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(clone))
    worktrees = {}
    for name in ("a", "b"):
        wt = tmp_path / name
        _git(clone, "worktree", "add", "-q", "-b", f"session/sess-{name}",
             str(wt), "master")
        _git(wt, "config", "user.name", "Test")
        _git(wt, "config", "user.email", "test@local")
        worktrees[name] = wt
    return clone, worktrees


def _configure(monkeypatch, worktree, trailer):
    from tools.graph import commit_policy

    class _Resolved:
        payload = {"author_policy": {"provenance_trailer": trailer}}

    monkeypatch.setattr(
        commit_policy, "resolve_commit_policy", lambda **_: _Resolved(),
    )
    wm.configure_commit_signing(worktree, repo_slug="o/r")


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_workspaces_on_one_clone_keep_their_own_trailer_policy(
    managed_clone, monkeypatch, order,
):
    """Two workspaces mounting one managed clone with opposite trailer
    policies each get their own behaviour, whichever was set up last."""
    _, worktrees = managed_clone
    policy = {"a": False, "b": True}
    for name in order:
        _configure(monkeypatch, worktrees[name], policy[name])
    wm._install_commit_msg_hook(worktrees["a"])
    assert "Autonomy-Provenance" not in _commit_file(worktrees["a"], "x", "a")
    assert "Autonomy-Provenance: autonomy://-/sess-b/-" in _commit_file(
        worktrees["b"], "y", "b",
    )


def test_shared_trailer_value_remains_the_fallback(managed_clone, monkeypatch):
    """A worktree with no value of its own still reads the clone's shared one."""
    clone, worktrees = managed_clone
    _git(clone, "config", "autonomy.provenance.trailer", "false")
    _configure(monkeypatch, worktrees["a"], True)
    assert _git(worktrees["a"], "config", "--get",
                "autonomy.provenance.trailer").strip() == "true"
    assert _git(worktrees["b"], "config", "--get",
                "autonomy.provenance.trailer").strip() == "false"


def test_worktree_config_leaves_the_managed_clone_usable(
    managed_clone, monkeypatch, tmp_path,
):
    """Enabling per-worktree config keeps the clone bare, its worktrees
    working, and the dashboard's fetch and bundle paths intact."""
    clone, worktrees = managed_clone
    _configure(monkeypatch, worktrees["a"], False)
    _configure(monkeypatch, worktrees["a"], False)  # idempotent
    assert _git(clone, "rev-parse", "--is-bare-repository").strip() == "true"
    for wt in worktrees.values():
        assert _git(wt, "rev-parse", "--is-inside-work-tree").strip() == "true"
        _git(wt, "status", "--short")
        _commit_file(wt, "z", "still commits")
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    _git(other, "-c", "user.name=T", "-c", "user.email=t@l",
         "commit", "-q", "--allow-empty", "-m", "remote")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "clone", "-q", "--bare", str(other), str(remote))
    _git(clone, "fetch", "-q", str(remote), "main:refs/remotes/other/main")
    bundle = tmp_path / "out.bundle"
    _git(clone, "bundle", "create", str(bundle), "session/sess-a")
    _git(clone, "bundle", "verify", str(bundle))
    new = tmp_path / "c"
    _git(clone, "worktree", "add", "-q", "-b", "session/sess-c", str(new),
         "master")
    _git(new, "status", "--short")


# ── the declared commit identity (autonomy.commit.identity) ─────────

def _declare(monkeypatch, identities):
    monkeypatch.setattr(wm, "commit_identity", lambda org: identities.get(org))


def test_a_session_commits_as_its_orgs_declared_identity_whatever_the_clone_says(
    managed_clone, monkeypatch,
):
    """2026-12-01: sessions wrote their own [user] into the shared managed
    clone config and every worktree on it committed under that. The declared
    identity is written per worktree, so neither the shared config nor a
    session writing to it afterwards changes the author."""
    clone, worktrees = managed_clone
    _git(clone, "config", "user.name", "Autonomy Workspace")
    _git(clone, "config", "user.email", "agent@example.com")
    _declare(monkeypatch, {"acme": ("Ada Operator", "ada@acme.example")})
    from tools.graph import commit_policy

    class _Resolved:
        payload = {}

    monkeypatch.setattr(commit_policy, "resolve_commit_policy", lambda **_: _Resolved())
    wm.configure_commit_signing(worktrees["a"], repo_slug="o/r", org="acme")
    _git(worktrees["a"], "config", "user.email", "session@wrote.this")   # a session, later
    _commit_file(worktrees["a"], "f", "work")
    assert _git(worktrees["a"], "log", "-1", "--format=%an <%ae>|%cn <%ce>").strip() == (
        "Ada Operator <ada@acme.example>|Ada Operator <ada@acme.example>")


def test_no_declared_identity_writes_none(managed_clone, monkeypatch):
    clone, worktrees = managed_clone
    _declare(monkeypatch, {})
    from tools.graph import commit_policy

    class _Resolved:
        payload = {}

    monkeypatch.setattr(commit_policy, "resolve_commit_policy", lambda **_: _Resolved())
    wm.configure_commit_signing(worktrees["a"], repo_slug="o/r", org="acme")
    assert subprocess.run(["git", "-C", str(worktrees["a"]), "config", "--worktree",
                           "--get", "user.email"], capture_output=True).returncode == 1
