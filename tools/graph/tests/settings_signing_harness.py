"""Shared fixtures and test schemas for the organization settings signing
tests. They live outside any test module so each is imported once: a test
file imported from another under two module names registers its test schemas
twice (see 7df02c162).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import SettingSchema, field, home, keyed_per_entity, signer
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.store import LedgerStore, org_ledger_db_path
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.storagekit import storage_delegate_scopes

ORG = "anchore"
ORG_UUID = "11111111-1111-4111-8111-111111111111"
SET_ID = "test.signing.plain"
PERSONA_SET_ID = "test.signing.by-persona"
ATTENDED_SET_ID = "test.signing.attended"


@home("organization")
class _PlainOrgV1(SettingSchema):
    """A plain organization-homed set for the signing tests."""

    set_id = SET_ID
    schema_revision = 1
    label: str = field(required=True, description="a label")


@home("organization")
@keyed_per_entity(key_strategy="member_public_key")
class _ByPersonaV1(SettingSchema):
    """An organization set keyed by the member persona."""

    set_id = PERSONA_SET_ID
    schema_revision = 1
    label: str = field(required=True, description="a label")


@home("organization")
@signer("persona")
class _AttendedV1(SettingSchema):
    """An organization set whose rows only the persona may sign (D8)."""

    set_id = ATTENDED_SET_ID
    schema_revision = 1
    label: str = field(required=True, description="a label")


@dataclass
class Founded:
    sim: Sim
    genesis_id: str
    member: KeyPair      # a member whose role holds the storage scopes
    delegate: KeyPair    # that member's storage delegate (the process key)

    def storage_member(self, role="member", scope_set=None):
        """Another member of *role* with a storage delegate; the events are
        appended to the store. Returns (member, delegate)."""
        sim = self.sim
        scopes = storage_delegate_scopes(organization_content_domain_id(sim.genesis_id))
        if role not in sim.fold().role_defs:
            sim.role_define(sim.root, role, scope_set=scopes if scope_set is None else scope_set, requires="self")
        member = KeyPair.generate()
        sim.claim(sim.invite(sim.root, role, invite_key=member), member, member)
        delegate = KeyPair.generate()
        grant = sim.delegate(member, delegate, scopes, ttl=60_000)
        assert sim.fold().valid[grant] is True, sim.fold().reasons.get(grant)
        self.sync()
        return member, delegate

    def sync(self):
        """Append every simulator event the store does not hold yet."""
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            store.append_bundle(list(self.sim.ledger.events()))


@pytest.fixture
def founded_org(tmp_path, monkeypatch):
    orgs_dir = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal", path=orgs_dir / "personal.db").close()
    GraphDB.create_org_db(ORG, root=orgs_dir, org_id=ORG_UUID).close()
    founded = Founded(Sim(org=ORG_UUID), "", KeyPair.generate(), KeyPair.generate())
    founded.genesis_id = founded.sim.genesis_id
    founded.member, founded.delegate = founded.storage_member()
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_UNSIGNED_WARNED", set())
    authority.forget()
    yield founded
    authority.forget()
    GraphDB.close_all_pooled()


def _rows(org, set_id=SET_ID):
    conn = sqlite3.connect(org_ledger_db_path(org))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM settings WHERE set_id=? ORDER BY created_at, rowid", (set_id,))]
    finally:
        conn.close()


def _provider_for(founded, key: KeyPair = None, persona: str = None):
    from tools.graph.settings_ops import SigningContext

    key = key or founded.delegate
    persona = persona or founded.member.public_hex

    def provider(org):
        return SigningContext(key=key, terminal_persona=persona, genesis_id=founded.genesis_id, witness=None) \
            if org == ORG else None
    return provider
