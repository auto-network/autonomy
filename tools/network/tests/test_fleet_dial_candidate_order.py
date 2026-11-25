"""The direct dial caller tries a peer's recorded address first.

`fleet_candidate_order.order_candidates` is unit-tested on its own. What
these cover is the WIRING in `FleetSyncScheduler._run`: that the ordered
sequence is what reaches `_sync_peer`, that one telemetry read serves the
whole round, and that a telemetry failure leaves dialing exactly as it
was. `_run` is driven directly against a minimal stub so the assertions
are about the call site and nothing else.
"""

from __future__ import annotations

import asyncio
import random
import time
import types

from tools.network import fleet_sync_scheduler as fss

PEER = "aa" * 32
PEER_B = "dd" * 32
SELF = "bb" * 32
TAILNET = "ws://100.122.70.30:9410"
BRIDGE = "ws://172.16.0.2:9410"
#: The call site does not inject a clock, so `order_candidates` compares
#: against `time.time_ns()`. A fixed constant here is dated either ahead
#: of the real clock (rejected by the future guard) or outside the decay
#: window; derive it from the real clock instead.
def _recently():
    return time.time_ns() - 1_000_000_000


def _row(address, at_ns=None, peer=PEER):
    at_ns = _recently() if at_ns is None else at_ns
    return {"peer": peer, "channel": "personal", "direction": "pull",
            "scope": "personal",
            "payload": {"last_success_address": address,
                        "last_success_at_ns": at_ns}}


def _run_one_round(monkeypatch, rows, addresses=(TAILNET, BRIDGE),
                   reads=None, peers=None):
    """Drive one round of `_run` and return what `_sync_peer` received.

    *peers* maps machine key to that peer's advertised addresses; the
    default is the single PEER. Multi-peer rounds matter for the
    once-per-round read assertion, which a single peer cannot prove.
    """
    peer_map = {PEER: tuple(addresses)} if peers is None else dict(peers)
    seen: list[tuple[str, tuple[str, ...]]] = []
    stopping = asyncio.Event()

    async def fake_sync_peer(machine_pub, addrs):
        seen.append((machine_pub, tuple(addrs)))
        stopping.set()          # one round only

    async def fake_sync_org_peers(own_fleet, now):
        return None

    def read_channel_rows(*a, **k):
        if reads is not None:
            reads.append(1)
        if isinstance(rows, Exception):
            raise rows
        return rows

    monkeypatch.setattr(
        fss, "resolve",
        lambda entries, anchor_root_pub: {p: object() for p in peer_map},
    )
    monkeypatch.setattr(
        "tools.network.fleet_sync_telemetry.read_channel_rows", read_channel_rows
    )

    stub = types.SimpleNamespace(
        _stopping=stopping,
        _roster_snapshot=(),
        _next_attempt={},
        _failures={},
        _discovery_unavailable={},
        _rng=random.Random(0),
        _last_round_selection=(),
        # _rank_round merges this process's last sync attempts into the
        # ranking (auto-o7dh8); a fresh scheduler has none.
        _last_attempt_ns={},
        _org_only=False,   # a dashboard: not the host's org-only scheduler (auto-grlu2)
        authenticator=types.SimpleNamespace(machine_pub=SELF),
        store=types.SimpleNamespace(peer_last_success=lambda: {}),
        config=types.SimpleNamespace(
            personal_root_pub="cc" * 32,
            peer_addresses=lambda: dict(peer_map),
            max_concurrent_pulls=4,
            poll_interval=0.01,
            # The retry envelope _resolve_peers uses when a rostered peer has
            # no address at all; these are the scheduler's own defaults.
            min_backoff=0.25,
            max_backoff=5.0,
            # No peer here publishes a relay locator: this suite is about the
            # DIRECT dial order, and a locator would change which peers are
            # eligible (auto-e38g4).
            peer_relay_locators=None,
        ),
        _sync_peer=fake_sync_peer,
        _sync_org_peers=fake_sync_org_peers,
    )
    # Bind the REAL selection methods rather than stand-ins. This suite exists
    # to cover the WIRING in _run, so a fake here would let the wiring pass
    # against logic that is not the logic that ships — and _resolve_peers is
    # where peer authority is now decided.
    stub._resolve_peers = fss.FleetSyncScheduler._resolve_peers.__get__(stub)
    stub._peer_relay_locators = (
        fss.FleetSyncScheduler._peer_relay_locators.__get__(stub)
    )
    stub._record_discovery_unavailable = (
        fss.FleetSyncScheduler._record_discovery_unavailable.__get__(stub)
    )
    # The round's rank_peers call site (auto-o7dh8): real, for the same reason.
    stub._rank_round = fss.FleetSyncScheduler._rank_round.__get__(stub)
    asyncio.run(fss.FleetSyncScheduler._run(stub))
    return seen


def test_the_recorded_address_reaches_the_dial_caller_first(monkeypatch):
    """THE ONE THAT MATTERS: ordering is applied where dialing happens."""
    seen = _run_one_round(monkeypatch, [_row(BRIDGE)])

    assert seen == [(PEER, (BRIDGE, TAILNET))]


def test_without_a_record_the_existing_order_is_untouched(monkeypatch):
    """No hint is not a negative hint; the existing rank still decides."""
    seen = _run_one_round(monkeypatch, [])

    assert seen == [(PEER, (TAILNET, BRIDGE))]


def test_a_telemetry_failure_does_not_break_the_round(monkeypatch):
    """Ordering must never be able to stop a peer being dialed."""
    seen = _run_one_round(monkeypatch, RuntimeError("settings unavailable"))

    assert seen == [(PEER, (TAILNET, BRIDGE))]


def test_telemetry_is_read_once_per_round_not_once_per_peer(monkeypatch):
    """The read is a blocking store call; it belongs outside the gather.

    This needs TWO selected peers to mean anything: with one peer, a
    per-peer implementation also reads exactly once and the assertion
    passes while proving nothing. Each peer must additionally receive
    its OWN order from that single read.
    """
    reads: list[int] = []
    seen = _run_one_round(
        monkeypatch,
        [_row(BRIDGE, peer=PEER)],          # a hint for PEER only
        reads=reads,
        peers={PEER: (TAILNET, BRIDGE), PEER_B: (TAILNET, BRIDGE)},
    )

    assert len(reads) == 1
    by_peer = dict(seen)
    assert set(by_peer) == {PEER, PEER_B}
    assert by_peer[PEER] == (BRIDGE, TAILNET)    # promoted from its hint
    assert by_peer[PEER_B] == (TAILNET, BRIDGE)  # no hint, order untouched


def test_two_peers_are_promoted_independently(monkeypatch):
    """One shared read must not leak one peer's hint onto another."""
    seen = _run_one_round(
        monkeypatch,
        [_row(BRIDGE, peer=PEER), _row(TAILNET, peer=PEER_B)],
        peers={PEER: (TAILNET, BRIDGE), PEER_B: (BRIDGE, TAILNET)},
    )

    by_peer = dict(seen)
    assert by_peer[PEER] == (BRIDGE, TAILNET)
    assert by_peer[PEER_B] == (TAILNET, BRIDGE)


def test_no_candidate_is_added_or_dropped_on_the_dial_path(monkeypatch):
    """Whatever the hint says, the peer keeps exactly its own addresses."""
    for rows in ([_row(BRIDGE)], [_row("ws://10.0.0.9:9410")], []):
        seen = _run_one_round(monkeypatch, rows)
        assert sorted(seen[0][1]) == sorted((TAILNET, BRIDGE))


def test_a_hint_older_than_the_window_is_not_promoted_on_the_dial_path(monkeypatch):
    """The 24-hour decay policy applies at the call site, not just in the
    unit under it: the call site injects no clock, so this exercises the
    real `time.time_ns()` comparison."""
    from tools.network import fleet_candidate_order as fco

    stale = time.time_ns() - fco.DEFAULT_MAX_AGE_NS - 1_000_000_000
    seen = _run_one_round(monkeypatch, [_row(BRIDGE, at_ns=stale)])

    assert seen == [(PEER, (TAILNET, BRIDGE))]


def test_a_hint_dated_ahead_of_the_clock_is_not_promoted_on_the_dial_path(monkeypatch):
    """A clock jump must not pin an address at the front of the dial order."""
    ahead = time.time_ns() + 60_000_000_000
    seen = _run_one_round(monkeypatch, [_row(BRIDGE, at_ns=ahead)])

    assert seen == [(PEER, (TAILNET, BRIDGE))]


def test_no_telemetry_read_when_no_peer_has_a_choice(monkeypatch):
    """The round pays nothing when there is nothing to order.

    `order_candidates` already returns early below two candidates, but
    the caller reads the store BEFORE calling it, so a round in which
    every selected peer has one address or none would otherwise pay for
    a blocking read that cannot change any outcome.
    """
    reads: list[int] = []
    seen = _run_one_round(
        monkeypatch, [_row(BRIDGE)], reads=reads,
        peers={PEER: (TAILNET,), PEER_B: ()},
    )

    assert reads == []
    assert dict(seen)[PEER] == (TAILNET,)


def test_one_peer_with_a_choice_still_earns_the_read(monkeypatch):
    """The skip must not suppress ordering for the peers that can use it."""
    reads: list[int] = []
    seen = _run_one_round(
        monkeypatch, [_row(BRIDGE)], reads=reads,
        peers={PEER: (TAILNET, BRIDGE), PEER_B: (TAILNET,)},
    )

    assert len(reads) == 1
    by_peer = dict(seen)
    assert by_peer[PEER] == (BRIDGE, TAILNET)
    assert by_peer[PEER_B] == (TAILNET,)
