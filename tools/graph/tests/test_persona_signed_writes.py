"""Persona-signed Settings writes at the write API (auto-r2lpw.15).

D8 of graph://21a0da9e-1c2: with the root locked, a write to a
``@signer("persona")`` set is refused with a named error and stores nothing
-- whatever delegate this process holds, or none. With the member's persona
signing the record the dashboard prepared, the row is stored and the
boundary's own checks verify it. The same holds in the personal store for a
write that replaces an existing secured secret, signed by persona_personal
(auto-r2lpw.16); a first write there stays unsigned.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import SettingSchema, field, home, signer, vaulted
from tools.network.idkit import KeyPair, derive_personal_persona, sign_personal_persona_binding
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.store import LedgerStore, org_ledger_db_path
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.settingskit.authority import judge_row
from tools.network.settingskit.envelope import record_from_row, sign_record, verify_record
from tools.network.settingskit.personal import PersonalAuthorityView
from tools.network.storagekit import storage_delegate_scopes

ORG = "anchore"
ORG_UUID = "22222222-2222-4222-8222-222222222222"
ATTENDED_SET_ID = "test.persona.attended"
SECRET_SET_ID = "test.persona.secured"


@home("organization")
@signer("persona")
class _PersonaAttendedV1(SettingSchema):
    """An organization set whose rows only the member's persona may sign."""

    set_id = ATTENDED_SET_ID
    schema_revision = 1
    label: str = field(required=True, description="a label")


@home("personal")
@vaulted("secured")
class _PersonalSecuredV1(SettingSchema):
    """A personal secured set for the replacement rule."""

    set_id = SECRET_SET_ID
    schema_revision = 1
    value: str = field(required=True, description="the secret")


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


def _rows(org, set_id):
    conn = sqlite3.connect(org_ledger_db_path(org))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM settings WHERE set_id=? ORDER BY created_at, rowid", (set_id,))]
    finally:
        conn.close()


def _attended(org=ORG):
    return _rows(org, ATTENDED_SET_ID)


# ── organization store: a @signer("persona") set ──────────────────────────


def test_root_locked_write_is_refused_and_stores_nothing_with_no_delegate(founded_org):
    # No signer provider at all: before this bead the row was written UNSIGNED.
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.add_setting(ATTENDED_SET_ID, 1, "k", {"label": "x"}, org=ORG)
    assert refused.value.reason == "signer_tier_persona_required"
    assert _attended() == []


def test_root_locked_write_is_refused_with_a_delegate_held(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.write_by_key(ATTENDED_SET_ID, 1, "k", {"label": "x"}, org=ORG)
    assert refused.value.reason == "signer_tier_persona_required"
    assert _attended() == []


def test_the_member_signed_record_is_stored_and_verifies(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    member = founded_org.member
    pending = settings_ops.prepare_persona_write(ATTENDED_SET_ID, 1, "k", {"label": "x"}, org=ORG)
    # The record names the member's own key, not the process's delegate.
    assert pending.record["signing_key"] == member.public_hex
    assert pending.record["org"] == founded_org.genesis_id
    assert _attended() == []   # preparing writes nothing
    sid = settings_ops.commit_persona_write(pending, sign_record(member, pending.record))
    [row] = _attended()
    assert row["id"] == sid and row["signing_key"] == member.public_hex
    assert row["terminal_persona"] == member.public_hex
    # The stored row rebuilds the signed record exactly, and the fold accepts it.
    verify_record(record_from_row(row, founded_org.genesis_id), row["signature"])
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        assert judge_row(authority.store_fold(conn), row).ok
    finally:
        conn.close()
    # And it resolves.
    assert settings_ops.read_set_key(ATTENDED_SET_ID, "k", org=ORG, peers=[])["payload"] == {"label": "x"}


def test_a_signature_by_another_key_is_refused(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    pending = settings_ops.prepare_persona_write(ATTENDED_SET_ID, 1, "k", {"label": "x"}, org=ORG)
    forged = KeyPair.generate().sign_hex(b"anything")
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.commit_persona_write(pending, forged)
    assert refused.value.reason == "signature_invalid"
    assert _attended() == []


def test_a_delegate_signature_is_not_a_persona_signature(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    pending = settings_ops.prepare_persona_write(ATTENDED_SET_ID, 1, "k", {"label": "x"}, org=ORG)
    delegate = founded_org.delegate
    record = {**pending.record, "signing_key": delegate.public_hex}
    swapped = settings_ops.PendingPersonaWrite(pending.org, pending.setting_id, record)
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.commit_persona_write(swapped, sign_record(delegate, record))
    assert refused.value.reason == "signer_tier_persona_required"
    assert _attended() == []


def test_an_unsigned_row_of_a_persona_set_does_not_resolve(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    pending = settings_ops.prepare_persona_write(ATTENDED_SET_ID, 1, "signed", {"label": "s"}, org=ORG)
    settings_ops.commit_persona_write(pending, sign_record(founded_org.member, pending.record))
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        conn.execute(
            "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state,"
            "created_at,updated_at) VALUES('planted',?,1,'planted',?,'raw','t','t')",
            (ATTENDED_SET_ID, json.dumps({"label": "planted"})),
        )
        conn.commit()
    finally:
        conn.close()
    assert settings_ops.read_set_key(ATTENDED_SET_ID, "planted", org=ORG, peers=[]) is None
    assert settings_ops.read_set_key(ATTENDED_SET_ID, "signed", org=ORG, peers=[]) is not None


# ── personal store: replacing a secured secret ────────────────────────────


@pytest.fixture
def personal(founded_org, monkeypatch):
    """The personal store with a bound persona_personal, and sealing replaced
    by a fixed locator (sealing needs no secret and is not under test)."""
    seed = os.urandom(32)
    root = KeyPair.from_private_hex(seed.hex())
    persona = derive_personal_persona(seed)
    sign_personal_persona_binding(root, persona.public_hex)   # the binding exists
    view = PersonalAuthorityView(root_pub=root.public_hex, persona_pub=persona.public_hex)
    state = {"view": view}
    monkeypatch.setattr(authority, "personal_store_view", lambda: state["view"])
    monkeypatch.setattr(settings_ops, "_seal_vault_payload",
                        lambda **kw: "sealed:" + kw["payload"]["value"])
    return persona, state


def _secrets():
    return _rows("personal", SECRET_SET_ID)


def test_a_first_personal_secret_needs_no_signature(personal):
    settings_ops.write_by_key(SECRET_SET_ID, 1, "s", {"value": "one"}, org=None)
    [row] = _secrets()
    assert row["signature"] is None and row["terminal_persona"] is None


def test_replacing_a_personal_secured_secret_needs_the_persona(personal):
    persona, _ = personal
    first = settings_ops.write_by_key(SECRET_SET_ID, 1, "s", {"value": "one"}, org=None)
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.write_by_key(SECRET_SET_ID, 1, "s", {"value": "two"}, org=None)
    assert refused.value.reason == "signer_tier_persona_required"
    assert [r["id"] for r in _secrets()] == [first]

    pending = settings_ops.prepare_persona_write(SECRET_SET_ID, 1, "s", {"value": "two"}, org=None)
    assert pending.record["signing_key"] == persona.public_hex
    sid = settings_ops.commit_persona_write(pending, sign_record(persona, pending.record))
    [row] = _secrets()   # replaced, not stacked
    assert row["id"] == sid and json.loads(row["payload"]) == "sealed:two"
    assert row["terminal_persona"] == persona.public_hex
    verify_record(record_from_row(row, pending.record["org"]), row["signature"])


def test_with_no_bound_persona_the_personal_write_cannot_be_prepared(personal):
    _, state = personal
    settings_ops.write_by_key(SECRET_SET_ID, 1, "s", {"value": "one"}, org=None)
    state["view"] = None
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.prepare_persona_write(SECRET_SET_ID, 1, "s", {"value": "two"}, org=None)
    assert refused.value.reason == "signer_unknown"


def test_a_personal_signature_by_another_root_is_refused(personal):
    settings_ops.write_by_key(SECRET_SET_ID, 1, "s", {"value": "one"}, org=None)
    pending = settings_ops.prepare_persona_write(SECRET_SET_ID, 1, "s", {"value": "two"}, org=None)
    other = derive_personal_persona(os.urandom(32))
    record = {**pending.record, "signing_key": other.public_hex}
    with pytest.raises(settings_ops.SettingsSignerRefused) as refused:
        settings_ops.commit_persona_write(
            settings_ops.PendingPersonaWrite(None, pending.setting_id, record),
            sign_record(other, record))
    assert refused.value.reason == "signer_unknown"
    assert [json.loads(r["payload"]) for r in _secrets()] == ["sealed:one"]
