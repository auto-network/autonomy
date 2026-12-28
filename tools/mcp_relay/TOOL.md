# MCP Relay — ChatGPT ↔ Autonomy bridge

## Purpose

Expose a scoped slice of the Autonomy graph to ChatGPT as native MCP tools,
reached through OpenAI's Secure MCP Tunnel so nothing inbound is ever exposed.
ChatGPT gets: graph search/read, session tail/list, CrossTalk send + log
(agent-to-agent messaging), and note writing — each gated by a per-peer,
operator-approved scope grant.

Origin: ChatGPT design conversation imported 2026-08-09
(`/workspace/output/chatgpt-share-autonomy-openai-connector.txt` /
`https://chatgpt.com/share/6a77ee68-a0a4-83ea-b4da-0bd4b8ea3dcd`).

## Architecture

```
ChatGPT (Developer Mode connector, Tunnel mode)
   │  MCP JSON-RPC
   ▼
OpenAI control plane  ←──outbound long-poll──  tunnel-client daemon
                                                   │ stdin / stdout
                                                   ▼
                                        gateway.py stdio  ── /api/mcp/* ──> dashboard
                                                   │ subprocess
                                                   ▼
                                               graph CLI ──────────────> dashboard
```

- `gateway.py` — stdlib-only stateless MCP server (spec 2026-07-28, plus the
  legacy `initialize` handshake for older clients). It is the tunnel-client's
  child and listens nowhere.
- `tunnel-client` — OpenAI's open-source daemon (github.com/openai/tunnel-client);
  authenticates outbound to the control plane with a runtime API key. The MCP
  server is reachable **only** while this daemon runs.

## Who may do what: the dashboard decides

1. A chat calls `hello` with its intent and the access it needs. The operator
   approves it once, with an organization, `read` or `readwrite`, and an end.
2. Every later call asks the dashboard about the chat, known by the
   `openai/session` that the tunnel stamps. Nothing the model types counts.
3. The first message to each session waits for the operator, who sees its words.

Without a dashboard to decide, the relay doesn't start. The call log lies in
`--data-dir` (default `data/mcp_relay/`, gitignored) and never holds the
session identity.

## Tools exposed

| Tool | Scope | Backing command |
|------|-------|-----------------|
| `hello` | — | asks the operator for access |
| `search` | read | `graph search <q> --json` (deduped per source) |
| `read` | read | `graph read <id> --max-chars N` |
| `tail` | read | `graph tail <session> N` |
| `sessions` | read | `graph sessions --status --topics` |
| `crosstalk_log` | read | the chat's own waiting messages, from the dashboard |
| `note` | write | `graph note ... --author chatgpt:<peer> --tags chatgpt,...` |
| `note_update` | write | `graph note update <id> -c -` |
| `crosstalk_send` | send | the dashboard delivers it, from the chat's own name |

Notes written by ChatGPT are always tagged `chatgpt` and authored `chatgpt:<chat>`.

## Running

The compose service `mcp-relay` runs it (`deploy/relay.sh`): the tunnel-client
starts `gateway.py stdio` as its child, with `MCP_RELAY_DASHBOARD_URL` and
`MCP_RELAY_SERVICE_TOKEN`.

Env: `GRAPH_BIN` (default `graph`), `GRAPH_TIMEOUT` (default 45s).

Tunnel side (binary + profile prepared under `/workspace/output/`, see the
runbook there): create a tunnel at platform.openai.com → Tunnels, mint a
runtime API key, then

```bash
export CONTROL_PLANE_API_KEY=sk-...
tunnel-client run --profile autonomy-relay --profile-dir <profiles-dir>
```

and register the connector at chatgpt.com → Settings → Connectors (Tunnel
mode) **while the daemon is running**.

## Spec notes (2026-07-28)

- Stateless: no sessions, no handshake; `server/discover` implemented;
  `resultType`/`_meta.serverInfo` stamped on every result; `tools/list`
  carries `ttlMs`/`cacheScope`.

## Tests

```bash
python3 -m pytest tools/mcp_relay/test_gateway.py -q
```

L1, hermetic: runs the real server subprocess against a stubbed `graph`
binary and dashboard; covers spec plumbing, authorization, scope gating, and argv
injection guards.
