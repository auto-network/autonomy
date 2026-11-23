# swarmkit — content-addressed swarm bulk fetch (G2)

Spec `graph://eb245082-b76` §8; fountain revision per the RaptorQ
decision note `graph://454424ca-10e` (bead `auto-0m2kp`, supersedes the
block scheduler of `auto-25dz3`). Builds on relaykit (G1): large
artifacts move over the same E2E channels the fallback chain
establishes — direct, peer relay, or central floor; the application
seam cannot tell which.

## Two transfers, one seam

| | fountain (primary) | blocks (superseded, retained) |
|---|---|---|
| unit | RaptorQ encoded symbol (RFC 6330) | fixed-size hashed block |
| scheduling | none — any symbol is useful | rarest-first + want-lists |
| publisher ≈1× egress | structural (cursor arithmetic) | latency accident (failed review at 3× on loopback) |
| integrity | decoded-object hash, fail closed | per-block hash |
| polluter handling | leave-one-out identification | per-block strike-out |
| modules | `fountain*.py` | `store.py`/`protocol.py`/`fetch.py` |

The block path stays for now because its store/manifest/handler shapes
are load-bearing elsewhere and its per-block-verifiable manifests still
fit small hot artifacts; new bulk-transfer callers use the fountain
path. Both compose behind one handler chain:

    fountain_handler(fstore, fallback=swarm_handler(bstore, fallback=app))

## Fountain transfer (RaptorQ, RFC 6330)

The codec is the vetted `raptorq` PyPI package — PyO3 bindings of the
Apache-2.0 [cberner/raptorq](https://github.com/cberner/raptorq) crate
(pinned `raptorq==2.0.0` in `agents/Dockerfile.platform`; it is **not**
in `deploy/requirements.txt`, so the node image cannot import this path
yet — checked on SJC-3/4, 2026-11-05). The codec is **never**
reimplemented here.

An object is committed by a tiny manifest `{size, symbol_size,
object-sha256}`; the artifact id is the SHA-256 of the canonical-JSON
manifest. Any peer emits interchangeable encoded symbols; a leecher
collects any K+ε from anyone, decodes, and verifies the object hash —
integrity is end-to-end, the transport stays untrusted.

### Why publisher egress ≈1× is structural now

**Scope of the claim (Codex-validated):** the ≈1× bound is a
*distinct-symbol* property and holds for **total** bandwidth only
under **collision-free roster striping**. When multiple complete
seeders share a stripe (roster mis-assignment, or more seeders than
`n_stripes`), they serve the same positions against the same exclude
snapshots: the distinct-symbol union stays ≈1× and decode stays
byte-exact, but total serving bandwidth degrades to ~N_collision×.

- A complete seeder serves **fresh symbols through a monotonic
  per-artifact cursor** — it never re-serves a symbol, so its egress
  equals the count of *distinct* symbols it contributed. Latency
  cannot inflate it. Concurrent leechers receive complementary slices
  and complete by **trading** (partial holders serve their stored
  packets round-robin).
- Requests carry the leecher's holdings as packed `(SBN,ESI)` id
  ranges (`exclude`), so nothing already held crosses the wire.
- **Stripes** make multiple complete seeders complementary: the
  bindings only generate the deterministic packet stream as a prefix,
  so seeder `i` owns interleaved stream positions `p ≡ stripe_i (mod
  n_stripes)` (cost O(served × n_stripes) at ~800 MB/s marginal
  encode, not O(stripe base)). Stripes derive from the org roster's
  stable member ordering (`roster_stripe`) — no runtime coordination.
  Past `n_stripes` seeders, stripes recycle: colliding seeders spend
  up to ~N_collision× total bandwidth re-serving the same positions —
  duplicate waste, never wrong bytes.

Measured on zero-latency in-process links (the case the block
scheduler failed at 3.0×), *with collision-free striping*: publisher
egress **1.023×**, zero duplicate serves, ~⅔ of every leecher's
symbols traded from fellow leechers.

### Pollution (the one real fountain tradeoff)

Coded symbols don't self-verify against a fixed manifest — a member
can serve wrong-linear-combination symbols that corrupt the whole
decode. Handling: verify the **decoded object** against its hash and
fail closed; then leave-one-out over contributing members (re-decode
from everyone-but-one, topping up from surviving links) — a
hash-verified decode names the polluter and completes the fetch
honestly; no single-exclusion success = stay failed closed.
Identification is **single-polluter**: with multiple simultaneous
polluters the fetch still fails *closed* (Codex-confirmed safe) but
does not attribute — the contributor set is reported unresolved.
Peers are authenticated org members, so a named member is revocable
via the ledger. Attribution is to the *serving* member (a member vouches for
what it serves); publisher-signed per-symbol commitments are the v2
hardening that would also localise poison relayed through honest
members.

### Wire ops (over the `handler(token, message)` seam)

    {"v":1, "op":"fountain.manifest", "artifact": <64 hex>}
    {"v":1, "op":"fountain.symbols",  "artifact": ..., "count": 1..64,
     "exclude": [[start,end], ...]?}

Symbol responses are a canonical-JSON header line + `n` serialized
packets (4-byte payload id + one symbol each). `n=0` means "nothing
new for you right now" — idle, not an error. `fountain_handler.metrics`
(`FountainMetrics`) meters egress in bytes, packets, *and distinct
symbol ids* — `served_packets == len(served_ids)` is the never-re-served
invariant the acceptance pins.

### Fetch (`fountain_fetch`)

One session per link; each loops "up to *n* symbols I don't hold",
feeds an incremental decoder, and completion is **decoder-driven**
(no fixed K+ε count — RaptorQ usually finishes at exactly K,
occasionally a couple more). Sessions yield to the event loop each
round, so zero-latency links schedule fairly (this is what makes the
loopback egress test honest). Links are ephemeral: closed on every
path — success, timeout, pollution, error.

## Files (`fountain_file`) — large objects

`add_object` holds bytes and serving materialises the encoded stream:
measured peak RSS ~20x the object on a holder, ~5x on a puller, and the
puller's exclude ranges grow with K^2 (request upload 0.70x the object
at 200 MiB). Objects past one RFC 6330 source block (~440 MiB at 8 KiB
symbols) also need per-block stripe positions (fixed 2026-11-05; before,
they never decoded from fewer seeders than stripes).

Files therefore move as fixed 8 MiB segments, each an ordinary
fountain artifact, under a deterministic file manifest. An object is
named by the sha256 of its bytes: `FileRegistry.seed(path) -> sha256`
serves it from disk with bounded live segments; `fetch_object(sha256,
dest, dial, registry=, window=, progress=)` fetches a window of
segments, pwrites them, verifies the whole-file hash and renames — with
the machine's registry it serves while it pulls (partial holder) and
seeds the result (complete holder). `ask(links, query)` (op
`fountain.ask`) is an opaque request a holder answers with an object
name or a reason (`Unavailable`). Interface note: `/workspace/output`
of session auto-1105-142824.

## Bench

    python3 -m tools.network.swarmkit.harness.bench serve|fetch|relay|control ...
    python3 -m tools.network.swarmkit.harness.bench_run scenarios.json --hosts '{...}'

Two processes per transfer over real relaykit channels (direct or a
bench peer relay), reporting time, wire bytes each way and peak RSS per
role; `--file-dir` / `--file-dest` select the file path. Bench
identities derive from `--secret`; no organization keys are involved.

## Discovery — the roster is the tracker (no DHT)

Unchanged from the block design: the ledger's member/live-keys
projection says who exists, the registry's reachability hints say
where to dial, `dial_links()` establishes G1 channels (direct → peer
relay → floor). The same roster ordering hands every member its
stripe.

## Tests

```bash
pytest tools/network/swarmkit/tests/
```

Fountain: 35 unit/handler/loopback tests (manifest + range codecs,
stripe disjointness incl. past-N recycling, monotonic cursor, seam
composition, zero-latency 3-leecher egress ≈1×, multi-seeder
complementarity, churn, polluter identification, fail-closed single
source, link hygiene) + 3 network acceptance tests over real relaykit
stacks (`test_fountain_integration.py`):

- **50 MB, 3 leechers**: all decode + verify; publisher
  `served_packets == distinct` and distinct < 1.35×K; links idle out.
- **Multi-seeder**: two roster-striped seeders, two leechers —
  served sets provably disjoint, aggregate fresh symbols ≈ one object.
- **Polluting member**: poisoned payloads on the wire → decode-verify
  catches, leave-one-out names the member, fetch completes honestly.

Block-path tests (36 unit + 3 network) remain and pass.

## v1 boundaries, deliberate

- Stores are in-memory; pool extension transiently materialises the
  stream prefix (~20x the object at peak on a holder). Use
  `fountain_file` segments for anything past tens of MB.
- Symbols are not individually signed — pollution through an honest
  relay attributes to the relay (which vouches by serving); signed
  symbol commitments are the hardening path.
- `n_stripes` defaults to 8; raise roster-wide when swarms outgrow it
  (stripe recycling degrades total bandwidth ~N_collision×, never
  correctness). Dynamic stripe reassignment on *detected* duplicate
  serving (the `served_ids` overlap is observable) is the v2 lever.
- Publisher-vs-peer intake balance rides asyncio fairness per round;
  a shortfall-biased scheduler (poll peers first, publisher for the
  remainder) is the lever if real-world topologies skew it.
