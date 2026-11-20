"""L1 tests for the MCP relay: spec plumbing, peer lifecycle, scope gating.

Runs the real server in a subprocess against a stubbed `graph` binary, so no
graph database is touched.
"""

import importlib.util
import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

GATEWAY = Path(__file__).parent / "gateway.py"

# Load gateway.py as a module for in-process unit tests of pure helpers.
_spec = importlib.util.spec_from_file_location("gateway_mod", GATEWAY)
gateway_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gateway_mod)

_TUNNEL_XFCC = ("By=spiffe://unified.prod.svc-global-kube.applied.mia.openai.org"
                "/ns/tunnel-service/sa/tunnel-service;Hash=abc")


def test_extract_identity_from_meta():
    headers = {"X-Forwarded-Client-Cert": _TUNNEL_XFCC}
    params = {"_meta": {"openai/session": "v1/sess", "openai/subject": "v1/subj",
                        "openai/organization": "v1/org"}}
    idn = gateway_mod.extract_identity(headers, params)
    assert idn["openai_session"] == "v1/sess"
    assert idn["openai_subject"] == "v1/subj"
    assert idn["openai_org"] == "v1/org"
    assert idn["tunnel_verified"] is True
    assert gateway_mod.identity_trusted(idn) is True


def test_extract_identity_header_fallback():
    # no _meta -> fall back to X-Openai-* headers
    headers = {"X-Openai-Session": "v1/hs", "X-Openai-Subject": "v1/hu",
               "X-Forwarded-Client-Cert": _TUNNEL_XFCC}
    idn = gateway_mod.extract_identity(headers, {})
    assert idn["openai_session"] == "v1/hs"
    assert idn["openai_subject"] == "v1/hu"
    assert idn["tunnel_verified"] is True


def test_identity_untrusted_without_tunnel_cert(monkeypatch):
    monkeypatch.setattr(gateway_mod, "REQUIRE_TUNNEL_CERT", True)
    # a real session id but NO tunnel cert -> not trustable
    idn = gateway_mod.extract_identity({}, {"_meta": {"openai/session": "v1/x"}})
    assert idn["tunnel_verified"] is False
    assert gateway_mod.identity_trusted(idn) is False
    # unless the cert requirement is disabled for local testing
    monkeypatch.setattr(gateway_mod, "REQUIRE_TUNNEL_CERT", False)
    assert gateway_mod.identity_trusted(idn) is True


def test_identity_trusted_needs_a_session():
    monkeypatch_free = gateway_mod.extract_identity({"X-Forwarded-Client-Cert": _TUNNEL_XFCC}, {})
    assert monkeypatch_free["openai_session"] is None
    assert gateway_mod.identity_trusted(monkeypatch_free) is False


# ---- dashboard-mode authorization (stubbed dashboard) ----

_TRUSTED = {"openai_session": "v1/s", "openai_subject": "v1/u",
            "openai_org": "v1/o", "tunnel_verified": True}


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


def test_dashboard_mode_strips_peer_token_from_the_advertised_schema(monkeypatch):
    monkeypatch.setattr(gateway_mod, "DASHBOARD_MODE", True)
    tools = {t["name"]: t for t in gateway_mod._advertised_tools()}
    for name, tool in tools.items():
        props = tool["inputSchema"].get("properties", {})
        req = tool["inputSchema"].get("required", [])
        for arg in ("peer_token", "peer_name"):  # registry-mode remnants
            assert arg not in props, f"{name} still advertises {arg}"
            assert arg not in req, f"{name} still requires {arg}"
    # the real args survive the strip
    assert "intent" in tools["crosstalk_send"]["inputSchema"]["required"]
    assert tools["hello"]["inputSchema"]["required"] == ["intent", "access"]
    assert tools["hello"]["inputSchema"]["properties"]["access"]["enum"] == [
        "read", "readwrite"]
    # registry mode is untouched (peer_token still there)
    monkeypatch.setattr(gateway_mod, "DASHBOARD_MODE", False)
    reg = {t["name"]: t for t in gateway_mod._advertised_tools()}
    assert "peer_token" in reg["crosstalk_send"]["inputSchema"]["properties"]
    assert reg["hello"]["inputSchema"]["required"] == ["intent"]


def test_stdio_transport_is_its_own_trust_boundary(monkeypatch):
    # Over stdio there is no TCP surface and no header to forge — the process
    # boundary is the trust boundary, so a session with no cert is still trusted.
    monkeypatch.setattr(gateway_mod, "REQUIRE_TUNNEL_CERT", True)
    idn = gateway_mod.extract_identity({}, {"_meta": {"openai/session": "v1/x"}})
    assert idn["tunnel_verified"] is False
    monkeypatch.setattr(gateway_mod, "STDIO_TRANSPORT", True)
    assert gateway_mod.identity_trusted(idn) is True
    monkeypatch.setattr(gateway_mod, "STDIO_TRANSPORT", False)
    assert gateway_mod.identity_trusted(idn) is False  # HTTP path, no cert -> untrusted


def test_sess_tag_never_leaks_the_raw_session():
    tag = gateway_mod.sess_tag({"openai_session": "v1/supersecretsession"})
    assert "supersecret" not in tag and len(tag) == 12


def test_stdio_loop_serves_tools_list(tmp_path):
    proc = subprocess.Popen(
        [sys.executable, str(GATEWAY), "--data-dir", str(tmp_path / "d"), "stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env={"PATH": "/usr/bin:/bin", "MCP_RELAY_REQUIRE_TUNNEL_CERT": "0"})
    try:
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        resp = json.loads(proc.stdout.readline())
        names = [t["name"] for t in resp["result"]["tools"]]
        assert "hello" in names and "note" in names
    finally:
        proc.stdin.close()
        proc.terminate()
        proc.wait(timeout=5)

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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def rpc(port, payload, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read()
        return resp.status, json.loads(body) if body else None


def call_tool(port, name, arguments, msg_id=1):
    return rpc(port, {
        "jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })[1]


def gateway_cli(data_dir, *argv):
    return subprocess.run(
        [sys.executable, str(GATEWAY), "--data-dir", str(data_dir), *argv],
        capture_output=True, text=True, check=True,
    ).stdout


@pytest.fixture(scope="module")
def relay(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("relay")
    stub = tmp / "graph-stub"
    stub.write_text(GRAPH_STUB)
    stub.chmod(0o755)
    data_dir = tmp / "data"
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(GATEWAY), "--data-dir", str(data_dir), "run", "--port", str(port)],
        env={"PATH": "/usr/bin:/bin", "GRAPH_BIN": str(stub)},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1):
                break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("relay did not start")
    yield {"port": port, "data_dir": data_dir}
    proc.terminate()
    proc.wait(timeout=5)


def test_health(relay):
    with urllib.request.urlopen(f"http://127.0.0.1:{relay['port']}/healthz") as resp:
        assert json.loads(resp.read())["ok"] is True


def test_server_discover(relay):
    _, resp = rpc(relay["port"], {"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
    result = resp["result"]
    # DiscoverResult required fields (2026-07-28): supportedVersions (NOT
    # protocolVersions), capabilities, cacheScope, resultType, ttlMs.
    assert "2026-07-28" in result["supportedVersions"]
    assert "protocolVersions" not in result
    assert result["cacheScope"] == "private"
    assert isinstance(result["ttlMs"], int)
    assert "tools" in result["capabilities"]
    assert result["resultType"] == "complete"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "autonomy-mcp-relay"


def test_legacy_initialize(relay):
    _, resp = rpc(relay["port"], {
        "jsonrpc": "2.0", "id": 2, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18",
                   "clientInfo": {"name": "test", "version": "0"}},
    })
    assert resp["result"]["protocolVersion"] == "2025-06-18"


def test_notification_gets_202(relay):
    status, body = rpc(relay["port"], {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert status == 202
    assert body is None


def test_tools_list(relay):
    _, resp = rpc(relay["port"], {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    result = resp["result"]
    names = [t["name"] for t in result["tools"]]
    assert names == ["hello", "search", "read", "tail", "sessions",
                     "crosstalk_log", "note", "note_update", "crosstalk_send"]
    assert result["ttlMs"] > 0
    assert result["cacheScope"] == "private"
    for tool in result["tools"]:
        assert tool["inputSchema"]["type"] == "object"


def test_header_mismatch_rejected(relay):
    _, resp = rpc(relay["port"],
                  {"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
                  headers={"Mcp-Method": "tools/call"})
    assert resp["error"]["code"] == -32020


def test_unauthed_call_is_tool_error(relay):
    resp = call_tool(relay["port"], "search", {"query": "anything"})
    assert resp["result"]["isError"] is True
    assert resp["result"]["structuredContent"]["error"] == "not_authorized"


def test_peer_lifecycle_and_scopes(relay):
    port, data_dir = relay["port"], relay["data_dir"]

    # 1. hello -> pending
    resp = call_tool(port, "hello", {"peer_name": "test-peer"})
    assert resp["result"]["structuredContent"]["status"] == "pending"

    # 2. operator approves read+send only
    out = gateway_cli(data_dir, "approve", "test-peer", "--scopes", "read,send")
    assert "Approved 'test-peer'" in out

    # 3. hello again -> token
    resp = call_tool(port, "hello", {"peer_name": "test-peer"})
    sc = resp["result"]["structuredContent"]
    assert sc["status"] == "approved"
    token = sc["peer_token"]
    assert len(token) == 48

    # 4. read-scope tool works
    resp = call_tool(port, "search", {"peer_token": token, "query": "tunnel"})
    assert resp["result"]["isError"] is False
    assert resp["result"]["structuredContent"]["results"][0]["source_id"] == "abc-123"

    # 5. send-scope tool works, message is attributed
    resp = call_tool(port, "crosstalk_send",
                     {"peer_token": token, "session": "auto-0808-230541", "message": "hi"})
    assert resp["result"]["isError"] is False

    # 6. write-scope tool denied
    resp = call_tool(port, "note", {"peer_token": token, "text": "should fail"})
    assert resp["result"]["isError"] is True
    assert resp["result"]["structuredContent"]["error"] == "scope_denied"

    # 7. extend scopes -> note now works
    gateway_cli(data_dir, "approve", "test-peer", "--scopes", "read,send,write")
    resp = call_tool(port, "note", {"peer_token": token, "text": "kept insight"})
    assert resp["result"]["isError"] is False

    # 8. revoke -> token dead
    gateway_cli(data_dir, "revoke", "test-peer")
    resp = call_tool(port, "search", {"peer_token": token, "query": "tunnel"})
    assert resp["result"]["isError"] is True


def test_bad_session_ident_rejected(relay):
    gateway_cli(relay["data_dir"], "approve", "ident-peer", "--scopes", "read,send")
    resp = call_tool(relay["port"], "hello", {"peer_name": "ident-peer"})
    token = resp["result"]["structuredContent"]["peer_token"]
    resp = call_tool(relay["port"], "crosstalk_send",
                     {"peer_token": token, "session": "--evil-flag", "message": "x"})
    assert resp["result"]["isError"] is True


def test_unknown_tool(relay):
    resp = call_tool(relay["port"], "does_not_exist", {})
    assert resp["error"]["code"] == -32602


def test_note_update_revises_through_the_real_call_path(relay):
    """ChatGPT could create notes but not revise one. note_update sends the
    complete revised body on stdin to `graph note update <id> -c -` (a new
    version; earlier ones stay readable), needs write scope, and refuses an id
    that is not a note id (no argv flag injection)."""
    port, data_dir = relay["port"], relay["data_dir"]
    call_tool(port, "hello", {"peer_name": "reviser"})
    gateway_cli(data_dir, "approve", "reviser", "--scopes", "read")
    token = call_tool(port, "hello", {"peer_name": "reviser"})["result"]["structuredContent"]["peer_token"]

    denied = call_tool(port, "note_update",
                       {"peer_token": token, "source_id": "8811f592-84b", "text": "v2"})
    assert denied["result"]["structuredContent"]["error"] == "scope_denied"

    gateway_cli(data_dir, "approve", "reviser", "--scopes", "read,write")
    ok = call_tool(port, "note_update", {
        "peer_token": token, "source_id": "8811f592-84b",
        "text": "Revised body\nwith a second line",
    })
    assert ok["result"]["isError"] is False, ok
    out = ok["result"]["structuredContent"]["result"]
    assert out.startswith("note updated: 8811f592-84b author=chatgpt:reviser")
    assert "body=Revised body\nwith a second line" in out

    for bad in ("--force", "../etc", "8811f592 --tags x", ""):
        refused = call_tool(port, "note_update",
                            {"peer_token": token, "source_id": bad, "text": "x"})
        assert refused["result"]["isError"] is True, bad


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
            text=True, env={"PATH": "/usr/bin:/bin", "MCP_RELAY_REQUIRE_TUNNEL_CERT": "0"})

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
