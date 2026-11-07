"""Private secret groups through the production sealer (L2).

Design of record graph://912cc9da-fb3 §2a/§2b, bead B1 (auto-cci5y): the
REAL ``build_vault_sealer`` is handed a member's augmented ledger (public
organization events plus the decrypted private group events,
``private_log.augmented_ledger``) and seals into the private group's storage
domain exactly as it seals into the organization's — the generation, grant
and lazy re-mint machinery is unchanged. A non-member's dashboard holds only the
public ledger and does not see the group at all.

Two re-mints are exercised here: an organization removal cascades into the
private group (graph://fe4499fa-0e9 "Open / to verify", at L2) and a private
group removal is a loss head of the group's domain (M14 for a private group).

Since B3 (auto-sngit) the group's key control and content travel in the
envelope pool: each member's dashboard is its own private view, built from
the pool with its KEM key (test_private_storage_domain.py covers the pool
itself). Since B4 (auto-no904) a row of the group is its whole signed record,
written by the PrivateWriter; the sealer refuses a private group.
"""

from __future__ import annotations

import pytest

from tools.network.ledger.events import make_event
from tools.network.ledger.hlc import HLC
from tools.network.storagekit.groups import create_charter, ledger_payload, make_group_event
from tools.vault.key_holder import VaultKeyCache
from tools.vault.key_sealer import PrivateWriter, VaultSealerNotReady, build_vault_sealer
from tools.vault.private_domain import PrivateView, stored_form
from tools.vault.storage_object import revision_id_for
from tools.vault.tests.org_vault_harness import (
    ORG,
    TEST_SET,
    World,
    _ledger_provider,
    _publish,
)

HLC0 = (1_800_000_000_000, 0)


class _Org:
    """Alice, Bob and Carol in one organization; Alice charters a private
    group {Alice, Bob} whose events only the members hold."""

    def __init__(self):
        self.world = World(member_count=3)
        self.alice, self.bob, self.carol = (self.world.member(i) for i in range(3))
        for persona in (self.alice, self.bob, self.carol):
            _publish(self.world, persona)
        self.cache = VaultKeyCache()  # Alice's dashboard: one cache across writes
        self.view = self.view_of(self.alice)    # and her private view
        self.charter = create_charter(
            self.alice, "release", [self.alice.public_hex],
            [self.alice.public_hex, self.bob.public_hex], HLC0,
        )
        self._emit(self.alice, self.charter)

    def view_of(self, persona) -> PrivateView:
        """*persona*'s sign-in: a view built from the pool with their KEM key."""
        principal = self.world.principals[persona.public_hex]
        view = PrivateView(ORG, {principal["credential"].kem_key_id: principal["kem_private"]},
                           ledger_provider=lambda: self.world.sim.ledger)
        view.refresh()
        return view

    def _emit(self, author, record) -> None:
        events = self.view.events.values()
        cited = {p for e in events for p in e.parents}
        group_heads = {e.event_id for e in events if e.event_id not in cited}
        parents = set(self.world.sim.ledger.heads()) | group_heads
        self.view.emit_event(make_event(
            author, ledger_payload(record), parents, HLC(self.world.sim.next_ts()),
        ), author)

    def change(self, op, subject, hlc) -> None:
        self._emit(self.alice, make_group_event(
            self.alice, self.charter, op, subject.public_hex, hlc,
        ))

    def seal(self, setting_id, value, *, key="ghcr-token"):
        """Alice's dashboard writes a row of the group; returns its
        ``(revision_id, storage_state_id)``."""
        from tools.graph.settings_ops import SigningContext

        writer = PrivateWriter(self.cache, lambda _org: self.alice, lambda _org: self.view)
        written = writer.write(
            ORG, self.charter.group_id, set_id=TEST_SET, schema_revision=1, key=key,
            payload=stored_form("audited", {"value": value}), state="raw",
            signer=SigningContext(key=self.alice, terminal_persona=self.alice.public_hex,
                                  genesis_id=self.world.gen))
        revision = revision_id_for(self.world.gen, written)
        row = next(r for r in self.view.rows(self.cache) if r.revision_id == revision)
        return revision, row.header.storage_state_id

    def reads(self, written, persona):
        view, cache = self.view_of(persona), VaultKeyCache()
        view.recover(cache)
        for row in view.rows(cache):
            if row.revision_id == written[0]:
                return row.value()
        return None


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db(ORG, root=tmp_path / "orgs").close()
    return _Org()


def test_a_private_group_secret_reaches_its_members_only(org):
    loc = org.seal("g-1", "token-v1")
    assert org.reads(loc, org.alice) == {"value": "token-v1"}
    assert org.reads(loc, org.bob) == {"value": "token-v1"}
    assert org.reads(loc, org.carol) is None
    again = org.seal("g-1b", "token-v1b")
    assert again[1] == loc[1], (
        "with no contraction the next write stays on the same generation"
    )

    # Carol's dashboard holds only the public ledger and her view of the
    # pool, which opens nothing of the group: the group does not exist.
    carol_view = org.view_of(org.carol)
    carol_sealer = build_vault_sealer(
        VaultKeyCache(), lambda _org: org.carol, _ledger_provider(org.world),
        lambda _org: carol_view,
    )
    with pytest.raises(VaultSealerNotReady):
        carol_sealer(
            set_id=TEST_SET, schema_revision=1, key="carol.key", setting_id="g-c",
            payload={"value": "x"}, tier="audited", org=ORG,
            group_id=org.charter.group_id,
        )


def test_an_org_removal_cascades_into_the_private_group_at_the_next_write(org):
    loc1 = org.seal("g-1", "token-v1")
    org.world.remove(org.bob)  # a public organization event; no group event
    loc2 = org.seal("g-2", "token-v2", key="npm-token")   # another secret: Q6

    assert loc2[1] != loc1[1]
    # Alice's next write rewrote the group once her view folded the revoke
    # (OQ3 = (b)): every row Bob's keys lock is gone (R9), and Alice reads
    # the value from its copy (graph://cf0d6b23-7ee).
    assert org.reads(loc1, org.bob) is None
    assert org.reads(loc1, org.alice) == {"value": "token-v1"}
    assert org.reads(loc2, org.bob) is None
    assert org.reads(loc2, org.alice) == {"value": "token-v2"}


def test_a_private_group_removal_remints_on_the_next_write(org):
    loc1 = org.seal("g-1", "token-v1")
    org.change("remove", org.bob, (HLC0[0] + 1, 0))
    assert org.bob.public_hex in {m.persona for m in org.world.fold().members.values()}
    loc2 = org.seal("g-2", "token-v2", key="npm-token")   # another secret: Q6

    assert loc2[1] != loc1[1]
    # The removal's rewrite deleted every row Bob's keys lock (R9); Alice
    # reads the value from its copy (graph://cf0d6b23-7ee).
    assert org.reads(loc1, org.bob) is None
    assert org.reads(loc1, org.alice) == {"value": "token-v1"}
    assert org.reads(loc2, org.bob) is None
    assert org.reads(loc2, org.alice) == {"value": "token-v2"}


def test_a_recharter_by_a_non_member_is_another_group(org):
    """The hijack reproduction (operator 2026-10-28: a class must not be
    hijacked by a non-member). Carol, an organization member outside the
    group {Alice, Bob}, charters a copy of it naming herself. The copy is
    another group, in Carol's view only; the original keeps its members and
    its secret, and Carol opens nothing of it."""
    loc = org.seal("g-1", "token-v1")
    carol = org.view_of(org.carol)
    copy = create_charter(org.carol, org.charter.name, [org.carol.public_hex],
                          [org.carol.public_hex], HLC0)
    carol.emit_event(make_event(
        org.carol, ledger_payload(copy), set(org.world.sim.ledger.heads()),
        HLC(org.world.sim.next_ts())), org.carol)

    assert copy.group_id != org.charter.group_id
    carol.refresh()
    assert carol.seams()[0].group_members(copy.group_id) == {org.carol.public_hex}
    assert org.charter.group_id not in carol.seams()[0].groups
    alice = org.view_of(org.alice).seams()[0]
    assert copy.group_id not in alice.groups
    assert alice.group_members(org.charter.group_id) == {org.alice.public_hex,
                                                         org.bob.public_hex}
    assert org.reads(loc, org.carol) is None
    assert org.reads(loc, org.bob) == {"value": "token-v1"}
