"""Persona-signed rows at sync ingest (auto-r2lpw.15).

The write API's rule, applied where rows arrive: a row that needs its
member's persona signature -- any row of an organization set declaring
``@signer("persona")``, and in either store a row replacing a secured
secret the store already holds -- lands only when signed by the member's
own key (persona_personal in the personal store), never unsigned and never
by a delegate. Whether it replaces is judged against the store as the batch
found it, since the replaced row's tombstone is applied first.
"""

from __future__ import annotations

import os
import uuid

import pytest

from tools.graph.schemas.registry import SettingSchema, field, home, signer
from tools.graph.schemas.vault_credential import VAULT_SECURED_SET_ID
from tools.network.fleet_sync.tests.test_signed_settings_boundary import (
    _delegate, _exchange, _member, _open, _quarantine, _rows, _signed_row,
    _write_ledger, _write_signed,
)
from tools.network.idkit import KeyPair, derive_personal_persona
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.settingskit.personal import PersonalAuthorityView

ATTENDED = "test.ingest.attended"


@home("organization")
@signer("persona")
class _AttendedV1(SettingSchema):
    """An organization set whose rows only the member's persona may sign."""

    set_id = ATTENDED
    schema_revision = 1
    v: str = field(required=True, description="a value")


@pytest.fixture(autouse=True)
def _fresh_fold_cache():
    authority.forget()
    yield
    authority.forget()


@pytest.fixture
def org_pair(tmp_path):
    a_db, a = _open(tmp_path / "a.db", "a" * 64)
    b_db, b = _open(tmp_path / "b.db", "b" * 64)
    try:
        yield a_db, a, b_db, b
    finally:
        a_db.close()
        b_db.close()


def test_a_delegate_cannot_sign_a_persona_set_but_the_member_can(org_pair):
    a_db, a, b_db, b = org_pair
    sim = Sim()
    member = _member(sim, "member")
    delegate = _delegate(sim, member)
    _write_ledger(a_db, a, 10, sim)
    _write_ledger(b_db, b, 11, sim)
    _write_signed(a_db, a, 100, _signed_row(
        sim.genesis_id, delegate, member.public_hex, {"v": "unattended"}, 1_000,
        set_id=ATTENDED, key="by-delegate"))
    _write_signed(a_db, a, 101, _signed_row(
        sim.genesis_id, member, member.public_hex, {"v": "attended"}, 1_001,
        set_id=ATTENDED, key="by-member"))
    _exchange(a, "a" * 64, b)
    assert _rows(b_db, ATTENDED, "by-delegate") == []
    assert _rows(b_db, ATTENDED, "by-member") == [(member.public_hex, "attended")]
    assert _quarantine(b_db) == [("settings_signer_tier_persona_required", 0)]


# ── the personal store ────────────────────────────────────────────────────


@pytest.fixture
def personal_pair(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a_db, a = _open(tmp_path / "a" / "personal.db", "a" * 64)
    b_db, b = _open(tmp_path / "b" / "personal.db", "b" * 64)
    seed = os.urandom(32)
    root = KeyPair.from_private_hex(seed.hex())
    persona = derive_personal_persona(seed)
    view = PersonalAuthorityView(root_pub=root.public_hex, persona_pub=persona.public_hex)
    monkeypatch.setattr(authority, "personal_store_view", lambda: view)
    try:
        yield a_db, a, b_db, b, persona, view
    finally:
        a_db.close()
        b_db.close()


def _unsigned(db, catalog, ts, row_id, value, *, replaces=None):
    with catalog.transaction(ts, f"unsigned-{ts}"):
        if replaces:
            db.conn.execute("DELETE FROM settings WHERE id=?", (replaces,))
        db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
            " VALUES (?,?,1,'s',?,'published')", (row_id, VAULT_SECURED_SET_ID, f'{{"v":"{value}"}}'),
        )


def test_an_unsigned_replacement_of_a_secured_secret_is_refused(personal_pair):
    a_db, a, b_db, b, _persona, _view = personal_pair
    _unsigned(a_db, a, 100, "r1", "one")
    _exchange(a, "a" * 64, b)
    assert _rows(b_db, VAULT_SECURED_SET_ID, "s") == [(None, "one")]   # a first write lands
    _unsigned(a_db, a, 200, "r2", "two", replaces="r1")
    _exchange(a, "a" * 64, b)
    assert ("settings_unsigned", 0) in _quarantine(b_db)
    assert all(v != "two" for _p, v in _rows(b_db, VAULT_SECURED_SET_ID, "s"))


def test_a_persona_signed_replacement_lands_in_the_personal_store(personal_pair):
    a_db, a, b_db, b, persona, view = personal_pair
    _unsigned(a_db, a, 100, "r1", "one")
    _exchange(a, "a" * 64, b)
    row = _signed_row(view.genesis_id, persona, persona.public_hex, {"v": "two"}, 2_000,
                      set_id=VAULT_SECURED_SET_ID, key="s", row_id=str(uuid.uuid4()))
    with a.transaction(200, "signed-200"):
        a_db.conn.execute("DELETE FROM settings WHERE id='r1'")
        a_db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,"
            "publication_state,deprecated,successor_id,signed_at,signing_key,"
            "signature,witness,terminal_persona) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", row,
        )
    _exchange(a, "a" * 64, b)
    assert _rows(b_db, VAULT_SECURED_SET_ID, "s") == [(persona.public_hex, "two")]
    assert _quarantine(b_db) == []


def test_a_replacement_signed_by_another_root_is_refused(personal_pair):
    a_db, a, b_db, b, _persona, view = personal_pair
    _unsigned(a_db, a, 100, "r1", "one")
    _exchange(a, "a" * 64, b)
    other = derive_personal_persona(os.urandom(32))
    row = _signed_row(view.genesis_id, other, other.public_hex, {"v": "two"}, 2_000,
                      set_id=VAULT_SECURED_SET_ID, key="s")
    _write_signed(a_db, a, 200, row)
    _exchange(a, "a" * 64, b)
    assert _rows(b_db, VAULT_SECURED_SET_ID, "s") == [(None, "one")]
    assert _quarantine(b_db) == [("settings_signer_unknown", 0)]
