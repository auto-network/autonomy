"""auto-2uxol.4: the graph commands that need the session's dashboard work in
a microVM session, which holds no session token by design (design
graph://11b8d0f1-4b0 §3.3, §10.5 contract R: the relay's channel is the
identity). With AUTONOMY_SESSION_BACKEND=microvm and no CROSSTALK_TOKEN each
command sends its request with no Authorization header and exits 0; in a
container environment without a token each still exits 1 with today's
message; with a token it sends that token, as before. The real CLI runs in
a subprocess against a server that records what it receives."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]

COMMANDS = ["crosstalk send", "set-label", "set-topics", "set-role", "share", "ui-design",
            "mission", "turn-correction", "dropbox"]


class _Recorder(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def _any(self):
        n = int(self.headers.get("content-length") or 0)
        if n:
            self.rfile.read(n)
        self.seen.append((self.command, self.path, self.headers.get("Authorization")))
        data = json.dumps({"ok": True, "id": "d1", "design_id": "d1", "items": [],
                           "missions": []}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_PATCH = _any

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    _Recorder.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", _Recorder.seen
    srv.shutdown()


def _argv(command: str, tmp: Path, api: str) -> list[str]:
    shared = tmp / "f.txt"
    shared.write_text("hi\n")
    design = tmp / "design"
    design.mkdir(exist_ok=True)
    (design / "main.html").write_text("<html></html>\n")
    return {
        "crosstalk send": ["crosstalk", "send", "auto-peer", "hello"],
        "set-label": ["set-label", "a label"],
        "set-topics": ["set-topics", "line 1", "line 2"],
        "set-role": ["set-role", "builder"],
        "share": ["share", str(shared), "--alt", "a", "--caption", "c"],
        "ui-design": ["ui-design", "A design", str(design), "--api", api, "--once"],
        "mission": ["mission", "list"],
        "turn-correction": ["turn-correction", "suggest", "the corrected text"],
        "dropbox": ["dropbox", "list"],
    }[command]


def _run(argv, api, tmp, **env):
    """The CLI as a session runs it: no $TMUX, no token unless given."""
    # The CLI's own environment is built fresh, so the test process's store
    # redirects do not reach it: without an orgs dir the CLI's personal store
    # resolved to the checkout's data/personal.db and created it (auto-eqbbu).
    base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp),
            "PYTHONPATH": str(REPO), "GRAPH_API": api, "AUTONOMY_SESSION": "auto-vm-1",
            "AUTONOMY_ORGS_DIR": str(tmp / "orgs"),
            # share files into the session's run dir: this test's, not the
            # checkout's data/agent-runs.
            "DASHBOARD_AGENT_RUNS_DIR": str(tmp / "agent-runs")}
    (tmp / "agent-runs").mkdir(exist_ok=True)
    return subprocess.run([sys.executable, "-m", "tools.graph", *argv], cwd=tmp,
                          env={**base, **env}, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("command", COMMANDS)
def test_in_a_vm_session_the_command_sends_no_bearer_and_succeeds(server, tmp_path, command):
    api, seen = server
    proc = _run(_argv(command, tmp_path, api), api, tmp_path,
                AUTONOMY_SESSION_BACKEND="microvm")
    assert proc.returncode == 0, proc.stderr
    assert seen, "no request reached the dashboard"
    assert all(auth is None for _m, _p, auth in seen), seen


@pytest.mark.parametrize("command", COMMANDS)
def test_in_a_container_without_a_token_the_command_still_refuses(server, tmp_path, command):
    api, seen = server
    proc = _run(_argv(command, tmp_path, api), api, tmp_path)
    assert proc.returncode == 1
    assert "Error: not inside tmux and $CROSSTALK_TOKEN not set." in proc.stderr
    assert seen == []


@pytest.mark.parametrize("command", COMMANDS)
def test_with_a_token_the_command_sends_it(server, tmp_path, command):
    api, seen = server
    proc = _run(_argv(command, tmp_path, api), api, tmp_path,
                CROSSTALK_TOKEN="tok-123", AUTONOMY_SESSION_BACKEND="microvm")
    assert proc.returncode == 0, proc.stderr
    assert seen and all(auth == "Bearer tok-123" for _m, _p, auth in seen), seen


def test_the_container_refusal_inside_tmux_is_unchanged(monkeypatch, capsys):
    """With $TMUX set and /.dockerenv present and no token, a container still
    exits 1 with its own message; the VM marker alone changes that."""
    from tools.graph import cli

    monkeypatch.delenv("CROSSTALK_TOKEN", raising=False)
    monkeypatch.delenv("AUTONOMY_SESSION_BACKEND", raising=False)
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1,0")

    class Done:
        stdout, returncode = "auto-c\n", 1

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Done())
    real_exists = os.path.exists
    monkeypatch.setattr(os.path, "exists",
                        lambda p: True if p == "/.dockerenv" else real_exists(p))
    with pytest.raises(SystemExit) as exc:
        cli._resolve_crosstalk_token()
    assert exc.value.code == 1
    assert "container session without $CROSSTALK_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("AUTONOMY_SESSION_BACKEND", "microvm")
    assert cli._resolve_crosstalk_token() == ""
    assert cli._bearer("") == {} and cli._bearer("t") == {"Authorization": "Bearer t"}
