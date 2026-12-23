"""One source registers a bounded number of NEW organizations a day, and one
organization stores a bounded amount."""

from __future__ import annotations

import json
import uuid

import pytest

from tools.network.idkit import KeyPair
from tools.network.registry import store as store_module
from tools.network.registry.registration_limit import NEW_ORGS_PER_SOURCE, RegistrationLimiter
from tools.network.registry.tests.conftest import NOW, ORG, register, signed


def test_new_organizations_count_and_known_ones_never_do(client, clock, root):
    register(client, clock, root)
    for _ in range(NEW_ORGS_PER_SOURCE - 1):
        register(client, clock, KeyPair.generate(), org_uuid=str(uuid.uuid4()))
    late = KeyPair.generate()
    refused = signed(client, "POST", "/v1/orgs", late, {
        "org_uuid": str(uuid.uuid4()), "root_pub": late.public_hex,
        "recovery_policy": "none"}, clock)
    assert refused.status_code == 429 and "try again in 15 minutes" in refused.json()["detail"]
    assert 0 < int(refused.headers["Retry-After"]) <= 900
    for _ in range(3):
        register(client, clock, root)       # the same one, signing in again


def test_one_more_every_while_sources_are_apart_and_memory_is_bounded():
    now = [0.0]
    limiter = RegistrationLimiter(limit=2, every_s=100, clock=lambda: now[0], max_sources=3)
    assert [limiter.admit("198.51.100.1") for _ in range(3)] == [0, 0, 100]
    assert limiter.admit("198.51.100.2") == 0
    # One IPv6 network is one source, whatever address it picks.
    assert [limiter.admit(f"2001:db8::{n}") for n in (1, 2, 3)] == [0, 0, 100]
    now[0] = 60.0
    assert limiter.admit("198.51.100.1") == 40      # asking early costs nothing
    now[0] = 100.0
    assert [limiter.admit("198.51.100.1") for _ in range(2)] == [0, 100]
    now[0] = 10_000.0                               # a long rest gives two, not a hundred
    assert [limiter.admit("198.51.100.1") for _ in range(3)] == [0, 0, 100]
    for host in range(10):
        limiter.admit(f"203.0.113.{host}")
    assert len(limiter._left) == 3


def _bodies_only(monkeypatch):
    """Let a bundle without hashes ("[]") count for its body alone, so that
    the sums below are round. What really counts has its own tests."""
    monkeypatch.setattr(store_module, "BUNDLE_ROW_BYTES", -2)


def test_a_small_body_with_a_long_list_counts_for_what_it_takes(client, app, clock, root,
                                                                monkeypatch):
    register(client, clock, root)
    store, topic = app.state.store, "0" * 64
    monkeypatch.setattr(store_module, "ORG_BUNDLE_SHARE", 2_000_000)
    monkeypatch.setattr(store_module, "MAX_SHARED_BUNDLE_BYTES", 0)     # only the share is left
    monkeypatch.setattr(store_module, "MAX_FETCH_BYTES", 1_000_000)
    full_list = [f"{n:064x}" for n in range(4096)]
    stored = 0
    with pytest.raises(store_module.BundleStorageFull):
        while stored < 100:
            store.deposit_bundle(ORG, topic, 1, full_list, b"x" * 28, root.public_hex, now=NOW)
            stored += 1
    on_disk = store._conn.execute(
        "SELECT SUM(LENGTH(ciphertext) + LENGTH(hashes)) FROM topic_bundles").fetchone()[0]
    assert stored == 7 and on_disk <= 2_000_000
    # Every kind of answer stays within the bound, and the cursor reaches all.
    for meta_only in (False, True):
        since, seen = 0, 0
        while rows := store.bundles_since(ORG, topic, since, limit=256, meta_only=meta_only):
            assert sum(len(json.dumps(row["hashes"])) for row in rows) <= 1_000_000
            since, seen = rows[-1]["seq"], seen + len(rows)
        assert seen == stored
    assert 1 <= len(store.bundles_with(ORG, topic, full_list[:1], limit=256)) <= 3


def test_what_is_counted_in_the_database_is_what_is_counted_before(client, app, clock, root):
    register(client, clock, root)
    store, sizes = app.state.store, [(0, 1), (1, 50), (4096, 28), (3, 5000)]
    for hashes, body in sizes:
        store.deposit_bundle(ORG, "0" * 64, 1, [f"{n:064x}" for n in range(hashes)],
                             b"x" * body, root.public_hex, now=NOW)
    counted = store._conn.execute(
        f"SELECT SUM({store_module._bundle_cost_sql()}) FROM topic_bundles").fetchone()[0]
    assert counted == sum(store_module.bundle_cost(
        body, json.dumps([f"{n:064x}" for n in range(hashes)])) for hashes, body in sizes)


def test_stored_bundles_have_a_ceiling_per_organization(client, app, clock, root, monkeypatch):
    _bodies_only(monkeypatch)
    register(client, clock, root)
    topic = "0" * 64

    def deposit(size):
        return app.state.store.deposit_bundle(
            ORG, topic, 1, [], b"x" * size, root.public_hex, now=NOW)

    monkeypatch.setattr(store_module, "MAX_ORG_BUNDLE_BYTES", 1000)
    assert deposit(600) == 1
    with pytest.raises(store_module.BundleStorageFull):
        deposit(401)
    assert deposit(400) == 2
    # With a relay grant the ceiling is another one.
    app.state.store.set_relay_grant(ORG, window_bytes=1 << 20, window_slots=256,
                                    shaping_exempt=False, note="", now=NOW)
    assert deposit(500) == 3


def test_a_full_shared_part_refuses_nobody_their_own_share(client, app, clock, root, monkeypatch):
    """However many fill the shared part, an organization that holds little is
    still served, one with a grant is not in it, and nothing stored is lost."""
    _bodies_only(monkeypatch)
    register(client, clock, root)
    store, topic = app.state.store, "0" * 64
    monkeypatch.setattr(store_module, "ORG_BUNDLE_SHARE", 100)
    monkeypatch.setattr(store_module, "MAX_SHARED_BUNDLE_BYTES", 1000)

    def leave(org, size):
        return store.deposit_bundle(org, topic, 1, [], b"x" * size, root.public_hex, now=NOW)

    leave("crowd-1", 700)                       # 600 above its share
    leave("crowd-2", 500)                       # 400: the shared part is full
    assert store.shared_bundle_bytes() == 1000
    for org in ("crowd-1", "honest"):
        with pytest.raises(store_module.BundleStorageFull):
            leave(org, 101)
    assert leave("honest", 60) == 1 and leave("honest", 40) == 2
    with pytest.raises(store_module.BundleStorageFull):
        leave("honest", 1)
    store.set_relay_grant("paid", window_bytes=1 << 20, window_slots=256,
                          shaping_exempt=False, note="", now=NOW)
    assert leave("paid", 5000) == 1
    assert store.shared_bundle_bytes() == 1000
    assert [len(store.bundles_since(org, topic, 0)) for org in ("crowd-1", "crowd-2")] == [1, 1]


def test_running_low_is_said_before_anybody_is_refused(client, app, monkeypatch):
    from tools.network.registry import app as registry_app, totals

    sums = []
    real = app.state.store.shared_bundle_bytes
    monkeypatch.setattr(app.state.store, "shared_bundle_bytes", lambda: sums.append(1) or real())
    for _ in range(10):
        assert client.get("/healthz/room").json() == {"ok": True}
    assert len(sums) == 1                       # ten ask, it is worked out once
    now = registry_app.time.monotonic()
    monkeypatch.setattr(registry_app.time, "monotonic", lambda: now + registry_app.ROOM_ANSWER_S)
    assert totals.SHARED_BUNDLES_LOW < store_module.MAX_SHARED_BUNDLE_BYTES
    monkeypatch.setattr(app.state.store, "shared_bundle_bytes", lambda: totals.SHARED_BUNDLES_LOW)
    monkeypatch.setattr(totals.disk, "used_pct", lambda _path: 85)
    reply = client.get("/healthz/room")
    assert reply.status_code == 503 and reply.json() == {"ok": False}


def test_new_organizations_and_refused_bundles_are_in_the_hourly_row(
        client, app, clock, root, monkeypatch):
    import base64

    register(client, clock, root)
    register(client, clock, root)               # again: not a new one
    register(client, clock, KeyPair.generate(), org_uuid=str(uuid.uuid4()))
    monkeypatch.setattr(store_module, "MAX_ORG_BUNDLE_BYTES", 10)
    topic = "0" * 64
    refused = signed(client, "POST", f"/v1/orgs/{ORG}/topics/{topic}/bundles", root, {
        "v": 1, "hashes": ["a" * 64], "ciphertext": base64.b64encode(b"x" * 200).decode()}, clock)
    assert refused.status_code == 413 and "no room" in refused.json()["detail"], refused.json()
    app.state.totals.sample()
    (row,) = app.state.store.network_totals(since=0, until=2 * NOW)
    assert (row["orgs_new"], row["refused_mailbox"]) == (2, 1)


def test_a_fetch_answer_is_bounded_and_nothing_is_lost(client, app, clock, root, monkeypatch):
    _bodies_only(monkeypatch)
    register(client, clock, root)
    store, topic = app.state.store, "0" * 64
    monkeypatch.setattr(store_module, "MAX_FETCH_BYTES", 1150)    # each hash counts 66
    sizes = [400, 500, 200, 3000, 10]
    for n, size in enumerate(sizes):
        store.deposit_bundle(ORG, topic, 1, [f"{n:064x}"], b"x" * size, root.public_hex, now=NOW)
    since, pages = 0, []
    while rows := store.bundles_since(ORG, topic, since, limit=256):
        pages.append([row["size"] for row in rows])
        since = rows[-1]["seq"]
    assert pages == [[400, 500], [200], [3000], [10]]       # one too large still comes
    assert len(store.bundles_since(ORG, topic, 0, limit=256, meta_only=True)) == 5
    found = store.bundles_with(ORG, topic, [f"{n:064x}" for n in range(5)], limit=256)
    assert [row["size"] for row in found] == [400, 500]


def test_fetching_by_name_asks_again_for_what_is_missing():
    from tools.network.ledger.broker import BrokerClient

    have, asked = {name: {"hashes": [name]} for name in "abc"}, []

    class _Client(BrokerClient):
        def __init__(self):
            pass

        def _topic_path(self, topic, suffix):
            return suffix

        def _call(self, _path, payload):
            asked.append(payload["want"])
            return {"bundles": [have[w] for w in payload["want"] if w in have][:1]}

    rows = _Client().fetch_by_hash("t", ["a", "b", "c", "gone"])
    assert [row["hashes"][0] for row in rows] == ["a", "b", "c"]
    assert asked[-1] == ["gone"]
