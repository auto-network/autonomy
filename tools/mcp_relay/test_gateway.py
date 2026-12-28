"""L1 tests for the MCP relay: spec plumbing, authorization, scope gating.

Runs the real relay as a child over stdin and stdout, against a stubbed
dashboard and a stubbed `graph` binary, so no graph database is touched.
"""

import importlib.util
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

GATEWAY = Path(__file__).parent / "gateway.py"

# Load gateway.py as a module for in-process unit tests of pure helpers.
_spec = importlib.util.spec_from_file_location("gateway_mod", GATEWAY)
gateway_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gateway_mod)


def test_the_identity_is_what_the_tunnel_stamped():
    params = {"_meta": {"openai/session": "v1/sess", "openai/subject": "v1/subj",
                        "openai/organization": "v1/org"}}
    idn = gateway_mod.extract_identity(params)
    assert idn == {"openai_session": "v1/sess", "openai_subject": "v1/subj", "openai_org": "v1/org"}
    assert gateway_mod.identity_trusted(idn) is True


def test_without_a_session_there_is_no_identity():
    for params in (None, {}, {"_meta": {"openai/subject": "v1/u"}}, {"arguments": {"openai/session": "v1/x"}}):
        assert gateway_mod.identity_trusted(gateway_mod.extract_identity(params)) is False


# ---- authorization (stubbed dashboard) ----

_TRUSTED = {"openai_session": "v1/s", "openai_subject": "v1/u",
            "openai_org": "v1/o"}


def _poster(session_resp, crosstalk_resp=None):
    def poster(path, body):
        if "/session/" in path:       # resolve (hello) and status (per-request)
            return session_resp
        if "/crosstalk/" in path:
            return crosstalk_resp
        return None
    return poster


def test_authorize_untrusted_identity_denied():
    a = gateway_mod.authorize({"openai_session": None}, "search", {},
                              poster=_poster({"status": "approved"}))
    assert a["allowed"] is False


def test_authorize_pending_session_denied():
    a = gateway_mod.authorize(_TRUSTED, "search", {},
                              poster=_poster({"status": "pending"}))
    assert a["allowed"] is False and a["status"] == "pending"


def test_authorize_read_tool_allowed_and_scoped():
    a = gateway_mod.authorize(_TRUSTED, "search", {},
        poster=_poster({"status": "approved", "autonomy_org": "autonomy",
                        "level": "read", "bearer": "tok-read"}))
    assert a["allowed"] is True and a["org"] == "autonomy" and a["bearer"] == "tok-read"


def test_authorize_approved_without_bearer_denied():
    # The dashboard mints/attaches "bearer" exactly while the grant is live and
    # drops it the instant the grant lapses (deny/revoke/expire/re-link) — an
    # "approved" status with no bearer means the grant just lapsed between
    # polls. Must refuse rather than let the graph CLI run with no credential.
    a = gateway_mod.authorize(_TRUSTED, "search", {},
        poster=_poster({"status": "approved", "autonomy_org": "autonomy", "level": "read"}))
    assert a["allowed"] is False


def test_authorize_write_requires_readwrite():
    read_only = _poster({"status": "approved", "autonomy_org": "autonomy",
                         "level": "read", "bearer": "tok-read"})
    assert gateway_mod.authorize(_TRUSTED, "note", {}, poster=read_only)["allowed"] is False
    rw = _poster({"status": "approved", "autonomy_org": "autonomy",
                  "level": "readwrite", "bearer": "tok-rw"})
    assert gateway_mod.authorize(_TRUSTED, "note", {}, poster=rw)["allowed"] is True


def test_authorize_does_not_gate_crosstalk_send():
    # crosstalk_send is dispatched straight to /api/mcp/crosstalk/relay, which
    # enforces the per-target grant; it never reaches authorize(). The per-target
    # decision is covered by the crosstalk_send_dashboard tests above.
    linked = {"status": "approved", "autonomy_org": "autonomy",
              "level": "readwrite", "bearer": "tok-rw"}
    a = gateway_mod.authorize(_TRUSTED, "crosstalk_send", {"session": "auto-x"},
                              poster=_poster(linked))
    assert a["allowed"] is True  # gating happens in the relay endpoint, not here


def test_run_graph_passes_org_and_bearer_from_req_ctx(monkeypatch):
    captured = {}

    def fake_run(argv, capture_output, text, timeout, env):
        captured["argv"] = argv
        captured["env"] = env
        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""
        return R()

    monkeypatch.setattr(gateway_mod.subprocess, "run", fake_run)
    gateway_mod._req_ctx.org = "autonomy"
    gateway_mod._req_ctx.token = "tok-rw"
    try:
        ok, out = gateway_mod.run_graph(["search", "x"])
    finally:
        gateway_mod._req_ctx.org = None
        gateway_mod._req_ctx.token = None
    assert ok is True
    assert captured["env"]["GRAPH_ORG"] == "autonomy"
    assert captured["env"]["CROSSTALK_TOKEN"] == "tok-rw"


def test_run_graph_no_bearer_means_no_crosstalk_token(monkeypatch):
    captured = {}

    def fake_run(argv, capture_output, text, timeout, env):
        captured["env"] = env
        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""
        return R()

    monkeypatch.setattr(gateway_mod.subprocess, "run", fake_run)
    gateway_mod._req_ctx.org = None
    gateway_mod._req_ctx.token = None
    ok, out = gateway_mod.run_graph(["search", "x"])
    assert ok is True
    assert captured["env"] is None or "CROSSTALK_TOKEN" not in captured["env"]


def test_run_graph_targets_the_configured_dashboard(monkeypatch):
    # The CLI's own default (localhost:8080) is the relay container itself.
    captured = {}

    def fake_run(argv, capture_output, text, timeout, env):
        captured["env"] = env
        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""
        return R()

    monkeypatch.setattr(gateway_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(gateway_mod, "DASHBOARD_URL", "https://dashboard:8080")
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.setenv("CROSSTALK_TOKEN", "ambient-should-not-leak")
    gateway_mod._req_ctx.org = None
    gateway_mod._req_ctx.token = None
    gateway_mod.run_graph(["search", "x"])
    assert captured["env"]["GRAPH_API"] == "https://dashboard:8080"
    assert "CROSSTALK_TOKEN" not in captured["env"]


def test_hello_dashboard_pending_is_not_error():
    res = gateway_mod.hello_dashboard(_TRUSTED, {"intent": "help"},
                                      poster=_poster({"status": "pending"}))
    assert res["is_error"] is False
    assert "approve" in res["text"].lower()


def test_hello_dashboard_forwards_scope_suggestions():
    seen = {}

    def poster(path, body):
        seen.update({"path": path, "body": body})
        return {"status": "pending"}

    gateway_mod.hello_dashboard(
        _TRUSTED,
        {"intent": "write the requested design note", "access": "readwrite",
         "org": "autonomy"},
        poster=poster,
    )
    assert seen["path"] == "/api/mcp/session/resolve"
    assert seen["body"]["requested_org"] == "autonomy"
    assert seen["body"]["requested_level"] == "readwrite"


def test_hello_dashboard_reports_pending_upgrade_without_rehello_loop():
    res = gateway_mod.hello_dashboard(
        _TRUSTED,
        {"intent": "write a note", "access": "readwrite"},
        poster=_poster({"status": "approved", "autonomy_org": "autonomy",
                        "level": "read", "request_status": "pending"}),
    )
    assert res["is_error"] is False
    assert "pending operator approval" in res["text"]
    assert "do not call hello again" in res["text"].lower()


def test_hello_dashboard_never_returns_the_peer_bearer_to_the_client():
    # The resolve answer carries the chat's org-scoped dashboard API token for
    # the relay's own use; hello must not pass it on to the MCP client.
    res = gateway_mod.hello_dashboard(
        _TRUSTED, {"intent": "read notes", "access": "read"},
        poster=_poster({"status": "approved", "autonomy_org": "autonomy",
                        "level": "read", "expires_at": 1.5e9,
                        "bearer": "peer-bearer-secret", "handle": "ChatGPT-x"}),
    )
    assert res["is_error"] is False
    assert res["structured"] == {"status": "approved", "autonomy_org": "autonomy",
                                 "level": "read", "expires_at": 1.5e9}
    assert "peer-bearer-secret" not in json.dumps(res)


def test_hello_dashboard_untrusted_is_error():
    res = gateway_mod.hello_dashboard({"openai_session": None}, {},
                                      poster=_poster({"status": "pending"}))
    assert res["is_error"] is True


def test_hello_dashboard_requires_a_nonblank_intent():
    # the operator cannot approve without a reason -> reject before opening a popup
    res = gateway_mod.hello_dashboard(_TRUSTED, {"intent": "   "},
                                      poster=_poster({"status": "pending"}))
    assert res["is_error"] is True and "intent" in res["text"].lower()


class _State:
    """Minimal stand-in for the relay's request state (only .log is used)."""
    def log(self, *_a, **_k):
        pass


_STATE = _State()


def _relay_poster(status, extra=None, collect=None):
    def poster(path, body):
        if path.endswith("/api/mcp/crosstalk/relay"):
            return {"status": status, **(extra or {})}
        if path.endswith("/api/mcp/crosstalk/collect"):
            return collect if collect is not None else {"messages": []}
        return None
    return poster


def test_crosstalk_send_delivered_reports_the_stamped_source():
    # dashboard authorized+delivered in one call; the relay never delivered itself
    res = gateway_mod.crosstalk_send_dashboard(
        _TRUSTED, {"session": "auto-x", "message": "hi", "intent": "coordinate GIS"},
        _STATE, poster=_relay_poster("delivered", {"from": "ChatGPT-20260809-000000"}))
    assert res["is_error"] is False
    assert res["structured"]["status"] == "delivered"
    assert res["structured"]["from"] == "ChatGPT-20260809-000000"


def test_crosstalk_send_pending_is_success_and_says_do_not_resend():
    # a held message is queued on the approval and delivered on approve, so the
    # model must NOT resend — pending is not an error.
    res = gateway_mod.crosstalk_send_dashboard(
        _TRUSTED, {"session": "auto-x", "message": "hi", "intent": "coordinate GIS"},
        _STATE, poster=_relay_poster("pending", {"from": "ChatGPT-x"}))
    assert res["is_error"] is False and res["structured"]["status"] == "pending"
    assert "resend" in res["text"].lower()


def test_crosstalk_send_declined_never_delivers():
    res = gateway_mod.crosstalk_send_dashboard(
        _TRUSTED, {"session": "auto-x", "message": "hi", "intent": "coordinate GIS"},
        _STATE, poster=_relay_poster("denied"))
    assert res["is_error"] is True and "declined" in res["text"].lower()


def test_crosstalk_send_requires_a_linked_session():
    res = gateway_mod.crosstalk_send_dashboard(
        _TRUSTED, {"session": "auto-x", "message": "hi", "intent": "coordinate GIS"},
        _STATE, poster=_relay_poster("peer_not_linked"))
    assert res["is_error"] is True and "hello" in res["text"].lower()


def test_crosstalk_send_requires_a_nonblank_intent():
    # the operator answers "why is this chat messaging my agent?" from intent;
    # an empty reason makes the prompt unanswerable, so reject before relaying.
    res = gateway_mod.crosstalk_send_dashboard(
        _TRUSTED, {"session": "auto-x", "message": "hi", "intent": "   "},
        _STATE, poster=_relay_poster("delivered"))
    assert res["is_error"] is True and "intent" in res["text"].lower()


def test_crosstalk_inbox_drains_and_formats_replies():
    res = gateway_mod.crosstalk_inbox_dashboard(
        _TRUSTED, {}, _STATE, poster=_relay_poster("", collect={
            "handle": "ChatGPT-x",
            "messages": [{"from": "auto-s", "label": "planner",
                          "message": "your merge point conflicts", "timestamp": 0}]}))
    assert res["is_error"] is False and "your merge point conflicts" in res["text"]


def test_crosstalk_inbox_empty_is_a_clear_message():
    res = gateway_mod.crosstalk_inbox_dashboard(
        _TRUSTED, {}, _STATE, poster=_relay_poster("", collect={"messages": []}))
    assert res["is_error"] is False and "no new messages" in res["text"].lower()


def test_the_advertised_tools_and_what_hello_asks_for():
    tools = {t["name"]: t for t in gateway_mod.TOOL_DEFS}
    assert list(tools) == ["hello", "search", "read", "tail", "sessions",
                           "crosstalk_log", "note", "note_update", "crosstalk_send"]
    assert "intent" in tools["crosstalk_send"]["inputSchema"]["required"]
    assert tools["hello"]["inputSchema"]["required"] == ["intent", "access"]
    assert tools["hello"]["inputSchema"]["properties"]["access"]["enum"] == ["read", "readwrite"]


def test_sess_tag_never_leaks_the_raw_session():
    tag = gateway_mod.sess_tag({"openai_session": "v1/supersecretsession"})
    assert "supersecret" not in tag and len(tag) == 12


GRAPH_STUB = """#!/usr/bin/env bash
case "$1" in
  search)    echo '[{"source_id": "abc-123", "source_title": "Stub hit", "source_type": "note", "content": "stub content body", "source_created_at": "2026-08-09T00:00:00Z"}]' ;;
  read)      echo "full stub source body" ;;
  tail)      echo "turn 1: stub tail" ;;
  sessions)  echo "TMUX  STATE  LABEL" ;;
  crosstalk)
    if [ "$2" = "send" ]; then echo "sent"; elif [ "$2" = "broadcast" ]; then echo "broadcast"; else echo "log line"; fi ;;
  note)
    if [ "$2" = "update" ]; then echo "note updated: $3 author=$7 body=$(cat)"; else echo "note created: deadbeef-123"; fi ;;
  *)         echo "unknown stub command: $1" >&2; exit 1 ;;
esac
"""


class _Dashboard(BaseHTTPRequestHandler):
    level, asked = "read", []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).asked.append((self.path, self.headers["Authorization"], body))
        said = json.dumps({"status": "approved", "autonomy_org": "acme", "level": self.level,
                           "bearer": "chat-token"} if self.path.endswith("/session/status")
                          else {"status": "pending"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *_args):
        pass


@pytest.fixture
def relay(tmp_path):
    """The relay as the tunnel's child; ``call`` sends one message."""
    stub = tmp_path / "graph-stub"
    stub.write_text(GRAPH_STUB)
    stub.chmod(0o755)
    _Dashboard.level, _Dashboard.asked = "read", []
    dashboard = HTTPServer(("127.0.0.1", 0), _Dashboard)
    threading.Thread(target=dashboard.serve_forever, daemon=True).start()
    proc = subprocess.Popen(
        [sys.executable, str(GATEWAY), "--data-dir", str(tmp_path / "data"), "stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        env={"PATH": "/usr/bin:/bin", "GRAPH_BIN": str(stub), "MCP_RELAY_SERVICE_TOKEN": "service",
             "MCP_RELAY_DASHBOARD_URL": f"http://127.0.0.1:{dashboard.server_address[1]}"})

    def call(method, params=None, *, msg_id=1):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}) + "\n")
        proc.stdin.flush()
        while True:
            line = json.loads(proc.stdout.readline())
            if line.get("id") == msg_id:
                return line

    def tool(name, session="v1/chat", **arguments):
        meta = {"openai/session": session} if session else {}
        return call("tools/call", {"name": name, "arguments": arguments, "_meta": meta})

    call.tool, call.proc, call.data = tool, proc, tmp_path / "data"
    yield call
    proc.stdin.close()
    proc.terminate()
    proc.wait(timeout=5)
    dashboard.shutdown()
    dashboard.server_close()


@pytest.mark.parametrize("env", [{}, {"MCP_RELAY_DASHBOARD_URL": "https://d"}, {"MCP_RELAY_SERVICE_TOKEN": "t"}])
def test_without_a_dashboard_to_decide_it_does_not_start(tmp_path, env):
    done = subprocess.run([sys.executable, str(GATEWAY), "--data-dir", str(tmp_path), "stdio"], input="",
                          capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", **env}, timeout=20)
    assert done.returncode == 2 and "refusing to run" in done.stderr


@pytest.mark.parametrize("command", ["run", "peers", "approve", "revoke"])
def test_stdio_is_the_only_way_in(command):
    done = subprocess.run([sys.executable, str(GATEWAY), command], capture_output=True, text=True, timeout=20)
    assert done.returncode == 2 and "invalid choice" in done.stderr


def test_server_discover(relay):
    result = relay("server/discover")["result"]
    # DiscoverResult required fields (2026-07-28): supportedVersions (NOT
    # protocolVersions), capabilities, cacheScope, resultType, ttlMs.
    assert "2026-07-28" in result["supportedVersions"]
    assert "protocolVersions" not in result
    assert result["cacheScope"] == "private"
    assert isinstance(result["ttlMs"], int)
    assert "tools" in result["capabilities"]
    assert result["resultType"] == "complete"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "autonomy-mcp-relay"


def test_legacy_initialize_and_a_notification_without_an_answer(relay):
    relay.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    said = relay("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test", "version": "0"}})
    assert said["result"]["protocolVersion"] == "2025-06-18"


def test_tools_list(relay):
    result = relay("tools/list")["result"]
    assert result["tools"] == gateway_mod.TOOL_DEFS
    assert result["ttlMs"] > 0 and result["cacheScope"] == "private"


def test_a_chat_reads_with_the_dashboards_yes_and_not_without_an_identity(relay):
    said = relay.tool("search", query="tunnel")["result"]
    assert said["isError"] is False and said["structuredContent"]["results"][0]["source_id"] == "abc-123"
    path, token, body = _Dashboard.asked[-1]
    assert path == "/api/mcp/session/status" and token == "Bearer service" and body == {"openai_session": "v1/chat"}
    asked = len(_Dashboard.asked)
    refused = relay.tool("search", session=None, query="tunnel")["result"]
    assert refused["structuredContent"]["error"] == "not_authorized" and len(_Dashboard.asked) == asked
    assert "v1/chat" not in (relay.data / "relay.jsonl").read_text()


def test_unknown_tool(relay):
    assert relay.tool("does_not_exist")["error"]["code"] == -32602


def test_note_update_revises_through_the_real_call_path(relay):
    """The complete revised body goes on stdin to `graph note update <id> -c -`
    (a new version; earlier ones stay readable). It needs write access and
    refuses an id that is not a note id (no argv flag injection)."""
    note = {"source_id": "8811f592-84b", "text": "Revised body\nwith a second line"}
    assert relay.tool("note_update", **note)["result"]["structuredContent"]["error"] == "not_authorized"
    _Dashboard.level = "readwrite"
    ok = relay.tool("note_update", **note)["result"]
    assert ok["isError"] is False, ok
    out = ok["structuredContent"]["result"]
    assert out.startswith("note updated: 8811f592-84b author=chatgpt:")
    assert "body=Revised body\nwith a second line" in out
    for bad in ("--force", "../etc", "8811f592 --tags x", ""):
        assert relay.tool("note_update", source_id=bad, text="x")["result"]["isError"] is True, bad
    for bad in ("--evil-flag", ""):
        assert relay.tool("tail", session=bad)["result"]["isError"] is True, bad


def test_stdio_tells_a_stale_client_to_refetch_until_it_does(tmp_path):
    """ChatGPT fetches tools/list only on a connector connect/refresh, so a new
    tool (note_update) stayed invisible to live chats. Over stdio — the
    production transport — the relay emits notifications/tools/list_changed
    ahead of each response while the client's last-fetched list differs, and
    stops once the client re-fetches; the record survives a restart."""
    data = tmp_path / "d"

    def start():
        return subprocess.Popen(
            [sys.executable, str(GATEWAY), "--data-dir", str(data), "stdio"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env={"PATH": "/usr/bin:/bin", "MCP_RELAY_DASHBOARD_URL": "https://d", "MCP_RELAY_SERVICE_TOKEN": "t"})

    def send(proc, msg_id, method):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method}) + "\n")
        proc.stdin.flush()
        lines = []
        while True:
            line = json.loads(proc.stdout.readline())
            lines.append(line)
            if line.get("id") == msg_id:
                return lines

    def stop(proc):
        proc.stdin.close(); proc.terminate(); proc.wait(timeout=5)

    changed = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    proc = start()
    try:
        init = send(proc, 1, "initialize")
        assert init[-1]["result"]["capabilities"]["tools"]["listChanged"] is True
        assert init[:-1] == []                             # never ahead of initialize
        assert send(proc, 2, "ping")[:-1] == [changed]     # never fetched: stale
        assert send(proc, 3, "tools/list")[:-1] == []      # the re-fetch records it
        assert send(proc, 4, "ping")[:-1] == []            # current: silent
    finally:
        stop(proc)
    proc = start()
    try:
        assert send(proc, 5, "ping")[:-1] == []            # persisted across restarts
        (data / "tools_served.sha256").write_text("an older tool list")
        assert send(proc, 6, "ping")[:-1] == [changed]     # the list changed again
    finally:
        stop(proc)
