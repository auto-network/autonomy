"""Admission grants the newcomer the organization's existing generations.

auto-r2lpw.6, graph://52d41773-fb9 §5.5 and matrix row M2 at the dashboard
layer: a REAL founded ledger on disk, a REAL staged claim carrying the
newcomer's KEM credential, the approver's REAL ``claim_service.admit`` and the
founder's REAL sign-in handoff (``_accept_organization_kem_key``). The only
seams set are the two the dashboard fills at unlock: the shared key cache and
the storage-author key (here the founder persona, which the fold resolves as a
domain member exactly as it resolves the delegate's chain).
"""

from __future__ import annotations

import hashlib
import os
import time

import pytest

from tools.dashboard import claim_service, unlock_routes
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import (
    SettingSchema, field, home, keyed_per_entity, publication_band, vaulted,
)
from tools.network.idkit import KeyPair, derive_persona, generate_token
from tools.network.ledger import HLC, LedgerStore, make_event, org_ledger_db_path, sign_approval
from tools.network.ledger.claims import make_admission, mint_member_claim
from tools.network.ledger.found import found_org_ledger
from tools.network.storagekit import credentials
from tools.network.storagekit.credentials import derive_kem_seed
from tools.network.storagekit.keycontrol import KeyControlStore
from tools.vault.db_content_store import vault_db_path_for
from tools.vault.key_holder import VaultKeyCache, build_key_holder
from tools.vault.key_sealer import build_vault_sealer
from tools.vault.storage_object import open_revision
from tools.vault.unlock import open_generation_keys
from tools.network.ledger.tests.conftest import NO_RECIPIENT

ORG = "admission-grants"
TEST_SET = "test.vault.org.admission"


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="setting_name")
@vaulted("audited")
class _AdmissionVaultedTestSet(SettingSchema):
    """A test-only org-homed vaulted set, so the sealer routes to the org store."""

    set_id = TEST_SET
    schema_revision = 1
    value: str = field(required=True, description="the secret")


class _Org:
    """A founded org with one secret sealed before a newcomer exists."""

    def __init__(self, tmp_path, monkeypatch):
        GraphDB.close_all_pooled()
        monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
        monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
        monkeypatch.delenv("GRAPH_DB", raising=False)
        monkeypatch.delenv("GRAPH_ORG", raising=False)
        GraphDB.create_org_db(ORG, type_="shared", path=tmp_path / "orgs" / f"{ORG}.db").close()
        self.monkeypatch = monkeypatch
        self.root = KeyPair.generate()
        founder_seed = os.urandom(32)
        self._ts = int(time.time() * 1000) - 60_000
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            self.founded = found_org_ledger(
                store, org_id=ORG, org_root=self.root,
                personal_root_seed=founder_seed, now=self._ts,
                org_persona_recipient=NO_RECIPIENT, kem_seed=derive_kem_seed(founder_seed),
            )
        self.genesis = self.founded.genesis_id
        self.founder = derive_persona(founder_seed, self.genesis)
        self._emit(self.root, {
            "type": "role.define", "name": "member", "scope_set": ["link:publish"],
            "claim_requires": "admin-ack", "version": 1,
        })
        self.cache = VaultKeyCache()
        seal = build_vault_sealer(
            self.cache, lambda org: self.founder,
            lambda _set_id, org: unlock_routes._fold_for(org),
        )
        self.locator = seal(
            set_id=TEST_SET, schema_revision=1, key="github.token",
            setting_id="s-1", payload={"value": "before-admission"},
            tier="audited", org=ORG,
        )

    def _emit(self, author, payload):
        self._ts += 1_000
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            return store.append(
                make_event(author, payload, sorted(store.heads()), HLC(self._ts)))

    def dashboard(self, *, cache, delegate):
        """The approver's process state after its unlock."""
        self.monkeypatch.setattr(unlock_routes, "_VAULT_CACHE", {"cache": cache})
        self.monkeypatch.setattr(unlock_routes, "_agent_delegate", lambda org: delegate)

    def admit_newcomer(self):
        """Invite, stage a claim carrying a KEM credential, countersign, admit."""
        token = generate_token()
        invite_ref = self._emit(self.root, {
            "type": "invite", "granted_role": "member", "expiry": self._ts + 10**9,
            "sponsor": self.root.public_hex,
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
        })
        seed = os.urandom(32)
        persona = derive_persona(seed, self.genesis)
        credential, kem_private = credentials.build(
            persona, self.genesis, derive_kem_seed(seed), [self.genesis], (self._ts, 0))
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            heads = store.heads()
        self._ts += 1_000
        claim, _ = mint_member_claim(
            seed, self.genesis, invite_ref=invite_ref, heads=heads,
            hlc=HLC(self._ts), token=token, kem_credential=credential.to_dict(),
        )
        assert claim_service.submit(ORG, claim.to_json())["status"] == "pending"
        ready = claim_service.countersign(
            ORG, invite_ref, persona.public_hex,
            sign_approval(self.founder, "member.claim", claim.payload),
        )
        assert ready["status"] == "ready"
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            heads = list(store.heads())
        self._ts += 1_000
        admission = make_admission(
            self.founder, dict(ready["admission"], parents=heads), HLC(self._ts))
        assert claim_service.admit(ORG, admission.to_json())["status"] == "admitted"
        return kem_private

    def reads(self, kem_private):
        """What the holder of *kem_private* opens at the sealed locator, or None."""
        with KeyControlStore(vault_db_path_for(ORG)) as kc:
            gens = open_generation_keys(kem_private, kc.accepted_grants(), kc.states)
        cache = VaultKeyCache()
        for state_id, secret in gens.items():
            cache.add(state_id, secret)
        control = build_key_holder(cache)(set_id=TEST_SET, org=ORG)
        try:
            return open_revision(
                self.locator, holdings=control.holdings, content_store=control.content_store)
        except Exception:
            return None


@pytest.fixture
def org(tmp_path, monkeypatch):
    world = _Org(tmp_path, monkeypatch)
    yield world
    GraphDB.close_all_pooled()


def test_admission_grants_the_newcomer_an_existing_secret(org):
    """M2: the approver's admit() provisions; the newcomer reads the old value."""
    org.dashboard(cache=org.cache, delegate=org.founder)
    newcomer = org.admit_newcomer()
    assert org.reads(newcomer) == {"value": "before-admission"}


def test_a_holders_sign_in_provisions_a_member_admission_missed(org):
    """Repair: admitted on a dashboard holding no delegate, the newcomer gets
    nothing; the next sign-in of a holder provisions them."""
    org.dashboard(cache=org.cache, delegate=None)
    newcomer = org.admit_newcomer()
    assert org.reads(newcomer) is None

    # The founder's next sign-in: a fresh process cache, the delegate
    # accepted earlier in the same unlock, then the KEM handoff.
    org.dashboard(cache=VaultKeyCache(), delegate=org.founder)
    unlock_routes._accept_organization_kem_key({
        "organization": ORG,
        "genesis_id": org.genesis,
        "kem_key_id": org.founded.kem_credential["kem_key_id"],
        "persona_kem_private_key": org.founded.kem_private_key,
    })
    assert org.reads(newcomer) == {"value": "before-admission"}


def _open_fds_to(path) -> int:
    target = os.path.realpath(path)
    n = 0
    for fd in os.listdir("/proc/self/fd"):
        try:
            n += os.path.realpath(f"/proc/self/fd/{fd}") == target
        except OSError:
            pass
    return n


def test_folding_the_org_for_a_read_leaves_no_connection_open(org):
    """The vault key holder calls _fold_for on every organization read; it
    used to keep each LedgerStore open inside its fold_at closure, and the
    dashboard reached 65,536 descriptors on orgs/autonomy.db (2026-11-23)."""
    path = org_ledger_db_path(ORG)
    before = _open_fds_to(path)
    for _ in range(10):
        frontier, fold_at, ancestry = unlock_routes._fold_for(ORG)
        # Still usable once the store is closed: the ledger is in memory.
        assert fold_at(list(frontier.heads)).genesis_id == frontier.genesis_id
        ancestry(list(frontier.heads))
    assert _open_fds_to(path) == before
