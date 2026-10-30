"""Tests for the gh passthrough shim (auto-hof9c, design f7c4c109-91a §1c).

The shim's contract: byte-for-byte passthrough for everything, exit code
always the real gh's, and exactly one post-hook — declare-review-binding.sh
after a successful ``pr create``. Tests copy the shim into a tmp dir with a
stub helper beside it and a stub ``gh`` on PATH, then drive it like a
session would.
"""

from __future__ import annotations

import functools
import os
import shutil
import sys
import stat
import subprocess
from pathlib import Path

import pytest

SHIM_SRC = Path(__file__).resolve().parents[1] / "capabilities" / "github" / "bin" / "gh"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture()
def shim_env(tmp_path):
    """Shim + stub helper in one dir; stub gh in a separate PATH dir."""
    tool_dir = tmp_path / "github-tools"
    tool_dir.mkdir()
    shim = tool_dir / "gh"
    shutil.copy(SHIM_SRC, shim)
    shim.chmod(0o755)

    calls = tmp_path / "calls.log"
    helper_log = tmp_path / "helper.log"

    _write_exec(tool_dir / "declare-review-binding.sh", (
        "#!/bin/sh\n"
        f"echo helper-ran >> {helper_log}\n"
        "exit ${HELPER_RC:-0}\n"
    ))

    path_dir = tmp_path / "bin"
    path_dir.mkdir()
    _write_exec(path_dir / "gh", (
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" >> {calls}\n'
        'echo "real-gh-stdout $*"\n'
        "exit ${GH_RC:-0}\n"
    ))

    env = {
        **os.environ,
        "PATH": f"{path_dir}:{os.environ['PATH']}",
        # Point the cap-bin exclusion somewhere inert.
        "AUTONOMY_CAPABILITY_BIN": str(tmp_path / "cap-bin"),
    }
    return shim, env, calls, helper_log


def _run(shim, env, *args, extra_env=None):
    return subprocess.run(
        [str(shim), *args],
        env={**env, **(extra_env or {})},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_non_pr_create_passes_through_verbatim(shim_env):
    shim, env, calls, helper_log = shim_env
    result = _run(shim, env, "api", "-i", "/repos/x/y/pulls/1",
                  "--header", "If-None-Match: abc")
    assert result.returncode == 0
    assert "real-gh-stdout" in result.stdout
    # Every arg — flags, values with spaces — reached the real gh intact.
    assert calls.read_text().splitlines() == [
        "api", "-i", "/repos/x/y/pulls/1", "--header", "If-None-Match: abc",
    ]
    assert not helper_log.exists(), "helper must not run for non-pr-create"


def test_passthrough_propagates_exit_code(shim_env):
    shim, env, _calls, helper_log = shim_env
    result = _run(shim, env, "pr", "view", extra_env={"GH_RC": "4"})
    assert result.returncode == 4
    assert not helper_log.exists()


def test_failed_pr_create_skips_helper_and_keeps_rc(shim_env):
    shim, env, _calls, helper_log = shim_env
    result = _run(shim, env, "pr", "create", "--fill", extra_env={"GH_RC": "1"})
    assert result.returncode == 1
    assert not helper_log.exists(), "helper must not run when pr create failed"


def test_successful_pr_create_runs_helper_once(shim_env):
    shim, env, calls, helper_log = shim_env
    result = _run(shim, env, "pr", "create", "--title", "t", "--body", "b")
    assert result.returncode == 0
    assert calls.read_text().splitlines() == [
        "pr", "create", "--title", "t", "--body", "b",
    ]
    assert helper_log.read_text().splitlines() == ["helper-ran"]
    assert "review binding declared" in result.stdout


def test_helper_failure_prompts_but_preserves_success(shim_env):
    shim, env, _calls, helper_log = shim_env
    result = _run(shim, env, "pr", "create", extra_env={"HELPER_RC": "3"})
    # The PR was created — the gh call's success must survive helper failure.
    assert result.returncode == 0
    assert helper_log.read_text().splitlines() == ["helper-ran"]
    assert "NOT linked" in result.stdout
    assert "declare-review-binding.sh" in result.stdout


# ── Broker mode (auto-l3j2q) ─────────────────────────────────────────────

BROKER_SRC = SHIM_SRC.parent / "gh-broker"


def test_broker_mode_forwards_every_command_to_gh_broker(shim_env, tmp_path):
    """With AUTONOMY_FETCH_ORIGIN_REPOS set (the fetch-origin rule), the shim
    runs gh-broker beside it, never the real gh, and keeps its exit code."""
    shim, env, calls, helper_log = shim_env
    _write_exec(shim.parent / "gh-broker", (
        "import os, sys\n"
        "print('broker', *sys.argv[1:], 'real=' + os.environ['AUTONOMY_REAL_GH'])\n"
        "sys.exit(5)\n"
    ))
    r = _run(shim, env, "pr", "create", "--title", "x",
             extra_env={"AUTONOMY_FETCH_ORIGIN_REPOS": "acme/app"})
    assert r.returncode == 5
    assert r.stdout.startswith("broker pr create --title x real=") and r.stdout.strip().endswith("/bin/gh")
    assert not calls.exists() and not helper_log.exists()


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
           "CROSSTALK_TOKEN": "bearer-1", "AUTONOMY_FETCH_ORIGIN_REPOS": "acme/app"}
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
           "CROSSTALK_TOKEN": "bearer-1", "AUTONOMY_FETCH_ORIGIN_REPOS": "acme/app"}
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
           "CROSSTALK_TOKEN": "bearer-1", "AUTONOMY_FETCH_ORIGIN_REPOS": "acme/app",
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
