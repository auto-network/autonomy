"""Tests for gh-broker, the session half of the dashboard's gh broker
(auto-l3j2q, auto-kwb7h)."""

from __future__ import annotations

import functools
import os
import sys
import stat
import subprocess
from pathlib import Path

import pytest



def _write_exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


BROKER_SRC = Path(__file__).resolve().parents[1] / "capabilities" / "github" / "bin" / "gh-broker"


class _Dashboard:
    """A stand-in dashboard route recording what gh-broker sends."""

    def __init__(self, reply):
        import http.server
        import json
        import threading

        self.requests = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                       "body": body})
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


def test_gh_broker_sends_argv_and_inlined_files_and_replays_the_result(tmp_path):
    import base64

    dash = _Dashboard({"exit_code": 3, "stdout_b64": base64.b64encode(b"\x00out\n").decode(),
                       "stderr": "err\n"})
    repo = tmp_path / "app"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                    "https://github.com/acme/app.git"], check=True)
    (repo / "q.graphql").write_text("query { x }")
    env = {**os.environ, "AUTONOMY_SESSION": "auto-1", "GRAPH_API": dash.url,
           "CROSSTALK_TOKEN": "bearer-1"}
    r = subprocess.run([sys.executable, str(BROKER_SRC), "api", "graphql", "-F", "query=@q.graphql",
                        "--input", "-"], cwd=repo, env=env, input=b"{\"a\":1}",
                       capture_output=True, timeout=30)
    dash.server.shutdown()
    assert (r.returncode, r.stdout, r.stderr) == (3, b"\x00out\n", b"err\n")
    (req,) = dash.requests
    assert req["path"] == "/api/worktrees/auto-1/app/gh" and req["auth"] == "Bearer bearer-1"
    body = req["body"]
    assert body["argv"] == ["api", "graphql", "-F", "query=@q.graphql", "--input", "-"]
    assert {k: base64.b64decode(v) for k, v in body["files"].items()} == {
        "q.graphql": b"query { x }", "-": b"{\"a\":1}"}
    assert Path(body["toplevel"]).resolve() == repo.resolve()


def test_gh_broker_runs_help_and_version_locally(tmp_path):
    real = tmp_path / "real-gh"
    _write_exec(real, '#!/bin/sh\necho "local $*"\n')
    env = {**os.environ, "AUTONOMY_REAL_GH": str(real), "GRAPH_API": "http://127.0.0.1:9"}
    for args in (["--version"], ["pr", "view", "--help"]):
        r = subprocess.run([sys.executable, str(BROKER_SRC), *args], env=env, capture_output=True,
                           text=True, timeout=30)
        assert r.stdout == f"local {' '.join(args)}\n"


# ── Broker mode, gated writes (auto-kwb7h) ───────────────────────────────

class _ApprovalDashboard:
    """The gh route answers with an approval; GET /api/approvals/<id> answers
    from *polls* in turn (the last one repeats)."""

    def __init__(self, polls):
        import http.server
        import json
        import threading

        self.gets = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def _send(self, obj):
                data = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self._send({"exit_code": 0, "stdout_b64": "", "stderr": "", "tier": "gated_write",
                            "refused": False, "approval": {"id": "central-x",
                                                           "command": "gh pr merge 5 --merge",
                                                           "repository": "acme/app"}})

            def do_GET(self):
                outer.gets.append(self.path)
                self._send(polls[min(len(outer.gets), len(polls)) - 1])

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


def _broker(tmp_path, dash, *argv):
    env = {**os.environ, "AUTONOMY_SESSION": "auto-1", "GRAPH_API": dash.url,
           "CROSSTALK_TOKEN": "bearer-1"}
    repo = tmp_path / "app"
    if not repo.exists():
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                        "https://github.com/acme/app.git"], check=True)
    return subprocess.run([sys.executable, str(BROKER_SRC), *argv], cwd=repo, env=env,
                          capture_output=True, text=True, timeout=30)


def test_gh_broker_outside_a_checkout_needs_repo(tmp_path):
    dash = _Dashboard({"exit_code": 0, "stdout_b64": "", "stderr": ""})
    env = {**os.environ, "AUTONOMY_SESSION": "auto-1", "GRAPH_API": dash.url,
           "CROSSTALK_TOKEN": "bearer-1",
           "GIT_CEILING_DIRECTORIES": str(tmp_path)}
    run = functools.partial(subprocess.run, cwd=tmp_path, env=env, capture_output=True,
                            text=True, timeout=30)
    r = run([sys.executable, str(BROKER_SRC), "pr", "list"])
    assert r.returncode == 1 and "not a git repository" in r.stderr and dash.requests == []
    r = run([sys.executable, str(BROKER_SRC), "pr", "list", "-R", "acme/lib"])
    dash.server.shutdown()
    assert r.returncode == 0
    assert [q["path"] for q in dash.requests] == ["/api/worktrees/auto-1/lib/gh"]


def test_gh_broker_waits_for_the_approval_and_prints_the_run(tmp_path):
    import base64
    pending = {"id": "central-x", "result": None}
    done = {"id": "central-x", "result": {"approved": True, "execution": {
        "ok": True, "exit_code": 0, "stdout_b64": base64.b64encode(b"merged\n").decode(),
        "stderr": "! Merged\n"}}}
    dash = _ApprovalDashboard([pending, pending, done])
    r = _broker(tmp_path, dash, "pr", "merge", "5", "--merge")
    dash.server.shutdown()
    assert r.returncode == 0 and r.stdout == "merged\n"
    assert "Waiting for their decision in Central (approval central-x" in r.stderr
    assert "gh pr merge 5 --merge" in r.stderr and "! Merged" in r.stderr
    assert dash.gets == ["/api/approvals/central-x?wait=55"] * 3


@pytest.mark.parametrize("outcome,needle", [("declined", "the member declined it"),
                                            ("canceled", "it was canceled")])
def test_gh_broker_reports_a_decline_and_fails(tmp_path, outcome, needle):
    dash = _ApprovalDashboard([{"id": "central-x", "result": {"approved": False, "outcome": outcome}}])
    r = _broker(tmp_path, dash, "pr", "merge", "5", "--merge")
    dash.server.shutdown()
    assert r.returncode == 1 and needle in r.stderr and "Nothing was sent to GitHub" in r.stderr
