"""Shared fixture for persona-signed Settings write tests (auto-r2lpw.15):
a founded organization with one member whose role holds the storage scopes.

A plain module, not a test file (as tools/vault/tests/org_vault_harness.py,
7df02c162): a test that imports another test module by name can load it
twice and register its test schemas twice. Every importer reaches this
module under one name.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.store import LedgerStore, org_ledger_db_path
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.storagekit import storage_delegate_scopes

ORG = "anchore"
ORG_UUID = "22222222-2222-4222-8222-222222222222"


@dataclass
class Founded:
    genesis_id: str
    member: KeyPair      # a member whose role holds the storage scopes
    delegate: KeyPair    # that member's storage delegate (the process key)


@pytest.fixture
def founded_org(tmp_path, monkeypatch):
    orgs_dir = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal", path=orgs_dir / "personal.db").close()
    GraphDB.create_org_db(ORG, root=orgs_dir, org_id=ORG_UUID).close()
    sim = Sim(org=ORG_UUID)
    scopes = storage_delegate_scopes(organization_content_domain_id(sim.genesis_id))
    sim.role_define(sim.root, "member", scope_set=scopes, requires="self")
    member = KeyPair.generate()
    sim.claim(sim.invite(sim.root, "member", invite_key=member), member, member)
    delegate = KeyPair.generate()
    sim.delegate(member, delegate, scopes, ttl=60_000)
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        store.append_bundle(list(sim.ledger.events()))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_UNSIGNED_WARNED", set())
    authority.forget()
    yield Founded(sim.genesis_id, member, delegate)
    authority.forget()
    GraphDB.close_all_pooled()


def _provider_for(founded):
    context = settings_ops.SigningContext(
        key=founded.delegate, terminal_persona=founded.member.public_hex,
        genesis_id=founded.genesis_id, witness=None,
    )
    return lambda org: context if org == ORG else None
