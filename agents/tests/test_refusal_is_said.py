"""What asks the operator for an approval says why the dashboard refused it."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

AGENTS = Path(__file__).resolve().parents[1]
WAYS = {
    "jira": (["bash", "-c", f'. "{AGENTS}/capabilities/jira/tools/_jira_lib.sh"; printf "{{}}" > request.json; '
              'jira_approval_wait request.json'], ""),
    "mail": ([sys.executable, str(AGENTS / "capabilities/mailbox/tools/mail-send"), "--to", "a@example.com",
              "--subject", "Hi"], "Hello\n"),
}


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("status, body, said", [
    (400, {"error": "invalid_request", "detail": "The text is\ntoo long."}, "too long."),
    (503, {"error": "unavailable"}, "unavailable"),
    (502, None, ""),
])
def test_the_reason_reaches_whoever_asked(tmp_path, way, status, body, said):
    class Refuses(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            data = json.dumps(body).encode() if body else b"<html>Bad Gateway</html>"
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Refuses)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    command, given = WAYS[way]
    try:
        done = subprocess.run(command, input=given, cwd=tmp_path, capture_output=True, text=True, timeout=30, env={
            **os.environ, "AUTONOMY_DASHBOARD": f"http://127.0.0.1:{server.server_port}", "CROSSTALK_TOKEN": "t"})
    finally:
        server.shutdown()
    assert done.returncode == 1 and done.stdout == ""
    assert said in done.stderr and done.stderr.strip() and "Traceback" not in done.stderr
