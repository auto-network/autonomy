"""Fold-based authorize(): the five acceptance cases, both founding paths."""

from __future__ import annotations

import dataclasses
import os

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import (
    HLC,
    LedgerStore,
    SignatureError,
    make_event,
    org_ledger_db_path,
)
from tools.network.ledger.errors import GenesisError
from tools.network.ledger.found import found_org_ledger
from tools.dashboard import org_authority
from tools.dashboard.org_authority import authorize

ORG_ID = "018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b"
T0 = 1_800_000_000_000


@pytest.fixture(autouse=True)
def orgs_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path))
    org_authority._fold_cache.clear()
    yield tmp_path
    org_authority._fold_cache.clear()


def _found(slug: str):
    """The production founding path: found_org_ledger claimed founder."""
    store = LedgerStore(org_ledger_db_path(slug))
    root = KeyPair.generate()
    result = found_org_ledger(
        store, org_id=ORG_ID, org_root=root, personal_root_seed=os.urandom(32), now=T0
    )
    return store, root, result


class TestAuthorize:
    def test_owner_holds_every_scope(self):
        store, _, result = _found("acme")
        try:
            founder = result.founder_persona_pub
            for scope in ("role:grant:admin", "link:publish", "anything:at:all"):
                assert authorize("acme", founder, scope) is True
        finally:
            store.close()

    def test_scoped_role_covers_only_its_scopes(self):
        # The bare role.grant path: authority to a key that is no member.
        store, root, _ = _found("acme")
        try:
            publisher = KeyPair.generate()
            define = make_event(
                root,
                {
                    "type": "role.define",
                    "name": "publisher",
                    "scope_set": ["link:publish"],
                    "claim_requires": "self",
                    "version": 1,
                },
                list(store.heads()),
                HLC(T0 + 1_000),
            )
            define_id = store.append(define)
            store.append(
                make_event(
                    root,
                    {
                        "type": "role.grant",
                        "persona": publisher.public_hex,
                        "role": "publisher",
                    },
                    [define_id],
                    HLC(T0 + 2_000),
                )
            )
            assert authorize("acme", publisher.public_hex, "link:publish") is True
            assert authorize("acme", publisher.public_hex, "role:grant:admin") is False
            assert authorize("acme", publisher.public_hex, "link:revoke") is False
        finally:
            store.close()

    def test_unknown_persona_holds_nothing(self):
        store, _, _ = _found("acme")
        try:
            nobody = KeyPair.generate().public_hex
            for scope in ("link:publish", "role:grant:admin", "*"):
                assert authorize("acme", nobody, scope) is False
        finally:
            store.close()

    def test_forged_grant_never_lands_and_grants_nothing(self):
        store, root, _ = _found("acme")
        try:
            mallory = KeyPair.generate()
            grant = make_event(
                root,
                {"type": "role.grant", "persona": mallory.public_hex, "role": "owner"},
                list(store.heads()),
                HLC(T0 + 1_000),
            )
            forged = dataclasses.replace(
                grant, sig=KeyPair.generate().sign_hex(b"unrelated")
            )
            with pytest.raises(SignatureError):
                store.append(forged)
            assert authorize("acme", mallory.public_hex, "link:publish") is False
        finally:
            store.close()

    def test_at_head_pins_and_head_advance_recomputes(self):
        store, root, result = _found("acme")
        try:
            founder = result.founder_persona_pub
            # Before the founding claim entered, the founder held nothing.
            assert (
                authorize("acme", founder, "link:publish", at_head=[result.genesis_id])
                is False
            )
            assert authorize("acme", founder, "link:publish") is True
            # A head advance recomputes rather than serving the cached fold:
            # revoking the founder's role flips the same call to False.
            store.append(
                make_event(
                    root,
                    {"type": "role.revoke", "persona": founder, "role": "owner"},
                    list(store.heads()),
                    HLC(T0 + 1_000),
                )
            )
            assert authorize("acme", founder, "link:publish") is False
            # The pinned historical head still answers as history had it.
            assert (
                authorize("acme", founder, "link:publish", at_head=[result.genesis_id])
                is False
            )
        finally:
            store.close()

    def test_missing_ledger_fails_closed(self):
        with pytest.raises(GenesisError):
            authorize("ghost-org", KeyPair.generate().public_hex, "link:publish")

    def test_cache_holds_one_head_per_org(self):
        store, _, result = _found("acme")
        try:
            authorize("acme", result.founder_persona_pub, "link:publish")
            authorize(
                "acme",
                result.founder_persona_pub,
                "link:publish",
                at_head=[result.genesis_id],
            )
            keys = [k for k in org_authority._fold_cache if k[0] == "acme"]
            assert len(keys) == 1  # miss evicted the older entry
        finally:
            store.close()

    def test_an_unchanged_ledger_is_answered_without_opening_the_store(self, monkeypatch):
        """The current fold is keyed by the ledger depth: repeated calls on
        an unchanged ledger open no LedgerStore; a ledger write (by any
        connection) is seen at the next call."""
        from tools.network.ledger import store as store_mod

        store, root, result = _found("acme")
        try:
            founder = result.founder_persona_pub
            assert authorize("acme", founder, "link:publish") is True
            opens = []
            real_init = store_mod.LedgerStore.__init__

            def counting(self_, *args, **kwargs):
                opens.append(1)
                return real_init(self_, *args, **kwargs)

            monkeypatch.setattr(store_mod.LedgerStore, "__init__", counting)
            for _ in range(50):
                assert authorize("acme", founder, "link:publish") is True
                assert org_authority.is_host("acme", founder) is False
            assert opens == []
            store.append(make_event(
                root, {"type": "role.revoke", "persona": founder, "role": "owner"},
                list(store.heads()), HLC(T0 + 1_000)))
            assert authorize("acme", founder, "link:publish") is False
            assert len(opens) == 1
        finally:
            store.close()

    def test_concurrent_folds_from_threads_raise_nothing(self):
        """Discovery threads and the event loop read and replace the fold
        cache at once: current folds and pinned-head folds of two orgs,
        interleaved, raise nothing."""
        import threading

        stores = [_found(slug) for slug in ("acme", "beta")]
        try:
            errors = []
            start = threading.Barrier(8)

            def worker(i):
                try:
                    start.wait(10)
                    for n in range(40):
                        slug, (_store, _root, result) = (("acme", "beta")[n % 2], stores[n % 2])
                        at_head = [result.genesis_id] if (i + n) % 3 == 0 else None
                        authorize(slug, result.founder_persona_pub, "link:publish", at_head=at_head)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
            assert errors == []
        finally:
            for store, _root, _result in stores:
                store.close()


def _role(store, root, name, scope_set, persona, at):
    define_id = store.append(make_event(
        root, {"type": "role.define", "name": name, "scope_set": scope_set,
               "claim_requires": "self", "version": 1},
        list(store.heads()), HLC(at)))
    store.append(make_event(
        root, {"type": "role.grant", "persona": persona, "role": name},
        [define_id], HLC(at + 500)))


class TestIsHost:
    """org_authority.is_host (decision note d8214670-eb6, T8): holding the
    role that names host:serve, never covering it."""

    def test_the_founding_owner_s_star_does_not_make_it_a_host(self):
        store, _, result = _found("acme")
        try:
            owner = result.founder_persona_pub
            assert authorize("acme", owner, "host:serve") is True      # covered by '*'
            assert org_authority.is_host("acme", owner) is False        # but not a host
        finally:
            store.close()

    def test_a_persona_holding_the_host_role_is_a_host(self):
        store, root, _ = _found("acme")
        try:
            host = KeyPair.generate().public_hex
            _role(store, root, "host",
                  ["host:serve", "settings:sign:autonomy.org.host-usage"], host, T0 + 1_000)
            assert org_authority.is_host("acme", host) is True
        finally:
            store.close()

    @pytest.mark.parametrize("scope_set", [["host:*"], ["*"], ["link:publish"],
                                            ["host:serve:extra"], ["hosts:serve"]])
    def test_any_other_role_is_not_a_host(self, scope_set):
        store, root, _ = _found("acme")
        try:
            persona = KeyPair.generate().public_hex
            _role(store, root, "other", scope_set, persona, T0 + 1_000)
            assert org_authority.is_host("acme", persona) is False
        finally:
            store.close()

    def test_a_persona_the_ledger_does_not_know_is_not_a_host(self):
        store, _, _ = _found("acme")
        try:
            assert org_authority.is_host("acme", KeyPair.generate().public_hex) is False
        finally:
            store.close()

    def test_a_missing_ledger_fails_closed(self):
        with pytest.raises(Exception):
            org_authority.is_host("no-such-org", "ab" * 32)


class TestHostAfterRekey:
    """A host is called, and admitted, by the key its hello proves: its
    member's CURRENT key (fold.members is keyed by the original claim's
    persona id). Review of the cutover, 2026-11-20."""

    def _rekeyed_host(self):
        from tools.network.ledger.tests.conftest import Sim

        sim = Sim()
        sim.role_define(sim.root, "host", ["host:serve"])
        old, new = KeyPair.generate(), KeyPair.generate()
        sim.claim(sim.invite(sim.root, "host", invite_key=old), old, old,
                  profile={"kind": "host", "machine_id": "aa" * 32, "serving_pub": "bb" * 32})
        sim.rekey(old, old, old, new)
        return sim.fold(), old.public_hex, new.public_hex

    def test_a_rekeyed_host_is_a_host_by_its_new_key_only(self):
        state, old, new = self._rekeyed_host()
        assert org_authority._holds_host(state, new) is True
        assert org_authority._holds_host(state, old) is False

    def test_a_rekeyed_host_is_listed_by_its_new_key(self):
        state, _old, new = self._rekeyed_host()
        assert [v.current_key for v in org_authority.hosts_of(state)] == [new]
