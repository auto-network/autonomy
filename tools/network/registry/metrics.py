"""Private, bounded-cardinality relay telemetry (auto-albp6.9).

A separate internal listener exposes a Prometheus text-exposition
``/metrics`` for operations and benchmarks. Two rules are load-bearing and
both are tested:

* **Bounded cardinality.** The only label values ever emitted are the
  organization id and a small fixed set of reason enums. Tokens, hostnames,
  reservation ids, personas, and source addresses are NEVER labels — ten
  thousand links add zero series. A per-org series set is bounded by the
  number of paying organizations, which is operational, not attacker-driven.
* **No public reach.** This binds its own loopback listener, distinct from
  the public app; the public Uvicorn app exposes no metrics route.

Gauges are computed at scrape time directly from live hub / host-routes
state, so a gauge can never drift from reality through a missed hook
(acceptance: gauges equal direct state under setup and teardown). Counters
are monotonic and advanced at the event site.

The exposition is hand-rolled (no new dependency): the format is stable and
trivial, and hand-rolling keeps the cardinality discipline explicit rather
than hidden behind a client library's label API.
"""

from __future__ import annotations

import re
import threading
from collections import Counter
from typing import Callable

#: Reason enums are the ONLY free-form label values besides org, and they are
#: drawn from these fixed vocabularies — validated on write so a stray value
#: can never widen cardinality.
STREAM_REFUSE_REASONS = frozenset({
    "no_sni", "parse_error", "unrouted", "not_capable", "admission_denied",
    "stream_cap", "open_refused", "open_timeout", "closed_to_outside",
})
RELAY_PATHS = ("page", "link", "machine")
#: What an organization that is no UUID is counted under.
OTHER_ORG = "other"
LEASE_EVENTS = frozenset({"register", "renew", "renew_all", "release", "expire"})
DNS01_RESULTS = frozenset({"ok", "refused"})
DNS_RCODES = frozenset({"noerror", "nxdomain", "refused", "servfail", "notimp",
                        "formerr", "badvers"})

_ORG_RE = re.compile(r"^[0-9a-fA-F-]{1,64}\Z")


def _san_org(org: str) -> str:
    """Orgs are UUIDs; anything else collapses to 'other' so a malformed or
    hostile org string can never inject label text or widen cardinality."""
    return org if isinstance(org, str) and _ORG_RE.match(org) else OTHER_ORG


class RegistryMetrics:
    """One per registry process. Counters live here; gauges are pulled from
    the live objects registered via :meth:`bind_state`."""

    def __init__(self) -> None:
        # The viewer-close counters lock; the attribute was referenced and
        # never defined (c78f54e8), so every connector close forwarded on a
        # live relay raised AttributeError inside the tunnel receive loop
        # and tore the whole tunnel down with 4414 (2026-09-17).
        self._lock = threading.Lock()
        # counter_name -> Counter over a label tuple (org, *enums)
        self._stream_opens: Counter = Counter()      # (org,)
        self._stream_closes: Counter = Counter()     # (org, reason) orderly enums
        self._viewer_closes: Counter = Counter()     # (org, code) relay-initiated viewer closes
        self._viewer_closes_forwarded: Counter = Counter()  # (org, code) connector-initiated, forwarded
        self._viewer_failovers: Counter = Counter()  # (org, code) pre-first-byte refusals failed over
        self._stream_refusals: Counter = Counter()   # (reason,) pre-org-resolve
        self._stream_bytes: Counter = Counter()      # (org, direction)
        self._lease_events: Counter = Counter()      # (org, event)
        self._dns01_ops: Counter = Counter()         # (result,)
        self._dns_queries: Counter = Counter()       # (rcode,)
        self._gauges: list[tuple[str, str, Callable[[], dict]]] = []

        self._bytes: Counter = Counter()             # (org, path, direction)
        self._pair_refusals: Counter = Counter()     # full: relay | organization
        #: Process-wide, for the hourly totals (totals.py): no label at all.
        self._links_opened = 0
        self._refused_full = 0
        self._refused_mailbox = 0
        self._orgs_new = 0

    # -- counter event sites (cheap, monotonic) ----------------------------

    def moved(self, org: str, path: str, direction: str, n: int) -> None:
        """*n* bytes handed on: *path* page, link or machine; *direction* in
        (toward the organization's machine), out, or through (machine to
        machine, counted once)."""
        if path in RELAY_PATHS and direction in ("in", "out", "through") and n > 0:
            self._bytes[(_san_org(org), path, direction)] += n

    def link_opened(self) -> None:
        """A visitor received the first byte through a share link."""
        self._links_opened += 1

    def org_registered(self) -> None:
        """A new organization, not one that registered again."""
        self._orgs_new += 1

    def mailbox_refused(self) -> None:
        """A bundle turned away for want of room."""
        self._refused_mailbox += 1

    def refused_full(self) -> None:
        """Turned away because the relay itself was at a ceiling."""
        self._refused_full += 1

    def pair_refused(self, full: str) -> None:
        """A machine-to-machine pair was turned away: *full* is the relay, or
        the organization's own share of the places."""
        if full == "relay":
            self._refused_full += 1
        self._pair_refusals["relay" if full == "relay" else "organization"] += 1

    def by_organization(self) -> dict[str, dict[str, int]]:
        """Bytes handed on since this process started: organization -> path."""
        moved: dict[str, dict[str, int]] = {}
        for (org, path, _direction), n in list(self._bytes.items()):
            moved.setdefault(org, dict.fromkeys(RELAY_PATHS, 0))[path] += n
        return moved

    def sums(self) -> dict:
        """Totals since this process started, with nobody in them."""
        moved = dict.fromkeys(RELAY_PATHS, 0)
        for (_org, path, _direction), n in list(self._bytes.items()):
            moved[path] += n
        return {"links_opened": self._links_opened,
                "pages_opened": sum(self._stream_opens.values()),
                "refused_full": self._refused_full,
                "refused_mailbox": self._refused_mailbox,
                "orgs_new": self._orgs_new,
                **{f"bytes_{path}": n for path, n in moved.items()}}

    def stream_opened(self, org: str) -> None:
        self._stream_opens[(_san_org(org),)] += 1

    def stream_closed(self, org: str, reason: str) -> None:
        reason = reason if reason in {"orderly", "reset", "timeout",
                                      "byte_budget"} else "other"
        self._stream_closes[(_san_org(org), reason)] += 1

    def viewer_close(self, org: str, code: int) -> None:
        """A viewer channel the RELAY closed (queue overflow, listener fell
        behind). Silent before 2026-09-06; a multi-GB fleet checkpoint died
        on that path and could only be inferred."""
        with self._lock:
            self._viewer_closes[(_san_org(org), str(int(code)))] += 1

    def viewer_close_forwarded(self, org: str, code: int) -> None:
        """A viewer channel the CONNECTOR ended (its close frame, coded or
        empty, forwarded to the viewer). Separate from viewer_close so a
        connector that closes every viewer empty is visible as such rather
        than indistinguishable from served-then-closed."""
        with self._lock:
            self._viewer_closes_forwarded[(_san_org(org), str(int(code)))] += 1

    def viewer_failover(self, org: str, code: int) -> None:
        """A candidate member ended the viewer's channel before serving a byte
        and the relay moved the viewer to the next candidate (auto-s81lo)."""
        with self._lock:
            self._viewer_failovers[(_san_org(org), str(int(code)))] += 1

    def stream_refused(self, reason: str) -> None:
        # Pre-routing refusals have no resolved org; count by reason only.
        reason = reason if reason in STREAM_REFUSE_REASONS else "other"
        self._stream_refusals[(reason,)] += 1

    def stream_bytes(self, org: str, direction: str, n: int) -> None:
        if direction not in ("in", "out") or n <= 0:
            return
        self._stream_bytes[(_san_org(org), direction)] += n
        self.moved(org, "page", direction, n)

    def lease_event(self, org: str, event: str) -> None:
        if event not in LEASE_EVENTS:
            return
        self._lease_events[(_san_org(org), event)] += 1

    def dns01_op(self, result: str) -> None:
        result = "ok" if result == "ok" else "refused"
        self._dns01_ops[(result,)] += 1

    def dns_query(self, rcode: str) -> None:
        rcode = rcode if rcode in DNS_RCODES else "other"
        self._dns_queries[(rcode,)] += 1

    # -- scrape-time gauges (read live state, cannot drift) -----------------

    def bind_state(self, *, hub=None, host_routes=None, store=None,
                   directed_streams=None) -> None:
        """Register the live objects the gauge collectors read at scrape."""
        if hub is not None:
            self._gauges.append((
                "relay_tunnels", "Live tunnels, per organization.",
                lambda: self._tunnel_gauges(hub),
            ))
        if host_routes is not None:
            self._gauges.append((
                "relay_active_leases",
                "Live hostname leases, per organization.",
                lambda: self._lease_gauge(host_routes),
            ))
        if store is not None:
            # auto-e2ufw Option B condition 2: expose backfill progress so
            # the serving-key transitional window is observable.
            self._gauges.append((
                "relay_orgs_with_serving_keys",
                "Organizations that have registered at least one serving "
                "machine key (backfill progress).",
                lambda: {"relay_orgs_with_serving_keys":
                         {(): store.count_orgs_with_serving_keys()}},
            ))

        if directed_streams is not None:
            self._gauges.append((
                "relay_directed_pairs",
                "Machine-to-machine pairs held now, per capability.",
                lambda: self._pair_gauge(directed_streams),
            ))

    @staticmethod
    def _pair_gauge(broker) -> dict:
        # Beside its own ceiling, so a reader sees how near it is without
        # knowing the constants of the running version.
        pairs, limits = broker.pairs_by_capability()
        return {
            "relay_directed_pairs": {(cap,): n for cap, n in pairs.items()},
            "relay_directed_pairs_limit": {(cap,): n for cap, n in limits.items()},
        }

    @staticmethod
    def _tunnel_gauges(hub) -> dict:
        # Emits three related gauges from one hub walk; returned as a nested
        # dict {gauge_name: {(labels): value}}.
        tunnels: Counter = Counter()
        channels: Counter = Counter()
        streams: Counter = Counter()
        for org, slots in hub._tunnels.items():
            o = _san_org(org)
            tunnels[(o,)] += len(slots)
            for tunnel in slots.values():
                channels[(o,)] += len(getattr(tunnel, "channels", ()))
                streams[(o,)] += len(getattr(tunnel, "raw_streams", ()))
        return {
            "relay_tunnels": dict(tunnels),
            "relay_viewer_channels": dict(channels),
            "relay_raw_streams": dict(streams),
        }

    @staticmethod
    def _lease_gauge(host_routes) -> dict:
        leases: Counter = Counter()
        for lease in host_routes._leases.values():
            leases[(_san_org(getattr(lease.tunnel, "org", "other")),)] += 1
        return {"relay_active_leases": dict(leases)}

    # -- exposition ---------------------------------------------------------

    def render(self) -> str:
        lines: list[str] = []

        def emit(name: str, help_text: str, mtype: str,
                 series: dict, label_names: tuple[str, ...]) -> None:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {mtype}")
            for labels, value in sorted(series.items()):
                if label_names:
                    inner = ",".join(
                        f'{n}="{v}"' for n, v in zip(label_names, labels)
                    )
                    lines.append(f"{name}{{{inner}}} {value}")
                else:
                    lines.append(f"{name} {value}")

        emit("relay_stream_opens_total",
             "Raw streams successfully opened.", "counter",
             self._stream_opens, ("org",))
        emit("relay_stream_closes_total",
             "Raw streams closed, by orderly/reset/timeout/byte_budget.",
             "counter", self._stream_closes, ("org", "reason"))
        emit("relay_viewer_closes_total",
             "Viewer channels closed by the relay itself, by close code",
             "counter", self._viewer_closes, ("org", "code"))
        emit("relay_viewer_closes_forwarded_total",
             "Viewer channels ended by the connector (its close frame forwarded), by close code",
             "counter", self._viewer_closes_forwarded, ("org", "code"))
        emit("relay_viewer_failovers_total",
             "Viewer channels moved to another pool member after a pre-first-byte refusal, by the refusing code",
             "counter", self._viewer_failovers, ("org", "code"))
        emit("relay_stream_refusals_total",
             "Ingress connections refused before routing, by reason.",
             "counter", self._stream_refusals, ("reason",))
        emit("relay_stream_bytes_total",
             "Raw-stream bytes forwarded, by direction.", "counter",
             self._stream_bytes, ("org", "direction"))
        emit("relay_pair_refusals_total",
             "Machine-to-machine pairs turned away, by what was full.", "counter",
             {(full,): n for full, n in self._pair_refusals.items()}, ("full",))
        emit("relay_bytes_total",
             "Bytes handed on, by organization, path and direction.",
             "counter", self._bytes, ("org", "path", "direction"))
        emit("relay_lease_events_total",
             "Hostname-lease control events, by type.", "counter",
             self._lease_events, ("org", "event"))
        emit("relay_dns01_ops_total",
             "DNS-01 control ops, by result.", "counter",
             self._dns01_ops, ("result",))
        emit("relay_dns_queries_total",
             "Authoritative DNS answers, by rcode.", "counter",
             self._dns_queries, ("rcode",))
        # Scrape-time gauges.
        gauge_help = {
            "relay_tunnels": ("Live tunnels, per organization.", ("org",)),
            "relay_viewer_channels":
                ("Live viewer channels, per organization.", ("org",)),
            "relay_raw_streams":
                ("Live raw streams, per organization.", ("org",)),
            "relay_directed_pairs":
                ("Machine-to-machine pairs held now, per capability.", ("capability",)),
            "relay_directed_pairs_limit":
                ("Pairs the whole process admits, per capability.", ("capability",)),
            "relay_active_leases":
                ("Live hostname leases, per organization.", ("org",)),
            "relay_orgs_with_serving_keys":
                ("Organizations with at least one registered serving key.",
                 ()),
        }
        rendered_gauges: dict = {}
        for _name, _help, collector in self._gauges:
            rendered_gauges.update(collector())
        for gname, (ghelp, glabels) in gauge_help.items():
            if gname in rendered_gauges:
                emit(gname, ghelp, "gauge", rendered_gauges[gname], glabels)
        return "\n".join(lines) + "\n"


_RCODE_NAMES = {
    0: "noerror", 1: "formerr", 2: "servfail", 3: "nxdomain",
    4: "notimp", 5: "refused", 16: "badvers",
}


class DnsMetrics:
    """The DNS process's own metrics (auto-albp6.9) — a SEPARATE scrape
    target from the registry, since the DNS server is its own process and
    crash domain. Query counts by rcode plus a challenge-store size gauge.
    No source addresses, ever."""

    def __init__(self) -> None:
        self._queries: Counter = Counter()      # (rcode,)
        self._challenge_count: Callable[[], int] = lambda: 0

    def bind_challenge_count(self, fn: Callable[[], int]) -> None:
        self._challenge_count = fn

    def query(self, rcode_num: int) -> None:
        self._queries[(_RCODE_NAMES.get(rcode_num, "other"),)] += 1

    def dropped(self) -> None:
        # A rate-limited/dropped query produces no answer and no rcode.
        self._queries[("dropped",)] += 1

    def render(self) -> str:
        lines = [
            "# HELP dns_queries_total Authoritative DNS answers, by rcode.",
            "# TYPE dns_queries_total counter",
        ]
        for (rcode,), value in sorted(self._queries.items()):
            lines.append(f'dns_queries_total{{rcode="{rcode}"}} {value}')
        lines.append("# HELP dns_challenge_records Live DNS-01 challenge "
                     "records served.")
        lines.append("# TYPE dns_challenge_records gauge")
        lines.append(f"dns_challenge_records {int(self._challenge_count())}")
        return "\n".join(lines) + "\n"


def render_readout(hub, build_info=None) -> dict:
    """The operator state readout (auto-7df7o): per-org, per-tunnel live
    facts for diagnosing admission/control/tunnel failures without SSH. It
    reads the live hub at call time so it can never disagree with reality.
    Carries only NON-SECRET fields — public persona/machine ids (truncated),
    hello version, negotiated caps, channel/stream counts, and the last
    control outcome — never a link token, source address, payload, or
    credential."""
    orgs: dict = {}
    for org, slots in hub._tunnels.items():
        tunnels = []
        for tunnel in slots.values():
            tunnels.append({
                "persona": (getattr(tunnel, "persona_pub", "") or "")[:16],
                "machine": (getattr(tunnel, "machine", "") or "")[:16],
                "version": getattr(tunnel, "version", None),
                "caps": list(getattr(tunnel, "caps", ())),
                "channels": len(getattr(tunnel, "channels", ())),
                "streams": len(getattr(tunnel, "raw_streams", ())),
                "last_control": getattr(tunnel, "last_control", None),
            })
        orgs[_san_org(org)] = {"count": len(tunnels), "tunnels": tunnels}
    return {"build": dict(build_info or {}), "orgs": orgs}


async def start_metrics_listener(host: str, port: int, metrics, *,
                                 readout=None):
    """A minimal loopback HTTP/1.1 responder serving GET /metrics only —
    its own listener, never the public app. Stdlib asyncio, no framework, so
    it shares no route table, middleware, or auth surface with the public
    Uvicorn app (defence in depth: a metrics route cannot leak onto :443)."""
    import asyncio

    async def handle(reader, writer):
        try:
            request = await asyncio.wait_for(reader.readline(), 5)
            line = request.decode("latin-1", "replace").strip()
            # Drain headers (bounded) so keep-alive clients don't wedge.
            while True:
                h = await asyncio.wait_for(reader.readline(), 5)
                if h in (b"\r\n", b"\n", b""):
                    break
            if line.startswith("GET /metrics"):
                body = metrics.render().encode("utf-8")
                status = b"200 OK"
                ctype = b"text/plain; version=0.0.4; charset=utf-8"
            elif line.startswith("GET /readout") and readout is not None:
                import json as _json
                body = _json.dumps(readout()).encode("utf-8")
                status = b"200 OK"
                ctype = b"application/json"
            else:
                body, status, ctype = b"", b"404 Not Found", b"text/plain"
            writer.write(
                b"HTTP/1.1 " + status + b"\r\n"
                b"Content-Type: " + ctype + b"\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                b"Connection: close\r\n\r\n" + body
            )
            await writer.drain()
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        finally:
            import contextlib
            with contextlib.suppress(Exception):
                writer.close()

    server = await asyncio.start_server(handle, host, port)
    return server
