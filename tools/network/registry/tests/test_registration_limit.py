"""One source registers a bounded number of NEW organizations a day, and one
organization stores a bounded amount."""

from __future__ import annotations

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
    assert refused.status_code == 429 and "tomorrow" in refused.json()["detail"]
    for _ in range(3):
        register(client, clock, root)       # the same one, signing in again


def test_the_window_slides_sources_are_apart_and_memory_is_bounded():
    now = [0.0]
    limiter = RegistrationLimiter(limit=2, window_s=100, clock=lambda: now[0], max_sources=3)
    assert limiter.admit("198.51.100.1") and limiter.admit("198.51.100.1")
    assert not limiter.admit("198.51.100.1")
    assert limiter.admit("198.51.100.2")
    # One IPv6 network is one source, whatever address it picks.
    assert limiter.admit("2001:db8::1") and limiter.admit("2001:db8::2")
    assert not limiter.admit("2001:db8::3")
    now[0] = 100.0
    assert limiter.admit("198.51.100.1")
    for host in range(10):
        limiter.admit(f"203.0.113.{host}")
    assert len(limiter._seen) == 3


def test_stored_bundles_have_a_ceiling_per_organization(client, app, clock, root, monkeypatch):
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


def test_a_fetch_answer_is_bounded_and_nothing_is_lost(client, app, clock, root, monkeypatch):
    register(client, clock, root)
    store, topic = app.state.store, "0" * 64
    monkeypatch.setattr(store_module, "MAX_FETCH_BYTES", 1000)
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
