"""Two-process fountain transfer bench over real relaykit channels.

Measures swarmkit *as it is* — time, wire bytes and peak memory, per
role — for objects moved between machines. One ``serve`` process per
holder, one ``fetch`` process per puller; they talk over the same
``DirectChannelServer`` / ``dial_links`` path the acceptance tests use
(AES-256-GCM records over WebSockets), so the numbers include the real
channel. Synthetic objects are deterministic in ``(seed, size)``: two
holders started with the same seed hold identical bytes and announce
the same artifact id without coordinating.

Bench identities only: every process derives the same throwaway org
root from ``--secret`` and mints its own ``tunnel:serve`` cert. Nothing
here touches a real organization's keys.

    python3 -m tools.network.swarmkit.harness.bench serve --size 50M --seed a \\
        --secret s --stripe 0 --bind 0.0.0.0 --port 9701
    python3 -m tools.network.swarmkit.harness.bench fetch --secret s \\
        --artifact <id> --peer ws://host:9701 [--peer ...]

Wire bytes are application-level message bytes in each direction
(requests out, responses in). Record and WebSocket framing add about
45 bytes per 60 KiB record, well under 0.1%, and are not counted.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import resource
import sys
import threading
import time
from typing import Optional

from tools.network.idkit import KeyPair, Subject, canonical_json, issue_cert
from tools.network.relaykit.direct import DirectChannelServer
from tools.network.relaykit.peer import PeerParkConnector, PeerRelay
from tools.network.swarmkit.fountain_file import (
    DEFAULT_SEGMENT_SIZE,
    FileRegistry,
    fetch_object,
    transfer_handler,
)
from tools.network.swarmkit import (
    DEFAULT_SYMBOL_SIZE,
    FountainStore,
    dial_links,
    fountain_fetch,
    fountain_handler,
    source_symbols,
)

BENCH_ORG = "77777777-7777-4777-8777-777777777777"


# ── helpers ─────────────────────────────────────────────────────────────


def parse_size(text: str) -> int:
    units = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
    text = text.strip().upper()
    if text and text[-1] in units:
        return int(float(text[:-1]) * units[text[-1]])
    return int(text)


def synthetic_object(seed: str, size: int) -> bytes:
    """Deterministic incompressible bytes (a stand-in for a compressed delta)."""
    return hashlib.shake_256(f"swarmkit-bench:{seed}".encode()).digest(size)


def synthetic_file(path: str, seed: str, size: int,
                   chunk: int = 8 << 20) -> None:
    """The same bytes, streamed to disk chunk by chunk (never all in memory)."""
    with open(path, "wb") as fh:
        for index, offset in enumerate(range(0, size, chunk)):
            fh.write(hashlib.shake_256(
                f"swarmkit-bench:{seed}:{index}".encode()
            ).digest(min(chunk, size - offset)))


def bench_root(secret: str) -> KeyPair:
    return KeyPair.from_private_hex(
        hashlib.sha256(f"swarmkit-bench-root:{secret}".encode()).hexdigest()
    )


def rss_kib() -> int:
    with open("/proc/self/status") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def peak_rss_kib() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


class RssSampler:
    """Peak RSS within a window (``ru_maxrss`` covers the whole life)."""

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self.peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.peak = max(self.peak, rss_kib())
            self._stop.wait(self.interval)

    def start(self) -> "RssSampler":
        self.peak = rss_kib()
        self._thread.start()
        return self

    def stop(self) -> int:
        self._stop.set()
        self._thread.join()
        self.peak = max(self.peak, rss_kib())
        return self.peak


def emit(record: dict) -> None:
    sys.stdout.write(json.dumps(record, sort_keys=True) + "\n")
    sys.stdout.flush()


def bench_identity(secret: str, name: str, scope: str):
    root = bench_root(secret)
    key = KeyPair.from_private_hex(hashlib.sha256(
        f"swarmkit-bench-node:{secret}:{name}".encode()
    ).hexdigest())
    now = int(time.time())
    cert = issue_cert(
        root, key.public_hex, scope=(scope,), org=BENCH_ORG,
        subject=Subject("agent", name),
        not_before=now - 300, not_after=now + 86_400,
    )
    return root, key, cert


def peer_rows(specs) -> list:
    """``<node>=ws://host:port`` dials direct; ``<node>@relay=ws://...``
    dials through that peer relay (the target must be parked there)."""
    rows = []
    for spec in specs:
        node, addr = spec.split("=", 1)
        if node.endswith("@relay"):
            rows.append({"node": node[:-6], "relays": [addr]})
        else:
            rows.append({"node": node, "direct_addrs": [addr]})
    return rows


# ── serve ───────────────────────────────────────────────────────────────


async def serve(args) -> None:
    size = parse_size(args.size)
    root, key, cert = bench_identity(args.secret, args.name, "tunnel:serve")

    baseline = rss_kib()
    started = time.perf_counter()
    store = FountainStore(stripe=args.stripe, n_stripes=args.n_stripes)
    if args.file_dir:
        path = os.path.join(args.file_dir, f"bench-{args.seed}-{size}.obj")
        if not (os.path.exists(path) and os.path.getsize(path) == size):
            tmp = f"{path}.{args.name}.{os.getpid()}.tmp"
            synthetic_file(tmp, args.seed, size)
            os.replace(tmp, path)
        generated = time.perf_counter()
        registry = FileRegistry(store, max_live=args.max_live)
        artifact = registry.seed(
            path, segment_size=parse_size(args.segment_size),
            symbol_size=args.symbol_size)
        fountain = transfer_handler(registry)
        manifest = None
    else:
        data = synthetic_object(args.seed, size) if size else None
        generated = time.perf_counter()
        artifact = store.add_object(data, args.symbol_size) if data else None
        del data
        fountain = fountain_handler(store)
        manifest = store.manifest(artifact) if artifact else None
    prep_seconds = time.perf_counter() - started

    stats = {"requests": 0, "request_bytes": 0, "response_bytes": 0,
             "first_request": None, "last_response": None}
    sampler = RssSampler().start()
    stop = asyncio.Event()
    cpu_at_ready = cpu_seconds()

    async def handler(token: str, message: bytes) -> bytes:
        op = None
        if message[:1] == b"{":
            try:
                op = json.loads(message).get("op")
            except ValueError:
                op = None
        if op == "bench.stats":
            return json.dumps(server_stats()).encode()
        if op == "bench.quit":
            stop.set()
            return b'{"ok": true}'
        stats["requests"] += 1
        stats["request_bytes"] += len(message)
        if stats["first_request"] is None:
            stats["first_request"] = time.time()
        response = await fountain(token, message)
        stats["response_bytes"] += len(response)
        stats["last_response"] = time.time()
        return response

    def server_stats() -> dict:
        m = fountain.metrics
        return {
            "name": args.name,
            "artifact": artifact,
            "served_bytes": sum(m.served_bytes.values()),
            "served_packets": sum(m.served_packets.values()),
            "distinct_ids": sum(len(v) for v in m.served_ids.values()),
            "segment_loads": registry.loads if args.file_dir else None,
            "peak_rss_serving_kib": max(sampler.peak, rss_kib()),
            "peak_rss_life_kib": peak_rss_kib(),
            "rss_now_kib": rss_kib(),
            "cpu_serving_s": round(cpu_seconds() - cpu_at_ready, 3),
            **stats,
        }

    server = DirectChannelServer(BENCH_ORG, key, cert, handler,
                                 host=args.bind, port=args.port)
    port = await server.start()
    parker = park_task = None
    if args.park:
        parker = PeerParkConnector(args.park, BENCH_ORG, key, cert, handler,
                                   root_pub=root.public_hex,
                                   min_backoff=0.2, max_backoff=2.0)
        park_task = asyncio.create_task(parker.run())
        await asyncio.wait_for(parker.connected.wait(), timeout=30)
    emit({
        "event": "ready", "name": args.name, "node": key.public_hex,
        "addr": f"ws://{args.advertise or args.bind}:{port}",
        "artifact": artifact, "object_bytes": size,
        "source_symbols": source_symbols(manifest) if manifest else 0,
        "file_mode": bool(args.file_dir),
        "generate_s": round(generated - started, 3),
        "prep_s": round(prep_seconds, 3),
        "rss_baseline_kib": baseline, "rss_ready_kib": rss_kib(),
    })
    try:
        if args.max_seconds:
            await asyncio.wait_for(stop.wait(), args.max_seconds)
        else:
            await stop.wait()
    except asyncio.TimeoutError:
        pass
    finally:
        if parker is not None:
            parker.stop()
            park_task.cancel()
        await server.stop()
        sampler.stop()
        emit({"event": "stopped", **server_stats()})


# ── fetch ───────────────────────────────────────────────────────────────


class CountingLink:
    """Wrap a link to count application bytes each way."""

    def __init__(self, inner):
        self.inner = inner
        self.tx = 0
        self.rx = 0
        self.requests = 0
        self.max_request = 0

    async def request(self, payload: bytes) -> bytes:
        self.tx += len(payload)
        self.requests += 1
        self.max_request = max(self.max_request, len(payload))
        response = await self.inner.request(payload)
        self.rx += len(response)
        return response

    async def close(self) -> None:
        await self.inner.close()


def _per_peer(counted, report) -> dict:
    out: dict = {}
    for name, link in counted:
        row = out.setdefault(name, {"rx": 0, "tx": 0, "requests": 0,
                                    "links": 0, "path": getattr(
                                        link.inner, "path", None)})
        row["rx"] += link.rx
        row["tx"] += link.tx
        row["requests"] += link.requests
        row["links"] += 1
        row["symbols"] = report.symbols_from.get(name, 0) if report else None
    return out


async def _control(peer_rows, root_pub: str, op: str) -> list:
    links, errors = await dial_links(peer_rows, org=BENCH_ORG,
                                     root_pub=root_pub, attempt_timeout=10.0)
    out = []
    for node, link in links:
        try:
            out.append(json.loads(await link.request(canonical_json({"op": op}))))
        finally:
            await link.close()
    if errors:
        out.append({"errors": errors})
    return out


async def fetch(args) -> None:
    root = bench_root(args.secret)
    rows = peer_rows(args.peer)

    store = FountainStore()
    baseline = rss_kib()
    sampler = RssSampler().start()
    cpu0 = cpu_seconds()
    t0 = time.perf_counter()
    links, errors = await dial_links(rows, org=BENCH_ORG,
                                     root_pub=root.public_hex,
                                     attempt_timeout=10.0)
    dialed = time.perf_counter()
    counted = [(node[:12], CountingLink(link)) for node, link in links]
    report_error: Optional[str] = None
    report = None
    file_report = None
    progress_seen = []
    if args.file_dest:
        all_links = list(counted)

        async def dial():
            if not hasattr(dial, "used"):
                dial.used = True
                return counted
            more, _ = await dial_links(rows, org=BENCH_ORG,
                                       root_pub=root.public_hex,
                                       attempt_timeout=10.0)
            wrapped = [(n[:12], CountingLink(l)) for n, l in more]
            all_links.extend(wrapped)
            return wrapped

        try:
            file_report = await fetch_object(
                args.artifact, args.file_dest, dial, window=args.window,
                symbol_batch=args.batch,
                progress=lambda p: progress_seen.append(
                    (round(time.perf_counter() - dialed, 2), p.done,
                     {k: dict(v) for k, v in p.sources.items()})),
            )
        except Exception as exc:
            report_error = repr(exc)[:2000]
        done = time.perf_counter()
        counted = all_links
        verified = file_report is not None   # fetch_object verifies the hash
        object_bytes = file_report.size if file_report else 0
        if file_report:
            os.unlink(args.file_dest)
    else:
        try:
            report = await fountain_fetch(
                store, args.artifact, counted, symbol_batch=args.batch,
                timeout=args.timeout,
            )
        except Exception as exc:  # report, don't hide
            report_error = repr(exc)[:2000]
        done = time.perf_counter()
        obj = store.object(args.artifact)
        verified = None
        object_bytes = len(obj) if obj is not None else 0
        if obj is not None:
            manifest = store.manifest(args.artifact)
            verified = hashlib.sha256(obj).hexdigest() == manifest["object"]
        del obj
    peak = sampler.stop()
    servers = await _control(rows, root.public_hex, "bench.stats")
    if args.quit_servers:
        await _control(rows, root.public_hex, "bench.quit")
    manifest = store.manifest(args.artifact)
    k = source_symbols(manifest) if manifest else 0
    if file_report is not None:
        report = file_report
    emit({
        "event": "fetched",
        "artifact": args.artifact,
        "ok": report_error is None and verified is True,
        "error": report_error,
        "dial_errors": errors,
        "object_bytes": object_bytes,
        "source_symbols": k,
        "dial_s": round(dialed - t0, 3),
        "transfer_s": round(done - dialed, 3),
        "rate_mib_s": round(object_bytes / (1 << 20) / (done - dialed), 2)
        if object_bytes else 0,
        "rx_bytes": sum(link.rx for _, link in counted),
        "tx_bytes": sum(link.tx for _, link in counted),
        "requests": sum(link.requests for _, link in counted),
        "max_request_bytes": max((l.max_request for _, l in counted), default=0),
        "links": len(counted),
        "per_link": _per_peer(counted, report),
        "duplicates": (report.duplicates if isinstance(report.duplicates, int)
                       else sum(report.duplicates.values())) if report else None,
        "progress": progress_seen[:: max(1, len(progress_seen) // 20)]
        + progress_seen[-1:],
        "rss_baseline_kib": baseline,
        "peak_rss_fetch_kib": peak,
        "peak_rss_life_kib": peak_rss_kib(),
        "cpu_s": round(cpu_seconds() - cpu0, 3),
        "servers": servers,
    })


async def relay(args) -> None:
    root, key, cert = bench_identity(args.secret, "relay", "relay:serve")
    server = PeerRelay(BENCH_ORG, root.public_hex, key, cert,
                       host=args.bind, port=args.port)
    port = await server.start()
    emit({"event": "relay-ready", "port": port, "node": key.public_hex})
    await asyncio.sleep(args.max_seconds)
    await server.stop()


# ── cli ─────────────────────────────────────────────────────────────────


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="swarmkit.bench")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="hold a synthetic object and serve it")
    s.add_argument("--size", required=True, help="bytes, or 1M / 50M / 4G")
    s.add_argument("--seed", default="0")
    s.add_argument("--secret", required=True)
    s.add_argument("--name", default="holder")
    s.add_argument("--stripe", type=int, default=0)
    s.add_argument("--n-stripes", type=int, default=8)
    s.add_argument("--symbol-size", type=int, default=DEFAULT_SYMBOL_SIZE)
    s.add_argument("--bind", default="127.0.0.1")
    s.add_argument("--advertise", default=None, help="host in the ready line")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--max-seconds", type=float, default=3600.0)
    s.add_argument("--file-dir", default=None,
                   help="file mode: write the object here and serve segments")
    s.add_argument("--segment-size", default=str(DEFAULT_SEGMENT_SIZE))
    s.add_argument("--max-live", type=int, default=8)
    s.add_argument("--park", default=None,
                   help="also park the serve tunnel at this peer relay URL")

    f = sub.add_parser("fetch", help="pull an artifact from holders")
    f.add_argument("--secret", required=True)
    f.add_argument("--artifact", required=True)
    f.add_argument("--peer", action="append", required=True,
                   help="<node pub hex>=ws://host:port (repeatable)")
    f.add_argument("--batch", type=int, default=32)
    f.add_argument("--timeout", type=float, default=3600.0)
    f.add_argument("--quit-servers", action="store_true")
    f.add_argument("--file-dest", default=None,
                   help="file mode: fetch the file id into this path")
    f.add_argument("--window", type=int, default=4)

    r = sub.add_parser("relay", help="run a bench peer relay")
    r.add_argument("--secret", required=True)
    r.add_argument("--bind", default="0.0.0.0")
    r.add_argument("--port", type=int, required=True)
    r.add_argument("--max-seconds", type=float, default=7200.0)

    c = sub.add_parser("control", help="send a bench op to holders")
    c.add_argument("--secret", required=True)
    c.add_argument("--peer", action="append", required=True)
    c.add_argument("--op", default="bench.stats",
                   choices=("bench.stats", "bench.quit"))

    args = parser.parse_args(argv)
    if args.cmd == "control":
        rows = peer_rows(args.peer)
        emit({"event": "control", "replies": asyncio.run(
            _control(rows, bench_root(args.secret).public_hex, args.op))})
        return 0
    if args.cmd == "relay":
        asyncio.run(relay(args))
        return 0
    asyncio.run(serve(args) if args.cmd == "serve" else fetch(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
