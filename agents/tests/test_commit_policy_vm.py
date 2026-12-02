"""A VM session's commits carry its workspace's commit policy (auto-5xjcf,
graph://aaecb7c9-ab2 task 1): the same git config and hook scripts a
container's worktree setup writes, carried in the launch bundle, and the
hooks and the signing shim working through the guest's relay without a
token (no Authorization header), as the graph CLI does in a VM."""

from __future__ import annotations

import base64
import http.server
import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents import workspace_manager as wm

SHIM = Path(__file__).resolve().parents[1] / "commit_sign_shim.sh"
SIG = "-----BEGIN PGP SIGNATURE-----\n\niQEz\n=abcd\n-----END PGP SIGNATURE-----"
IDENTITY = {"name": "Autonomy Bot", "email": "bot@autonomy.network"}


def _policy(monkeypatch, payload):
    from tools.graph import commit_policy
    monkeypatch.setattr(commit_policy, "resolve_commit_policy",
                        lambda **_kw: SimpleNamespace(payload=payload))


def test_the_policy_config_is_the_trailer_and_the_signing_entries(monkeypatch):
    _policy(monkeypatch, {"signature_requirement": "signoff_and_gpg",
                          "author_policy": {"required_identity": IDENTITY}})
    entries, signing = wm.commit_policy_git_config(repo_slug="o/r", shim_path="/shim")
    assert signing is True
    assert entries == [
        ("autonomy.provenance.trailer", "true"), ("commit.gpgSign", "true"),
        ("gpg.program", "/shim"), ("autonomy.sign.requireSignoff", "true"),
        ("user.email", "bot@autonomy.network"), ("user.signingKey", "bot@autonomy.network"),
        ("user.name", "Autonomy Bot")]
    _policy(monkeypatch, {"signature_requirement": "none",
                          "author_policy": {"provenance_trailer": False}})
    assert wm.commit_policy_git_config(repo_slug="o/r") == (
        [("autonomy.provenance.trailer", "false")], False)


def test_a_policy_that_cannot_be_resolved_still_gives_the_hooks(monkeypatch):
    from tools.graph import commit_policy

    def fail(**_kw):
        raise RuntimeError("settings unreadable")
    monkeypatch.setattr(commit_policy, "resolve_commit_policy", fail)
    setup = wm.session_commit_setup(repo_slug="o/r", repo_name="autonomy")
    assert setup["config"] == [["autonomy.worktree.repo", "autonomy"]]
    assert set(setup["hooks"]) == {"commit-msg", *wm._INVALIDATION_HOOK_NAMES}



def test_a_vm_clone_commits_as_its_orgs_declared_identity(monkeypatch):
    """A VM's clone is standalone (its first commit failed "Author identity
    unknown", 2026-12-01). It gets the identity a container's worktree gets:
    the operator's declared one for the org, never a managed clone's."""
    monkeypatch.setattr(wm, "commit_identity",
                        lambda org: {"acme": ("Ada Operator", "ada@acme.example")}.get(org))
    _policy(monkeypatch, {"signature_requirement": "none", "author_policy": {}})
    config = wm.session_commit_setup(repo_slug="o/r", repo_name="autonomy", org="acme")["config"]
    assert ["user.name", "Ada Operator"] in config and ["user.email", "ada@acme.example"] in config
    config = wm.session_commit_setup(repo_slug="o/r", repo_name="autonomy", org="other")["config"]
    assert not [k for k, _v in config if k.startswith("user.")]     # none declared: nothing guessed


def test_a_signed_policys_author_wins_over_the_declared_one(monkeypatch):
    monkeypatch.setattr(wm, "commit_identity", lambda org: ("Ada Operator", "ada@acme.example"))
    monkeypatch.setattr(wm, "commit_policy_git_config", lambda **kw: (
        [("user.name", "Autonomy Bot"), ("user.email", "bot@autonomy.network")], True))
    config = wm.session_commit_setup(repo_slug="o/r", repo_name="autonomy", org="acme")["config"]
    assert [v for k, v in config if k == "user.name"] == ["Autonomy Bot"]


def test_commit_identity_reads_the_orgs_row(monkeypatch):
    from tools.graph import settings_ops
    rows = {"acme": {"payload": {"name": "Ada Operator", "email": "ada@acme.example"}},
            "half": {"payload": {"name": "No Email"}}}
    seen = []

    def read(set_id, key, **kw):
        seen.append((set_id, key, kw.get("org")))
        return rows.get(key)
    monkeypatch.setattr(settings_ops, "read_set_key", read)
    assert wm.commit_identity("acme") == ("Ada Operator", "ada@acme.example")
    assert seen == [("autonomy.commit.identity", "acme", "personal")]
    assert wm.commit_identity("half") is None
    assert wm.commit_identity("none") is None
    assert wm.commit_identity(None) is None

@pytest.fixture
def dashboard():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _reply(self, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            seen.append(("GET", self.path, self.headers.get("Authorization")))
            if self.path.startswith("/api/provenance-stamp"):
                return self._reply(b"autonomy://PERSONA/auto-vm-1/7\n", "text/plain")
            self._reply({"result": {"approved": True, "signature": SIG}})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            seen.append(("POST", self.path, self.headers.get("Authorization"),
                         json.loads(self.rfile.read(length) or b"{}")))
            self._reply({"id": "central-" + "a" * 32})

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", seen=seen)
    server.shutdown()


def _vm_env(tmp_path, dashboard):
    env = {k: v for k, v in os.environ.items()
           if k not in ("CROSSTALK_TOKEN", "AUTONOMY_SESSION", "GRAPH_API")}
    env.update(AUTONOMY_SESSION_BACKEND="microvm", GRAPH_API=dashboard.url, HOME=str(tmp_path))
    return env


def test_in_a_vm_the_hook_stamps_through_the_relay_without_a_token(tmp_path, dashboard):
    repo = tmp_path / "repo"
    repo.mkdir()
    env = _vm_env(tmp_path, dashboard)
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=env, check=True,
                                    capture_output=True, text=True).stdout
    run("init", "-q", "-b", "session/auto-vm-1")
    run("config", "user.name", "T")
    run("config", "user.email", "t@x")
    assert wm._install_commit_msg_hook(repo) is True
    (repo / "a").write_text("a")
    run("add", "a")
    run("commit", "-q", "-m", "change")
    assert "Autonomy-Provenance: autonomy://PERSONA/auto-vm-1/7" in run("log", "-1", "--pretty=%B")
    stamps = [s for s in dashboard.seen if s[1].startswith("/api/provenance-stamp")]
    assert stamps == [("GET", "/api/provenance-stamp?format=locator", None)]


def test_in_a_vm_the_shim_asks_for_the_signature_without_a_token(tmp_path, dashboard):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    commit = b"tree " + b"a" * 40 + b"\nauthor A <a@x> 0 +0000\ncommitter A <a@x> 0 +0000\n\nfix\n"
    out = subprocess.run(["bash", str(SHIM), "--status-fd=2", "-bsau", "key"], cwd=repo,
                         input=commit, capture_output=True, timeout=30,
                         env=_vm_env(tmp_path, dashboard))
    assert out.returncode == 0, out.stderr.decode()
    assert out.stdout.decode().strip() == SIG
    assert dashboard.seen[0] == ("POST", "/api/approvals", None, {
        "kind": "commit_sign", "request": {"payload_b64": base64.b64encode(commit).decode()}})
    assert all(s[2] is None for s in dashboard.seen)


def test_worktree_commands_reach_the_dashboard_without_a_token_only_in_a_vm(monkeypatch, dashboard):
    from tools.graph import worktree_cmd

    monkeypatch.delenv("CROSSTALK_TOKEN", raising=False)
    monkeypatch.setenv("GRAPH_API", dashboard.url)
    monkeypatch.delenv("AUTONOMY_SESSION_BACKEND", raising=False)
    with pytest.raises(worktree_cmd.WorktreeCommandError, match="CROSSTALK_TOKEN"):
        worktree_cmd._api_request("GET", "/api/worktrees/x")
    monkeypatch.setenv("AUTONOMY_SESSION_BACKEND", "microvm")
    worktree_cmd._api_request("GET", "/api/worktrees/x")
    assert dashboard.seen[-1] == ("GET", "/api/worktrees/x", None)


def test_a_vm_clone_ends_up_configured_exactly_as_a_container_worktree(monkeypatch, tmp_path):
    """Parity against the real container path: a worktree set up by
    configure_commit_signing and the two hook installers, and a plain clone
    set up by the guest agent's apply_commit_setup from the launch bundle's
    session_commit_setup, give the same value for every key the setup
    names and the same hook files."""
    import importlib.machinery
    import importlib.util

    _policy(monkeypatch, {"signature_requirement": "signoff_and_gpg",
                          "author_policy": {"required_identity": IDENTITY}})
    git = lambda cwd, *a: subprocess.run(["git", "-C", str(cwd), *a], check=True,
                                         capture_output=True, text=True).stdout.strip()
    # The container: a managed clone and the session's worktree on it.
    clone = tmp_path / "managed"
    clone.mkdir()
    git(clone, "init", "-q", "-b", "master")
    git(clone, "-c", "user.name=a", "-c", "user.email=a@x", "commit", "-q", "--allow-empty", "-m", "base")
    worktree = tmp_path / "worktrees" / "auto-1" / "autonomy"
    git(clone, "worktree", "add", "-q", "-b", "session/auto-1", str(worktree))
    assert wm.configure_commit_signing(worktree, repo_slug="o/r") is True
    assert wm._install_commit_msg_hook(worktree) is True
    assert wm._install_invalidation_hooks(worktree, "autonomy") is True
    # The VM: the bundle's clone, set up by the guest agent.
    vm = tmp_path / "vm" / "autonomy"
    git(tmp_path, "clone", "-q", str(clone), str(vm))
    agent_path = Path(__file__).resolve().parents[2] / "tools/fleet/firecracker/guest/fc-guest-agent"
    monkeypatch.setenv("FC_IDKIT_DIR", str(agent_path.parents[3] / "network/idkit"))
    loader = importlib.machinery.SourceFileLoader("fc_guest_agent_parity", str(agent_path))
    agent = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(agent)
    setup = wm.session_commit_setup(repo_slug="o/r", repo_name="autonomy")
    agent.apply_commit_setup(str(vm), setup, os.getuid(), os.getgid())
    for key, _value in setup["config"]:
        assert git(vm, "config", "--get", key) == git(worktree, "config", "--get", key), key
    container_hooks = Path(git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    for name in setup["hooks"]:
        assert (vm / ".git" / "hooks" / name).read_text() == (container_hooks / name).read_text(), name
