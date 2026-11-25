# relaykit — auto.network relay tunnel + E2E channel crypto

The transport layer of auto.network share links (spec `graph://a17c8657-939`
§5.1–§5.2, invariant I5). Bead `auto-xbt33` (B2). Builds on idkit (A1) and
the registry service (B1); the registry-side relay endpoints live in
`tools/network/registry/relay.py` and are served by the same
`python -m tools.network.registry` process.

G1 (`auto-57hav`, spec `graph://eb245082-b76` §10) adds the network-fabric
rungs above that floor: the peer relay, the direct path, and the fallback
chain that walks them — see "G1: the connectivity fallback chain" below.

## The common network stack — binding contract

Every node-to-node feature rides one network stack. This is the operator's
standing direction ("I do not want 17 different ways for these nodes to
connect to each other … all of it should be a common network stack that is
resilient and smart enough to make direct connections when available or
relay connections when needed", 2026-11-25) and the plan of record
`graph://9642ab99-bae` ("RelayKit is the one primitive. It finds the best
path (direct, else relay), authenticates by scope, and returns a
connection. Everything above it is agnostic").

**The rules.**

1. Every feature that connects two nodes — a dashboard or a host service;
   fleet, Settings and organization sync; shared-folder rows and RaptorQ
   objects; the ledger catch-up; session control; member messages and the
   remote API; the host's session relay — gets its peer connection from the
   one relaykit primitive, `connect(peer, scope)`. No feature opens its own
   socket, listener, relay pair kind, handshake or record layer.
2. Direct versus relay, and any NAT traversal added later (hole punching
   with the relay-observed external address, `graph://e107d89b-a01`
   comments), is decided only inside `connect`. A new transport is added
   beneath `connect`, never inside a feature, so every feature gains it at
   once.
3. One peer connection per (peer, scope); features multiplex over it
   through the message session. Flow control belongs to the transport.
4. A host service is a node like any other: it uses the same connector,
   the same organization hello and the same capabilities a dashboard uses
   for the same purpose. Its narrower authority comes from its ledger role
   (Host), never from a separate transport or route.
5. Capabilities are registered once (`fleet_stream_wire`) and each role
   declares its set from that registry.

**The layers, bottom to top.**

| Layer | What it is | Components |
|---|---|---|
| Discovery | where a peer can be reached | registry announce/lookup (first contact), organization reachability rows, relay slot lists |
| Transport | how bytes travel | the relay tunnel (`TunnelConnector`, `/t/{org}`, `frames.py` multiplexing); the direct WebSocket listener; future: punched UDP |
| Path selection | which transport, now | `connect(peer, scope)`: candidate order, single-flight per (peer, scope), generation fencing |
| Handshake per scope | who the peer is | personal fleet hello; organization hello with ledger membership; anonymous link hello |
| Record layer | confidentiality and integrity | `channel.py` `ChannelCrypto` — the only AEAD record implementation |
| Message session | many requests over one connection | `message_session` tagged requests and chunked replies |
| Features | what is exchanged | the sync protocol, the `api` op (remote API, member messages, host calls), shared-folder `fountain.*` |

**Allowed exceptions, each a different trust boundary.** The anonymous link
viewer channel (no identity on the viewer side); join and enrollment (no
identity exists yet, `ViewerChannel` over the join link); relay fan-out (a
one-to-many delivery contract). Nothing else.

**Where the code is today (2026-11-25), and what closes each gap.** Path
selection still lives inside fleet sync (`fleet_sync_scheduler.open_peer_channel`,
`_relay_fallback`, `fleet_peer_path.PeerPathController`), so only fleet sync
can use a direct connection; session control, member messages, the remote
API, the host connector and the microVM relay are relay-only until
`connect` exists (T6, bead `auto-k7cc8`) and fleet sync consumes it (T7,
`auto-2wipc`). `fleet_transfer` layers its own direct-then-relay policy on
the scheduler's primitives and folds into `connect` with T7. Relay pulls
and folder transfers open a pair per operation rather than reusing the
(peer, scope) connection. A dashboard reaches its own connector two ways
(`local_stream` for messages; `link_serving_supervisor.control` for relay
pulls). The dormant G1 dialer (`dialer.dial_peer`, below) and the WebRTC/ICE
code are not on any node-to-node path; each becomes a transport under
`connect` or is deleted. The capstone and this document's upkeep are T9
(`auto-4z42v`). A change to a transport updates its row in the
connectivity signpost `graph://3c9844ac-a49` in the same commit.

## Architecture

```
viewer/bootloader ──ws──▶ registry relay ◀──ws── dashboard connector
   (anonymous)             (untrusted:              (dials OUT,
                            routes ciphertext,       zero inbound ports,
                            token/org/timing         tunnel:serve hello,
                            metadata only)           reconnect/backoff)
        └───────────── X25519 + AES-256-GCM E2E ─────────────┘
```

- **`/t/{org}`** — one persistent outbound WS per org, dialed by the org's
  dashboard, authenticated by a `tunnel:serve`-scoped idkit hello verified
  against the org's bound root (same I4 discipline as registry mutations).
  A newly authenticated tunnel replaces the previous one (heals half-dead
  TCP).
- **`/v1/links/{token}/channel`** — where viewers connect. Token resolves
  with envelope-endpoint liveness rules; unknown/expired/revoked/offline
  all close `4404`; after the bootloader resolves a valid envelope, this is
  reported honestly as a disconnected sharing dashboard.

## Q1 decision — mux framing

Raw WS binary frames, 17-byte header, no mux library:
`[1B type][16B channel_id][payload]` with types OPEN (0x01, relay→dashboard,
payload `{"token": ...}`), DATA (0x02, opaque), CLOSE (0x03). WS is already
message-oriented — a stream-mux library would add dependency and semantics
we don't need. Channel ids are 16 CSPRNG bytes minted per viewer.

## Q3 decision — chunking / backpressure

Channel messages are chunked at 128 KiB before sealing; each chunk is one
AES-GCM record (`[8B seq][ciphertext]`, nonce = direction‖seq, AAD =
transcript‖direction‖seq, flags byte marks the final chunk). Senders await
every record send, so TCP backpressure propagates naturally; no tunnel
message ever approaches WS `max_size` limits. Verified by a 1.55 MB
byte-exact soak through the full two-process stack.

## I5 — how the relay is locked out

1. Viewer fetches the **envelope** over HTTPS first: org + `root_pub`.
   That root is the pin.
2. `CLIENT_HELLO` carries the viewer's ephemeral X25519 key.
3. `SERVER_HELLO` carries the dashboard's ephemeral key + an identity-neutral
   direct-root `tunnel:serve` cert + an Ed25519 signature over
   `(org, token, client_eph, server_eph)`.
4. The viewer verifies chain→pinned-root (scope `tunnel:serve`) then the
   signature. A relay substituting either ECDH key cannot re-sign; a relay
   substituting the cert cannot chain to the pin. Handshake fails closed —
   proven by an actively hostile relay implementation in the test suite
   (`tests/evil_relay.py`) with a passthrough control run.
5. Keys are HKDF-derived from the ECDH secret salted with the transcript
   hash (which includes the cert), so records can't be spliced across
   channels; strict seq ordering kills replay/reorder.

What the relay CAN see is the accepted §5.2 metadata set — token, org,
timing, volume — asserted in tests by a TCP tap on the tunnel wire: the
token appears in captured bytes (positive control), channel plaintext
never does.

## Hello v2 — machine identity + capability negotiation (auto-0zdky)

The `/t/{org}` hello has two versions. v1 (`{v, org, signer, ts, cert,
sig}`) is the deployed legacy shape and keeps working unchanged. v2 adds
the enrolled machine identity and capability negotiation, enabling
concurrent per-persona/per-machine tunnels and hostname routing:

```json
{"v": 2, "org": ..., "signer": ..., "machine": "<enrolled machine pub>",
 "machine_sig": ..., "caps": ["host-lease/1"], "ts": ...,
 "cert": ..., "sig": ...}
```

One canonical unsigned core — `canonical_json({v, org, signer, machine,
caps, ts})`, excluding `cert` (chain-verified) and both signatures —
carries two domain-separated Ed25519 signatures: the serving leaf under
`autonomy.network.tunnel.hello.v2\n`, and the enrolled machine key under
`autonomy.network.tunnel.hello.machine.v1\n` (a brand-new domain, so its
first version is v1; the core itself carries the hello version). The
machine co-signature proves live custody of the machine key — a
persona-signed claim alone cannot bind a hostname lease to a machine.
The registry ack names the accepted capability intersection:
`{"ok": true, "v": 2, "caps": [...]}`; capability-gated frames are never
sent to a tunnel that did not negotiate them, so old connectors cannot
misparse.

**Hub keying.** The relay hub keys live tunnels by
`(org, persona_pub, machine)`; reconnect replaces only the same slot
(close 4409) and drops that connection's leases synchronously — distinct
machines and personas of one org coexist. v1 connectors occupy the
empty-machine slot with legacy replacement semantics. Org-level viewer
selection is least-loaded-with-capacity, pinned per connection (the
TLA-verified pool rule, `tools/network/TLA/PoolGreen.cfg`).

**DNS-01 challenges (`dns-01/1`, auto-bhs3c).** D19 ops
`serve.dns01.present` / `serve.dns01.cleanup`: the record name is DERIVED
from the tunnel persona's serving-label binding (never body-supplied);
authority is a second root-issued chain scoped exactly `serve:dns-01`
with subject == the tunnel persona, verified per op alongside a
leaf signature (domain `autonomy.network.serve.dns01.v1\n`) over
`{op, order, value[, ttl, expiry], ts}`. `expiry` is an ABSOLUTE signed
deadline (60..900 s after the signed ts) — replay re-asserts, never
extends. TTL honored clamped [30,300]; ≤8 live values/name; cleanup is
order-scoped; every negative replies the uniform
`{"ok": false, "error": "refused"}`. Full contract:
`graph://6195a923-cd4`.

**Hostname leases (`host-lease/1`).** D19 control ops `host-register` /
`host-renew` / `host-release` bind serving hostnames
(`<app>.<persona-label>.serve.auto.network`) to the authenticated
tunnel. Durable ownership (persona-bound, reservation-keyed UUIDv5 over
`<persona_pub>\0<app>`, monotonic generation persisted in the registry
store) is separate from the live lease (memory-only, TTL 120 s, dies
with the connection). Identity is always derived from the tunnel — op
bodies carrying identity fields fail closed. Conflicts are typed:
`host-owned-elsewhere`, `lease-held`, `stale-generation`,
`label-invalid`, `not-authorized`. Route teardown on disconnect,
replacement, revocation, or release is synchronous, never TTL-bound.
Route lookup misses are uniform (unknown, unleased, expired are
indistinguishable). The raw `tls-stream` transport that rides these
routes is auto-9z1xh; the adapter seam contract is the r3 artifact
agreed with the dashboard lane.

## Raw streams — tls-stream/1 (auto-9z1xh)

RelayKit carries arbitrary bounded bidirectional TCP bytes as a distinct
negotiated stream kind. Raw payload bypasses the X25519 record layer —
the browser↔local-Caddy TLS is the content encryption; RelayKit supplies
the authenticated tunnel, routing, mux, credit, and lifecycle. Exact wire
(golden vectors: `tests/fixtures/stream_v1.json`):

- **OPEN (0x01), relay → connector**: `{"kind":"tls-stream","v":1,
  "host":...,"reservation":...,"credit":262144}` — routing context only,
  never a target or grant. **No DATA (including the ingress-buffered
  ClientHello) flows until `open-ok`**; a pre-open-ok refusal discards
  the buffer and closes the public socket.
- **STREAM_CTRL (0x05)**, JSON on the stream's channel id:
  `{"op":"open-ok","v":1,"credit":N}` (connector's first frame),
  `{"op":"credit","add":N}`, `{"op":"eof"}` (half-close, ≤1 per
  direction; TCP FIN semantics preserved), `{"op":"reset","code":1..7}`
  (1 orderly, 2 timeout, 3 overflow tripwire, 4 byte-budget emergency,
  5 route-released — the only Service revocation; no grant layer exists,
  6 tunnel loss, 7 protocol error).
- **DATA (0x02)**: raw opaque bytes ≤64 KiB, never inspected or logged.
  **CLOSE (0x03)** after orderly (both eofs) or reset.
- Bounds: 256 KiB initial credit each direction, ≤512 KiB buffered per
  stream per side (credit IS the buffer bound; violation = reset 7),
  128 streams/tunnel, fairness at ≤64 KiB frame granularity, 10 s
  handshake and 600 s idle timeouts.
- **Shaping, never reset, for byte budgets** (operator rule 2026-09-01):
  a drained abuse-limiter byte bucket pauses the stream until refill —
  at any duration. Reset 4 exists only behind an explicit emergency
  starvation opt-in that production does not set.
- Ingress: `--stream-ingress-port` starts the loopback TCP acceptor
  (`registry/stream_ingress.py`) — bounded ClientHello/SNI peek, lease
  routing, abuse admission; every refusal closes with zero bytes
  written. The public edge (pinned Caddy L4) is auto-ot0t7.
- Connector: `TunnelConnector(..., caps=(..., "tls-stream/1"),
  stream_handler=...)` — the handler is dial-only
  (`async (host, reservation) -> (reader, writer) | None`, e.g.
  `stream_adapter.tcp_dial_handler`); all wire mechanics live in
  `stream_adapter.py`. Tunnel loss closes every stream socket and task;
  channel ids and generations never survive a reconnect.

## Dashboard integration seam

`TunnelConnector(relay_url, org, key, registry_cert, handler,
channel_cert=viewer_cert)` — `handler(token, message) -> response` is where C4
plugs the target resolver. `registry_cert` may carry the org-scoped persona
needed for admission; `viewer_cert` is identity-neutral and is the only one
placed in `SERVER_HELLO`. The connector
is deliberately a library + CLI (`python -m tools.network.relaykit.connector`)
rather than a wired dashboard background task: launching it requires org
key material that only exists after the C-track ceremonies (C2 session
keys / C5 agent delegation) land. Echo mode is the reference handler.

## G1: the connectivity fallback chain (spec §10)

How two org endpoints get connected: **direct → org peer relay →
auto.network floor.** The org absorbs load; the center provides the
floor, not the ceiling. Every rung carries the SAME E2E channel — the
transport is untrusted everywhere, so falling down the chain trades
latency and metadata exposure, never confidentiality or integrity.

```
dialer ──1 direct──────────────────────────▶ node (direct.py listener)
       ──2 peer relay (peer.py)──parked t──▶ node
       ──3 central floor (B2 relay)──tunnel▶ node
```

- **`dialer.dial_peer()`** walks the chain: races the target's candidate
  addresses from the registry's reachability hints (short per-attempt
  timeout), degrades to org peer relays, floors at the B2 viewer channel.
  A `HandshakeError` anywhere aborts the dial — a failed pin is an attack
  indicator, never "try elsewhere"; every other failure routes around.
- **`peer.PeerRelay`** — a member node's relay service. Nodes park B2-style
  serve-tunnels at `/t/{org}` (keyed by the node's public key: the key IS
  the address); dialers request bridges at `/dial/{org}`. The relay speaks
  the B2 mux and never parses past the frame header.
- **`relay:serve` is a delegation, not configuration.** The relay proves
  it may serve by signing the client's fresh nonce with a `relay:serve`-
  scoped chain to the org root (`peer.build_relay_hello` /
  `verify_relay_hello`; dial hellos also bind target + session against
  splicing). BOTH client roles verify before any channel byte flows: a
  dialer refuses an undelegated relay, and a would-be parker never
  presents its tunnel hello to one. The same grant is recorded in the org
  authority ledger as a `delegate` event carrying `relay:serve` — the
  ledger is discovery (`dialer.relay_candidates` = ledger live-keys ∩
  registry hints), the chain is on-wire enforcement, and revoking the
  ledger delegation drops the node from every fold's candidate set (L4).
- **`direct.py`** — rung one: the node's plain WS listener + the candidate
  client. "ICE-style" honestly: multiple address candidates from hints,
  first-success-wins over ordinary outbound TCP/WS. Real STUN/UDP
  hole-punching is a later additive transport (iroh/WebRTC territory);
  the chain's *shape* is what G1 pins.
- **`node.py`** — a member node's composite runtime behind ONE
  `handler(token, message)` seam: direct listener, floor tunnel, verified
  peer-relay parks, and the reachability announcer (hints are a lease —
  refreshed on a heartbeat, expiring when the node goes quiet).
- **Reachability hints** live in the registry
  (`POST /v1/orgs/{org}/reachability[/query]`, scopes `node:announce` /
  `node:lookup`): self-announced only (row keyed by the envelope signer),
  TTL-expired, and Tier B both ways — anonymous sessions can never
  enumerate an org's interior addresses.

v1 boundaries, deliberate: the peer relay holds no revocation denylist
(a revoked-but-unexpired tunnel cert is caught at the registry floor and
by cert renewal); the floor rung addresses the org's B2 tunnel by link
token (per-node floor addressing arrives when the floor learns node
keys); transports are TCP/WS only.

Bulk transfer over these links — content-addressed blocks, have/want
maps, rarest-first — is G2, `tools/network/swarmkit/` (rides the same
channel contract via `swarm_handler`).

## Tests

```bash
pytest tools/network/relaykit/tests/
```

22 unit tests (framing, handshake pinning, record layer) + 7 integration
tests (two-process stack via the real `__main__` entrypoints: 1.55 MB soak,
ciphertext-wire tap, uniform close codes, SIGKILL-and-reconnect, MITM ×2 +
passthrough control).

G1 adds 16 in-process tests (`test_peer.py`: relay-hello freshness/binding/
scope refusal, park+dial bridge, dialer AND parker refusing an undelegated
relay, relay-process frame scan seeing ciphertext only, MITM by an
*authorized* relay failing closed, ledger∩hints discovery incl. revocation
cascade) + 5 three-process acceptance tests (`test_fallback_integration.py`:
registry + peer-relay + node subprocesses; direct control, simulated-NAT
fall to peer relay, SIGKILL fall to floor, one payload digest across all
three paths).
