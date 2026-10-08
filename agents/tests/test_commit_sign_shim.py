"""Commit signing carries no session or worktree identity in git config
(operator, 2026-10-08).

git config run in a worktree writes the managed clone's shared file, so a
session or repo name stored there is read by every other session on that
clone (auto-1007-022422 found one naming a session that no longer existed).
The shim therefore sends only the commit bytes, under the session's bearer,
and worktree setup writes no such value and clears the ones older setups
left.
"""

from __future__ import annotations

import base64
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents import workspace_manager as wm

SHIM = Path(__file__).resolve().parents[1] / "commit_sign_shim.sh"
SIG = "-----BEGIN PGP SIGNATURE-----\n\niQEz\n=abcd\n-----END PGP SIGNATURE-----"


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def dashboard():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            seen.append({"auth": self.headers.get("Authorization"),
                         "body": json.loads(self.rfile.read(length))})
            self._reply({"id": "central-" + "a" * 32})

        def do_GET(self):
            self._reply({"result": {"approved": True, "signature": SIG}})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", seen=seen)
    server.shutdown()


def test_the_shim_sends_only_the_commit_under_the_bearer(tmp_path, dashboard):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    # What an older setup left in the shared config must not be sent.
    _git(repo, "config", "autonomy.sign.session", "auto-dead")
    _git(repo, "config", "autonomy.sign.repo", "enterprise-auto-dead")
    commit = b"tree " + b"a" * 40 + b"\nauthor A <a@x> 0 +0000\ncommitter A <a@x> 0 +0000\n\nfix\n"
    out = subprocess.run(
        ["bash", str(SHIM), "--status-fd=2", "-bsau", "key"], cwd=repo, input=commit,
        capture_output=True, timeout=30,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "GRAPH_API": dashboard.url,
             "CROSSTALK_TOKEN": "session-token", "HOME": str(tmp_path)},
    )
    assert out.returncode == 0, out.stderr.decode()
    assert out.stdout.decode().strip() == SIG
    assert dashboard.seen == [{
        "auth": "Bearer session-token",
        "body": {"kind": "commit_sign",
                 "request": {"payload_b64": base64.b64encode(commit).decode()}},
    }]


def test_worktree_setup_writes_no_signing_identity_and_clears_the_old(tmp_path, monkeypatch):
    clone = tmp_path / "clone"
    clone.mkdir()
    _git(clone, "init", "-q")
    subprocess.run(["git", "-c", "user.name=A", "-c", "user.email=a@x", "commit", "-q",
                    "--allow-empty", "-m", "base"], cwd=clone, check=True)
    worktree = tmp_path / "wt" / "repo-auto-1"
    _git(clone, "worktree", "add", "-q", str(worktree))
    _git(worktree, "config", "autonomy.sign.session", "auto-dead")
    _git(worktree, "config", "autonomy.sign.repo", "repo-auto-dead")
    from tools.graph import commit_policy
    monkeypatch.setattr(commit_policy, "resolve_commit_policy", lambda **_kw: SimpleNamespace(
        payload={"signature_requirement": "gpg", "author_policy": {}}))
    assert wm.configure_commit_signing(worktree, repo_slug="repo", shim_path="/shim") is True
    config = _git(clone, "config", "--list")
    assert "autonomy.sign.session" not in config and "autonomy.sign.repo" not in config
    assert "gpg.program=/shim" in config and "commit.gpgsign=true" in config
