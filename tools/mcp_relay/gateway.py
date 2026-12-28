#!/usr/bin/env python3
"""MCP relay — exposes the Autonomy graph to ChatGPT via OpenAI Secure MCP Tunnel.

A stdlib-only, stateless MCP server (spec 2026-07-28, with legacy 2025-xx
handshake compatibility) that translates tool calls into `graph` CLI
invocations. ChatGPT reaches it solely through an `openai/tunnel-client` daemon.

It runs as that daemon's own child and speaks over stdin and stdout; it listens
nowhere. The dashboard decides every call: a chat is known by the
``openai/session`` the tunnel stamps, asks for access with the ``hello`` tool,
and the operator approves it with an organization, a level and an end.

Usage:
  gateway.py [--data-dir DIR] stdio
"""

import argparse
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PROTOCOL_VERSIONS = ["2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26"]
SERVER_INFO = {"name": "autonomy-mcp-relay", "version": "0.1.0"}
META_KEY = "io.modelcontextprotocol/serverInfo"
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "mcp_relay"
GRAPH_BIN = os.environ.get("GRAPH_BIN", "graph")
GRAPH_TIMEOUT = int(os.environ.get("GRAPH_TIMEOUT", "45"))

# session names / source ids: no leading dash (argv flag injection), sane charset
IDENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]*$")
MAX_MESSAGE_CHARS = 8000
MAX_NOTE_CHARS = 20000

TOOL_SCOPES = {
    "hello": None,
    "search": "read",
    "read": "read",
    "tail": "read",
    "sessions": "read",
    "crosstalk_log": "read",
    "note": "write",
    "note_update": "write",
    "crosstalk_send": "send",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- caller identity
# Auth binds to identifiers OpenAI's tunnel stamps on every request — NOT to
# anything the model types. Verified on the wire 2026-08-09 (design eeb23208-257):
# openai/session is per-chat and turn-stable; openai/subject is the user. They
# can be trusted because only the parent tunnel-client can write to our stdin:
# the process boundary is the trust boundary, and there is no port to reach.


def extract_identity(params) -> dict:
    """OpenAI's tunnel-stamped identity of a request:
    {openai_session, openai_subject, openai_org}."""
    meta = (params or {}).get("_meta") or {}
    return {
        "openai_session": meta.get("openai/session"),
        "openai_subject": meta.get("openai/subject"),
        "openai_org": meta.get("openai/organization"),
    }


def identity_trusted(identity: dict) -> bool:
    """Whether auth can bind to this identity: it names a session."""
    return bool(identity.get("openai_session"))


# ---------------------------------------------------------------- authorization
# The dashboard owns approval, organization and audit; the relay authorizes
# every call over an internal service token and doesn't start without both.
DASHBOARD_URL = os.environ.get("MCP_RELAY_DASHBOARD_URL", "").rstrip("/")
SERVICE_TOKEN = os.environ.get("MCP_RELAY_SERVICE_TOKEN", "")

_TLS_UNVERIFIED = ssl.create_default_context()
_TLS_UNVERIFIED.check_hostname = False
_TLS_UNVERIFIED.verify_mode = ssl.CERT_NONE

# per-request Autonomy org for run_graph scoping (ThreadingHTTPServer → one
# request per thread, so a threadlocal is safe).
_req_ctx = threading.local()


def dashboard_post(path: str, body: dict, timeout: int = 15):
    """POST to the dashboard's internal API with the service token. Returns the
    decoded JSON dict, or None on any transport/HTTP error (fail-closed at the
    call site)."""
    url = DASHBOARD_URL + path
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {SERVICE_TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_UNVERIFIED) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except Exception:
        return None


def authorize(identity: dict, tool: str, args: dict, *, poster=dashboard_post) -> dict:
    """Per-request authorization. Resolves the session binding and
    enforces level + per-target crosstalk grants. `poster` is injectable for
    tests. Returns {allowed, org?, level?, status?, reason?}."""
    if not identity_trusted(identity):
        return {"allowed": False, "reason": "no trusted OpenAI session identity"}
    osession = identity["openai_session"]
    # Per-request check uses the NON-popping status endpoint — authorizing a tool
    # call must never open an approval popup (only hello does that).
    resolved = poster("/api/mcp/session/status", {"openai_session": osession})
    if resolved is None:
        return {"allowed": False, "reason": "dashboard unreachable"}
    if resolved.get("status") != "approved":
        return {"allowed": False, "status": resolved.get("status"),
                "reason": f"session {resolved.get('status')}"}
    org, level = resolved.get("autonomy_org"), resolved.get("level")
    bearer = resolved.get("bearer")
    if not bearer:
        # The dashboard mints/attaches this per-peer org-scoped token exactly
        # while the grant is live and drops it the moment the grant lapses
        # (deny/revoke/expire/re-link) — its absence on an "approved" status
        # means the grant just lapsed between polls. Treat as unlinked rather
        # than calling the graph CLI with no credential at all.
        return {"allowed": False, "status": "peer_not_linked",
                "reason": "session approved but no credential minted yet"}
    scope = TOOL_SCOPES.get(tool)
    if scope == "write" and level != "readwrite":
        return {"allowed": False, "reason": "peer is read-only in this org"}
    # crosstalk_send does NOT pass through here — it is dispatched to the
    # dashboard's /api/mcp/crosstalk/relay endpoint, which enforces the per-target
    # grant itself. authorize() gates only the read/write graph tools.
    return {"allowed": True, "org": org, "level": level, "bearer": bearer}


def peer_label(identity: dict) -> str:
    """Display/attribution id for a dashboard-mode caller (not an auth input)."""
    return "chatgpt:" + sess_tag(identity)


def sess_tag(identity: dict) -> str:
    """A non-reversible correlation tag for logs/attribution — NEVER the raw
    openai/session, which is bearer-equivalent."""
    sess = identity.get("openai_session") or ""
    return hashlib.sha256(sess.encode()).hexdigest()[:12] if sess else "none"


def hello_dashboard(identity: dict, args: dict, *, poster=dashboard_post) -> dict:
    """hello: resolve/create the session binding (opening the
    operator popup when needed) and report status to ChatGPT."""
    if not identity_trusted(identity):
        return {"structured": {"status": "untrusted"}, "is_error": True,
                "text": "Could not establish a trusted OpenAI session identity — "
                        "this connector must be reached through OpenAI's tunnel."}
    if not str(args.get("intent") or "").strip():
        return {"structured": {"status": "needs_intent"}, "is_error": True,
                "text": "Call hello again WITH an 'intent' — one specific sentence on what you "
                        "want to do and why. The operator can't approve access without a reason."}
    requested_level = str(args.get("access") or "").strip()
    if requested_level and requested_level not in ("read", "readwrite"):
        return {"structured": {"status": "invalid_access"}, "is_error": True,
                "text": "Access must be either 'read' or 'readwrite'."}
    resolved = poster("/api/mcp/session/resolve", {
        "openai_session": identity["openai_session"],
        "openai_subject": identity.get("openai_subject") or "",
        "openai_org": identity.get("openai_org") or "",
        "intent": str(args.get("intent") or ""),
        "requested_org": str(args.get("org") or "").strip(),
        "requested_level": requested_level,
    })
    if resolved is None:
        return {"structured": {"status": "error"}, "is_error": True,
                "text": "The Autonomy dashboard is unreachable; try again shortly."}
    status = resolved.get("status")
    if status == "approved" and resolved.get("request_status") == "pending":
        text = (f"The current grant for org '{resolved.get('autonomy_org')}' "
                f"({resolved.get('level')}) remains usable, but the requested "
                "scope change is pending operator approval. Do not call hello "
                "again; retry the newly requested capability after approval.")
    elif status == "approved":
        text = (f"Approved for org '{resolved.get('autonomy_org')}' "
                f"({resolved.get('level')}). The tools are usable now.")
    elif status == "pending":
        text = ("Access requested. Approve this chat in the Autonomy dashboard "
                "(an approval popup is waiting), then call hello again.")
    elif status == "denied":
        text = "This chat's access request was declined by the operator."
    else:
        text = f"Session status: {status}."
    # The dashboard's resolve answer is addressed to the RELAY: while approved it
    # carries `bearer`, the chat's org-scoped dashboard API token, which the relay
    # keeps for its own graph calls. Returning the answer whole handed that token
    # to the MCP client. Only these fields are the chat's to see.
    shown = {k: resolved[k] for k in _HELLO_CLIENT_FIELDS if k in resolved}
    return {"structured": shown, "text": text,
            "is_error": status not in ("approved", "pending")}


#: The parts of the dashboard's resolve answer an MCP client may see. An
#: allowlist, so a field the dashboard adds later stays relay-side by default.
_HELLO_CLIENT_FIELDS = ("status", "request_status", "autonomy_org", "level", "expires_at")


def authz_denial_text(tool: str, authz: dict) -> str:
    status = authz.get("status")
    if status == "pending":
        return ("Access is pending operator approval in the Autonomy dashboard. "
                "Retry after it's approved.")
    if status == "peer_not_linked":
        return "This chat isn't linked yet — call hello and get approved first."
    return f"Not authorized: {authz.get('reason', 'denied')}. Call hello to (re)request access."


def crosstalk_send_dashboard(identity: dict, args: dict, state, *, poster=dashboard_post) -> dict:
    """Forward a crosstalk_send to the dashboard's single enforce-and-deliver
    endpoint. The dashboard authorizes (link + per-target grant) and delivers,
    stamping the source from this chat's minted handle — the relay never delivers
    and never sets the source. The relay does not hold: a message that needs
    approval is stored on the approval and delivered when the operator approves,
    so the model does NOT resend."""
    if not identity_trusted(identity):
        return {"structured": {"status": "untrusted"}, "is_error": True,
                "text": "No trusted OpenAI session identity."}
    target = str(args.get("session") or "").strip()
    message = str(args.get("message") or "").strip()
    if not valid_ident(target):
        return {"structured": {"error": "bad_target"}, "is_error": True,
                "text": "A valid target 'session' is required."}
    if not message:
        return {"structured": {"error": "empty_message"}, "is_error": True,
                "text": "A non-empty 'message' is required."}
    if not str(args.get("intent") or "").strip():
        return {"structured": {"error": "empty_intent"}, "is_error": True,
                "text": "Call crosstalk_send again WITH an 'intent' — one specific "
                        "sentence stating why you are messaging this session. The "
                        "operator sees it on the approval prompt and cannot answer "
                        "'should this chat message my agent?' without it."}
    res = poster("/api/mcp/crosstalk/relay", {
        "openai_session": identity["openai_session"], "target_session": target,
        "message": message, "intent": str(args.get("intent") or "")})
    if res is None:
        return {"structured": {"status": "error"}, "is_error": True,
                "text": "The Autonomy dashboard is unreachable; try again shortly."}
    status = res.get("status")
    if status == "delivered":
        state.log({"tool": "crosstalk_send", "sess": sess_tag(identity), "ok": True})
        return {"structured": {"status": "delivered", "from": res.get("from")},
                "text": f"Delivered to {target}.", "is_error": False}
    if status == "peer_not_linked":
        return {"structured": {"status": "peer_not_linked"}, "is_error": True,
                "text": "This chat isn't linked to an org yet. Call hello to request "
                        "access first; that's a separate approval from sending a message."}
    if status == "denied":
        return {"structured": {"status": "denied"}, "is_error": True,
                "text": "The operator declined to allow this message. It was not sent."}
    # pending: queued on the approval, delivered when the operator approves.
    state.log({"tool": "crosstalk_send", "sess": sess_tag(identity), "status": "pending"})
    return {"structured": {"status": "pending", "from": res.get("from")}, "is_error": False,
            "text": "Held for the operator's approval. A prompt is open on their "
                    "dashboard showing this exact message; it will be delivered as soon "
                    "as they approve. Do NOT resend — it is already queued."}


def crosstalk_inbox_dashboard(identity: dict, args: dict, state, *, poster=dashboard_post) -> dict:
    """Drain this chat's own inbox — the replies queued for its handle. The
    dashboard maps the chat's session to its handle and returns only that handle's
    messages, marking them collected (a repeat call returns nothing new)."""
    if not identity_trusted(identity):
        return {"structured": {"status": "untrusted"}, "is_error": True,
                "text": "No trusted OpenAI session identity."}
    res = poster("/api/mcp/crosstalk/collect",
                 {"openai_session": identity["openai_session"]})
    if res is None:
        return {"structured": {"status": "error"}, "is_error": True,
                "text": "The Autonomy dashboard is unreachable; try again shortly."}
    msgs = res.get("messages") or []
    state.log({"tool": "crosstalk_log", "sess": sess_tag(identity), "n": len(msgs)})
    if not msgs:
        return {"structured": {"messages": []}, "is_error": False,
                "text": "No new messages in your inbox."}
    lines = [f'{m.get("label") or m.get("from")}: {m.get("message")}' for m in msgs]
    return {"structured": {"messages": msgs}, "is_error": False, "text": "\n".join(lines)}


# ---------------------------------------------------------------- graph calls

def run_graph(argv: list, stdin: str | None = None) -> tuple:
    """Run a graph CLI command. Returns (ok, output). The
    request's bound org and per-peer bearer (both threadlocal) are applied via
    GRAPH_ORG/CROSSTALK_TOKEN so every call is scoped to, and authenticated as,
    exactly the peer that was approved — the CLI's general-API calls need this
    the same way an agent container's CROSSTALK_TOKEN authenticates it."""
    org = getattr(_req_ctx, "org", None)
    token = getattr(_req_ctx, "token", None)
    env = dict(os.environ)
    # The CLI defaults to https://localhost:8080, which inside the relay's own
    # container is nothing (connection refused) — every ChatGPT graph call failed
    # before reaching auth. The dashboard this relay already talks to is the one.
    if DASHBOARD_URL and not env.get("GRAPH_API"):
        env["GRAPH_API"] = DASHBOARD_URL
    if org:
        env["GRAPH_ORG"] = org
    if token:
        env["CROSSTALK_TOKEN"] = token
    else:
        env.pop("CROSSTALK_TOKEN", None)  # never run as an inherited identity
    try:
        extra = {"input": stdin} if stdin is not None else {}
        proc = subprocess.run(
            [GRAPH_BIN] + argv,
            capture_output=True, text=True, timeout=GRAPH_TIMEOUT, env=env,
            **extra,
        )
    except FileNotFoundError:
        print(f"graph CLI not found ({GRAPH_BIN}) argv={argv} PATH={os.environ.get('PATH','')}", file=sys.stderr, flush=True)
        return False, f"graph CLI not found ({GRAPH_BIN})"
    except subprocess.TimeoutExpired:
        return False, f"graph command timed out after {GRAPH_TIMEOUT}s"
    if proc.returncode != 0:
        return False, (proc.stderr.strip() or proc.stdout.strip() or "graph command failed")[:2000]
    return True, proc.stdout


def valid_ident(value: str) -> bool:
    return bool(value) and len(value) <= 128 and bool(IDENT_RE.match(value))


# ---------------------------------------------------------------- tool handlers
# Each returns (structured: dict, text: str) or raises ToolError.

class ToolError(Exception):
    pass


def tool_search(args, peer):
    query = str(args.get("query", "")).strip()
    if not query:
        raise ToolError("query is required")
    limit = min(int(args.get("limit", 8) or 8), 25)
    # --json emits one row per matching excerpt; fetch extra rows and keep the
    # first excerpt per source so `limit` means distinct sources.
    ok, out = run_graph(["search", query, "--json", "--limit", str(limit * 4)])
    if not ok:
        raise ToolError(out)
    rows = json.loads(out or "[]")
    results, seen = [], set()
    for r in rows:
        sid = r.get("source_id")
        if sid in seen:
            continue
        seen.add(sid)
        results.append({
            "source_id": sid,
            "title": r.get("source_title"),
            "type": r.get("source_type"),
            "excerpt": (r.get("content") or "")[:400],
            "created_at": r.get("source_created_at"),
        })
        if len(results) >= limit:
            break
    text = "\n".join(
        f"[{r['source_id']}] {r['title']} — {r['excerpt'][:120]}" for r in results
    ) or "No results."
    return {"results": results}, text


def tool_read(args, peer):
    source_id = str(args.get("source_id", "")).strip()
    if not valid_ident(source_id):
        raise ToolError("source_id is required (id prefix or tmux session name)")
    max_chars = min(int(args.get("max_chars", 6000) or 6000), 30000)
    ok, out = run_graph(["read", source_id, "--max-chars", str(max_chars)])
    if not ok:
        raise ToolError(out)
    return {"source_id": source_id, "content": out}, out


def tool_tail(args, peer):
    session = str(args.get("session", "")).strip()
    if not valid_ident(session):
        raise ToolError("session is required (tmux name like auto-0808-230541, or source id)")
    turns = min(int(args.get("turns", 10) or 10), 50)
    max_chars = min(int(args.get("max_chars", 1500) or 1500), 10000)
    ok, out = run_graph(["tail", session, str(turns), "--max-chars", str(max_chars)])
    if not ok:
        raise ToolError(out)
    return {"session": session, "content": out}, out


def tool_sessions(args, peer):
    ok, out = run_graph(["sessions", "--status", "--topics"])
    if not ok:
        raise ToolError(out)
    return {"table": out}, out


def tool_note(args, peer):
    text = str(args.get("text", "")).strip()
    if not text:
        raise ToolError("text is required")
    if len(text) > MAX_NOTE_CHARS:
        raise ToolError(f"note too long (max {MAX_NOTE_CHARS} chars)")
    argv = ["note", text, "--author", f"chatgpt:{peer['name']}"]
    tags = str(args.get("tags", "")).strip()
    if tags:
        if not re.match(r"^[A-Za-z0-9_,-]+$", tags):
            raise ToolError("tags must be comma-separated slugs")
        argv += ["--tags", f"chatgpt,{tags}"]
    else:
        argv += ["--tags", "chatgpt"]
    ok, out = run_graph(argv)
    if not ok:
        raise ToolError(out)
    return {"result": out.strip()}, out.strip() or "Note created."


_NOTE_ID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{1,12}){0,4}$")


def tool_note_update(args, peer):
    """Revise an existing note: the text REPLACES its body as a new version.
    Earlier versions stay readable (read <id>@N), so a revision never loses
    what it replaced. The body travels on stdin, never argv."""
    source_id = str(args.get("source_id", "")).strip().lower()
    if not _NOTE_ID_RE.match(source_id):
        raise ToolError("source_id must be a note id as returned by note, search or read")
    text = str(args.get("text", "")).strip()
    if not text:
        raise ToolError("text is required: the complete revised body")
    if len(text) > MAX_NOTE_CHARS:
        raise ToolError(f"note too long (max {MAX_NOTE_CHARS} chars)")
    ok, out = run_graph(
        ["note", "update", source_id, "-c", "-", "--author", f"chatgpt:{peer['name']}"],
        stdin=text,
    )
    if not ok:
        raise ToolError(out)
    return {"source_id": source_id, "result": out.strip()}, (
        out.strip() or f"Note {source_id} revised."
    )


#: The tools that run through the graph CLI. hello, crosstalk_send and
#: crosstalk_log are the dashboard's own (handle_message).
TOOL_HANDLERS = {
    "search": tool_search,
    "read": tool_read,
    "tail": tool_tail,
    "sessions": tool_sessions,
    "note": tool_note,
    "note_update": tool_note_update,
}

TOOL_DEFS = [
    {
        "name": "hello",
        "description": (
            "Request access to Autonomy for this chat. State your intent in plain "
            "language and request the least access that supports it: 'read' for "
            "search/read/tail/sessions/crosstalk_log, or 'readwrite' when you will "
            "write a note. You may suggest an org; the human operator sees and may "
            "change both suggestions before approving this specific chat. After "
            "calling hello, just try the tools: "
            "they work once approved (and return a clear 'pending approval' "
            "message before that). Repeating the same request reuses a live grant; "
            "a new approval is requested only for a different org or broader access. "
            "Your identity is established automatically; no name or token is needed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "intent": {
                    "type": "string",
                    "description": "REQUIRED. What you want to do and why, in plain language — this "
                                   "is the ONLY thing that tells the operator why they're being asked "
                                   "to approve, so it must be specific and non-empty.",
                },
                "access": {
                    "type": "string",
                    "enum": ["read", "readwrite"],
                    "description": (
                        "REQUIRED. Least access needed: 'read' for read-only graph "
                        "tools, or 'readwrite' when the task will create graph notes."
                    ),
                },
                "org": {
                    "type": "string",
                    "description": (
                        "Optional preferred Autonomy organization slug. The operator "
                        "may change it before approving; their configured dashboard "
                        "default is used when omitted."
                    ),
                },
            },
            "required": ["intent", "access"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "search",
        "description": (
            "Full-text search over the operator's Autonomy knowledge graph (100K+ thoughts: "
            "sessions, notes, beads, documents). Use when prior research, conversations "
            "or decisions may be relevant. Single high-signal terms work best."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 8},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "read",
        "description": "Read the full content of a graph source found via search (by source_id).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "max_chars": {"type": "integer", "default": 6000, "maximum": 30000},
            },
            "required": ["source_id"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "tail",
        "description": (
            "Read the latest turns of a live Autonomy agent session. Use after "
            "crosstalk_send to read the session's reply."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": "tmux name, e.g. auto-0808-230541"},
                "turns": {"type": "integer", "default": 10, "maximum": 50},
                "max_chars": {"type": "integer", "default": 1500, "maximum": 10000},
            },
            "required": ["session"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "sessions",
        "description": "List live Autonomy agent sessions (name, state, working label, topics).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "crosstalk_log",
        "description": (
            "Read recent CrossTalk messages between Autonomy sessions — your mailbox. "
            "Check this at the start of a turn to pick up messages sent to you since "
            "the user last spoke."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "since": {"type": "string", "default": "1h", "description": "e.g. 30m, 2h, 1d"},
                "limit": {"type": "integer", "default": 30, "maximum": 100},
            },
            "required": [],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "note",
        "description": (
            "Write a permanent note into the Autonomy knowledge graph (tagged as "
            "coming from ChatGPT). Use for conclusions, decisions or insights worth "
            "keeping across sessions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "tags": {"type": "string", "description": "optional comma-separated slugs"},
            },
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "note_update",
        "description": (
            "Revise an existing note in the Autonomy knowledge graph. 'text' is the "
            "COMPLETE revised body and replaces the current one as a new version; "
            "earlier versions stay readable with read '<source_id>@N'. Read the note "
            "first, then send the whole revised text, not a diff."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string",
                              "description": "the note id, e.g. from note, search or read"},
                "text": {"type": "string", "description": "the complete revised body"},
            },
            "required": ["source_id", "text"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True},
    },
    {
        "name": "crosstalk_send",
        "description": (
            "Send a message to a live Autonomy agent session (peer-to-peer agent "
            "communication). The session sees it as a CrossTalk message on its next "
            "turn. Combine with tail to converse: send, wait, tail."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": {"type": "string", "description": "tmux name from the sessions tool"},
                "message": {"type": "string"},
                "intent": {
                    "type": "string",
                    "description": (
                        "One specific sentence stating why you are messaging this "
                        "session. Shown to the operator on the approval prompt; the "
                        "message is not delivered until they approve it."
                    ),
                },
            },
            "required": ["session", "message", "intent"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
]


# ---------------------------------------------------------------- MCP plumbing

def jsonrpc_error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def jsonrpc_result(msg_id, result):
    result.setdefault("resultType", "complete")
    result.setdefault("_meta", {})[META_KEY] = SERVER_INFO
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def tool_call_result(msg_id, structured, text, is_error=False):
    return jsonrpc_result(msg_id, {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": is_error,
    })


class RelayState:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = data_dir / "relay.jsonl"
        self.log_lock = threading.Lock()

    def log(self, record: dict):
        record["ts"] = now_iso()
        with self.log_lock:
            with open(self.log_path, "a") as f:
                f.write(json.dumps(record) + "\n")


def handle_message(state: RelayState, msg: dict) -> dict | None:
    """Handle one JSON-RPC message. Returns response dict, or None for
    notifications (no id)."""
    method = msg.get("method")
    msg_id = msg.get("id")
    is_notification = "id" not in msg

    if is_notification:
        return None

    if method == "server/discover":
        # DiscoverResult (2026-07-28) requires: supportedVersions, capabilities,
        # cacheScope, resultType, ttlMs. Field is supportedVersions (NOT
        # protocolVersions); missing cacheScope/ttlMs makes strict clients
        # (e.g. ChatGPT connector create) reject the whole server.
        return jsonrpc_result(msg_id, {
            "supportedVersions": PROTOCOL_VERSIONS,
            "capabilities": {"tools": {"listChanged": True}},
            "cacheScope": "private",
            "ttlMs": 300000,
            "instructions": (
                "Autonomy knowledge-graph relay. Use it to search and read "
                "the operator's Autonomy graph, tail live agent sessions, send "
                "CrossTalk messages to sessions, and write notes."
            ),
        })

    if method == "initialize":  # legacy pre-2026 handshake
        client_version = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
        version = client_version if client_version in PROTOCOL_VERSIONS else "2025-06-18"
        return jsonrpc_result(msg_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": True}},
            "serverInfo": SERVER_INFO,
        })

    if method == "ping":  # legacy
        return jsonrpc_result(msg_id, {})

    if method == "tools/list":
        return jsonrpc_result(msg_id, {
            "tools": TOOL_DEFS,
            "ttlMs": 300000,
            "cacheScope": "private",
        })

    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in TOOL_SCOPES:
            return jsonrpc_error(msg_id, -32602, f"Unknown tool: {name}")

        identity = extract_identity(params)
        if name == "hello":
            res = hello_dashboard(identity, args)
            state.log({"tool": "hello", "sess": sess_tag(identity),
                       "status": (res.get("structured") or {}).get("status")})
            return tool_call_result(msg_id, res["structured"], res["text"],
                                    is_error=res.get("is_error", False))
        if name == "crosstalk_send":
            # Forward to the dashboard's enforce-and-deliver endpoint; the
            # dashboard authorizes, delivers, and stamps the source. Not the
            # generic authorize() path.
            res = crosstalk_send_dashboard(identity, args, state)
            return tool_call_result(msg_id, res["structured"], res["text"],
                                    is_error=res.get("is_error", False))
        if name == "crosstalk_log":
            # A chat's mailbox is its OWN queued replies (drain + mark), not a
            # broad read of the org's crosstalk. Own-inbox only.
            res = crosstalk_inbox_dashboard(identity, args, state)
            return tool_call_result(msg_id, res["structured"], res["text"],
                                    is_error=res.get("is_error", False))
        authz = authorize(identity, name, args)
        if not authz["allowed"]:
            state.log({"tool": name, "sess": sess_tag(identity),
                       "ok": False, "err": authz.get("reason")})
            return tool_call_result(
                msg_id, {"error": "not_authorized", "status": authz.get("status")},
                authz_denial_text(name, authz), is_error=True)
        _req_ctx.org = authz.get("org")
        _req_ctx.token = authz.get("bearer")
        dpeer = {"name": peer_label(identity), "scopes": []}
        try:
            structured, text = TOOL_HANDLERS[name](args, dpeer)
            state.log({"tool": name, "sess": sess_tag(identity),
                       "org": authz.get("org"), "ok": True})
            return tool_call_result(msg_id, structured, text)
        except ToolError as e:
            state.log({"tool": name, "ok": False, "err": str(e)[:200]})
            return tool_call_result(msg_id, {"error": str(e)}, str(e), is_error=True)
        except Exception as e:
            state.log({"tool": name, "ok": False, "err": f"internal: {e}"})
            return tool_call_result(msg_id, {"error": "internal"},
                                    f"Internal relay error: {e}", is_error=True)
        finally:
            _req_ctx.org = None
            _req_ctx.token = None

    return jsonrpc_error(msg_id, -32601, f"Method not found: {method}")


# ---------------------------------------------------------------- CLI

def cmd_stdio(args):
    """Run over stdin/stdout as the tunnel-client's child (no TCP surface). MCP
    stdio framing: one JSON-RPC message per line, no embedded newlines."""
    if not (DASHBOARD_URL and SERVICE_TOKEN):
        print("refusing to run: MCP_RELAY_DASHBOARD_URL and MCP_RELAY_SERVICE_TOKEN "
              "name the dashboard that decides every call", file=sys.stderr)
        sys.exit(2)
    state = RelayState(Path(args.data_dir))
    served_path = Path(args.data_dir) / "tools_served.sha256"

    def emit(obj):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

    def tools_digest() -> str:
        return hashlib.sha256(
            json.dumps(TOOL_DEFS, sort_keys=True).encode()).hexdigest()

    def client_list_is_stale() -> bool:
        try:
            return served_path.read_text().strip() != tools_digest()
        except OSError:
            return True  # never recorded: the client may hold any older list

    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except (ValueError, json.JSONDecodeError):
            emit(jsonrpc_error(None, -32700, "Parse error"))
            continue
        if not isinstance(msg, dict):
            emit(jsonrpc_error(None, -32600, "Batch requests not supported"))
            continue
        response = handle_message(state, msg)
        if response is None:  # notifications (no id) get no reply
            continue
        method = msg.get("method")
        if method == "tools/list":
            served_path.write_text(tools_digest())
        elif method != "initialize" and client_list_is_stale():
            # ChatGPT fetches tools/list only on a connector connect or refresh
            # (relay logs, 2026-09-23: 75 of 76 requests in a day were tool
            # calls), so a new tool stayed invisible. The tunnel relays a
            # command's notifications ahead of its terminal response, so tell
            # the client its list is stale until it re-fetches.
            emit({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        emit(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR),
                        help=f"where the call log lies (default {DEFAULT_DATA_DIR})")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_stdio = sub.add_parser(
        "stdio", help="run over stdin/stdout as the tunnel-client child (no TCP; "
                      "the secure deployment)")
    p_stdio.set_defaults(func=cmd_stdio)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
